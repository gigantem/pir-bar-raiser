# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""A clarification ledger is held against the interview it came from and the packet it fed.

The committed good ledgers pass; each `LEDGER-` rule is proven by its own fixture (the
parametrised test in test_validator_rules.py covers those by rule id). What is added here is
the cross-file half, exercised against trees built under tmp_path so both polarities are real:
a cited path either resolves, is declared external, or is reported; a ledger either matches
its interview or says where it differs; an applied_to pointer either names something in the
packet or does not.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest
import validate_pir_ledger
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
GOOD_DIR = REPO_ROOT / "examples" / "ledgers" / "good"
GOOD_LEDGERS = sorted(p for p in GOOD_DIR.glob("*.yaml") if not p.name.endswith(".mutation.yaml"))
RESOLVED = GOOD_DIR / "order-capture-draft-L01-resolved.yaml"
INTERVIEW = REPO_ROOT / "examples" / "interviews" / "order-capture-draft-I01.yaml"
FINISHED_PACKET = REPO_ROOT / "examples" / "good" / "order-capture-pool-exhaustion.yaml"


@pytest.fixture(scope="module")
def schema() -> dict:
    return validate_pir_ledger.load_schema()


def _resolved() -> dict:
    return copy.deepcopy(yaml.safe_load(RESOLVED.read_text(encoding="utf-8")))


