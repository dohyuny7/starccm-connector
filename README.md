# starccm-connector

An **MCP (Model Context Protocol) server** that connects AI coding agents (Antigravity, Claude Code, Cursor, etc.) to **Simcenter STAR-CCM+ 2506 (20.04.007)** for autonomous CFD debugging, surface/mesh diagnostics, iterative repair, and workflow automation.

## Key Capabilities
- **Dual Execution Modes (Single-License Sequential):** Attach to a live local STAR-CCM+ GUI session (`-host`/`-port`) or run headless `-batch` jobs with a built-in single-session lock.
- **Sandbox Checkpointing & Guardrails:** Automatically copies `.sim` files into a managed sandbox before mutations, snapshots before risky operations, supports instant rollback, and enforces wall-time, iteration, and cell-count budgets.
- **Hybrid Tooling:** Curated high-level CFD tools (surface defect inspection, mesh quality & wall $y^+$ checks, iterative surface repair, PNG scene exports) **plus** a raw Java macro escape hatch grounded by local v2506 Javadoc search and `javac` pre-flight compilation against STAR-CCM+ 2506 JARs.
- **Visual Diagnostics:** Exports PNGs (highlighted pierced faces / bad cells, wall $y^+$ contours, residual plots) for multimodal AI inspection.
- **License-Free Mock Backend:** Full mock runner and `pytest` test suite that runs without an active STAR-CCM+ license.

## Quickstart

```powershell
uv sync --extra dev
uv run pytest
uv run starccm-connector
```
