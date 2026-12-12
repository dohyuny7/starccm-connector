# STAR-CCM+ Connector Error Log

Running log of mistakes, connector bugs, issues that still need fixing, and fixes applied.

---

## Operational Rules

- **Shutting down STAR-CCM+:** Whenever asked to shut off/down STAR-CCM+, quit **all** running STAR-CCM+ instances (all `starccm+.exe`, `star-ccm+.exe`, and their associated `mpiexec.exe` / `smpd.exe` / GUI process trees) and verify no STAR-CCM+ processes remain.

---

## Open Issues (Needs Fixing)

_(None currently open.)_

---

## Fixed Issues

### 24. `set_parameter` reported success for definitions STAR-CCM+ cannot compile (e.g. unit suffixes)
- **Date:** 2026-12-11 (found during a live 2D cylinder benchmark run)
- **Symptom:** `set_parameter("Base_Size", "2.0 m")` returned success, but the server logged `Unable to compile expression "2.0 m"`, and every dependent expression (`${Base_Size}` on the mesh BaseSize) then failed with `Cannot evaluate expression`, so meshing broke later with no obvious cause.
- **Cause:** STAR-CCM+ expression definitions are unitless; `setDefinition` never throws on a bad expression (only `evaluate()` / `getSIValue()` do), and the macro only echoed `getDefinition()`.
- **Fix:** `split_definition_units` in `pipeline_macros.py` turns `'40 mm'` into value + units, applied with `setDefinitionAndUnits` (unknown units → error). The macro then calls `evaluate()`; on failure it restores the previous definition and units and returns `error`, and `PipelineService.set_parameter` sets `success=false`. Payload now includes `units` and `si_value`. A bare number is taken in the parameter's current units. Verified live on v2506: `'40 mm'` → 0.04 m, `'-5 mm'` → -0.005 m, unknown units and `${Nope} * 2` rejected with the old value kept.

### 20 & 21. `GroupsManager.groupObjects(...)` copies/duplicates `<name> 2` folders
- **Date:** 2026-12-11
- **Fix:** Added explicit `GroupsManager.groupObjects` collect+remove+recreate rule to `STARCCM_MCP_INSTRUCTIONS` in `server.py`.

### 22. Missing curated HPC-prep tools (`set_parameter`, `clear_mesh_and_solution`)
- **Date:** 2026-12-11
- **Fix:** Added `set_parameter(name, definition, save_after)` and `clear_mesh_and_solution(save_after)` in `pipeline_macros.py`, `pipeline.py`, and `server.py` (compiled against real v2506 `javac`). Deferred lower-frequency diff/transform tools to avoid MCP tool-schema bloat.

### 23. Long `run_java_macro` calls hit 3-min MCP timeout & verbose boilerplate / v2506 API friction
- **Date:** 2026-12-11
- **Fix:** Added `async_run=True` + `get_macro_job_status(job_id)` and `_compact_exec_result` (strips STAR-CCM+ banner and empty `stderr`/`exported_images`/`command` unless `debug=True`) to `run_java_macro` in `server.py`, plus v2506 API gotchas (`GlobalParameterManager`, `GeometryPart`, `MonitorIterationStoppingCriterion`) in `STARCCM_MCP_INSTRUCTIONS`.

### 19. `run_and_monitor_solver` fails to compile due to class/filename mismatch (`RunSolverChunkMacro` in `RunSolverChunk_1.java`)
- **Date:** 2026-12-09
- **Fix:** Passed `class_name=f"RunSolverChunk_{chunk_idx}"` to `build_run_solver_chunk_macro` in `solver.py` so the public Java class name matches `RunSolverChunk_{chunk_idx}.java`.

### 17. Missing curated mesh-debugging inspection tools & configurable macro timeout
- **Date:** 2026-12-08
- **Fix:** Added `inspect_mesh_pipeline` (Geometry/Mesh Operations + Custom Controls + empty-binding audit for controls/boundaries/reports) and `find_surfaces_in_bbox` (maps defect bboxes to overlapping `PartSurface`s + their Custom Mesh Controls) in `pipeline_macros.py`, `pipeline.py`, and `server.py` (compiled against real v2506 `javac`); documented `timeout_seconds` on `run_java_macro` in `STARCCM_MCP_INSTRUCTIONS` and `AGENTS.md`.

