"""STAR-CCM+ execution backends: RealStarRunner (v2506 live/batch) and MockStarRunner."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from starccm_connector.config import ConnectorConfig
from starccm_connector.logging_utils import get_connector_logger
from starccm_connector.models import MacroExecutionResult, SessionMode, SessionTarget

JSON_START_MARKER = "__STARCCM_CONNECTOR_JSON_START__"
JSON_END_MARKER = "__STARCCM_CONNECTOR_JSON_END__"


def extract_json_payload(stdout: str) -> dict[str, Any]:
    """Extract structured JSON emitted between connector markers in macro stdout."""
    pattern = re.compile(
        rf"{re.escape(JSON_START_MARKER)}\s*(.*?)\s*{re.escape(JSON_END_MARKER)}",
        re.DOTALL,
    )
    matches = pattern.findall(stdout)
    if not matches:
        return {}
    try:
        return json.loads(matches[-1])
    except json.JSONDecodeError:
        return {}


class StarRunner(ABC):
    """Abstract single-session runner for STAR-CCM+ macros."""

    def __init__(self, config: ConnectorConfig) -> None:
        self.config = config
        self.logger = get_connector_logger(config.sandbox_dir)
        self._session_lock = threading.Lock()

    @abstractmethod
    def run_macro(
        self,
        macro_path: Path,
        target: SessionTarget,
        timeout_seconds: int | None = None,
        mock_hint: str | None = None,
    ) -> MacroExecutionResult:
        """Execute a compiled/validated Java macro against a live or batch STAR-CCM+ session."""


class RealStarRunner(StarRunner):
    """Executes macros against a local Simcenter STAR-CCM+ 2506 installation."""

    def build_command(self, macro_path: Path, target: SessionTarget) -> list[str]:
        exe = self.config.starccm_executable
        if not exe or not exe.exists():
            raise FileNotFoundError(
                "STAR-CCM+ executable not found. Set STARCCM_INSTALL_ROOT or use backend='mock'."
            )

        if target.mode == SessionMode.LIVE:
            # Attach batch client to an already-running live STAR-CCM+ server/GUI session.
            # -noexit is required so the live server/GUI stays open after the macro finishes.
            return [
                str(exe),
                "-host",
                target.host,
                "-port",
                str(target.port),
                "-noexit",
                "-batch",
                str(macro_path),
            ]

        if not target.sim_path:
            raise ValueError("sim_path is required when running in batch mode.")

        cmd = [
            str(exe),
            "-batch",
            str(macro_path),
            "-np",
            str(target.np or self.config.default_np),
            *self.config.extra_launch_flags,
            str(target.sim_path),
        ]
        return cmd

    def run_macro(
        self,
        macro_path: Path,
        target: SessionTarget,
        timeout_seconds: int | None = None,
        mock_hint: str | None = None,
    ) -> MacroExecutionResult:
        del mock_hint  # unused in real runner
        timeout = timeout_seconds or self.config.budgets.max_wall_time_seconds
        cmd = self.build_command(macro_path, target)

        # Single-session lock guarantees sequential execution for 1-license setups
        with self._session_lock:
            start = time.monotonic()
            self.logger.info("Running macro %s (mode=%s): %s", macro_path.name, target.mode.value, cmd)
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
                duration = round(time.monotonic() - start, 3)
                self.logger.info(
                    "Macro %s finished in %.3fs (exit_code=%s)",
                    macro_path.name,
                    duration,
                    proc.returncode,
                )
                payload = extract_json_payload(proc.stdout)
                exported = payload.get("exported_images", [])
                return MacroExecutionResult(
                    success=proc.returncode == 0,
                    exit_code=proc.returncode,
                    duration_seconds=duration,
                    stdout=proc.stdout,
                    stderr=proc.stderr,
                    payload=payload,
                    exported_images=exported if isinstance(exported, list) else [],
                    command=cmd,
                    timed_out=False,
                )
            except subprocess.TimeoutExpired as exc:
                duration = round(time.monotonic() - start, 3)
                stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
                return MacroExecutionResult(
                    success=False,
                    exit_code=-1,
                    duration_seconds=duration,
                    stdout=stdout,
                    stderr=f"Execution exceeded budget timeout ({timeout}s).\n{stderr}",
                    payload={},
                    command=cmd,
                    timed_out=True,
                )


class MockStarRunner(StarRunner):
    """License-free mock runner for testing, CI, and portfolio demonstrations."""

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        self.state: dict[str, Any] = {
            "pierced_faces": 14,
            "free_edges": 6,
            "non_manifold_edges": 2,
            "max_skewness_angle_deg": 88.7,
            "cells_skewness_gt_85": 42,
            "min_cell_quality": 4.2e-5,
            "min_volume_change": 0.004,
            "min_face_validity": 0.91,
            "total_cells": 1_245_000,
            "repair_history": [],
        }

    def _generate_mock_png(self, name: str, title: str, lines: list[str]) -> str:
        out_dir = self.config.sandbox_dir / "visuals"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / name

        img = Image.new("RGB", (640, 360), color=(24, 28, 36))
        draw = ImageDraw.Draw(img)
        draw.rectangle([16, 16, 624, 344], outline=(70, 130, 180), width=2)
        draw.text((32, 28), f"[MOCK STAR-CCM+ 2506] {title}", fill=(240, 244, 255))
        y = 72
        for line in lines:
            draw.text((36, y), line, fill=(180, 220, 255))
            y += 28
        # Highlight box representing defect / contour region
        draw.rectangle([420, 90, 590, 260], outline=(255, 90, 90), width=3)
        draw.text((435, 165), "ROI / Defect", fill=(255, 120, 120))
        img.save(out_path)
        return str(out_path)

    def run_macro(
        self,
        macro_path: Path,
        target: SessionTarget,
        timeout_seconds: int | None = None,
        mock_hint: str | None = None,
    ) -> MacroExecutionResult:
        del timeout_seconds
        with self._session_lock:
            start = time.monotonic()
            hint = mock_hint or macro_path.stem.lower()
            payload: dict[str, Any] = {}
            images: list[str] = []

            if "surface_diag" in hint:
                img = self._generate_mock_png(
                    "surface_defects.png",
                    "Surface Diagnostics",
                    [
                        f"Pierced faces: {self.state['pierced_faces']}",
                        f"Free edges: {self.state['free_edges']}",
                        f"Non-manifold edges: {self.state['non_manifold_edges']}",
                    ],
                )
                images.append(img)
                payload = {
                    "parts": [
                        {
                            "part_name": "Fluid_Domain",
                            "pierced_faces": self.state["pierced_faces"],
                            "free_edges": self.state["free_edges"],
                            "non_manifold_edges": self.state["non_manifold_edges"],
                            "non_manifold_vertices": 0,
                            "proximity_faces": 3 if self.state["pierced_faces"] > 0 else 0,
                            "bad_face_quality_count": 9 if self.state["pierced_faces"] > 0 else 0,
                            "has_defects": self.state["pierced_faces"] > 0 or self.state["free_edges"] > 0,
                            "defect_bounding_box": {
                                "min": [0.12, -0.04, 0.01],
                                "max": [0.18, 0.02, 0.05],
                            }
                            if self.state["pierced_faces"] > 0
                            else None,
                        }
                    ],
                    "exported_images": images,
                }
            elif "mesh_quality" in hint:
                img_mesh = self._generate_mock_png(
                    "mesh_quality_skewness.png",
                    "Volume Mesh Quality",
                    [
                        f"Total cells: {self.state['total_cells']:,}",
                        f"Max skewness: {self.state['max_skewness_angle_deg']} deg",
                        f"Min cell quality: {self.state['min_cell_quality']:.2e}",
                    ],
                )
                img_yplus = self._generate_mock_png(
                    "wall_yplus.png",
                    "Wall y+ Contour",
                    [
                        "Airfoil_Wall: min=0.35, mean=0.92, max=4.80",
                        "Duct_Wall: min=12.4, mean=38.5, max=95.2",
                    ],
                )
                images.extend([img_mesh, img_yplus])
                payload = {
                    "total_cells": self.state["total_cells"],
                    "total_faces": self.state["total_cells"] * 3,
                    "regions": ["Fluid"],
                    "max_skewness_angle_deg": self.state["max_skewness_angle_deg"],
                    "cells_skewness_gt_85": self.state["cells_skewness_gt_85"],
                    "min_cell_quality": self.state["min_cell_quality"],
                    "cells_quality_lt_1e_4": 12 if self.state["min_cell_quality"] < 1e-4 else 0,
                    "min_volume_change": self.state["min_volume_change"],
                    "cells_volume_change_lt_0_01": 8 if self.state["min_volume_change"] < 0.01 else 0,
                    "min_face_validity": self.state["min_face_validity"],
                    "cells_face_validity_lt_0_95": 5 if self.state["min_face_validity"] < 0.95 else 0,
                    "negative_volume_cells": 0,
                    "yplus_by_boundary": [
                        {
                            "boundary_name": "Airfoil_Wall",
                            "region_name": "Fluid",
                            "min_yplus": 0.35,
                            "max_yplus": 4.8,
                            "mean_yplus": 0.92,
                            "pct_below_1": 74.0,
                            "pct_in_buffer_5_to_30": 0.0,
                            "pct_above_30": 0.0,
                            "target_regime": "low-Re (y+ ~ 1)",
                            "status": "ok",
                        },
                        {
                            "boundary_name": "Duct_Wall",
                            "region_name": "Fluid",
                            "min_yplus": 12.4,
                            "max_yplus": 95.2,
                            "mean_yplus": 38.5,
                            "pct_below_1": 0.0,
                            "pct_in_buffer_5_to_30": 28.5,
                            "pct_above_30": 71.5,
                            "target_regime": "wall-function (30 <= y+ <= 300)",
                            "status": "warning: 28.5% faces in buffer layer (5 < y+ < 30)",
                        },
                    ],
                    "exported_images": images,
                }
            elif "repair_" in hint:
                self.state["repair_history"].append(hint)
                # Simulate progressive repair: auto repair partially helps, wrapper fixes pierced faces completely
                if "surface_wrapper" in hint:
                    self.state["pierced_faces"] = 0
                    self.state["free_edges"] = 0
                    self.state["non_manifold_edges"] = 0
                    self.state["max_skewness_angle_deg"] = 74.2
                    self.state["cells_skewness_gt_85"] = 0
                    self.state["min_cell_quality"] = 0.018
                    self.state["min_volume_change"] = 0.08
                    self.state["min_face_validity"] = 0.995
                elif "surface_repair_auto" in hint:
                    self.state["pierced_faces"] = max(0, self.state["pierced_faces"] - 6)
                    self.state["free_edges"] = max(0, self.state["free_edges"] - 3)
                else:
                    self.state["pierced_faces"] = max(0, self.state["pierced_faces"] - 3)
                    self.state["free_edges"] = max(0, self.state["free_edges"] - 2)

                img = self._generate_mock_png(
                    f"after_{hint}.png",
                    f"After {hint}",
                    [
                        f"Pierced faces remaining: {self.state['pierced_faces']}",
                        f"Free edges remaining: {self.state['free_edges']}",
                    ],
                )
                images.append(img)
                payload = {
                    "strategy": hint,
                    "pierced_faces_after": self.state["pierced_faces"],
                    "free_edges_after": self.state["free_edges"],
                    "exported_images": images,
                }
            else:
                payload = {"status": "ok", "macro": macro_path.name, "mode": target.mode.value}

            stdout = f"{JSON_START_MARKER}\n{json.dumps(payload)}\n{JSON_END_MARKER}\n"
            duration = round(time.monotonic() - start, 4)
            return MacroExecutionResult(
                success=True,
                exit_code=0,
                duration_seconds=duration,
                stdout=stdout,
                stderr="",
                payload=payload,
                exported_images=images,
                command=["mock-starccm+", target.mode.value, str(macro_path)],
                timed_out=False,
            )


def create_runner(config: ConnectorConfig) -> StarRunner:
    """Factory that returns either the real STAR-CCM+ 2506 runner or the mock runner."""
    if config.backend == "mock":
        return MockStarRunner(config)
    return RealStarRunner(config)
