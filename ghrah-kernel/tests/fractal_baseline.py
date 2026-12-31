# SPDX-License-Identifier: Apache-2.0
"""显式指定两个内核的旧行为对照。仅运行已有协议，不模拟分形成功。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

from _fractal_vectors import SHA256, load
from _kernel_artifact import verify
from _kernel_process import KernelTarget, digest, select_target
from _mechanism.bootstrap import open_service_chain
from test_service_chain import assert_clean

from ghrah_kernel.client import RemoteError

PARENT = "/scheme/agent/demo"
TARGET = "/scheme/ability/main"


async def _denied(call, expected: str) -> str:
    try:
        await call
    except RemoteError as exc:
        if exc.code == expected:
            return exc.code
        raise
    raise AssertionError(f"请求本应被拒绝 {expected}")


async def _probe(client, cases: dict) -> dict:
    parent = await client.open(PARENT, actions=["status"])
    if (await client.call(parent, "status", {}))["state"] != "idle":
        raise AssertionError("父资源不可用")
    results = {}
    for key, path in (("A-relative", "child"), ("A-absolute", TARGET)):
        expected = cases[key]["expected"]
        with patch.object(client.rpc, "exchange", wraps=client.rpc.exchange) as sent:
            reason = await _denied(client.open(path, base=parent), expected["result"])
        frames = [call.args[0] for call in sent.await_args_list]
        entries = [frame["op"] for frame in frames]
        if (
            entries != expected["entries"]
            or frames[0]["base"] != parent
            or frames[0]["path"] != path
        ):
            raise AssertionError("请求丢失父引用、转换目标或重试")
        results[key] = {"entries": entries, "result": reason}
    await client.close(parent)

    # 另有授权的命名根作对照，不把两条根授权记为关系接纳。
    root = client.session["ns_root_handle"]
    a, b = [(await client.dup(root))["handle_id"] for _ in range(2)]
    left, right = [await client.open(TARGET, base=h, actions=["identity"]) for h in (a, b)]
    before = await client.call(right, "identity", {})
    if await client.call(left, "identity", {}) != before:
        raise AssertionError("两支未指向同一服务")
    await client.revoke({"type": "handle", "handle": a})
    await _denied(client.invoke(left, "identity", {}), "REVOKED")
    if await client.call(right, "identity", {}) != before:
        raise AssertionError("独立授权受损")
    for handle in (left, right, a, b):
        await client.close(handle)
    return {"legacy_observations": results, "independent_roots": ["REVOKED", "live"]}


async def _run(target: KernelTarget, cases: dict) -> dict:
    with select_target(target):
        async with open_service_chain() as host:
            result = await _probe(host.observer, cases)
        assert_clean(host)
        if len(target.processes) != 1:
            raise AssertionError("需要一个受检内核进程")
        return {**result, "binary_sha256": target.sha256, "clean": True}


def main() -> None:
    """核对受信候选、绑定测量原件，再保存独立运行结果。"""
    if not __debug__:
        raise RuntimeError("验收要求启用断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vectors", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    cases = {case["id"]: case for case in load(args.vectors)["cases"]}
    binary = args.candidate.resolve() / "ghrah-kernel-rs"
    data = verify(binary, binary.parent / "receipt.json", args.receipt_sha256)
    result = {
        "vectors_sha256": SHA256,
        "rust_source": data["source"]["commit"],
        "python": asyncio.run(_run(KernelTarget(None, digest(Path(sys.executable))), cases)),
        "rust": asyncio.run(_run(KernelTarget(binary, data["binary"]["sha256"]), cases)),
        "untested": sorted(set(cases) - {"A-relative", "A-absolute"}),
        "fractal_read": "not_verified",
    }
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
