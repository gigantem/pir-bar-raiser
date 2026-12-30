# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""The artifacts the tools read are someone else's input.

Containment: a cited path joined onto `--repo-root` and opened as given would let `root / "/etc/x"`
become `/etc/x`, so a ledger or a review could make the validator read, load and echo any file.
Loading: `yaml.safe_load` expands every alias, so a packet of a few hundred bytes could become
millions of nodes. A key written twice is read one way by a person and the other by the tools, and
a merge key sets a field nobody wrote out. A document nested past the interpreter's recursion limit,
or a list where a name belongs, crashed a validator with a traceback. Each attack is reproduced
here against the real loaders and validators.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import generate_pir_interview
import pir_fixtures
import pir_interview
import pytest
import validate_pir
import validate_pir_ledger
import validate_pir_review
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
GOOD = REPO_ROOT / "examples" / "good" / "order-capture-pool-exhaustion.yaml"
LEDGER = REPO_ROOT / "examples" / "ledgers" / "good" / "order-capture-draft-L01-resolved.yaml"
REVIEW = REPO_ROOT / "examples" / "reviews" / "good" / "order-capture-go-review.json"
INTERVIEW = REPO_ROOT / "examples" / "interviews" / "order-capture-draft-I01.yaml"
DRAFT = REPO_ROOT / "examples" / "draft" / "order-capture-draft.yaml"
WARNINGS_ONLY = REPO_ROOT / "examples" / "bad" / "metric-uses-average.yaml"

#: The review's measurement: 210 bytes of nested anchors became 262,144 nodes under safe_load.
ALIAS_BOMB = "a: &a [x, x, x, x, x, x, x, x]\n" + "".join(
    f"{chr(98 + i)}: &{chr(98 + i)} [*{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}]\n"
    for i in range(5)
)


# -------------------------------------------------------------------------------- containment


@pytest.mark.parametrize(
    "reference",
    [
        "/etc/hostname",
        "../../../../../../etc/hostname",
        "examples/../../outside.yaml",
        "C:\\Windows\\win.ini",
        "C:x",
    ],
    ids=["absolute", "dot-dot", "dot-dot-inside", "windows-drive", "windows-drive-relative"],
)
def test_a_reference_that_leaves_the_root_is_not_contained(reference: str) -> None:
    assert validate_pir.contained_path(reference, REPO_ROOT) is None


def test_a_reference_inside_the_root_is_contained() -> None:
    assert validate_pir.contained_path("examples/good/order-capture-pool-exhaustion.yaml", REPO_ROOT) == GOOD
    assert validate_pir.contained_path("examples/../examples/good/x.yaml", REPO_ROOT) is not None


