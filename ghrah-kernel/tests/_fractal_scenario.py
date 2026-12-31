# SPDX-License-Identifier: Apache-2.0
"""按共同向量装配实际命名服务、直接宿主和目标进程。"""

import asyncio
import json
from contextvars import ContextVar
from dataclasses import asdict, replace
from unittest.mock import patch

from _mechanism.contracts import mechanism_catalog
from _mechanism.liveness import barrier
from _mechanism.vector_service import CONTRACTS, identities, specs

from ghrah_kernel.admission import AdmissionManager, discover
from ghrah_kernel.client import RemoteError


class Scenario:
    def __init__(self, case, relations, directory):
        self.case = case
        self.edges = {(r["source"], r["branch"], r["key"]): r for r in relations}
        self.directory = directory
        self.log = directory / "events"
        self.log.touch()
        self.groups = {
            "namespace": ["ns"],
            "root": ["root"],
            "module": ["module"],
            "leaf": ["leaf"],
        }
        if case["group"] == "B":
            self.groups = {"namespace": ["ns"], "local": ["root", "module", "leaf"]}
        self.handles = {}
        self.refs = {}
        self.admitted = {}
        self.held = set()
        self.trace = []
        self.revocations = []
        self.facts = {}
        self.installed = []
        self.result = None

    def events(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def config(self):
        base = next(r for r in mechanism_catalog().records if r.key == "agent")
        services = {name: key for key, names in self.groups.items() for name in names}
        launches = []
        for key, names in self.groups.items():
            data = {
                "directory": str(self.directory),
                "names": names,
                "candidates": [r for r in self.edges.values() if r["source"] in names],
                "depth": {"A": self.case["depth_left"], "B": 2},
            }
            launches.append(
                asdict(
                    replace(
                        base,
                        key=key,
                        kind=key,
                        arguments=(),
                        module="_mechanism.vector_service",
                        configuration=json.dumps(data),
                    )
                )
            )
        rules = {}
        for (source, _, key), edge in self.edges.items():
            target = edge["target"]
            derive = edge["rights"] == ["derive"]
            rules[source, key] = {
                "source": services[source],
                "scheme": source,
                "key": key,
                "target": services[target],
                "target_scheme": target,
                "contract": CONTRACTS[target],
                "actions": [] if derive else edge["rights"],
                "derive": derive,
                "grants": [
                    r["basis"]
                    for r in self.edges.values()
                    if (r["source"], r["key"]) == (source, key)
                ],
            }
        return {
            "launches": launches,
            "fractal_read_v1": list(rules.values()),
            "identities": identities().to_dict(),
        }

    def manager(self, source, branch, key):
        return AdmissionManager(
            self.ctl,
            self.handles[source],
            self.refs[source]["scheme_id"],
            branch,
            key,
            self.edges[source, branch, key]["basis"],
        )

    async def bind_edge(self, source, branch, key, op, generation=1):
        edge = self.edges[source, branch, key]
        receipt = await self.manager(source, branch, key).admit(
            op,
            self.refs[edge["target"]],
            generation,
            upstream=self.admitted.get(("root", branch, "branch")) if source == "module" else None,
        )
        self.admitted[source, branch, key] = receipt
        return receipt

    def binding(self, path, op):
        return {
            "scope": "mechanism",
            "operation_id": op,
            "changes": [
                {
                    "path": path,
                    "revision": None,
                    "target": {"namespace_id": "local", **self.refs["root"]},
                }
            ],
        }

    async def setup(self, host):
        case = self.case
        self.ctl, self.reader = host.control, host.observer
        for key, names in self.groups.items():
            domain = await self.ctl.spawn(key, key, spawn_key=key)
            reg = await self.ctl.register(domain["domain_id"], specs(names), "register")
            self.refs.update(reg["scheme_refs"])
            self.handles.update(reg["scheme_handles"])
        assert (self.refs["root"]["domain_id"] == self.refs["leaf"]["domain_id"]) == (
            case["group"] == "B"
        )
        await self.ctl.call(self.handles["ns"], "replace_bindings", self.binding("/tree", "setup"))
        await self.reader.hello(host.observer_token, accept_fractal=case["mode"] == "enabled")
        self.enabled = self.reader.session.get("fractal_read_v1") is True
        assert self.enabled == (case["mode"] == "enabled")
        assert self.reader.session["resolution_scope"] == "mechanism" and case["scope"] == "local"
        self.a = await self.root(case["origin"])
        self.b = await self.root("B")
        self.peer = self.b
        # 两跳用例的旁支也经过两跳。单跳用例直接接入同一末端。
        keys = (
            [("root", "branch"), ("module", "child")]
            if "next" in case["steps"]
            else [("root", "child")]
        )
        if self.enabled:
            for source, key in keys:
                await self.bind_edge(source, "B", key, "peer-" + key)
                self.peer = await self.open_edge(self.peer, source, key, "B")
            if case["operation"] == "openat":
                for source, key in (
                    keys if "next" in case["steps"] else [("root", case["selector"])]
                ):
                    if (source, "A", key) in self.edges:
                        await self.bind_edge(source, "A", key, "initial-" + key)
        self.parent = self.a if case["parent"] else None
        if case["parent"] == "leaf":
            self.parent = await self.open_edge(self.a, "root", "child", "A")
        self.start = len(self.events())

    async def root(self, branch):
        reply = await self.reader.open_receipt(
            "/tree/" + branch, actions=["read", "manage", "discover"]
        )
        assert reply["basis"][2] == self.case["parent_generation"]
        handle = reply["handle_id"]
        self.held.add(handle)
        return handle

    async def close(self, handle):
        await self.reader.close(handle)
        self.held.remove(handle)

    async def open_edge(self, base, source, key, branch, generation=1):
        edge = self.edges[source, branch, key]
        derive = edge["rights"] == ["derive"]
        response = await self.reader.openat(
            base,
            key,
            generation=generation,
            contract=CONTRACTS[edge["target"]],
            actions=[] if derive else edge["rights"],
            derive=derive,
        )
        assert all(response[k] == v for k, v in self.refs[edge["target"]].items())
        self.held.add(response["handle_id"])
        return response["handle_id"]

    async def observe(self, client, call):
        # 按 SDK 调用上下文区分被测入口和并发注入的父关闭，子任务继承同一上下文。
        active = ContextVar("observing", default=False)
        exchange = client.rpc.exchange
        fields = (
            "op",
            "handle",
            "action",
            "base",
            "path",
            "fractal_read_v1",
            "invocation",
            "reference",
        )

        async def capture(meta, *args, **kwargs):
            record = {k: meta[k] for k in fields if k in meta}
            if active.get():
                self.trace.append(record)
            else:
                self.facts.setdefault("concurrent", []).append(record)
            return await exchange(meta, *args, **kwargs)

        with patch.object(client.rpc, "exchange", capture):
            token = active.set(True)
            try:
                return await call
            finally:
                active.reset(token)

    def basis(self, scheme, grant, revision=1):
        return {
            "type": "basis",
            "scheme_id": self.refs[scheme]["scheme_id"],
            "grant_id": grant,
            "revision": revision,
        }

    async def revoke(self, source, key):
        report = await self.manager(source, "A", key).withdraw("stop-" + key, 1)
        self.revocations.append(report)
        selector = report["selector"]
        repeat = await self.ctl.revoke(selector)
        assert repeat == {
            "revision": report["revision"],
            "invalidated": 0,
            "cleanup_pending": False,
        }

    async def inspect(self):
        if not self.enabled or self.parent is None:
            return False
        try:
            view = await discover(self.reader, self.parent)
        except RemoteError as exc:
            assert exc.code == "ACCESS_DENIED"
            return False
        self.facts["view"] = view
        if self.case["operation"] == "admit":
            return view["management"] == self.case["contract"]
        return self.case["selector"].split("/")[0] in view["keys"]

    async def mount(self):
        case = self.case
        path = "/" + case["selector"]
        request = self.binding(path, case["operation_id"])
        receipt = await self.observe(
            self.ctl, self.ctl.call(self.handles["ns"], "replace_bindings", request)
        )
        assert receipt == {"revisions": {path: case["expected_generation"]}}
        ref = await self.reader.open("/", actions=["inspect"])
        self.held.add(ref)
        self.visible = path in (await self.reader.call(ref, "inspect", {}))["paths"]
        assert case["contract"] == CONTRACTS["ns"]
        self.facts["binding"] = receipt
        self.operation = "mount"
        self.result = "bound"

    async def admit(self):
        case = self.case
        self.operation = "admit"
        self.visible = await self.inspect()
        op = case["operation_id"]
        key = case["selector"]
        manager = self.manager("root", case["origin"], key)
        data = {
            "task": "admit",
            "branch": case["origin"],
            "key": key,
            "operation_id": op,
            "generation": case["expected_generation"],
            **self.refs["leaf"],
        }
        if case["fault"] == "revocation-capacity":
            # 255 条实际墓碑，已有 B 许可预留最后一个名额。
            for i in range(255):
                report = await self.ctl.revoke(self.basis("root", f"other-{i}"))
                assert report["revision"] == i + 1 and not report["cleanup_pending"]
            stats = await self.ctl.stats()
            self.facts["capacity"] = {k: v for k, v in stats.items() if k.startswith("revocation_")}
            assert stats["revocation_slots"] == 256 and stats["revocation_reservations"] == 1
            assert stats["revocation_tombstones"] == 255
        if case["fault"] == "lost-receipt":
            invocation = await self.ctl.invoke(self.handles["root"], "manage", data)
            # 不领取原结果，等独立提供端记录提交后丢弃调用。
            async with asyncio.timeout(3):
                while not any(e.get("operation_id") == op for e in self.events()):
                    await asyncio.sleep(0.003)
            await self.ctl.close(invocation)
            data = {"task": "lookup", "operation_id": op}
        client = self.ctl
        if case["actor"] != "manager":
            client = self.reader
            manager = replace(manager, client=client, handle=self.a)
        try:
            request = (
                manager.lookup(op)
                if data["task"] == "lookup"
                else manager.admit(op, self.refs["leaf"], case["expected_generation"])
            )
            reply = await self.observe(client, request)
        except RemoteError as exc:
            assert exc.receipt and exc.receipt.dispatch_fact == "DISPATCHED"
            self.result = {"ACCESS_DENIED": "denied", "QUOTA_EXCEEDED": "exhausted"}[exc.code]
            self.facts["error"] = exc.code
            assert (
                self.case["selector"]
                not in (await self.reader.call(self.a, "discover", {}))["keys"]
            )
        else:
            commits = [e for e in self.events() if e.get("operation_id") == op]
            assert commits == [{"event": "commit", **reply}] and reply["operation_id"] == op
            assert (
                reply["generation"] == case["expected_generation"]
                and reply["scheme_id"] == self.refs["leaf"]["scheme_id"]
            )
            self.facts["receipt"] = reply
            self.result = "original-receipt" if data["task"] == "lookup" else "admitted"

    async def quota_check(self):
        # 接纳被拒后，既有关系仍可撤回。再增加不同许可号必须由真实内核拒绝。
        receipt = await self.manager("root", "B", "child").withdraw("stop-B", 1)
        assert receipt["revision"] == 256 and receipt["cleanup_pending"]
        self.facts["reserved"] = receipt
        try:
            await self.reader.call(self.peer, "read", {})
        except RemoteError as exc:
            assert exc.code == "REVOKED"
        else:
            raise AssertionError("预留名额未阻断已有许可")
        try:
            await self.ctl.revoke(self.basis("root", "overflow"))
        except RemoteError as exc:
            assert exc.code == "QUOTA_EXCEEDED"
            self.facts["overflow"] = exc.code
        else:
            raise AssertionError("超额撤权意外成功")

    async def select(self, key, base, intermediate):
        case = self.case
        if case["operation"] == "open":
            self.operation = "open"
            request = self.reader.open_receipt(key, base=base, actions=case["actions"])
        else:
            self.operation = "openat"
            derive = intermediate or case["actions"] == ["derive"]
            request = self.reader.openat(
                base,
                key,
                generation=case["expected_generation"],
                contract=CONTRACTS["module"] if intermediate else case["contract"],
                actions=[] if derive else case["actions"],
                derive=derive,
            )
        try:
            reply = await self.observe(self.reader, request)
        except ValueError:
            assert base is None and not self.trace
            self.result = "invalid-parent"
            return None
        except RemoteError as exc:
            self.facts["error"] = exc.code
            self.result = (
                exc.code
                if case["operation"] == "open"
                else {
                    "NOT_SUPPORTED": "unsupported",
                    "ACCESS_DENIED": "denied",
                    "INVALID_HANDLE": "closed",
                    "REVOKED": "revoked",
                    "STALE_REFERENCE": "stale",
                    "QUOTA_EXCEEDED": "exhausted",
                }[exc.code]
            )
            return None
        self.installed.append(reply)
        self.held.add(reply["handle_id"])
        return reply["handle_id"]

    async def selection(self):
        case = self.case
        steps = case["steps"]
        if "close-all" in steps:
            old = await self.open_edge(self.a, "root", "child", "A")
            await self.close(old)
            await self.close(self.a)
            await self.revoke("root", "child")
            assert self.revocations[-1]["invalidated"] == 0
            assert not self.revocations[-1]["cleanup_pending"]
            self.parent = await self.root("A")
            self.start = len(self.events())
        self.visible = await self.inspect()
        if "replace" in steps:
            generation = self.facts["view"]["keys"][case["selector"]]
            await self.manager("root", "A", case["selector"]).withdraw("before-replace", generation)
            await self.bind_edge("root", "A", case["selector"], "replace", generation + 1)
        parts = case["selector"].split("/") if "next" in steps else [case["selector"]]
        base = self.parent
        for index, key in enumerate(parts):
            intermediate = index < len(parts) - 1
            if not intermediate and case["fault"] in ("before-install", "second-before-install"):
                (self.directory / "install").touch()
                pending = asyncio.create_task(self.select(key, base, False))
                try:
                    await barrier(self.directory / "waiting")
                    if "close-parent" in steps:
                        await self.close(base)
                    else:
                        await self.revoke("root", key)
                finally:
                    (self.directory / "resume").touch()
                await pending
                return
            base = await self.select(key, base, intermediate)
            if base is None:
                return
            target = "module" if key == "branch" else "leaf"
            assert all(self.installed[-1][k] == v for k, v in self.refs[target].items())
        if case["fault"] == "after-dispatch":
            (self.directory / "dispatch").touch()
            call = await self.reader.invoke(base, "read", {})
            try:
                await barrier(self.directory / "waiting")
                await self.revoke("root", parts[0])
            finally:
                (self.directory / "resume").touch()
            reply = await self.reader.wait(call)
            await self.reader.close(call)
            assert (
                reply.dispatch_fact == "DISPATCHED"
                and reply.delivery_status == "REVOKED"
                and reply.value is None
            )
            self.facts["delivery"] = reply.delivery_status
            self.result = "discarded"
            return
        if "close-parent" in steps:
            await self.close(self.a)
        if "revoke-child" in steps:
            await self.revoke("module", parts[-1])
        if "revoke-parent" in steps and "close-all" not in steps:
            await self.revoke("root", parts[0])
        if "revoke-target" in steps:
            selector = self.basis("leaf", "object-leaf")
            self.revocations.append({"selector": selector, **await self.ctl.revoke(selector)})
        if "rebind" in steps:
            await self.bind_edge("root", "A", "child", "renew", 2)
        if "read" in steps or "read-old" in steps:
            try:
                value = await self.reader.call(base, "read", {})
            except RemoteError as exc:
                self.facts["error"] = exc.code
                self.result = {"REVOKED": "revoked", "ACCESS_DENIED": "denied"}[exc.code]
            else:
                assert value == case["origin"]
                self.result = "ok"

    async def run(self, host):
        await self.setup(host)
        case = self.case
        method = {
            "mount": self.mount,
            "admit": self.admit,
            "open": self.selection,
            "openat": self.selection,
        }[case["operation"]]
        await method()
        during = self.events()[self.start :]
        assert self.result
        if self.revocations:
            assert all(type(r["cleanup_pending"]) is bool for r in self.revocations)
        if method == self.selection:
            assert not any(e["event"] == "namespace" for e in during)
        blocked = {e["obj"] for e in during if e["event"] == "blocked" and e["phase"] == "install"}
        closed = {e["obj"] for e in during if e["event"] == "close"}
        late = blocked & closed
        for receipt in self.revocations:
            assert receipt["cleanup_pending"] is bool(self.installed)
        try:
            peer_live = await self.reader.call(self.peer, "read", {}) == "B"
            assert peer_live
        except RemoteError as exc:
            assert exc.code == "REVOKED"
            peer_live = False
        if "rebind" in case["steps"]:
            fresh = await self.open_edge(self.a, "root", "child", "A", 2)
            assert await self.reader.call(fresh, "read", {}) == "A"
        if case["fault"] == "revocation-capacity":
            await self.quota_check()
        for handle in list(self.held):
            await self.close(handle)
        async with asyncio.timeout(3):
            while True:
                events = self.events()
                if sorted(e["obj"] for e in events if e["event"] == "issue") == sorted(
                    e["obj"] for e in events if e["event"] == "close"
                ):
                    break
                await asyncio.sleep(0.003)
        actual = {
            "entries": [e["op"] for e in self.trace],
            "visible": self.visible,
            "resolved": any(e["event"] == "target" for e in during),
            "installed": bool(self.installed),
            "dispatches": sum(e["event"] == "read" for e in during),
            "released_late": len(late),
            "peer_live": peer_live,
            "result": self.result,
            "entries_for": self.operation,
        }
        return {
            "actual": actual,
            "trace": self.trace,
            "installed": self.installed,
            "revocations": self.revocations,
            "facts": self.facts,
            "refs": self.refs,
            "events": events,
            "window": [self.start, self.start + len(during)],
        }