def _rules(findings: validate_pir_ledger.Findings) -> list[str]:
    return [f.rule for f in findings.items]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A repository-shaped tree holding the finished packet, the interview and the resolved ledger."""
    (tmp_path / "examples" / "good").mkdir(parents=True)
    (tmp_path / "examples" / "interviews").mkdir(parents=True)
    (tmp_path / "examples" / "draft").mkdir(parents=True)
    shutil.copy(FINISHED_PACKET, tmp_path / "examples" / "good" / FINISHED_PACKET.name)
    shutil.copy(INTERVIEW, tmp_path / "examples" / "interviews" / INTERVIEW.name)
    shutil.copy(
        REPO_ROOT / "examples" / "draft" / "order-capture-draft.yaml",
        tmp_path / "examples" / "draft" / "order-capture-draft.yaml",
    )
    return tmp_path


# ------------------------------------------------------------------------- committed corpus


@pytest.mark.parametrize("path", GOOD_LEDGERS, ids=[p.name for p in GOOD_LEDGERS])
def test_every_committed_ledger_is_clean(path: Path, schema: dict) -> None:
    ledger = yaml.safe_load(path.read_text(encoding="utf-8"))
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert findings.errors == [], [f.render() for f in findings.errors]
    assert findings.warnings == [], [f.render() for f in findings.warnings]


def test_there_are_committed_ledgers() -> None:
    assert len(GOOD_LEDGERS) >= 3, "open, partial and resolved states are each exercised"


def test_the_resolved_ledger_reports_its_external_references(schema: dict) -> None:
    findings = validate_pir_ledger.validate_ledger(_resolved(), schema)
    assert len(findings.external) == 2
    assert all(not ref.startswith(validate_pir_ledger.EXTERNAL_PREFIX) for ref in findings.external)


# ------------------------------------------------------------------------- path resolution


def test_paths_resolve_against_the_given_root(tree: Path, schema: dict) -> None:
    findings = validate_pir_ledger.validate_ledger(_resolved(), schema, repo_root=tree)
    assert "LEDGER-PATH-UNRESOLVED" not in _rules(findings), [f.render() for f in findings.items]
    empty = tree / "empty"
    empty.mkdir()
    findings = validate_pir_ledger.validate_ledger(_resolved(), schema, repo_root=empty)
    unresolved = [f for f in findings.items if f.rule == "LEDGER-PATH-UNRESOLVED"]
    assert {f.path for f in unresolved} == {"$.scope.packet", "$.scope.interview"}


def test_an_external_reference_is_reported_not_resolved(tree: Path, schema: dict) -> None:
    ledger = _resolved()
    ledger["scope"]["packet"] = "external:SRE/pirs/order-capture.yaml"
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert "LEDGER-PATH-UNRESOLVED" not in _rules(findings)
    assert any("SRE/pirs/order-capture.yaml" in ref for ref in findings.external)
    # With no packet to open, applied_to cannot be checked, and nothing pretends it was.
    assert "LEDGER-APPLIED-UNRESOLVED" not in _rules(findings)


def test_a_prose_answer_source_is_not_resolved(tree: Path, schema: dict) -> None:
    ledger = _resolved()
    ledger["questions"][0]["answer_source"] = "phone call with the on-call engineer, 2026-09-05"
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert "LEDGER-PATH-UNRESOLVED" not in _rules(findings)


def test_a_path_shaped_answer_source_must_resolve(tree: Path, schema: dict) -> None:
    ledger = _resolved()
    ledger["questions"][0]["answer_source"] = "docs/evidence/nope.md"
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert any(f.rule == "LEDGER-PATH-UNRESOLVED" and "answer_source" in f.path for f in findings.items)


# ------------------------------------------------------------------- held against the interview


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (lambda led: led["scope"].__setitem__("packet_id", "PIR-2026-9999"), "scope.packet_id"),
        (lambda led: led["scope"].__setitem__("round", 2), "scope.round"),
        (lambda led: led.__setitem__("id", "PIR-2026-0412-L02"), "does not pair"),
        (lambda led: led["questions"][0].__setitem__("blocking", False), "Q-001.blocking"),
        (lambda led: led["questions"][0].__setitem__("section", "summary"), "Q-001.section"),
        (
            # An id no interview reaches: the interview's own numbering grows when a rule is added.
            lambda led: led["questions"].append({**led["questions"][0], "id": "Q-999"}),
            "Q-999 is not a question",
        ),
    ],
    ids=["packet_id", "round", "id", "blocking", "section", "extra"],
)
def test_disagreement_with_the_interview_is_named(tree: Path, schema: dict, mutate, fragment: str) -> None:
    ledger = _resolved()
    mutate(ledger)
    ledger["finding_counts"] = validate_pir_ledger.expected_counts(ledger["questions"])
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    mismatches = [f.render() for f in findings.items if f.rule == "LEDGER-INTERVIEW-MISMATCH"]
    assert any(fragment in m for m in mismatches), [f.render() for f in findings.items]


def test_an_unloadable_interview_is_a_mismatch_not_a_pass(tree: Path, schema: dict) -> None:
    (tree / "examples" / "interviews" / INTERVIEW.name).write_text("id: nope\n", encoding="utf-8")
    findings = validate_pir_ledger.validate_ledger(_resolved(), schema, repo_root=tree)
    assert any(
        f.rule == "LEDGER-INTERVIEW-MISMATCH" and "could not be loaded" in f.message for f in findings.items
    )


# ------------------------------------------------------------------------ applied_to pointers


def test_applied_to_pointers_are_resolved_in_the_packet(tree: Path, schema: dict) -> None:
    ledger = _resolved()
    ledger["questions"][8]["applied_to"] = ["/five_whys/9", "/five_whys/1/whys/0/because"]
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    bad = [f for f in findings.items if f.rule == "LEDGER-APPLIED-UNRESOLVED"]
    assert len(bad) == 1 and "/five_whys/9" in bad[0].message and bad[0].path.endswith("applied_to[0]")


def test_answers_applied_to_the_draft_rather_than_the_finished_packet_are_caught(
    tree: Path, schema: dict
) -> None:
    """The resolved ledger's pointers name content the draft does not have yet."""
    ledger = _resolved()
    ledger["scope"]["packet"] = "examples/draft/order-capture-draft.yaml"
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert any(f.rule == "LEDGER-APPLIED-UNRESOLVED" and "/five_whys/1" in f.message for f in findings.items)


# -------------------------------------------------------------------------- named ownership


@pytest.mark.parametrize("value", validate_pir_ledger.GENERIC_ANSWERERS)
def test_every_generic_answerer_is_rejected(value: str, schema: dict) -> None:
    ledger = _resolved()
    ledger["questions"][0]["answered_by"] = value.title()
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert any(
        f.rule == "LEDGER-ANSWERER-GENERIC" and f.path == "$.questions[0].answered_by" for f in findings.items
    ), value


@pytest.mark.parametrize(
    "value", ["A. Example (Order Capture product owner)", "Observability COE", "Order Capture team"]
)
def test_a_named_person_or_team_is_accepted(value: str, schema: dict) -> None:
    ledger = _resolved()
    ledger["questions"][0]["answered_by"] = value
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert "LEDGER-ANSWERER-GENERIC" not in _rules(findings)


def test_a_deferral_to_a_role_is_rejected(schema: dict) -> None:
    ledger = yaml.safe_load((GOOD_DIR / "order-capture-draft-L01-partial.yaml").read_text(encoding="utf-8"))
    ledger["questions"][12]["deferral"]["owner"] = "the team"
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert any(f.rule == "LEDGER-ANSWERER-GENERIC" and "deferral.owner" in f.path for f in findings.items)


