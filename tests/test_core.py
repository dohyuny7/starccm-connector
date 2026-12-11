"""Comprehensive test suite for starccm-connector (license-free + local v2506 integration)."""

from __future__ import annotations

from pathlib import Path

import pytest

from starccm_connector.checkpoint import CheckpointManager
from starccm_connector.compiler import MacroCompiler
from starccm_connector.config import ConnectorConfig
from starccm_connector.diagnostics import DiagnosticsService
from starccm_connector.javadoc import JavadocIndex
from starccm_connector.macros import (
    build_inspect_simulation_macro,
    build_mesh_quality_macro,
    build_surface_diagnostics_macro,
    build_surface_repair_macro,
)
from starccm_connector.models import RepairStrategy, SessionMode, SessionTarget
from starccm_connector.runner import MockStarRunner, RealStarRunner, extract_json_payload
from starccm_connector.server import build_server
from starccm_connector.userguide import UserGuideIndex


def test_checkpoint_import_snapshot_and_rollback(tmp_path: Path) -> None:
    original = tmp_path / "airfoil.sim"
    original.write_bytes(b"ORIGINAL_SIM_STATE_V1")

    mgr = CheckpointManager(tmp_path / "sandbox")
    working, cp1 = mgr.prepare_working_copy(original, label="initial")

    assert working != original
    assert working.read_bytes() == b"ORIGINAL_SIM_STATE_V1"
    assert len(mgr.list_checkpoints()) == 1

    # Mutate working copy and take a second checkpoint
    working.write_bytes(b"MUTATED_SIM_STATE_V2")
    cp2 = mgr.create_checkpoint(working, label="after_remesh")
    assert cp2.parent_id == cp1.checkpoint_id
    assert original.read_bytes() == b"ORIGINAL_SIM_STATE_V1"  # Original untouched

    # Roll back to cp1
    mgr.restore_checkpoint(cp1.checkpoint_id, working)
    assert working.read_bytes() == b"ORIGINAL_SIM_STATE_V1"


def test_extract_json_payload() -> None:
    stdout = (
        "STAR-CCM+ banner\n"
        "__STARCCM_CONNECTOR_JSON_START__\n"
        '{"pierced_faces": 0, "ok": true}\n'
        "__STARCCM_CONNECTOR_JSON_END__\n"
        "Done.\n"
    )
    assert extract_json_payload(stdout) == {"pierced_faces": 0, "ok": True}


def test_real_runner_command_building(tmp_path: Path) -> None:
    fake_exe = tmp_path / "STAR-CCM+20.04.007" / "star" / "bin" / "starccm+.bat"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_text("@echo off\n", encoding="utf-8")

    cfg = ConnectorConfig(backend="real", install_root=tmp_path, sandbox_dir=tmp_path / "sb", default_np=8)
    runner = RealStarRunner(cfg)
    macro = tmp_path / "Check.java"

    live_cmd = runner.build_command(macro, SessionTarget(mode=SessionMode.LIVE, host="127.0.0.1", port=47827))
    assert live_cmd == [str(fake_exe), "-host", "127.0.0.1:47827", "-noexit", "-batch", str(macro)]

    batch_cmd = runner.build_command(macro, SessionTarget(mode=SessionMode.BATCH, sim_path="case.sim", np=6))
    assert batch_cmd == [str(fake_exe), "-batch", str(macro), "-np", "6", "case.sim"]


def test_synthetic_javadoc_search_and_get_doc(tmp_path: Path) -> None:
    doc_dir = tmp_path / "html"
    (doc_dir / "star" / "meshing").mkdir(parents=True)
    (doc_dir / "type-search-index.js").write_text(
        'typeSearchIndex = [{"p":"star.meshing","l":"AutoMeshOperation"}];',
        encoding="utf-8",
    )
    (doc_dir / "member-search-index.js").write_text(
        'memberSearchIndex = [{"p":"star.meshing","c":"AutoMeshOperation","l":"execute()","u":"execute()"}];',
        encoding="utf-8",
    )
    (doc_dir / "star" / "meshing" / "AutoMeshOperation.html").write_text(
        """
        <html><body>
        <h1 class="title">Class AutoMeshOperation</h1>
        <div class="type-signature">public class AutoMeshOperation extends MeshOperation</div>
        <section class="class-description"><div class="block">Runs automated meshing.</div></section>
        <section class="method-summary">
            <div class="col-first">Modifier and Type</div>
            <div class="col-second">Method</div>
            <div class="col-last">Description</div>
            <div class="col-first">void</div>
            <div class="col-second">execute()</div>
            <div class="col-last">Executes the mesh operation.</div>
        </section>
        </body></html>
        """,
        encoding="utf-8",
    )

    idx = JavadocIndex(doc_dir)
    hits = idx.search_api("AutoMesh")
    assert hits and hits[0]["qualified_name"] == "star.meshing.AutoMeshOperation"

    doc = idx.get_doc("star.meshing.AutoMeshOperation")
    assert doc["found"] is True
    assert doc["methods"][0]["signature"] == "execute()"


