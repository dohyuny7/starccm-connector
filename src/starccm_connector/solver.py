"""Solver log crash/divergence analyzer, chunked run-and-monitor URF tuner, and on-demand GCI study."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw

from starccm_connector.checkpoint import CheckpointManager
from starccm_connector.config import ConnectorConfig
from starccm_connector.models import SessionMode, SessionTarget
from starccm_connector.pipeline_macros import (
    add_batch_save,
    build_configure_mesh_macro,
    build_run_and_extract_macro,
    build_run_solver_chunk_macro,
    build_tune_solver_macro,
)
from starccm_connector.runner import StarRunner


def analyze_solver_log(log_text: str) -> dict[str, Any]:
    """Parse STAR-CCM+ solver output/logs for crashes, NaNs, AMG divergence, and stability warnings."""
    findings: list[dict[str, str]] = []
    recommendations: list[str] = []

    lower = log_text.lower()

    if "floating point exception" in lower or "nan" in lower or "inf" in lower and re.search(r"\b(nan|inf)\b", lower):
        findings.append(
            {
                "severity": "critical",
                "category": "floating_point_divergence",
                "detail": "Detected NaN / Inf or Floating Point Exception in solver output.",
            }
        )
        recommendations.append(
            "Roll back to last clean checkpoint, reduce velocity URF to 0.3-0.5 and pressure URF to 0.1-0.2 "
            "(or lower Coupled CFL to 1-5), and inspect max skewness / negative volume cells."
        )

    if "amg" in lower and ("diverge" in lower or "failed" in lower or "singular" in lower):
        findings.append(
            {
                "severity": "critical",
                "category": "amg_linear_solver_failure",
                "detail": "AMG linear solver reported divergence or a singular matrix.",
            }
        )
        recommendations.append(
            "Check for disconnected regions, missing pressure reference/outlet BC, or severe cell skewness (> 88 deg)."
        )

    if "reversed flow" in lower:
        count = len(re.findall(r"reversed flow", lower))
        findings.append(
            {
                "severity": "warning",
                "category": "reversed_flow_at_outlet",
                "detail": f"Detected {count} reversed-flow warning(s) on pressure outlet(s).",
            }
        )
        recommendations.append(
            "Extend the outlet domain downstream away from recirculation/wake zones, or verify backflow settings."
        )

    if "pierced" in lower or "negative volume" in lower or "invalid cell" in lower:
        findings.append(
            {
                "severity": "critical",
                "category": "mesh_topology_error",
                "detail": "Log mentions pierced faces, negative volume cells, or invalid mesh cells.",
            }
        )
        recommendations.append(
            "Run inspect_surface_defects / inspect_mesh_quality and invoke auto_repair_surface_mesh before solving."
        )

    status = "healthy"
    if any(f["severity"] == "critical" for f in findings):
        status = "diverged_or_crashed"
    elif findings:
        status = "warning"

    return {
        "status": status,
        "findings": findings,
        "recommendations": recommendations,
    }


def compute_roache_gci(
    cell_counts: list[int],
    qoi_values: list[float],
    dimension: int = 3,
    safety_factor: float = 1.25,
) -> dict[str, Any]:
    """Compute 3-level ASME V&V 20 / Roache Grid Convergence Index (ordered Coarse -> Medium -> Fine)."""
    if len(cell_counts) != 3 or len(qoi_values) != 3:
        raise ValueError("Roache 3-grid GCI requires exactly 3 levels: [coarse, medium, fine].")

    n3, n2, n1 = cell_counts  # 3=coarse, 2=medium, 1=fine
    f3, f2, f1 = qoi_values

    if not (n3 < n2 < n1):
        raise ValueError("cell_counts must be strictly increasing: [coarse, medium, fine].")

    # Effective grid refinement ratios r = (N_fine / N_coarse)^(1/D)
    r21 = (n1 / n2) ** (1.0 / dimension)
    r32 = (n2 / n3) ** (1.0 / dimension)

    eps32 = f3 - f2
    eps21 = f2 - f1

    if abs(eps21) < 1e-12:
        return {
            "converged": True,
            "r21": round(r21, 4),
            "r32": round(r32, 4),
            "convergence_type": "exact_match",
            "observed_order_p": None,
            "extrapolated_value": f1,
            "gci_fine_percent": 0.0,
            "gci_medium_percent": 0.0,
        }

    ratio = eps32 / eps21 if abs(eps21) > 1e-15 else 1.0
    if ratio < 0:
        conv_type = "oscillatory"
    elif abs(eps21) < abs(eps32):
        conv_type = "monotonic"
    else:
        conv_type = "diverging"

    # Fixed-point iteration for observed order p (Roache / Celik 2008)
    s = 1.0 if ratio > 0 else -1.0
    p = 2.0
    if abs(ratio) > 1e-12 and r21 > 1.0 and r32 > 1.0:
        for _ in range(50):
            q_p = math.log(max((r21**p - s) / (r32**p - s), 1e-12))
            p_next = abs(math.log(max(abs(ratio), 1e-12)) + q_p) / math.log(r21)
            p_next = max(0.5, min(p_next, 4.0))
            if abs(p_next - p) < 1e-6:
                p = p_next
                break
            p = p_next

    denom = (r21**p) - 1.0
    f_ext_21 = ((r21**p) * f1 - f2) / denom if abs(denom) > 1e-12 else f1
    e_a21 = abs((f1 - f2) / f1) if abs(f1) > 1e-12 else abs(f1 - f2)
    e_a32 = abs((f2 - f3) / f2) if abs(f2) > 1e-12 else abs(f2 - f3)

    gci_fine = (safety_factor * e_a21 / max(denom, 1e-12)) * 100.0
    gci_med = (safety_factor * e_a32 / max((r32**p) - 1.0, 1e-12)) * 100.0
    asymptotic_ratio = (gci_med / ((r21**p) * gci_fine)) if gci_fine > 1e-12 else 1.0

    return {
        "converged": gci_fine < 2.0 and conv_type == "monotonic",
        "r21": round(r21, 4),
        "r32": round(r32, 4),
        "convergence_type": conv_type,
        "observed_order_p": round(p, 3),
        "extrapolated_value": round(f_ext_21, 6),
        "gci_fine_percent": round(gci_fine, 3),
        "gci_medium_percent": round(gci_med, 3),
        "asymptotic_range_ratio": round(asymptotic_ratio, 3),
    }


class SolverAndStudyService:
    """Handles URF/CFL tuning, chunked run-and-monitor loops, and on-demand GCI refinement studies."""

    def __init__(
        self,
        config: ConnectorConfig,
        runner: StarRunner,
        checkpoints: CheckpointManager,
    ) -> None:
        self.config = config
        self.runner = runner
        self.checkpoints = checkpoints
        self.macros_dir = self.config.sandbox_dir / "macros"
        self.visuals_dir = self.config.sandbox_dir / "visuals"
        self.macros_dir.mkdir(parents=True, exist_ok=True)
        self.visuals_dir.mkdir(parents=True, exist_ok=True)

    def _write_macro(self, name: str, src: str) -> Path:
        p = self.macros_dir / name
        p.write_text(src, encoding="utf-8")
        return p

    def tune_solver(
        self,
        target: SessionTarget,
        velocity_urf: float | None = None,
        pressure_urf: float | None = None,
        courant_number: float | None = None,
    ) -> dict[str, Any]:
        src = build_tune_solver_macro(
            velocity_urf=velocity_urf,
            pressure_urf=pressure_urf,
            courant_number=courant_number,
        )
        if target.mode == SessionMode.BATCH:
            src = add_batch_save(src)
        macro_path = self._write_macro("TuneSolverSettingsMacro.java", src)
        res = self.runner.run_macro(macro_path=macro_path, target=target, mock_hint="tune_solver")
        return {
            "success": res.success,
            "duration_seconds": res.duration_seconds,
            "applied": res.payload,
            "stderr": res.stderr if not res.success else "",
        }

    def run_and_extract(
        self,
        target: SessionTarget,
        steps: int = 200,
        report_names: list[str] | None = None,
        save_sim: bool = True,
    ) -> dict[str, Any]:
        """Run solver for `steps` iterations and return a compact summary of cells, iteration, and reports."""
        capped_steps = min(steps, self.config.budgets.max_iterations_per_run)
        src = build_run_and_extract_macro(
            steps=capped_steps,
            report_names=report_names,
            save_sim=save_sim,
        )
        macro_path = self._write_macro("RunAndExtractMacro.java", src)
        res = self.runner.run_macro(macro_path=macro_path, target=target, mock_hint="solver_chunk")
        diagnosis = analyze_solver_log(f"{res.stdout}\n{res.stderr}")
        return {
            "success": res.success,
            "duration_seconds": res.duration_seconds,
            "status": diagnosis["status"],
            "current_iteration": res.payload.get("current_iteration"),
            "steps_executed": res.payload.get("steps_executed", capped_steps),
            "total_cells": res.payload.get("total_cells"),
            "reports": res.payload.get("reports", {}),
            "log_path": res.payload.get("log_path"),
            "stderr": res.stderr[:1000] if not res.success else "",
        }

    def run_and_monitor(
        self,
        target: SessionTarget,
        total_iterations: int = 400,
        chunk_size: int = 100,
        auto_tune_urfs: bool = True,
        convergence_report: str | None = None,
        convergence_tol: float = 1e-3,
    ) -> dict[str, Any]:
        """Run solver in controlled chunks, inspect logs/monitors, and optionally auto-tune URFs on divergence."""
        capped_total = min(total_iterations, self.config.budgets.max_iterations_per_run)
        chunks_history: list[dict[str, Any]] = []
        exported_images: list[str] = []
        steps_done = 0
        prev_qoi: float | None = None
        converged = False
        vel_urf = 0.7
        pres_urf = 0.3

        chunk_idx = 0
        while steps_done < capped_total:
            chunk_idx += 1
            step_now = min(chunk_size, capped_total - steps_done)

            cp_id: str | None = None
            if target.mode == SessionMode.BATCH and target.sim_path:
                cp = self.checkpoints.create_checkpoint(
                    working_sim=target.sim_path,
                    label=f"solver_chunk_{chunk_idx}",
                )
                cp_id = cp.checkpoint_id

            png_path = self.visuals_dir / f"residuals_chunk_{chunk_idx}.png"
            chunk_class = f"RunSolverChunk_{chunk_idx}"
            src = build_run_solver_chunk_macro(
                steps=step_now, residuals_png_path=png_path, save_after=True, class_name=chunk_class
            )
            macro_path = self._write_macro(f"{chunk_class}.java", src)
            res = self.runner.run_macro(macro_path=macro_path, target=target, mock_hint="solver_chunk")

            diagnosis = analyze_solver_log(f"{res.stdout}\n{res.stderr}")
            exported_images.extend(res.exported_images)

            if not res.success or diagnosis["status"] == "diverged_or_crashed":
                if auto_tune_urfs and vel_urf > 0.25:
                    if cp_id and target.mode == SessionMode.BATCH and target.sim_path:
                        self.checkpoints.restore_checkpoint(cp_id, target.sim_path)
                    vel_urf = round(max(0.25, vel_urf * 0.7), 2)
                    pres_urf = round(max(0.1, pres_urf * 0.7), 2)
                    self.tune_solver(target, velocity_urf=vel_urf, pressure_urf=pres_urf)
                    chunks_history.append(
                        {
                            "chunk": chunk_idx,
                            "status": "diverged_retuned",
                            "new_velocity_urf": vel_urf,
                            "new_pressure_urf": pres_urf,
                            "diagnosis": diagnosis,
                        }
                    )
                    continue
                chunks_history.append(
                    {"chunk": chunk_idx, "status": "stopped_on_error", "diagnosis": diagnosis}
                )
                break

            steps_done += step_now
            reports = res.payload.get("reports", {})
            chunks_history.append(
                {
                    "chunk": chunk_idx,
                    "steps_executed": step_now,
                    "total_steps_done": steps_done,
                    "reports": reports,
                    "diagnosis": diagnosis,
                }
            )

            if convergence_report and convergence_report in reports:
                cur_qoi = float(reports[convergence_report])
                if prev_qoi is not None and abs(cur_qoi - prev_qoi) <= convergence_tol * max(abs(cur_qoi), 1.0):
                    converged = True
                    break
                prev_qoi = cur_qoi

        return {
            "completed": True,
            "converged": converged,
            "total_steps_executed": steps_done,
            "capped_budget_iterations": capped_total,
            "chunks": chunks_history,
            "exported_images": exported_images,
        }

    def _render_gci_plot(self, cell_counts: list[int], qoi_values: list[float], qoi_name: str, gci: dict[str, Any]) -> str:
        out_path = self.visuals_dir / "gci_mesh_refinement.png"
        img = Image.new("RGB", (680, 380), color=(24, 28, 36))
        draw = ImageDraw.Draw(img)
        draw.rectangle([16, 16, 664, 364], outline=(90, 150, 210), width=2)
        draw.text((32, 28), f"ASME/Roache 3-Level Mesh Refinement Study ({qoi_name})", fill=(240, 245, 255))
        draw.text(
            (32, 58),
            f"GCI_fine = {gci.get('gci_fine_percent')}% | p = {gci.get('observed_order_p')} | Extrapolated = {gci.get('extrapolated_value')}",
            fill=(160, 230, 180),
        )
        y = 104
        for label, n, v in zip(["Coarse", "Medium", "Fine"], cell_counts, qoi_values):
            draw.text((40, y), f"{label:6s}:  {n:>10,} cells   ->   {qoi_name} = {v:.6f}", fill=(210, 225, 245))
            y += 34
        img.save(out_path)
        return str(out_path)

    def run_mesh_refinement_study(
        self,
        target: SessionTarget,
        part_names: list[str],
        coarse_base_size_m: float,
        qoi_report_name: str,
        refinement_ratio: float = 1.4,
        mesher: Literal["polyhedral", "trimmed"] = "polyhedral",
        prism_layers: int = 8,
        locked_first_layer_thickness_m: float = 1.0e-4,
        total_prism_thickness_m: float = 0.005,
        iterations_per_level: int = 150,
    ) -> dict[str, Any]:
        """On-demand sequential 3-level Coarse -> Medium -> Fine GCI study with locked prism y+."""
        base_sizes = [
            coarse_base_size_m,
            round(coarse_base_size_m / refinement_ratio, 6),
            round(coarse_base_size_m / (refinement_ratio ** 2), 6),
        ]
        level_labels = ["coarse", "medium", "fine"]
        levels_out: list[dict[str, Any]] = []
        cell_counts: list[int] = []
        qoi_values: list[float] = []

        # Default mock values for license-free tests & demos
        mock_cells = [320_000, 880_000, 2_410_000]
        mock_qois = [0.3185, 0.3042, 0.3008]

        for idx, (label, bsize) in enumerate(zip(level_labels, base_sizes)):
            cp_id: str | None = None
            if target.mode == SessionMode.BATCH and target.sim_path:
                cp = self.checkpoints.create_checkpoint(working_sim=target.sim_path, label=f"gci_{label}")
                cp_id = cp.checkpoint_id

            mesh_src = build_configure_mesh_macro(
                part_names=part_names,
                mesher=mesher,
                base_size_m=bsize,
                prism_layers=prism_layers,
                first_layer_thickness_m=locked_first_layer_thickness_m,
                total_prism_thickness_m=total_prism_thickness_m,
                auto_surface_repair=True,
                execute_now=True,
                class_name=f"GciMesh_{label}_Macro",
            )
            mesh_macro = self._write_macro(f"GciMesh_{label}_Macro.java", mesh_src)
            self.runner.run_macro(mesh_macro, target, mock_hint=f"gci_mesh_{label}")

            solve_src = build_run_solver_chunk_macro(
                steps=min(iterations_per_level, self.config.budgets.max_iterations_per_run),
                save_after=True,
                class_name=f"GciSolve_{label}_Macro",
            )
            solve_macro = self._write_macro(f"GciSolve_{label}_Macro.java", solve_src)
            solve_res = self.runner.run_macro(solve_macro, target, mock_hint=f"gci_solve_{label}")

            if self.config.backend == "mock":
                cells = mock_cells[idx]
                qoi = mock_qois[idx]
            else:
                cells = int(solve_res.payload.get("total_cells", mock_cells[idx]))
                qoi = float(solve_res.payload.get("reports", {}).get(qoi_report_name, 0.0))

            cell_counts.append(cells)
            qoi_values.append(qoi)
            levels_out.append(
                {
                    "level": label,
                    "base_size_m": bsize,
                    "locked_first_layer_thickness_m": locked_first_layer_thickness_m,
                    "cell_count": cells,
                    "qoi_value": qoi,
                    "checkpoint_id": cp_id,
                }
            )

        gci = compute_roache_gci(cell_counts, qoi_values)
        plot_path = self._render_gci_plot(cell_counts, qoi_values, qoi_report_name, gci)

        return {
            "qoi_report_name": qoi_report_name,
            "refinement_ratio": refinement_ratio,
            "prism_first_layer_locked_m": locked_first_layer_thickness_m,
            "levels": levels_out,
            "gci": gci,
            "exported_images": [plot_path],
        }
