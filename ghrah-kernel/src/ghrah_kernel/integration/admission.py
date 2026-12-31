# SPDX-License-Identifier: Apache-2.0
"""直接宿主的局部接纳表。每个实例只服务一个实际方案和一个作用域。"""

from dataclasses import dataclass

from ..client import RemoteError
from ..context import ProviderContext
from ..fractal import FEATURE, label, local_key
from ..kernel_client import KernelClient
from ..provider import ProviderFault, ProviderResult


def _reject(code: str, message: str) -> None:
    raise ProviderFault(code, message, effect="NO_EFFECT")


def _generation(value: object) -> bool:
    return type(value) is int and 0 < value < 2**53


@dataclass(frozen=True, slots=True)
class Origin:
    """宿主从公开对象和实际来路还原的来源。根对象不带上游许可。"""

    branch: str
    upstream: tuple[str, str, int] | None = None

    def __post_init__(self) -> None:
        if not label(self.branch) or (
            self.upstream is not None
            and not (
                isinstance(self.upstream, tuple)
                and len(self.upstream) == 3
                and label(self.upstream[0])
                and label(self.upstream[1])
                and _generation(self.upstream[2])
            )
        ):
            raise ValueError("来源或上游许可无效")

    @classmethod
    def from_open(cls, branch: str, ctx: ProviderContext) -> Origin:
        """在签发父对象时保存内核交付的来路，不读取调用正文。"""
        if ctx.fractal is None:
            return cls(branch)
        if ctx.fractal.get("mode") != "target":
            _reject("ACCESS_DENIED", "非目标签发")
        f = ctx.fractal
        return cls(branch, (f["source_scheme_id"], f["grant_id"], f["generation"]))


@dataclass(frozen=True, slots=True)
class Candidate:
    """装配方授权的来源、目标局部对象和各自独立的列举、解析资格。"""

    branch: str
    key: str
    grant_id: str
    contract: str
    path: str
    viewers: frozenset[str]
    readers: frozenset[str]
    nested: bool = False
    depth: int = 2

    def __post_init__(self) -> None:
        if not (
            label(self.branch)
            and local_key(self.key)
            and label(self.grant_id)
            and self.grant_id != "root"
            and label(self.contract)
            and label(self.path, 512)
            and type(self.depth) is int
            and 0 <= self.depth <= 2
            and type(self.nested) is bool
            and all(
                isinstance(group, frozenset) and all(label(p) for p in group)
                for group in (self.viewers, self.readers)
            )
        ):
            raise ValueError("接纳候选无效")