### 18. Under-delegation to `flash` subagents & fragmented inspection macros during debugging
- **Date:** 2026-12-08
- **Fix:** Updated `AGENTS.md` and `STARCCM_MCP_INSTRUCTIONS` to enforce curated inspection tools first, batching read-only Java inspections into a single macro when no curated tool exists, and proactive `flash` subagent delegation for 3+ doc/API lookups and iterative mesh-repair phases.

### 13. `configure_scene` returns empty `exported_images` on Windows due to unescaped backslashes in JSON payload
- **Date:** 2026-12-08
- **Fix:** Normalized `export_png_path` with `.as_posix()` in `build_configure_scene_macro` (`pipeline_macros.py`) so both `printAndWait` and the JSON payload use forward slashes on Windows.

### 14. `launch_starccm_session(attach_existing=True)` spawns a duplicate GUI window by default
- **Date:** 2026-12-08
- **Fix:** Changed `ui_mode` default in `SessionManager.launch` (`session.py`) and `launch_starccm_session` (`server.py`) to `None`, resolving to `"headless"` when `attach_existing=True` and `"gui"` otherwise.

### 15. `mesh_rules.py` returns `"unknown"` for `"An error occurred while attempting to orient the surface"`
- **Date:** 2026-12-08
- **Fix:** Broadened `self_intersection` pattern to `r"self-intersect"` and added `r"attempting to orient the surface"` (plus `fix_subtract_coplanar`) to `sidedness_orientation` in `mesh_rules.py`.

### 16. Missing standardized post-debug report skill in the connector
- **Date:** 2026-12-08
- **Fix:** Added workspace skill `.agents/skills/post-debug-report/SKILL.md` defining the 8-section post-debug report format.

### 11. `build_fluid_domain` fails after `SubtractPartsOperation` looking up `Subtract_<domain_name>`
- **Date:** 2026-12-07
- **Root cause:** `SubtractPartsOperation` creates a `MeshOperationPart` named `Subtract` by default (not `Subtract_<domain_name>`), so `getPart("Subtract_Fluid_Domain")` throws `Named object "Subtract_Fluid_Domain" does not exist in manager`.
- **Fix:** Guarded `partMgr.getPart(...)` in `build_fluid_domain_macro` (`pipeline_macros.py`) with `partMgr.has("Subtract_" + domain_name)` and fallback to `partMgr.has("Subtract")`.

### 12. `configure_mesh_pipeline(dimension="2d", mesher="polyhedral")` segfaults STAR-CCM+ server
- **Date:** 2026-12-07
- **Root cause:** Generated `ConfigureMeshPipelineMacro.java` passed `"star.dualmesher.DualAutoMesher2d"` to `createAutoMeshOperation2d`, triggering a `SIGSEGV` in `AutoMesherRegistry::newAutoMesher`.
- **Fix:** Updated 2D mesher class IDs in `build_configure_mesh_macro` (`pipeline_macros.py`) and `STARCCM_MCP_INSTRUCTIONS` (`server.py`) to `"star.twodmesher.DualAutoMesher2d"` and `"star.twodmesher.TrimmerAutoMesher2d"`.

### 4. Client/batch commands use `-host localhost -port 47827` instead of `-host localhost:47827`
- **Date:** 2026-12-07
- **Root cause:** `-port` is only valid for `-server`; STAR-CCM+ clients must connect via `-host <host>:<port>`.
- **Fix:** Updated `SessionManager.build_gui_attach_command` (`session.py`) and `RealStarRunner.build_command` (`runner.py`) to pass `["-host", f"{host}:{port}"]`.

### 5. High token overhead from unfiltered solver stdout in `run_java_macro` / `run_and_monitor_solver`
- **Date:** 2026-12-07
- **Fix:** Added `summarize_solver_stdout` in `runner.py` to keep only first 5 + last 10 iteration lines and key warnings/errors (capped at 3500 chars) while saving full raw stdout/stderr to `.starccm_sandbox/logs/macro_*.log`.

