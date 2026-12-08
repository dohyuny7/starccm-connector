# STAR-CCM+ Connector Error Log

Running log of mistakes, connector bugs, issues that still need fixing, and fixes applied.

---

## Operational Rules

- **Shutting down STAR-CCM+:** Whenever asked to shut off/down STAR-CCM+, quit **all** running STAR-CCM+ instances (all `starccm+.exe`, `star-ccm+.exe`, and their associated `mpiexec.exe` / `smpd.exe` / GUI process trees) and verify no STAR-CCM+ processes remain.

---

## Open Issues (Needs Fixing)

*(None currently — add new issues discovered during live test sessions here.)*

---

## Fixed Issues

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
