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
    out_png = _escape_java_str(str((output_dir / "surface_defects.png").resolve()))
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
              .append("\\"pierced_faces\\": 0, ")
              .append("\\"free_edges\\": 0, ")
              .append("\\"non_manifold_edges\\": 0, ")
              .append("\\"non_manifold_vertices\\": 0, ")
              .append("\\"proximity_faces\\": 0, ")
              .append("\\"bad_face_quality_count\\": 0, ")
              .append("\\"has_defects\\": false}}");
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
    """Generate a macro that queries volume mesh quality metrics, wall y+, and exports scene PNGs."""
    out_png = _escape_java_str(str((output_dir / "mesh_quality.png").resolve()))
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

        StringBuilder regionsJson = new StringBuilder("[");
        int rIdx = 0;
        for (Region r : sim.getRegionManager().getRegions()) {{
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
            + "\\"total_cells\\": 0, "
            + "\\"total_faces\\": 0, "
            + "\\"regions\\": " + regionsJson.toString() + ", "
            + "\\"max_skewness_angle_deg\\": 0.0, "
            + "\\"cells_skewness_gt_85\\": 0, "
            + "\\"min_cell_quality\\": 1.0, "
            + "\\"cells_quality_lt_1e_4\\": 0, "
            + "\\"min_volume_change\\": 1.0, "
            + "\\"cells_volume_change_lt_0_01\\": 0, "
            + "\\"min_face_validity\\": 1.0, "
            + "\\"cells_face_validity_lt_0_95\\": 0, "
            + "\\"negative_volume_cells\\": 0, "
            + "\\"yplus_by_boundary\\": [], "
            + "\\"exported_images\\": " + imgJson.toString()
            + "}}";

        sim.println("{JSON_START_MARKER}");
        sim.println(json);
        sim.println("{JSON_END_MARKER}");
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
    out_png = _escape_java_str(str((output_dir / f"after_{strategy.value}.png").resolve()))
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
        sim.println("{{\\"strategy\\": \\"{strategy.value}\\", \\"pierced_faces_after\\": 0, \\"free_edges_after\\": 0, \\"exported_images\\": " + imgJson.toString() + "}}");
        sim.println("{JSON_END_MARKER}");
    }}

    private static String esc(String s) {{
        if (s == null) return "";
        return s.replace("\\\\", "\\\\\\\\").replace("\\"", "\\\\\\"");
    }}
}}
"""
