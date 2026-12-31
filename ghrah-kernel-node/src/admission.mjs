// SPDX-License-Identifier: Apache-2.0
import { KernelError } from "./caller.mjs";
import { isRecord } from "./wire.mjs";

const label = s => typeof s === "string" && s.length > 0 &&
  Buffer.byteLength(s) <= 128 && !/\p{Cc}/u.test(s);
const local = s => label(s) && ![".", ".."].includes(s) && !/[\\/]/.test(s);
const generation = n => Number.isSafeInteger(n) && n > 0;

function check(caller, handle) {
  if (!label(handle)) throw new TypeError("需要明确的对象引用");
  if (caller.session?.fractal_read_v1 !== true) {
    throw new KernelError("NOT_SUPPORTED", "未协商关系派生");
  }
}

export async function discover(caller, handle, options) {
  check(caller, handle);
  const view = await caller.call(handle, "discover", {}, options);
  if (!isRecord(view) || !label(view.management) || !Number.isSafeInteger(view.revision) ||
      view.revision < 0 || !isRecord(view.keys) || Object.keys(view.keys).length > 256 ||
      !Object.entries(view.keys).every(([k, n]) => local(k) && generation(n))) {
    throw new KernelError("PROTOCOL_ERROR", "发现快照无效");
  }
  return view;
}

export class AdmissionManager {
  #caller;
  #handle;
  #binding;

  constructor(caller, handle, { issuer, branch, key, grant_id }) {
    check(caller, handle);
    if (![issuer, branch, grant_id].every(label) || !local(key)) {
      throw new TypeError("管理位置无效");
    }
    this.#caller = caller;
    this.#handle = handle;
    this.#binding = { issuer, branch, key, grant_id };
  }

  async #request(operation_id, data, options) {
    if (!label(operation_id)) throw new TypeError("需要稳定操作号");
    const result = await this.#caller.call(this.#handle, "manage", { operation_id, ...data }, options);
    const expected = { ...this.#binding, operation_id };
    if (data.task === "admit") {
      for (const k of ["task", "scheme_id", "domain_id", "generation"]) expected[k] = data[k];
    }
    if (!isRecord(result) || !label(result.scheme_id) || !label(result.domain_id) ||
        !generation(result.generation) || !generation(result.revision) ||
        !["admit", "withdraw", "confirm"].includes(result.task) ||
        !Object.entries(expected).every(([k,v]) => result[k] === v)) {
      throw new KernelError("PROTOCOL_ERROR", "接纳回执不符");
    }
    return result;
  }

  async admit(id, target, revision, { upstream, context } = {}) {
    if (!label(target?.scheme_id) || !label(target.domain_id) || !generation(revision)) {
      throw new TypeError("需要精确目标和接纳代");
    }
    const { branch, key } = this.#binding;
    const data = { task: "admit", branch, key, generation: revision,
      scheme_id: target.scheme_id, domain_id: target.domain_id };
    if (upstream !== undefined) {
      if (!label(upstream?.issuer) || !label(upstream.grant_id) || !generation(upstream.generation)) {
        throw new TypeError("上游许可无效");
      }
      Object.assign(data, { source_scheme_id: upstream.issuer,
        source_grant_id: upstream.grant_id, source_generation: upstream.generation });
    }
    return this.#request(id, data, { context });
  }

  async lookup(id, options) {
    return this.#request(id, { task: "lookup" }, options);
  }
}
