import { envelope, ProtocolError, referenceError } from "./wire.mjs";

export class KernelError extends Error {
  constructor(code, message, receipt) {
    super(message);
    this.code = code;
    this.receipt = receipt;
  }
}

export class Caller {
  #endpoint;
  #payloads;
  #pending = new Map();
  #failure;
  #nextId = 0;

  constructor(endpoint, payloads) {
    this.#endpoint = endpoint;
    this.#payloads = payloads;
    this.closed = this.#read();
    this.session = null;
  }

  async #read() {
    try {
      for await (const reply of this.#endpoint.messages()) {
        if (reply.kind !== "response") {
          throw new ProtocolError("Caller 端只能接收响应");
        }
        this.#pending.get(reply.req_id)?.resolve(reply);
      }
      this.#failure = new KernelError("DISCONNECTED", "Kernel 连接已结束");
    } catch (error) {
      this.#failure = error;
    } finally {
      this.#endpoint.close();
      for (const pending of this.#pending.values()) pending.reject(this.#failure);
    }
  }

  async #request(op, parameters, payload = null, timeoutMs = 4000) {
    if (this.#failure) throw this.#failure;
    if (this.#pending.size >= 16) throw new KernelError("BUSY", "Caller 等待队列已满");
    const reqId = ++this.#nextId;
    const { promise, resolve, reject } = Promise.withResolvers();
    const timer = setTimeout(() => {
      reject(new KernelError("TIMEOUT", "等待内核响应超时"));
    }, timeoutMs);
    this.#pending.set(reqId, { resolve, reject });
    try {
      const [reply] = await Promise.all([
        promise,
        this.#endpoint.send(envelope("request", reqId, { op, ...parameters }, payload)),
      ]);
      if (reply.error) throw new KernelError(reply.error.code, reply.error.message);
      return reply;
    } finally {
      clearTimeout(timer);
      this.#pending.delete(reqId);
    }
  }

  async hello(credential, { acceptFractal = false } = {}) {
    const reply = await this.#request("hello", {
      ...(acceptFractal === true ? { fractal_read_v1: true } : {}),
      credential, rpc_dependency_v1: true, requires_ns_root: true, accept_transfers: false, accept_channels: false,
    });
    this.session = reply.meta;
    if (acceptFractal !== true) delete this.session.fractal_read_v1;
    return this.session;
  }

  async open(path, { actions, base = this.session?.ns_root_handle } = {}) {
    const reply = await this.#request("open", { path, base: base ?? null, actions: actions ?? null });
    return reply.meta;
  }

  async openat(base, path, { generation, contract, actions, derive = false }) {
    const label = value => typeof value === "string" && value.length > 0 &&
      Buffer.byteLength(value) <= 128 && !/\p{Cc}/u.test(value);
    if (!label(base) || !label(path) || [".", ".."].includes(path) || /[\\/]/.test(path) ||
        !Number.isSafeInteger(generation) || generation < 1 || !label(contract) ||
        typeof derive !== "boolean" || !Array.isArray(actions) ||
        actions.length !== (derive ? 0 : 1) || (!derive && !label(actions[0]))) {
      throw new TypeError("局部关系选择无效");
    }
    if (this.session?.fractal_read_v1 !== true) {
      throw new KernelError("NOT_SUPPORTED", "会话未协商局部派生");
    }
    const selected = [...actions];
    const { meta } = await this.#request("open", {
      base, path, actions: selected, fractal_read_v1: { generation, contract, derive },
    });
    const id = meta.handle_id;
    if (!label(id) || id === base || !label(meta.domain_id) || !label(meta.scheme_id) ||
        meta.contract !== contract || meta.generation !== generation || meta.derive !== derive ||
        !Array.isArray(meta.actions) || meta.actions.length !== selected.length ||
        !selected.every((action, i) => action === meta.actions[i])) {
      if (label(id) && id !== base) await this.closeReference(id);
      throw new KernelError("PROTOCOL_ERROR", "局部派生回执不符");
    }
    return meta;
  }

  async invoke(handle, action, value) {
    const reply = await this.#request("invoke", { handle, action }, this.#payloads.encode(value));
    return reply.meta.invocation_id;
  }

  // 仅同步等待方显式传入当前 Provider 上下文。后台任务和普通 invoke 不携带依赖。
  #dependency(context) {
    if (!context || this.session?.rpc_dependency_v1 !== true) return {};
    if (typeof context.invocation_id !== "string" || !context.invocation_id) {
      throw new KernelError("INVALID_DEPENDENCY", "缺少处理器调用编号");
    }
    return { sync_parent: context.invocation_id };
  }

  async wait(invocation, timeoutMs = 2000, { context } = {}) {
    const reply = await this.#request("wait", { invocation, timeout_ms: timeoutMs, ...(timeoutMs ? this.#dependency(context) : {}) }, null, timeoutMs + 2000);
    const error = referenceError(reply, "result");
    if (error) throw new KernelError(error, "结果正文引用无效或未协商", reply.meta);
    return {
      ...reply.meta,
      value: reply.opaque_payload === null ? undefined : this.#payloads.decode(reply.opaque_payload),
    };
  }

  async cancel(invocation) {
    return (await this.#request("cancel", { invocation })).meta;
  }

  async closeReference(reference) {
    return (await this.#request("close", { reference })).meta;
  }

  async call(handle, action, value, { context } = {}) {
    const reply = await this.#request("invoke", {
      handle, action, ...this.#dependency(context),
    }, this.#payloads.encode(value));
    const invocation = reply.meta.invocation_id;
    let result;
    try {
      const receipt = await this.wait(invocation, 2000, { context });
      if (receipt.call_error) {
        throw new KernelError(receipt.call_error.code, receipt.call_error.message, receipt);
      }
      if (receipt.delivery_status !== "DELIVERED") {
        throw new KernelError(receipt.delivery_status, "结果无法交付", receipt);
      }
      result = receipt.value;
    } catch (error) {
      await this.closeReference(invocation).catch(() => {});
      throw error;
    }
    await this.closeReference(invocation);
    return result;
  }

  close() {
    this.#endpoint.close();
    return this.closed;
  }
}
