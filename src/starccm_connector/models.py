"""Pydantic data models for sessions, checkpoints, diagnostics, and repairs."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SessionMode(str, Enum):
    LIVE = "live"
    BATCH = "batch"


class SessionTarget(BaseModel):
    """Describes how the connector targets a STAR-CCM+ simulation."""

    mode: SessionMode = SessionMode.BATCH
    sim_path: str | None = Field(
        default=None,
        description="Path to the working .sim file (required for batch mode).",
    )
    host: str = Field(default="localhost", description="Host for live server attachment.")
    port: int = Field(default=47827, description="Port for live server attachment.")
    np: int = Field(default=4, ge=1, description="Number of processes for batch launches.")


class CheckpointRecord(BaseModel):
    """Metadata for a saved .sim checkpoint in the sandbox."""

    checkpoint_id: str
    label: str
    source_sim: str
    snapshot_path: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    parent_id: str | None = None
    notes: str = ""


class CompileResult(BaseModel):
    """Result of pre-flight javac verification of a STAR-CCM+ Java macro."""

    success: bool
    class_name: str
    javac_path: str | None = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    raw_output: str = ""


class MacroExecutionResult(BaseModel):
    """Structured result of executing a STAR-CCM+ Java macro."""

    success: bool
    exit_code: int
    duration_seconds: float
    stdout: str = ""
    stderr: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    exported_images: list[str] = Field(default_factory=list)
    command: list[str] = Field(default_factory=list)
    timed_out: bool = False


class SurfaceDefectSummary(BaseModel):
    """Geometry / surface mesh defect counts for debugging pierced faces & leaks."""

    part_name: str
    pierced_faces: int | None = None
    free_edges: int | None = None
    non_manifold_edges: int | None = None
    non_manifold_vertices: int | None = None
    proximity_faces: int | None = None
    bad_face_quality_count: int | None = None
    has_defects: bool | None = None
    defect_bounding_box: dict[str, list[float]] | None = None


class BoundaryYPlusStats(BaseModel):
    """Wall y+ statistics for a single wall boundary."""

    boundary_name: str
    region_name: str
    min_yplus: float
    max_yplus: float
    mean_yplus: float
    pct_below_1: float = 0.0
    pct_in_buffer_5_to_30: float = 0.0
    pct_above_30: float = 0.0
    target_regime: str = "unknown"  # e.g. "low-Re (y+ ~ 1)" or "wall-function (30 <= y+ <= 300)"
    status: str = "ok"


class MeshQualityReport(BaseModel):
    """Comprehensive volume mesh quality & y+ diagnostic report."""

    total_cells: int
    total_faces: int | None = None
    regions: list[str] = Field(default_factory=list)
    max_skewness_angle_deg: float
    cells_skewness_gt_85: int | None = None
    min_cell_quality: float
    cells_quality_lt_1e_4: int | None = None
    min_volume_change: float
    cells_volume_change_lt_0_01: int | None = None
    min_face_validity: float
    cells_face_validity_lt_0_95: int | None = None
    negative_volume_cells: int | None = None
    yplus_by_boundary: list[BoundaryYPlusStats] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    exported_images: list[str] = Field(default_factory=list)


class RepairStrategy(str, Enum):
    SURFACE_REPAIR_AUTO = "surface_repair_auto"
    SURFACE_WRAPPER = "surface_wrapper"
    LOCAL_REMESH_REFINEMENT = "local_remesh_refinement"
    REDUCE_PRISM_LAYERS = "reduce_prism_layers"
    ENABLE_GAP_CLOSURE = "enable_gap_closure"


class RepairAttemptResult(BaseModel):
    """Outcome of a single autonomous mesh/surface repair attempt."""

    attempt_number: int
    strategy: RepairStrategy
    checkpoint_before: str
    checkpoint_after: str | None = None
    succeeded: bool
    pierced_faces_before: int
    pierced_faces_after: int
    free_edges_after: int = 0
    notes: str = ""
    exported_images: list[str] = Field(default_factory=list)
