"""Structured file logging for starccm-connector diagnostics and performance debugging."""

from __future__ import annotations

import logging
from pathlib import Path


def get_connector_logger(sandbox_dir: Path) -> logging.Logger:
    """Return a file-backed logger writing timestamped events to <sandbox_dir>/logs/connector.log."""
    log_dir = Path(sandbox_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "connector.log"

    logger_name = f"starccm_connector.{log_file.resolve()}"
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        handler = logging.FileHandler(log_file, encoding="utf-8")
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger
