# STAR-CCM+ Connector — Agent Operational & Efficiency Rules

## 1. Hands-Free Credit & Model Efficiency
- **Prefer curated MCP tools first:** Always use the built-in `starccm` MCP tools (`launch_starccm_session`, `import_cad_geometry`, `build_fluid_domain`, `calculate_yplus_prism`, `configure_mesh_pipeline`, `inspect_mesh_pipeline`, `find_surfaces_in_bbox`, `diagnose_mesh_log`, `inspect_surface_defects`, `inspect_mesh_quality`, `auto_repair_surface_mesh`, `configure_physics_continuum`, `set_boundary_condition`, `create_report_and_monitor`, `tune_solver_settings`, `run_and_extract`, `run_and_monitor_solver`, `configure_scene`) instead of writing raw Java macros. When no curated tool exists, batch related read-only Java inspections into a single `run_java_macro` call (and pass `timeout_seconds=300`–`600` for heavy full-car meshing runs). Use `dimension="2d"` for 2D benchmarks, `flow_model="coupled"` for steady laminar/external wakes, and `run_and_extract` for single-turn solve + report extraction.
- **Delegate multi-step research/log tasks to lighter subagents:** Proactively delegate multi-page local documentation/API lookups (3+ calls to `search_starccm_user_guide` / `search_starccm_api` / `get_starccm_class_doc`) or combing through long solver/connector logs to a `flash` or `flash_lite` subagent (`invoke_subagent(..., Model="flash")`) and return only the concise actionable answer. Run simple 1–2 tool lifecycle calls (`launch`, `stop`, `status`) directly to avoid subagent handoff overhead.
- **Isolate heavy multi-step phases (hands-free context compaction):** For noisy, multi-turn phases like iterative mesh quality repair or 3-level mesh convergence studies, delegate the phase to a subagent so its intermediate turns are discarded automatically and only a concise summary (cell count, $y^+$, checkpoint ID, report table) enters the main context.
- **Keep tool outputs compact:** Pass tight `limit` (5–10), `max_chars` (3500–5000), and `tail_lines` (40–80) when calling doc or log tools.
- **Compile before executing custom Java:** Whenever `run_java_macro` is required, keep `verify_compile=True` (default) so `javac` catches v2506 API errors locally before touching STAR-CCM+.

## 2. STAR-CCM+ Operational Safety Rules
- **Full shutdown verification:** Whenever the user asks to shut off/down STAR-CCM+, call `stop_starccm_session(kill_all=True)` and verify `verified_clean == True` and `remaining_processes == []`. Never leave orphaned `starccm+.exe`, `star-ccm+.exe`, `mpiexec.exe`, `smpd.exe`, or GUI windows running.
- **Never mutate original `.sim` files directly:** Use `import_sim_to_sandbox` and checkpointing (`create_sim_checkpoint` / `restore_sim_checkpoint`) before risky mesh or solver changes.
- **Single-license sequential discipline:** Never spawn a second STAR-CCM+ server while one is already active. If port `47827` is already occupied, ask or use `attach_existing=True` / `stop_starccm_session(kill_all=True)` rather than spawning a competing server.
- **Mesh refinement studies are strictly on-demand:** Never invoke `run_mesh_refinement_study` unless the user explicitly asks for a mesh refinement or GCI study.

## 3. Continuous Improvement
- Whenever a connector bug, macro compilation issue, or unexpected STAR-CCM+ behavior occurs during a live test session, append a concise entry under `## Open Issues (Needs Fixing)` in `ERROR_LOG.md`.
