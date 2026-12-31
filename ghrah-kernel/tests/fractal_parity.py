# SPDX-License-Identifier: Apache-2.0
"""逐例独立启动双内核，执行器不接收预期。只签收完整、无跳过且逐字段相符的结果。"""

import argparse
import asyncio
import json
import sys
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory

from _fractal_scenario import Scenario
from _fractal_vectors import SHA256, SOURCE, load, verify_observation
from _kernel_artifact import verify
from _kernel_process import KernelTarget, digest, select_target
from _mechanism.bootstrap import open_service_chain
from kernel_parity import _tree
from test_service_chain import assert_clean

import ghrah_kernel


async def execute(case, relations, target):
    with TemporaryDirectory() as directory, select_target(target):
        scenario = Scenario(case, relations, Path(directory))
        async with open_service_chain(assemble=False, host_options=scenario.config()) as host:
            result = await scenario.run(host)
        assert_clean(host)
        assert len(target.processes) == 1
        return {**result, "process": target.processes[0], "clean": True}


def fingerprints():
    """同时绑定正在执行的 Python 包和进程夹具，兼容独立安装的 wheel。"""
    package = Path(ghrah_kernel.__file__).resolve().parent
    return {
        "python_package_sha256": _tree(package, "*.py"),
        "tests_sha256": _tree(Path(__file__).resolve().parent, "*.py"),
        "python_binary_sha256": digest(Path(sys.executable)),
    }


def withdrawals(result):
    """不同实例号互不比较，回执与撤回的逻辑许可逐项一致。"""
    return [
        (
            r["selector"]["grant_id"],
            r["selector"]["revision"],
            r["revision"],
            r["invalidated"],
            r["cleanup_pending"],
        )
        for r in result["revocations"]
    ]


def main():
    """命令行验收。保留失败的原始轨迹和异常位置。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if not __debug__ or sys.platform != "linux":
        parser.error("须在 Linux 启用断言")
    doc = load(SOURCE)
    binary = args.candidate.absolute() / "ghrah-kernel-rs"
    receipt = binary.parent / "receipt.json"
    build = verify(binary, receipt, args.receipt_sha256)
    assert (
        build["fractal_vectors_sha256"] == SHA256 and build["vectors_sha256"] == doc["base_sha256"]
    )
    sources = fingerprints()
    data = {
        **sources,
        "vectors_sha256": SHA256,
        "rust_source": build["source"]["commit"],
        "receipt_sha256": args.receipt_sha256,
        "cases": {},
    }
    args.out.mkdir(exist_ok=False)
    for row in doc["cases"]:
        case = dict(row)
        expected = case.pop("expected")
        record = {"input": case, "expected": expected}
        data["cases"][case["id"]] = record
        for name, path, sha in (
            ("python", None, sources["python_binary_sha256"]),
            ("rust", binary, build["binary"]["sha256"]),
        ):
            try:
                result = asyncio.run(execute(case, doc["relations"], KernelTarget(path, sha)))
                record[name] = result
                verify_observation(row, result["actual"])
                result["passed"] = True
            except Exception:
                record.setdefault(name, {})["error"] = traceback.format_exc()
                print(case["id"], name, record[name]["error"], flush=True)
        record["passed"] = all(record[b].get("passed") for b in ("python", "rust"))
        if record["passed"]:
            record["passed"] = withdrawals(record["python"]) == withdrawals(record["rust"])
            if not record["passed"]:
                record["error"] = "撤权回执不一致"
        print(case["id"], record["passed"], flush=True)
        (args.out / (case["id"] + ".json")).write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n"
        )
    assert sources == fingerprints()
    assert build == verify(binary, receipt, args.receipt_sha256) and doc == load(SOURCE)
    passed = sum(row["passed"] for row in data["cases"].values())
    data["passed"] = passed
    (args.out / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print(f"{passed}/26")
    return int(passed != 26)


if __name__ == "__main__":
    sys.exit(main())
