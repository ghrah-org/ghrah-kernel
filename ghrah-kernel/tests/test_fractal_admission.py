# SPDX-License-Identifier: Apache-2.0
"""两名实际管理者在两个独立签发域前同时争用内核剩余名额。"""

import asyncio
import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from _fractal_scenario import Scenario
from _fractal_vectors import SOURCE, load
from _mechanism.bootstrap import open_service_chain
from _mechanism.contracts import OBSERVER
from _mechanism.fractal_service import SPEC
from _mechanism.liveness import barrier
from test_references import denied
from test_service_chain import assert_clean

from ghrah_kernel.admission import discover
from ghrah_kernel.client import RemoteError


async def contest(free):
    doc = load(SOURCE)
    case = next(r for r in doc["cases"] if r["id"] == "C-lookup")
    with TemporaryDirectory() as folder:
        s = Scenario(case, doc["relations"], Path(folder))
        config = s.config()
        for row in config["launches"]:
            row["configuration"] = json.dumps({**json.loads(row["configuration"]), "contest": True})
        async with open_service_chain(assemble=False, host_options=config) as host:
            await s.setup(host)
            result = await race(s, host, free)
        assert_clean(host)
        return {**result, "clean": True}


async def race(s, host, free):
    ctl = host.control
    await host.peer.hello(host.peer_token, accept_fractal=True)
    handle = await host.peer.open("/tree/manager", actions=["manage"])
    root = replace(s.manager("root", "A", "child"), client=host.peer, handle=handle)
    module = s.manager("module", "A", "child")
    # 不同管理对象先同时更新同一位置，只能有一笔提交。
    direct = s.manager("root", "A", "branch")
    delegated = replace(direct, client=host.peer, handle=handle)
    initial = await asyncio.gather(
        direct.admit("upstream", s.refs["module"], 1),
        delegated.admit("upstream", s.refs["module"], 1),
        return_exceptions=True,
    )
    [upstream] = [r for r in initial if isinstance(r, dict)]
    [conflict] = [r for r in initial if isinstance(r, RemoteError)]
    assert conflict.code == "STALE_REFERENCE"
    s.admitted["root", "A", "branch"] = upstream
    assert len([e for e in s.events() if e.get("operation_id") == "upstream"]) == 1
    mid = await s.open_edge(s.a, "root", "branch", "A")
    leaf = s.refs["leaf"]

    async def usage():
        stats = await ctl.stats()
        return {
            k.removeprefix("revocation_"): v
            for k, v in stats.items()
            if k.startswith("revocation_")
        }

    # 同一普通主体的读取对象没有管理资格。管理对象也不能越过宿主占位或撤权。
    await denied(replace(root, client=s.reader, handle=s.a).lookup("upstream"), "ACCESS_DENIED")
    await denied(host.peer.revoke({"type": "reserve_basis"}), "ACCESS_DENIED")
    await denied(host.peer.revoke(s.basis("root", "A-child")), "ACCESS_DENIED")
    await denied(root.admit("wrong", s.refs["module"], 1), "ACCESS_DENIED")
    await denied(root.admit("stale", {**leaf, "domain_id": "missing"}, 1), "STALE_REFERENCE")
    await denied(root.admit("future", leaf, 2), "STALE_REFERENCE")
    assert (await usage()) == {"slots": 2, "revision": 0, "tombstones": 0, "reservations": 2}
    for i in range(254 - free):
        await ctl.revoke(s.basis("leaf", f"other-{i}"))
    before = await usage()
    assert before["slots"] == 256 - free

    tasks = [
        asyncio.create_task(root.admit("race", leaf, 1)),
        asyncio.create_task(module.admit("race", leaf, 1, upstream=upstream)),
    ]
    try:
        await asyncio.gather(*(barrier(s.directory / ("ready-" + k)) for k in ("root", "module")))
        contenders = [e for e in s.events() if e["event"] == "contender"]
        assert len(contenders) == 2 and all(
            len({c[k] for c in contenders}) == 2 for k in ("principal", "session", "issuer")
        )
        assert not any(t.done() for t in tasks)
    finally:
        (s.directory / "start").touch()
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    full = await usage()
    assert full == {**before, "slots": 256, "reservations": 2 + free}
    await denied(ctl.revoke(s.basis("root", "overflow")), "QUOTA_EXCEEDED")
    await denied(ctl.revoke({"type": "domain", "domain_id": leaf["domain_id"]}), "QUOTA_EXCEEDED")
    assert await usage() == full

    winners = {}
    refused = []
    for name, manager, parent, outcome in zip(
        ("root", "module"), (root, module), (s.a, mid), outcomes, strict=True
    ):
        if isinstance(outcome, RemoteError):
            assert outcome.code == "QUOTA_EXCEEDED"
            await denied(manager.lookup("race"), "NOT_FOUND")
            await denied(s.open_edge(parent, name, "child", "A"), "ACCESS_DENIED")
            refused.append(name)
        else:
            assert isinstance(outcome, dict), repr(outcome)
            assert await manager.lookup("race") == outcome
            assert (
                await manager.admit(
                    "race", leaf, 1, upstream=upstream if name == "module" else None
                )
                == outcome
            )
            await denied(
                manager.admit("race", leaf, 2, upstream=upstream if name == "module" else None),
                "INVALID_ARGUMENT",
            )
            winners[name] = await s.open_edge(parent, name, "child", "A")
            assert await s.reader.call(winners[name], "read", {}) == "A"
    assert len(winners) == free and len(refused) == 2 - free
    assert ("child" in (await discover(s.reader, s.a))["keys"]) == ("root" in winners)
    assert await usage() == full
    withdrawals = []
    for name, reference in winners.items():
        m = s.manager(name, "A", "child")
        await denied(m.withdraw("future", 2), "STALE_REFERENCE")
        result = await m.withdraw("stop", 1)
        assert result["cleanup_pending"] and result["invalidated"] == 1
        withdrawals.append(result)
        await denied(s.reader.call(reference, "read", {}), "REVOKED")
        assert await s.reader.call(s.peer, "read", {}) == "B"
        # 已满时只允许同一许可换代。迟到的旧撤权不得删除新代预留。
        await s.bind_edge(name, "A", "child", "new", 2)
        assert not (await m.withdraw("stop", 1))["cleanup_pending"]
        new = await s.open_edge(s.a if name == "root" else mid, name, "child", "A", 2)
        assert await s.reader.call(new, "read", {}) == "A"
        withdrawals.append(await m.withdraw("stop-new", 2))
        await denied(s.reader.call(new, "read", {}), "REVOKED")
    for branch, key in (("A", "branch"), ("B", "child")):
        withdrawals.append(await s.manager("root", branch, key).withdraw("last-" + key, 1))
    await denied(s.reader.call(s.peer, "read", {}), "REVOKED")
    final = await usage()
    assert final == {"slots": 256, "reservations": 0, "tombstones": 256, "revision": 256 + free}
    await host.peer.close(handle)
    for item in list(s.held):
        await s.close(item)
    return {
        "free": free,
        "contenders": contenders,
        "same_position": ["admitted", conflict.code],
        "before": before,
        "full": full,
        "winners": list(winners),
        "accepted": len(winners),
        "refused": len(refused),
        "withdrawals": withdrawals,
        "final": final,
    }


