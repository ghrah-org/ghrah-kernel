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
    declared = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) - {"grants"} != _FIELDS
            or not all(label(row[k]) for k in _FIELDS - {"actions", "derive"})
        ):
            raise ValueError("受管关系字段不符")
        selection(row["key"], 1, row["contract"], row["actions"], row["derive"])
        key = row["source"], row["scheme"], row["key"]
        if key in result:
            raise ValueError("受管关系重复")
        grants = row.get("grants", [])
        if "grants" in row and not (
            isinstance(grants, list)
            and 1 <= len(grants) <= 64
            and all(label(g) and g != "root" for g in grants)
        ):
            raise ValueError("受管许可清单无效")
        for grant in grants:
            index = (*key[:2], grant)
            if index in declared:
                raise ValueError("独立位置不能共享关系许可")
            declared.add(index)
        result[key] = dict(row, actions=tuple(row["actions"]), grants=frozenset(grants))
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
    if rule["grants"]:
        if relation[1] not in rule["grants"] or kernel.references.reservations.get(
            relation[:2]
        ) != (generation, target.scheme_id):
            raise KernelFault("ACCESS_DENIED", "接纳未取得对应目标的撤权名额")
    elif relation_grant(kernel, scheme, relation[1]):
        raise KernelFault("ACCESS_DENIED", "关系许可只能用于指定键")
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


def relation_grant(kernel, scheme, grant_id: str) -> bool:
    """保留受管许可号，禁止与普通对象许可或其他键混用。"""
    if not kernel.fractal_rules or not scheme.domain_id:
        return False
    source = kernel.processes.domains.get(scheme.domain_id)
    return bool(
        source
        and any(
            k[:2] == (source.service_key, scheme.name) and grant_id in r["grants"]
            for k, r in kernel.fractal_rules.items()
        )
    )


def reserve_basis(kernel, session, row: dict) -> dict:
    """只接受签发域自己的连接。检查和占位之间没有等待点。"""
    if session.domain_id is None:
        raise KernelFault("ACCESS_DENIED", "只能为自身签发的关系预留")
    if session.hello.get(FEATURE) is not True:
        raise KernelFault("NOT_SUPPORTED", "未协商关系派生")
    fields = {
        "type",
        "scheme_id",
        "grant_id",
        "key",
        "contract",
        "target_scheme_id",
        "target_domain_id",
    }
    generation = row.get("generation")
    if (
        set(row) != fields | {"generation"}
        or not all(isinstance(row[k], str) and row[k] for k in fields)
        or type(generation) is not int
        or not 1 <= generation < 2**53
    ):
        raise KernelFault("INVALID_ARGUMENT", "预留参数不符")
    sid, grant = row["scheme_id"], row["grant_id"]
    source = kernel.schemes.get(sid)
    if not source or source.domain_id != session.domain_id:
        raise KernelFault("ACCESS_DENIED", "预留必须来自实际签发者")
    target = kernel.schemes.get(row["target_scheme_id"])
    if not target or target.domain_id != row["target_domain_id"]:
        raise KernelFault("STALE_REFERENCE", "目标实例不符")
    refs = kernel.references
    for did in (source.domain_id, target.domain_id):
        domain = kernel.processes.domains.get(did)
        if (
            kernel._closing
            or kernel.shutdown.active
            or not domain
            or domain.state != "ready"
            or domain.reaped
        ):
            raise KernelFault("STALE_REFERENCE", "预留双方必须就绪")
        if did in refs.domains:
            raise KernelFault("REVOKED", "实例已撤回")
    if not source.fractal or not target.fractal:
        raise KernelFault("NOT_SUPPORTED", "未启用关系派生")
    rule = kernel.fractal_rules.get(
        (kernel.processes.domains[source.domain_id].service_key, source.name, row["key"])
    )
    if not (
        rule
        and grant in rule["grants"]
        and kernel.processes.domains[target.domain_id].service_key == rule["target"]
        and target.name == rule["target_scheme"]
        and target.contract == rule["contract"] == row["contract"]
        and set(rule["actions"]) <= target.actions
    ):
        raise KernelFault("ACCESS_DENIED", "预留超出受管选择")
    index = sid, grant
    slot = generation, target.scheme_id
    previous = refs.bases.get(index, 0)
    if generation <= previous:
        raise KernelFault("REVOKED", "旧代已撤回")
    if generation != previous + 1 or refs.reservations.get(index, slot) != slot:
        raise KernelFault("STALE_REFERENCE", "尚未撤回前代或预留目标冲突")
    if index not in refs.bases and len(refs.bases) + len(refs.domains) >= refs.max_tombstones:
        raise KernelFault("QUOTA_EXCEEDED", "无剩余撤权名额")
    refs.bases.setdefault(index, 0)
    refs.reservations[index] = slot
    return {
        "reserved": True,
        "scheme_id": sid,
        "grant_id": grant,
        "generation": generation,
        "target_scheme_id": target.scheme_id,
    }
