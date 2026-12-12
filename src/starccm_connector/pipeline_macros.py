"""STAR-CCM+ 2506 Java macro builders for the full end-to-end CFD pipeline."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from starccm_connector.runner import JSON_END_MARKER, JSON_START_MARKER


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def add_batch_save(source: str) -> str:
    """Save the .sim just before the JSON result is printed. Batch runs exit without saving otherwise."""
    marker = f'sim.println("{JSON_START_MARKER}");'
    return source.replace(marker, f"sim.saveState(sim.getSessionPath());\n        {marker}", 1)


_JAVA_ESC_HELPER = (
    '    private static String esc(String s) {\n'
    '        if (s == null) return "";\n'
    '        return s.replace("\\\\", "\\\\\\\\").replace("\\"", "\\\\\\"");\n'
    '    }'
)


def build_import_cad_macro(
    cad_path: str | Path,
    class_name: str = "ImportCadGeometryMacro",
) -> str:
    """Import a CAD file (.step, .x_t, .sldprt, .stl) as Geometry Parts."""
    path_str = _esc(str(Path(cad_path).resolve()))
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.meshing.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        PartImportManager importMgr = sim.get(PartImportManager.class);
        importMgr.importCadPart2("{path_str}", "SharpEdges", 30.0, 2, true, 1.0E-5, true, false, false, false, true, false, false);

        StringBuilder partsJson = new StringBuilder("[");
        int i = 0;
        for (GeometryPart p : sim.get(SimulationPartManager.class).getParts()) {{
            if (i++ > 0) partsJson.append(", ");
            partsJson.append("\\"").append(esc(p.getPresentationName())).append("\\"");
        }}
        partsJson.append("]");

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"imported_file\\": \\"{path_str}\\", \\"parts\\": " + partsJson.toString() + "}}");
        sim.println("{JSON_END_MARKER}");
    }}

{_JAVA_ESC_HELPER}
}}
"""


def build_fluid_domain_macro(
    domain_name: str,
    min_corner: tuple[float, float, float],
    max_corner: tuple[float, float, float],
    subtract_parts: list[str] | None = None,
    refinement_boxes: list[dict[str, object]] | None = None,
    dimension: Literal["3d", "2d"] = "3d",
    class_name: str = "BuildFluidDomainMacro",
) -> str:
    """Create a native SimpleBlockPart fluid domain, optional refinement boxes, boolean subtract, and optional 2D badge."""
    d_name = _esc(domain_name)
    sub_list = subtract_parts or []
    sub_names_java = ", ".join(f'"{_esc(p)}"' for p in sub_list)
    is_2d = dimension == "2d"

    ref_code_lines: list[str] = []
    for idx, box in enumerate(refinement_boxes or []):
        rname = _esc(str(box.get("name", f"Refinement_Box_{idx + 1}")))
        bmin = box.get("min_corner", [0.0, 0.0, 0.0])
        bmax = box.get("max_corner", [1.0, 1.0, 1.0])
        ref_code_lines.append(
            f"""        SimpleBlockPart ref_{idx} = factory.createNewBlockPart(partMgr);
        ref_{idx}.setPresentationName("{rname}");
        ref_{idx}.getCorner1().setCoordinate(units_m, units_m, units_m, new DoubleVector(new double[] {{{bmin[0]}, {bmin[1]}, {bmin[2]}}}));
        ref_{idx}.getCorner2().setCoordinate(units_m, units_m, units_m, new DoubleVector(new double[] {{{bmax[0]}, {bmax[1]}, {bmax[2]}}}));
        ref_{idx}.rebuildSimpleShapePart();"""
        )
    ref_code = "\n".join(ref_code_lines)

    badge_2d_code = ""
    if is_2d:
        badge_2d_code = f"""
        GeometryPart badgeTarget = domain;
        if (subtracted) {{
            if (partMgr.has("Subtract_" + "{d_name}")) {{
                badgeTarget = partMgr.getPart("Subtract_" + "{d_name}");
            }} else if (partMgr.has("Subtract")) {{
                badgeTarget = partMgr.getPart("Subtract");
            }}
        }}
        PrepareFor2dOperation prep2d = (PrepareFor2dOperation) sim.get(MeshOperationManager.class).createPrepareFor2dOperation(Arrays.asList(badgeTarget));
        prep2d.setPresentationName("Badge_For_2D_" + "{d_name}");
        prep2d.execute();"""

    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.base.neo.*;
import star.meshing.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        Units units_m = sim.getUnitsManager().getPreferredUnits(Dimensions.Builder().length(1).build());
        SimulationPartManager partMgr = sim.get(SimulationPartManager.class);
        MeshPartFactory factory = sim.get(MeshPartFactory.class);

        SimpleBlockPart domain = factory.createNewBlockPart(partMgr);
        domain.setPresentationName("{d_name}");
        domain.getCorner1().setCoordinate(units_m, units_m, units_m, new DoubleVector(new double[] {{{min_corner[0]}, {min_corner[1]}, {min_corner[2]}}}));
        domain.getCorner2().setCoordinate(units_m, units_m, units_m, new DoubleVector(new double[] {{{max_corner[0]}, {max_corner[1]}, {max_corner[2]}}}));
        domain.rebuildSimpleShapePart();

