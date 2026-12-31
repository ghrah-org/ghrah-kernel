# SPDX-License-Identifier: Apache-2.0
"""从真实进程验证同域、两次跨域、按代撤回及安装竞争。"""

import asyncio
import json
from dataclasses import asdict, replace
from unittest.mock import patch

import pytest
from _mechanism.bootstrap import open_service_chain
from _mechanism.contracts import mechanism_catalog
from _mechanism.fractal_service import SPEC
from test_service_chain import assert_clean

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel.fractal import rules


def options():
    records = mechanism_catalog().records
    sample = next(x for x in records if x.key == "agent")
    launches = [asdict(r) for r in records]
    for role in ["root", "module", "leaf", "old"]:
        launches.append(
            asdict(
                replace(
                    sample,
                    key=role,
                    kind=role,
                    module="_mechanism.fractal_service",
                    arguments=(),
                    configuration=json.dumps({"role": role}),
                )
            )
        )
    rows = []
    for source, key, target in [
        ("root", "local", "root"),
        ("root", "next", "module"),
        ("module", "child", "leaf"),
        ("root", "old", "old"),
    ]:
        derive = key == "next"
        rows.append(
            {
                "source": source,
                "key": key,
                "scheme": "tree",
                "target": target,
                "target_scheme": "tree",
                "contract": "tree/v1",
                "derive": derive,
                "actions": [] if derive else ["read"],
            }
        )
    return {"launches": launches, "fractal_read_v1": rows}


def test_reject_bad_selection():
    row = options()["fractal_read_v1"][0]
    full = [row | {"key": str(i)} for i in range(64)]
    assert len(rules(full)) == 64
    for invalid in [
        [*full, row],
        [row, row],
        [row | {"key": "a/b"}],
        [row | {"actions": ["read", "manage"]}],
        [row | {"actor": "x"}],
        *[
            [row | {"grants": g}]
            for g in (None, [], ["root"], ["a", "a"], [""], [str(i) for i in range(65)])
        ],
        [row | {"grants": ["a"]}, row | {"key": "other", "grants": ["a"]}],
    ]:
        with pytest.raises(ValueError):
            rules(invalid)


