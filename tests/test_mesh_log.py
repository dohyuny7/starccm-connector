"""Tests for the generic mesh log parser, clustering, and rule-based classification."""

from __future__ import annotations

import json
from pathlib import Path

from starccm_connector.mesh_log import cluster_points, diagnose_mesh_log, parse_mesh_log
from starccm_connector.mesh_rules import FIX_CATALOG, MESH_RULES

FIXTURES = Path(__file__).parent / "fixtures" / "mesh_logs"


def test_self_intersection_car_log() -> None:
    text = (FIXTURES / "self_intersection_car.log").read_text(encoding="utf-8")
    d = diagnose_mesh_log(text)

    assert list(d["failed_parts"]) == ["0_Fluid"]
    fluid = d["failed_parts"]["0_Fluid"]
    assert fluid["failure"] == "Surface intersects self."
    assert fluid["failed_stage"] == "Trimmed Cell Mesher"
    repair = fluid["stages"]["Automatic Surface Repair"]
    assert repair["pierced_faces"] == "16065->11544"
    assert repair["close_proximity_faces"] == "1168->1696"
    assert d["ok_parts"]["Fins"]["status"] == "ok"
    assert d["ok_parts"]["Fins"]["stages"]["Trimmer"]["cells"] == 140248

    # All defect points lie on y = -0.640 -> planar clusters (two groups separated ~0.1 m in z)
    clusters = d["defect_clusters"]
    assert all(c["shape"] == "planar" and c["thin_axes"] == ["y"] for c in clusters)
    assert sum(c["points"] for c in clusters) == 8

    classes = [m["class"] for m in d["diagnosis"]]
    assert classes[0] == "self_intersection"
    assert "sidedness_orientation" in classes and "close_proximity_thin_gap" in classes
    # Planar cluster promotes coplanar-boolean fix to rank 2
    assert d["diagnosis"][0]["ranked_fixes"][1] == "fix_subtract_coplanar"
    assert d["spam_lines_dropped"] >= 4
    assert len(json.dumps(d)) < 5000  # compact for LLM context


def test_parser_robust_to_garbage_and_truncation() -> None:
    for text in ["", "random noise\n(1 2)\nFailed meshing part", "Meshing Part 1 of 1 : P\nExecuting Trimmer\n"]:
        parse_mesh_log(text)
        diagnose_mesh_log(text)
    d = diagnose_mesh_log("Meshing Part 1 of 1 : P\nFailed meshing part 1 of 1 : P\nSomething brand new happened.\n")
    assert d["diagnosis"][0]["class"] == "unknown"
    assert "Something brand new" in d["failed_parts"]["P"]["failure"]
    assert "failure_context" in d


def test_cluster_shapes() -> None:
    pts = [(0.0, 0.0, 0.0), (0.01, 0.01, 0.01), (0.02, 0.0, 0.03), (5.0, 5.0, 5.0)]
    cl = cluster_points(pts)
    assert len(cl) == 2 and cl[0]["points"] == 3 and cl[0]["shape"] == "volumetric"


def test_rule_fixes_exist_in_catalog() -> None:
    for rule in MESH_RULES:
        for fix in rule["fixes"]:
            assert fix in FIX_CATALOG, f"{rule['id']} references unknown fix {fix}"


def test_orient_surface_error_classified() -> None:
    log = (
        "Meshing Part 1 of 1 : 0_Fluid\n"
        "Executing Trimmed Cell Mesher for Part 0_Fluid\n"
        "An error occurred while attempting to orient the surface. "
        "This is usually due to self-intersections in the surface.\n"
        "Failed meshing part 1 of 1 : 0_Fluid\n"
    )
    d = diagnose_mesh_log(log)
    classes = [m["class"] for m in d["diagnosis"]]
    assert "self_intersection" in classes
    assert "sidedness_orientation" in classes


def test_configure_scene_uses_posix_path_for_json(tmp_path: Path) -> None:
    from starccm_connector.pipeline_macros import build_configure_scene_macro

    png = tmp_path / "sub" / "scene.png"
    src = build_configure_scene_macro("Mesh 1", "mesh", png)
    assert png.resolve().as_posix() in src
    assert "\\\\" not in src.split("exported_images")[1].splitlines()[0]
