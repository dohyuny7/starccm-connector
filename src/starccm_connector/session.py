"""Live STAR-CCM+ 2506 session lifecycle manager (server + optional GUI attach, file-logged)."""

from __future__ import annotations

import os
import socket
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from starccm_connector.config import ConnectorConfig
from starccm_connector.logging_utils import get_connector_logger
from starccm_connector.macros import build_inspect_simulation_macro
from starccm_connector.models import SessionMode, SessionTarget
from starccm_connector.runner import StarRunner

STARCCM_IMAGE_NAMES: tuple[str, ...] = (
    "starccm+.exe",
    "star-ccm+.exe",
    "starccmw.exe",
    "starview+.exe",
    "mpiexec.exe",
    "smpd.exe",
)


def _kill_pid_tree(pid: int) -> None:
    """Terminate a process and its entire child tree (critical on Windows for .bat -> GUI/MPI trees)."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    else:
        subprocess.run(["kill", "-9", str(pid)], capture_output=True, text=True, timeout=10, check=False)


def _kill_image_names(image_names: tuple[str, ...] = STARCCM_IMAGE_NAMES) -> list[str]:
    """Force-terminate all processes matching STAR-CCM+ executable image names on Windows."""
    killed: list[str] = []
    if os.name != "nt":
        return killed
    for img in image_names:
        proc = subprocess.run(
            ["taskkill", "/F", "/T", "/IM", img],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            killed.append(img)
    return killed


def list_running_starccm_processes() -> list[dict[str, str]]:
    """Query the OS process table for any running STAR-CCM+ or MPI helper processes."""
    if os.name != "nt":
        return []
    found: list[dict[str, str]] = []
    for img in STARCCM_IMAGE_NAMES:
        proc = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {img}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("INFO:"):
                continue
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == img.lower():
                found.append({"image": parts[0], "pid": parts[1]})
    return found


def _is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _find_next_free_port(host: str, start_port: int, max_scan: int = 50) -> int | None:
    for p in range(start_port + 1, start_port + 1 + max_scan):
        if not _is_port_open(host, p, timeout=0.2):
            return p
    return None


@dataclass
class ActiveSession:
    pid: int | None
    gui_pid: int | None
    ui_mode: Literal["gui", "headless"]
    host: str
    port: int
    np: int
    sim_path: str | None
    server_command: list[str]
    gui_command: list[str] | None = None
    server_log_path: str | None = None
    gui_log_path: str | None = None
    server_process: subprocess.Popen[str] | None = None
    gui_process: subprocess.Popen[str] | None = None

    def is_alive(self) -> bool:
        if self.server_process is None:
            return True  # Mock session
        return self.server_process.poll() is None

    def to_dict(self, verbose: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "active": self.is_alive(),
            "pid": self.pid,
            "gui_pid": self.gui_pid,
            "ui_mode": self.ui_mode,
            "host": self.host,
            "port": self.port,
            "np": self.np,
            "sim_path": self.sim_path,
            "server_log_path": self.server_log_path,
            "gui_log_path": self.gui_log_path,
        }
        if verbose:
            data["server_command"] = self.server_command
            data["gui_command"] = self.gui_command
        return data


class SessionManager:
    """Manages launching, tracking, and stopping a local STAR-CCM+ 2506 server + optional GUI client."""

    def __init__(self, config: ConnectorConfig, runner: StarRunner) -> None:
        self.config = config
        self.runner = runner
        self.logger = get_connector_logger(config.sandbox_dir)
        self._active: ActiveSession | None = None

    @property
    def active_session(self) -> ActiveSession | None:
        if self._active and not self._active.is_alive():
            self._active = None
        return self._active

    def _exe_str(self) -> str:
        if self.config.backend == "mock":
            return "mock-starccm+"
        exe = self.config.starccm_executable
        if not exe or not exe.exists():
            raise FileNotFoundError(
                "STAR-CCM+ executable not found. Set STARCCM_INSTALL_ROOT or use backend='mock'."
            )
        return str(exe)

    def build_server_command(
        self,
        np: int | None = None,
        port: int | None = None,
        sim_path: str | None = None,
        new_sim: bool = True,
        extra_flags: list[str] | None = None,
    ) -> list[str]:
        """Build the STAR-CCM+ -server launch command so it explicitly listens on -port."""
        resolved_np = np or self.config.default_np
        resolved_port = port or self.config.default_port
        flags = [*self.config.extra_launch_flags, *(extra_flags or [])]

        cmd = [
            self._exe_str(),
            "-server",
            "-np",
            str(resolved_np),
            "-port",
            str(resolved_port),
            *flags,
        ]
        if sim_path:
            cmd.append(str(sim_path))
        elif new_sim:
            cmd.append("-new")
        return cmd

    def build_gui_attach_command(self, host: str, port: int) -> list[str]:
        """Build the STAR-CCM+ GUI client command that joins the running local server."""
        return [
            self._exe_str(),
            "-host",
            f"{host}:{port}",
        ]

    def launch(
        self,
        ui_mode: Literal["gui", "headless"] | None = None,
        np: int | None = None,
        port: int | None = None,
        sim_path: str | None = None,
        new_sim: bool = True,
        extra_flags: list[str] | None = None,
        wait_ready_seconds: int = 45,
        auto_select_free_port: bool = False,
        attach_existing: bool = False,
    ) -> dict[str, Any]:
        """Launch a STAR-CCM+ 2506 server on -port and (when ui_mode='gui') attach the GUI client."""
        resolved_ui_mode: Literal["gui", "headless"] = (
            ui_mode if ui_mode is not None else ("headless" if attach_existing else "gui")
        )
        ui_mode = resolved_ui_mode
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
        host = self.config.default_host

        # Port-collision guard (real backend): prevent spawning a duplicate competing server
        if self.config.backend != "mock" and _is_port_open(host, resolved_port):
            self.logger.warning(
                "Port %s:%s is already occupied by an existing server/process.",
                host,
                resolved_port,
            )
            if attach_existing:
                gui_cmd = self.build_gui_attach_command(host, resolved_port) if ui_mode == "gui" else None
                gui_proc: subprocess.Popen[str] | None = None
                gui_log_path: Path | None = None
                if ui_mode == "gui" and gui_cmd:
                    logs_dir = self.config.sandbox_dir / "logs"
                    logs_dir.mkdir(parents=True, exist_ok=True)
                    ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
                    gui_log_path = logs_dir / f"starccm_gui_{ts}.log"
                    gui_log_fh = gui_log_path.open("w", encoding="utf-8", buffering=1)
                    gui_proc = subprocess.Popen(gui_cmd, stdout=gui_log_fh, stderr=subprocess.STDOUT, text=True)
                self._active = ActiveSession(
                    pid=None,
                    gui_pid=gui_proc.pid if gui_proc else None,
                    ui_mode=ui_mode,
                    host=host,
                    port=resolved_port,
                    np=resolved_np,
                    sim_path=sim_path,
                    server_command=["<attached-existing-server>"],
                    gui_command=gui_cmd,
                    gui_log_path=str(gui_log_path) if gui_log_path else None,
                    server_process=None,
                    gui_process=gui_proc,
                )
                return {
                    "launched": True,
                    "attached_existing": True,
                    "ready": True,
                    "session": self._active.to_dict(),
                }

            if auto_select_free_port:
                next_port = _find_next_free_port(host, resolved_port)
                if next_port is None:
                    return {
                        "launched": False,
                        "port_in_use": True,
                        "error": f"Port {resolved_port} and the next 50 ports are all in use.",
                    }
                self.logger.info("Auto-selected free port %s (requested %s was busy).", next_port, resolved_port)
                resolved_port = next_port
            else:
                return {
                    "launched": False,
                    "port_in_use": True,
                    "error": (
                        f"Port {host}:{resolved_port} is already in use (likely an orphaned STAR-CCM+ server). "
                        "Refusing to spawn a duplicate server that would cause CPU/license contention. "
                        "Close the existing STAR-CCM+ process, pass attach_existing=True to connect to it, "
                        "or pass auto_select_free_port=True."
                    ),
                }

        server_cmd = self.build_server_command(
            np=resolved_np,
            port=resolved_port,
            sim_path=sim_path,
            new_sim=new_sim,
            extra_flags=extra_flags,
        )
        gui_cmd = self.build_gui_attach_command(host, resolved_port) if ui_mode == "gui" else None

        if self.config.backend == "mock":
            self._active = ActiveSession(
                pid=99999,
                gui_pid=99998 if ui_mode == "gui" else None,
                ui_mode=ui_mode,
                host=host,
                port=resolved_port,
                np=resolved_np,
                sim_path=sim_path,
                server_command=server_cmd,
                gui_command=gui_cmd,
            )
            self.logger.info("Mock session launched: ui_mode=%s np=%s port=%s", ui_mode, resolved_np, resolved_port)
            return {"launched": True, "ready": True, "startup_seconds": 0.0, "session": self._active.to_dict()}

        logs_dir = self.config.sandbox_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        server_log_path = logs_dir / f"starccm_server_{ts}.log"
        gui_log_path = logs_dir / f"starccm_gui_{ts}.log" if ui_mode == "gui" else None

        t0 = time.monotonic()
        self.logger.info("Starting STAR-CCM+ server: %s (log=%s)", server_cmd, server_log_path)

        # Redirect to file instead of subprocess.PIPE to prevent Windows 4KB pipe deadlocks
        server_log_fh = server_log_path.open("w", encoding="utf-8", buffering=1)
        server_proc = subprocess.Popen(
            server_cmd,
            stdout=server_log_fh,
            stderr=subprocess.STDOUT,
            text=True,
        )

        # Poll until server port opens or server process exits
        deadline = time.monotonic() + wait_ready_seconds
        ready = False
        while time.monotonic() < deadline:
            if server_proc.poll() is not None:
                break
            if _is_port_open(host, resolved_port):
                ready = True
                break
            time.sleep(0.5)

        elapsed_server = round(time.monotonic() - t0, 2)
        self.logger.info(
            "Server poll finished in %.2fs (ready=%s, exit_code=%s)",
            elapsed_server,
            ready,
            server_proc.poll(),
        )

        gui_proc: subprocess.Popen[str] | None = None
        if ui_mode == "gui" and ready and gui_cmd and gui_log_path:
            self.logger.info("Attaching STAR-CCM+ GUI client: %s (log=%s)", gui_cmd, gui_log_path)
            gui_log_fh = gui_log_path.open("w", encoding="utf-8", buffering=1)
            gui_proc = subprocess.Popen(
                gui_cmd,
                stdout=gui_log_fh,
                stderr=subprocess.STDOUT,
                text=True,
            )

        self._active = ActiveSession(
            pid=server_proc.pid,
            gui_pid=gui_proc.pid if gui_proc else None,
            ui_mode=ui_mode,
            host=host,
            port=resolved_port,
            np=resolved_np,
            sim_path=sim_path,
            server_command=server_cmd,
            gui_command=gui_cmd,
            server_log_path=str(server_log_path),
            gui_log_path=str(gui_log_path) if gui_log_path else None,
            server_process=server_proc,
            gui_process=gui_proc,
        )

        # Include tail of server log if startup failed or timed out
        server_log_tail = ""
        if not ready and server_log_path.exists():
            lines = server_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            server_log_tail = "\n".join(lines[-30:])

        return {
            "launched": server_proc.poll() is None,
            "ready": ready,
            "startup_seconds": elapsed_server,
            "server_log_tail": server_log_tail,
            "session": self._active.to_dict(),
        }

    def stop(self, kill_all: bool = True) -> dict[str, Any]:
        """Stop tracked STAR-CCM+ process trees and (by default) sweep all orphaned STAR-CCM+ instances."""
        session_info = self._active.to_dict() if self._active else None
        killed_pids: list[int] = []
        killed_images: list[str] = []

        if self.config.backend == "mock":
            self._active = None
            return {
                "stopped": True,
                "kill_all": kill_all,
                "killed_pids": killed_pids,
                "killed_images": killed_images,
                "remaining_processes": [],
                "verified_clean": True,
                "previous_session": session_info,
            }

        if self._active:
            for pid in (self._active.gui_pid, self._active.pid):
                if pid is not None:
                    _kill_pid_tree(pid)
                    killed_pids.append(pid)
            self._active = None

        if kill_all:
            killed_images = _kill_image_names()

        # Brief pause for OS process table to settle, then verify zero STAR-CCM+ processes remain
        time.sleep(0.5)
        remaining = list_running_starccm_processes()
        verified_clean = len(remaining) == 0

        self.logger.info(
            "Stop STAR-CCM+ completed: kill_all=%s killed_pids=%s killed_images=%s remaining=%d",
            kill_all,
            killed_pids,
            killed_images,
            len(remaining),
        )
        return {
            "stopped": verified_clean,
            "kill_all": kill_all,
            "killed_pids": killed_pids,
            "killed_images": killed_images,
            "remaining_processes": remaining,
            "verified_clean": verified_clean,
            "previous_session": session_info,
        }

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
