"""Structural STAR-CCM+ meshing log parser: any log -> compact JSON diagnosis (no error-specific code)."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from starccm_connector.mesh_rules import MESH_RULES

_OP_RE = re.compile(r"^Executing Mesh Operation (.+?)\s*$")
_PART_START_RE = re.compile(r"^Meshing Part \d+ of \d+ : (.+?)\s*$")
_PART_DONE_RE = re.compile(r"^Done Meshing Part \d+ of \d+ : (.+?)\.")
_PART_FAIL_RE = re.compile(r"^Failed meshing part \d+ of \d+ : (.+?)\s*$")
_STAGE_RE = re.compile(r"^Executing (?!Mesh Operation)(.+?)(?: for Part .+)?\s*$")
_COUNT_RE = re.compile(
    r"(?:found\s+)?(\d[\d,]*)\s+(pierced faces|intersecting edges|intersecting faces|close proximity[^\n]*?faces|"
    r"invalid faces|collapsed faces|free edges|non-manifold edges|non-manifold vertices|faces with quality below [\d.]+|"
    r"isolated surfaces)",
    re.IGNORECASE,
)
_WORST_RE = re.compile(r"Worst Tri quality is ([\d.eE+-]+)")
_CELLS_RE = re.compile(r"Cells:\s*(\d+)\s+Faces:\s*(\d+)")
_COORD_RE = re.compile(r"^\s*\(\s*(-?[\d.eE+-]+)\s+(-?[\d.eE+-]+)\s+(-?[\d.eE+-]+)\s*\)\s*$")
_WARN_RE = re.compile(r"^\s*(WARNING:.*|Warning:.*|!!!.*|error:.*|An error occurred.*)$", re.IGNORECASE)
_SPAM_RE = re.compile(r"^\s*(found \d+ intersections|current local number of faces)", re.IGNORECASE)


def _num(s: str) -> int:
    return int(s.replace(",", ""))


def cluster_points(points: list[tuple[float, float, float]], radius: float = 0.05) -> list[dict[str, Any]]:
    """Single-linkage clustering of defect coordinates; tags each cluster planar/linear/volumetric."""
    pts = list(dict.fromkeys(points))
    clusters: list[list[tuple[float, float, float]]] = []
    for p in pts:
        merged = [c for c in clusters if any(math.dist(p, q) <= radius for q in c)]
        new = [p]
        for c in merged:
            new.extend(c)
            clusters.remove(c)
        clusters.append(new)

    out: list[dict[str, Any]] = []
    for c in sorted(clusters, key=len, reverse=True):
        mins = [min(p[i] for p in c) for i in range(3)]
        maxs = [max(p[i] for p in c) for i in range(3)]
        span = [round(maxs[i] - mins[i], 5) for i in range(3)]
        thin_axes = [ax for ax, s in zip("xyz", span) if s < 1e-3]
        shape = "point" if len(thin_axes) == 3 else "linear" if len(thin_axes) == 2 else "planar" if thin_axes else "volumetric"
        out.append({
            "points": len(c),
            "center": [round(sum(p[i] for p in c) / len(c), 5) for i in range(3)],
            "bbox_min": [round(v, 5) for v in mins],
            "bbox_max": [round(v, 5) for v in maxs],
            "span": span,
            "shape": shape,
            "thin_axes": thin_axes,
        })
    return out


def parse_mesh_log(text: str) -> dict[str, Any]:
    """Split a meshing log into operations/parts/stages and extract statuses, counts, warnings, coordinates."""
    parts: dict[str, dict[str, Any]] = {}
    operations: list[str] = []
    warnings: Counter[str] = Counter()
    errors: list[str] = []
    coords: list[tuple[float, float, float]] = []
    cur_part: str | None = None
    cur_stage: str | None = None
    pending_fail: str | None = None
    spam = 0

    def part(name: str) -> dict[str, Any]:
        return parts.setdefault(name, {"status": "running", "stages": {}, "failure": None, "failed_stage": None})

    def stage_rec() -> dict[str, Any] | None:
        if not cur_part or not cur_stage:
            return None
        return part(cur_part)["stages"].setdefault(cur_stage, {"counts": {}, "first_counts": {}})

    for raw in text.splitlines():
        line = raw.rstrip()
        s = line.strip()
        if not s or set(s) <= {"-"}:
            continue
        if _SPAM_RE.match(line):
            spam += 1
            continue

        if pending_fail:
            # Line right after "Failed meshing part" is the reason
            rec = part(pending_fail)
            rec["failure"] = rec["failure"] or s
            pending_fail = None
            continue
        if m := _OP_RE.match(s):
            operations.append(m.group(1))
            cur_part = cur_stage = None
            continue
        if m := _PART_START_RE.match(s):
            cur_part, cur_stage = m.group(1), None
            part(cur_part)
            continue
        if m := _PART_DONE_RE.match(s):
            rec = part(m.group(1))
            if rec["status"] != "failed":
                rec["status"] = "ok"
            continue
        if m := _PART_FAIL_RE.match(s):
            rec = part(m.group(1))
            rec["status"] = "failed"
            rec["failed_stage"] = rec["failed_stage"] or cur_stage if cur_part == m.group(1) else rec["failed_stage"]
            pending_fail = m.group(1)
            continue
        if m := _STAGE_RE.match(s):
            cur_stage = m.group(1)
            stage_rec()
            continue

        if m := _COORD_RE.match(line):
            coords.append((float(m.group(1)), float(m.group(2)), float(m.group(3))))
            continue
        if _WARN_RE.match(line):
            if s.lower().startswith(("error:", "an error occurred")):
                errors.append(s)
            else:
                warnings[re.sub(r"\d[\d,]*", "N", s)] += 1
            continue

        rec = stage_rec()
        if rec is None:
            continue
        for m in _COUNT_RE.finditer(s):
            key = re.sub(r"\s+", "_", re.sub(r"\(.*?\)", "", m.group(2).lower()).strip())
            rec["first_counts"].setdefault(key, _num(m.group(1)))
            rec["counts"][key] = _num(m.group(1))
        if m := _WORST_RE.search(s):
            rec["worst_tri_quality"] = float(m.group(1))
        if m := _CELLS_RE.search(s):
            rec["cells"] = int(m.group(1))

    # Compact stage records: drop empty, express trends
    for rec in parts.values():
        compact: dict[str, Any] = {}
        for name, st in rec["stages"].items():
            item: dict[str, Any] = {}
            for k, v in st["counts"].items():
                first = st["first_counts"].get(k, v)
                item[k] = v if first == v else f"{first}->{v}"
            for k in ("worst_tri_quality", "cells"):
                if k in st:
                    item[k] = st[k]
            if item:
                compact[name] = item
        rec["stages"] = compact

    return {
        "operations": operations,
        "parts": parts,
        "errors": list(dict.fromkeys(errors))[:10],
        "warnings": [f"{w} (x{n})" if n > 1 else w for w, n in warnings.most_common(10)],
        "clusters": cluster_points(coords),
        "spam_lines_dropped": spam,
    }


def classify(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """Match parsed log against the data-driven rule table; returns ranked matches or an 'unknown' entry."""
    haystack = "\n".join(
        [*(p["failure"] or "" for p in parsed["parts"].values()), *parsed["errors"], *parsed["warnings"]]
    )
    counts: dict[str, int] = {}
    for p in parsed["parts"].values():
        for st in p["stages"].values():
            for k, v in st.items():
                if isinstance(v, int) and not isinstance(v, bool):
                    counts[k] = max(counts.get(k, 0), v)
                elif isinstance(v, str) and "->" in v:
                    counts[k] = max(counts.get(k, 0), int(v.split("->")[-1]))
            if st.get("worst_tri_quality") is not None:
                counts["worst_tri_quality_x1000"] = min(
                    counts.get("worst_tri_quality_x1000", 1000), int(st["worst_tri_quality"] * 1000)
                )

    shapes = {c["shape"] for c in parsed["clusters"]}
    matches: list[dict[str, Any]] = []
    for rule in MESH_RULES:
        hit = any(re.search(rx, haystack, re.IGNORECASE) for rx in rule.get("patterns", []))
        for key, (op, thr) in rule.get("counts", {}).items():
            val = counts.get(key)
            if val is not None and ((op == ">" and val > thr) or (op == "<" and val < thr)):
                hit = True
        if hit:
            fixes = list(rule["fixes"])
            # Context re-rank: planar clusters point at coplanar booleans/transforms
            if "planar" in shapes and "fix_subtract_coplanar" in fixes:
                fixes.remove("fix_subtract_coplanar")
                fixes.insert(1, "fix_subtract_coplanar")
            matches.append({"class": rule["id"], "why": rule["explanation"], "ranked_fixes": fixes})
    if not matches and any(p["status"] == "failed" for p in parsed["parts"].values()) or (not matches and parsed["errors"]):
        matches.append({"class": "unknown", "why": "No rule matched; inspect failure context and add a rule.", "ranked_fixes": []})
    return matches


def failure_context(text: str, lines_before: int = 25) -> str:
    """Trimmed raw context around the first failure, for the 'unknown' fallback."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not _SPAM_RE.match(ln) and not _COORD_RE.match(ln)]
    for i, ln in enumerate(lines):
        if _PART_FAIL_RE.match(ln.strip()) or ln.strip().lower().startswith("error:"):
            return "\n".join(lines[max(0, i - lines_before) : i + 3])
    return "\n".join(lines[-lines_before:])


def diagnose_mesh_log(text: str) -> dict[str, Any]:
    """Full pipeline: parse -> classify -> compact diagnosis (failed parts first)."""
    parsed = parse_mesh_log(text)
    diagnosis = classify(parsed)
    failed = {k: v for k, v in parsed["parts"].items() if v["status"] == "failed"}
    ok = {k: v.get("stages", {}) for k, v in parsed["parts"].items() if v["status"] != "failed"}
    result: dict[str, Any] = {
        "failed_parts": failed,
        "ok_parts": {k: {"status": parsed["parts"][k]["status"]} | {"stages": s} for k, s in ok.items()},
        "errors": parsed["errors"],
        "warnings": parsed["warnings"],
        "defect_clusters": parsed["clusters"][:5],
        "diagnosis": diagnosis,
        "spam_lines_dropped": parsed["spam_lines_dropped"],
    }
    if any(d["class"] == "unknown" for d in diagnosis):
        result["failure_context"] = failure_context(text)
    return result
