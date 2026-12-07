"""Pre-flight javac compiler for STAR-CCM+ 2506 Java macros."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

from starccm_connector.config import ConnectorConfig
from starccm_connector.models import CompileResult

CLASS_NAME_RE = re.compile(r"\bpublic\s+class\s+([A-Za-z_][A-Za-z0-9_]*)\b")


def extract_public_class_name(java_source: str, fallback: str = "StarMacroCheck") -> str:
    match = CLASS_NAME_RE.search(java_source)
    return match.group(1) if match else fallback


class MacroCompiler:
    """Compiles STAR-CCM+ Java macros against the local installation's JARs using bundled javac."""

    def __init__(self, config: ConnectorConfig) -> None:
        self.config = config

    @property
    def available(self) -> bool:
        return bool(
            self.config.javac_executable
            and self.config.javac_executable.exists()
            and self.config.java_classpath_dirs
        )

    def build_classpath(self) -> str:
        sep = ";" if os.name == "nt" else ":"
        entries = [str(d / "*") for d in self.config.java_classpath_dirs]
        return sep.join(entries)

    def compile_source(self, java_source: str, class_name: str | None = None) -> CompileResult:
        """Write java_source to a temp directory and compile it with STAR-CCM+ 2506 JARs."""
        resolved_class = class_name or extract_public_class_name(java_source)

        if not self.available or not self.config.javac_executable:
            return CompileResult(
                success=False,
                class_name=resolved_class,
                javac_path=None,
                errors=[
                    ("STAR-CCM+ bundled javac or platform JARs not found. "
                    "Verify STARCCM_INSTALL_ROOT points to your STAR-CCM+ 2506 installation.")
                ],
            )

        classpath = self.build_classpath()
        with tempfile.TemporaryDirectory(prefix="starccm_javac_") as tmp:
            tmp_dir = Path(tmp)
            src_file = tmp_dir / f"{resolved_class}.java"
            out_dir = tmp_dir / "classes"
            out_dir.mkdir(parents=True, exist_ok=True)
            src_file.write_text(java_source, encoding="utf-8")

            cmd = [
                str(self.config.javac_executable),
                "-proc:none",
                "-cp",
                classpath,
                "-d",
                str(out_dir),
                str(src_file),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()

            errors: list[str] = []
            warnings: list[str] = []
            for line in combined.splitlines():
                lower = line.lower()
                if "error:" in lower:
                    errors.append(line.strip())
                elif "warning:" in lower:
                    warnings.append(line.strip())

            return CompileResult(
                success=proc.returncode == 0,
                class_name=resolved_class,
                javac_path=str(self.config.javac_executable),
                errors=errors,
                warnings=warnings,
                raw_output=combined,
            )
