"""BFR Relay HPC client: list runs, submit .sim jobs, tail logs, and fetch parsed aero results.

Uses Python stdlib urllib only (zero extra dependencies) and intentionally omits delete/cancel endpoints.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from starccm_connector.config import ConnectorConfig
from starccm_connector.mesh_log import diagnose_mesh_log
from starccm_connector.solver import analyze_solver_log

VALID_PARTITIONS = ("onyx", "red", "green", "blue", "cobalt", "copper")
PartitionName = Literal["onyx", "red", "green", "blue", "cobalt", "copper"]

_JOB_NAME_RE = re.compile(
    r"^([A-Z]{2,4})_([A-Za-z0-9]+)_([A-Za-z0-9_]+)_([A-Za-z0-9]+)_(\d{8})\.sim$"
)
_KEY_REPORTS = (
    "ClA",
    "CdA",
    "L/D",
    "Full Car DF",
    "Full Car Drag",
    "Full Car CoP (Meters)",
    "Cell Count",
)

# Transport hook for tests: (method, url, headers, body, timeout) -> (status_code, json_dict)
TransportFn = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, dict[str, Any]]]


def validate_job_name(job_name: str) -> str | None:
    """Return an error string if job_name violates BFR Relay naming rules, else None."""
    if not job_name or " " in job_name:
        return "job_name must not be empty or contain spaces."
    if job_name == "Baseline.sim":
        return None
    m = _JOB_NAME_RE.match(job_name)
    if not m:
        return (
            "job_name must be 'Baseline.sim' or match "
            "{INITIALS}_{COMPONENT}_{DESCRIPTION}_{SWEEPTYPE}_{YYYYMMDD}.sim "
            "(e.g. DY_FC_B27Baseline_Straight_20261211.sim)."
        )
    try:
        datetime.strptime(m.group(5), "%Y%m%d")
    except ValueError:
        return f"Invalid YYYYMMDD date in job_name: {m.group(5)}"
    return None


def _default_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"error": raw or str(exc)}
        return exc.code, payload


def _encode_multipart(fields: dict[str, str], file_field: str, filename: str, file_bytes: bytes) -> tuple[bytes, str]:
    boundary = f"----BFRRelay{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, val in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{val}\r\n".encode()
        )
    chunks.append(
        (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
    )
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class HpcRelayClient:
    """Thin HTTP client for BFR Relay (https://bfr-vcn.tail1280df.ts.net)."""

    def __init__(
        self,
        config: ConnectorConfig,
        transport: TransportFn | None = None,
    ) -> None:
        self.config = config
        self._transport: TransportFn = transport or _default_transport
        self._token: str | None = None

    def _url(self, path: str) -> str:
        return f"{self.config.hpc_url.rstrip('/')}{path}"

    def _login(self) -> str:
        passphrase = self.config.hpc_passphrase
        if not passphrase:
            raise ValueError(
                "STARCCM_HPC_PASSPHRASE is not set. Add it to your MCP server env config."
            )
        body = json.dumps({"passphrase": passphrase, "remember": False}).encode("utf-8")
        status, data = self._transport(
            "POST", self._url("/api/login"), {"Content-Type": "application/json"}, body, 30.0
        )
        if status >= 400 or not data.get("token"):
            raise RuntimeError(f"BFR Relay login failed (HTTP {status}): {data}")
        self._token = str(data["token"])
        return self._token

    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        token = self._token or self._login()
        req_headers = {**(headers or {}), "X-BFR-Token": token}
        status, data = self._transport(method, self._url(path), req_headers, body, timeout)
        if status == 401:
            req_headers["X-BFR-Token"] = self._login()
            status, data = self._transport(method, self._url(path), req_headers, body, timeout)
        if status >= 400:
            raise RuntimeError(f"BFR Relay {method} {path} failed (HTTP {status}): {data}")
        return data

    def list_jobs(self, limit: int = 15) -> dict[str, Any]:
        data = self._request("GET", "/api/jobs")
        runs = data.get("runs", [])
        runs_sorted = sorted(runs, key=lambda r: r.get("ts", 0), reverse=True)
        return {"total": len(runs_sorted), "runs": runs_sorted[: max(1, limit)]}

    def submit_job(
        self,
        sim_path: str | Path,
        job_name: str | None = None,
        partition: PartitionName = "green",
        cores: int = 96,
    ) -> dict[str, Any]:
        sim_file = Path(sim_path).expanduser().resolve()
        if not sim_file.exists():
            return {"submitted": False, "error": f"Simulation file not found: {sim_file}"}
        if sim_file.suffix.lower() != ".sim":
            return {"submitted": False, "error": f"File must end in .sim: {sim_file.name}"}

        resolved_name = job_name or sim_file.name
        if err := validate_job_name(resolved_name):
            return {"submitted": False, "error": err}
        if partition not in VALID_PARTITIONS:
            return {"submitted": False, "error": f"partition must be one of {VALID_PARTITIONS}"}
        if not (1 <= cores <= 4096):
            return {"submitted": False, "error": "cores must be between 1 and 4096."}

        # shortcut: reads .sim into memory for multipart upload; stream to disk/chunked if >2GB files hit RAM limits
        body, content_type = _encode_multipart(
            {"job_name": resolved_name, "partition": partition, "cores": str(cores)},
            "sim_file",
            resolved_name,
            sim_file.read_bytes(),
        )
        payload = self._request(
            "POST",
            "/api/submit",
            headers={"Content-Type": content_type},
            body=body,
            timeout=600.0,
        )
        return {"submitted": True, **payload}

    def get_job_log(
        self,
        run_id: str,
        tail_lines: int = 80,
        full: bool = False,
    ) -> dict[str, Any]:
        query = "full=1" if full else f"n={max(1, min(tail_lines, 2000))}"
        data = self._request("GET", f"/api/tail/{run_id}?{query}")
        log_text = str(data.get("log", ""))
        lines = log_text.splitlines()
        out: dict[str, Any] = {
            "run_id": run_id,
            "exists": bool(data.get("exists", False)),
            "line_count": len(lines),
            "log_tail": "\n".join(lines[-tail_lines:]) if len(lines) > tail_lines else log_text,
        }
        if any(k in log_text for k in ("Executing Mesh Operation", "Meshing Part", "Failed meshing part")):
            out["mesh_diagnosis"] = diagnose_mesh_log(log_text)
        solver_diag = analyze_solver_log(log_text)
        if solver_diag.get("status") != "healthy":
            out["solver_diagnosis"] = solver_diag
        return out

    def get_results(self, run_id: str | None = None, limit: int = 10) -> dict[str, Any]:
        all_results: dict[str, list[list[Any]]] = self._request("GET", "/api/results").get("results", {})

        def _summarize(rows: list[list[Any]]) -> dict[str, Any]:
            by_name = {r[0]: {"value": r[1], "unit": r[2] if len(r) > 2 else ""} for r in rows if len(r) >= 2}
            return {k: by_name[k] for k in _KEY_REPORTS if k in by_name}

        if run_id:
            rows = all_results.get(run_id)
            if rows is None:
                return {"found": False, "run_id": run_id}
            return {
                "found": True,
                "run_id": run_id,
                "summary": _summarize(rows),
                "report_count": len(rows),
                "reports": {r[0]: {"value": r[1], "unit": r[2] if len(r) > 2 else ""} for r in rows if len(r) >= 2},
            }

        summaries = {rid: _summarize(rows) for rid, rows in list(all_results.items())[: max(1, limit)]}
        return {"total_runs_with_results": len(all_results), "summaries": summaries}
