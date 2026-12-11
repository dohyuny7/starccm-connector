"""FastMCP server exposing the full Simcenter STAR-CCM+ 2506 CFD pipeline to AI agents."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from starccm_connector.checkpoint import CheckpointManager
from starccm_connector.compiler import MacroCompiler, extract_public_class_name
from starccm_connector.config import ConnectorConfig
from starccm_connector.diagnostics import DiagnosticsService
from starccm_connector.hpc import HpcRelayClient, PartitionName
from starccm_connector.javadoc import JavadocIndex
from starccm_connector.mesh_log import diagnose_mesh_log as _diagnose_mesh_log
from starccm_connector.models import RepairStrategy
from starccm_connector.pipeline import (
    PipelineService,
    calculate_yplus_prism_settings,
    suggest_reports_for_domain,
)
from starccm_connector.runner import create_runner
from starccm_connector.session import SessionManager
from starccm_connector.solver import SolverAndStudyService, analyze_solver_log
from starccm_connector.userguide import UserGuideIndex

STARCCM_MCP_INSTRUCTIONS = """Simcenter STAR-CCM+ 2506 (20.04.007) MCP Connector — Quick API & Efficiency Cheat Sheet:
- Client connection: Always `-host <host>:<port>` (never `-host <host> -port <port>`).
- 2D workflows: Pass `dimension="2d"` to `build_fluid_domain` (runs `PrepareFor2dOperation`), `configure_mesh_pipeline` (`AutoMeshOperation2d` + `star.twodmesher.DualAutoMesher2d`), and `configure_physics_continuum` (`TwoDimensionalModel`).
- Solver choice: Prefer `flow_model="coupled"` (`CoupledFlowModel`) for steady laminar/external wakes (converges cleanly where Segregated Flow oscillates).
- Composite solve: Use `run_and_extract` to step the solver and return compact JSON (`current_iteration`, `total_cells`, `reports`, `log_path`) in one turn.
- Mesh failures: never read raw mesher logs. Use `diagnose_mesh_log` (also auto-attached as `mesh_diagnosis` in macro payloads), `inspect_mesh_pipeline` (ops + custom controls + empty-binding audit), and `find_surfaces_in_bbox` (map defect bboxes to PartSurfaces + controls). Apply `ranked_fixes` in order; Surface Wrapper is last resort.
- Custom macros: batch read-only inspections into a single `run_java_macro` when no curated tool exists, and pass `timeout_seconds=300`–`600` for heavy full-car meshing runs.
- v2506 Java API quirks (if `run_java_macro` is needed):
  * `FvRepresentation.getCellCount()` takes NO arguments.
  * `ModelManager.getModel(Class)` throws if absent — check `has(Class)` first.
  * `sim.getSceneManager().createScene(name)` appends `" 1"` unless `scene.setPresentationName(name)` is called.
  * 2D volumetric controls use `VolumeControlResurfacerSizeOption` on `AutoMeshOperation2d` + `DualAutoMesher2d`.
  * `sim.getContinuumManager().getObjects()` (not `getContinua()`).
  * `ThreeDimensionalModel` / `TwoDimensionalModel` live in `star.metrics.*`.
  * `GroupsManager.groupObjects(name, objs, true)` copies (doesn't move) and creates `<name> 2` if `name` exists — collect existing + new, `remove` old group, then recreate and verify `gm.getObjects()`.
  * `GlobalParameterManager.getObject(name)` returns `NamedObject` (cast to `ScalarGlobalParameter`); `GeometryPart` has no `getBoundingBox()`; `MonitorIterationStoppingCriterion.getCriterionType()`.
  * For >3-min local mesh/solve macros, pass `async_run=True` to `run_java_macro` and poll `get_macro_job_status(job_id)` to avoid the MCP client timeout.
"""


def _compact_exec_result(data: dict[str, Any], debug: bool = False) -> dict[str, Any]:
    if debug:
        return data
    out = dict(data)
    out.pop("command", None)
    if not out.get("stderr"):
        out.pop("stderr", None)
    if not out.get("exported_images"):
        out.pop("exported_images", None)
    stdout = out.get("stdout")
    if isinstance(stdout, str):
        lines = [
            ln for ln in stdout.splitlines()
            if not ln.startswith(("Simcenter STAR-CCM+", "Copyright ", "Connected to ", "Playing macro "))
        ]
        out["stdout"] = "\n".join(lines).strip()
    return out


def build_server(config: ConnectorConfig | None = None) -> MCPServer:
    """Create and configure the STAR-CCM+ MCP server instance."""
    cfg = config or ConnectorConfig()
    runner = create_runner(cfg)
    checkpoints = CheckpointManager(cfg.sandbox_dir)
    javadoc = JavadocIndex(cfg.javadoc_dir)
    user_guide = UserGuideIndex(cfg.user_guide_dir)
    compiler = MacroCompiler(cfg)
    sessions = SessionManager(cfg, runner)
    diagnostics = DiagnosticsService(cfg, runner, checkpoints, compiler)
    pipeline = PipelineService(cfg, runner)
    solver = SolverAndStudyService(cfg, runner, checkpoints)
    hpc = HpcRelayClient(cfg)
    macro_jobs: dict[str, dict[str, Any]] = {}

    mcp = MCPServer("starccm-connector", instructions=STARCCM_MCP_INSTRUCTIONS)

    # ------------------------------------------------------------------
    # Status, Documentation & Pre-flight Compilation
    # ------------------------------------------------------------------
    @mcp.tool()
    def get_connector_status() -> dict[str, Any]:
        """Return STAR-CCM+ 2506 installation paths, doc/javac readiness, active session, and budgets."""
        return {
            **cfg.summary(),
            "javadoc_available": javadoc.available,
            "user_guide_available": user_guide.available,
            "javac_available": compiler.available,
            "checkpoints_count": len(checkpoints.list_checkpoints()),
            "active_session": sessions.get_status(),
            "logs_dir": str(cfg.sandbox_dir / "logs"),
        }

    @mcp.tool()
    def get_connector_logs(tail_lines: int = 80) -> dict[str, Any]:
        """Read the tail of connector.log and the latest STAR-CCM+ server/GUI startup logs for debugging."""
        logs_dir = cfg.sandbox_dir / "logs"
        result: dict[str, Any] = {"logs_dir": str(logs_dir), "files": {}}
        if not logs_dir.exists():
            return result
        for log_file in sorted(logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:4]:
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            result["files"][log_file.name] = "\n".join(lines[-tail_lines:])
        return result

    @mcp.tool()
    def diagnose_mesh_log(log_path: str | None = None, log_text: str | None = None) -> dict[str, Any]:
        """Parse ANY STAR-CCM+ meshing log into compact JSON: failed parts/stages, defect counts+trends, defect
        coordinate clusters (planar/volumetric), matched failure classes and ranked fixes (wrapper last)."""
        if log_path:
            from pathlib import Path

            log_text = Path(log_path).read_text(encoding="utf-8", errors="replace")
        if not log_text:
            return {"error": "Provide log_path or log_text."}
        return _diagnose_mesh_log(log_text)

    @mcp.tool()
    def search_starccm_api(
        query: str,
        kind: Literal["all", "class", "member"] = "all",
        limit: int = 12,
        include_ui: bool = False,
    ) -> list[dict[str, Any]]:
        """Search local STAR-CCM+ 2506 Javadoc for Java classes or methods (filters *.ui.*/*.actions.* by default)."""
        return javadoc.search_api(query=query, kind=kind, limit=limit, include_ui=include_ui)

    @mcp.tool()
    def get_starccm_class_doc(
        class_or_path: str,
        method_filter: str | None = None,
        max_chars: int = 3500,
        include_deprecated: bool = False,
    ) -> dict[str, Any]:
        """Read class description and exact method signatures from local STAR-CCM+ 2506 Javadoc (filters @Deprecated by default)."""
        return javadoc.get_doc(
            class_or_path=class_or_path,
            method_filter=method_filter,
            max_chars=max_chars,
            include_deprecated=include_deprecated,
        )

    @mcp.tool()
    def search_starccm_user_guide(query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Search all 7,000+ pages of the local STAR-CCM+ 2506 HTML User Guide for GUI steps, physics, meshing, and errors."""
        return user_guide.search(query=query, limit=limit)

    @mcp.tool()
    def read_starccm_user_guide_page(page: str, max_chars: int = 12000) -> dict[str, Any]:
        """Read cleaned text, GUI instructions, and troubleshooting notes from a STAR-CCM+ User Guide HTML page."""
        return user_guide.read_page(page=page, max_chars=max_chars)

    @mcp.tool()
    def compile_java_macro(java_source: str, class_name: str | None = None) -> dict[str, Any]:
        """Pre-flight compile a STAR-CCM+ Java macro against local v2506 JARs using bundled JDK 21 javac."""
        return compiler.compile_source(java_source=java_source, class_name=class_name).model_dump()

    # ------------------------------------------------------------------
    # Session Lifecycle (GUI / Headless + CPU Cores)
    # ------------------------------------------------------------------
    @mcp.tool()
    def launch_starccm_session(
        ui_mode: Literal["gui", "headless"] | None = None,
        np: int | None = None,
        port: int | None = None,
        sim_path: str | None = None,
        new_sim: bool = True,
        extra_flags: list[str] | None = None,
        wait_ready_seconds: int = 45,
        auto_select_free_port: bool = False,
        attach_existing: bool = False,
    ) -> dict[str, Any]:
        """Launch a local STAR-CCM+ 2506 session with GUI (default) or headless server (default when attach_existing=True)."""
        return sessions.launch(
            ui_mode=ui_mode,
            np=np,
            port=port,
            sim_path=sim_path,
            new_sim=new_sim,
            extra_flags=extra_flags,
            wait_ready_seconds=wait_ready_seconds,
            auto_select_free_port=auto_select_free_port,
            attach_existing=attach_existing,
        )

    @mcp.tool()
    def stop_starccm_session(kill_all: bool = True) -> dict[str, Any]:
        """Terminate tracked STAR-CCM+ process trees and (by default) ALL STAR-CCM+/MPI instances, verifying zero remain."""
        return sessions.stop(kill_all=kill_all)

    @mcp.tool()
    def get_session_status() -> dict[str, Any]:
        """Check whether a local STAR-CCM+ GUI or headless server session is currently running."""
        return sessions.get_status()

    @mcp.tool()
    def inspect_simulation_tree(
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Inspect all regions, boundaries, geometry parts, physics continua, mesh operations, and reports."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return sessions.inspect_simulation_tree(target)

    # ------------------------------------------------------------------
    # Sandbox Checkpointing & Rollback
    # ------------------------------------------------------------------
    @mcp.tool()
    def import_sim_to_sandbox(source_sim_path: str, label: str = "initial") -> dict[str, Any]:
        """Copy an original .sim file into the managed sandbox and take an initial checkpoint."""
        working_sim, record = checkpoints.prepare_working_copy(source_sim_path, label=label)
        return {"working_sim_path": str(working_sim), "checkpoint": record.model_dump()}

    @mcp.tool()
    def create_sim_checkpoint(working_sim_path: str, label: str, notes: str = "") -> dict[str, Any]:
        """Snapshot a working .sim file before risky mesh or solver modifications."""
        return checkpoints.create_checkpoint(working_sim_path, label=label, notes=notes).model_dump()

    @mcp.tool()
    def list_sim_checkpoints() -> list[dict[str, Any]]:
        """List all saved .sim checkpoints in chronological order."""
        return [r.model_dump() for r in checkpoints.list_checkpoints()]

    @mcp.tool()
    def restore_sim_checkpoint(checkpoint_id: str, target_sim_path: str) -> dict[str, Any]:
        """Roll back target_sim_path to a previously saved checkpoint."""
        return checkpoints.restore_checkpoint(checkpoint_id, target_sim_path).model_dump()

    # ------------------------------------------------------------------
    # Geometry Import & Fluid Domain Construction
    # ------------------------------------------------------------------
    @mcp.tool()
    def import_cad_geometry(
        cad_path: str,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Import CAD geometry (.step/.stp, .x_t, .sldprt, .stl) into STAR-CCM+ as Geometry Parts."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.import_cad(cad_path=cad_path, target=target)

    @mcp.tool()
    def build_fluid_domain(
        domain_name: str,
        min_corner: list[float],
        max_corner: list[float],
        subtract_parts: list[str] | None = None,
        refinement_boxes: list[dict[str, Any]] | None = None,
        dimension: Literal["3d", "2d"] = "3d",
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Build a native fluid enclosure block (3D or 2D badged), optional refinement boxes, and boolean subtract."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.build_fluid_domain(
            target=target,
            domain_name=domain_name,
            min_corner=(min_corner[0], min_corner[1], min_corner[2]),
            max_corner=(max_corner[0], max_corner[1], max_corner[2]),
            subtract_parts=subtract_parts,
            refinement_boxes=refinement_boxes,
            dimension=dimension,
        )

    # ------------------------------------------------------------------
    # Meshing, y+ Calculator, Surface & Volume Diagnostics
    # ------------------------------------------------------------------
    @mcp.tool()
    def calculate_yplus_prism(
        velocity_m_s: float,
        char_length_m: float,
        density_kg_m3: float = 1.225,
        dynamic_viscosity_pa_s: float = 1.81e-5,
        target_yplus: float = 1.0,
        prism_layers: int = 12,
        stretching_ratio: float = 1.2,
    ) -> dict[str, Any]:
        """Calculate first prism layer thickness, total prism thickness, and Reynolds number for a target wall y+."""
        return calculate_yplus_prism_settings(
            velocity_m_s=velocity_m_s,
            char_length_m=char_length_m,
            density_kg_m3=density_kg_m3,
            dynamic_viscosity_pa_s=dynamic_viscosity_pa_s,
            target_yplus=target_yplus,
            prism_layers=prism_layers,
            stretching_ratio=stretching_ratio,
        )

    @mcp.tool()
    def configure_mesh_pipeline(
        part_names: list[str],
        mesher: Literal["polyhedral", "trimmed"] = "polyhedral",
        base_size_m: float = 0.05,
        prism_layers: int = 8,
        first_layer_thickness_m: float = 1.0e-4,
        total_prism_thickness_m: float = 0.005,
        auto_surface_repair: bool = True,
        execute_now: bool = False,
        dimension: Literal["3d", "2d"] = "3d",
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Configure Automated Mesh Operation (3D or 2D Polyhedral/Trimmed + Prism Layers) and optionally execute."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.configure_mesh(
            target=target,
            part_names=part_names,
            mesher=mesher,
            base_size_m=base_size_m,
            prism_layers=prism_layers,
            first_layer_thickness_m=first_layer_thickness_m,
            total_prism_thickness_m=total_prism_thickness_m,
            auto_surface_repair=auto_surface_repair,
            execute_now=execute_now,
            dimension=dimension,
        )

    @mcp.tool()
    def inspect_surface_defects(
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        export_png: bool = True,
    ) -> dict[str, Any]:
        """Inspect geometry/surface mesh for pierced faces, free edges, and non-manifold edges, exporting scene PNGs."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return diagnostics.inspect_surface_defects(target=target, export_png=export_png)

    @mcp.tool()
    def inspect_mesh_quality(
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        export_png: bool = True,
    ) -> dict[str, Any]:
        """Audit volume mesh quality (skewness, cell quality, volume change, face validity) and wall y+ per boundary."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return diagnostics.inspect_mesh_quality(target=target, export_png=export_png).model_dump()

    @mcp.tool()
    def auto_repair_surface_mesh(
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        strategies: list[str] | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        """Autonomously try multiple surface/mesh repair strategies with automatic checkpointing and rollback."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        parsed_strategies = [RepairStrategy(s) for s in strategies] if strategies else None
        return diagnostics.run_repair_loop(target=target, strategies=parsed_strategies, max_attempts=max_attempts)

    # ------------------------------------------------------------------
    # Physics Continua, Boundary Conditions & Reports
    # ------------------------------------------------------------------
    @mcp.tool()
    def configure_physics_continuum(
        continuum_name: str = "Fluid_Physics",
        time_model: Literal["steady", "unsteady"] = "steady",
        flow_model: Literal["segregated", "coupled"] = "segregated",
        density_model: Literal["constant", "ideal_gas"] = "constant",
        turbulence_model: Literal["k_omega_sst", "realizable_k_epsilon", "spalart_allmaras", "laminar"] = "k_omega_sst",
        dimension: Literal["3d", "2d"] = "3d",
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Create and configure a curated RANS/Laminar PhysicsContinuum (3D or 2D)."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.configure_physics(
            target=target,
            continuum_name=continuum_name,
            time_model=time_model,
            flow_model=flow_model,
            density_model=density_model,
            turbulence_model=turbulence_model,
            dimension=dimension,
        )

    @mcp.tool()
    def set_boundary_condition(
        region_name: str,
        boundary_name: str,
        bc_type: Literal[
            "velocity_inlet",
            "mass_flow_inlet",
            "pressure_outlet",
            "stagnation_inlet",
            "free_stream",
            "wall",
            "symmetry",
        ],
        value: float | None = None,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Assign a boundary condition type and primary scalar value on a region boundary."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.set_boundary_condition(
            target=target,
            region_name=region_name,
            boundary_name=boundary_name,
            bc_type=bc_type,
            value=value,
        )

    @mcp.tool()
    def suggest_reports(domain_type: Literal["external_aero", "internal_flow"]) -> list[dict[str, Any]]:
        """Suggest domain-appropriate CFD reports and convergence monitors (user decides which to add)."""
        return suggest_reports_for_domain(domain_type)

    @mcp.tool()
    def create_report_and_monitor(
        report_name: str,
        report_type: Literal["force", "force_coefficient", "mass_flow", "area_average", "max", "min"],
        region_name: str,
        boundary_names: list[str],
        field_function: str | None = None,
        direction: list[float] | None = None,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Create a STAR-CCM+ report and live monitor on specified boundaries."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        dir_tuple = (direction[0], direction[1], direction[2]) if direction and len(direction) == 3 else (1.0, 0.0, 0.0)
        return pipeline.create_report(
            target=target,
            report_name=report_name,
            report_type=report_type,
            region_name=region_name,
            boundary_names=boundary_names,
            field_function=field_function,
            direction=dir_tuple,
        )

    # ------------------------------------------------------------------
    # Solver Execution, Log Diagnosis, URF Tuning & On-Demand GCI Study
    # ------------------------------------------------------------------
    @mcp.tool()
    def tune_solver_settings(
        velocity_urf: float | None = None,
        pressure_urf: float | None = None,
        courant_number: float | None = None,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Adjust Segregated velocity/pressure URFs or Coupled Flow Courant number (CFL)."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return solver.tune_solver(
            target=target,
            velocity_urf=velocity_urf,
            pressure_urf=pressure_urf,
            courant_number=courant_number,
        )

    @mcp.tool()
    def analyze_solver_logs(log_text: str) -> dict[str, Any]:
        """Diagnose STAR-CCM+ solver logs for NaN/FPE crashes, AMG divergence, reversed flow, and mesh errors."""
        return analyze_solver_log(log_text)

    @mcp.tool()
    def run_and_monitor_solver(
        total_iterations: int = 400,
        chunk_size: int = 100,
        auto_tune_urfs: bool = True,
        convergence_report: str | None = None,
        convergence_tol: float = 1e-3,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Run solver in monitored chunks, export residual PNGs, detect divergence, and optionally auto-tune URFs."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return solver.run_and_monitor(
            target=target,
            total_iterations=total_iterations,
            chunk_size=chunk_size,
            auto_tune_urfs=auto_tune_urfs,
            convergence_report=convergence_report,
            convergence_tol=convergence_tol,
        )

    @mcp.tool()
    def run_and_extract(
        steps: int = 200,
        report_names: list[str] | None = None,
        save_sim: bool = True,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Run solver for `steps` iterations and return a compact JSON summary of cells, iteration, and report values."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return solver.run_and_extract(
            target=target,
            steps=steps,
            report_names=report_names,
            save_sim=save_sim,
        )

    @mcp.tool()
    def run_mesh_refinement_study(
        part_names: list[str],
        coarse_base_size_m: float,
        qoi_report_name: str,
        refinement_ratio: float = 1.4,
        mesher: Literal["polyhedral", "trimmed"] = "polyhedral",
        prism_layers: int = 8,
        locked_first_layer_thickness_m: float = 1.0e-4,
        total_prism_thickness_m: float = 0.005,
        iterations_per_level: int = 150,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """ON-DEMAND ONLY (invoke only when explicitly requested): 3-level Coarse/Medium/Fine ASME/Roache GCI study with locked prism y+."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return solver.run_mesh_refinement_study(
            target=target,
            part_names=part_names,
            coarse_base_size_m=coarse_base_size_m,
            qoi_report_name=qoi_report_name,
            refinement_ratio=refinement_ratio,
            mesher=mesher,
            prism_layers=prism_layers,
            locked_first_layer_thickness_m=locked_first_layer_thickness_m,
            total_prism_thickness_m=total_prism_thickness_m,
            iterations_per_level=iterations_per_level,
        )

    # ------------------------------------------------------------------
    # Scene & Post-Processing Control + Raw Macro Escape Hatch
    # ------------------------------------------------------------------
    @mcp.tool()
    def create_section_plane(
        plane_name: str,
        origin: list[float],
        normal: list[float],
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Create a PlaneSection derived part for scalar/vector/mesh visualization."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.create_section_plane(
            target=target,
            plane_name=plane_name,
            origin=(origin[0], origin[1], origin[2]),
            normal=(normal[0], normal[1], normal[2]),
        )

    @mcp.tool()
    def configure_scene(
        scene_name: str,
        scene_type: Literal["geometry", "mesh", "scalar", "vector"] = "scalar",
        field_function: str = "Velocity",
        camera_preset: Literal["iso", "+x", "-x", "+y", "-y", "+z", "-z"] = "iso",
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Create/configure a Geometry, Mesh, Scalar, or Vector scene and export a PNG for visual inspection."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.configure_scene(
            target=target,
            scene_name=scene_name,
            scene_type=scene_type,
            field_function=field_function,
            camera_preset=camera_preset,
        )

    @mcp.tool()
    def inspect_mesh_pipeline(
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Read-only dump of Geometry/Mesh Operations, Custom Mesh Controls, and empty-binding audit (controls, boundaries, reports)."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.inspect_mesh_pipeline(target=target)

    @mcp.tool()
    def find_surfaces_in_bbox(
        bbox: list[float],
        part_name: str | None = None,
        padding: float = 0.0,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Map a defect bbox [xmin, ymin, zmin, xmax, ymax, zmax] to overlapping PartSurfaces and their Custom Mesh Controls."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.find_surfaces_in_bbox(
            target=target,
            bbox=(bbox[0], bbox[1], bbox[2], bbox[3], bbox[4], bbox[5]),
            part_name=part_name,
            padding=padding,
        )

    @mcp.tool()
    def set_parameter(
        name: str,
        definition: str,
        save_after: bool = False,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Set a ScalarGlobalParameter definition (e.g. Base_Size='40 mm', dFRH='-5 mm')."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.set_parameter(target=target, name=name, definition=definition, save_after=save_after)

    @mcp.tool()
    def clear_mesh_and_solution(
        save_after: bool = True,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> dict[str, Any]:
        """Clear generated meshes and solution fields (shrinks .sim for HPC upload) and optionally save."""
        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return pipeline.clear_mesh_and_solution(target=target, save_after=save_after)

    @mcp.tool()
    def run_java_macro(
        java_source: str,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        verify_compile: bool = True,
        timeout_seconds: int | None = None,
        async_run: bool = False,
        debug: bool = False,
    ) -> dict[str, Any]:
        """Compile-check (optional) and execute any custom STAR-CCM+ Java macro. Set async_run=True for >3-min runs."""
        class_name = extract_public_class_name(java_source, fallback="AgentCustomMacro")
        if verify_compile and compiler.available:
            comp = compiler.compile_source(java_source, class_name=class_name)
            if not comp.success:
                return {"success": False, "stage": "compile", "compile_result": comp.model_dump()}

        macros_dir = cfg.sandbox_dir / "macros"
        macros_dir.mkdir(parents=True, exist_ok=True)
        macro_file = macros_dir / f"{class_name}.java"
        macro_file.write_text(java_source, encoding="utf-8")

        target = sessions.default_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        if async_run:
            job_id = uuid.uuid4().hex[:10]
            macro_jobs[job_id] = {"status": "running", "class_name": class_name, "started_at": time.time()}

            def _worker() -> None:
                res = runner.run_macro(macro_path=macro_file, target=target, timeout_seconds=timeout_seconds)
                macro_jobs[job_id] = {
                    "status": "done",
                    "class_name": class_name,
                    "success": res.success,
                    "elapsed_seconds": round(time.time() - macro_jobs[job_id]["started_at"], 1),
                    "execution_result": _compact_exec_result(res.model_dump(), debug=debug),
                }

            threading.Thread(target=_worker, daemon=True).start()
            return {"success": True, "stage": "queued", "job_id": job_id, "class_name": class_name}

        exec_res = runner.run_macro(macro_path=macro_file, target=target, timeout_seconds=timeout_seconds)
        return {
            "success": exec_res.success,
            "stage": "execute",
            "execution_result": _compact_exec_result(exec_res.model_dump(), debug=debug),
        }

    @mcp.tool()
    def get_macro_job_status(job_id: str) -> dict[str, Any]:
        """Poll the status/result of an async run_java_macro(async_run=True) job."""
        job = macro_jobs.get(job_id)
        if not job:
            return {"found": False, "job_id": job_id}
        out = dict(job)
        if out.get("status") == "running":
            out["elapsed_seconds"] = round(time.time() - out["started_at"], 1)
        out.pop("started_at", None)
        return {"found": True, "job_id": job_id, **out}

    # ------------------------------------------------------------------
    # BFR Relay HPC Job Submission & Monitoring (no delete/cancel exposed)
    # ------------------------------------------------------------------
    @mcp.tool()
    def hpc_list_jobs(limit: int = 15) -> dict[str, Any]:
        """List recent HPC runs on BFR Relay (newest first) with PBS ID, cores, walltime, and output sizes."""
        return hpc.list_jobs(limit=limit)

    @mcp.tool()
    def hpc_submit_job(
        sim_path: str,
        job_name: str | None = None,
        partition: PartitionName = "green",
        cores: int = 96,
    ) -> dict[str, Any]:
        """Upload a .sim file and submit an HPC job to BFR Relay (default: partition='green', cores=96)."""
        return hpc.submit_job(sim_path=sim_path, job_name=job_name, partition=partition, cores=cores)

    @mcp.tool()
    def hpc_get_job_log(run_id: str, tail_lines: int = 80, full: bool = False) -> dict[str, Any]:
        """Fetch the log tail for a BFR Relay HPC run (auto-attaches mesh/solver diagnosis if errors appear)."""
        return hpc.get_job_log(run_id=run_id, tail_lines=tail_lines, full=full)

    @mcp.tool()
    def hpc_get_results(run_id: str | None = None, limit: int = 10) -> dict[str, Any]:
        """Fetch parsed aero report results (ClA, CdA, L/D, DF, Drag, CoP, Cell Count) from BFR Relay."""
        return hpc.get_results(run_id=run_id, limit=limit)

    return mcp


def main() -> None:
    server = build_server()
    server.run()


if __name__ == "__main__":
    main()
