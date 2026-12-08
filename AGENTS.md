# STAR-CCM+ Connector — Agent Operational & Efficiency Rules

## 1. Hands-Free Credit & Model Efficiency
- **Prefer curated MCP tools first:** Always use the built-in `starccm` MCP tools (`launch_starccm_session`, `import_cad_geometry`, `build_fluid_domain`, `calculate_yplus_prism`, `configure_mesh_pipeline`, `inspect_surface_defects`, `inspect_mesh_quality`, `auto_repair_surface_mesh`, `configure_physics_continuum`, `set_boundary_condition`, `create_report_and_monitor`, `tune_solver_settings`, `run_and_monitor_solver`, `configure_scene`) instead of writing raw Java macros.
- **Delegate mechanical research/log tasks to lighter subagents:** When a task requires multi-page local documentation research (`search_starccm_user_guide` / `search_starccm_api` / `get_starccm_class_doc`) or combing through long solver/connector logs, delegate that lookup to a `flash` or `flash_lite` subagent (`invoke_subagent(..., Model="flash")`) and return only the concise actionable answer (exact class/method signatures or root cause) to keep the main context small.
- **Keep tool outputs compact:** Pass tight `limit` (5–10), `max_chars` (4000–6000), and `tail_lines` (40–80) when calling doc or log tools.
- **Compile before executing custom Java:** Whenever `run_java_macro` is required, keep `verify_compile=True` (default) so `javac` catches v2506 API errors locally before touching STAR-CCM+.

## 2. STAR-CCM+ Operational Safety Rules
- **Full shutdown verification:** Whenever the user asks to shut off/down STAR-CCM+, call `stop_starccm_session(kill_all=True)` and verify `verified_clean == True` and `remaining_processes == []`. Never leave orphaned `starccm+.exe`, `star-ccm+.exe`, `mpiexec.exe`, `smpd.exe`, or GUI windows running.
- **Never mutate original `.sim` files directly:** Use `import_sim_to_sandbox` and checkpointing (`create_sim_checkpoint` / `restore_sim_checkpoint`) before risky mesh or solver changes.
- **Single-license sequential discipline:** Never spawn a second STAR-CCM+ server while one is already active. If port `47827` is already occupied, ask or use `attach_existing=True` / `stop_starccm_session(kill_all=True)` rather than spawning a competing server.
- **Mesh refinement studies are strictly on-demand:** Never invoke `run_mesh_refinement_study` unless the user explicitly asks for a mesh refinement or GCI study.

## 3. Continuous Improvement
- Whenever a connector bug, macro compilation issue, or unexpected STAR-CCM+ behavior occurs during a live test session, append a concise entry under `## Open Issues (Needs Fixing)` in `ERROR_LOG.md`.
