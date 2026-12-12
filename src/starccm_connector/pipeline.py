"""High-level CFD pipeline service: geometry, y+/meshing, physics, BCs, reports, and scenes."""

from __future__ import annotations

import math
from typing import Any, Literal

from starccm_connector.config import ConnectorConfig
from starccm_connector.models import SessionMode, SessionTarget
from starccm_connector.pipeline_macros import (
    add_batch_save,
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
    build_set_boundary_condition_macro,
    build_set_parameter_macro,
)
from starccm_connector.runner import StarRunner


def calculate_yplus_prism_settings(
    velocity_m_s: float,
    char_length_m: float,
    density_kg_m3: float = 1.225,
    dynamic_viscosity_pa_s: float = 1.81e-5,
    target_yplus: float = 1.0,
    prism_layers: int = 12,
    stretching_ratio: float = 1.2,
) -> dict[str, Any]:
    """Compute first prism layer thickness, total prism thickness, and Re using Schlichting correlation."""
    if velocity_m_s <= 0 or char_length_m <= 0 or density_kg_m3 <= 0 or dynamic_viscosity_pa_s <= 0:
        raise ValueError("velocity, char_length, density, and viscosity must be positive.")

    re = (density_kg_m3 * velocity_m_s * char_length_m) / dynamic_viscosity_pa_s
    # Schlichting flat-plate turbulent skin-friction estimate
    cf = (2.0 * math.log10(max(re, 100.0)) - 0.65) ** (-2.3)
    tau_w = 0.5 * cf * density_kg_m3 * (velocity_m_s ** 2)
    u_tau = math.sqrt(tau_w / density_kg_m3)
    nu = dynamic_viscosity_pa_s / density_kg_m3

    # Cell center is at y_1 / 2, so full first-cell height = 2 * y+ * nu / u_tau
    first_layer_thickness_m = 2.0 * (target_yplus * nu / u_tau)

    if abs(stretching_ratio - 1.0) < 1e-6:
        total_thickness_m = first_layer_thickness_m * prism_layers
    else:
        total_thickness_m = first_layer_thickness_m * (
            (stretching_ratio ** prism_layers - 1.0) / (stretching_ratio - 1.0)
        )

    # Approximate turbulent boundary layer thickness delta_99 ~ 0.37 * L / Re^0.2
    est_bl_thickness_m = 0.37 * char_length_m / (re ** 0.2)

    regime = (
        "low-Re (wall-resolved, y+ ~ 1)"
        if target_yplus <= 5.0
        else ("wall-function (30 <= y+ <= 300)" if target_yplus >= 30.0 else "WARNING: buffer layer (5 < y+ < 30)")
    )

    return {
        "reynolds_number": round(re, 1),
        "skin_friction_cf": round(cf, 6),
        "friction_velocity_u_tau_m_s": round(u_tau, 4),
        "target_yplus": target_yplus,
        "regime": regime,
        "first_layer_thickness_m": first_layer_thickness_m,
        "first_layer_thickness_mm": round(first_layer_thickness_m * 1000.0, 5),
        "prism_layers": prism_layers,
        "stretching_ratio": stretching_ratio,
        "total_prism_thickness_m": total_thickness_m,
        "total_prism_thickness_mm": round(total_thickness_m * 1000.0, 4),
        "estimated_bl_thickness_mm": round(est_bl_thickness_m * 1000.0, 3),
    }