{ref_code}

        List<String> subtractTargets = Arrays.asList({sub_names_java});
        boolean subtracted = false;
        if (!subtractTargets.isEmpty()) {{
            List<GeometryPart> opParts = new ArrayList<>();
            opParts.add(domain);
            for (String targetName : subtractTargets) {{
                GeometryPart gp = partMgr.getPart(targetName);
                if (gp != null) opParts.add(gp);
            }}
            if (opParts.size() > 1) {{
                SubtractPartsOperation subOp = (SubtractPartsOperation) sim.get(MeshOperationManager.class).createSubtractPartsOperation(opParts);
                subOp.setPresentationName("Subtract_" + "{d_name}");
                subOp.getTargetPartManager().setObjects(domain);
                subOp.execute();
                subtracted = true;
            }}
        }}
{badge_2d_code}

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"domain_name\\": \\"{d_name}\\", \\"dimension\\": \\"{dimension}\\", \\"subtracted\\": " + subtracted + ", \\"refinement_box_count\\": {len(refinement_boxes or [])}}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_configure_mesh_macro(
    part_names: list[str],
    mesher: Literal["polyhedral", "trimmed"] = "polyhedral",
    base_size_m: float = 0.05,
    prism_layers: int = 8,
    first_layer_thickness_m: float = 1.0e-4,
    total_prism_thickness_m: float = 0.005,
    auto_surface_repair: bool = True,
    execute_now: bool = False,
    dimension: Literal["3d", "2d"] = "3d",
    class_name: str = "ConfigureMeshPipelineMacro",
) -> str:
    """Configure an Automated Mesh Operation (3D or 2D) with Polyhedral/Trimmed + Prism Layers."""
    is_2d = dimension == "2d"
    if is_2d:
        vol_mesher_id = (
            "star.twodmesher.DualAutoMesher2d"
            if mesher == "polyhedral"
            else "star.twodmesher.TrimmerAutoMesher2d"
        )
        mesher_ids = [f'"{vol_mesher_id}"']
        if prism_layers > 0:
            mesher_ids.append('"star.prismmesher.PrismAutoMesher"')
        op_type = "AutoMeshOperation2d"
        create_call = "createAutoMeshOperation2d"
    else:
        vol_mesher_id = (
            "star.dualmesher.DualAutoMesher"
            if mesher == "polyhedral"
            else "star.trimmer.TrimmerAutoMesher"
        )
        mesher_ids = ['"star.resurfacer.ResurfacerAutoMesher"']
        if auto_surface_repair:
            mesher_ids.append('"star.resurfacer.AutomaticSurfaceRepairAutoMesher"')
        mesher_ids.append(f'"{vol_mesher_id}"')
        if prism_layers > 0:
            mesher_ids.append('"star.prismmesher.PrismAutoMesher"')
        op_type = "AutoMeshOperation"
        create_call = "createAutoMeshOperation"

    mesher_array = ", ".join(mesher_ids)
    parts_array = ", ".join(f'"{_esc(p)}"' for p in part_names)
    exec_flag = "true" if execute_now else "false"

    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.base.neo.*;
