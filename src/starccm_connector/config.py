"""Configuration and auto-discovery for Simcenter STAR-CCM+ 2506 (20.04.007)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SIEMENS_ROOT = Path(r"C:\Program Files\Siemens")


def _discover_starccm_root() -> Path | None:
    """Locate a local Simcenter STAR-CCM+ installation on Windows."""
    env_override = os.environ.get("STARCCM_INSTALL_ROOT")
    if env_override:
        p = Path(env_override)
        if p.exists():
            return p

    if not DEFAULT_SIEMENS_ROOT.exists():
        return None

    # Prefer 20.04.007 (STAR-CCM+ 2506), otherwise pick newest version folder
    candidates: list[Path] = []
    for child in DEFAULT_SIEMENS_ROOT.iterdir():
        if not child.is_dir():
            continue
        star_dirs = list(child.glob("STAR-CCM+*"))
        if star_dirs:
            candidates.append(child)

    if not candidates:
        return None

    for c in candidates:
        if "20.04" in c.name:
            return c
    return max(candidates)


class ResourceBudgets(BaseSettings):
    """Hard guardrails for autonomous debugging and retry loops."""

    model_config = SettingsConfigDict(env_prefix="STARCCM_BUDGET_")

    max_wall_time_seconds: int = Field(
        default=600,
        ge=10,
        description="Maximum wall-clock time for a single STAR-CCM+ macro/batch run.",
    )
    max_iterations_per_run: int = Field(
        default=500,
        ge=1,
        description="Maximum solver iterations allowed per autonomous trial run.",
    )
    max_cell_count: int = Field(
        default=15_000_000,
        ge=1_000,
        description="Cell-count safety ceiling to prevent runaway volume meshes.",
    )
    max_repair_attempts: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum autonomous repair attempts before pausing for user review.",
    )


class ConnectorConfig(BaseSettings):
    """Top-level configuration for the STAR-CCM+ MCP connector."""

    model_config = SettingsConfigDict(env_prefix="STARCCM_")

    backend: Literal["real", "mock"] = Field(
        default="real",
        description="Execution backend: 'real' invokes STAR-CCM+ 2506; 'mock' runs license-free.",
    )
    install_root: Path | None = Field(
        default_factory=_discover_starccm_root,
        description="Siemens version root (e.g. C:\\Program Files\\Siemens\\20.04.007).",
    )
    sandbox_dir: Path = Field(
        default=Path.cwd() / ".starccm_sandbox",
        description="Directory for checkpointed .sim copies, macros, logs, and visual exports.",
    )
    default_host: str = Field(default="localhost", description="Default STAR-CCM+ server host.")
    default_port: int = Field(default=47827, description="Default STAR-CCM+ server port.")
    default_np: int = Field(default=4, ge=1, description="Default MPI processes for batch runs.")
    extra_launch_flags: list[str] = Field(
        default_factory=list,
        description="Additional STAR-CCM+ CLI flags (e.g. ['-power'] or ['-podkey', '...']).",
    )
    hpc_url: str = Field(
        default="https://bfr-vcn.tail1280df.ts.net",
        description="BFR Relay HPC portal base URL (STARCCM_HPC_URL).",
    )
    hpc_passphrase: str | None = Field(
        default=None,
        description="BFR Relay passphrase (STARCCM_HPC_PASSPHRASE). Never hardcode in git.",
    )
    budgets: ResourceBudgets = Field(default_factory=ResourceBudgets)

    @property
    def starccm_dir(self) -> Path | None:
        if not self.install_root:
            return None
        matches = list(self.install_root.glob("STAR-CCM+*"))
        return matches[0] if matches else None

    @property
    def starccm_executable(self) -> Path | None:
        if not self.starccm_dir:
            return None
        for name in ("starccm+.bat", "starccm+", "starccmw.bat"):
            candidate = self.starccm_dir / "star" / "bin" / name
            if candidate.exists():
                return candidate
        return None

    @property
    def javadoc_dir(self) -> Path | None:
        if not self.starccm_dir:
            return None
        candidate = self.starccm_dir / "doc" / "client" / "html"
        return candidate if candidate.exists() else None

    @property
    def user_guide_dir(self) -> Path | None:
        if not self.starccm_dir:
            return None
        candidate = self.starccm_dir / "doc" / "en" / "online" / "STARCCMP"
        return candidate if candidate.exists() else None

    @property
    def javac_executable(self) -> Path | None:
        if not self.install_root:
            return None
        jdk_root = self.install_root / "jdk" / "win64"
        if not jdk_root.exists():
            return None
        for jdk_dir in sorted(jdk_root.iterdir(), reverse=True):
            candidate = jdk_dir / "bin" / "javac.exe"
            if candidate.exists():
                return candidate
        return None

    @property
    def java_classpath_dirs(self) -> list[Path]:
        if not self.starccm_dir:
            return []
        platform = self.starccm_dir / "star" / "lib" / "java" / "platform"
        dirs = [
            platform / "modules",
            platform / "modules" / "ext",
            platform / "core",
            platform / "lib",
        ]
        return [d for d in dirs if d.exists()]

    def summary(self) -> dict[str, object]:
        return {
            "backend": self.backend,
            "install_root": str(self.install_root) if self.install_root else None,
            "starccm_executable": str(self.starccm_executable) if self.starccm_executable else None,
            "javac_executable": str(self.javac_executable) if self.javac_executable else None,
            "javadoc_dir": str(self.javadoc_dir) if self.javadoc_dir else None,
            "user_guide_dir": str(self.user_guide_dir) if self.user_guide_dir else None,
            "java_classpath_dir_count": len(self.java_classpath_dirs),
            "sandbox_dir": str(self.sandbox_dir),
            "budgets": self.budgets.model_dump(),
        }