async def exercise():
    config = options()
    rows = config["fractal_read_v1"]
    rows.append({**rows[0], "key": "reserved", "grants": ["a-reserved"]})
    async with open_service_chain(assemble=False, host_options=config) as host:
        await host.start_service("names", "namespace")
        control, caller = host.control, host.observer
        refs = {}
        for name in ("root", "module", "leaf", "old"):
            service = await control.spawn(name, name, spawn_key=name)
            reg = await control.register(service["domain_id"], SPEC, "start")
            host.services[name] = reg
            refs[name] = reg["scheme_refs"]["tree"]
        await host.mount("/tree", host.services["root"], "tree")
        await caller.hello(host.observer_token, accept_fractal=True)
        await host.peer.hello(host.peer_token)
        assert caller.session["fractal_read_v1"] is True
        assert "fractal_read_v1" not in host.peer.session

        async def manage(name, **args):
            return await control.call(host.services[name]["scheme_handles"]["tree"], "manage", args)

        def bind(name, generation=1):
            return {**refs[name], "generation": generation}

        await manage(
            "root",
            targets={
                "next": bind("module"),
                "local": bind("root"),
                "old": bind("old"),
                "reserved": bind("root"),
            },
        )
        await manage("module", targets={"child": bind("leaf")})

        async def hop(base, key, generation=1, client=caller):
            derive = key == "next"
            receipt = await client.openat(
                base,
                key,
                generation=generation,
                contract="tree/v1",
                derive=derive,
                actions=[] if derive else ["read"],
            )
            return receipt["handle_id"]

        async def fails(call, code):
            with pytest.raises(RemoteError) as exc:
                await call
            assert exc.value.code == code, (exc.value, code)

        async def revoke(name, grant, generation=1):
            return await control.revoke(
                {
                    "type": "basis",
                    "scheme_id": refs[name]["scheme_id"],
                    "grant_id": grant,
                    "revision": generation,
                }
            )

        a, b = [await caller.open("/tree/" + k, actions=[]) for k in "ab"]
        with pytest.raises(ValueError):
            await hop("", "next")
        await fails(hop(a, "next", client=host.peer), "NOT_SUPPORTED")
        await fails(caller.open("next", base=a), "ACCESS_DENIED")
        await fails(hop(a, "undeclared"), "ACCESS_DENIED")
        # 来源直接回答 admitted 也无法绕过受管位置的内核预留。
        await fails(hop(a, "reserved"), "ACCESS_DENIED")
        await fails(hop(a, "old"), "NOT_SUPPORTED")
        await fails(hop(a, "next", 2), "STALE_REFERENCE")
        await fails(
            caller.openat(a, "local", generation=1, contract="tree/v1", actions=["manage"]),
            "ACCESS_DENIED",
        )
        local = await hop(a, "local")
        assert await caller.call(local, "read", {}) == "a"
        await fails(hop(local, "local"), "ACCESS_DENIED")
        # 仅撤副本不会触发提供者归还，最后一个句柄失效才需要。
        duplicate = (await caller.dup(local))["handle_id"]
        partial = await caller.revoke({"type": "handle", "handle": duplicate})
        assert partial["invalidated"] == 1 and partial["cleanup_pending"] is False
        await caller.close(duplicate)
        final = await caller.revoke({"type": "handle", "handle": local})
        assert final["invalidated"] == 1 and final["cleanup_pending"] is True
        await caller.close(local)
        with patch.object(caller.rpc, "exchange", wraps=caller.rpc.exchange) as wire:
            m = await hop(a, "next")
            c = await hop(m, "child")
        ops = [x.args[0]["op"] for x in wire.await_args_list]
        assert ops == ["open", "open"]
        await fails(caller.invoke(m, "read", {}), "ACCESS_DENIED")
        copy = (await caller.dup(c))["handle_id"]
        for handle in (a, m, c, copy):
            await fails(
                caller.dup(handle, target_session=host.peer.session["session_id"]),
                "ACCESS_DENIED",
            )
        await caller.close(m)
        await caller.close(a)
        assert await caller.call(c, "read", {}) == "a"
        n = await hop(b, "next")
        d = await hop(n, "child")
        await revoke("root", "a-next")
        await fails(caller.invoke(copy, "read", {}), "REVOKED")
        await fails(caller.invoke(c, "read", {}), "REVOKED")
        assert await caller.call(d, "read", {}) == "b"
        a = await caller.open("/tree/a", actions=[])
        await fails(hop(a, "next"), "REVOKED")
        await manage("root", targets={"next": bind("module", 2)})
        m = await hop(a, "next", 2)
        replacement = await hop(m, "child")
        assert await caller.call(replacement, "read", {}) == "a"
        await fails(caller.invoke(c, "read", {}), "REVOKED")
        await revoke("module", "a-child")
        await fails(caller.invoke(replacement, "read", {}), "REVOKED")
        assert await caller.call(d, "read", {}) == "b"
        await manage("root", targets={"next": bind("module")})
        for failure in ["INVALID_HANDLE", "REVOKED"]:
            temp = await hop(b, "next")
            counts = await manage("leaf", pause=True)
            pending = asyncio.create_task(hop(temp, "child"))
            async with asyncio.timeout(1):
                while not (await manage("leaf"))["waiting"]:
                    await asyncio.sleep(0.005)
            if failure == "INVALID_HANDLE":
                await caller.close(temp)
            else:
                await revoke("module", "b-child")
            await manage("leaf", pause=False)
            await fails(pending, failure)
            current = await manage("leaf")
            assert current["issued"] == counts["issued"] + 1
            assert current["read"] == counts["read"]
            assert current["closed"] >= counts["closed"] + 1
            if failure == "REVOKED":
                await caller.close(temp)
        await fails(caller.invoke(d, "read", {}), "REVOKED")
        await manage("module", targets={"child": bind("leaf", 2)})
        e = await hop(m, "child", 2)
        f = await hop(n, "child", 2)
        await manage("leaf", pause=True)
        invocation = await caller.invoke(e, "read", {})
        async with asyncio.timeout(2):
            while not (await manage("leaf"))["waiting"]:
                await asyncio.sleep(0.005)
        await revoke("leaf", "object-leaf")
        await manage("leaf", pause=False)
        receipt = await caller.wait(invocation)
        assert receipt.delivery_status == "REVOKED" and receipt.value is None
        await caller.close(invocation)
        await fails(caller.invoke(f, "read", {}), "REVOKED")
        for handle in (a, b, c, copy, d, e, f, m, n, replacement):
            await caller.close(handle)
        result = {}
        for name in ["root", "module", "leaf"]:
            counts = await manage(name)
            async with asyncio.timeout(1):
                while counts["issued"] != counts["closed"]:
                    await asyncio.sleep(0.01)
                    counts = await manage(name)
            result[name] = counts
        assert result["leaf"]["read"] == 5
    assert_clean(host)
    return {"during_read": receipt.delivery_status, "opens": ops, "clean": True, "counts": result}


def test_fractal_live():
    asyncio.run(exercise())
