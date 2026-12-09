"""Data-driven mesh failure rule table. Add a row for each new error family; no parser code changes needed.

Each rule: id, explanation, patterns (regex on failure messages/errors/warnings),
counts ({count_key: (">"|"<", threshold)} on parsed final counts), fixes (ranked, least invasive first).
Fix ids map to curated macros (see FIX_CATALOG); tiers: 1 local controls, 2 mesher options,
3 operation pipeline, 4 targeted repair, 5 local surface wrapper (last resort).
"""

from __future__ import annotations

FIX_CATALOG: dict[str, dict[str, object]] = {
    "local_min_surface_size": {"tier": 1, "desc": "Local surface control on offending PartSurfaces: smaller min/target size."},
    "enable_proximity_refinement": {"tier": 1, "desc": "Enable/raise surface proximity refinement (search floor, points in gap)."},
    "local_curvature_points": {"tier": 1, "desc": "Increase curvature points/circle on offending surfaces."},
    "reduce_surface_growth_rate": {"tier": 1, "desc": "Slower surface growth rate near defect cluster."},
    "toggle_project_to_cad": {"tier": 2, "desc": "Disable Project to CAD on failing part (or enable if facets are coarse)."},
    "relax_auto_surface_repair": {"tier": 2, "desc": "Lower Automatic Surface Repair aggressiveness / proximity threshold."},
    "prism_layer_reduction": {"tier": 2, "desc": "Enable gap fill / layer reduction %, fewer layers on offending surfaces."},
    "disable_prisms_on_surfaces": {"tier": 2, "desc": "Turn off prism layers on offending surfaces only."},
    "volume_quality_optimizer": {"tier": 2, "desc": "Raise optimizer cycles / quality thresholds; smaller local volume size."},
    "fix_subtract_coplanar": {"tier": 3, "desc": "Coplanar/tangent contact: offset or extend input, transform before subtract, re-run boolean."},
    "check_transform_order": {"tier": 3, "desc": "Verify Transform ops run before Subtract/Wrapper and apply to all dependent parts."},
    "fix_region_assignment": {"tier": 3, "desc": "Re-assign parts->regions (porous/fluid), check interfaces exist."},
    "fix_wrapper_seed_point": {"tier": 3, "desc": "Move wrapper/volume-of-interest seed point inside fluid after transform."},
    "targeted_surface_repair": {"tier": 4, "desc": "Surface repair restricted to offending surfaces (not whole part)."},
    "local_surface_wrapper": {"tier": 5, "desc": "LAST RESORT: wrap only offending sub-assembly, contact prevention, exclude porous parts."},
    "increase_memory_or_np": {"tier": 1, "desc": "Resource issue: more cores/memory or coarser base size."},
}

MESH_RULES: list[dict[str, object]] = [
    {
        "id": "self_intersection",
        "explanation": "Surface faces intersect each other; volume mesher cannot determine inside/outside.",
        "patterns": [r"intersects self", r"self-intersect", r"intersecting faces remaining"],
        "counts": {"pierced_faces": (">", 0), "intersecting_faces": (">", 0)},
        "fixes": ["local_min_surface_size", "enable_proximity_refinement", "fix_subtract_coplanar",
                  "toggle_project_to_cad", "relax_auto_surface_repair", "targeted_surface_repair", "local_surface_wrapper"],
    },
    {
        "id": "non_manifold_or_open",
        "explanation": "Surface not closed/manifold (free or non-manifold edges); region volume undefined.",
        "patterns": [r"non-manifold", r"free edge", r"not closed", r"open surface", r"holes? in surface"],
        "counts": {"free_edges": (">", 0), "non-manifold_edges": (">", 0), "non-manifold_vertices": (">", 0)},
        "fixes": ["check_transform_order", "fix_subtract_coplanar", "toggle_project_to_cad",
                  "local_min_surface_size", "targeted_surface_repair", "local_surface_wrapper"],
    },
    {
        "id": "close_proximity_thin_gap",
        "explanation": "Surfaces closer than local cell size (thin gaps/flaps); remesher/repair collapses or pierces them.",
        "patterns": [r"close proximity"],
        "counts": {"close_proximity_faces": (">", 100)},
        "fixes": ["enable_proximity_refinement", "local_min_surface_size", "relax_auto_surface_repair",
                  "prism_layer_reduction", "local_surface_wrapper"],
    },
    {
        "id": "sidedness_orientation",
        "explanation": "Inside/outside or face orientation could not be resolved (often from repair patching or leaks).",
        "patterns": [r"sidedness", r"orientation may not be accurate", r"inconsistent(ly)? oriented",
                     r"attempting to orient the surface"],
        "fixes": ["fix_subtract_coplanar", "relax_auto_surface_repair", "fix_wrapper_seed_point",
                  "targeted_surface_repair", "local_surface_wrapper"],
    },
    {
        "id": "poor_surface_quality",
        "explanation": "Degenerate surface triangles (quality ~0) left after remeshing.",
        "counts": {"worst_tri_quality_x1000": ("<", 5)},
        "fixes": ["local_min_surface_size", "local_curvature_points", "reduce_surface_growth_rate", "toggle_project_to_cad"],
    },
    {
        "id": "prism_layer_collapse",
        "explanation": "Prism subsurface invalid/collapsed in tight regions.",
        "patterns": [r"prism.*(fail|collapse)", r"subsurface.*(fail|invalid)", r"layer.*collapse"],
        "counts": {"collapsed_faces": (">", 0)},
        "fixes": ["prism_layer_reduction", "disable_prisms_on_surfaces", "local_min_surface_size"],
    },
    {
        "id": "volume_cell_quality",
        "explanation": "Volume mesher produced negative/invalid cells or failed quality optimization.",
        "patterns": [r"negative (cell )?volume", r"invalid cells?", r"below quality threshold", r"degenerate cells? remain"],
        "fixes": ["volume_quality_optimizer", "local_min_surface_size", "prism_layer_reduction", "disable_prisms_on_surfaces"],
    },
    {
        "id": "region_or_wrapper_topology",
        "explanation": "Region/part topology broken (porous region empty, wrapper leak, missing seed/region).",
        "patterns": [r"no volume mesh", r"porous", r"leak", r"seed point", r"region .* (not found|empty|does not exist)",
                     r"volume of interest"],
        "fixes": ["fix_region_assignment", "fix_wrapper_seed_point", "check_transform_order", "local_surface_wrapper"],
    },
    {
        "id": "boolean_transform",
        "explanation": "Part operation (subtract/unite/transform/CAD association) failed or produced empty part.",
        "patterns": [r"subtract.*fail", r"boolean", r"empty part", r"transform.*fail",
                     r"does not exist in manager"],
        "fixes": ["check_transform_order", "fix_subtract_coplanar", "toggle_project_to_cad"],
    },
    {
        "id": "resources",
        "explanation": "Out of memory, license, or timeout.",
        "patterns": [r"out of memory", r"bad_alloc", r"license", r"timed? ?out", r"killed"],
        "fixes": ["increase_memory_or_np"],
    },
]