def suggest_reports_for_domain(domain_type: Literal["external_aero", "internal_flow"]) -> list[dict[str, Any]]:
    """Suggest standard CFD engineering reports & stopping criteria based on simulation domain."""
    if domain_type == "external_aero":
        return [
            {"name": "Drag_Coefficient_Cd", "type": "force_coefficient", "purpose": "Primary aerodynamic drag convergence monitor"},
            {"name": "Lift_Coefficient_Cl", "type": "force_coefficient", "purpose": "Primary lift / downforce monitor"},
            {"name": "Max_Wall_Yplus", "type": "max", "field_function": "WallYplus", "purpose": "Verify prism layer resolution on aero surfaces"},
            {"name": "Mean_Wall_Yplus", "type": "area_average", "field_function": "WallYplus", "purpose": "Track average boundary-layer y+ regime"},
        ]
    return [
        {"name": "Inlet_Total_Pressure", "type": "area_average", "field_function": "TotalPressure", "purpose": "Track total pressure at inlet"},
        {"name": "Outlet_Total_Pressure", "type": "area_average", "field_function": "TotalPressure", "purpose": "Compute total pressure drop across duct/manifold"},
        {"name": "Mass_Flow_Inlet", "type": "mass_flow", "purpose": "Check mass conservation against outlet"},
        {"name": "Mass_Flow_Outlet", "type": "mass_flow", "purpose": "Verify mass balance (< 0.1% imbalance for convergence)"},
        {"name": "Max_Wall_Yplus", "type": "max", "field_function": "WallYplus", "purpose": "Verify wall prism sizing on internal walls"},
    ]