### 6. Curated MCP tools lack native 2D workflow support (`dimension="2d"`)
- **Date:** 2026-12-07
- **Fix:** Added `dimension="2d" | "3d"` support to `build_fluid_domain` (`PrepareFor2dOperation`), `configure_mesh_pipeline` (`AutoMeshOperation2d` + `DualAutoMesher2d`/`TrimmerAutoMesher2d`), and `configure_physics_continuum` (`TwoDimensionalModel`), verified with real STAR-CCM+ 2506 `javac`.

### 7. Missing compact STAR-CCM+ 2506 API cheat sheet in MCP instructions
- **Date:** 2026-12-07
- **Fix:** Added `STARCCM_MCP_INSTRUCTIONS` to `MCPServer("starccm-connector", instructions=...)` in `server.py` covering `-host host:port`, 2D workflow flags, `CoupledFlowModel`, and recurring v2506 API quirks; also fixed `createScene` to call `setPresentationName`.

### 8. Verbose/redundant JSON payloads in session and tool responses
- **Date:** 2026-12-07
- **Fix:** `ActiveSession.to_dict(verbose=False)` now omits `server_command` and `gui_command` arrays by default.

### 9. Noisy Javadoc search results (`ui`/`actions` classes and `@Deprecated` methods)
- **Date:** 2026-12-07
- **Fix:** `JavadocIndex.search_api` now filters out `*.ui.*` and `*.actions.*` packages by default (`include_ui=False`, default `limit=12`), and `JavadocIndex.get_doc` filters `@Deprecated` methods by default (`include_deprecated=False`, default `max_chars=3500`).

### 10. Multi-turn round-trip overhead for standard setup/solve/extract workflows
- **Date:** 2026-12-07
- **Fix:** Added composite `run_and_extract` MCP tool (steps solver + returns compact JSON of `current_iteration`, `total_cells`, `reports`, `log_path` in one turn), recommended `flow_model="coupled"` for steady laminar/external wakes, and refined `AGENTS.md` subagent delegation thresholds + phase isolation.

### 1. `stop_starccm_session` left child STAR-CCM+ GUI and MPI server processes alive on Windows
- **Date:** 2026-12-07
- **Root cause:** `Popen.terminate()` only terminated the top-level `starccm+.bat` wrapper PIDs, leaving spawned `starccm+.exe`, `star-ccm+.exe`, `mpiexec.exe`, `smpd.exe`, and GUI child process trees running.
- **Fix:** Updated `SessionManager.stop(kill_all=True)` in `src/starccm_connector/session.py` to terminate full Windows process trees via `taskkill /F /T /PID <pid>` and sweep all STAR-CCM+/MPI executable images (`starccm+.exe`, `star-ccm+.exe`, `starccmw.exe`, `starview+.exe`, `mpiexec.exe`, `smpd.exe`) via `taskkill /F /T /IM`.

### 2. Incomplete shutdown on user request ("shut it down")
- **Date:** 2026-12-07
- **Root cause:** Shutdown did not verify at the OS process level that all STAR-CCM+ instances had exited, leaving older orphaned background servers running.
- **Fix:** `stop_starccm_session` now defaults to `kill_all=True`, queries the OS process table (`tasklist`) after termination, and returns `verified_clean` and `remaining_processes` so the agent confirms zero STAR-CCM+ processes remain.

### 3. `launch_starccm_session` reported `ready: true` in `0.03s` before server initialization completed
- **Date:** 2026-12-07
- **Root cause:** An orphaned STAR-CCM+ server was already listening on port `47827`, causing `_is_port_open` to immediately return `True` against the old server while the new server was still starting MPI ranks and checking licenses.
- **Fix:** Added a pre-launch port-collision guard in `SessionManager.launch()` (`src/starccm_connector/session.py`) that checks if `port` is already occupied before spawning — refusing to spawn a duplicate competing server by default, or supporting explicit `attach_existing=True` / `auto_select_free_port=True`.