def test_mock_diagnostics_and_autonomous_repair_loop(tmp_path: Path) -> None:
    sim_file = tmp_path / "duct.sim"
    sim_file.write_bytes(b"MOCK_SIM")

    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sandbox")
    runner = MockStarRunner(cfg)
    checkpoints = CheckpointManager(cfg.sandbox_dir)
    compiler = MacroCompiler(cfg)
    svc = DiagnosticsService(cfg, runner, checkpoints, compiler)

    working_sim, _ = checkpoints.prepare_working_copy(sim_file)
    target = SessionTarget(mode=SessionMode.BATCH, sim_path=str(working_sim))

    # 1. Surface defects
    surf = svc.inspect_surface_defects(target, export_png=True)
    assert surf["total_pierced_faces"] == 14
    assert surf["exported_images"] and Path(surf["exported_images"][0]).exists()

    # 2. Volume mesh quality & y+
    mq = svc.inspect_mesh_quality(target, export_png=True)
    assert mq.max_skewness_angle_deg > 85.0
    assert any("buffer layer" in issue for issue in mq.issues)
    assert len(mq.exported_images) == 2

    # 3. Autonomous repair loop resolves pierced faces via surface_wrapper and checkpoints each step
    repair = svc.run_repair_loop(target)
    assert repair["resolved"] is True
    assert repair["remaining_pierced_faces"] == 0
    assert repair["winning_strategy"] == RepairStrategy.SURFACE_WRAPPER.value
    assert len(checkpoints.list_checkpoints()) >= 3


@pytest.mark.asyncio
async def test_mcp_server_registers_all_milestone1_tools(tmp_path: Path) -> None:
    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sandbox")
    server = build_server(cfg)
    tools = await server.list_tools()
    tool_names = {t.name for t in tools}

    expected = {
        "get_connector_status",
        "search_starccm_api",
        "get_starccm_class_doc",
        "search_starccm_user_guide",
        "read_starccm_user_guide_page",
        "import_sim_to_sandbox",
        "create_sim_checkpoint",
        "list_sim_checkpoints",
        "restore_sim_checkpoint",
        "run_java_macro",
        "get_macro_job_status",
        "inspect_mesh_quality",
        "auto_repair_surface_mesh",
    }
    assert expected.issubset(tool_names)


def test_real_v2506_macro_templates_compile_with_javac(tmp_path: Path) -> None:
    """Integration test: compiles all built-in macro templates against local STAR-CCM+ 2506 JARs."""
    cfg = ConnectorConfig()
    compiler = MacroCompiler(cfg)
    if not compiler.available:
        pytest.skip("Local STAR-CCM+ 2506 javac/JARs not installed on this machine.")

    macros = [
        build_inspect_simulation_macro(),
        build_surface_diagnostics_macro(tmp_path),
        build_mesh_quality_macro(tmp_path),
        build_surface_repair_macro(RepairStrategy.SURFACE_WRAPPER, tmp_path),
    ]
    for src in macros:
        res = compiler.compile_source(src)
        assert res.success, f"Macro {res.class_name} failed javac:\n{res.raw_output}"

    # Also verify broken Java fails cleanly with structured errors
    bad = compiler.compile_source("package star.macro; public class BrokenMacro { void x() { int a = ; } }")
    assert not bad.success
    assert bad.errors


def test_synthetic_user_guide_search_and_read(tmp_path: Path) -> None:
    idx_dir = tmp_path / "oxygen-webhelp" / "app" / "search" / "index"
    idx_dir.mkdir(parents=True)
    (idx_dir / "htmlFileInfoList.js").write_text(
        'var htmlFileInfoList = ["GUID-1.html@@@Repairing Pierced Faces@@@Fix pierced faces with Surface Wrapper."];',
        encoding="utf-8",
    )
    (idx_dir / "index-1.js").write_text(
        'var index1 = {"pierced":"0*5*1","wrapper":"0*3*2"};',
        encoding="utf-8",
    )
    (tmp_path / "GUID-1.html").write_text(
        "<html><body><main><h1>Repairing Pierced Faces</h1><p>Use Surface Wrapper to close leaks.</p></main></body></html>",
        encoding="utf-8",
    )

    ug = UserGuideIndex(tmp_path)
    hits = ug.search("pierced faces")
    assert hits and hits[0]["page"] == "GUID-1.html"

    page = ug.read_page("GUID-1.html")
    assert page["found"] is True
    assert "Surface Wrapper" in page["content"]


def test_restore_checkpoint_rejects_outside_sandbox(tmp_path: Path) -> None:
    orig_sim = tmp_path / "original.sim"
    orig_sim.write_bytes(b"ORIGINAL")
    mgr = CheckpointManager(tmp_path / "sandbox")
    _, cp = mgr.prepare_working_copy(orig_sim)

    with pytest.raises(ValueError, match="outside sandbox_dir"):
        mgr.restore_checkpoint(cp.checkpoint_id, orig_sim)


@pytest.mark.asyncio
async def test_async_macro_job_and_compact_result(tmp_path: Path) -> None:
    import asyncio
    import json

    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sandbox")
    server = build_server(cfg)

    sim_file = tmp_path / "sandbox" / "working" / "car.sim"
    sim_file.parent.mkdir(parents=True, exist_ok=True)
    sim_file.write_bytes(b"MOCK_SIM")

    res = await server.call_tool(
        "run_java_macro",
        {
            "java_source": "package star.macro; public class AsyncTestMacro extends StarMacro { public void execute() {} }",
            "verify_compile": False,
            "async_run": True,
            "mode": "batch",
            "sim_path": str(sim_file),
        },
    )
    launch_data = json.loads(res.content[0].text)
    assert launch_data["stage"] == "queued"
    job_id = launch_data["job_id"]

    status_data: dict = {}
    for _ in range(30):
        poll = await server.call_tool("get_macro_job_status", {"job_id": job_id})
        status_data = json.loads(poll.content[0].text)
        if status_data["status"] != "running":
            break
        await asyncio.sleep(0.05)

    assert status_data["status"] == "done"
    assert status_data["success"] is True
    assert status_data["execution_result"]["payload"]["status"] == "ok"

    from starccm_connector.server import _compact_exec_result

    compacted = _compact_exec_result(
        {"stdout": "Simcenter STAR-CCM+ 2506\nCopyright Siemens\nDONE", "stderr": "", "command": ["starccm+"]},
        debug=False,
    )
    assert compacted == {"stdout": "DONE"}
