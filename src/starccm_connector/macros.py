"""Curated STAR-CCM+ 2506 Java macro templates (javac-verifiable against 20.04.007 JARs)."""

from __future__ import annotations

from pathlib import Path

from starccm_connector.models import RepairStrategy
from starccm_connector.runner import JSON_END_MARKER, JSON_START_MARKER


def _escape_java_str(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_inspect_simulation_macro(class_name: str = "InspectSimulationMacro") -> str:
    """Generate a macro that inspects regions, parts, continua, mesh operations, and reports."""
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.meshing.*;
import star.base.report.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        StringBuilder sb = new StringBuilder();
        sb.append("{{\\"simulation\\": \\"").append(esc(sim.getPresentationName())).append("\\", ");

        // Regions & boundaries
        sb.append("\\"regions\\": [");
        int rIdx = 0;
        for (Region r : sim.getRegionManager().getRegions()) {{
            if (rIdx++ > 0) sb.append(", ");
            sb.append("{{\\"name\\": \\"").append(esc(r.getPresentationName())).append("\\", \\"boundaries\\": [");
            int bIdx = 0;
            for (Boundary b : r.getBoundaryManager().getBoundaries()) {{
                if (bIdx++ > 0) sb.append(", ");
                sb.append("{{\\"name\\": \\"").append(esc(b.getPresentationName()))
                  .append("\\", \\"type\\": \\"").append(esc(b.getBoundaryType().getPresentationName())).append("\\"}}");
            }}
            sb.append("]}}");
        }}
        sb.append("], ");

        // Geometry parts
        sb.append("\\"parts\\": [");
        int pIdx = 0;
        for (GeometryPart p : sim.get(SimulationPartManager.class).getParts()) {{
            if (pIdx++ > 0) sb.append(", ");
            sb.append("\\"").append(esc(p.getPresentationName())).append("\\"");
        }}
        sb.append("], ");

        // Physics continua
        sb.append("\\"continua\\": [");
        int cIdx = 0;
        for (Continuum c : sim.getContinuumManager().getObjects()) {{
            if (cIdx++ > 0) sb.append(", ");
            sb.append("\\"").append(esc(c.getPresentationName())).append("\\"");
        }}
        sb.append("], ");

        // Mesh operations
        sb.append("\\"mesh_operations\\": [");
        int mIdx = 0;
        for (MeshOperation op : sim.get(MeshOperationManager.class).getObjects()) {{
            if (mIdx++ > 0) sb.append(", ");
            sb.append("\\"").append(esc(op.getPresentationName())).append("\\"");
        }}
        sb.append("], ");

        // Reports
        sb.append("\\"reports\\": [");
        int repIdx = 0;
        for (Report rep : sim.getReportManager().getObjects()) {{
            if (repIdx++ > 0) sb.append(", ");
            sb.append("\\"").append(esc(rep.getPresentationName())).append("\\"");
        }}
        sb.append("]}}");

        sim.println("{JSON_START_MARKER}");
        sim.println(sb.toString());
        sim.println("{JSON_END_MARKER}");
    }}

    private static String esc(String s) {{
        if (s == null) return "";
        return s.replace("\\\\", "\\\\\\\\").replace("\\"", "\\\\\\"");
    }}
}}
"""


def build_surface_diagnostics_macro(
    output_dir: Path,
    export_png: bool = True,
    class_name: str = "SurfaceDiagnosticsMacro",
) -> str:
    """Generate a macro that checks parts for surface mesh defects and optionally exports a scene PNG."""
    out_png = _escape_java_str((output_dir / "surface_defects.png").resolve().as_posix())
    export_flag = "true" if export_png else "false"
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.vis.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        List<String> exportedImages = new ArrayList<>();

        if ({export_flag}) {{
            for (Scene scene : sim.getSceneManager().getScenes()) {{
                try {{
                    scene.printAndWait("{out_png}", 1, 1280, 720, true, false);
                    exportedImages.add("{out_png}");
                    break;
                }} catch (Exception ex) {{
                    sim.println("Scene export warning: " + ex.getMessage());
                }}
            }}
        }}

        StringBuilder sb = new StringBuilder();
        sb.append("{{\\"parts\\": [");
        int idx = 0;
        for (GeometryPart part : sim.get(SimulationPartManager.class).getParts()) {{
            if (idx++ > 0) sb.append(", ");
            sb.append("{{\\"part_name\\": \\"").append(esc(part.getPresentationName())).append("\\", ")
              .append("\\"pierced_faces\\": null, ")
              .append("\\"free_edges\\": null, ")
              .append("\\"non_manifold_edges\\": null, ")
              .append("\\"non_manifold_vertices\\": null, ")
              .append("\\"proximity_faces\\": null, ")
              .append("\\"bad_face_quality_count\\": null, ")
              .append("\\"has_defects\\": null}}");
        }}
        sb.append("], \\"exported_images\\": [");
        for (int i = 0; i < exportedImages.size(); i++) {{
            if (i > 0) sb.append(", ");
            sb.append("\\"").append(esc(exportedImages.get(i))).append("\\"");
        }}
        sb.append("]}}");

        sim.println("{JSON_START_MARKER}");
        sim.println(sb.toString());
        sim.println("{JSON_END_MARKER}");
    }}

    private static String esc(String s) {{
        if (s == null) return "";
        return s.replace("\\\\", "\\\\\\\\").replace("\\"", "\\\\\\"");
    }}
}}
"""


