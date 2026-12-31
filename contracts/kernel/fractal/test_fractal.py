# SPDX-License-Identifier: Apache-2.0
"""两套读取器独立判读同一份离线契约，正例不等同于运行时已支持。"""

import json
import subprocess
import sys

import pytest
from _fractal_vectors import SOURCE, load, verify_observation
from ghrah_kernel.abi import ABI_ENTRIES

ROOT = SOURCE.parents[3]
READERS = [
    [sys.executable, "-IB", ROOT / "ghrah-kernel/tests/_fractal_vectors.py"],
    ["node", ROOT / "ghrah-kernel-node/tools/fractal.mjs"],
]


def test_contract():
    data = load(SOURCE)
    assert data["abi"] == list(ABI_ENTRIES)
    assert {item["group"] for item in data["cases"]} == {"A", "B", "C"}
    for reader in READERS:
        result = subprocess.run([*reader, SOURCE], check=True, capture_output=True)
        assert json.loads(result.stdout) == [row["id"] for row in data["cases"]]


@pytest.mark.parametrize("reader", READERS)
def test_invalid_input(tmp_path, reader):
    path = tmp_path / "test.json"
    raw = SOURCE.read_bytes()
    for item in (
        None,
        raw[:-10],
        raw.replace(b'"version": 1', b'"version": 2'),
        raw.replace(b'"schema": 1', b'"schema": 1, "schema": 1'),
        raw.replace(b'"schema": 1', b'"schema": 1, "extra": 1'),
        raw.replace(b"B-single", b"B-stale"),
        raw.replace(b'"entries": ["open"]', b'"entries": ["open","open","close"]'),
        raw.replace(b'"revoked"', b'"ok"'),
    ):
        if item is not None:
            assert item != raw
            path.write_bytes(item)
        result = subprocess.run([*reader, path], capture_output=True)
        assert result.returncode != 0


def test_wrong_observation():
    cases = {row["id"]: row for row in load(SOURCE)["cases"]}
    for key, changes in (
        ("B-single", {"entries": ["open", "open", "close"]}),
        ("B-stale", {"installed": True}),
        ("B-before-close", {"released_late": 0}),
        ("C-child", {"peer_live": False}),
        ("C-late", {"dispatches": True}),
        ("C-late", {"dispatches": 0}),
        ("C-second", {"entries": ["open"]}),
    ):
        row = cases[key]
        with pytest.raises(ValueError):
            verify_observation(row, row["expected"] | changes)
        with pytest.raises(ValueError):
            verify_observation(row, {})