# ------------------------------------------------------------------------- status alignment


def test_partially_resolved_needs_both_settled_and_open(schema: dict) -> None:
    all_open = yaml.safe_load((GOOD_DIR / "order-capture-draft-L01-open.yaml").read_text(encoding="utf-8"))
    all_open["status"] = "PARTIALLY_RESOLVED"
    findings = validate_pir_ledger.validate_ledger(all_open, schema)
    assert any("no question is settled" in f.message for f in findings.items)
    none_open = _resolved()
    none_open["status"] = "PARTIALLY_RESOLVED"
    findings = validate_pir_ledger.validate_ledger(none_open, schema)
    assert any("no question is open" in f.message for f in findings.items)


# ------------------------------------------------------------ a RESOLVED ledger and its packet


def _still_failing(findings: validate_pir_ledger.Findings) -> set[str]:
    return {f.path for f in findings.items if f.rule == "LEDGER-RESOLVED-STILL-FAILING"}


def _write_packet(tree: Path, packet: dict) -> None:
    target = tree / "examples" / "good" / FINISHED_PACKET.name
    target.write_text(yaml.safe_dump(packet, sort_keys=False, allow_unicode=True), encoding="utf-8")


def test_a_resolved_ledger_whose_packet_still_fails_names_every_answer_that_did_not_land(
    tree: Path, schema: dict
) -> None:
    """The draft still fails every blocking rule the sixteen blocking questions were asked about:
    every pointer the ledger records could resolve and it would still not be RESOLVED. The four
    advisory questions' rules only warn, and a warning is not a failure."""
    ledger = _resolved()
    ledger["scope"]["packet"] = "examples/draft/order-capture-draft.yaml"
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    blocking = {f"$.questions[{i}]" for i, q in enumerate(ledger["questions"]) if q["blocking"]}
    assert len(blocking) == 16
    assert _still_failing(findings) == blocking


def test_an_advisory_warning_that_remains_is_not_a_failure(tree: Path, schema: dict) -> None:
    """With no diagnosis row the finished packet still passes, warning PIR-TIMELINE-NO-DIAGNOSIS; Q-002
    asked about it. The gate passes, so the ledger is not failing; the review faces the warning."""
    packet = yaml.safe_load(FINISHED_PACKET.read_text(encoding="utf-8"))
    for row in packet["timeline"]:
        if row.get("phase") == "diagnosis":
            row["phase"] = "detection"
    _write_packet(tree, packet)
    findings = validate_pir_ledger.validate_ledger(_resolved(), schema, repo_root=tree)
    assert _still_failing(findings) == set(), [f.render() for f in findings.items]


@pytest.mark.parametrize("applied_to", [["key_timings/time_to_detect_minutes"], "/timeline/5", {"a": 1}])
def test_a_malformed_pointer_is_a_finding_not_a_crash(tree: Path, schema: dict, applied_to) -> None:
    ledger = _resolved()
    ledger["questions"][0]["applied_to"] = applied_to
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert {"LEDGER-APPLIED-UNRESOLVED", "LEDGER-SCHEMA"} & set(_rules(findings))


def test_a_settled_question_with_a_malformed_rule_is_not_a_crash(tree: Path, schema: dict) -> None:
    ledger = _resolved()
    ledger["scope"]["packet"] = "examples/draft/order-capture-draft.yaml"
    ledger["questions"][0].update(status="waived", waiver={"reason": "x"}, rule=["PIR-TIMINGS-DECLARED"])
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert "LEDGER-SCHEMA" in _rules(findings)


def test_the_finished_packet_satisfies_its_resolved_ledger(tree: Path, schema: dict) -> None:
    findings = validate_pir_ledger.validate_ledger(_resolved(), schema, repo_root=tree)
    assert _still_failing(findings) == set()


def test_only_a_resolved_ledger_is_held_to_the_packet_gate(tree: Path, schema: dict) -> None:
    """A ledger part-way through is expected to name a packet that still fails."""
    ledger = _resolved()
    ledger["scope"]["packet"] = "examples/draft/order-capture-draft.yaml"
    ledger["status"] = "PARTIALLY_RESOLVED"
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert _still_failing(findings) == set()


