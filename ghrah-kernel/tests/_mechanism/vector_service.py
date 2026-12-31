# SPDX-License-Identifier: Apache-2.0
"""分形契约的受管测试宿主。进程仅接收装配与额度，不接收判例编号和预期。"""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

from ghrah_kernel.integration.admission import AdmissionHost, Candidate, Origin
from ghrah_kernel.integration.grants import issue_grant
from ghrah_kernel.integration.identity import ResourceNamespace
from ghrah_kernel.integration.namespace_provider import NamespaceProvider
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .contracts import BOOTSTRAP, OBSERVER, mechanism_identities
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
    def __init__(self, config, caller):
        self.directory = Path(config["directory"])
        self.depth = config["depth"]
        self.objects = {}
        self.sequence = 0
        self.tables = {}
        self.origins = {}
        self.caller = caller
        self.config = config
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
            self.record("resolve", scheme=scheme, branch=branch, key=path)
            return self.table(ctx.scheme_id).resolve(
                ctx, self.origins[ctx.provider_object_id], path
            )
        if detail:
            branch = path
            if detail["mode"] != "target" or branch not in ("A", "B"):
                raise ProviderFault("ACCESS_DENIED", "目标不接受该来路")
            actions = ("read",) if scheme == "leaf" else ()
            self.record("target", scheme=scheme, branch=branch, **detail)
        elif (
            scheme == "root"
            and path == "/manager"
            and self.config.get("contest")
            and ctx.principal == OBSERVER
        ):
            branch = "manager"
            actions = ("manage",)
        elif scheme == "root" and path in ("/A", "/B"):
            branch = path[1:]
            actions = ("discover", "read", "manage")
        else:
            raise ProviderFault("ACCESS_DENIED", "目标不能由根路径直接打开")
        self.sequence += 1
        obj = "manager" if branch == "manager" else f"{ctx.scheme_id}-{self.sequence}"
        self.objects[obj] = branch
        self.origins[obj] = Origin.from_open(branch, ctx)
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

    def table(self, sid):
        if sid not in self.tables:
            name = self.provider.bound[sid]["name"]
            principals = frozenset({OBSERVER})
            candidates = [
                Candidate(
                    row["branch"],
                    row["key"],
                    row["basis"],
                    CONTRACTS[row["target"]],
                    row["branch"],
                    principals,
                    principals,
                    nested=name == "module",
                    depth=self.depth[row["branch"]],
                )
                for row in self.config["candidates"]
                if row["source"] == name
            ]
            self.tables[sid] = AdmissionHost(
                self.caller,
                scheme_id=sid,
                scope="mechanism",
                contract=CONTRACTS[name],
                bootstrap=BOOTSTRAP,
                candidates=candidates,
                managers={(OBSERVER, "manager"): frozenset({"A"})}
                if name == "root" and self.config.get("contest")
                else None,
            )
        return self.tables[sid]

    async def invoke(self, ctx, action, data):
        scheme = self.provider.bound[ctx.scheme_id]["name"]
        if scheme == "ns":
            self.record("names-action", action=action)
            return self.names.invoke(ctx, action, data)
        if action == "manage":
            self.record("manage", principal=ctx.principal, task=data["task"])
            if (
                self.config.get("contest")
                and data.get("operation_id") == "race"
                and data.get("task") == "admit"
            ):
                self.record(
                    "contender",
                    principal=ctx.principal,
                    issuer=ctx.scheme_id,
                    session=ctx.session_id,
                )
                (self.directory / ("ready-" + scheme)).touch()
                await barrier(self.directory / "start")
            result = await self.table(ctx.scheme_id).manage(ctx, data)
            if result.reported_effect == "EFFECT_OCCURRED":
                self.record("commit", **result.value)
            return result
        branch = self.objects[ctx.provider_object_id]
        if action == "discover":
            return self.table(ctx.scheme_id).discover(ctx, self.origins[ctx.provider_object_id])
        if action == "read":
            self.record("read", scheme=scheme, branch=branch)
            await self.pause("dispatch", ctx.provider_object_id)
            return ProviderResult(branch, "NO_EFFECT")
        raise ProviderFault("ACCESS_DENIED", "不支持的动作")

    def close(self, sid, obj):
        if self.provider.bound[sid]["name"] == "ns":
            return
        self.origins.pop(obj)
        branch = self.objects.pop(obj)
        self.record("close", obj=obj, branch=branch, scheme=self.provider.bound[sid]["name"])


async def serve():
    async with connect_worker(requires_ns_root=False, accept_fractal=True) as worker:
        host = Host(worker.configuration, worker.caller)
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
