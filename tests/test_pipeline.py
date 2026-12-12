"""Tests for Milestone 2/3 pipeline: session launcher, y+ math, solver monitor, GCI, scenes, and javac checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from starccm_connector.checkpoint import CheckpointManager
from starccm_connector.compiler import MacroCompiler
from starccm_connector.config import ConnectorConfig
from starccm_connector.models import SessionMode, SessionTarget
from starccm_connector.pipeline import (
    PipelineService,
    calculate_yplus_prism_settings,
    suggest_reports_for_domain,
)
from starccm_connector.pipeline_macros import (
    build_clear_mesh_and_solution_macro,
    build_configure_mesh_macro,
    build_configure_physics_macro,
    build_configure_scene_macro,
    build_create_report_macro,
    build_create_section_plane_macro,
    build_find_surfaces_in_bbox_macro,
    build_fluid_domain_macro,
    build_import_cad_macro,
    build_inspect_mesh_pipeline_macro,
    build_run_and_extract_macro,
    build_run_solver_chunk_macro,
    build_set_boundary_condition_macro,
    build_set_parameter_macro,
    build_tune_solver_macro,
)
from starccm_connector.runner import MockStarRunner
from starccm_connector.server import build_server
from starccm_connector.session import SessionManager
from starccm_connector.solver import SolverAndStudyService, analyze_solver_log, compute_roache_gci


def test_session_launcher_gui_headless_and_single_license_guard(tmp_path: Path) -> None:
    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sb", default_np=6)
    runner = MockStarRunner(cfg)
    sm = SessionManager(cfg, runner)

    # Server command always uses -server -np <cores> -port <port>
    srv_cmd = sm.build_server_command(np=8, port=47827, new_sim=True)
    assert "-server" in srv_cmd
    assert "-np" in srv_cmd and "8" in srv_cmd
    assert "-new" in srv_cmd

    # GUI attach command joins via -host <host>:<port>
    gui_cmd = sm.build_gui_attach_command("localhost", 47827)
    assert "-host" in gui_cmd and "localhost:47827" in gui_cmd
    assert "-port" not in gui_cmd

    # Launch + single-license guard prevents second simultaneous session
    res1 = sm.launch(ui_mode="gui", np=8)
    assert res1["launched"] is True
    assert "server_command" not in res1["session"]
    assert res1["session"]["port"] == 47827
    res2 = sm.launch(ui_mode="gui", np=4)
    assert res2["launched"] is False
    assert "already active" in res2["error"]

    # Default target auto-routes to active live session
    tgt = sm.default_target()
    assert tgt.mode == SessionMode.LIVE
    assert tgt.np == 8

    stopped = sm.stop()
    assert stopped["stopped"] is True
    assert sm.get_status()["active"] is False


def test_session_port_collision_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_exe = tmp_path / "STAR-CCM+20.04.007" / "star" / "bin" / "starccm+.bat"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_text("@echo off\n", encoding="utf-8")

    cfg = ConnectorConfig(backend="real", install_root=tmp_path, sandbox_dir=tmp_path / "sb")
    sm = SessionManager(cfg, MockStarRunner(cfg))

    # Simulate an orphaned server occupying port 47827
    monkeypatch.setattr("starccm_connector.session._is_port_open", lambda host, port, timeout=0.5: port == 47827)

    blocked = sm.launch(ui_mode="headless", port=47827)
    assert blocked["launched"] is False
    assert blocked["port_in_use"] is True

    # attach_existing=True connects cleanly without spawning a duplicate server
    attached = sm.launch(ui_mode="headless", port=47827, attach_existing=True)
    assert attached["launched"] is True
    assert attached["attached_existing"] is True

    # Mock OS kill/verify calls so unit test doesn't touch real host processes
    monkeypatch.setattr("starccm_connector.session._kill_pid_tree", lambda pid: None)
    monkeypatch.setattr("starccm_connector.session._kill_image_names", lambda: ["starccm+.exe", "mpiexec.exe"])
    monkeypatch.setattr("starccm_connector.session.list_running_starccm_processes", list)
    stop_res = sm.stop(kill_all=True)
    assert stop_res["stopped"] is True
    assert stop_res["verified_clean"] is True
    assert stop_res["remaining_processes"] == []
    assert "starccm+.exe" in stop_res["killed_images"]


def test_yplus_calculator_and_report_suggestions() -> None:
    res = calculate_yplus_prism_settings(velocity_m_s=30.0, char_length_m=1.0, target_yplus=1.0, prism_layers=12)
    assert res["reynolds_number"] > 1_000_000
    assert 1e-6 < res["first_layer_thickness_m"] < 1e-4
    assert res["total_prism_thickness_m"] > res["first_layer_thickness_m"] * 12
    assert "low-Re" in res["regime"]

    aero_reps = suggest_reports_for_domain("external_aero")
    assert any("Drag" in r["name"] for r in aero_reps)
    internal_reps = suggest_reports_for_domain("internal_flow")
    assert any("Mass_Flow" in r["name"] for r in internal_reps)


def test_solver_log_analyzer() -> None:
    bad_log = "Iter 45: AMG solver diverged! Floating point exception (NaN) detected. Reversed flow on 12 faces."
    diag = analyze_solver_log(bad_log)
    assert diag["status"] == "diverged_or_crashed"
    cats = {f["category"] for f in diag["findings"]}
    assert "floating_point_divergence" in cats
    assert "amg_linear_solver_failure" in cats
    assert "reversed_flow_at_outlet" in cats

    clean = analyze_solver_log("Iter 100: Continuity 1.2e-4 X-mom 4.5e-5")
    assert clean["status"] == "healthy"


def test_setup_tools_save_sim_only_in_batch_mode(tmp_path: Path) -> None:
    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sb")
    runner = MockStarRunner(cfg)
    pipeline = PipelineService(cfg, runner)
    solver = SolverAndStudyService(cfg, runner, CheckpointManager(cfg.sandbox_dir))
    macros = cfg.sandbox_dir / "macros"
    batch = SessionTarget(mode=SessionMode.BATCH, sim_path=str(tmp_path / "case.sim"))
    live = SessionTarget(mode=SessionMode.LIVE, host="localhost", port=47827)

    pipeline.set_boundary_condition(batch, "Fluid", "Inlet", "velocity_inlet", 20.0)
    assert "saveState" in (macros / "SetBoundaryConditionMacro.java").read_text()
    solver.tune_solver(batch, courant_number=50.0)
    assert "saveState" in (macros / "TuneSolverSettingsMacro.java").read_text()

    pipeline.set_boundary_condition(live, "Fluid", "Inlet", "velocity_inlet", 20.0)
    assert "saveState" not in (macros / "SetBoundaryConditionMacro.java").read_text()
    pipeline.inspect_mesh_pipeline(batch)
    assert "saveState" not in (macros / "InspectMeshPipelineMacro.java").read_text()


def test_roache_gci_math_and_on_demand_study(tmp_path: Path) -> None:
    gci = compute_roache_gci([320_000, 880_000, 2_410_000], [0.3185, 0.3042, 0.3008])
    assert gci["convergence_type"] == "monotonic"
    assert gci["gci_fine_percent"] < 2.0
    assert gci["converged"] is True

    sim = tmp_path / "wing.sim"
    sim.write_bytes(b"MOCK")
    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sb")
    runner = MockStarRunner(cfg)
    cps = CheckpointManager(cfg.sandbox_dir)
    working, _ = cps.prepare_working_copy(sim)
    svc = SolverAndStudyService(cfg, runner, cps)

    study = svc.run_mesh_refinement_study(
        target=SessionTarget(mode=SessionMode.BATCH, sim_path=str(working)),
        part_names=["Fluid"],
        coarse_base_size_m=0.08,
        qoi_report_name="Drag_Coefficient_Cd",
    )
    assert len(study["levels"]) == 3
    assert study["gci"]["converged"] is True
    assert Path(study["exported_images"][0]).exists()


@pytest.mark.asyncio
async def test_mcp_server_registers_full_pipeline_tools(tmp_path: Path) -> None:
    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sb")
    server = build_server(cfg)
    names = {t.name for t in await server.list_tools()}
    for required in [
        "launch_starccm_session",
        "stop_starccm_session",
        "inspect_simulation_tree",
        "import_cad_geometry",
        "build_fluid_domain",
        "calculate_yplus_prism",
        "configure_mesh_pipeline",
        "configure_physics_continuum",
        "set_boundary_condition",
        "create_report_and_monitor",
        "tune_solver_settings",
        "run_and_monitor_solver",
        "run_mesh_refinement_study",
        "create_section_plane",
        "configure_scene",
        "inspect_mesh_pipeline",
        "find_surfaces_in_bbox",
        "set_parameter",
        "clear_mesh_and_solution",
        "get_macro_job_status",
    ]:
        assert required in names


def test_real_v2506_pipeline_macros_compile_with_javac(tmp_path: Path) -> None:
    """Integration test: compiles all 10 new pipeline Java macros against local STAR-CCM+ 2506 JARs."""
    cfg = ConnectorConfig()
    compiler = MacroCompiler(cfg)
    if not compiler.available:
        pytest.skip("Local STAR-CCM+ 2506 javac/JARs not installed.")

    macros = [
        build_import_cad_macro(tmp_path / "part.step"),
        build_fluid_domain_macro(
            "WindTunnel",
            (-2.0, -1.0, -1.0),
            (6.0, 1.0, 1.0),
            subtract_parts=["Wing"],
            refinement_boxes=[{"name": "WakeBox", "min_corner": [-0.5, -0.3, -0.3], "max_corner": [3.0, 0.3, 0.3]}],
        ),
        build_configure_mesh_macro(["Fluid"], mesher="polyhedral"),
        build_configure_mesh_macro(["Fluid"], mesher="polyhedral", dimension="2d", class_name="ConfigureMesh2DMacro"),
        build_fluid_domain_macro("Cyl2D", (-1.0, -1.0, 0.0), (5.0, 1.0, 0.1), dimension="2d", class_name="BuildFluid2DMacro"),
        build_configure_physics_macro(turbulence_model="k_omega_sst"),
        build_configure_physics_macro(flow_model="coupled", turbulence_model="laminar", dimension="2d", class_name="ConfigurePhysics2DMacro"),
        build_set_boundary_condition_macro("Fluid", "Inlet", "velocity_inlet", value=25.0),
        build_create_report_macro("Cd", "force_coefficient", "Fluid", ["Wing"]),
        build_tune_solver_macro(velocity_urf=0.6, pressure_urf=0.2, courant_number=5.0),
        build_run_solver_chunk_macro(steps=50, residuals_png_path=tmp_path / "res.png"),
        build_run_and_extract_macro(steps=50, report_names=["Cd"]),
        build_create_section_plane_macro("MidPlane", (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        build_configure_scene_macro("VelScene", "scalar", tmp_path / "vel.png"),
        build_inspect_mesh_pipeline_macro(),
        build_find_surfaces_in_bbox_macro((-1.0, -0.7, 0.0, -0.8, -0.6, 0.3), part_name="0_Fluid", padding=0.01),
        build_set_parameter_macro("Base_Size", "40 mm"),
        build_clear_mesh_and_solution_macro(save_after=True),
    ]
    for src in macros:
        res = compiler.compile_source(src)
        assert res.success, f"Pipeline macro {res.class_name} failed javac:\n{res.raw_output}"


def test_split_definition_units() -> None:
    from starccm_connector.pipeline_macros import split_definition_units

    assert split_definition_units("40 mm") == ("40", "mm")
    assert split_definition_units("-5 mm") == ("-5", "mm")
    assert split_definition_units("15deg") == ("15", "deg")
    assert split_definition_units("1e-3 m") == ("1e-3", "m")
    assert split_definition_units("0.04") == ("0.04", None)
    assert split_definition_units("${Base_Size} * 2") == ("${Base_Size} * 2", None)


def test_set_parameter_macro_sets_units_and_validates() -> None:
    with_units = build_set_parameter_macro("Base_Size", "40 mm")
    assert 'hasObject("mm")' in with_units
    assert 'setDefinitionAndUnits("40"' in with_units
    assert "evaluate()" in with_units
    plain = build_set_parameter_macro("Base_Size", "0.04")
    assert 'setDefinition("0.04")' in plain
    assert "hasObject" not in plain
    assert "evaluate()" in plain


def test_set_parameter_fails_when_star_rejects_definition(tmp_path: Path) -> None:
    from starccm_connector.models import MacroExecutionResult
    from starccm_connector.pipeline import PipelineService

    class RejectingRunner(MockStarRunner):
        def run_macro(self, macro_path, target, timeout_seconds=None, mock_hint=None):
            return MacroExecutionResult(
                success=True, exit_code=0, duration_seconds=0.1,
                payload={"parameter": "Base_Size", "error": 'Cannot evaluate expression "2.0 x"'},
            )

    cfg = ConnectorConfig(backend="mock", sandbox_dir=tmp_path / "sb")
    pipeline = PipelineService(cfg, RejectingRunner(cfg))
    target = SessionTarget(mode=SessionMode.LIVE, host="localhost", port=47827)
    res = pipeline.set_parameter(target, "Base_Size", "2.0 x")
    assert res["success"] is False
    assert "Cannot evaluate" in res["payload"]["error"]
