# SPDX-License-Identifier: Apache-2.0
"""在同一内核和调用会话内更换直接宿主，并核对三种时点的撤权。"""

import asyncio
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from _mechanism.bootstrap import open_service_chain
from _mechanism.fractal_service import SPEC
from _mechanism.liveness import barrier
from test_fractal_live import options
from test_references import denied
from test_service_chain import assert_clean


async def dynamic():
    with TemporaryDirectory() as folder:
        config = options()
        leaf = next(row for row in config["launches"] if row["key"] == "leaf")
        leaf["configuration"] = json.dumps({"role": "leaf", "gate": folder})
        async with open_service_chain(assemble=False, host_options=config, exit_ack=True) as host:
            result = await scenario(host, Path(folder))
        assert_clean(host)
        return {**result, "clean": True}


async def scenario(host, gate):
    caller, ctl = host.observer, host.control
    await host.start_service("names", "namespace")
    refs = {}
    events = []

    async def spawn(key, instance):
        record = await ctl.spawn(key, key, spawn_key=instance)
        reg = await ctl.register(record["domain_id"], SPEC, "initial")
        host.services[instance] = reg
        refs[instance] = reg["scheme_refs"]["tree"]
        return reg

    async def manage(name, **args):
        return await ctl.call(host.services[name]["scheme_handles"]["tree"], "manage", args)

    async def change(name, branch, generation, target=None):
        key = "next" if name == "root" else "child"
        data = {"branch": branch, "key": key, "generation": generation}
        if target:
            data["target"] = refs[target]
        return await manage(name, **data)

    async def detach(name, generation):
        await change(name, "a", generation)
        return time.monotonic_ns()

    async def revoke(name, generation, *, detached=None):
        if detached is None:
            detached = await detach(name, generation)
        key = "next" if name == "root" else "child"
        outcome = await ctl.revoke(
            {
                "type": "basis",
                "scheme_id": refs[name]["scheme_id"],
                "grant_id": "a-" + key,
                "revision": generation,
            }
        )
        assert outcome["revision"] == len(events) + 1
        assert type(outcome["invalidated"]) is int
        events.append(
            {
                "host": name,
                "generation": generation,
                "host_ack_ns": detached,
                "kernel_ack_ns": time.monotonic_ns(),
                **outcome,
            }
        )

    async def check_released(remaining):
        counts = await wait_leaf(lambda r: r["issued"] - r["closed"] == remaining)
        events[-1].update(cleanup_observed_ns=time.monotonic_ns(), live_leaf=remaining)
        return counts

    async def hop(base, key, generation=1):
        derive = key == "next"
        opened = await caller.openat(
            base,
            key,
            generation=generation,
            contract="tree/v1",
            derive=derive,
            actions=[] if derive else ["read"],
        )
        return opened["handle_id"]

    async def close(*handles):
        for handle in handles:
            await caller.close(handle)

    async def wait_leaf(condition):
        async with asyncio.timeout(3):
            while not condition(stats := await manage("leaf")):
                await asyncio.sleep(0.003)
            return stats

    await host.mount("/tree", await spawn("root", "root"), "tree")
    await caller.hello(host.observer_token, accept_fractal=True)
    a, b = [await caller.open("/tree/" + x, actions=[]) for x in "ab"]
    await denied(hop(a, "next"), "ACCESS_DENIED")
    await spawn("module", "first")
    await change("root", "a", 1, "first")
    await change("root", "b", 1, "first")
    m, n = await hop(a, "next"), await hop(b, "next")
    await denied(hop(m, "child"), "ACCESS_DENIED")
    await spawn("leaf", "leaf")
    await denied(hop(m, "child"), "ACCESS_DENIED")
    await change("first", "a", 1, "leaf")
    await denied(change("first", "a", 1, "leaf"), "STALE_REFERENCE")
    c = await hop(m, "child")
    await denied(hop(n, "child"), "ACCESS_DENIED")
    await change("first", "b", 1, "leaf")
    other = await hop(n, "child")
    assert await caller.call(c, "read", {}) == "a"

    # 真实占满服务的普通调用名额，第十七笔已入内核但尚未派发。
    held, refs_b = [], []
    try:
        for index in range(16):
            handle = await hop(n, "child")
            held.append(handle)
            refs_b.append(await caller.invoke(handle, "read", {"hold": index}))
        await asyncio.gather(*(barrier(gate / f"entered-{x}") for x in range(16)))
        queued = await caller.invoke(c, "read", {})
        await denied(caller.wait(queued, timeout_ms=20), "WAIT_TIMEOUT")
        await revoke("first", 1)
        before = await caller.wait(queued)
        assert before.settlement_state == before.delivery_status == "REVOKED"
        assert before.value is None and before.dispatch_fact == "NOT_DISPATCHED"
        await close(queued, c)
    finally:
        (gate / "release").touch()
    for ref in refs_b:
        assert (await caller.wait(ref)).value == "b"
    await close(*refs_b, *held)
    await check_released(1)
    assert (await manage("leaf"))["read"] == 17
    await change("first", "a", 2, "leaf")
    await denied(change("first", "a", 1), "STALE_REFERENCE")
    await denied(hop(m, "child", 1), "STALE_REFERENCE")

    # 目标已经分配了对象，未向内核交还新引用。
    baseline = await manage("leaf")
    await manage("leaf", pause=True)
    pending = asyncio.create_task(hop(m, "child", 2))
    observed = await wait_leaf(lambda r: r["waiting"])
    assert observed["issued"] == baseline["issued"] + 1
    await revoke("first", 2)
    await manage("leaf", pause=False)
    await denied(pending, "REVOKED")
    released = await check_released(1)
    assert released["closed"] == baseline["closed"] + 1
    assert released["read"] == baseline["read"]
    assert await caller.call(other, "read", {}) == "b"

    # 目标已收到调用，撤回上游而不撤回其他分支和公共目标。
    await change("first", "a", 3, "leaf")
    c = await hop(m, "child", 3)
    copy = (await caller.dup(c))["handle_id"]
    await manage("leaf", pause=True)
    reading = await caller.invoke(c, "read", {})
    await wait_leaf(lambda r: r["waiting"])
    await revoke("root", 1)
    await manage("leaf", pause=False)
    after = await caller.wait(reading)
    assert after.delivery_status == "REVOKED" and after.value is None
    assert after.dispatch_fact == "DISPATCHED"
    await denied(caller.invoke(copy, "read", {}), "REVOKED")
    await close(reading, copy, c, m)
    await check_released(1)
    assert await caller.call(other, "read", {}) == "b"

    # 复用现有根与叶。重启甲所在的中间宿主，另一个同名宿主持有独立来路。
    await spawn("module", "isolated")
    await change("root", "a", 2, "isolated")
    await change("isolated", "a", 1, "leaf")
    m = await hop(a, "next", 2)
    old = await hop(m, "child")
    saved = (await caller.dup(old))["handle_id"]
    await manage("leaf", pause=True)
    delayed = await caller.invoke(old, "read", {})
    await wait_leaf(lambda r: r["waiting"])
    # 宿主已接收撤回，但向内核提交的撤权延迟到新宿主接纳后。
    detached = await detach("isolated", 1)
    old_domain = refs["isolated"]["domain_id"]
    terminal = await ctl.kill(old_domain)
    assert terminal["reaped"]
    await ctl.close(host.services["isolated"]["scheme_handles"]["tree"])
    ack = await ctl.call(
        ctl.session["proc_handle"],
        "ack_exit",
        {"domain_id": old_domain, "service_key": "module", "spawn_key": "isolated"},
    )
    assert ack["confirmed"]
    await manage("leaf", pause=False)
    late = await caller.wait(delayed)
    assert late.value is None and late.delivery_status == "STALE_REFERENCE", late
    await close(delayed)
    await denied(caller.invoke(saved, "read", {}), "STALE_REFERENCE")
    await denied(hop(a, "next", 2), "STALE_REFERENCE")
    await spawn("module", "replacement")
    assert refs["replacement"]["domain_id"] != old_domain
    await denied(hop(a, "next", 2), "STALE_REFERENCE")
    await change("root", "a", 2)
    await change("root", "a", 3, "replacement")
    await denied(change("root", "a", 2), "STALE_REFERENCE")
    fresh = await hop(a, "next", 3)
    await denied(hop(fresh, "child"), "ACCESS_DENIED")
    await change("replacement", "a", 1, "leaf")
    child = await hop(fresh, "child")
    # 相同的局部标识与代次在新宿主下重新签发，旧宿主迟到撤回不能越界。
    await revoke("isolated", 1, detached=detached)
    await check_released(2)
    assert await caller.call(child, "read", {}) == "a"
    assert await caller.call(other, "read", {}) == "b"
    await denied(caller.invoke(old, "read", {}), "REVOKED")
    await close(a, b, n, m, old, saved, fresh, child, other)
    counts = await wait_leaf(lambda r: r["closed"] == r["issued"])
    assert counts["read"] == 23
    assert [event["cleanup_pending"] for event in events] == [True, False, True, True]
    return {
        "withdrawals": events,
        "before_dispatch": before.dispatch_fact,
        "released_late": released["closed"] - baseline["closed"],
        "during_dispatch": after.dispatch_fact,
        "during_restart": late.delivery_status,
        "old_domain": old_domain,
        "new_domain": refs["replacement"]["domain_id"],
        "leaf": counts,
    }


def test_dynamic():
    asyncio.run(dynamic())
