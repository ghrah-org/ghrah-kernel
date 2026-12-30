# SPDX-License-Identifier: Apache-2.0

"""Darwin 的无名文件快照、独立文件锁和一次性 Unix 套接字交接。"""

import asyncio
import ctypes
import fcntl
import os
import secrets
import socket
from collections.abc import Callable
from contextlib import suppress
from tempfile import TemporaryDirectory, mkstemp

from .mapping import offer_descriptor


def peer(connection: socket.socket) -> tuple[int, int]:
    """核对本地套接字另一端的进程和有效用户。"""
    # XNU <sys/un.h> 中的 SOL_LOCAL 和 LOCAL_PEERPID。
    pid = connection.getsockopt(0, 2)
    uid, gid = ctypes.c_uint(), ctypes.c_uint()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.getpeereid(connection.fileno(), ctypes.byref(uid), ctypes.byref(gid)):
        raise OSError(ctypes.get_errno(), "无法核对映射交接用户")
    return pid, uid.value


class File:
    """内核观察端和交付端分别打开，在任何正文写入前删除路径。"""

    def __init__(self, *, writable: bool):
        writer, path = mkstemp(prefix="ghrah-map-")
        self.sending = None
        try:
            try:
                self.sending = os.open(path, os.O_RDWR if writable else os.O_RDONLY)
                self.observer = os.open(path, os.O_RDONLY)
            finally:
                os.unlink(path)
        except BaseException:
            os.close(writer)
            if self.sending is not None:
                os.close(self.sending)
            if hasattr(self, "observer"):
                os.close(self.observer)
            raise
        self.writer = writer

    def finish(self) -> None:
        """关闭唯一用于构造内容的内核写端。"""
        os.close(self.writer)
        self.writer = None


def close_handle(handle: File) -> None:
    """释放内核仍持有的文件描述符。"""
    for fd in (handle.writer, handle.sending, handle.observer):
        if fd is not None:
            os.close(fd)


def allocate(capacity: int) -> File:
    """分配一次性暂存文件，生产者无法取得后续快照的写端。"""
    handle = File(writable=True)
    try:
        os.ftruncate(handle.writer, capacity)
        handle.finish()
        return handle
    except BaseException:
        close_handle(handle)
        raise


def _publish(source: int, length: int) -> File:
    try:
        result = File(writable=False)
        try:
            remaining = max(1, length)
            offset = 0
            while remaining:
                block = os.pread(source, min(remaining, 1 << 20), offset)
                if not block or os.write(result.writer, block) != len(block):
                    raise OSError("映射快照复制不完整")
                offset += len(block)
                remaining -= len(block)
            result.finish()
            return result
        except BaseException:
            close_handle(result)
            raise
    finally:
        os.close(source)


async def freeze(handle: File, length: int) -> File:
    """独立复制有效前缀，即使旧写端存活也不能修改已发布内容。"""
    work = asyncio.create_task(asyncio.to_thread(_publish, os.dup(handle.observer), length))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        with suppress(OSError):
            close_handle(await work)
        raise


class Lease:
    """通过独立打开的描述符观察 SDK 视图保留的文件锁。"""

    def __init__(self, handle: File):
        self.observer = os.dup(handle.observer)
        self.sending, handle.sending = handle.sending, None

    def prepare(self, *, write: bool) -> int:
        """每个文件只交付一次，读写权限由创建时的打开模式决定。"""
        fcntl.flock(self.sending, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return self.sending

    def stop_sending(self) -> None:
        """发送或撤回后立即放弃发送端的锁引用。"""
        if self.sending is not None:
            os.close(self.sending)
            self.sending = None

    def released(self, *, closed: bool = False) -> bool:
        """最后一个持锁的交付描述符关闭后才可结算。"""
        try:
            fcntl.flock(self.observer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(self.observer, fcntl.LOCK_UN)
        return True

    def close(self) -> None:
        """关闭租约自身的描述符。"""
        self.stop_sending()
        os.close(self.observer)


class Offer:
    """在短路径私有目录中创建只交付一次的套接字。"""

    def __init__(self):
        self.token = secrets.token_bytes(32)
        self.folder = TemporaryDirectory(dir="/tmp", prefix="ghrah-")
        self.address = self.folder.name + "/map"
        self.task = None
        try:
            self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.socket.setblocking(False)
            self.socket.bind(self.address)
            self.socket.listen(4)
        except BaseException:
            self.close()
            raise

    def metadata(self) -> dict:
        """回执只包含交接地址、令牌和内核身份。"""
        return {"address": self.address, "token": self.token.hex(), "kernel_pid": os.getpid()}

    def arm(
        self,
        handle: int | File,
        process: asyncio.subprocess.Process,
        authorize: Callable[[], None],
        delivered: Callable[[], None] | None = None,
        *,
        write: bool = False,
    ) -> asyncio.Task[bool]:
        """绑定受管进程和单次授权。"""
        fd = handle.sending if isinstance(handle, File) else handle
        self.task = asyncio.create_task(
            offer_descriptor(self.socket, self.token, fd, process.pid, authorize, delivered)
        )
        return self.task

    def close(self) -> None:
        """撤回交接并移除套接字路径。"""
        if hasattr(self, "socket"):
            self.socket.close()
        self.folder.cleanup()
        if self.task is not None and not self.task.done():
            self.task.cancel()