import star.meshing.*;
import star.prismmesher.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        SimulationPartManager partMgr = sim.get(SimulationPartManager.class);
        List<GeometryPart> parts = new ArrayList<>();
        for (String name : Arrays.asList({parts_array})) {{
            GeometryPart p = partMgr.getPart(name);
            if (p != null) parts.add(p);
        }}
        if (parts.isEmpty()) {{
            parts.addAll(partMgr.getParts());
        }}

        {op_type} op = sim.get(MeshOperationManager.class).{create_call}(
            new StringVector(new String[] {{{mesher_array}}}),
            parts
        );
        op.setPresentationName("Automated_Mesh_{dimension}_{mesher}");

        Units units_m = sim.getUnitsManager().getPreferredUnits(Dimensions.Builder().length(1).build());
        op.getDefaultValues().get(BaseSize.class).setValueAndUnits({base_size_m}, units_m);

        if ({prism_layers} > 0) {{
            NumPrismLayers npl = op.getDefaultValues().get(NumPrismLayers.class);
            npl.getNumLayersValue().getQuantity().setValue({prism_layers});
            PrismThickness pt = op.getDefaultValues().get(PrismThickness.class);
            pt.getRelativeOrAbsoluteOption().setSelected(RelativeOrAbsoluteOption.Type.ABSOLUTE);
            pt.getAbsoluteSizeValue().setValueAndUnits({total_prism_thickness_m}, units_m);
        }}

        if ({exec_flag}) {{
            op.execute();
        }}

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"operation_name\\": \\"" + op.getPresentationName() + "\\", \\"dimension\\": \\"{dimension}\\", \\"mesher\\": \\"{mesher}\\", \\"base_size_m\\": {base_size_m}, \\"prism_layers\\": {prism_layers}, \\"first_layer_thickness_m\\": {first_layer_thickness_m}, \\"executed\\": {exec_flag}}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_configure_physics_macro(
    continuum_name: str = "Fluid_Physics",
    time_model: Literal["steady", "unsteady"] = "steady",
    flow_model: Literal["segregated", "coupled"] = "segregated",
    density_model: Literal["constant", "ideal_gas"] = "constant",
    turbulence_model: Literal["k_omega_sst", "realizable_k_epsilon", "spalart_allmaras", "laminar"] = "k_omega_sst",
    dimension: Literal["3d", "2d"] = "3d",
    class_name: str = "ConfigurePhysicsContinuumMacro",
) -> str:
    """Create and configure a RANS/Laminar PhysicsContinuum (3D or 2D) with curated v2506 models."""
    cname = _esc(continuum_name)
    dim_cls = "ThreeDimensionalModel.class" if dimension == "3d" else "TwoDimensionalModel.class"
    time_cls = "SteadyModel.class" if time_model == "steady" else "ImplicitUnsteadyModel.class"
    flow_cls = "SegregatedFlowModel.class" if flow_model == "segregated" else "CoupledFlowModel.class"
    dens_cls = "ConstantDensityModel.class" if density_model == "constant" else "IdealGasModel.class"

    turb_lines: list[str] = []
    if turbulence_model == "laminar":
        turb_lines.append("        pc.enable(LaminarModel.class);")
    elif turbulence_model == "k_omega_sst":
        turb_lines.extend([
            "        pc.enable(TurbulentModel.class);",
            "        pc.enable(RansTurbulenceModel.class);",
            "        pc.enable(KOmegaTurbulence.class);",
            "        pc.enable(SstKwTurbModel.class);",
            "        pc.enable(KwAllYplusWallTreatment.class);",
        ])
    elif turbulence_model == "realizable_k_epsilon":
        turb_lines.extend([
            "        pc.enable(TurbulentModel.class);",
            "        pc.enable(RansTurbulenceModel.class);",
            "        pc.enable(KEpsilonTurbulence.class);",
            "        pc.enable(RkeTwoLayerTurbModel.class);",
            "        pc.enable(KeTwoLayerAllYplusWallTreatment.class);",
        ])
    elif turbulence_model == "spalart_allmaras":
        turb_lines.extend([
            "        pc.enable(TurbulentModel.class);",
            "        pc.enable(RansTurbulenceModel.class);",
            "        pc.enable(SpalartAllmarasTurbulence.class);",
            "        pc.enable(SaAllYplusWallTreatment.class);",
        ])
    turb_code = "\n".join(turb_lines)

    return f"""package star.macro;

import star.common.*;
import star.metrics.*;
import star.flow.*;
import star.material.*;
import star.segregatedflow.*;
import star.coupledflow.*;
import star.turbulence.*;
import star.kwturb.*;
import star.keturb.*;
import star.saturb.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        PhysicsContinuum pc = sim.getContinuumManager().createContinuum(PhysicsContinuum.class);
        pc.setPresentationName("{cname}");

        pc.enable({dim_cls});
        pc.enable({time_cls});
        pc.enable(SingleComponentGasModel.class);
        pc.enable({flow_cls});
        pc.enable({dens_cls});
{turb_code}

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"continuum_name\\": \\"{cname}\\", \\"dimension\\": \\"{dimension}\\", \\"time_model\\": \\"{time_model}\\", \\"flow_model\\": \\"{flow_model}\\", \\"density_model\\": \\"{density_model}\\", \\"turbulence_model\\": \\"{turbulence_model}\\"}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_set_boundary_condition_macro(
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
    class_name: str = "SetBoundaryConditionMacro",
) -> str:
    """Set a boundary type and primary physical value (velocity, mass flow, pressure) on a boundary."""
    rname = _esc(region_name)
    bname = _esc(boundary_name)
    bc_class_map = {
        "velocity_inlet": "InletBoundary.class",
        "mass_flow_inlet": "MassFlowBoundary.class",
        "pressure_outlet": "PressureBoundary.class",
        "stagnation_inlet": "StagnationBoundary.class",
        "free_stream": "FreeStreamBoundary.class",
        "wall": "WallBoundary.class",
        "symmetry": "SymmetryBoundary.class",
    }
    bc_cls = bc_class_map[bc_type]

    val_code = ""
    if value is not None:
        if bc_type == "velocity_inlet":
            val_code = f"""        VelocityMagnitudeProfile vmp = b.getValues().get(VelocityMagnitudeProfile.class);
        vmp.getMethod(ConstantScalarProfileMethod.class).getQuantity().setValue({value});"""
        elif bc_type == "mass_flow_inlet":
            val_code = f"""        MassFlowRateProfile mfp = b.getValues().get(MassFlowRateProfile.class);
        mfp.getMethod(ConstantScalarProfileMethod.class).getQuantity().setValue({value});"""
        elif bc_type == "pressure_outlet":
            val_code = f"""        StaticPressureProfile spp = b.getValues().get(StaticPressureProfile.class);
        spp.getMethod(ConstantScalarProfileMethod.class).getQuantity().setValue({value});"""

    return f"""package star.macro;

