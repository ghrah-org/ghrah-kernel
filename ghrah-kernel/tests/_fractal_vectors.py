# SPDX-License-Identifier: Apache-2.0
"""只读验收向量。校验输入和证据，不解释为已协商的线上协议。"""

import argparse
import hashlib
import json
from pathlib import Path

SHA256 = "b53eca9b557e3b6657edcda053c17dbfa7db44864cdcfba708938ce04ac18183"
SOURCE = Path(__file__).resolve().parents[2] / "contracts/kernel/fractal/v1.json"


def _unique(pairs: list[tuple]) -> dict:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("重复字段")
    return values


def load(path: Path) -> dict:
    """独立校验固定原文、场景身份和单跳约束。"""
    raw = path.read_bytes()
    data = json.loads(raw, object_pairs_hook=_unique)
    if (data["schema"], data["version"], data["profile"]) != (1, 1, "fractal-read"):
        raise ValueError("不支持的样本版本")
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("样本摘要不符")
    rows = data["cases"]
    if len(rows) != len({row["id"] for row in rows}) or len(data["abi"]) != 14:
        raise ValueError("场景重复或入口数量不符")
    for row in rows:
        ops = row["expected"]["entries"]
        if row["operation"] == "openat":
            hops = (
                0 if row["mode"] == "legacy" or not row["parent"] else 1 + ("next" in row["steps"])
            )
            if ops != ["open"] * hops:
                raise ValueError("派生次数不符")
        elif row["operation"] in {"mount", "admit"} and ops != ["invoke", "wait", "close"]:
            raise ValueError("管理调用未结算")
    return data


def verify_observation(case: dict, actual: dict) -> None:
    """比较实际轨迹，缺项、多余字段、布尔值冒充数量均失败。"""
    expected = case["expected"]
    if not isinstance(actual, dict) or actual.keys() != expected.keys():
        raise ValueError(f"{case['id']} 观测字段不全或多余")
    for key, value in expected.items():
        if type(actual[key]) is not type(value) or actual[key] != value:
            raise ValueError(f"{case['id']} 观测不符 {key}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    print(json.dumps([row["id"] for row in load(args.path)["cases"]]))
