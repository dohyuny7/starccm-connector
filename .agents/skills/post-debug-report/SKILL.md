---
name: post-debug-report
description: Write a standardized post-debug report after a STAR-CCM+ mesh or solver debugging session. Use when a debugging run finishes (pass or fail) and the user wants a summary report or markdown artifact.
---

# Post-Debug Report

Write a concise, reproducible markdown report with these 8 sections in order. Never paste raw STAR-CCM+ logs; cite structured findings from `diagnose_mesh_log` and `inspect_mesh_quality`.

## Required Sections

1. **Header & Context** — Case file (original path vs. sandbox copy), STAR-CCM+ version, core count (`-np`), and confirmation that the original `.sim` was untouched.
2. **Executive Summary** — 2–3 sentence verdict: pass/fail, final cell count, wall time, and whether a Surface Wrapper was avoided or used.
3. **Root Cause Analysis** — Failing parts/surfaces, defect cluster coordinates/bounding boxes, and why the mesher/solver failed (referencing `diagnose_mesh_log` rule IDs and counts).
4. **Fixes Tried (Before → After)** — Chronological markdown table:
   `| Fix Tried | Before → After (failed parts, pierced faces, intersecting edges, worst tri quality, cells) | Status |`
   (`Kept` or `Rolled Back`).
5. **Winning Pipeline Changes** — Exact operations, part surfaces, and parameter values changed so the fix can be reproduced on the original `.sim`.
6. **Final Mesh / Solver Quality Audit** — Key metrics from `inspect_mesh_quality` (`total_cells`, `negative_volume_cells`, `min_face_validity`, `min_cell_quality`, `min_volume_change`, `max_skewness_angle_deg`) or solver convergence/reports.
7. **Caveats & Recommended Next Steps** — Side effects (e.g. broken imprints/interfaces, skewness warnings, disabled prisms) and concrete pre-solve checks.
8. **Artifacts & Paths** — Clickable `file://` links to the fixed sandbox `.sim`, checkpoints, exported scene PNGs, and any `ERROR_LOG.md` entries added.