import star.common.*;
import star.metrics.*;
import star.flow.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        Region r = sim.getRegionManager().getRegion("{rname}");
        Boundary b = r.getBoundaryManager().getBoundary("{bname}");
        b.setBoundaryType(sim.get(ConditionTypeManager.class).get({bc_cls}));
{val_code}

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"region\\": \\"{rname}\\", \\"boundary\\": \\"{bname}\\", \\"bc_type\\": \\"{bc_type}\\", \\"value\\": {value if value is not None else 'null'}}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_create_report_macro(
    report_name: str,
    report_type: Literal["force", "force_coefficient", "mass_flow", "area_average", "max", "min"],
    region_name: str,
    boundary_names: list[str],
    field_function: str | None = None,
    direction: tuple[float, float, float] = (1.0, 0.0, 0.0),
    class_name: str = "CreateReportAndMonitorMacro",
) -> str:
    """Create a report + monitor (and plot) on specified boundaries."""
    rep_name = _esc(report_name)
    rname = _esc(region_name)
    bnames = ", ".join(f'"{_esc(b)}"' for b in boundary_names)
    ff_name = _esc(field_function or "Pressure")

    if report_type == "force":
        create_block = f"""        ForceReport rep = sim.getReportManager().createReport(ForceReport.class);
        rep.getDirection().setComponents({direction[0]}, {direction[1]}, {direction[2]});"""
    elif report_type == "force_coefficient":
        create_block = f"""        ForceCoefficientReport rep = sim.getReportManager().createReport(ForceCoefficientReport.class);
        rep.getDirection().setComponents({direction[0]}, {direction[1]}, {direction[2]});"""
    elif report_type == "mass_flow":
        create_block = "        MassFlowReport rep = sim.getReportManager().createReport(MassFlowReport.class);"
    elif report_type == "max":
        create_block = f"""        MaxReport rep = sim.getReportManager().createReport(MaxReport.class);
        rep.setFieldFunction(sim.getFieldFunctionManager().getFunction("{ff_name}"));"""
    elif report_type == "min":
        create_block = f"""        MinReport rep = sim.getReportManager().createReport(MinReport.class);
        rep.setFieldFunction(sim.getFieldFunctionManager().getFunction("{ff_name}"));"""
    else:
        create_block = f"""        AreaAverageReport rep = sim.getReportManager().createReport(AreaAverageReport.class);
        rep.setFieldFunction(sim.getFieldFunctionManager().getFunction("{ff_name}"));"""

    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.base.neo.*;
import star.base.report.*;
import star.flow.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        Region r = sim.getRegionManager().getRegion("{rname}");
        List<NamedObject> targets = new ArrayList<>();
        for (String bName : Arrays.asList({bnames})) {{
            Boundary b = r.getBoundaryManager().getBoundary(bName);
            if (b != null) targets.add(b);
        }}

{create_block}
        rep.setPresentationName("{rep_name}");
        if (!targets.isEmpty()) {{
            rep.getParts().setObjects(targets);
        }}
        ReportMonitor monitor = rep.createMonitor();
        monitor.setPresentationName("{rep_name}_Monitor");

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"report_name\\": \\"{rep_name}\\", \\"report_type\\": \\"{report_type}\\", \\"monitor_name\\": \\"" + monitor.getPresentationName() + "\\"}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_tune_solver_macro(
    velocity_urf: float | None = None,
    pressure_urf: float | None = None,
    courant_number: float | None = None,
    class_name: str = "TuneSolverSettingsMacro",
) -> str:
    """Adjust Segregated or Coupled Flow solver URFs / Courant number."""
    lines: list[str] = []
    if velocity_urf is not None:
        lines.append(
            f"""        try {{
            SegregatedFlowSolver sfs = sim.getSolverManager().getSolver(SegregatedFlowSolver.class);
            sfs.getVelocitySolver().setUrf({velocity_urf});
        }} catch (Exception ignored) {{}}"""
        )
    if pressure_urf is not None:
        lines.append(
            f"""        try {{
            SegregatedFlowSolver sfs = sim.getSolverManager().getSolver(SegregatedFlowSolver.class);
            sfs.getPressureSolver().setUrf({pressure_urf});
        }} catch (Exception ignored) {{}}"""
        )
    if courant_number is not None:
        lines.append(
            f"""        try {{
            CoupledImplicitSolver cis = sim.getSolverManager().getSolver(CoupledImplicitSolver.class);
            cis.setCFL({courant_number});
        }} catch (Exception ignored) {{}}"""
        )
    body = "\n".join(lines) if lines else "        // Read-only solver check"

    return f"""package star.macro;

import star.common.*;
import star.segregatedflow.*;
import star.coupledflow.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
{body}

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"velocity_urf\\": {velocity_urf if velocity_urf is not None else 'null'}, \\"pressure_urf\\": {pressure_urf if pressure_urf is not None else 'null'}, \\"courant_number\\": {courant_number if courant_number is not None else 'null'}}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_run_solver_chunk_macro(
    steps: int,
    residuals_png_path: Path | None = None,
    save_after: bool = True,
    class_name: str = "RunSolverChunkMacro",
) -> str:
    """Run the solver for N iterations, export residual plot PNG, and return monitor values."""
    png_str = _esc(str(residuals_png_path.resolve())) if residuals_png_path else ""
    save_code = "        sim.saveState(sim.getSessionPath());" if save_after else ""

    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.base.report.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        sim.getSimulationIterator().step({steps});
{save_code}

        List<String> exportedImages = new ArrayList<>();
        String pngTarget = "{png_str}";
        if (!pngTarget.isEmpty()) {{
            for (StarPlot plot : sim.getPlotManager().getPlots()) {{
                if (plot.getPresentationName().toLowerCase().contains("residual")) {{
                    try {{
                        plot.encode(pngTarget, "png", 1280, 720);
                        exportedImages.add(pngTarget);
                    }} catch (Exception ex) {{
                        sim.println("Residual plot export warning: " + ex.getMessage());
                    }}
                    break;
                }}
            }}
        }}

        StringBuilder repJson = new StringBuilder("{{");
        int rIdx = 0;
        for (Report rep : sim.getReportManager().getObjects()) {{
            try {{
                double val = rep.getReportMonitorValue();
                if (rIdx++ > 0) repJson.append(", ");
                repJson.append("\\"").append(esc(rep.getPresentationName())).append("\\": ").append(val);
            }} catch (Exception ignored) {{}}
        }}
        repJson.append("}}");

        StringBuilder imgJson = new StringBuilder("[");
        for (int i = 0; i < exportedImages.size(); i++) {{
            if (i > 0) imgJson.append(", ");
            imgJson.append("\\"").append(esc(exportedImages.get(i))).append("\\"");
        }}
        imgJson.append("]");

        int curIter = sim.getSimulationIterator().getCurrentIteration();
        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"current_iteration\\": " + curIter + ", \\"steps_executed\\": {steps}, \\"reports\\": " + repJson.toString() + ", \\"exported_images\\": " + imgJson.toString() + "}}");
        sim.println("{JSON_END_MARKER}");
    }}

{_JAVA_ESC_HELPER}
}}
"""


