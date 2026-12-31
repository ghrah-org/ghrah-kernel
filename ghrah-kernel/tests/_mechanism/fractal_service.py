# SPDX-License-Identifier: Apache-2.0
"""受控夹具。只允许引导方更改目标，保留可对账的签发和释放数。"""

import asyncio
from pathlib import Path

from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .contracts import BOOTSTRAP
from .liveness import barrier

SPEC = [{"name": "tree", "contract": "tree/v1", "actions": ["manage", "read"]}]


async def serve():
    role = None
    targets = {}
    epochs = {}
    objects = {}
    gate = asyncio.Event()
    gate.set()
    counts = {"read": 0, "issued": 0, "closed": 0, "waiting": False}

    async def open_object(ctx, path):
        details = ctx.fractal
        if details and details["mode"] == "resolve":
            branch = objects[ctx.provider_object_id]
            target = targets.get((branch, path), targets.get(path))
            if not target:
                raise ProviderFault("ACCESS_DENIED", "此分支尚未接纳")
            return {
                "result": "admitted",
                **target,
                "grant_id": branch + "-" + path,
                "path": branch,
            }
        if not details and (role != "root" or path not in ("/a", "/b")):
            raise ProviderFault("ACCESS_DENIED", "不能从根直接打开")
        branch = path if details else path[1:]
        counts["issued"] += 1
        ref = f"obj-{counts['issued']}"
        objects[ref] = branch
        if not gate.is_set():
            counts["waiting"] = True
            await gate.wait()
            counts["waiting"] = False
        leaf = role == "leaf" or (details and details["grant_id"].endswith("-local"))
        actions = ["read"] if leaf else []
        return {
            "result": "opened",
            "provider_object_id": ref,
            "actions": actions,
            "derive": not leaf,
            "grant": {
                "principal": ctx.principal,
                "allowed_actions": actions,
                "grant_id": "object-" + role,
                "revision": 1,
                "expiry": float("inf"),
                "depth_left": 0,
                "transfer_policy": {"kind": "none"},
            },
        }

    async def invoke(ctx, action, data):
        if action == "read":
            counts["read"] += 1
            value = objects[ctx.provider_object_id]
            if root and "hold" in data:
                index = int(data["hold"])
                (root / f"entered-{index}").touch()
                await barrier(root / "release", timeout=10)
            if not gate.is_set():
                counts["waiting"] = True
                try:
                    await gate.wait()
                finally:
                    counts["waiting"] = False
            return ProviderResult(value, "NO_EFFECT")
        if ctx.principal != BOOTSTRAP or ctx.provider_object_id != "root":
            raise ProviderFault("ACCESS_DENIED", "须由引导方装配")
        if "branch" in data:
            key = (data["branch"], data["key"])
            generation = data["generation"]
            if "target" in data:
                if key in targets or generation <= epochs.get(key, 0):
                    raise ProviderFault("STALE_REFERENCE", "旧代或重复接纳")
                targets[key] = {**data["target"], "generation": generation}
                epochs[key] = generation
            elif key not in targets or epochs[key] != generation:
                raise ProviderFault("STALE_REFERENCE", "迟到撤回")
            else:
                del targets[key]
        if "targets" in data:
            targets.update(data["targets"])
        if "pause" in data:
            (gate.clear if data["pause"] else gate.set)()
        return ProviderResult(dict(counts), "NO_EFFECT")

    def close(_scheme, ref):
        del objects[ref]
        counts["closed"] += 1

    async with connect_worker(requires_ns_root=False) as worker:
        role = worker.configuration["role"]
        root = Path(worker.configuration["gate"]) if "gate" in worker.configuration else None
        await Provider(
            worker.endpoint,
            worker.enrollment,
            SPEC,
            accept_fractal=role != "old",
            open_handler=open_object,
            invoke_handler=invoke,
            close_handler=close,
        ).serve()


if __name__ == "__main__":
    asyncio.run(serve())
