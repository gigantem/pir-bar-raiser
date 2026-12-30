# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""Unit tests for tools/verdict_v1.py and schemas/verdict-v1.schema.json."""

from __future__ import annotations

import json
import os
from datetime import UTC
from pathlib import Path
from typing import Any

import pytest
import validate_pir_review
import verdict_v1
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parent.parent
VERDICT_SCHEMA_PATH = REPO_ROOT / "schemas" / "verdict-v1.schema.json"


def test_parse_rfc3339_timestamp() -> None:
    dt_z = verdict_v1.parse_rfc3339_timestamp("2026-10-01T14:22:05.123Z")
    assert dt_z.tzinfo is not None
    dt_off = verdict_v1.parse_rfc3339_timestamp("2026-10-01T14:22+02:00", to_utc=True)
    assert dt_off.tzinfo == UTC
    assert dt_off.hour == 12

    bad_values: tuple[Any, ...] = ("2026-10-01T14:22:00", "not-a-timestamp", 12345, None)
    for bad in bad_values:
        with pytest.raises(ValueError):
            verdict_v1.parse_rfc3339_timestamp(bad)


def test_validate_output_path(tmp_path: Path) -> None:
    protected = tmp_path / "input.yaml"
    protected.write_text("id: x\n", encoding="utf-8")

    ok_target = tmp_path / "report.json"
    verdict_v1.validate_output_path(ok_target, protected_paths=[protected])

    with pytest.raises(ValueError, match="parent directory"):
        verdict_v1.validate_output_path(tmp_path / "missing" / "report.json")

    subdir = tmp_path / "subdir"
    subdir.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        verdict_v1.validate_output_path(subdir)

    with pytest.raises(ValueError, match="alias"):
        verdict_v1.validate_output_path(protected, protected_paths=[protected])

    link = tmp_path / "link.json"
    try:
        link.symlink_to(ok_target)
    except OSError:
        pass
    else:
        with pytest.raises(ValueError, match="symlink"):
            verdict_v1.validate_output_path(link)


def test_subject_sha256_matches_review_packet_digest_including_crlf(tmp_path: Path) -> None:
    sample = tmp_path / "sample.yaml"
    raw = b"id: PIR-2026-0001\r\nstatus: draft\r\n"
    sample.write_bytes(raw)
    assert f"packet-sha256:{verdict_v1.compute_subject_sha256(raw)}" == validate_pir_review.packet_digest(
        sample
    )


def test_catalog_sha256_determinism_external_and_bounds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "catalogs").mkdir(parents=True)
    cat_a = repo / "catalogs" / "a.yaml"
    cat_b = repo / "catalogs" / "b.yaml"
    cat_a.write_bytes(b"version: 1\r\n")
    cat_b.write_bytes(b"version: 2\n")

    ext_dir = tmp_path / "ext"
    ext_dir.mkdir()
    ext_schema = ext_dir / "custom.schema.json"
    ext_schema.write_bytes(b"{}\r\n")

    assert verdict_v1.compute_catalog_sha256([], repo) is None
    d1 = verdict_v1.compute_catalog_sha256([cat_b, ext_schema, cat_a], repo)
    d2 = verdict_v1.compute_catalog_sha256([cat_a, cat_b, ext_schema], repo)
    assert d1 is not None and d1 == d2

    cat_a.write_bytes(b"version: 1\n")
    assert verdict_v1.compute_catalog_sha256([cat_a, cat_b, ext_schema], repo) == d1

    oversized = repo / "catalogs" / "huge.yaml"
    oversized.write_bytes(b"x" * ((1 << 20) + 1))
    with pytest.raises(ValueError, match="exceeds"):
        verdict_v1.compute_catalog_sha256([oversized], repo)

    with pytest.raises(OSError):
        verdict_v1.compute_catalog_sha256([repo / "catalogs" / "missing.yaml"], repo)


def test_build_run_context_precedence_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("ASSESSOR_TRIGGER_SOURCE", "ASSESSOR_CORRELATION_ID", "TRACEPARENT"):
        monkeypatch.delenv(var, raising=False)

    ctx = verdict_v1.build_run_context(tool_version="0.3.0")
    assert ctx["trigger_source"] == "interactive"
    assert ctx["correlation_id"] is None
    assert ctx["duration_ms"] == 0

    monkeypatch.setenv("ASSESSOR_TRIGGER_SOURCE", "   ")
    monkeypatch.setenv("ASSESSOR_CORRELATION_ID", " ")
    monkeypatch.setenv("TRACEPARENT", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
    ctx2 = verdict_v1.build_run_context(tool_version="0.3.0")
    assert ctx2["trigger_source"] == "interactive"
    assert ctx2["correlation_id"] == os.environ["TRACEPARENT"]

    monkeypatch.setenv("ASSESSOR_TRIGGER_SOURCE", "bogus")
    with pytest.raises(ValueError, match="invalid trigger_source"):
        verdict_v1.build_run_context(tool_version="0.3.0")
    assert verdict_v1.build_run_context(tool_version="0.3.0", trigger_source="ci")["trigger_source"] == "ci"


def test_envelopes_schema_validation_and_dumps_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("ASSESSOR_TRIGGER_SOURCE", "ASSESSOR_CORRELATION_ID", "TRACEPARENT"):
        monkeypatch.delenv(var, raising=False)

    schema = json.loads(VERDICT_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)

    ctx = verdict_v1.build_run_context(tool_version="0.3.0", as_of_date_utc="2026-10-01")
    env = verdict_v1.build_verdict_envelope(
        assessor="pir",
        subject_id="INC-2026-0001",
        subject_path=Path("examples/good/sample.yaml"),
        subject_sha256=verdict_v1.compute_subject_sha256(b"sample"),
        status="PASS",
        classification="STANDARD",
        rules_declared=60,
        rules_evaluated=60,
        findings=[],
        run_context=ctx,
        extensions={"pir_id": "PIR-2026-0001"},
    )
    assert list(validator.iter_errors(env)) == []
    assert verdict_v1.dumps_verdict(env, indent=None).endswith("\n")

    err_env = verdict_v1.build_error_envelope(
        assessor="pir",
        classification="STANDARD",
        error_code="IO_ERROR",
        error_message="cannot open file",
        run_context=ctx,
    )
    assert list(validator.iter_errors(err_env)) == []

    bad_env = dict(env)
    bad_env["extensions"] = {"val": float("nan")}
    with pytest.raises(ValueError):
        verdict_v1.dumps_verdict(bad_env)
