# SPDX-License-Identifier: Apache-2.0
"""使用受信原件和实际安装映像逐端核对局部派生与撤回。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from _fractal_cross import cross
from _fractal_vectors import SHA256, SOURCE, load
from _kernel_artifact import verify
from _kernel_process import KernelTarget, digest, select_target
from test_fractal_admission import contest, node_manager
from test_fractal_dynamic import dynamic
from test_fractal_live import exercise


def main() -> None:
    """独立检查双端，未运行的行为不从样本预期填充。"""
    if not __debug__:
        raise RuntimeError("验收要求启用断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    load(SOURCE)
    binary = args.candidate.resolve() / "ghrah-kernel-rs"
    receipt = verify(binary, binary.parent / "receipt.json", args.receipt_sha256)
    assert receipt["fractal_vectors_sha256"] == SHA256
    result = {"vectors_sha256": SHA256, "rust_source": receipt["source"]["commit"]}
    for name, target in (
        ("python", KernelTarget(None, digest(Path(sys.executable)))),
        ("rust", KernelTarget(binary, receipt["binary"]["sha256"])),
    ):
        with select_target(target):
            observation = asyncio.run(exercise())
            observation["admission"] = [asyncio.run(contest(n)) for n in (2, 1, 0)]
            observation["node_manager"] = asyncio.run(node_manager())
            observation["dynamic"] = asyncio.run(dynamic())
            observation["leaf_sdk"] = {
                lang: asyncio.run(cross(lang == "node")) for lang in ("python", "node")
            }
        assert len(target.processes) == 8
        result[name] = {"binary_sha256": target.sha256, **observation}
    # 实例编号与单调时钟只在各自的进程内有意义。对照可重复观测的业务结果。
    left, right = result["python"], result["rust"]
    for a, b in zip(left["admission"], right["admission"], strict=True):
        for key in ("free", "same_position", "accepted", "refused", "full", "final", "clean"):
            assert a[key] == b[key], key
    for key in ("during_read", "opens", "clean", "counts", "leaf_sdk", "node_manager"):
        assert left[key] == right[key], key
    for key in ("before_dispatch", "released_late", "during_dispatch", "during_restart", "leaf"):
        assert left["dynamic"][key] == right["dynamic"][key], key
    fields = ("host", "generation", "revision", "invalidated", "cleanup_pending", "live_leaf")
    for a, b in zip(left["dynamic"]["withdrawals"], right["dynamic"]["withdrawals"], strict=True):
        assert all(a[k] == b[k] for k in fields), (a, b)
    with args.out.open("x", encoding="utf8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