class PipelineService:
    """Executes geometry, domain, meshing, physics, BC, report, and scene setup tools."""

    def __init__(self, config: ConnectorConfig, runner: StarRunner) -> None:
        self.config = config
        self.runner = runner
        self.macros_dir = self.config.sandbox_dir / "macros"
        self.visuals_dir = self.config.sandbox_dir / "visuals"
        self.macros_dir.mkdir(parents=True, exist_ok=True)
        self.visuals_dir.mkdir(parents=True, exist_ok=True)

    def _run_template(
        self, filename: str, source: str, target: SessionTarget, mock_hint: str, save_in_batch: bool = False
    ) -> dict[str, Any]:
        if save_in_batch and target.mode == SessionMode.BATCH:
            source = add_batch_save(source)
        macro_path = self.macros_dir / filename
        macro_path.write_text(source, encoding="utf-8")
        res = self.runner.run_macro(macro_path=macro_path, target=target, mock_hint=mock_hint)
        return {
            "success": res.success,
            "duration_seconds": res.duration_seconds,
            "payload": res.payload,
            "exported_images": res.exported_images,
            "stderr": res.stderr if not res.success else "",
        }

    def import_cad(self, cad_path: str, target: SessionTarget) -> dict[str, Any]:
        src = build_import_cad_macro(cad_path)
        return self._run_template("ImportCadGeometryMacro.java", src, target, "import_cad", save_in_batch=True)

    def build_fluid_domain(
        self,
        target: SessionTarget,
        domain_name: str,
        min_corner: tuple[float, float, float],
        max_corner: tuple[float, float, float],
        subtract_parts: list[str] | None = None,
        refinement_boxes: list[dict[str, object]] | None = None,
        dimension: Literal["3d", "2d"] = "3d",
    ) -> dict[str, Any]:
        src = build_fluid_domain_macro(
            domain_name=domain_name,
            min_corner=min_corner,
            max_corner=max_corner,
            subtract_parts=subtract_parts,
            refinement_boxes=refinement_boxes,
            dimension=dimension,
        )
        return self._run_template("BuildFluidDomainMacro.java", src, target, "build_fluid_domain", save_in_batch=True)

    def configure_mesh(
        self,
        target: SessionTarget,
        part_names: list[str],
        mesher: Literal["polyhedral", "trimmed"] = "polyhedral",
        base_size_m: float = 0.05,
        prism_layers: int = 8,
        first_layer_thickness_m: float = 1.0e-4,
        total_prism_thickness_m: float = 0.005,
        auto_surface_repair: bool = True,
        execute_now: bool = False,
        dimension: Literal["3d", "2d"] = "3d",
    ) -> dict[str, Any]:
        src = build_configure_mesh_macro(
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
        return self._run_template("ConfigureMeshPipelineMacro.java", src, target, "configure_mesh", save_in_batch=True)

    def configure_physics(
        self,
        target: SessionTarget,
        continuum_name: str = "Fluid_Physics",
        time_model: Literal["steady", "unsteady"] = "steady",
        flow_model: Literal["segregated", "coupled"] = "segregated",
        density_model: Literal["constant", "ideal_gas"] = "constant",
        turbulence_model: Literal["k_omega_sst", "realizable_k_epsilon", "spalart_allmaras", "laminar"] = "k_omega_sst",
        dimension: Literal["3d", "2d"] = "3d",
    ) -> dict[str, Any]:
        src = build_configure_physics_macro(
            continuum_name=continuum_name,
            time_model=time_model,
            flow_model=flow_model,
            density_model=density_model,
            turbulence_model=turbulence_model,
            dimension=dimension,
        )
        return self._run_template("ConfigurePhysicsContinuumMacro.java", src, target, "configure_physics", save_in_batch=True)

    def set_boundary_condition(
        self,
        target: SessionTarget,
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
    ) -> dict[str, Any]:
        src = build_set_boundary_condition_macro(
            region_name=region_name,
            boundary_name=boundary_name,
            bc_type=bc_type,
            value=value,
        )
        return self._run_template("SetBoundaryConditionMacro.java", src, target, "set_bc", save_in_batch=True)

    def create_report(
        self,
        target: SessionTarget,
        report_name: str,
        report_type: Literal["force", "force_coefficient", "mass_flow", "area_average", "max", "min"],
        region_name: str,
        boundary_names: list[str],
        field_function: str | None = None,
        direction: tuple[float, float, float] = (1.0, 0.0, 0.0),
    ) -> dict[str, Any]:
        src = build_create_report_macro(
            report_name=report_name,
            report_type=report_type,
            region_name=region_name,
            boundary_names=boundary_names,
            field_function=field_function,
            direction=direction,
        )
        return self._run_template("CreateReportAndMonitorMacro.java", src, target, "create_report", save_in_batch=True)

    def create_section_plane(
        self,
        target: SessionTarget,
        plane_name: str,
        origin: tuple[float, float, float],
        normal: tuple[float, float, float],
    ) -> dict[str, Any]:
        src = build_create_section_plane_macro(plane_name=plane_name, origin=origin, normal=normal)
        return self._run_template("CreateSectionPlaneMacro.java", src, target, "create_plane", save_in_batch=True)

    def configure_scene(
        self,
        target: SessionTarget,
        scene_name: str,
        scene_type: Literal["geometry", "mesh", "scalar", "vector"],
        field_function: str = "Velocity",
        camera_preset: Literal["iso", "+x", "-x", "+y", "-y", "+z", "-z"] = "iso",
    ) -> dict[str, Any]:
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in scene_name)
        png_path = self.visuals_dir / f"scene_{safe_name}.png"
        src = build_configure_scene_macro(
            scene_name=scene_name,
            scene_type=scene_type,
            export_png_path=png_path,
            field_function=field_function,
            camera_preset=camera_preset,
        )
        return self._run_template("ConfigureSceneMacro.java", src, target, "configure_scene", save_in_batch=True)

    def inspect_mesh_pipeline(self, target: SessionTarget) -> dict[str, Any]:
        src = build_inspect_mesh_pipeline_macro()
        return self._run_template("InspectMeshPipelineMacro.java", src, target, "inspect_mesh_pipeline")

    def find_surfaces_in_bbox(
        self,
        target: SessionTarget,
        bbox: tuple[float, float, float, float, float, float],
        part_name: str | None = None,
        padding: float = 0.0,
    ) -> dict[str, Any]:
        src = build_find_surfaces_in_bbox_macro(bbox=bbox, part_name=part_name, padding=padding)
        return self._run_template("FindSurfacesInBboxMacro.java", src, target, "find_surfaces_in_bbox")

    def set_parameter(
        self,
        target: SessionTarget,
        name: str,
        definition: str,
        save_after: bool = False,
    ) -> dict[str, Any]:
        src = build_set_parameter_macro(name=name, definition=definition, save_after=save_after)
        result = self._run_template("SetParameterMacro.java", src, target, "set_parameter")
        if result["payload"].get("error"):
            result["success"] = False
        return result

    def clear_mesh_and_solution(self, target: SessionTarget, save_after: bool = True) -> dict[str, Any]:
        src = build_clear_mesh_and_solution_macro(save_after=save_after)
        return self._run_template("ClearMeshAndSolutionMacro.java", src, target, "clear_mesh_and_solution")
