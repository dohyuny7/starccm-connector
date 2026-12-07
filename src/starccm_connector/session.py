"""Live STAR-CCM+ 2506 session lifecycle manager (GUI & headless server, single-license safe)."""

from __future__ import annotations

import socket
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Literal

from starccm_connector.config import ConnectorConfig
from starccm_connector.macros import build_inspect_simulation_macro
from starccm_connector.models import SessionMode, SessionTarget
from starccm_connector.runner import StarRunner


def _is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@dataclass
class ActiveSession:
    pid: int | None
    ui_mode: Literal["gui", "headless"]
    host: str
    port: int
    np: int
    sim_path: str | None
    command: list[str]
    process: subprocess.Popen[str] | None = None

    def is_alive(self) -> bool:
        if self.process is None:
            # Mock session
            return True
        return self.process.poll() is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self.is_alive(),
            "pid": self.pid,
            "ui_mode": self.ui_mode,
            "host": self.host,
            "port": self.port,
            "np": self.np,
            "sim_path": self.sim_path,
            "command": self.command,
        }


class SessionManager:
    """Manages launching, tracking, and stopping a single local STAR-CCM+ 2506 GUI or headless server."""

    def __init__(self, config: ConnectorConfig, runner: StarRunner) -> None:
        self.config = config
        self.runner = runner
        self._active: ActiveSession | None = None

    @property
    def active_session(self) -> ActiveSession | None:
        if self._active and not self._active.is_alive():
            self._active = None
        return self._active

    def build_launch_command(
        self,
        ui_mode: Literal["gui", "headless"] = "gui",
        np: int | None = None,
        port: int | None = None,
        sim_path: str | None = None,
        new_sim: bool = True,
        extra_flags: list[str] | None = None,
    ) -> list[str]:
        exe = self.config.starccm_executable
        if self.config.backend == "mock":
            exe_str = "mock-starccm+"
        else:
            if not exe or not exe.exists():
                raise FileNotFoundError(
                    "STAR-CCM+ executable not found. Set STARCCM_INSTALL_ROOT or use backend='mock'."
                )
            exe_str = str(exe)

        resolved_np = np or self.config.default_np
        resolved_port = port or self.config.default_port
        flags = [*self.config.extra_launch_flags, *(extra_flags or [])]

        cmd = [exe_str]
        if ui_mode == "headless":
            cmd.append("-server")
        cmd.extend(["-np", str(resolved_np), "-port", str(resolved_port)])
        cmd.extend(flags)

        if sim_path:
            cmd.append(str(sim_path))
        elif new_sim:
            cmd.append("-new")

        return cmd

    def launch(
        self,
        ui_mode: Literal["gui", "headless"] = "gui",
        np: int | None = None,
        port: int | None = None,
        sim_path: str | None = None,
        new_sim: bool = True,
        extra_flags: list[str] | None = None,
        wait_ready_seconds: int = 30,
    ) -> dict[str, Any]:
        """Launch a STAR-CCM+ 2506 GUI or headless server session (single-license guarded)."""
        if self.active_session is not None:
            return {
                "launched": False,
                "error": (
                    f"A STAR-CCM+ session is already active (PID={self.active_session.pid}, "
                    f"port={self.active_session.port}). Stop it first to avoid license contention."
                ),
                "session": self.active_session.to_dict(),
            }

        resolved_np = np or self.config.default_np
        resolved_port = port or self.config.default_port
        cmd = self.build_launch_command(
            ui_mode=ui_mode,
            np=resolved_np,
            port=resolved_port,
            sim_path=sim_path,
            new_sim=new_sim,
            extra_flags=extra_flags,
        )

        if self.config.backend == "mock":
            self._active = ActiveSession(
                pid=99999,
                ui_mode=ui_mode,
                host=self.config.default_host,
                port=resolved_port,
                np=resolved_np,
                sim_path=sim_path,
                command=cmd,
                process=None,
            )
            return {
                "launched": True,
                "ready": True,
                "session": self._active.to_dict(),
            }

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._active = ActiveSession(
            pid=proc.pid,
            ui_mode=ui_mode,
            host=self.config.default_host,
            port=resolved_port,
            np=resolved_np,
            sim_path=sim_path,
            command=cmd,
            process=proc,
        )

        # Poll until server port opens or process exits
        deadline = time.monotonic() + wait_ready_seconds
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if _is_port_open(self.config.default_host, resolved_port):
                ready = True
                break
            time.sleep(0.5)

        return {
            "launched": proc.poll() is None,
            "ready": ready,
            "session": self._active.to_dict(),
        }

    def stop(self) -> dict[str, Any]:
        """Stop the tracked STAR-CCM+ session."""
        if not self._active:
            return {"stopped": False, "message": "No active STAR-CCM+ session tracked."}

        session_info = self._active.to_dict()
        if self._active.process is not None and self._active.process.poll() is None:
            self._active.process.terminate()
            try:
                self._active.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._active.process.kill()

        self._active = None
        return {"stopped": True, "previous_session": session_info}

    def get_status(self) -> dict[str, Any]:
        if not self.active_session:
            return {"active": False, "session": None}
        return {"active": True, "session": self.active_session.to_dict()}

    def inspect_simulation_tree(self, target: SessionTarget) -> dict[str, Any]:
        """Inspect all regions, boundaries, parts, physics continua, mesh operations, and reports."""
        macros_dir = self.config.sandbox_dir / "macros"
        macros_dir.mkdir(parents=True, exist_ok=True)
        macro_path = macros_dir / "InspectSimulationMacro.java"
        macro_path.write_text(build_inspect_simulation_macro(), encoding="utf-8")

        res = self.runner.run_macro(macro_path=macro_path, target=target, mock_hint="inspect_tree")
        return {
            "success": res.success,
            "duration_seconds": res.duration_seconds,
            "tree": res.payload,
            "stderr": res.stderr if not res.success else "",
        }

    def default_target(
        self,
        mode: Literal["live", "batch"] | None = None,
        sim_path: str | None = None,
        host: str | None = None,
        port: int | None = None,
        np: int | None = None,
    ) -> SessionTarget:
        """Resolve a SessionTarget, automatically preferring the active live session if one is running."""
        if mode is None:
            if self.active_session is not None:
                return SessionTarget(
                    mode=SessionMode.LIVE,
                    sim_path=sim_path or self.active_session.sim_path,
                    host=host or self.active_session.host,
                    port=port or self.active_session.port,
                    np=np or self.active_session.np,
                )
            return SessionTarget(
                mode=SessionMode.BATCH,
                sim_path=sim_path,
                host=host or self.config.default_host,
                port=port or self.config.default_port,
                np=np or self.config.default_np,
            )
        return SessionTarget(
            mode=SessionMode(mode),
            sim_path=sim_path,
            host=host or self.config.default_host,
            port=port or self.config.default_port,
            np=np or self.config.default_np,
        )
