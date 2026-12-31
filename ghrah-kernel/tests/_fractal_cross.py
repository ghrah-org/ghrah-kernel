# SPDX-License-Identifier: Apache-2.0
"""两种调用端分别连接两种末端服务。中间节点使用独立 Python 进程。"""

import json
import shutil
from pathlib import Path

from _mechanism.bootstrap import open_service_chain
from _mechanism.fractal_service import SPEC
from test_fractal_live import options
from test_service_chain import assert_clean


async def cross(node_leaf: bool) -> dict:
    """通过显式启动记录启动 Node，拒绝静默换回 Python。"""
    config = options()
    node = shutil.which("node")
    assert node
    worker = Path(__file__).resolve().parents[2] / "ghrah-kernel-node/tools/fractal-worker.mjs"
    leaf = next(row for row in config["launches"] if row["kind"] == "leaf")
    reader = {**leaf, "kind": "reader", "key": "reader"}
    config["launches"].append(reader)
    for record in [leaf, reader] if node_leaf else [reader]:
        record.update(
            executable=node,
            module=None,
            arguments=[str(worker)],
            configuration=json.dumps({"role": record["kind"]}),
        )
    async with open_service_chain(assemble=False, host_options=config) as host:
        await host.start_service("names", "namespace")
        ctl = host.control
        for name in ("root", "module", "leaf", "reader"):
            domain = await ctl.spawn(name, name, spawn_key=name)
            host.services[name] = await ctl.register(domain["domain_id"], SPEC, "test")
        await host.mount("/tree", host.services["root"], "tree")
        for name, key, target in (("root", "next", "module"), ("module", "child", "leaf")):
            ref = host.services[target]["scheme_refs"]["tree"]
            await ctl.call(
                host.services[name]["scheme_handles"]["tree"],
                "manage",
                {"targets": {key: {**ref, "generation": 1}}},
            )
        client = host.observer
        await client.hello(host.observer_token, accept_fractal=True)
        root = await client.open("/tree/b", actions=[])
        module = await client.openat(
            root, "next", generation=1, contract="tree/v1", actions=[], derive=True
        )
        child = await client.openat(
            module["handle_id"], "child", generation=1, contract="tree/v1", actions=["read"]
        )
        python_result = await client.call(child["handle_id"], "read", {})
        assert python_result == "b"
        for handle in (child["handle_id"], module["handle_id"], root):
            await client.close(handle)
        node_result = await ctl.call(
            host.services["reader"]["scheme_handles"]["tree"], "manage", {}
        )
        assert node_result == "a"
    assert_clean(host)
    return {"python": python_result, "node": node_result, "clean": True}