@pytest.mark.parametrize(
    ("q8_waived", "charged"),
    [(True, set()), (False, {"$.questions[6]", "$.questions[7]"})],
    ids=["q8-waived", "q8-answered"],
)
def test_a_finding_a_settled_question_accounts_for_is_not_charged_to_an_answer(
    tree: Path, schema: dict, q8_waived: bool, charged: set[str]
) -> None:
    """Q-007 and Q-008 share PIR-MISSED-AREAS. With the remediation entry gone the rule fires once: a
    waived Q-008 accounts for it, so the answered Q-007 is not charged; an answered Q-008 cannot, and
    then neither answer can say which of them landed."""
    packet = yaml.safe_load(FINISHED_PACKET.read_text(encoding="utf-8"))
    del packet["response_analysis"]["missed"][2]
    _write_packet(tree, packet)
    ledger = _resolved()
    q8 = ledger["questions"][7]
    if q8_waived:
        q8.update(
            status="waived",
            waiver={"reason": "Remediation was a single rollback; the owner records nothing slowed it."},
            applied_to=[],
        )
    else:
        q8["applied_to"] = ["/response_analysis/missed/1"]
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert _still_failing(findings) == charged, [f.render() for f in findings.items]


@pytest.mark.parametrize("text", ["{unclosed", "- a\n- list\n", ""], ids=["broken", "list", "empty"])
def test_a_packet_that_cannot_be_read_is_a_finding_not_a_crash(tree: Path, schema: dict, text: str) -> None:
    (tree / "examples" / "good" / FINISHED_PACKET.name).write_text(text, encoding="utf-8")
    findings = validate_pir_ledger.validate_ledger(_resolved(), schema, repo_root=tree)
    assert any(
        f.rule == "LEDGER-APPLIED-UNRESOLVED" and "could not be loaded" in f.message for f in findings.errors
    ), [f.render() for f in findings.items]


# -------------------------------------------------------------- where an answer says it went


@pytest.mark.parametrize("pointer", ["", "/key_timings", "/timeline", "/document_control"])
def test_a_pointer_to_the_whole_packet_or_a_whole_section_is_a_warning(
    tree: Path, schema: dict, pointer: str
) -> None:
    ledger = _resolved()
    ledger["questions"][0]["applied_to"] = [pointer]
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert [f.path for f in findings.warnings if f.rule == "LEDGER-APPLIED-CONTAINER"] == [
        "$.questions[0].applied_to[0]"
    ]
    assert not [f for f in findings.errors if f.rule.startswith("LEDGER-APPLIED")]


@pytest.mark.parametrize(
    "pointer", ["/summary", "/timeline/5", "/five_whys/1", "/key_timings/time_to_detect_minutes"]
)
def test_a_field_or_an_entry_is_where_an_answer_lands(tree: Path, schema: dict, pointer: str) -> None:
    ledger = _resolved()
    ledger["questions"][0]["applied_to"] = [pointer]
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert "LEDGER-APPLIED-CONTAINER" not in _rules(findings)


def test_an_answer_applied_only_outside_its_section_is_a_warning(tree: Path, schema: dict) -> None:
    ledger = _resolved()
    for question in ledger["questions"]:
        question["applied_to"] = ["/id"]
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    elsewhere = [f for f in findings.items if f.rule == "LEDGER-APPLIED-ELSEWHERE"]
    assert {f.path for f in elsewhere} == {f"$.questions[{i}].applied_to" for i in range(20)}
    assert all(f.severity == validate_pir_ledger.WARNING for f in elsewhere)


def test_an_answer_that_also_reaches_a_neighbouring_section_is_not_elsewhere(
    tree: Path, schema: dict
) -> None:
    """The committed Q-011 is asked about five_whys and also adds a channel of inquiry."""
    ledger = _resolved()
    assert ledger["questions"][10]["applied_to"][0].startswith("/response_analysis/")
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert "LEDGER-APPLIED-ELSEWHERE" not in _rules(findings)
    ledger["questions"][10]["applied_to"] = ledger["questions"][10]["applied_to"][:1]
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert [f.path for f in findings.items if f.rule == "LEDGER-APPLIED-ELSEWHERE"] == [
        "$.questions[10].applied_to"
    ]


# ------------------------------------------------------------------------- when it was answered


