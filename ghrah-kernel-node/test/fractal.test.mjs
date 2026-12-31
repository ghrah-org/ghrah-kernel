// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { PassThrough } from "node:stream";
import test from "node:test";
import { Caller, jsonPayloads } from "../src/index.mjs";
import { envelope } from "../src/wire.mjs";
import { readVectors } from "../tools/fractal.mjs";

const vectors = readVectors(process.env.GHRAH_FRACTAL_VECTORS ??
  new URL("../../contracts/kernel/fractal/v1.json", import.meta.url));
for (const row of vectors.cases.filter(item => item.operation === "open")) {
  test(row.id + " 普通引用被拒绝时不改走根路径", async () => {
    const replies = new PassThrough({ objectMode: true });
    const frames = [];
    const client = new Caller({
      messages: () => replies,
      close: () => replies.end(),
      async send(request) {
        frames.push(request.meta);
        const denied = envelope("response", request.req_id, {});
        denied.error = {code: "ACCESS_DENIED", message: "普通引用不能继续打开"};
        replies.write(denied);
      },
    }, jsonPayloads);
    try {
      client.session = {ns_root_handle: "root"};
      await assert.rejects(client.open(row.selector, {base: "parent"}), {code: row.expected.result});
      assert.deepEqual(frames.map(frame => frame.op), row.expected.entries);
      assert.equal(frames[0].base, "parent");
      assert.equal(frames[0].path, row.selector);
    } finally {
      replies.end();
      await client.closed;
    }
  });
}

test("关系选择必须协商，拒绝空父、路径拼接和错误回执", async () => {
  const replies = new PassThrough({ objectMode: true });
  const frames = [];
  const client = new Caller({
    messages: () => replies,
    close: () => replies.end(),
    async send(request) {
      frames.push(request.meta);
      const reply = request.meta.op === "hello" ? { fractal_read_v1: true } :
        { handle_id: "child", scheme_id: "sid", domain_id: "did", actions: ["read"],
          derive: false, contract: "tree/v1", generation: 1 };
      replies.write(envelope("response", request.req_id, reply));
    },
  }, jsonPayloads);
  try {
    const select = { generation: 1, actions: ["read"], contract: "tree/v1" };
    await assert.rejects(client.openat("parent", "leaf", select), {code: "NOT_SUPPORTED"});
    await client.hello("caller", {acceptFractal: true});
    for (const key of ["", "a/b", "../x", ".", "..", "x\\y"]) {
      await assert.rejects(client.openat("parent", key, select), TypeError);
    }
    await assert.rejects(client.openat(null, "leaf", select), TypeError);
    const ok = await client.openat("parent", "leaf", select);
    assert.equal(ok.handle_id, "child");
    await client.closeReference(ok.handle_id);
    await assert.rejects(client.openat("parent", "leaf", {...select, generation: 2}), {code:"PROTOCOL_ERROR"});
    assert.deepEqual(frames.map(frame => frame.op), ["hello", "open", "close", "open", "close"]);
  } finally {
    replies.end();
    await client.closed;
  }
});