def test_a_symbolic_link_that_leads_out_is_not_contained(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.yaml").write_text("id: secret\n", encoding="utf-8")
    (root / "innocent.yaml").symlink_to(tmp_path / "secret.yaml")
    assert validate_pir.contained_path("innocent.yaml", root) is None


def _ledger_with(packet_reference: str) -> dict:
    ledger = validate_pir.load_document(LEDGER)
    ledger["scope"]["packet"] = packet_reference
    return ledger


def test_the_ledger_validator_refuses_to_open_a_path_outside_the_root() -> None:
    findings = validate_pir_ledger.validate_ledger(
        _ledger_with("/etc/hostname"), validate_pir_ledger.load_schema(), REPO_ROOT
    )
    rules = {f.rule for f in findings.items}
    assert "LEDGER-PATH-OUTSIDE" in rules and "LEDGER-PATH-UNRESOLVED" not in rules


def test_the_review_validator_refuses_to_open_a_path_outside_the_root(tmp_path: Path) -> None:
    """The review's reproduction: the target was loaded and its `id` echoed back."""
    secret = tmp_path / "secret.yaml"
    secret.write_text("id: TOP-SECRET-ID\n", encoding="utf-8")
    review = json.loads(REVIEW.read_text(encoding="utf-8"))
    review["subject"]["path"] = str(secret)
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(review), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "tools/validate_pir_review.py", str(review_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and "REVIEW-PATH-OUTSIDE" in result.stdout
    assert "TOP-SECRET-ID" not in result.stdout + result.stderr


def test_an_external_reference_is_still_reported_not_refused() -> None:
    ledger = validate_pir.load_document(LEDGER)
    ledger["scope"]["source_artifacts"][0]["path"] = "external:/etc/hostname"
    findings = validate_pir_ledger.validate_ledger(ledger, validate_pir_ledger.load_schema(), REPO_ROOT)
    assert "LEDGER-PATH-OUTSIDE" not in {f.rule for f in findings.items}
    assert any("/etc/hostname" in e for e in findings.external)


# -------------------------------------------------------------------------------- the loaders


def test_the_alias_bomb_expands_under_safe_load_and_is_refused_here(tmp_path: Path) -> None:
    def count(node: object) -> int:
        return 1 + sum(count(v) for v in node) if isinstance(node, list) else 1

    assert count(yaml.safe_load(ALIAS_BOMB)["f"]) > 250_000, "the attack is real under safe_load"
    bomb = tmp_path / "bomb.yaml"
    bomb.write_text(ALIAS_BOMB, encoding="utf-8")
    with pytest.raises(yaml.YAMLError, match="aliases"):
        validate_pir.load_document(bomb)


@pytest.mark.parametrize("tool", ["tools/validate_pir.py", "tools/validate_pir_ledger.py"])
def test_a_validator_reports_an_aliased_document_as_a_failure(tool: str, tmp_path: Path) -> None:
    bomb = tmp_path / "bomb.yaml"
    bomb.write_text(ALIAS_BOMB, encoding="utf-8")
    result = subprocess.run([sys.executable, tool, str(bomb)], capture_output=True, text=True, check=False)
    assert result.returncode == 1 and "aliases" in result.stdout, result.stdout[-400:]


def test_the_interview_loader_refuses_an_alias(tmp_path: Path) -> None:
    text = INTERVIEW.read_text(encoding="utf-8").replace("round: 1\n", "round: &r 1\nalso: *r\n", 1)
    assert "*r" in text
    aliased = tmp_path / "interview.yaml"
    aliased.write_text(text, encoding="utf-8")
    with pytest.raises(pir_interview.InterviewError, match="aliases"):
        pir_interview.load_document(aliased)


def test_an_anchor_without_an_alias_still_parses(tmp_path: Path) -> None:
    anchored = tmp_path / "anchored.yaml"
    anchored.write_text("id: &id PIR-1\nname: x\n", encoding="utf-8")
    assert validate_pir.load_document(anchored) == {"id": "PIR-1", "name": "x"}


def test_an_oversized_document_is_refused_unread(tmp_path: Path) -> None:
    big = tmp_path / "big.yaml"
    big.write_text("x: " + "a" * validate_pir.MAX_DOCUMENT_BYTES + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="at most"):
        validate_pir.load_document(big)


def test_every_committed_artifact_is_well_inside_the_cap() -> None:
    """The cap is a ceiling for attacks, not for honest PIRs: the largest committed artifact is far below it."""
    artifacts = [
        p
        for d in ("examples", "pirs", "interviews", "clarifications", "reviews")
        for p in (REPO_ROOT / d).rglob("*")
        if p.suffix in (".yaml", ".yml", ".json")
    ]
    assert artifacts and max(p.stat().st_size for p in artifacts) * 10 < validate_pir.MAX_DOCUMENT_BYTES


# ------------------------------------------------------------------ one document, one reading


def _cli(tool: str, *args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-P", tool, *map(str, args)], capture_output=True, text=True, check=False
    )


REPEATED_YAML_KEY = {
    "top-level": "id: PIR-1\nstatus: published\nstatus: in_go_review\n",
    "nested": "id: PIR-1\nowner:\n  name: TBD\n  name: A. Person\n",
    "in-a-list-item": "items:\n  - {id: AI-1, owner: TBD, owner: A. Person}\n",
}


@pytest.mark.parametrize("text", REPEATED_YAML_KEY.values(), ids=REPEATED_YAML_KEY.keys())
def test_a_key_written_twice_in_yaml_is_refused(text: str, tmp_path: Path) -> None:
    document = tmp_path / "packet.yaml"
    document.write_text(text, encoding="utf-8")
    with pytest.raises(yaml.YAMLError, match="appears twice"):
        validate_pir.load_document(document)


def test_a_key_written_twice_in_json_is_refused(tmp_path: Path) -> None:
    document = tmp_path / "packet.json"
    document.write_text('{"id": "PIR-1", "status": "published", "status": "draft"}', encoding="utf-8")
    with pytest.raises(ValueError, match="appears twice"):
        validate_pir.load_document(document)


def test_the_interview_loader_refuses_a_key_written_twice(tmp_path: Path) -> None:
    text = INTERVIEW.read_text(encoding="utf-8").replace("round: 1\n", "round: 1\nround: 2\n", 1)
    assert "round: 2" in text
    doubled = tmp_path / "interview.yaml"
    doubled.write_text(text, encoding="utf-8")
    with pytest.raises(pir_interview.InterviewError, match="appears twice"):
        pir_interview.load_document(doubled)


def test_the_review_loader_refuses_a_key_written_twice(tmp_path: Path) -> None:
    text = REVIEW.read_text(encoding="utf-8")
    doubled = tmp_path / "review.json"
    doubled.write_text(text.replace("{", '{\n  "status": "PASS",', 1), encoding="utf-8")
    with pytest.raises(ValueError, match="appears twice"):
        validate_pir_review.load_review(doubled)


def _with_a_key_written_twice(source: Path) -> str:
    """The artifact with one top-level key repeated: a second copy of its first scalar line for
    YAML, an extra key ahead of the rest for JSON."""
    text = source.read_text(encoding="utf-8")
    if source.suffix == ".json":
        return text.replace("{", '{\n  "reviewer": "a",\n  "reviewer": "b",', 1)
    first = next(line for line in text.splitlines() if line[:1].isalpha() and ": " in line)
    return text + first + "\n"


@pytest.mark.parametrize(
    ("tool", "source", "rule"),
    [
        ("tools/validate_pir.py", GOOD, "PIR-SCHEMA"),
        ("tools/validate_pir_ledger.py", LEDGER, "LEDGER-SCHEMA"),
        ("tools/validate_pir_review.py", REVIEW, "REVIEW-SCHEMA"),
    ],
    ids=["packet", "ledger", "review"],
)
def test_each_validator_fails_a_document_with_a_key_written_twice(
    tool: str, source: Path, rule: str, tmp_path: Path
) -> None:
    doubled = tmp_path / source.name
    doubled.write_text(_with_a_key_written_twice(source), encoding="utf-8")
    result = _cli(tool, doubled)
    assert result.returncode == 1 and rule in result.stdout and "appears twice" in result.stdout, (
        result.stdout[-400:] + result.stderr[-400:]
    )


def test_the_status_written_twice_reproduction_fails(tmp_path: Path) -> None:
    """A reader sees `published` at the top; the loader used to keep the last."""
    text = GOOD.read_text(encoding="utf-8").replace("\nstatus: in_go_review\n", "\nstatus: published\n", 1)
    doubled = tmp_path / "packet.yaml"
    doubled.write_text(text + "status: in_go_review\n", encoding="utf-8")
    result = _cli("tools/validate_pir.py", doubled)
    assert result.returncode == 1 and "appears twice" in result.stdout, result.stdout[-400:]


def test_a_merge_key_is_refused_even_without_an_alias(tmp_path: Path) -> None:
    document = tmp_path / "packet.yaml"
    document.write_text("item:\n  <<: {owner_agreed: true}\n  id: AI-1\n", encoding="utf-8")
    assert yaml.safe_load(document.read_text(encoding="utf-8"))["item"]["owner_agreed"] is True
    with pytest.raises(yaml.YAMLError, match="merge key"):
        validate_pir.load_document(document)


def test_a_quoted_merge_lookalike_is_an_ordinary_key(tmp_path: Path) -> None:
    document = tmp_path / "packet.yaml"
    document.write_text("'<<': text\nid: PIR-1\n", encoding="utf-8")
    assert validate_pir.load_document(document) == {"<<": "text", "id": "PIR-1"}


# ---------------------------------------------------------------------------- nesting and size


@pytest.mark.parametrize("suffix", [".yaml", ".json"])
def test_a_document_nested_past_the_recursion_limit_is_refused_not_crashed(
    suffix: str, tmp_path: Path
) -> None:
    """200,000 `[` (under the size cap) used to give a RecursionError and a traceback."""
    document = tmp_path / f"deep{suffix}"
    document.write_text(("" if suffix == ".json" else "x: ") + "[" * 200_000, encoding="utf-8")
    assert document.stat().st_size < validate_pir.MAX_DOCUMENT_BYTES
    with pytest.raises(ValueError, match="levels deep"):
        validate_pir.parse_document(document)


def _nested(levels: int) -> str:
    """A mapping holding `levels - 1` nested lists: `levels` containers deep."""
    return "x: " + "[" * (levels - 1) + "]" * (levels - 1) + "\n"


def test_the_depth_cap_admits_its_limit_and_refuses_one_level_more(tmp_path: Path) -> None:
    at = tmp_path / "at.yaml"
    at.write_text(_nested(validate_pir.MAX_DOCUMENT_DEPTH), encoding="utf-8")
    validate_pir.load_document(at)
    over = tmp_path / "over.yaml"
    over.write_text(_nested(validate_pir.MAX_DOCUMENT_DEPTH + 1), encoding="utf-8")
    with pytest.raises(ValueError, match="levels deep"):
        validate_pir.load_document(over)


def test_the_deep_document_reproduction_fails_without_a_traceback(tmp_path: Path) -> None:
    document = tmp_path / "deep.yaml"
    document.write_text("x: " + "[" * 200_000, encoding="utf-8")
    result = _cli("tools/validate_pir.py", document)
    assert result.returncode == 1 and "PIR-SCHEMA" in result.stdout, result.stdout[-400:]
    assert "Traceback" not in result.stderr, result.stderr[-400:]


def _depth(node: object) -> int:
    children = node.values() if isinstance(node, dict) else node if isinstance(node, list) else None
    return 0 if children is None else 1 + max((_depth(child) for child in children), default=0)


def test_every_committed_artifact_is_well_inside_the_depth_cap() -> None:
    artifacts = [
        p
        for d in ("examples", "pirs", "interviews", "clarifications", "reviews")
        for p in (REPO_ROOT / d).rglob("*")
        if p.suffix in (".yaml", ".yml", ".json")
    ]
    deepest = max(_depth(validate_pir.parse_document(p, yaml_for_any_suffix=True)) for p in artifacts)
    assert artifacts and deepest * 4 < validate_pir.MAX_DOCUMENT_DEPTH


def test_an_oversized_review_is_refused_unread(tmp_path: Path) -> None:
    big = tmp_path / "review.json"
    big.write_text('{"x": "' + "a" * validate_pir.MAX_DOCUMENT_BYTES + '"}', encoding="utf-8")
    with pytest.raises(ValueError, match="at most"):
        validate_pir_review.load_review(big)


def test_an_oversized_gap_report_is_refused_unread(tmp_path: Path) -> None:
    big = tmp_path / "gap.json"
    big.write_text('{"packets": [], "x": "' + "a" * validate_pir.MAX_DOCUMENT_BYTES + '"}', encoding="utf-8")
    with pytest.raises(pir_interview.InterviewError, match="at most"):
        generate_pir_interview.findings_from_gap_report(big, GOOD)


# ------------------------------------------------------------------- a value of the wrong shape


def _scalar_paths(node: object, here: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    """Every scalar's path, entering only the first item of each list: the rules read every item
    the same way, and each crash the full sweep found is reached through the first."""
    if isinstance(node, dict):
        return [p for key, value in node.items() for p in _scalar_paths(value, (*here, key))]
    if isinstance(node, list):
        return _scalar_paths(node[0], (*here, 0)) if node else []
    return [here]


def _replaced(document: object, path: tuple[object, ...], value: object) -> Any:
    copy = json.loads(json.dumps(document))
    target = copy
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    return copy


def _validators() -> dict[str, tuple[Any, Callable[[Any], object]]]:
    packet_schema = validate_pir.load_schema()
    blame, vague = validate_pir.blame_patterns(), validate_pir.vague_action_patterns()
    ledger_schema, review_schema = validate_pir_ledger.load_schema(), validate_pir_review.load_schema()
    return {
        "packet": (
            validate_pir.load_document(GOOD),
            lambda d: validate_pir.validate_packet(d, packet_schema, blame, vague),
        ),
        "ledger": (
            validate_pir.load_document(LEDGER),
            lambda d: validate_pir_ledger.validate_ledger(d, ledger_schema, REPO_ROOT),
        ),
        "review": (
            validate_pir_review.load_review(REVIEW),
            lambda d: validate_pir_review.validate_review(d, review_schema, REPO_ROOT, REVIEW),
        ),
    }


@pytest.mark.parametrize("kind", ["packet", "ledger", "review"])
def test_no_value_of_the_wrong_shape_crashes_a_validator(kind: str) -> None:
    """Swapping every scalar of the worked examples for a list and for a mapping once found eight
    places in the three validators that crashed. Such a value is the schema's to report, never a
    traceback."""
    document, validate = _validators()[kind]
    crashed = []
    for path in _scalar_paths(document):
        for wrong in (["x"], {"k": "v"}):
            try:
                validate(_replaced(document, path, wrong))
            except Exception as exc:
                crashed.append(f"{'/'.join(map(str, path))} as {type(wrong).__name__}: {exc!r}")
    assert not crashed, "\n".join(crashed[:20])


@pytest.mark.parametrize(
    ("pointer", "value"),
    [
        ("/five_whys/0/channel", ["CH-1"]),
        ("/five_whys/0/kind", {"k": "v"}),
        ("/review/stages/0/stage", ["go"]),
    ],
    ids=["channel-list", "kind-dict", "stage-list"],
)
def test_the_crash_reproductions_fail_without_a_traceback(
    pointer: str, value: object, tmp_path: Path
) -> None:
    packet = validate_pir.load_document(GOOD)
    pir_fixtures.apply_mutation(packet, {"op": "replace", "path": pointer, "value": value})
    document = tmp_path / "packet.yaml"
    document.write_text(yaml.safe_dump(packet, sort_keys=False), encoding="utf-8")
    result = _cli("tools/validate_pir.py", document)
    assert result.returncode == 1 and "PIR-SCHEMA" in result.stdout, result.stdout[-400:]
    assert "Traceback" not in result.stderr, result.stderr[-400:]


# ------------------------------------------------------------------- a fault in the validator


def test_a_fault_in_the_packet_validator_is_exit_two_and_spares_the_other_packets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real = validate_pir.validate_packet
    calls: list[str] = []

    def faulty(
        packet: dict[str, Any],
        schema: dict[str, Any],
        blame: list[tuple[str, re.Pattern[str]]],
        vague: list[validate_pir.VagueTerm],
    ) -> validate_pir.Findings:
        calls.append(str(packet.get("id")))
        if len(calls) == 1:
            raise RuntimeError("a planted fault")
        return real(packet, schema, blame, vague)

    monkeypatch.setattr(validate_pir, "validate_packet", faulty)
    report = tmp_path / "gap.json"
    assert validate_pir.main([str(GOOD), str(DRAFT), "--gap-report", str(report)]) == 2
    first, second = json.loads(report.read_text(encoding="utf-8"))
    assert first["status"] == "ERROR" and first["findings"] == []
    assert first["subject_sha256"] is not None
    assert "a planted fault" in first["extensions"]["error_message"]
    assert second["subject_path"] == DRAFT.as_posix() and second["blocker_count"] > 1, (
        "the next packet is still validated"
    )
    err = capsys.readouterr().err
    assert "fault in the validator" in err and "Traceback" not in err


@pytest.mark.parametrize("kind", ["ledger", "review"])
def test_a_fault_in_the_ledger_or_review_validator_is_exit_two(
    kind: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module, name, source = (
        (validate_pir_ledger, "validate_ledger", LEDGER)
        if kind == "ledger"
        else (validate_pir_review, "validate_review", REVIEW)
    )

    def faulty(*_: object) -> None:
        raise RuntimeError("a planted fault")

    monkeypatch.setattr(module, name, faulty)
    assert module.validate_path(source, module.load_schema(), REPO_ROOT) == 2
    err = capsys.readouterr().err
    assert "fault in the validator" in err and "a planted fault" in err


# ------------------------------------------------------------------------ the shape of the result


def _warnings_only_packet(tmp_path: Path) -> Path:
    packet = pir_fixtures.materialise(pir_fixtures.load_fixture(WARNINGS_ONLY))
    path = tmp_path / "warnings-only.yaml"
    path.write_text(yaml.safe_dump(packet, sort_keys=False), encoding="utf-8")
    return path


@pytest.mark.parametrize(("flag", "code", "status"), [([], 0, "PASS"), (["--warnings-as-errors"], 1, "FAIL")])
def test_the_gap_report_status_agrees_with_the_exit_code(
    flag: list[str], code: int, status: str, tmp_path: Path
) -> None:
    packet, report = _warnings_only_packet(tmp_path), tmp_path / "gap.json"
    assert validate_pir.main([str(packet), "--gap-report", str(report), *flag]) == code
    (entry,) = json.loads(report.read_text(encoding="utf-8"))
    assert entry["status"] == status and entry["warning_count"] == 1 and entry["blocker_count"] == 0


@pytest.mark.parametrize(
    ("tool", "artifact"),
    [
        ("tools/validate_pir.py", GOOD),
        ("tools/validate_pir_ledger.py", LEDGER),
        ("tools/validate_pir_review.py", REVIEW),
    ],
    ids=["packet", "ledger", "review"],
)
def test_the_verdict_is_on_stdout_and_the_progress_on_stderr(tool: str, artifact: Path) -> None:
    result = _cli(tool, artifact.relative_to(REPO_ROOT))
    assert result.returncode == 0, result.stdout[-400:] + result.stderr[-400:]
    assert result.stdout.startswith(f"PASS {artifact.relative_to(REPO_ROOT)}"), result.stdout[:200]
    assert "VALIDATING" in result.stderr and "PASS" not in result.stderr


def test_a_failing_packet_prints_its_findings_on_stdout() -> None:
    result = _cli("tools/validate_pir.py", DRAFT.relative_to(REPO_ROOT))
    assert result.returncode == 1 and result.stdout.startswith("FAIL ")
    assert "  - PIR-" in result.stdout and "  - PIR-" not in result.stderr


# ------------------------------------------------------------------------- a schema given by hand


def _packet_schema_without(tmp_path: Path, shape: str | None) -> Path:
    schema = json.loads(validate_pir.DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8")) if shape else {}
    if shape:
        del schema["$defs"][shape]["pattern"]
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema), encoding="utf-8")
    return path


@pytest.mark.parametrize("shape", ["timestamp", "date", None], ids=["no-timestamp", "no-date", "empty"])
def test_a_packet_schema_without_the_time_shapes_is_refused(
    shape: str | None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--schema {}` used to let hour 25 pass, because every time rule read its
    shape from the schema and fell back to one that matches nothing."""
    schema = _packet_schema_without(tmp_path, shape)
    assert validate_pir.main([str(GOOD), "--schema", str(schema)]) == 2
    assert f"$defs.{shape or 'timestamp'}.pattern" in capsys.readouterr().err


def test_a_ledger_schema_without_the_date_shape_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schema = json.loads(validate_pir_ledger.DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8"))
    del schema["$defs"]["date"]["pattern"]
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema), encoding="utf-8")
    assert validate_pir_ledger.main([str(LEDGER), "--schema", str(path)]) == 2
    assert "$defs.date.pattern" in capsys.readouterr().err
