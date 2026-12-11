"""Unit tests for BFR Relay HPC client (100% mocked transport; zero live jobs submitted)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from starccm_connector.config import ConnectorConfig
from starccm_connector.hpc import HpcRelayClient, validate_job_name
from starccm_connector.server import build_server


def test_validate_job_name() -> None:
    assert validate_job_name("Baseline.sim") is None
    assert validate_job_name("DY_FC_B27Baseline_Straight_20261211.sim") is None
    assert validate_job_name("bad name.sim") is not None
    assert validate_job_name("DY_FC_Test_Straight_20261399.sim") is not None
    assert validate_job_name("not_matching.sim") is not None


def test_hpc_client_mocked_flow(tmp_path: Path) -> None:
    login_count = 0

    def fake_transport(
        method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        nonlocal login_count
        if url.endswith("/api/login"):
            login_count += 1
            assert json.loads((body or b"{}").decode())["passphrase"] == "test-pass"
            return 200, {"token": f"tok-{login_count}"}
        if headers.get("X-BFR-Token") != f"tok-{login_count}":
            return 401, {"error": "unauthorized"}
        if url.endswith("/api/jobs"):
            return 200, {
                "runs": [
                    {"run_id": "OLD_RUN", "ts": 100, "cores": 96},
                    {"run_id": "NEW_RUN", "ts": 200, "cores": 96},
                ]
            }
        if url.endswith("/api/submit"):
            assert body and b'name="cores"\r\n\r\n96' in body
            assert b'name="partition"\r\n\r\ngreen' in body
            return 200, {"run_id": "DY_FC_Test_Straight_20261211", "pbs_id": "999.jman", "cores": 96}
        if "/api/tail/NEW_RUN" in url:
            return 200, {
                "exists": True,
                "log": "Meshing Part 1 of 1 : 0_Fluid\nFailed meshing part 1 of 1 : 0_Fluid\nSurface intersects self.\n",
            }
        if url.endswith("/api/results"):
            return 200, {"results": {"NEW_RUN": [["ClA", -1.7, ""], ["CdA", 0.7, ""], ["Cell Count", 19e6, ""]]}}
        return 404, {"error": "not found"}

    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sb", hpc_passphrase="test-pass")
    client = HpcRelayClient(cfg, transport=fake_transport)

    jobs = client.list_jobs(limit=1)
    assert jobs["total"] == 2 and jobs["runs"][0]["run_id"] == "NEW_RUN"
    assert login_count == 1

    sim = tmp_path / "DY_FC_Test_Straight_20261211.sim"
    sim.write_bytes(b"MOCK_SIM")
    sub = client.submit_job(sim)  # defaults: partition='green', cores=96
    assert sub["submitted"] is True and sub["cores"] == 96
    assert login_count == 1  # token reused

    # Local validation blocks bad job names before any HTTP call
    bad = client.submit_job(sim, job_name="bad name.sim")
    assert bad["submitted"] is False and "spaces" in bad["error"]

    log = client.get_job_log("NEW_RUN")
    assert log["exists"] is True and log["mesh_diagnosis"]["diagnosis"][0]["class"] == "self_intersection"

    res = client.get_results("NEW_RUN")
    assert res["found"] is True and res["summary"]["ClA"]["value"] == -1.7


@pytest.mark.asyncio
async def test_mcp_registers_hpc_tools_without_delete(tmp_path: Path) -> None:
    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sb")
    server = build_server(cfg)
    names = {t.name for t in await server.list_tools()}
    for required in ("hpc_list_jobs", "hpc_submit_job", "hpc_get_job_log", "hpc_get_results"):
        assert required in names
    assert not any("delete" in n for n in names)
