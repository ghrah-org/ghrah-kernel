# SPDX-License-Identifier: Apache-2.0
"""受管关系的调用端。管理引用与读取引用分开传入。"""

from dataclasses import dataclass

from .client import RemoteError
from .fractal import FEATURE, label, local_key
from .kernel_client import KernelClient
from .protocol import ErrorRecord


def _invalid() -> RemoteError:
    return RemoteError(ErrorRecord("PROTOCOL_ERROR", "接纳管理回执不符"))


@dataclass(frozen=True, slots=True)
class AdmissionManager:
    """从受信登记回执和装配选择绑定一个可管理位置，不接受外部撤权选择器。"""

    client: KernelClient
    handle: str
    issuer: str
    branch: str
    key: str
    grant_id: str

    def __post_init__(self) -> None:
        if not all(
            label(x) for x in (self.handle, self.issuer, self.branch, self.grant_id)
        ) or not local_key(self.key):
            raise ValueError("管理引用与绑定必须明确")

    async def _call(self, task: str, operation_id: str, **kwargs: object) -> dict:
        if self.client.session.get(FEATURE) is not True:
            raise RemoteError(ErrorRecord("NOT_SUPPORTED", "管理会话未协商关系派生"))
        if not label(operation_id):
            raise ValueError("需要稳定操作号")
        args = {"task": task, "operation_id": operation_id}
        position = {"branch": self.branch, "key": self.key}
        if task != "lookup":
            args.update(position, **kwargs)
        result = await self.client.call(self.handle, "manage", args)
        expected = {
            "issuer": self.issuer,
            "grant_id": self.grant_id,
            "operation_id": operation_id,
            **position,
        }
        if task != "lookup":
            expected["task"] = task
        for k in ("generation", "scheme_id", "domain_id"):
            if k in kwargs:
                expected[k] = kwargs[k]
        if not (
            isinstance(result, dict)
            and all(result.get(k) == v for k, v in expected.items())
            and result.get("task") in ("admit", "withdraw", "confirm")
            and type(result.get("revision")) is int
            and result["revision"] > 0
            and type(result.get("generation")) is int
            and 0 < result["generation"] < 2**53
            and label(result.get("scheme_id"))
            and label(result.get("domain_id"))
        ):
            raise _invalid()
        return result

    async def admit(
        self, operation_id: str, target: dict, generation: int, *, upstream: dict | None = None
    ) -> dict:
        """使用实际登记回执接纳，下层位置还需指定上游的接纳回执。"""
        extra = {}
        if upstream is not None:
            extra = {
                "source_scheme_id": upstream["issuer"],
                "source_grant_id": upstream["grant_id"],
                "source_generation": upstream["generation"],
            }
        return await self._call(
            "admit",
            operation_id,
            generation=generation,
            scheme_id=target["scheme_id"],
            domain_id=target["domain_id"],
            **extra,
        )

    async def lookup(self, operation_id: str) -> dict:
        """按原号查证，缺少确认时不重放接纳。"""
        return await self._call("lookup", operation_id)

    async def withdraw(self, operation_id: str, generation: int) -> dict:
        """引导方先停解析，再按已核对的原代撤权，最后确认。异常时沿用原号恢复。"""
        if (
            not label(operation_id, 120)
            or type(generation) is not int
            or not 0 < generation < 2**53
        ):
            raise ValueError("撤回需要有效原号和代次")
        if not self.client.session.get("proc_handle"):
            raise RemoteError(ErrorRecord("ACCESS_DENIED", "需要引导会话"))
        await self._call("withdraw", operation_id, generation=generation)
        selector = {
            "type": "basis",
            "scheme_id": self.issuer,
            "grant_id": self.grant_id,
            "revision": generation,
        }
        report = await self.client.revoke(selector)
        if not (
            type(report.get("revision")) is int
            and report["revision"] > 0
            and type(report.get("invalidated")) is int
            and report["invalidated"] >= 0
            and type(report.get("cleanup_pending")) is bool
        ):
            raise _invalid()
        await self._call(
            "confirm", operation_id + "/confirm", generation=generation, withdrawal=operation_id
        )
        return {"selector": selector, **report}


async def discover(client: KernelClient, handle: str) -> dict:
    """读取指定父对象的可见键和代次，快照不保证后续打开成功。"""
    if not label(handle):
        raise ValueError("需要明确的父引用")
    if client.session.get(FEATURE) is not True:
        raise RemoteError(ErrorRecord("NOT_SUPPORTED", "发现会话未协商关系派生"))
    view = await client.call(handle, "discover", {})
    if not (
        isinstance(view, dict)
        and label(view.get("management"))
        and type(view.get("revision")) is int
        and view["revision"] >= 0
        and isinstance(view.get("keys"), dict)
        and len(view["keys"]) <= 256
        and all(local_key(k) and type(v) is int and 0 < v < 2**53 for k, v in view["keys"].items())
    ):
        raise _invalid()
    return view
