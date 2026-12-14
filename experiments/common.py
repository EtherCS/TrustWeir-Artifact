"""Shared deterministic I/O and statistics helpers for experiments."""

from __future__ import annotations

import csv
from datetime import datetime
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence


@dataclass(frozen=True, slots=True)
class ExperimentResult:
    raw: object
    summary: Mapping[str, object]


def load_json(path: Path) -> object:
    with path.open("r", encoding="utf-8") as source:
        return json.load(source)


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_rows(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = sorted({field for row in rows for field in row})
    with path.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_revision(repository: Path) -> dict[str, object]:
    if not (repository / ".git").exists() or not shutil.which("git"):
        return {"commit": "unknown", "dirty": None}
    commit = _command(["git", "rev-parse", "HEAD"], repository)
    dirty = bool(_command(["git", "status", "--porcelain"], repository))
    return {"commit": commit or "unknown", "dirty": dirty}


def environment_metadata() -> dict[str, object]:
    uname = platform.uname()
    return {
        "python": {
            "version": sys.version.split()[0],
            "implementation": platform.python_implementation(),
            "executable": sys.executable,
        },
        "system": {
            "hostname": uname.node,
            "os": uname.system,
            "release": uname.release,
            "kernel_version": uname.version,
            "machine": uname.machine,
            "platform": platform.platform(),
        },
        "hardware": {
            "cpu_model": _cpu_model(),
            "logical_cpu_count": os.cpu_count(),
            "total_memory_bytes": _total_memory_bytes(),
        },
        "toolchain": {
            "forge": _tool_metadata("forge", "FORGE"),
            "anvil": _tool_metadata("anvil", "ANVIL"),
            "cast": _tool_metadata("cast", "CAST"),
            "solc": _tool_metadata("solc", "SOLC_BIN"),
        },
    }


def percentile(values: Iterable[float | int], fraction: float) -> float:
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    if not 0 <= fraction <= 1:
        raise ValueError("percentile fraction must be in [0, 1]")
    position = fraction * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def distribution(values: Iterable[float | int]) -> dict[str, float | int]:
    materialized = [float(value) for value in values]
    if not materialized:
        return {"count": 0, "min": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0, "mean": 0.0}
    return {
        "count": len(materialized),
        "min": min(materialized),
        "p50": percentile(materialized, 0.50),
        "p95": percentile(materialized, 0.95),
        "p99": percentile(materialized, 0.99),
        "max": max(materialized),
        "mean": sum(materialized) / len(materialized),
    }


def transaction_end_to_end_latency_ms(transaction: object) -> float | None:
    """Return RPC-start-to-receipt-finalization latency for a transaction record."""
    started_at = getattr(transaction, "rpc_started_at", None)
    finished_at = getattr(transaction, "finalized_at", None)
    if not isinstance(started_at, str) or not isinstance(finished_at, str):
        return None
    try:
        started = datetime.fromisoformat(started_at)
        finished = datetime.fromisoformat(finished_at)
    except ValueError:
        return None
    latency_ms = (finished - started).total_seconds() * 1_000.0
    return latency_ms if latency_ms >= 0 else None


def collect_latency_fields(value: object, field: str = "end_to_end_latency_ms") -> list[float]:
    """Collect numeric latency fields recursively from JSON-like experiment output."""
    collected: list[float] = []
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if isinstance(key, str) and (key == field or key.endswith(f"_{field}")) and isinstance(nested, (int, float)):
                collected.append(float(nested))
            else:
                collected.extend(collect_latency_fields(nested, field))
    elif isinstance(value, (list, tuple)):
        for nested in value:
            collected.extend(collect_latency_fields(nested, field))
    return collected


def ratio(numerator: float | int, denominator: float | int) -> float:
    return float(numerator) / float(denominator) if denominator else 0.0


def _command(command: list[str], cwd: Path) -> str:
    completed = subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _cpu_model() -> str:
    if sys.platform == "darwin":
        value = _system_command(["sysctl", "-n", "machdep.cpu.brand_string"])
        if value:
            return value
    if sys.platform.startswith("linux"):
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.exists():
            for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[-1].strip()
    return platform.processor() or "unknown"


def _total_memory_bytes() -> int | None:
    if sys.platform == "darwin":
        value = _system_command(["sysctl", "-n", "hw.memsize"])
        return int(value) if value.isdigit() else None
    if sys.platform.startswith("linux"):
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("MemTotal:"):
                    fields = line.split()
                    return int(fields[1]) * 1024
    return None


def _tool_metadata(default_name: str, environment_name: str) -> dict[str, str | None]:
    configured = os.environ.get(environment_name)
    executable = configured or shutil.which(default_name)
    if not executable:
        return {"executable": None, "version": "unavailable"}
    version = _system_command([executable, "--version"])
    return {
        "executable": executable,
        "version": " | ".join(line.strip() for line in version.splitlines() if line.strip()) if version else "unavailable",
    }


def _system_command(command: list[str]) -> str:
    try:
        completed = subprocess.run(command, text=True, capture_output=True, check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return (completed.stdout or completed.stderr).strip()
