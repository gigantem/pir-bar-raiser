#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""verdict_v1.py: stdlib-only helper for canonical verdict-v1 envelopes, digests, timestamps, and paths."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: Closed vocabulary of infrastructure error codes for status == "ERROR" envelopes.
ERROR_CODES: frozenset[str] = frozenset(
    {
        "INVALID_ARGUMENTS",
        "IO_ERROR",
        "SCHEMA_OR_CATALOG_ERROR",
        "AUDIT_LOG_ERROR",
        "INTERNAL_ERROR",
    }
)

_TRIGGER_SOURCES: frozenset[str] = frozenset({"interactive", "automated", "scheduled", "ci"})
_TIMESTAMP_RE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?(Z|[+-][0-9]{2}:[0-9]{2})$"
)
_CATALOG_MAX_BYTES = 1 << 20


def parse_rfc3339_timestamp(raw: str, *, to_utc: bool = False) -> datetime:
    """Parse an ISO 8601 / RFC 3339-compatible timezone-aware timestamp."""
    if not isinstance(raw, str):
        raise ValueError("timestamp must be a string")
    if not _TIMESTAMP_RE.match(raw):
        raise ValueError(f"invalid ISO 8601 / RFC 3339 timestamp: {raw!r}")
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp must include a timezone offset: {raw!r}")
    return parsed.astimezone(UTC) if to_utc else parsed


def _is_junction(path: Path) -> bool:
    check = getattr(os.path, "isjunction", None)
    return bool(check(path)) if check is not None else False


def validate_output_path(target: Path, *, protected_paths: Sequence[Path] = ()) -> None:
    """Validate an output file target without walking OS ancestors above the user-supplied parent."""
    parent = target.parent
    if not parent.exists():
        raise ValueError(f"output parent directory does not exist: {parent}")
    if parent.is_symlink() or _is_junction(parent):
        raise ValueError(f"output parent directory must not be a symlink or junction: {parent}")
    if not parent.is_dir():
        raise ValueError(f"output parent path is not a directory: {parent}")

    if target.is_symlink() or _is_junction(target):
        raise ValueError(f"output path must not be a symlink or junction: {target}")
    if target.exists():
        mode = target.lstat().st_mode
        if not stat.S_ISREG(mode):
            raise ValueError(f"output path must be a regular file, not a directory or special file: {target}")

    resolved_target = os.path.normcase(str(parent.resolve() / target.name))
    for protected in protected_paths:
        if os.path.normcase(str(protected.resolve())) == resolved_target:
            raise ValueError(f"output path must not alias protected input path: {target}")


def compute_subject_sha256(raw_bytes: bytes) -> str:
    """Return the lowercase 64-hex SHA-256 digest of raw on-disk subject bytes."""
    return hashlib.sha256(raw_bytes).hexdigest()


def compute_catalog_sha256(paths: Sequence[Path], repo_root: Path) -> str | None:
    """Compute a deterministic LF-normalized SHA-256 digest across sorted catalog/schema paths."""
    if not paths:
        return None
    resolved_root = repo_root.resolve()
    entries: dict[str, str] = {}
    for path in paths:
        with path.open("rb") as handle:
            raw = handle.read(_CATALOG_MAX_BYTES + 1)
        if len(raw) > _CATALOG_MAX_BYTES:
            raise ValueError(f"catalog file exceeds {_CATALOG_MAX_BYTES} bytes: {path}")
        normalized = raw.replace(b"\r\n", b"\n")
        file_digest = hashlib.sha256(normalized).hexdigest()
        resolved_path = path.resolve()
        try:
            label = resolved_path.relative_to(resolved_root).as_posix()
        except ValueError:
            label = f"external/{path.name}"
        if label in entries:
            raise ValueError(f"duplicate catalog_sha256 label: {label}")
        entries[label] = file_digest

    outer = hashlib.sha256()
    for label in sorted(entries):
        outer.update(f"{label}\0{entries[label]}\n".encode())
    return outer.hexdigest()


