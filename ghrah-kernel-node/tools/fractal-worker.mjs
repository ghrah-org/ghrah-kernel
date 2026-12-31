// SPDX-License-Identifier: Apache-2.0
// 真实受管的 Node 测试进程，分别担任查询者和末端只读目标。
import { connectWorker, jsonPayloads, Provider, ProviderFault } from "../src/index.mjs";

const worker = await connectWorker(jsonPayloads, undefined, {acceptFractal: true});
const { caller, configuration, enrollment, providerEndpoint } = worker;
const objects = new Map();
let sequence = 0;
const contract = "tree/v1";
const reader = configuration.role === "reader";
const deny = () => { throw new ProviderFault("ACCESS_DENIED", "检查目标不匹配", "NO_EFFECT"); };

async function query() {
  const held = [];
  try {
    const root = await caller.open("/tree/a", {actions: []});
    held.push(root.handle_id);
    const next = await caller.openat(root.handle_id, "next", {generation: 1, contract, derive: true, actions: []});
    held.push(next.handle_id);
    const child = await caller.openat(next.handle_id, "child", {generation: 1, contract, actions: ["read"]});
    held.push(child.handle_id);
    return await caller.call(child.handle_id, "read", {});
  } finally {
    for (const handle of held.reverse()) await caller.closeReference(handle);
  }
}
try {
  await new Provider(providerEndpoint, {
    enrollment, payloads: jsonPayloads, acceptFractal: true,
    schemes: [{name:"tree", contract, actions:["manage", "read"]}],
    open(ctx, path) {
      if (reader || ctx.fractal?.mode !== "target" || ctx.fractal.grant_id !== path + "-child") deny();
      const id = "node-" + (++sequence);
      objects.set(id, path);
      return {result:"opened", provider_object_id:id, actions:["read"],
        grant:{principal:ctx.principal, allowed_actions:["read"], grant_id:"node-leaf", revision:1,
          expiry:1e12, depth_left:0, transfer_policy:{kind:"none"}}};
    },
    async invoke(ctx, action) {
      if (reader && action === "manage" && ctx.provider_object_id === "root") {
        return {value:await query(), effect:"NO_EFFECT"};
      }
      if (action !== "read" || !objects.has(ctx.provider_object_id)) deny();
      return {value:objects.get(ctx.provider_object_id), effect:"NO_EFFECT"};
    },
    close(_scheme,id) {
      if (!objects.delete(id)) deny();
    },
  }).serve();
} finally {
  await caller.close();
}