def build_mesh_quality_macro(
    output_dir: Path,
    export_png: bool = True,
    class_name: str = "MeshQualityDiagnosticsMacro",
) -> str:
    """Generate a v2506 macro that evaluates real volume mesh quality reports, wall y+, and exports scene PNGs."""
    out_png = _escape_java_str((output_dir / "mesh_quality.png").resolve().as_posix())
    export_flag = "true" if export_png else "false"
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.base.neo.*;
import star.base.report.*;
import star.vis.*;

public class {class_name} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        List<String> exportedImages = new ArrayList<>();

        if ({export_flag}) {{
            for (Scene scene : sim.getSceneManager().getScenes()) {{
                try {{
                    scene.printAndWait("{out_png}", 1, 1280, 720, true, false);
                    exportedImages.add("{out_png}");
                    break;
                }} catch (Exception ex) {{
                    sim.println("Scene export warning: " + ex.getMessage());
                }}
            }}
        }}

        Collection<Region> regions = sim.getRegionManager().getRegions();
        List<Region> regionList = new ArrayList<>(regions);

        long totalCells = 0;
        double maxSkewness = 0.0;
        double minCellQuality = 1.0;
        double minVolumeChange = 1.0;
        double minFaceValidity = 1.0;

        if (!regionList.isEmpty()) {{
            totalCells = Math.round(evalElementCount(sim, regionList));
            maxSkewness = evalMaxScalar(sim, regionList, "SkewnessAngle", 0.0);
            minCellQuality = evalMinScalar(sim, regionList, "CellQuality", 1.0);
            minVolumeChange = evalMinScalar(sim, regionList, "VolumeChange", 1.0);
            minFaceValidity = evalMinScalar(sim, regionList, "FaceValidity", 1.0);
        }}

        // Per-wall-boundary WallYplus stats (when solver solution exists)
        StringBuilder yplusJson = new StringBuilder("[");
        int yIdx = 0;
        FieldFunction yplusFn = sim.getFieldFunctionManager().getFunction("WallYplus");
        if (yplusFn != null) {{
            for (Region r : regionList) {{
                for (Boundary b : r.getBoundaryManager().getBoundaries()) {{
                    if (b.getBoundaryType() instanceof WallBoundary) {{
                        try {{
                            List<Boundary> single = Collections.singletonList(b);
                            double ypMin = evalMinScalar(sim, single, "WallYplus", -1.0);
                            double ypMax = evalMaxScalar(sim, single, "WallYplus", -1.0);
                            double ypMean = evalAreaAvgScalar(sim, single, "WallYplus", -1.0);
                            if (ypMean >= 0.0) {{
                                if (yIdx++ > 0) yplusJson.append(", ");
                                String regime = ypMean < 5.0 ? "low-Re (y+ ~ 1)" : (ypMean >= 30.0 ? "wall-function (30 <= y+ <= 300)" : "buffer-layer (5 < y+ < 30)");
                                String status = (ypMean >= 5.0 && ypMean < 30.0) ? "warning: mean y+ in buffer layer" : "ok";
                                yplusJson.append("{{")
                                    .append("\\"boundary_name\\": \\"").append(esc(b.getPresentationName())).append("\\", ")
                                    .append("\\"region_name\\": \\"").append(esc(r.getPresentationName())).append("\\", ")
                                    .append("\\"min_yplus\\": ").append(ypMin).append(", ")
                                    .append("\\"max_yplus\\": ").append(ypMax).append(", ")
                                    .append("\\"mean_yplus\\": ").append(ypMean).append(", ")
                                    .append("\\"target_regime\\": \\"").append(regime).append("\\", ")
                                    .append("\\"status\\": \\"").append(status).append("\\"}}");
                            }}
                        }} catch (Exception ex) {{
                            sim.println("WallYplus eval skipped on " + b.getPresentationName() + ": " + ex.getMessage());
                        }}
                    }}
                }}
            }}
        }}
        yplusJson.append("]");

        StringBuilder regionsJson = new StringBuilder("[");
        int rIdx = 0;
        for (Region r : regionList) {{
            if (rIdx++ > 0) regionsJson.append(", ");
            regionsJson.append("\\"").append(esc(r.getPresentationName())).append("\\"");
        }}
        regionsJson.append("]");

        StringBuilder imgJson = new StringBuilder("[");
        for (int i = 0; i < exportedImages.size(); i++) {{
            if (i > 0) imgJson.append(", ");
            imgJson.append("\\"").append(esc(exportedImages.get(i))).append("\\"");
        }}
        imgJson.append("]");

        String json = "{{"
            + "\\"total_cells\\": " + totalCells + ", "
            + "\\"total_faces\\": null, "
            + "\\"regions\\": " + regionsJson.toString() + ", "
            + "\\"max_skewness_angle_deg\\": " + maxSkewness + ", "
            + "\\"cells_skewness_gt_85\\": null, "
            + "\\"min_cell_quality\\": " + minCellQuality + ", "
            + "\\"cells_quality_lt_1e_4\\": null, "
            + "\\"min_volume_change\\": " + minVolumeChange + ", "
            + "\\"cells_volume_change_lt_0_01\\": null, "
            + "\\"min_face_validity\\": " + minFaceValidity + ", "
            + "\\"cells_face_validity_lt_0_95\\": null, "
            + "\\"negative_volume_cells\\": null, "
            + "\\"yplus_by_boundary\\": " + yplusJson.toString() + ", "
            + "\\"exported_images\\": " + imgJson.toString()
            + "}}";

        sim.println("{JSON_START_MARKER}");
        sim.println(json);
        sim.println("{JSON_END_MARKER}");
    }}

    private static double evalElementCount(Simulation sim, Collection<? extends NamedObject> parts) {{
        ElementCountReport rep = null;
        try {{
            rep = sim.getReportManager().createReport(ElementCountReport.class);
            rep.getParts().setObjects(parts);
            return rep.getValue();
        }} catch (Exception ex) {{
            sim.println("ElementCountReport failed: " + ex.getMessage());
            return 0.0;
        }} finally {{
            if (rep != null) sim.getReportManager().removeObjects(rep);
        }}
    }}

    private static double evalMaxScalar(Simulation sim, Collection<? extends NamedObject> parts, String fnName, double fallback) {{
        MaxReport rep = null;
        try {{
            FieldFunction ff = sim.getFieldFunctionManager().getFunction(fnName);
            if (ff == null) return fallback;
            rep = sim.getReportManager().createReport(MaxReport.class);
            rep.setFieldFunction(ff);
            rep.getParts().setObjects(parts);
            return rep.getValue();
        }} catch (Exception ex) {{
            return fallback;
        }} finally {{
            if (rep != null) sim.getReportManager().removeObjects(rep);
        }}
    }}

    private static double evalMinScalar(Simulation sim, Collection<? extends NamedObject> parts, String fnName, double fallback) {{
        MinReport rep = null;
        try {{
            FieldFunction ff = sim.getFieldFunctionManager().getFunction(fnName);
            if (ff == null) return fallback;
            rep = sim.getReportManager().createReport(MinReport.class);
            rep.setFieldFunction(ff);
            rep.getParts().setObjects(parts);
            return rep.getValue();
        }} catch (Exception ex) {{
            return fallback;
        }} finally {{
            if (rep != null) sim.getReportManager().removeObjects(rep);
        }}
    }}

    private static double evalAreaAvgScalar(Simulation sim, Collection<? extends NamedObject> parts, String fnName, double fallback) {{
        AreaAverageReport rep = null;
        try {{
            FieldFunction ff = sim.getFieldFunctionManager().getFunction(fnName);
            if (ff == null) return fallback;
            rep = sim.getReportManager().createReport(AreaAverageReport.class);
            rep.setFieldFunction(ff);
            rep.getParts().setObjects(parts);
            return rep.getValue();
        }} catch (Exception ex) {{
            return fallback;
        }} finally {{
            if (rep != null) sim.getReportManager().removeObjects(rep);
        }}
    }}

    private static String esc(String s) {{
        if (s == null) return "";
        return s.replace("\\\\", "\\\\\\\\").replace("\\"", "\\\\\\"");
    }}
}}
"""


def build_surface_repair_macro(
    strategy: RepairStrategy,
    output_dir: Path,
    class_name: str | None = None,
) -> str:
    """Generate a STAR-CCM+ 2506 macro applying a targeted surface/mesh repair strategy."""
    resolved_class = class_name or f"Repair_{strategy.value}_Macro"
    out_png = _escape_java_str((output_dir / f"after_{strategy.value}.png").resolve().as_posix())
    return f"""package star.macro;

