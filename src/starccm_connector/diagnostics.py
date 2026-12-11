"""High-level surface/mesh diagnostics, recommendations, and autonomous checkpointed repair loops."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from starccm_connector.checkpoint import CheckpointManager
from starccm_connector.compiler import MacroCompiler
from starccm_connector.config import ConnectorConfig
from starccm_connector.macros import (
    build_mesh_quality_macro,
    build_surface_diagnostics_macro,
    build_surface_repair_macro,
)
from starccm_connector.models import (
    BoundaryYPlusStats,
    MeshQualityReport,
    RepairAttemptResult,
    RepairStrategy,
    SessionMode,
    SessionTarget,
    SurfaceDefectSummary,
)
from starccm_connector.runner import StarRunner

DEFAULT_REPAIR_LADDER: list[RepairStrategy] = [
    RepairStrategy.SURFACE_REPAIR_AUTO,
    RepairStrategy.ENABLE_GAP_CLOSURE,
    RepairStrategy.LOCAL_REMESH_REFINEMENT,
    RepairStrategy.SURFACE_WRAPPER,
    RepairStrategy.REDUCE_PRISM_LAYERS,
]


class DiagnosticsService:
    """Coordinates surface defect checks, volume mesh & y+ audits, and checkpointed repair loops."""

    def __init__(
        self,
        config: ConnectorConfig,
        runner: StarRunner,
        checkpoints: CheckpointManager,
        compiler: MacroCompiler,
    ) -> None:
        self.config = config
        self.runner = runner
        self.checkpoints = checkpoints
        self.compiler = compiler
        self.macros_dir = self.config.sandbox_dir / "macros"
        self.visuals_dir = self.config.sandbox_dir / "visuals"
        self.macros_dir.mkdir(parents=True, exist_ok=True)
        self.visuals_dir.mkdir(parents=True, exist_ok=True)

    def _write_macro(self, filename: str, source: str) -> Path:
        path = self.macros_dir / filename
        path.write_text(source, encoding="utf-8")
        return path

    def inspect_surface_defects(
        self,
        target: SessionTarget,
        export_png: bool = True,
    ) -> dict[str, Any]:
        """Run surface diagnostics to detect pierced faces, free edges, and non-manifold topology."""
        source = build_surface_diagnostics_macro(self.visuals_dir, export_png=export_png)
        macro_path = self._write_macro("SurfaceDiagnosticsMacro.java", source)

        result = self.runner.run_macro(
            macro_path=macro_path,
            target=target,
            mock_hint="surface_diag",
        )
        parts_raw = result.payload.get("parts", [])
        parts = [SurfaceDefectSummary.model_validate(p) for p in parts_raw]
        counts_known = all(p.pierced_faces is not None for p in parts)
        total_pierced = sum(p.pierced_faces or 0 for p in parts) if counts_known else None
        total_free = sum(p.free_edges or 0 for p in parts) if counts_known else None
        total_non_manifold = sum(p.non_manifold_edges or 0 for p in parts) if counts_known else None

        recommendations: list[str] = []
        if not counts_known:
            recommendations.append(
                "Surface defect counts are not reported by the live macro; use diagnose_mesh_log on the meshing log for exact pierced/free/non-manifold counts."
            )
        else:
            if (total_pierced or 0) > 0:
                recommendations.append(
                    f"Detected {total_pierced} pierced face(s). Try Automatic Surface Repair first; "
                    "if intersections persist on complex CAD, switch to Surface Wrapper with gap closure."
                )
            if (total_free or 0) > 0:
                recommendations.append(
                    f"Detected {total_free} free edge(s) indicating an open/leaky surface. "
                    "Close gaps or run Fill Holes / Surface Wrapper before volume meshing."
                )
            if (total_non_manifold or 0) > 0:
                recommendations.append(
                    f"Detected {total_non_manifold} non-manifold edge(s). Check duplicate/overlapping CAD faces."
                )
            if not recommendations:
                recommendations.append("Surface topology is clean and watertight (0 pierced faces, 0 free edges).")

        return {
            "success": result.success,
            "duration_seconds": result.duration_seconds,
            "total_pierced_faces": total_pierced,
            "total_free_edges": total_free,
            "total_non_manifold_edges": total_non_manifold,
            "parts": [p.model_dump() for p in parts],
            "recommendations": recommendations,
            "exported_images": result.exported_images,
        }

    def inspect_mesh_quality(
        self,
        target: SessionTarget,
        export_png: bool = True,
    ) -> MeshQualityReport:
        """Audit volume mesh metrics (skewness, cell quality, volume change, face validity) and wall y+."""
        source = build_mesh_quality_macro(self.visuals_dir, export_png=export_png)
        macro_path = self._write_macro("MeshQualityDiagnosticsMacro.java", source)

        result = self.runner.run_macro(
            macro_path=macro_path,
            target=target,
            mock_hint="mesh_quality",
        )
        data = result.payload
        yplus_list = [BoundaryYPlusStats.model_validate(y) for y in data.get("yplus_by_boundary", [])]

        issues: list[str] = []
        recs: list[str] = []

        max_skew = float(data.get("max_skewness_angle_deg", 0.0))
        if max_skew >= 85.0:
            issues.append(f"High max skewness angle: {max_skew:.1f} deg (>= 85 deg threshold).")
            recs.append(
                "Reduce surface growth rate, refine local curvature/proximity, or enable cell quality remediation."
            )

        min_qual = float(data.get("min_cell_quality", 1.0))
        if min_qual < 1e-4:
            issues.append(f"Low minimum cell quality: {min_qual:.2e} (< 1e-4).")
            recs.append("Inspect prism layer collapse near sharp corners; consider reducing prism layers locally.")

        min_vol_chg = float(data.get("min_volume_change", 1.0))
        if min_vol_chg < 0.01:
            issues.append(f"Sharp volume jump detected: min volume change = {min_vol_chg:.4f} (< 0.01).")
            recs.append("Smooth prism-to-core transition by adjusting prism total thickness or stretching ratio.")

        min_fv = float(data.get("min_face_validity", 1.0))
        if min_fv < 0.95:
            issues.append(f"Low face validity: {min_fv:.3f} (< 0.95) — solver instability risk.")
            recs.append("Check for twisted/concave cells and re-run surface remesher with higher quality target.")

        total_cells = int(data.get("total_cells", 0))
        if total_cells > self.config.budgets.max_cell_count:
            issues.append(
                f"Cell count ({total_cells:,}) exceeds configured budget ({self.config.budgets.max_cell_count:,})."
            )

        for yp in yplus_list:
            if yp.pct_in_buffer_5_to_30 > 15.0:
                issues.append(
                    f"Boundary '{yp.boundary_name}' has {yp.pct_in_buffer_5_to_30:.1f}% of faces in the buffer layer (5 < y+ < 30)."
                )
                recs.append(
                    f"Adjust first prism layer thickness on '{yp.boundary_name}' to target either y+ ~ 1 (low-Re) "
                    "or y+ > 30 (wall-function)."
                )

        def _opt_int(key: str) -> int | None:
            val = data.get(key)
            return int(val) if val is not None else None

        return MeshQualityReport(
            total_cells=total_cells,
            total_faces=_opt_int("total_faces"),
            regions=list(data.get("regions", [])),
            max_skewness_angle_deg=max_skew,
            cells_skewness_gt_85=_opt_int("cells_skewness_gt_85"),
            min_cell_quality=min_qual,
            cells_quality_lt_1e_4=_opt_int("cells_quality_lt_1e_4"),
            min_volume_change=min_vol_chg,
            cells_volume_change_lt_0_01=_opt_int("cells_volume_change_lt_0_01"),
            min_face_validity=min_fv,
            cells_face_validity_lt_0_95=_opt_int("cells_face_validity_lt_0_95"),
            negative_volume_cells=_opt_int("negative_volume_cells"),
            yplus_by_boundary=yplus_list,
            issues=issues,
            recommendations=recs,
            exported_images=result.exported_images,
        )

    def run_repair_loop(
        self,
        target: SessionTarget,
        strategies: list[RepairStrategy] | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        """Autonomously test repair strategies sequentially with checkpointing and rollback."""
        ladder = strategies or list(DEFAULT_REPAIR_LADDER)
        limit = min(max_attempts or self.config.budgets.max_repair_attempts, len(ladder))

        initial_diag = self.inspect_surface_defects(target, export_png=True)
        if initial_diag["total_pierced_faces"] is None:
            return {
                "resolved": False,
                "message": "Surface defect counts are unavailable from the live macro; use diagnose_mesh_log and targeted mesh controls instead.",
                "attempts": [],
                "initial_diagnostics": initial_diag,
            }
        current_pierced = int(initial_diag["total_pierced_faces"])
        current_free = int(initial_diag["total_free_edges"])

        if current_pierced == 0 and current_free == 0:
            return {
                "resolved": True,
                "message": "No pierced faces or free edges found; no repair needed.",
                "attempts": [],
                "initial_diagnostics": initial_diag,
            }

        attempts: list[RepairAttemptResult] = []
        resolved = False

        for idx, strategy in enumerate(ladder[:limit], start=1):
            cp_before_id = "live_session"
            if target.mode == SessionMode.BATCH and target.sim_path:
                cp_before = self.checkpoints.create_checkpoint(
                    working_sim=target.sim_path,
                    label=f"before_{strategy.value}",
                    notes=f"Auto-checkpoint prior to attempt {idx} ({strategy.value})",
                )
                cp_before_id = cp_before.checkpoint_id

            macro_source = build_surface_repair_macro(strategy, self.visuals_dir)
            macro_path = self._write_macro(f"Repair_{strategy.value}_Macro.java", macro_source)
            run_res = self.runner.run_macro(
                macro_path=macro_path,
                target=target,
                mock_hint=f"repair_{strategy.value}",
            )

            raw_pierced_after = run_res.payload.get("pierced_faces_after")
            raw_free_after = run_res.payload.get("free_edges_after")
            pierced_after = int(raw_pierced_after) if raw_pierced_after is not None else current_pierced
            free_after = int(raw_free_after) if raw_free_after is not None else current_free

            improved = run_res.success and (pierced_after < current_pierced or free_after < current_free)
            cp_after_id: str | None = None

            if not run_res.success or (pierced_after > current_pierced):
                # Roll back failed/degraded attempt in batch mode
                if target.mode == SessionMode.BATCH and target.sim_path and cp_before_id != "live_session":
                    self.checkpoints.restore_checkpoint(cp_before_id, target.sim_path)
                notes = f"Strategy '{strategy.value}' did not improve defects; rolled back to {cp_before_id}."
            else:
                current_pierced = pierced_after
                current_free = free_after
                if target.mode == SessionMode.BATCH and target.sim_path:
                    cp_after = self.checkpoints.create_checkpoint(
                        working_sim=target.sim_path,
                        label=f"after_{strategy.value}",
                        parent_id=cp_before_id if cp_before_id != "live_session" else None,
                        notes=f"Pierced={pierced_after}, Free={free_after}",
                    )
                    cp_after_id = cp_after.checkpoint_id
                notes = (
                    f"Strategy '{strategy.value}' reduced pierced faces to {pierced_after} "
                    f"and free edges to {free_after}."
                )

            attempts.append(
                RepairAttemptResult(
                    attempt_number=idx,
                    strategy=strategy,
                    checkpoint_before=cp_before_id,
                    checkpoint_after=cp_after_id,
                    succeeded=improved,
                    pierced_faces_before=initial_diag["total_pierced_faces"] if idx == 1 else attempts[-1].pierced_faces_after,
                    pierced_faces_after=pierced_after,
                    free_edges_after=free_after,
                    notes=notes,
                    exported_images=run_res.exported_images,
                )
            )

            if current_pierced == 0 and current_free == 0:
                resolved = True
                break

        return {
            "resolved": resolved,
            "remaining_pierced_faces": current_pierced,
            "remaining_free_edges": current_free,
            "attempts_run": len(attempts),
            "attempts": [a.model_dump() for a in attempts],
            "winning_strategy": attempts[-1].strategy.value if resolved and attempts else None,
        }