def _non_blank(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def build_run_context(
    *,
    tool_version: str,
    correlation_id: str | None = None,
    trigger_source: str | None = None,
    catalog_sha256: str | None = None,
    as_of_date_utc: str | None = None,
    duration_ms: int = 0,
) -> dict[str, Any]:
    """Construct the closed 7-field `run_context` mapping for verdict-v1 envelopes."""
    resolved_correlation = (
        _non_blank(correlation_id)
        or _non_blank(os.environ.get("ASSESSOR_CORRELATION_ID"))
        or _non_blank(os.environ.get("TRACEPARENT"))
    )
    resolved_trigger = (
        _non_blank(trigger_source) or _non_blank(os.environ.get("ASSESSOR_TRIGGER_SOURCE")) or "interactive"
    )
    if resolved_trigger not in _TRIGGER_SOURCES:
        raise ValueError(
            f"invalid trigger_source {resolved_trigger!r}; expected one of {sorted(_TRIGGER_SOURCES)}"
        )
    resolved_date = as_of_date_utc if as_of_date_utc is not None else datetime.now(UTC).date().isoformat()
    return {
        "run_id": str(uuid.uuid4()),
        "correlation_id": resolved_correlation,
        "trigger_source": resolved_trigger,
        "tool_version": tool_version,
        "catalog_sha256": catalog_sha256,
        "as_of_date_utc": resolved_date,
        "duration_ms": max(0, int(duration_ms)),
    }


def _posix_path(subject_path: Path | str | None) -> str | None:
    if subject_path is None:
        return None
    return Path(subject_path).as_posix()


def build_verdict_envelope(
    *,
    assessor: str,
    subject_id: str | None,
    subject_path: Path | str | None,
    subject_sha256: str | None,
    status: str,
    classification: str,
    rules_declared: int,
    rules_evaluated: int,
    findings: Sequence[Mapping[str, Any]],
    run_context: Mapping[str, Any],
    extensions: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical verdict-v1 envelope dictionary."""
    finding_list = [dict(item) for item in findings]
    blocker_count = sum(1 for item in finding_list if item.get("severity") == "BLOCKER")
    warning_count = sum(1 for item in finding_list if item.get("severity") == "WARNING")
    return {
        "schema_version": "verdict-v1",
        "assessor": assessor,
        "subject_id": subject_id,
        "subject_path": _posix_path(subject_path),
        "subject_sha256": subject_sha256,
        "status": status,
        "classification": classification,
        "rules_declared": int(rules_declared),
        "rules_evaluated": int(rules_evaluated),
        "blocker_count": blocker_count,
        "warning_count": warning_count,
        "run_context": dict(run_context),
        "findings": finding_list,
        "extensions": dict(extensions) if extensions is not None else {},
    }


def build_error_envelope(
    *,
    assessor: str,
    classification: str,
    error_code: str,
    error_message: str,
    run_context: Mapping[str, Any],
    subject_id: str | None = None,
    subject_path: Path | str | None = None,
    subject_sha256: str | None = None,
    extensions: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical verdict-v1 ERROR envelope dictionary."""
    if error_code not in ERROR_CODES:
        raise ValueError(f"unknown error_code {error_code!r}; expected one of {sorted(ERROR_CODES)}")
    merged_extensions = dict(extensions) if extensions is not None else {}
    merged_extensions["error_code"] = error_code
    merged_extensions["error_message"] = error_message
    return build_verdict_envelope(
        assessor=assessor,
        subject_id=subject_id,
        subject_path=subject_path,
        subject_sha256=subject_sha256,
        status="ERROR",
        classification=classification,
        rules_declared=0,
        rules_evaluated=0,
        findings=[],
        run_context=run_context,
        extensions=merged_extensions,
    )


def dumps_verdict(envelope: Mapping[str, Any], *, indent: int | None = 2) -> str:
    """Serialize a verdict-v1 envelope as strict RFC 8259 JSON (allow_nan=False) with trailing LF."""
    return json.dumps(envelope, indent=indent, allow_nan=False) + "\n"
