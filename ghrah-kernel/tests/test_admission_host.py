# SPDX-License-Identifier: Apache-2.0
"""直接宿主在丢回执、范围变动和有界保留时的本地裁决。"""

import asyncio
from dataclasses import replace

import pytest

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.admission import AdmissionHost, Candidate, Origin
from ghrah_kernel.provider import ProviderFault

ADMIN = ProviderContext("admin", "control", None, "scope", "issuer", "root")
READ = ProviderContext(
    "reader",
    "public",
    None,
    "scope",
    "issuer",
    "object",
    fractal={"mode": "resolve", "generation": 1, "contract": "child/v1"},
)
ORIGIN = Origin("object:1", ("root-sid", "grant", 1))
ADMIT = {
    "task": "admit",
    "branch": ORIGIN.branch,
    "key": "leaf",
    "generation": 1,
    "scheme_id": "target",
    "domain_id": "domain",
    "operation_id": "bind",
    "source_scheme_id": "root-sid",
    "source_grant_id": "grant",
    "source_generation": 1,
}


class Connection:
    session = {"fractal_read_v1": True}

    def __init__(self):
        self.requests = []

    async def revoke(self, row):
        self.requests.append(row)
        if len(self.requests) == 1:
            raise TimeoutError()
        return {"reserved": True, **row}


def test_local_permissions_and_unconfirmed_reservation():
    async def run():
        client = Connection()
        c = Candidate(
            ORIGIN.branch,
            "leaf",
            "local-grant",
            "child/v1",
            "public",
            frozenset({"viewer"}),
            frozenset({"reader"}),
            nested=True,
        )
        host = AdmissionHost(
            client,
            scheme_id="issuer",
            scope="scope",
            contract="directory/v1",
            bootstrap="admin",
            candidates=[c],
        )
        viewer = replace(READ, principal="viewer")
        with pytest.raises(TimeoutError):
            await host.manage(ADMIN, ADMIT)
        assert host.discover(viewer, ORIGIN).value["keys"] == {}
        with pytest.raises(ProviderFault) as blocked:
            await host.manage(ADMIN, dict(ADMIT, operation_id="replace"))
        assert blocked.value.code == "STALE_REFERENCE"
        with pytest.raises(ProviderFault) as missing:
            await host.manage(ADMIN, {"task": "lookup", "operation_id": "bind"})
        assert missing.value.code == "NOT_FOUND"
        original = await host.manage(ADMIN, ADMIT)
        assert original.reported_effect == "EFFECT_OCCURRED"
        assert (await host.manage(ADMIN, ADMIT)).reported_effect == "NO_EFFECT"
        assert len(client.requests) == 2 and client.requests[0] == client.requests[1]
        assert host.discover(viewer, ORIGIN).value["keys"] == {"leaf": 1}
        assert not host.discover(READ, ORIGIN).value["keys"]
        assert host.resolve(READ, ORIGIN, "leaf")["grant_id"] == "local-grant"
        with pytest.raises(ProviderFault):
            host.resolve(viewer, ORIGIN, "leaf")
        with pytest.raises(ProviderFault):
            host.discover(replace(viewer, resolution_scope="other"), ORIGIN)
        for upstream in [
            ("new-sid", "grant", 1),
            ("root-sid", "other", 1),
            ("root-sid", "grant", 2),
        ]:
            changed = Origin(ORIGIN.branch, upstream)
            assert not host.discover(viewer, changed).value["keys"]
            with pytest.raises(ProviderFault):
                host.resolve(READ, changed, "leaf")
        stop = {
            "task": "withdraw",
            "operation_id": "stop",
            "generation": 1,
            "branch": ORIGIN.branch,
            "key": "leaf",
        }
        await host.manage(ADMIN, stop)
        assert not host.discover(viewer, ORIGIN).value["keys"]
        with pytest.raises(ProviderFault) as withdrawn:
            host.resolve(READ, ORIGIN, "leaf")
        assert withdrawn.value.code == "REVOKED"
        with pytest.raises(ProviderFault):
            await host.manage(ADMIN, dict(ADMIT, operation_id="again", generation=2))
        assert (
            await host.manage(ADMIN, {"task": "lookup", "operation_id": "bind"})
        ).value == original.value
        assert not host.discover(viewer, ORIGIN).value["keys"]

    asyncio.run(run())