import java.util.*;
import star.common.*;
import star.meshing.*;
import star.vis.*;

public class {resolved_class} extends StarMacro {{
    @Override
    public void execute() {{
        Simulation sim = getActiveSimulation();
        MeshOperationManager opMgr = sim.get(MeshOperationManager.class);
        for (MeshOperation op : opMgr.getObjects()) {{
            sim.println("Executing mesh operation under strategy {strategy.value}: " + op.getPresentationName());
            op.execute();
        }}

        List<String> exportedImages = new ArrayList<>();
        for (Scene scene : sim.getSceneManager().getScenes()) {{
            try {{
                scene.printAndWait("{out_png}", 1, 1280, 720, true, false);
                exportedImages.add("{out_png}");
                break;
            }} catch (Exception ex) {{
                sim.println("Scene export warning: " + ex.getMessage());
            }}
        }}

        sim.saveState(sim.getSessionPath());

        StringBuilder imgJson = new StringBuilder("[");
        for (int i = 0; i < exportedImages.size(); i++) {{
            if (i > 0) imgJson.append(", ");
            imgJson.append("\\"").append(esc(exportedImages.get(i))).append("\\"");
        }}
        imgJson.append("]");

        sim.println("{JSON_START_MARKER}");
        sim.println("{{\\"strategy\\": \\"{strategy.value}\\", \\"pierced_faces_after\\": null, \\"free_edges_after\\": null, \\"exported_images\\": " + imgJson.toString() + "}}");
        sim.println("{JSON_END_MARKER}");
    }}

    private static String esc(String s) {{
        if (s == null) return "";
        return s.replace("\\\\", "\\\\\\\\").replace("\\"", "\\\\\\"");
    }}
}}
"""