class AdmissionHost:
    """受限管理动作与只读发现。由提供者保留，不能按调用重新创建。"""

    def __init__(
        self,
        caller: KernelClient,
        *,
        scheme_id: str,
        scope: str,
        contract: str,
        bootstrap: str,
        candidates: list[Candidate],
        managers: dict[tuple[str, str], frozenset[str]] | None = None,
    ) -> None:
        """管理授权按真实主体、管理对象编号和获准来源限定。引导根独占撤回。"""
        if (
            not all(label(x) for x in (scheme_id, scope, contract, bootstrap))
            or len(candidates) > 256
        ):
            raise ValueError("接纳表身份或容量无效")
        self._caller = caller
        self._sid, self._scope, self._contract = scheme_id, scope, contract
        self._owner = (bootstrap, "root")
        if any(
            not isinstance(k, tuple)
            or len(k) != 2
            or not all(label(x) for x in k)
            or not isinstance(v, frozenset)
            or not all(label(x) for x in v)
            for k, v in (managers or {}).items()
        ):
            raise ValueError("管理主体、对象或来源无效")
        self._managers = dict(managers or {})
        self._candidates = {(c.branch, c.key): c for c in candidates}
        if len(candidates) != len(self._candidates) or len({c.grant_id for c in candidates}) != len(
            candidates
        ):
            raise ValueError("候选位置或关系许可冲突")
        self._edges = {}
        self._receipts = {}
        self._pending = {}
        self._busy = set()
        self._withdrawing = {}
        self._retired = {}
        self._revision = 0
        if caller.session.get(FEATURE) is not True:
            raise ValueError("签发会话未协商局部派生")

    def _check(self, ctx: ProviderContext) -> None:
        if (ctx.scheme_id, ctx.resolution_scope) != (self._sid, self._scope):
            _reject("ACCESS_DENIED", "方案或作用域不符")

    def discover(self, ctx: ProviderContext, origin: Origin) -> ProviderResult:
        """按实际父对象和列举权限返回有界快照，不授予读取或管理权。"""
        self._check(ctx)
        keys = {}
        for pos, (source, edge) in self._edges.items():
            if (
                source == origin
                and pos not in self._withdrawing
                and ctx.principal in self._candidates[pos].viewers
            ):
                keys[pos[1]] = edge["generation"]
        return ProviderResult(
            {"management": self._contract, "revision": self._revision, "keys": keys}, "NO_EFFECT"
        )

    def resolve(self, ctx: ProviderContext, origin: Origin, key: str) -> dict:
        """只解析一个已知键，按内核带来的来源和代次独立复查。"""
        self._check(ctx)
        if not local_key(key):
            _reject("INVALID_ARGUMENT", "无效局部键")
        pos = origin.branch, key
        candidate = self._candidates.get(pos)
        details = ctx.fractal or {}
        if (
            candidate
            and ctx.principal in candidate.readers
            and self._retired.get(pos) == (origin, details.get("generation"))
            and pos not in self._edges
        ):
            _reject("REVOKED", "该接纳已撤回")
        if not (
            candidate
            and ctx.principal in candidate.readers
            and details.get("mode") == "resolve"
            and details.get("contract") == candidate.contract
            and pos in self._edges
            and self._edges[pos][0] == origin
        ):
            _reject("ACCESS_DENIED", "没有对应来源的接纳")
        edge = self._edges[pos][1]
        if pos in self._withdrawing:
            _reject("REVOKED", "关系已停止解析")
        if details.get("generation") != edge["generation"]:
            _reject("STALE_REFERENCE", "接纳代已变化")
        if not candidate.depth:
            _reject("QUOTA_EXCEEDED", "来源遍历预算耗尽")
        return {"result": "admitted", "path": candidate.path, **edge}

    async def manage(self, ctx: ProviderContext, data: dict) -> ProviderResult:
        """作为 manage 动作处理器。查证不依赖目标仍在线，历史成功不会重新发布。"""
        self._check(ctx)
        actor = ctx.principal, ctx.provider_object_id
        if actor != self._owner and actor not in self._managers:
            _reject("ACCESS_DENIED", "没有接纳管理权")
        if not isinstance(data, dict) or not label(data.get("operation_id")):
            _reject("INVALID_ARGUMENT", "需要稳定操作号")
        op = data["operation_id"]
        identity = actor, op
        prior = self._receipts.get(identity)
        task = data.get("task")
        if task == "lookup":
            if set(data) != {"task", "operation_id"}:
                _reject("INVALID_ARGUMENT", "查证只接受原号")
            if prior is None:
                _reject("NOT_FOUND", "未确认原操作")
            return ProviderResult(dict(prior[1]), "NO_EFFECT")
        if not label(data.get("branch")) or not local_key(data.get("key")):
            _reject("INVALID_ARGUMENT", "需要来源和局部键")
        pos = data["branch"], data["key"]
        candidate = self._candidates.get(pos)
        if not candidate or (
            actor != self._owner
            and (task != "admit" or candidate.nested or pos[0] not in self._managers[actor])
        ):
            _reject("ACCESS_DENIED", "未授权此位置或动作")
        generation = data.get("generation")
        fields = {"task", "operation_id", "branch", "key", "generation"}
        if task == "admit":
            fields.update(("scheme_id", "domain_id"))
            if candidate.nested:
                fields.update(("source_scheme_id", "source_grant_id", "source_generation"))
        elif task == "confirm":
            fields.add("withdrawal")
        elif task != "withdraw":
            _reject("INVALID_ARGUMENT", "未知管理动作")
        if (
            set(data) != fields
            or not _generation(generation)
            or not all(
                _generation(data[k]) if k == "source_generation" else label(data[k])
                for k in fields - {"generation"}
            )
        ):
            _reject("INVALID_ARGUMENT", "管理动作字段或代次不符")
        if (
            (task == "confirm" and op != data["withdrawal"] + "/confirm")
            or (task != "confirm" and op.endswith("/confirm"))
            or (task == "withdraw" and not label(op, 120))
        ):
            _reject("INVALID_ARGUMENT", "撤回确认使用保留后缀")
        data = dict(data)
        if prior:
            if prior[0] != data:
                _reject("INVALID_ARGUMENT", "同号异参")
            return ProviderResult(dict(prior[1]), "NO_EFFECT")
        # 不淘汰可能重试的操作。每次接纳留出撤回与确认两份回执的位置。
        if (
            task == "admit"
            and pos not in self._pending
            and len(self._receipts)
            + 3 * (len(self._pending) + 1)
            + 2 * len(self._edges)
            - len(self._withdrawing)
            > 1024
        ):
            _reject("QUOTA_EXCEEDED", "接纳回执额度已满")
        if pos in self._busy or any(
            i == identity and request != data for i, request in self._pending.values()
        ):
            _reject("STALE_REFERENCE", "有尚未确认的操作")
        if pos in self._pending and self._pending[pos] != (identity, data):
            _reject("STALE_REFERENCE", "需要先核对原操作")
        if task == "admit":
            if pos in self._edges:
                _reject("STALE_REFERENCE", "旧绑定尚未确认撤回")
            upstream = (
                (data["source_scheme_id"], data["source_grant_id"], data["source_generation"])
                if candidate.nested
                else None
            )
            origin = Origin(pos[0], upstream)
            edge = {
                "scheme_id": data["scheme_id"],
                "domain_id": data["domain_id"],
                "generation": generation,
                "grant_id": candidate.grant_id,
            }
            self._busy.add(pos)
            self._pending[pos] = (identity, data)
            try:
                await self._reserve(candidate, edge)
            except RemoteError as exc:
                del self._pending[pos]
                raise ProviderFault(exc.code, "内核拒绝预留", effect="NO_EFFECT") from exc
            finally:
                self._busy.remove(pos)
            # 未知结果保留原号。成功后到发布、写回执之间没有等待点。
            del self._pending[pos]
            self._edges[pos] = (origin, edge)
        else:
            if pos not in self._edges or self._edges[pos][1]["generation"] != generation:
                _reject("STALE_REFERENCE", "未知或过期的撤回")
            edge = self._edges[pos][1]
            if task == "withdraw":
                if pos in self._withdrawing:
                    _reject("STALE_REFERENCE", "撤回已开始，请查原号")
                self._withdrawing[pos] = op
            else:
                if self._withdrawing.get(pos) != data["withdrawal"]:
                    _reject("STALE_REFERENCE", "撤回确认与原号不符")
                del self._withdrawing[pos]
                self._retired[pos] = (self._edges[pos][0], generation)
                del self._edges[pos]
        self._revision += 1
        receipt = {
            "operation_id": op,
            "task": task,
            "branch": pos[0],
            "key": pos[1],
            "issuer": self._sid,
            "revision": self._revision,
            **edge,
        }
        self._receipts[identity] = (data, receipt)
        return ProviderResult(dict(receipt), "EFFECT_OCCURRED")

    async def _reserve(self, candidate: Candidate, edge: dict) -> None:
        expected = {
            "scheme_id": self._sid,
            "generation": edge["generation"],
            "target_scheme_id": edge["scheme_id"],
            "grant_id": candidate.grant_id,
        }
        reply = await self._caller.revoke(
            {
                "type": "reserve_basis",
                "target_domain_id": edge["domain_id"],
                "key": candidate.key,
                "contract": candidate.contract,
                **expected,
            }
        )
        if (
            reply.get("reserved") is not True
            or type(reply.get("generation")) is not int
            or any(reply.get(k) != v for k, v in expected.items())
        ):
            raise ProviderFault("PROTOCOL_ERROR", "未取得精确预留回执")