@pytest.mark.parametrize(
    "answered_at",
    ["1999-01-01", "2026-09-01", "2026-09-03T09:11:00+10:00", "2026-09-02T23:11:00Z"],
    ids=["1999", "the-day-before-everywhere", "a-minute-before", "a-minute-before-in-utc"],
)
def test_an_answer_given_before_the_incident_began_is_refused(
    tree: Path, schema: dict, answered_at: str
) -> None:
    """The finished packet's impact start is 2026-09-03T09:12:00+10:00, which is 2026-09-02 in UTC: a
    bare date is refused only when it was before the incident on every clock."""
    ledger = _resolved()
    ledger["questions"][0]["answered_at"] = answered_at
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert [f.path for f in findings.errors if f.rule == "LEDGER-DATE-INVALID"] == [
        "$.questions[0].answered_at"
    ]


@pytest.mark.parametrize(
    "answered_at",
    ["2026-09-03", "2026-09-02", "2026-09-03T09:12:00+10:00", "2026-09-02T23:30:00Z", "2026-09-05"],
    ids=["the-day-itself", "the-day-it-began-in-utc", "the-instant-itself", "after-in-utc", "two-days-later"],
)
def test_an_answer_given_once_the_incident_began_is_accepted(
    tree: Path, schema: dict, answered_at: str
) -> None:
    ledger = _resolved()
    ledger["questions"][0]["answered_at"] = answered_at
    findings = validate_pir_ledger.validate_ledger(ledger, schema, repo_root=tree)
    assert "LEDGER-DATE-INVALID" not in _rules(findings)


# ------------------------------------------------------------------------ blameless answers


@pytest.mark.parametrize(
    ("place", "path"),
    [
        (lambda led, t: led["questions"][0].__setitem__("answer", t), "$.questions[0].answer"),
        (lambda led, t: led["questions"][0].__setitem__("notes", [t]), "$.questions[0].notes[0]"),
        (lambda led, t: led.__setitem__("notes", [t]), "$.notes[0]"),
        (
            lambda led, t: led["questions"][4].update(status="waived", waiver={"reason": t}, applied_to=[]),
            "$.questions[4].waiver.reason",
        ),
    ],
    ids=["answer", "question-note", "ledger-note", "waiver-reason"],
)
def test_blame_in_what_people_said_is_refused(schema: dict, place, path: str) -> None:
    ledger = _resolved()
    place(ledger, "The rollback was slow because of human error on the release desk.")
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert path in {f.path for f in findings.errors if f.rule == "LEDGER-BLAME-LANGUAGE"}


def test_a_deferral_reason_is_held_to_the_lexicon_too(schema: dict) -> None:
    ledger = yaml.safe_load((GOOD_DIR / "order-capture-draft-L01-partial.yaml").read_text(encoding="utf-8"))
    ledger["questions"][12]["deferral"]["reason"] = "Waiting on the engineer who was careless with the query."
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert [f.path for f in findings.errors if f.rule == "LEDGER-BLAME-LANGUAGE"] == [
        "$.questions[12].deferral.reason"
    ]


def test_the_interviews_own_question_text_is_not_the_answerers_words(schema: dict) -> None:
    """The question is the interview's text, held to the interview, not to the lexicon here."""
    ledger = _resolved()
    ledger["questions"][0]["question"] = "Was this human error?"
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert "LEDGER-BLAME-LANGUAGE" not in _rules(findings)


# ----------------------------------------------------------------------------------- the CLI


def test_cli_passes_good_and_fails_bad(tmp_path: Path, capsys) -> None:
    assert validate_pir_ledger.main([str(RESOLVED)]) == 0
    assert "2 external reference(s)" in capsys.readouterr().out
    bad = _resolved()
    bad["finding_counts"]["open"] = 5
    bad_path = tmp_path / "bad.yaml"
    bad_path.write_text(yaml.safe_dump(bad, sort_keys=False), encoding="utf-8")
    assert validate_pir_ledger.main([str(bad_path)]) == 1
    assert "LEDGER-COUNTS" in capsys.readouterr().out


def test_cli_reports_an_unreadable_ledger(tmp_path: Path, capsys) -> None:
    unreadable = tmp_path / "x.yaml"
    unreadable.write_text("- not\n- a\n- ledger\n", encoding="utf-8")
    assert validate_pir_ledger.main([str(unreadable)]) == 1
    assert "could not be read" in capsys.readouterr().out


def test_cli_honours_repo_root(tree: Path, capsys) -> None:
    empty = tree / "empty"
    empty.mkdir()
    assert validate_pir_ledger.main([str(RESOLVED), "--repo-root", str(empty)]) == 1
    assert "LEDGER-PATH-UNRESOLVED" in capsys.readouterr().out
    assert validate_pir_ledger.main([str(RESOLVED), "--repo-root", str(tree)]) == 0
