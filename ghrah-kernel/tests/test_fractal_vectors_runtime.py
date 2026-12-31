# SPDX-License-Identifier: Apache-2.0
"""逐例回归 Python 端，双端验收另由外部签收的 Rust 候选执行。"""

import asyncio
import sys
from pathlib import Path

import pytest
from _fractal_vectors import SOURCE, load, verify_observation
from _kernel_process import KernelTarget, digest
from fractal_parity import execute

DOCUMENT = load(SOURCE)


@pytest.mark.skipif(sys.platform != "linux", reason="需要 /proc 复核进程映像")
@pytest.mark.parametrize("row", DOCUMENT["cases"], ids=lambda row: row["id"])
def test_runtime_vector(row):
    case = dict(row)
    del case["expected"]
    target = KernelTarget(None, digest(Path(sys.executable)))
    result = asyncio.run(execute(case, DOCUMENT["relations"], target))
    verify_observation(row, result["actual"])
