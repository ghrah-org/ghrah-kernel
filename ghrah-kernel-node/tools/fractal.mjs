// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const digest = "b53eca9b557e3b6657edcda053c17dbfa7db44864cdcfba708938ce04ac18183";

export function readVectors(path) {
  // 先核对原始字节，避免重复键等在 JSON.parse 时被合并。
  const bytes = readFileSync(path);
  assert.equal(createHash("sha256").update(bytes).digest("hex"), digest, "样本摘要不符");
  const data = JSON.parse(bytes);
  assert.deepEqual([data.schema, data.version, data.profile], [1, 1, "fractal-read"]);
  assert.equal(new Set(data.abi).size, 14);
  assert.equal(new Set(data.cases.map(item => item.id)).size, data.cases.length);
  for (const item of data.cases) {
    const { entries } = item.expected;
    if (item.operation === "openat") {
      const hops = item.mode === "legacy" || !item.parent ? 0 : item.selector.split("/").length;
      assert.deepEqual(entries, Array(hops).fill("open"), item.id);
    } else if (item.operation === "mount" || item.operation === "admit") {
      assert.deepEqual(entries, ["invoke", "wait", "close"], item.id);
    }
  }
  return data;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  console.log(JSON.stringify(readVectors(process.argv[2]).cases.map(item => item.id)));
}