@pytest.mark.parametrize("free", [2, 1, 0])
def test_concurrent_admission(free):
    asyncio.run(contest(free))


async def node_manager():
    """真实 Node 会话经受限管理对象提交、查证、发现和读取，再由引导方撤回。"""
    doc = load(SOURCE)
    case = next(row for row in doc["cases"] if row["id"] == "C-lookup")
    with TemporaryDirectory() as folder:
        s = Scenario(case, doc["relations"], Path(folder))
        config = s.config()
        root = next(row for row in config["launches"] if row["key"] == "root")
        root["configuration"] = json.dumps({**json.loads(root["configuration"]), "contest": True})
        worker = Path(__file__).resolve().parents[2] / "ghrah-kernel-node/tools/fractal-worker.mjs"
        node = shutil.which("node")
        assert node
        config["launches"].append(
            {
                **root,
                "kind": "manager",
                "key": "manager",
                "binding": {**root["binding"], "principal": OBSERVER},
                "executable": node,
                "module": None,
                "arguments": [str(worker)],
                "configuration": json.dumps({"role": "manager"}),
            }
        )
        async with open_service_chain(assemble=False, host_options=config) as host:
            await s.setup(host)
            domain = await s.ctl.spawn("manager", "manager", spawn_key="manager")
            reg = await s.ctl.register(domain["domain_id"], SPEC, "initial")
            result = await s.ctl.call(
                reg["scheme_handles"]["tree"],
                "manage",
                {"issuer": s.refs["root"]["scheme_id"], "target": s.refs["leaf"]},
            )
            assert result["value"] == "A" and result["view"]["keys"] == {"child": 1}
            assert result["view"] == await discover(s.reader, s.a)
            manager = s.manager("root", "A", "child")
            await denied(manager.lookup("node"), "NOT_FOUND")
            await manager.withdraw("node-stop", 1)
            assert not (await discover(s.reader, s.a))["keys"]
            await denied(s.open_edge(s.a, "root", "child", "A"), "REVOKED")
            for item in list(s.held):
                await s.close(item)
        assert_clean(host)
        return {**result, "clean": True}
