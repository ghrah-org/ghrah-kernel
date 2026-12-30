# SPDX-License-Identifier: Apache-2.0

"""三平台协商和替换式冻结的所有权边界。"""

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ghrah_kernel import mapping, mapping_contract
from ghrah_kernel.kernel import mappings
from ghrah_kernel.kernel.mapping_settlement import Holding, publish
from ghrah_kernel.kernel.rpc_payload import extensions
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel.tables import KernelFault
from ghrah_kernel.rpc_payload import declaration

PROFILE = json.loads(
    (
        Path(__file__).resolve().parents[2] / "contracts/kernel/shared-mapping/v1/python-hosts.json"
    ).read_bytes()
)
BACKENDS = PROFILE["accepted_backends"]


@pytest.mark.parametrize(("platform", "backend"), BACKENDS.items())
@pytest.mark.parametrize("legacy", [False, True])
async def test_mapping_requires_managed_peer_and_matching_backend(
    monkeypatch, platform, backend, legacy
):
    if platform != sys.platform:
        # 只模拟后端装配。原生交接由各平台的进程用例单独核对。
        import ghrah_kernel

        monkeypatch.setattr(
            ghrah_kernel,
            {"win32": "windows_mapping", "linux": "linux_mapping", "darwin": "darwin_mapping"}[
                platform
            ],
            object(),
            raising=False,
        )
        target = SimpleNamespace(platform=platform, maxsize=sys.maxsize)
        monkeypatch.setattr(mappings, "sys", target)
        monkeypatch.setattr(mapping_contract, "sys", target)
        if platform == "linux":
            monkeypatch.setattr(mappings.os.path, "isdir", lambda path: path == "/proc/self/fd")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING", "1")
    monkeypatch.setenv("GHRAH_SHARED_MAPPING_LEGACY", str(int(legacy)))
    monkeypatch.setenv("GHRAH_WINDOWS_MAPPING", str(int(legacy)))
    kernel = Kernel()
    session = SimpleNamespace(domain_id="d", hello={}, role="service")
    reader = mapping_contract.offer("reader")
    caller = declaration("caller", directions=["request", "result"])
    assert reader["backends"] == caller["backends"] == [backend]
    offer = extensions(kernel.mappings, session, reader, caller, True, True)
    assert offer["shared_mapping"]["backend"] == offer["rpc_payload"]["backend"] == backend
    assert offer["shared_mapping"]["version"] == PROFILE["shared_mapping"]
    assert offer["rpc_payload"]["version"] == PROFILE["rpc_payload"]
    assert offer["rpc_payload"]["mapped_directions"] == PROFILE["mapped_directions"]
    assert backend in PROFILE["host_lease_closed"]
    assert "mapping_v2" not in offer
    mismatch = {**reader, "backends": ["other"]}
    missing = extensions(kernel.mappings, session, mismatch, caller, True, True)
    assert missing["rpc_payload"]["mapped_directions"] == []
    assert ("mapping_v2" in missing) == legacy
    session.domain_id = None
    unmanaged = extensions(kernel.mappings, session, reader, caller, True, True)
    assert "shared_mapping" not in unmanaged and "rpc_payload" not in unmanaged


async def test_revoke_while_freezing_closes_only_new_snapshot_and_prevents_double_commit():
    started, finish = asyncio.Event(), asyncio.Event()

    async def freeze(handle, size):
        started.set()
        await finish.wait()
        return "new"

    def check():
        raise KernelFault("REVOKED", "冻结期间撤权")

    host = SimpleNamespace(freeze=freeze, close_handle=Mock())
    holding = Holding(Mock(), None)
    pending = asyncio.create_task(publish(host, "old", 42, holding, check))
    await started.wait()
    with pytest.raises(KernelFault) as busy:
        await publish(host, "old", 42, holding, check)
    assert busy.value.code == "MAPPING_WINDOW_BUSY"
    finish.set()
    with pytest.raises(KernelFault) as revoked:
        await pending
    assert revoked.value.code == "REVOKED"
    assert not holding.freezing
    host.close_handle.assert_called_once_with("new")
    holding.lease.close.assert_not_called()


@pytest.mark.skipif(os.name != "posix", reason="需要 Unix 描述符")
async def test_darwin_file_offer_and_snapshot_lease(monkeypatch):
    from ghrah_kernel import darwin_mapping as host

    if sys.platform == "linux":
        # 文件、套接字、SCM_RIGHTS 和锁均实际使用，仅身份核对采用本机接口。
        monkeypatch.setattr(host, "peer", mapping._linux_peer)
        monkeypatch.setattr(mapping, "sys", SimpleNamespace(platform="darwin"))

    async def receive(lease, write):
        offer = host.Offer()
        try:
            fd = lease.prepare(write=write)
            authorized = Mock()
            task = offer.arm(fd, SimpleNamespace(pid=os.getpid()), authorized, lease.stop_sending)
            received = await mapping.receive_descriptor(offer.metadata())
            assert await task
            authorized.assert_called_once()
            assert not os.get_inheritable(received)
            return received
        finally:
            offer.close()
            assert not os.path.exists(offer.address)

    staging = host.allocate(8193)
    writer = host.Lease(staging)
    try:
        fd = await receive(writer, True)
        with mapping.map_descriptor(fd, 8193, write=True) as region:
            region[:] = b"x" * 8193
            assert not writer.released()
            frozen = await host.freeze(staging, 8192)
            region[:] = b"y" * 8193
        assert writer.released()
    finally:
        writer.close()
        host.close_handle(staging)
    reader = host.Lease(frozen)
    try:
        fd = await receive(reader, False)
        assert os.fstat(fd).st_size == 8192
        with pytest.raises(OSError):
            os.write(fd, b"z")
        with mapping.map_descriptor(fd, 8192) as region:
            assert region[:] == b"x" * 8192
            assert not reader.released()
        assert reader.released()
    finally:
        reader.close()
        host.close_handle(frozen)