def build_create_section_plane_macro(
    plane_name: str,
    origin: tuple[float, float, float],
    normal: tuple[float, float, float],
    class_name: str = "CreateSectionPlaneMacro",
) -> str:
    """Create a PlaneSection derived part across all regions."""
    pname = _esc(plane_name)
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.base.neo.*;
import star.vis.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        Units units_m = sim.getUnitsManager().getPreferredUnits(Dimensions.Builder().length(1).build());
        PlaneSection plane = (PlaneSection) sim.getPartManager().createImplicitPart(
            new NeoObjectVector(sim.getRegionManager().getRegions().toArray()),
            new DoubleVector(new double[] {{{normal[0]}, {normal[1]}, {normal[2]}}}),
            new DoubleVector(new double[] {{{origin[0]}, {origin[1]}, {origin[2]}}}),
            0, 1, new DoubleVector(new double[] {{0.0}})
        );
        plane.setPresentationName("{pname}");
        plane.getOriginCoordinate().setCoordinate(units_m, units_m, units_m, new DoubleVector(new double[] {{{origin[0]}, {origin[1]}, {origin[2]}}}));

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"plane_name\\": \\"{pname}\\", \\"origin\\": [{origin[0]}, {origin[1]}, {origin[2]}], \\"normal\\": [{normal[0]}, {normal[1]}, {normal[2]}]}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_configure_scene_macro(
    scene_name: str,
    scene_type: Literal["geometry", "mesh", "scalar", "vector"],
    export_png_path: Path,
    field_function: str = "Velocity",
    camera_preset: Literal["iso", "+x", "-x", "+y", "-y", "+z", "-z"] = "iso",
    class_name: str = "ConfigureSceneMacro",
) -> str:
    """Create or update a Geometry/Mesh/Scalar/Vector scene, orient camera, and export PNG."""
    sname = _esc(scene_name)
    ff = _esc(field_function)
    png_str = _esc(export_png_path.resolve().as_posix())

    if scene_type == "scalar":
        disp_code = f"""        ScalarDisplayer disp = scene.getDisplayerManager().createScalarDisplayer("Scalar");
        disp.getScalarDisplayQuantity().setFieldFunction(sim.getFieldFunctionManager().getFunction("{ff}"));
        disp.getInputParts().setObjects(sim.getRegionManager().getRegions());"""
    elif scene_type == "vector":
        disp_code = f"""        VectorDisplayer disp = scene.getDisplayerManager().createVectorDisplayer("Vector");
        disp.getVectorDisplayQuantity().setFieldFunction(sim.getFieldFunctionManager().getFunction("{ff}"));
        disp.getInputParts().setObjects(sim.getRegionManager().getRegions());"""
    elif scene_type == "mesh":
        disp_code = """        PartDisplayer disp = scene.getDisplayerManager().createPartDisplayer("Mesh", -1, 4);
        disp.setMesh(true);
        disp.getInputParts().setObjects(sim.getRegionManager().getRegions());"""
    else:
        disp_code = """        PartDisplayer disp = scene.getDisplayerManager().createPartDisplayer("Geometry", -1, 4);
        disp.setSurface(true);
        disp.getInputParts().setObjects(sim.getRegionManager().getRegions());"""

    return f"""package star.macro;

import star.common.*;
import star.vis.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        Scene scene = sim.getSceneManager().createScene("{sname}");
        scene.setPresentationName("{sname}");
        scene.initializeAndWait();
{disp_code}
        scene.resetCamera();
        scene.printAndWait("{png_str}", 1, 1280, 720, true, false);

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"scene_name\\": \\"{sname}\\", \\"scene_type\\": \\"{scene_type}\\", \\"camera_preset\\": \\"{camera_preset}\\", \\"exported_images\\": [\\"{png_str}\\"]}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""


def build_run_and_extract_macro(
    steps: int = 200,
    report_names: list[str] | None = None,
    save_sim: bool = True,
    class_name: str = "RunAndExtractMacro",
) -> str:
    """Run solver for `steps` iterations and return a compact JSON summary of cells, iterations, and reports."""
    filter_names = report_names or []
    filter_java = ", ".join(f'"{_esc(n)}"' for n in filter_names)
    save_line = "        sim.saveState(sim.getSessionPath());" if save_sim else ""
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.base.report.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        if ({steps} > 0) {{
            sim.getSimulationIterator().step({steps});
        }}
        int curIter = sim.getSimulationIterator().getCurrentIteration();

        long totalCells = 0;
        try {{
            FvRepresentation fvRep = (FvRepresentation) sim.getRepresentationManager().getObject("Volume Mesh");
            totalCells = fvRep.getCellCount();
        }} catch (Exception ignored) {{}}

        Set<String> wanted = new HashSet<>(Arrays.asList({filter_java}));
        StringBuilder reportsJson = new StringBuilder("{{");
        int count = 0;
        for (Report rep : sim.getReportManager().getObjects()) {{
            String rname = rep.getPresentationName();
            if (!wanted.isEmpty() && !wanted.contains(rname)) continue;
            try {{
                double val = rep.getReportMonitorValue();
                if (count++ > 0) reportsJson.append(", ");
                reportsJson.append("\\"").append(esc(rname)).append("\\": ").append(val);
            }} catch (Exception ignored) {{}}
        }}
        reportsJson.append("}}");
{save_line}
        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"current_iteration\\": " + curIter + ", \\"steps_executed\\": {steps}, \\"total_cells\\": " + totalCells + ", \\"reports\\": " + reportsJson.toString() + "}}");
        sim.println("{JSON_END_MARKER}");
    }}

{_JAVA_ESC_HELPER}
}}
"""


