# SPDX-License-Identifier: Apache-2.0
"""分形契约的受管测试宿主。进程仅接收装配与额度，不接收判例编号和预期。"""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

from ghrah_kernel.integration.grants import issue_grant
from ghrah_kernel.integration.identity import ResourceNamespace
from ghrah_kernel.integration.namespace_provider import NamespaceProvider
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .contracts import BOOTSTRAP, mechanism_identities
from .liveness import barrier

CONTRACTS = {"ns": "names/v1", "root": "admission/v1", "module": "module/v1", "leaf": "child/v1"}


def identities():
    base = mechanism_identities()
    return replace(
        base,
        namespaces=(ResourceNamespace("local", BOOTSTRAP),),
        scopes=(replace(base.scopes[0], namespaces=("local",)),),
    )


def specs(names):
    return [
        {
            "name": name,
            "contract": CONTRACTS[name],
            "actions": ["replace_bindings", "binding_result", "inspect"]
            if name == "ns"
            else ["read", "discover", "manage"],
        }
        for name in names
    ]


class Host:
    def __init__(self, config):
        self.directory = Path(config["directory"])
        self.depth = config["depth"]
        self.objects = {}
        self.sequence = 0
        self.edges = {}
        self.hidden = set()
        self.receipts = {}
        self.occupied = 0
        self.names = NamespaceProvider(identities(), BOOTSTRAP)

    def record(self, kind, **data):
        with (self.directory / "events").open("a") as stream:
            stream.write(json.dumps({"event": kind, **data}) + "\n")

    async def pause(self, phase, obj):
        if (self.directory / phase).exists():
            self.record("blocked", phase=phase, obj=obj)
            (self.directory / "waiting").touch()
            await barrier(self.directory / "resume", timeout=8)

    async def open(self, ctx, path):
        scheme = self.provider.bound[ctx.scheme_id]["name"]
        if scheme == "ns":
            self.record("namespace", path=path)
            return self.names.open(ctx, path)
        detail = ctx.fractal
        if detail and detail["mode"] == "resolve":
            branch = self.objects[ctx.provider_object_id]
            edge = self.edges.get((scheme, branch, path))
            self.record("resolve", scheme=scheme, branch=branch, key=path)
            if not edge:
                raise ProviderFault("ACCESS_DENIED", "无接纳")
            if not self.depth[branch]:
                raise ProviderFault("QUOTA_EXCEEDED", "来源的遍历预算已耗尽")
            # 已隐藏的旧路由仍可返回迟到选择，由内核按许可墓碑阻断。
            return {"result": "admitted", **edge, "path": branch}
        if detail:
            branch = path
            if detail["mode"] != "target" or branch not in ("A", "B"):
                raise ProviderFault("ACCESS_DENIED", "目标不接受该来路")
            actions = ("read",) if scheme == "leaf" else ()
            self.record("target", scheme=scheme, branch=branch, **detail)
        elif scheme == "root" and path in ("/A", "/B"):
            branch = path[1:]
            actions = ("discover", "read", "manage")
        else:
            raise ProviderFault("ACCESS_DENIED", "目标不能由根路径直接打开")
        self.sequence += 1
        obj = f"{ctx.scheme_id}-{self.sequence}"
        self.objects[obj] = branch
        self.record("issue", scheme=scheme, branch=branch, obj=obj)
        if detail:
            await self.pause("install", obj)
        return {
            "result": "opened",
            "provider_object_id": obj,
            "derive": scheme != "leaf",
            "actions": list(actions),
            "grant": issue_grant(
                ctx.principal, "object-" + scheme, actions, identities().grant_lifetime
            ),
        }

    def manage(self, scheme, data):
        task = data["task"]
        if task == "occupancy":
            self.occupied = data["used"]
            return {"used": self.occupied}
        op = data["operation_id"]
        if task == "lookup":
            return self.receipts[op][1]
        if op in self.receipts:
            prior, receipt = self.receipts[op]
            if prior != data:
                raise ProviderFault("INVALID_ARGUMENT", "同号异参", effect="NO_EFFECT")
            return receipt
        key = (scheme, data["branch"], data["key"])
        if task == "hide":
            self.hidden.add(key)
            return {"hidden": True}
        edge = data["edge"]
        old = self.edges.get(key)
        if old and edge["generation"] <= old["generation"]:
            raise ProviderFault("STALE_REFERENCE", "代次未递增", effect="NO_EFFECT")
        # 单引导方串行分配，已写入内核的独立墓碑与预留的不同许可号共享额度。
        if not old and self.occupied + len(self.edges) >= 256:
            raise ProviderFault("QUOTA_EXCEEDED", "无剩余撤权名额", effect="NO_EFFECT")
        self.edges[key] = edge
        self.hidden.discard(key)
        receipt = {"operation_id": op, "branch": data["branch"], "key": data["key"], **edge}
        self.receipts[op] = (data, receipt)
        self.record("commit", **receipt)
        return receipt

    async def invoke(self, ctx, action, data):
        scheme = self.provider.bound[ctx.scheme_id]["name"]
        if scheme == "ns":
            self.record("names-action", action=action)
            return self.names.invoke(ctx, action, data)
        if action == "manage":
            self.record("manage", principal=ctx.principal, task=data["task"])
            if ctx.principal != BOOTSTRAP or ctx.provider_object_id != "root":
                raise ProviderFault("ACCESS_DENIED", "没有接纳管理权", effect="NO_EFFECT")
            return ProviderResult(
                self.manage(scheme, data),
                "NO_EFFECT" if data["task"] == "lookup" else "EFFECT_OCCURRED",
            )
        branch = self.objects[ctx.provider_object_id]
        if action == "discover":
            edges = {
                k[2]: v["generation"]
                for k, v in self.edges.items()
                if k[:2] == (scheme, branch) and k not in self.hidden
            }
            return ProviderResult(
                {"keys": edges, "management": self.provider.bound[ctx.scheme_id]["contract"]},
                "NO_EFFECT",
            )
        if action == "read":
            self.record("read", scheme=scheme, branch=branch)
            await self.pause("dispatch", ctx.provider_object_id)
            return ProviderResult(branch, "NO_EFFECT")
        raise ProviderFault("ACCESS_DENIED", "不支持的动作")

    def close(self, sid, obj):
        if self.provider.bound[sid]["name"] == "ns":
            return
        branch = self.objects.pop(obj)
        self.record("close", obj=obj, branch=branch, scheme=self.provider.bound[sid]["name"])


async def serve():
    async with connect_worker(requires_ns_root=False) as worker:
        host = Host(worker.configuration)
        host.provider = Provider(
            worker.endpoint,
            worker.enrollment,
            specs(worker.configuration["names"]),
            accept_fractal=True,
            open_handler=host.open,
            invoke_handler=host.invoke,
            close_handler=host.close,
        )
        await host.provider.serve()


if __name__ == "__main__":
    asyncio.run(serve())
