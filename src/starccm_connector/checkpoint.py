"""Sandbox checkpointing and rollback manager for .sim files."""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

from starccm_connector.models import CheckpointRecord


class CheckpointManager:
    """Manages isolated .sim working copies and snapshots so original files are never mutated."""

    def __init__(self, sandbox_dir: Path) -> None:
        self.sandbox_dir = Path(sandbox_dir)
        self.checkpoints_dir = self.sandbox_dir / "checkpoints"
        self.workspace_dir = self.sandbox_dir / "workspace"
        self.manifest_path = self.sandbox_dir / "checkpoints_manifest.json"
        self._ensure_dirs()

    def _ensure_dirs(self) -> None:
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

    def _load_manifest(self) -> list[CheckpointRecord]:
        if not self.manifest_path.exists():
            return []
        raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        return [CheckpointRecord.model_validate(item) for item in raw]

    def _save_manifest(self, records: list[CheckpointRecord]) -> None:
        self._ensure_dirs()
        data = [r.model_dump() for r in records]
        self.manifest_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def prepare_working_copy(self, source_sim: str | Path, label: str = "initial") -> tuple[Path, CheckpointRecord]:
        """Copy an original .sim file into the sandbox workspace and take an initial checkpoint."""
        src = Path(source_sim).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Source .sim file not found: {src}")

        working_sim = self.workspace_dir / src.name
        shutil.copy2(src, working_sim)
        record = self.create_checkpoint(
            working_sim=working_sim,
            label=label,
            source_sim=str(src),
            notes="Initial sandbox import from original .sim",
        )
        return working_sim, record

    def create_checkpoint(
        self,
        working_sim: str | Path,
        label: str,
        source_sim: str | None = None,
        parent_id: str | None = None,
        notes: str = "",
    ) -> CheckpointRecord:
        """Snapshot a working .sim file into the checkpoints directory."""
        src = Path(working_sim).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Working .sim file not found: {src}")

        records = self._load_manifest()
        seq = len(records) + 1
        safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:32]
        cp_id = f"cp_{seq:03d}_{safe_label}_{uuid.uuid4().hex[:6]}"
        snapshot_path = self.checkpoints_dir / f"{cp_id}.sim"

        shutil.copy2(src, snapshot_path)

        record = CheckpointRecord(
            checkpoint_id=cp_id,
            label=label,
            source_sim=source_sim or str(src),
            snapshot_path=str(snapshot_path),
            parent_id=parent_id or (records[-1].checkpoint_id if records else None),
            notes=notes,
        )
        records.append(record)
        self._save_manifest(records)
        return record

    def restore_checkpoint(self, checkpoint_id: str, target_sim: str | Path) -> CheckpointRecord:
        """Restore a saved checkpoint snapshot back onto target_sim."""
        records = self._load_manifest()
        match = next((r for r in records if r.checkpoint_id == checkpoint_id), None)
        if not match:
            raise KeyError(f"Checkpoint not found: {checkpoint_id}")

        snap = Path(match.snapshot_path)
        if not snap.exists():
            raise FileNotFoundError(f"Checkpoint snapshot missing on disk: {snap}")

        dest = Path(target_sim).resolve()
        sandbox_root = self.sandbox_dir.resolve()
        if not dest.is_relative_to(sandbox_root):
            raise ValueError(f"Refusing to restore checkpoint outside sandbox_dir ({sandbox_root}): {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snap, dest)
        return match

    def list_checkpoints(self) -> list[CheckpointRecord]:
        """Return all recorded checkpoints in chronological order."""
        return self._load_manifest()

    def get_checkpoint(self, checkpoint_id: str) -> CheckpointRecord | None:
        return next((r for r in self._load_manifest() if r.checkpoint_id == checkpoint_id), None)