def build_inspect_mesh_pipeline_macro(
    class_name: str = "InspectMeshPipelineMacro",
) -> str:
    """Read-only dump of Geometry/Mesh Operations, Custom Mesh Controls, and empty-binding audit."""
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.meshing.*;
import star.base.report.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        StringBuilder ops = new StringBuilder("[");
        StringBuilder ctrls = new StringBuilder("[");
        StringBuilder emptyCtrls = new StringBuilder("[");
        StringBuilder emptyBnds = new StringBuilder("[");
        StringBuilder emptyReps = new StringBuilder("[");

        int opIdx = 0, cmIdx = 0, ecIdx = 0, ebIdx = 0, erIdx = 0;
        for (MeshOperation op : sim.get(MeshOperationManager.class).getObjects()) {{
            if (opIdx++ > 0) ops.append(", ");
            ops.append("{{\\"name\\": \\"").append(esc(op.getPresentationName()))
               .append("\\", \\"type\\": \\"").append(esc(op.getClass().getSimpleName()))
               .append("\\", \\"inputs\\": ").append(op.getInputGeometryObjects().getObjects().size())
               .append(", \\"outputs\\": \\"").append(esc(op.getOutputPartNames()))
               .append("\\", \\"dirty\\": ").append(op.isDirty())
               .append(", \\"empty_input\\": ").append(op.hasEmptyInput()).append("}}");

            if (op instanceof AutoMeshOperation) {{
                AutoMeshOperation amo = (AutoMeshOperation) op;
                if (cmIdx++ > 0) ctrls.append(", ");
                ctrls.append("{{\\"operation\\": \\"").append(esc(amo.getPresentationName())).append("\\", \\"controls\\": [");
                int cIdx = 0;
                for (CustomMeshControl cc : amo.getCustomMeshControls().getObjects()) {{
                    int nBound = cc.getGeometryObjects().getObjects().size();
                    boolean isEmpty = (nBound == 0);
                    if (cIdx++ > 0) ctrls.append(", ");
                    ctrls.append("{{\\"name\\": \\"").append(esc(cc.getPresentationName()))
                         .append("\\", \\"enabled\\": ").append(cc.getEnableControl())
                         .append(", \\"bound_count\\": ").append(nBound)
                         .append(", \\"empty\\": ").append(isEmpty).append("}}");
                    if (isEmpty) {{
                        if (ecIdx++ > 0) emptyCtrls.append(", ");
                        emptyCtrls.append("\\"").append(esc(amo.getPresentationName() + "/" + cc.getPresentationName())).append("\\"");
                    }}
                }}
                ctrls.append("]}}");
            }}
        }}
        ops.append("]");
        ctrls.append("]");

        for (Region reg : sim.getRegionManager().getRegions()) {{
            for (Boundary bnd : reg.getBoundaryManager().getBoundaries()) {{
                if (bnd.getPartSurfaceGroup().getObjects().isEmpty()) {{
                    if (ebIdx++ > 0) emptyBnds.append(", ");
                    emptyBnds.append("\\"").append(esc(reg.getPresentationName() + "/" + bnd.getPresentationName())).append("\\"");
                }}
            }}
        }}
        for (Report rep : sim.getReportManager().getObjects()) {{
            try {{
                Object pg = rep.getClass().getMethod("getParts").invoke(rep);
                Object objs = pg.getClass().getMethod("getObjects").invoke(pg);
                if (objs instanceof Collection && ((Collection<?>) objs).isEmpty()) {{
                    if (erIdx++ > 0) emptyReps.append(", ");
                    emptyReps.append("\\"").append(esc(rep.getPresentationName())).append("\\"");
                }}
            }} catch (Exception ignored) {{}}
        }}
        emptyCtrls.append("]");
        emptyBnds.append("]");
        emptyReps.append("]");

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"operations\\": " + ops + ", \\"mesh_controls\\": " + ctrls
            + ", \\"audit\\": {{\\"empty_controls\\": " + emptyCtrls
            + ", \\"empty_boundaries\\": " + emptyBnds
            + ", \\"empty_reports\\": " + emptyReps + "}}}}");
        sim.println("{JSON_END_MARKER}");
    }}

{_JAVA_ESC_HELPER}
}}
"""


def build_find_surfaces_in_bbox_macro(
    bbox: tuple[float, float, float, float, float, float],
    part_name: str | None = None,
    padding: float = 0.0,
    class_name: str = "FindSurfacesInBboxMacro",
) -> str:
    """Find PartSurfaces whose Geometry bounding box overlaps [xmin, ymin, zmin, xmax, ymax, zmax] (+padding)."""
    xmin, ymin, zmin, xmax, ymax, zmax = (
        bbox[0] - padding,
        bbox[1] - padding,
        bbox[2] - padding,
        bbox[3] + padding,
        bbox[4] + padding,
        bbox[5] + padding,
    )
    part_filter = _esc(part_name) if part_name else ""
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.meshing.*;
import star.base.report.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        double qXmin = {xmin}, qYmin = {ymin}, qZmin = {zmin};
        double qXmax = {xmax}, qYmax = {ymax}, qZmax = {zmax};
        String partFilter = "{part_filter}";

        Map<PartSurface, List<String>> surfaceControls = new HashMap<>();
        for (MeshOperation op : sim.get(MeshOperationManager.class).getObjects()) {{
            if (op instanceof AutoMeshOperation) {{
                AutoMeshOperation amo = (AutoMeshOperation) op;
                for (CustomMeshControl cc : amo.getCustomMeshControls().getObjects()) {{
                    String cname = amo.getPresentationName() + "/" + cc.getPresentationName();
                    for (GeometryObject go : cc.getGeometryObjects().getObjects()) {{
                        if (go instanceof PartSurface) {{
                            surfaceControls.computeIfAbsent((PartSurface) go, k -> new ArrayList<>()).add(cname);
                        }}
                    }}
                }}
            }}
        }}

        Representation geomRep = sim.getRepresentationManager().getObject("Geometry");
        FieldFunction pos = sim.getFieldFunctionManager().getFunction("Position");
        FieldFunction posX = pos.getComponentFunction(0);
        FieldFunction posY = pos.getComponentFunction(1);
        FieldFunction posZ = pos.getComponentFunction(2);

        MinReport minRep = sim.getReportManager().createReport(MinReport.class);
        MaxReport maxRep = sim.getReportManager().createReport(MaxReport.class);
        minRep.setRepresentation(geomRep);
        maxRep.setRepresentation(geomRep);

        StringBuilder matches = new StringBuilder("[");
        int count = 0;
        try {{
            for (GeometryPart part : sim.get(SimulationPartManager.class).getParts()) {{
                if (!partFilter.isEmpty() && !part.getPresentationName().equals(partFilter)) continue;
                for (PartSurface ps : part.getPartSurfaces()) {{
                    try {{
                        minRep.getParts().setObjects(ps);
                        maxRep.getParts().setObjects(ps);
                        minRep.setFieldFunction(posX); double sXmin = minRep.getReportMonitorValue();
                        maxRep.setFieldFunction(posX); double sXmax = maxRep.getReportMonitorValue();
                        if (sXmax < qXmin || sXmin > qXmax) continue;
                        minRep.setFieldFunction(posY); double sYmin = minRep.getReportMonitorValue();
                        maxRep.setFieldFunction(posY); double sYmax = maxRep.getReportMonitorValue();
                        if (sYmax < qYmin || sYmin > qYmax) continue;
                        minRep.setFieldFunction(posZ); double sZmin = minRep.getReportMonitorValue();
                        maxRep.setFieldFunction(posZ); double sZmax = maxRep.getReportMonitorValue();
                        if (sZmax < qZmin || sZmin > qZmax) continue;

                        if (count++ > 0) matches.append(", ");
                        List<String> cList = surfaceControls.getOrDefault(ps, Collections.emptyList());
                        StringBuilder cj = new StringBuilder("[");
                        for (int i = 0; i < cList.size(); i++) {{
                            if (i > 0) cj.append(", ");
                            cj.append("\\"").append(esc(cList.get(i))).append("\\"");
                        }}
                        cj.append("]");
                        matches.append("{{\\"part\\": \\"").append(esc(part.getPresentationName()))
                               .append("\\", \\"surface\\": \\"").append(esc(ps.getPresentationName()))
                               .append("\\", \\"bbox\\": [").append(sXmin).append(", ").append(sYmin).append(", ").append(sZmin)
                               .append(", ").append(sXmax).append(", ").append(sYmax).append(", ").append(sZmax)
                               .append("], \\"controls\\": ").append(cj).append("}}");
                    }} catch (Exception ignored) {{}}
                }}
            }}
        }} finally {{
            sim.getReportManager().removeObjects(minRep, maxRep);
        }}
        matches.append("]");

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"matched_count\\": " + count + ", \\"matches\\": " + matches + "}}");
        sim.println("{JSON_END_MARKER}");
    }}

{_JAVA_ESC_HELPER}
}}
"""


_NUMBER_WITH_UNITS_RE = re.compile(
    r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([A-Za-z][A-Za-z0-9/^*.\-]*)\s*$"
)


def split_definition_units(definition: str) -> tuple[str, str | None]:
    """Split '40 mm' into ('40', 'mm'). STAR-CCM+ expressions are unitless, so units must be set separately.

    Anything that is not a plain number followed by a unit (bare numbers, expressions) is returned unchanged.
    """
    m = _NUMBER_WITH_UNITS_RE.match(definition)
    return (m.group(1), m.group(2)) if m else (definition, None)


def build_set_parameter_macro(
    name: str,
    definition: str,
    save_after: bool = False,
    class_name: str = "SetParameterMacro",
) -> str:
    """Update a ScalarGlobalParameter ('40 mm', '-5 mm', '0.04', '${Other} * 2').

    A trailing unit is applied with setDefinitionAndUnits. The new definition is evaluated; if STAR-CCM+
    cannot evaluate it, the previous definition and units are restored and the payload carries `error`.
    """
    pname = _esc(name)
    value, units = split_definition_units(definition)
    pval = _esc(value)
    if units:
        set_code = f"""        Object u = sim.getUnitsManager().hasObject("{_esc(units)}");
        if (u == null) {{
            error = "Unknown units: {_esc(units)}";
        }} else {{
            q.setDefinitionAndUnits("{pval}", (Units) u);
        }}"""
    else:
        set_code = f"""        q.setDefinition("{pval}");"""
    save_line = "            sim.saveState(sim.getSessionPath());\n" if save_after else ""
    return f"""package star.macro;

import star.common.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        ScalarGlobalParameter p = (ScalarGlobalParameter) sim.get(GlobalParameterManager.class).getObject("{pname}");
        ScalarPhysicalQuantity q = p.getQuantity();
        String before = q.getDefinition();
        Units beforeUnits = q.getUnits();
        String error = "";
        double si = Double.NaN;
{set_code}
        if (error.isEmpty()) {{
            try {{
                q.evaluate();
                si = q.getSIValue();
            }} catch (Exception e) {{
                error = String.valueOf(e.getMessage()).replace("\\n", " ").trim();
                try {{
                    q.setDefinitionAndUnits(before, beforeUnits);
                }} catch (Exception ignored) {{
                }}
            }}
        }}
        if (error.isEmpty()) {{
{save_line}        }}
        String siJson = Double.isNaN(si) ? "null" : String.valueOf(si);
        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"parameter\\": \\"{pname}\\", \\"before\\": \\"" + esc(before) + "\\", \\"after\\": \\"" + esc(q.getDefinition()) + "\\", \\"units\\": \\"" + esc(q.getUnits().getPresentationName()) + "\\", \\"si_value\\": " + siJson + ", \\"error\\": \\"" + esc(error) + "\\"}}");
        sim.println("{JSON_END_MARKER}");
    }}

{_JAVA_ESC_HELPER}
}}
"""


def build_clear_mesh_and_solution_macro(
    save_after: bool = True,
    class_name: str = "ClearMeshAndSolutionMacro",
) -> str:
    """Clear solution history and generated meshes (shrinks .sim for HPC upload) and optionally save."""
    save_line = "        sim.saveState(sim.getSessionPath());\n" if save_after else ""
    return f"""package star.macro;

import star.common.*;
import star.meshing.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        boolean clearedSolution = false;
        boolean clearedMesh = false;
        try {{
            sim.getSolution().clearSolution();
            clearedSolution = true;
        }} catch (Exception ignored) {{}}
        try {{
            sim.get(MeshPipelineController.class).clearGeneratedMeshes();
            clearedMesh = true;
        }} catch (Exception ignored) {{}}
{save_line}        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"cleared_solution\\": " + clearedSolution + ", \\"cleared_mesh\\": " + clearedMesh + ", \\"saved\\": {str(save_after).lower()}}}");
        sim.println("{JSON_END_MARKER}");
    }}
}}
"""
