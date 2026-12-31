# SPDX-License-Identifier: Apache-2.0
"""局部只读派生。受信启动上限、直接宿主接纳、目标签发三者取交。"""

from ..context import ProviderContext
from ..fractal import FEATURE, label, selection
from .rpc_payload import handle_receipt
from .tables import KernelFault

_FIELDS = {"source", "scheme", "key", "target", "target_scheme", "contract", "actions", "derive"}


def rules(rows: list[dict]) -> dict:
    """解析不可由注册端或普通消息追加的启动选择。"""
    if not isinstance(rows, list) or len(rows) > 64:
        raise ValueError("受管选择上限为 64 项")
    result = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != _FIELDS
            or not all(label(row[k]) for k in _FIELDS - {"actions", "derive"})
        ):
            raise ValueError("受管关系字段不符")
        selection(row["key"], 1, row["contract"], row["actions"], row["derive"])
        key = row["source"], row["scheme"], row["key"]
        if key in result:
            raise ValueError("受管关系重复")
        result[key] = dict(row, actions=tuple(row["actions"]))
    return result


def root_hops(kernel, session, scheme, domain, reply) -> int:
    """只有普通打开明确授予解析资格、用户与提供端均已协商才启用。"""
    if (
        session.hello.get(FEATURE) is True
        and scheme.fractal
        and reply.get("derive") is True
        and any((domain.service_key, scheme.name) == k[:2] for k in kernel.fractal_rules)
    ):
        return 2
    return 0


def _verify(kernel, session, parent, domain, relation=None):
    kernel.source_live(session, parent)
    if kernel._closing or kernel.shutdown.active or domain.state != "ready" or domain.reaped:
        raise KernelFault("STALE_REFERENCE", "派生期间实例失效")
    refs = kernel.references
    if domain.domain_id in refs.domains or (
        relation and refs.bases.get(relation[:2], 0) >= relation[2]
    ):
        raise KernelFault("REVOKED", "接纳或实例已撤回")


async def _ask(kernel, session, parent, scheme, object_id, path, details, relation=None):
    domain = kernel.processes.get(scheme.domain_id)

    def prepare(request):
        _verify(kernel, session, parent, domain, relation)
        return request

    context = ProviderContext(
        session.principal,
        session.session_id,
        session.domain_id,
        session.resolution_scope,
        scheme.scheme_id,
        object_id,
        fractal=details,
    )
    frame = {
        "op": "open",
        "scheme_id": scheme.scheme_id,
        "provider_object_id": object_id,
        "path": path,
        "principal": session.principal,
        "context": context.to_dict(),
    }
    return kernel._require_ok(await kernel._rpc(domain, frame, prepare=prepare))


async def derive(kernel, session, parent, base, scheme, meta) -> dict:
    """执行一跳。异步期间只保留来源记录，在目标交付前复查原句柄。"""
    if session.hello.get(FEATURE) is not True or not scheme.fractal:
        raise KernelFault("NOT_SUPPORTED", "会话或提供端未协商关系派生")
    if not parent.hops:
        raise KernelFault("ACCESS_DENIED", "来源没有继续解析资格")
    spec = meta[FEATURE]
    key = meta.get("path")
    actions = meta.get("actions")
    try:
        selection(key, actions=actions, **spec)
    except (TypeError, ValueError) as exc:
        raise KernelFault("INVALID_ARGUMENT", "局部选择无效") from exc
    source = kernel.processes.get(scheme.domain_id)
    rule = kernel.fractal_rules.get((source.service_key, scheme.name, key))
    if (
        not rule
        or rule["contract"] != spec["contract"]
        or rule["derive"] != spec["derive"]
        or rule["actions"] != tuple(actions)
        or (spec["derive"] and parent.hops < 2)
    ):
        raise KernelFault("ACCESS_DENIED", "超出受管选择或遍历预算")
    kernel.references.capacity(session)
    generation = spec["generation"]
    reply = await _ask(
        kernel,
        session,
        parent,
        scheme,
        base.provider_object_id,
        key,
        {"mode": "resolve", "generation": generation, "contract": spec["contract"]},
    )
    if reply.get("result") == "opened" and isinstance(reply.get("provider_object_id"), str):
        await kernel.close_provider(source, scheme.scheme_id, reply["provider_object_id"])
    if (
        reply.get("result") != "admitted"
        or not label(reply.get("grant_id"))
        or not label(reply.get("path"), 512)
        or not label(reply.get("scheme_id"))
    ):
        raise KernelFault("PROTOCOL_ERROR", "无效局部接纳")
    if type(reply.get("generation")) is not int or reply["generation"] != generation:
        raise KernelFault("STALE_REFERENCE", "局部关系代次不符")
    target = kernel.schemes.get(reply["scheme_id"])
    if not target or target.domain_id is None or target.domain_id != reply.get("domain_id"):
        raise KernelFault("STALE_REFERENCE", "目标实例不符")
    domain = kernel.processes.get(target.domain_id)
    if (
        domain.service_key != rule["target"]
        or target.name != rule["target_scheme"]
        or target.contract != spec["contract"]
        or not set(actions) <= target.actions
    ):
        raise KernelFault("ACCESS_DENIED", "目标不在受管选择内")
    if not target.fractal:
        raise KernelFault("NOT_SUPPORTED", "目标未开启关系派生")
    relation = (scheme.scheme_id, reply["grant_id"], generation)
    _verify(kernel, session, parent, domain, relation)
    opened = await _ask(
        kernel,
        session,
        parent,
        target,
        "root",
        reply["path"],
        {
            "mode": "target",
            "generation": generation,
            "source_scheme_id": scheme.scheme_id,
            "grant_id": relation[1],
        },
        relation,
    )
    obj = opened.get("provider_object_id")
    if opened.get("result") != "opened" or not isinstance(obj, str) or not obj:
        raise KernelFault("PROTOCOL_ERROR", "目标必须直接签发对象")
    try:
        _verify(kernel, session, parent, domain, relation)
        grant = kernel.references.grant(session, target, opened)
        if not (
            set(actions) <= grant["actions"] & kernel.references.strings(opened["actions"])
            and (not spec["derive"] or opened.get("derive") is True)
        ):
            raise KernelFault("ACCESS_DENIED", "目标未授权请求范围")
        grant.update(
            hops=parent.hops - 1 if spec["derive"] else 0,
            relation=relation,
            kind="none",
            depth=0,
            allowlist=frozenset(),
        )
        handle = kernel._install(
            session, target.scheme_id, obj, actions, parent=parent, grant=grant
        )
    except KernelFault, KeyError, TypeError, ValueError:
        await kernel.close_provider(domain, target.scheme_id, obj)
        raise
    node = session.handles[handle]
    result = {
        "handle_id": handle,
        "scheme_id": target.scheme_id,
        "domain_id": target.domain_id,
        "contract": target.contract,
        "basis": list(grant["basis"]),
        "generation": generation,
        "actions": actions,
        "derive": spec["derive"],
        "expiry": node.expiry,
    }
    return handle_receipt(kernel, session, node, kernel.objects[node.object_id], result)
