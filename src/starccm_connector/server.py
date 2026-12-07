"""FastMCP server exposing Simcenter STAR-CCM+ 2506 tools to AI agents."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from starccm_connector.checkpoint import CheckpointManager
from starccm_connector.compiler import MacroCompiler, extract_public_class_name
from starccm_connector.config import ConnectorConfig
from starccm_connector.diagnostics import DiagnosticsService
from starccm_connector.javadoc import JavadocIndex
from starccm_connector.models import RepairStrategy, SessionMode, SessionTarget
from starccm_connector.runner import create_runner
from starccm_connector.userguide import UserGuideIndex


def build_server(config: ConnectorConfig | None = None) -> MCPServer:
    """Create and configure the STAR-CCM+ MCP server instance."""
    cfg = config or ConnectorConfig()
    runner = create_runner(cfg)
    checkpoints = CheckpointManager(cfg.sandbox_dir)
    javadoc = JavadocIndex(cfg.javadoc_dir)
    user_guide = UserGuideIndex(cfg.user_guide_dir)
    compiler = MacroCompiler(cfg)
    diagnostics = DiagnosticsService(cfg, runner, checkpoints, compiler)

    mcp = MCPServer("starccm-connector")

    def _make_target(
        mode: Literal["live", "batch"],
        sim_path: str | None,
        host: str | None,
        port: int | None,
        np: int | None,
    ) -> SessionTarget:
        return SessionTarget(
            mode=SessionMode(mode),
            sim_path=sim_path,
            host=host or cfg.default_host,
            port=port or cfg.default_port,
            np=np or cfg.default_np,
        )

    @mcp.tool()
    def get_connector_status() -> dict[str, Any]:
        """Return detected STAR-CCM+ 2506 installation paths, Javadoc/javac readiness, and resource budgets."""
        return {
            **cfg.summary(),
            "javadoc_available": javadoc.available,
            "user_guide_available": user_guide.available,
            "javac_available": compiler.available,
            "checkpoints_count": len(checkpoints.list_checkpoints()),
        }

    @mcp.tool()
    def search_starccm_api(
        query: str,
        kind: Literal["all", "class", "member"] = "all",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Search the local STAR-CCM+ 2506 Javadoc for Java classes or methods to avoid API hallucination."""
        return javadoc.search_api(query=query, kind=kind, limit=limit)

    @mcp.tool()
    def get_starccm_class_doc(
        class_or_path: str,
        method_filter: str | None = None,
        max_chars: int = 12000,
    ) -> dict[str, Any]:
        """Read class description and exact method signatures from the local STAR-CCM+ 2506 Javadoc."""
        return javadoc.get_doc(class_or_path=class_or_path, method_filter=method_filter, max_chars=max_chars)

    @mcp.tool()
    def search_starccm_user_guide(query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Search all 7,000+ pages of the local STAR-CCM+ 2506 HTML User Guide for GUI workflows, physics, meshing, and error troubleshooting."""
        return user_guide.search(query=query, limit=limit)

    @mcp.tool()
    def read_starccm_user_guide_page(page: str, max_chars: int = 12000) -> dict[str, Any]:
        """Read the full cleaned text, GUI instructions, and notes from a specific STAR-CCM+ 2506 User Guide HTML page."""
        return user_guide.read_page(page=page, max_chars=max_chars)

    @mcp.tool()
    def compile_java_macro(java_source: str, class_name: str | None = None) -> dict[str, Any]:
        """Pre-flight compile a STAR-CCM+ Java macro against local v2506 JARs using bundled JDK 21 javac."""
        return compiler.compile_source(java_source=java_source, class_name=class_name).model_dump()

    @mcp.tool()
    def import_sim_to_sandbox(source_sim_path: str, label: str = "initial") -> dict[str, Any]:
        """Copy an original .sim file into the managed sandbox and take an initial checkpoint."""
        working_sim, record = checkpoints.prepare_working_copy(source_sim_path, label=label)
        return {
            "working_sim_path": str(working_sim),
            "checkpoint": record.model_dump(),
        }

    @mcp.tool()
    def create_sim_checkpoint(working_sim_path: str, label: str, notes: str = "") -> dict[str, Any]:
        """Snapshot a working .sim file before risky mesh or solver modifications."""
        return checkpoints.create_checkpoint(working_sim_path, label=label, notes=notes).model_dump()

    @mcp.tool()
    def list_sim_checkpoints() -> list[dict[str, Any]]:
        """List all saved .sim checkpoints in chronological order."""
        return [r.model_dump() for r in checkpoints.list_checkpoints()]

    @mcp.tool()
    def restore_sim_checkpoint(checkpoint_id: str, target_sim_path: str) -> dict[str, Any]:
        """Roll back target_sim_path to a previously saved checkpoint."""
        return checkpoints.restore_checkpoint(checkpoint_id, target_sim_path).model_dump()

    @mcp.tool()
    def run_java_macro(
        java_source: str,
        mode: Literal["live", "batch"] = "batch",
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        verify_compile: bool = True,
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Compile-check (optional) and execute a Java macro on a live STAR-CCM+ GUI session or headless batch job."""
        class_name = extract_public_class_name(java_source, fallback="AgentCustomMacro")
        if verify_compile and compiler.available:
            comp = compiler.compile_source(java_source, class_name=class_name)
            if not comp.success:
                return {
                    "success": False,
                    "stage": "compile",
                    "compile_result": comp.model_dump(),
                }

        macros_dir = cfg.sandbox_dir / "macros"
        macros_dir.mkdir(parents=True, exist_ok=True)
        macro_file = macros_dir / f"{class_name}.java"
        macro_file.write_text(java_source, encoding="utf-8")

        target = _make_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        exec_res = runner.run_macro(macro_path=macro_file, target=target, timeout_seconds=timeout_seconds)
        return {
            "success": exec_res.success,
            "stage": "execute",
            "execution_result": exec_res.model_dump(),
        }

    @mcp.tool()
    def inspect_surface_defects(
        mode: Literal["live", "batch"] = "batch",
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        export_png: bool = True,
    ) -> dict[str, Any]:
        """Inspect geometry/surface mesh for pierced faces, free edges, and non-manifold edges, exporting scene PNGs."""
        target = _make_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return diagnostics.inspect_surface_defects(target=target, export_png=export_png)

    @mcp.tool()
    def inspect_mesh_quality(
        mode: Literal["live", "batch"] = "batch",
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        export_png: bool = True,
    ) -> dict[str, Any]:
        """Audit volume mesh quality (skewness, cell quality, volume change, face validity) and wall y+ per boundary."""
        target = _make_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        return diagnostics.inspect_mesh_quality(target=target, export_png=export_png).model_dump()

    @mcp.tool()
    def auto_repair_surface_mesh(
        mode: Literal["live", "batch"] = "batch",
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
        strategies: list[str] | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        """Autonomously try multiple surface/mesh repair strategies with automatic checkpointing and rollback."""
        target = _make_target(mode=mode, sim_path=sim_path, host=host, port=port, np=np)
        parsed_strategies = [RepairStrategy(s) for s in strategies] if strategies else None
        return diagnostics.run_repair_loop(
            target=target,
            strategies=parsed_strategies,
            max_attempts=max_attempts,
        )

    return mcp


def main() -> None:
    server = build_server()
    server.run()


if __name__ == "__main__":
    main()
