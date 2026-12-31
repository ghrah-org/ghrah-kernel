# SPDX-License-Identifier: Apache-2.0
"""显式协商的只读关系。每次仅选择一个局部键，不接受目标实例或主体。"""

from .client import RemoteError
from .protocol import ErrorRecord

FEATURE = "fractal_read_v1"


def label(value: object, size: int = 128) -> bool:
    """限制局部引用的编码长度，拒绝空值与控制字符。"""
    return isinstance(value, str) and value.isprintable() and 0 < len(value.encode()) <= size


def local_key(value: object) -> bool:
    """单段标识不解释为路径。"""
    return label(value) and value not in (".", "..") and "/" not in value and "\\" not in value


def selection(key: str, generation: int, contract: str, actions: list[str], derive: bool) -> dict:
    """限定一次只读选择，分开处理中间解析与叶节点操作。"""
    if not (
        local_key(key)
        and type(generation) is int
        and 0 < generation <= 2**53 - 1
        and label(contract)
        and type(derive) is bool
        and isinstance(actions, list)
        and len(actions) == int(not derive)
        and all(label(x) for x in actions)
    ):
        raise ValueError("需要一个局部键、接纳代、目标契约和唯一读取动作或仅解析资格")
    return {"generation": generation, "contract": contract, "derive": derive}


class ResourceCaller:
    """普通命名打开与显式的局部派生使用独立参数。"""

    async def open(self, path: str, *, base: str | None = None, actions=None) -> str:
        """普通打开，保留命名根缺省行为。"""
        return (await self.open_receipt(path, base=base, actions=actions))["handle_id"]

    async def open_receipt(self, path: str, *, base: str | None = None, actions=None) -> dict:
        """打开资源，返回句柄及其精确实例标识。"""
        return (
            await self._request(
                "open", base=base or self.session.get("ns_root_handle"), path=path, actions=actions
            )
        ).meta

    async def openat(
        self,
        base: str,
        key: str,
        *,
        generation: int,
        contract: str,
        actions: list[str],
        derive: bool = False,
    ) -> dict:
        """以明确父引用选择下一层，校验回执失败时归还新引用。"""
        if not label(base):
            raise ValueError("需要父引用")
        spec = selection(key, generation, contract, actions, derive)
        actions = list(actions)
        if self.session.get(FEATURE) is not True:
            raise RemoteError(ErrorRecord("NOT_SUPPORTED", "会话未协商局部派生"))
        receipt = (
            await self._request("open", base=base, path=key, actions=actions, **{FEATURE: spec})
        ).meta
        handle = receipt.get("handle_id")
        if not (
            label(handle)
            and handle != base
            and receipt.get("contract") == contract
            and type(receipt.get("generation")) is int
            and receipt["generation"] == generation
            and receipt.get("derive") is derive
            and receipt.get("actions") == actions
            and label(receipt.get("scheme_id"))
            and label(receipt.get("domain_id"))
        ):
            if label(handle) and handle != base:
                await self.close(handle)
            raise RemoteError(ErrorRecord("PROTOCOL_ERROR", "局部派生回执不符"))
        return receipt
