# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""A reviewer-findings artifact says what it counted, about the packet it names.

Each `REVIEW-` rule is proven by its fixture (the parametrised test in test_validator_rules.py
covers those by rule id). What is added here is the cross-file half against trees built under
tmp_path, and the two couplings new to this repo: gate evidence is recomputed when the packet
is unchanged, and a review cannot pass a packet the gate rejects.
"""

from __future__ import annotations

import copy
import json
import shutil
import time
from pathlib import Path

import pytest
import validate_pir
import validate_pir_review
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
GOOD_DIR = REPO_ROOT / "examples" / "reviews" / "good"
GOOD_REVIEWS = sorted(GOOD_DIR.glob("*.json"))
GO_REVIEW = GOOD_DIR / "order-capture-go-review.json"
READINESS = GOOD_DIR / "order-capture-draft-readiness.json"
FINISHED = REPO_ROOT / "examples" / "good" / "order-capture-pool-exhaustion.yaml"
DRAFT = REPO_ROOT / "examples" / "draft" / "order-capture-draft.yaml"


@pytest.fixture(scope="module")
def schema() -> dict:
    return validate_pir_review.load_schema()


def _go() -> dict:
    return copy.deepcopy(json.loads(GO_REVIEW.read_text(encoding="utf-8")))


def _rules(findings: validate_pir_review.Findings) -> list[str]:
    return [f.rule for f in findings.items]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A repository shaped like this one: the packet under pirs/, the ledger where the review cites it."""
    (tmp_path / "pirs").mkdir()
    (tmp_path / "examples" / "ledgers" / "good").mkdir(parents=True)
    (tmp_path / "examples" / "good").mkdir(parents=True)
    shutil.copy(FINISHED, tmp_path / "pirs" / "order-capture.yaml")
    shutil.copy(FINISHED, tmp_path / "examples" / "good" / FINISHED.name)
    shutil.copy(
        REPO_ROOT / "examples" / "ledgers" / "good" / "order-capture-draft-L01-resolved.yaml",
        tmp_path / "examples" / "ledgers" / "good" / "order-capture-draft-L01-resolved.yaml",
    )
    return tmp_path


# ------------------------------------------------------------------------- committed corpus


@pytest.mark.parametrize("path", GOOD_REVIEWS, ids=[p.name for p in GOOD_REVIEWS])
def test_every_committed_review_is_clean(path: Path, schema: dict) -> None:
    review = json.loads(path.read_text(encoding="utf-8"))
    findings = validate_pir_review.validate_review(review, schema, REPO_ROOT, path)
    assert findings.errors == [], [f.render() for f in findings.errors]
    assert findings.warnings == [], [f.render() for f in findings.warnings]


def test_committed_reviews_are_current_not_stale() -> None:
    """A stale revision is only a warning, so the examples must be shown to be current on purpose."""
    for path, packet in ((GO_REVIEW, FINISHED), (READINESS, DRAFT)):
        review = json.loads(path.read_text(encoding="utf-8"))
        assert review["subject"]["revision"] == validate_pir_review.packet_digest(packet), (
            f"{path.name} reviews bytes the packet no longer has; regenerate its subject and gate_evidence "
            f"from tools/render_pir_review_scaffold.py"
        )


def test_the_readiness_review_fails_because_the_gate_fails() -> None:
    review = json.loads(READINESS.read_text(encoding="utf-8"))
    assert review["gate_evidence"]["validator_status"] == "FAIL"
    assert review["status"] == "FAIL"
    # Measured, not typed: the recorded count is what the validator says about the draft today.
    draft = validate_pir.load_document(REPO_ROOT / review["subject"]["path"])
    fresh = validate_pir_review.gate_evidence_for(draft)
    assert review["gate_evidence"]["error_count"] == fresh["error_count"] > 0


# ------------------------------------------------------------------------- derived fields


def test_status_is_derived_from_the_findings() -> None:
    assert validate_pir_review.expected_status([]) == "PASS"
    blocker = {"severity": "blocker"}
    waived = {"severity": "blocker", "waiver": {"by": "x", "reason": "accepted residual risk"}}
    info = {"severity": "info"}
    assert validate_pir_review.expected_status([blocker, info]) == "FAIL"
    assert validate_pir_review.expected_status([waived, info]) == "PASS_WITH_WAIVERS"
    assert validate_pir_review.expected_status([waived, blocker]) == "FAIL"
    assert validate_pir_review.expected_counts([waived, blocker, info]) == {
        "blocker_count": 2,
        "non_blocker_count": 1,
        "waiver_count": 1,
    }


def test_a_waived_blocker_passes_with_waivers(schema: dict) -> None:
    review = _go()
    review["findings"][0]["severity"] = "blocker"
    review["findings"][0]["waiver"] = {
        "by": "GO, Digital Channels",
        "reason": "Accepted as residual risk for this review.",
    }
    review["status"] = "PASS_WITH_WAIVERS"
    review["blocker_count"], review["non_blocker_count"], review["waiver_count"] = 1, 1, 1
    findings = validate_pir_review.validate_review(review, schema)
    assert findings.errors == [], [f.render() for f in findings.errors]


# ------------------------------------------------------------------------ subject and gate


def _readiness() -> dict:
    return copy.deepcopy(json.loads(READINESS.read_text(encoding="utf-8")))


def test_gate_evidence_is_recomputed_only_while_the_revision_is_current(schema: dict) -> None:
    review = _readiness()
    review["gate_evidence"]["error_count"] = 3
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-GATE-EVIDENCE" in _rules(findings)
    review["subject"]["revision"] = "packet-sha256:" + "f" * 64
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-GATE-EVIDENCE" not in _rules(findings)
    assert [f.rule for f in findings.warnings] == ["REVIEW-SUBJECT-STALE"]
    assert findings.errors == [], "a stale FAIL review is history, not an error"


@pytest.mark.parametrize("status", ["PASS", "PASS_WITH_WAIVERS"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("revision", None),
        ("revision", "packet-sha256:" + "f" * 64),
        ("path", "external:SRE/pirs/order-capture.yaml"),
    ],
    ids=["null-revision", "stale-revision", "external-subject"],
)
def test_a_passing_review_must_be_verifiable(
    schema: dict, status: str, field: str, value: str | None
) -> None:
    """A pass nothing here can verify is an error, reported once."""
    review = _go()
    review["status"] = status
    if status == "PASS_WITH_WAIVERS":
        review["findings"][0]["waiver"] = {
            "by": "GO, Digital Channels",
            "reason": "Accepted as residual risk.",
        }
        review["waiver_count"] = 1
    review["subject"][field] = value
    findings = validate_pir_review.validate_review(review, schema)
    assert [f.rule for f in findings.errors] == ["REVIEW-PASS-UNVERIFIED"], [
        f.render() for f in findings.items
    ]
    assert "REVIEW-SUBJECT-STALE" not in _rules(findings)


@pytest.mark.parametrize(
    ("field", "value"),
    [("revision", None), ("path", "external:SRE/pirs/order-capture-draft.yaml")],
    ids=["null-revision", "external-subject"],
)
def test_a_failing_review_without_a_verifiable_subject_is_honest_history(
    schema: dict, field: str, value: str | None
) -> None:
    review = _readiness()
    review["subject"][field] = value
    review["gate_evidence"]["warning_count"] = 7
    findings = validate_pir_review.validate_review(review, schema)
    assert findings.items == [], [f.render() for f in findings.items]


def test_a_review_cannot_pass_a_packet_the_gate_rejects(schema: dict) -> None:
    review = json.loads(READINESS.read_text(encoding="utf-8"))
    for finding in review["findings"]:
        finding["severity"] = "info"
    review["status"], review["blocker_count"], review["non_blocker_count"] = "PASS", 0, 3
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-GATE-FAIL-PASSED" in _rules(findings)


def test_external_subject_is_reported_not_resolved(tree: Path, schema: dict) -> None:
    review = _readiness()
    review["subject"]["path"] = "external:SRE/pirs/order-capture.yaml"
    findings = validate_pir_review.validate_review(review, schema, repo_root=tree)
    assert "REVIEW-SUBJECT-UNRESOLVED" not in _rules(findings)
    assert any("SRE/pirs/order-capture.yaml" in ref for ref in findings.external)


# ---------------------------------------------------------------------------------- filing


def test_filing_under_reviews_binds_the_subject_to_the_stem(tree: Path, schema: dict) -> None:
    review = _go()
    artifact = tree / "reviews" / "order-capture" / "20260912T090000Z-pir-reviewer.json"
    findings = validate_pir_review.validate_review(review, schema, tree, artifact)
    misfiled = [f for f in findings.items if f.rule == "REVIEW-FILING"]
    assert misfiled and "pirs/order-capture.yaml" in misfiled[0].message
    review["subject"]["path"] = "pirs/order-capture.yaml"
    findings = validate_pir_review.validate_review(review, schema, tree, artifact)
    assert "REVIEW-FILING" not in _rules(findings), [f.render() for f in findings.items]
    badly_named = tree / "reviews" / "order-capture" / "notes.json"
    findings = validate_pir_review.validate_review(review, schema, tree, badly_named)
    assert any(f.rule == "REVIEW-FILING" and "not named" in f.message for f in findings.items)


def test_artifacts_outside_reviews_are_not_filing_checked(tree: Path, schema: dict) -> None:
    findings = validate_pir_review.validate_review(_go(), schema, tree, tree / "scratch" / "x.json")
    assert "REVIEW-FILING" not in _rules(findings)


# --------------------------------------------------------------- who waives, and in whose words


def _waive_first(review: dict, by: str, reason: str = "Accepted for the GO review on 2026-09-12.") -> None:
    review["findings"][0]["severity"] = "blocker"
    review["findings"][0]["waiver"] = {"by": by, "reason": reason}
    review.update(status="PASS_WITH_WAIVERS", blocker_count=1, non_blocker_count=1, waiver_count=1)


@pytest.mark.parametrize(
    "by",
    [
        "pir-reviewer",
        "PIR Reviewer",
        "pir_reviewer (persona)",
        "\uff50\uff49\uff52-reviewer",
        "agent_pir_reviewer",
        "pir\u2010reviewer",
        "pir\u200breviewer",
        "pir.reviewer",
        "the pir-reviewers",
    ],
)
def test_the_reviewer_persona_cannot_accept_a_risk_it_found(schema: dict, by: str) -> None:
    review = _go()
    _waive_first(review, by)
    findings = validate_pir_review.validate_review(review, schema)
    assert [f.path for f in findings.errors if f.rule == "REVIEW-WAIVER-PARTY"] == ["$.findings[0].waiver.by"]


@pytest.mark.parametrize("by", ["GO, Digital Channels", "A. Example (Order Capture product owner)"])
def test_a_named_person_or_team_may_accept_a_waived_risk(schema: dict, by: str) -> None:
    review = _go()
    _waive_first(review, by)
    findings = validate_pir_review.validate_review(review, schema)
    assert not {"REVIEW-WAIVER-PARTY", "REVIEW-PARTY-PLACEHOLDER"} & set(_rules(findings))


@pytest.mark.parametrize(
    ("place", "path"),
    [
        (lambda r: r.__setitem__("summary", "To be written later - TBD."), "$.summary"),
        (lambda r: r["coverage"].__setitem__("timeline", "Checked ??? rows."), "$.coverage.timeline"),
        (lambda r: r["findings"][0].__setitem__("rationale", "TODO: rationale"), "$.findings[0].rationale"),
        (
            lambda r: r["findings"][0].__setitem__("required_fix", "HUMAN_CONFIRM the fix"),
            "$.findings[0].required_fix",
        ),
        (lambda r: r.__setitem__("notes", ["Follow-up to be decided."]), "$.notes[0]"),
        (
            lambda r: _waive_first(r, "GO, Digital Channels", "TBD - reason to follow"),
            "$.findings[0].waiver.reason",
        ),
    ],
    ids=["summary", "coverage", "rationale", "required_fix", "notes", "waiver-reason"],
)
def test_the_reviewers_own_words_are_finished(schema: dict, place, path: str) -> None:
    review = _go()
    place(review)
    findings = validate_pir_review.validate_review(review, schema)
    assert path in {f.path for f in findings.errors if f.rule == "REVIEW-PLACEHOLDER-TEXT"}


def test_evidence_may_quote_the_packets_own_placeholder(schema: dict) -> None:
    """The committed readiness review reports the draft's "Owner TBD": that is the finding, not a gap
    in the review."""
    review = json.loads(READINESS.read_text(encoding="utf-8"))
    assert "TBD" in review["findings"][1]["evidence"]
    findings = validate_pir_review.validate_review(review, schema, REPO_ROOT, READINESS)
    assert "REVIEW-PLACEHOLDER-TEXT" not in _rules(findings)


def test_a_sentinel_left_in_is_reported_once(schema: dict) -> None:
    review = _go()
    review["summary"] = validate_pir_review.JUDGEMENT
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-SENTINEL" in _rules(findings) and "REVIEW-PLACEHOLDER-TEXT" not in _rules(findings)


@pytest.mark.parametrize(
    "text",
    [
        "ASSESSOR JUDGEMENT NEEDED",
        "JUDGEMENT_REQUIRED here",
        "<judgement here>",
        "ASSESSOR_JUDGEMENT_REQ.",
        "Assessor-Judgment-Required",
        "< your judgement >",
    ],
)
def test_the_sentinel_is_caught_however_it_is_retyped(schema: dict, text: str) -> None:
    review = _go()
    review["summary"] = text
    findings = validate_pir_review.validate_review(review, schema)
    assert "$.summary" in {f.path for f in findings.errors if f.rule == "REVIEW-SENTINEL"}


@pytest.mark.parametrize(
    "text",
    [
        "ASSESSOR_" + chr(0x200B) + "JUDGEMENT_REQUIRED",
        "ASSESSOR_JUDGEM" + chr(0x0415) + "NT_REQUIRED",
        "ASSESSOR_JUDGEMENT_REQU" + chr(0x200E) + "IRED",
    ],
)
def test_a_sentinel_hidden_by_folding_is_still_the_sentinel(schema: dict, text: str) -> None:
    """Read through the packet validator's folding: reported as the sentinel, once, not as placeholder text."""
    review = _go()
    review["summary"] = text
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-SENTINEL" in _rules(findings) and "REVIEW-PLACEHOLDER-TEXT" not in _rules(findings)


@pytest.mark.parametrize(
    "text",
    [
        "The GO review's judgement is needed on the rollout date, and is recorded in FIND-002.",
        "Two requirements were judged against the deck.",
        "No further judgement needed: the timeline already proves the hypothesis order.",
        "The judgment required here is whether the alert threshold change prevents recurrence; it does.",
        "Error rate < 1% after rollback, so my judgement is the figure is adequate; p99 > 200 ms only at peak.",
    ],
)
def test_prose_about_judgement_is_not_the_sentinel(schema: dict, text: str) -> None:
    review = _go()
    review["summary"] = text
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-SENTINEL" not in _rules(findings)


def test_a_long_string_is_scanned_for_the_sentinel_in_linear_time(schema: dict) -> None:
    review = _go()
    review["findings"][0]["rationale"] = "<" + "judgement " * 100_000
    started = time.perf_counter()
    validate_pir_review.validate_review(review, schema)
    assert time.perf_counter() - started < 5


# ------------------------------------------------------------- what a passing review must face


def _warned_tree(tree: Path) -> tuple[dict, str]:
    """pirs/order-capture.yaml with exactly one warning (PIR-METRIC-AVERAGE) and no error, and a GO
    review of it whose subject and gate evidence are current."""
    packet = yaml.safe_load(FINISHED.read_text(encoding="utf-8"))
    packet["metrics"]["summary"][0]["metric"] = "average error rate"
    target = tree / "pirs" / "order-capture.yaml"
    target.write_text(yaml.safe_dump(packet, sort_keys=False, allow_unicode=True), encoding="utf-8")
    review = _go()
    review["subject"]["path"] = "pirs/order-capture.yaml"
    review["subject"]["revision"] = validate_pir_review.packet_digest(target)
    review["gate_evidence"] = validate_pir_review.gate_evidence_for(packet)
    assert review["gate_evidence"]["validator_status"] == "PASS"
    assert review["gate_evidence"]["rule_ids"] == ["PIR-METRIC-AVERAGE"]
    return review, "PIR-METRIC-AVERAGE"


def test_a_passing_review_silent_on_a_warning_is_refused(tree: Path, schema: dict) -> None:
    review, _ = _warned_tree(tree)
    findings = validate_pir_review.validate_review(review, schema, tree)
    assert [f.rule for f in findings.errors] == ["REVIEW-WARNING-UNADDRESSED"], [
        f.render() for f in findings.items
    ]


@pytest.mark.parametrize(
    "address",
    [
        lambda r, rule: r["findings"][0].__setitem__("rule", rule),
        lambda r, rule: r["coverage"].__setitem__(
            "metrics", f"{rule}: the average is the only figure the dashboard keeps; p99 recorded in FIG-1."
        ),
        lambda r, rule: r["findings"][1].__setitem__(
            "rationale", f"Also covers {rule}, which the GO review weighs."
        ),
    ],
    ids=["finding-rule", "coverage", "finding-prose"],
)
def test_a_warning_named_in_a_finding_or_coverage_is_addressed(tree: Path, schema: dict, address) -> None:
    review, rule = _warned_tree(tree)
    address(review, rule)
    findings = validate_pir_review.validate_review(review, schema, tree)
    assert "REVIEW-WARNING-UNADDRESSED" not in _rules(findings), [f.render() for f in findings.items]


def test_a_rule_id_inside_a_longer_id_is_not_a_citation(tree: Path, schema: dict) -> None:
    review, rule = _warned_tree(tree)
    review["coverage"]["metrics"] = f"Checked {rule}-X and nothing else."
    findings = validate_pir_review.validate_review(review, schema, tree)
    assert "REVIEW-WARNING-UNADDRESSED" in _rules(findings)


def test_a_stale_pass_is_unverified_not_also_unaddressed(tree: Path, schema: dict) -> None:
    """The warnings of bytes the review did not see are not the review's to have addressed."""
    review, _ = _warned_tree(tree)
    review["subject"]["revision"] = validate_pir_review.packet_digest(FINISHED)
    findings = validate_pir_review.validate_review(review, schema, tree)
    assert "REVIEW-PASS-UNVERIFIED" in _rules(findings)
    assert "REVIEW-WARNING-UNADDRESSED" not in _rules(findings)


def test_a_failing_review_need_not_address_warnings(tree: Path, schema: dict) -> None:
    review, _ = _warned_tree(tree)
    review["findings"][0]["severity"] = "blocker"
    review.update(status="FAIL", blocker_count=1, non_blocker_count=1)
    findings = validate_pir_review.validate_review(review, schema, tree)
    assert "REVIEW-WARNING-UNADDRESSED" not in _rules(findings)


@pytest.mark.parametrize(
    "ledger", ["order-capture-draft-L01-open.yaml", "order-capture-draft-L01-partial.yaml"]
)
def test_a_passing_review_resting_on_an_unsettled_ledger_is_a_warning(
    tree: Path, schema: dict, ledger: str
) -> None:
    shutil.copy(
        REPO_ROOT / "examples" / "ledgers" / "good" / ledger, tree / "examples" / "ledgers" / "good" / ledger
    )
    review = _go()
    review["clarification_ledgers"] = [f"examples/ledgers/good/{ledger}"]
    findings = validate_pir_review.validate_review(review, schema, tree)
    assert [f.path for f in findings.warnings if f.rule == "REVIEW-LEDGER-OPEN"] == [
        "$.clarification_ledgers[0]"
    ]
    assert not findings.errors, [f.render() for f in findings.errors]


def test_an_unreadable_ledger_is_a_finding(tree: Path, schema: dict) -> None:
    ledger = tree / "examples" / "ledgers" / "good" / "order-capture-draft-L01-resolved.yaml"
    ledger.write_text("- not\n- a ledger\n", encoding="utf-8")
    findings = validate_pir_review.validate_review(_go(), schema, tree)
    assert any(
        f.rule == "REVIEW-LEDGER-UNRESOLVED" and "could not be read" in f.message for f in findings.errors
    )


def test_filing_binds_the_stem_even_when_its_packet_is_absent(tree: Path, schema: dict) -> None:
    artifact = tree / "reviews" / "nonexistent" / "20260912T090000Z-pir-reviewer.json"
    findings = validate_pir_review.validate_review(_go(), schema, tree, artifact)
    assert any(f.rule == "REVIEW-FILING" and "pirs/nonexistent.yaml" in f.message for f in findings.items)


# ----------------------------------------------------------------------------------- the CLI


def test_cli_passes_good_and_fails_bad(tmp_path: Path, capsys) -> None:
    assert validate_pir_review.main([str(GO_REVIEW)]) == 0
    bad = _go()
    bad["blocker_count"] = 4
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps(bad), encoding="utf-8")
    assert validate_pir_review.main([str(bad_path)]) == 1
    assert "REVIEW-COUNTS" in capsys.readouterr().out


def test_cli_reports_an_unreadable_review(tmp_path: Path, capsys) -> None:
    unreadable = tmp_path / "x.json"
    unreadable.write_text("[1, 2]", encoding="utf-8")
    assert validate_pir_review.main([str(unreadable)]) == 1
    assert "could not be read" in capsys.readouterr().out


def test_the_readiness_summary_states_the_gaps_the_gate_measures() -> None:
    """Its prose counts went stale once (15 across nine, after the gate measured 16 across eight); measure them."""
    words = dict(
        enumerate(
            [
                "zero",
                "one",
                "two",
                "three",
                "four",
                "five",
                "six",
                "seven",
                "eight",
                "nine",
                "ten",
                "eleven",
                "twelve",
            ]
        )
    )
    findings = validate_pir.validate_packet(
        validate_pir.load_document(DRAFT),
        validate_pir.load_schema(),
        validate_pir.blame_patterns(),
        validate_pir.vague_action_patterns(),
    )
    sections = len({f.section for f in findings.errors})
    summary = _readiness()["summary"]
    assert f"{len(findings.errors)} blocking gaps across {words[sections]} sections" in summary, summary


# ------------------------------------------------ a review may not be ahead of its packet

STAGES = ("readiness", "team", "go", "exec_go")
STATUSES = ("draft", "in_team_review", "in_go_review", "published")
#: Owner, 2026-10-22: the least advanced status each stage can be held at; later is allowed.
AHEAD = {
    ("team", "draft"),
    ("go", "draft"),
    ("go", "in_team_review"),
    ("exec_go", "draft"),
    ("exec_go", "in_team_review"),
}


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("stage", STAGES)
def test_the_stage_status_table(tmp_path: Path, stage: str, status: str) -> None:
    packet = validate_pir.load_document(REPO_ROOT / "examples" / "draft" / "order-capture-draft.yaml")
    packet["status"] = status
    (tmp_path / "pirs").mkdir()
    (tmp_path / "pirs" / "order-capture-draft.yaml").write_text(json.dumps(packet), encoding="utf-8")
    review = json.loads(
        (REPO_ROOT / "examples" / "reviews" / "good" / "order-capture-draft-readiness.json").read_text(
            encoding="utf-8"
        )
    )
    review["review_stage"] = stage
    review["subject"]["path"] = "pirs/order-capture-draft.yaml"
    review["clarification_ledgers"] = []
    findings = validate_pir_review.validate_review(review, validate_pir_review.load_schema(), tmp_path)
    assert ("REVIEW-STAGE-AHEAD" in _rules(findings)) == ((stage, status) in AHEAD), (stage, status)


def test_the_table_covers_every_stage_and_status() -> None:
    schema = json.loads((REPO_ROOT / "schemas" / "pir-review.schema.json").read_text(encoding="utf-8"))
    assert tuple(schema["properties"]["review_stage"]["enum"]) == STAGES
    packet_schema = json.loads((REPO_ROOT / "schemas" / "pir-packet.schema.json").read_text(encoding="utf-8"))
    assert (
        tuple(packet_schema["properties"]["status"]["enum"])
        == validate_pir_review.PACKET_STATUS_ORDER
        == STATUSES
    )
    assert set(validate_pir_review.STAGE_NEEDS_STATUS) == set(STAGES)


# ------------------------------------------------------------- one recorded judgement per item


def test_the_items_of_the_worked_packets_are_enumerated_in_checklist_order() -> None:
    finished = validate_pir_review.review_items(validate_pir.load_document(FINISHED))
    assert len(finished) == 26
    assert [item.key for item in finished][:3] == [
        "/summary",
        "/customer_impact",
        "/response_analysis/missed/0",
    ]
    assert [item.key for item in finished][-3:] == ["/review/stages/0", "/review/stages/1", "Q-001"]
    assert finished[6] == validate_pir_review.Item(
        "RC-A", "five_whys_chain", "$.five_whys[0]", "/five_whys/0"
    )
    assert [item.kind for item in finished[2:6]] == ["missed_area"] * 4
    assert finished[-1].path == "$.review.open_questions[0]"
    assert [item.kind for item in finished].count("action_item") == 7
    draft = validate_pir_review.review_items(validate_pir.load_document(DRAFT))
    assert [item.key for item in draft] == [
        "/summary",
        "/customer_impact",
        "/response_analysis/missed/0",
        "RC-A",
        "LL-1",
        "CA-1",
        "AI-1",
    ]


def test_an_item_without_a_usable_id_is_keyed_by_its_pointer() -> None:
    """A duplicate id, a non-string id and a non-mapping entry are the gate's findings; the item set
    stays well defined so the review can still record a judgement on each."""
    packet = validate_pir.load_document(FINISHED)
    packet["action_items"][1]["id"] = "AI-1"
    packet["lessons"][2]["id"] = 3
    packet["corrective_actions"].append("not an item")
    keys = [item.key for item in validate_pir_review.review_items(packet)]
    assert "/action_items/1" in keys and keys.count("AI-1") == 1
    assert "/lessons/2" in keys
    assert "/corrective_actions/4" in keys
    assert len(keys) == len(set(keys)) == 27


def test_a_packet_with_no_sections_has_no_items() -> None:
    assert validate_pir_review.review_items({}) == []
    assert validate_pir_review.review_items({"review": "not a mapping", "five_whys": {}}) == []


@pytest.mark.parametrize(
    ("target", "prefixes"),
    [
        ("AI-6", ["AI-6"]),
        ("/customer_impact", ["/customer_impact"]),
        ("$", ["$"]),
        ("$.summary", ["$.summary", "$"]),
        ("$.customer_impact.how_many", ["$.customer_impact.how_many", "$.customer_impact", "$"]),
        (
            "$.response_analysis.missed[0].effect",
            [
                "$.response_analysis.missed[0].effect",
                "$.response_analysis.missed[0]",
                "$.response_analysis.missed",
                "$.response_analysis",
                "$",
            ],
        ),
    ],
)
def test_every_path_a_target_lies_inside(target: str, prefixes: list[str]) -> None:
    assert validate_pir_review.target_prefixes(target) == prefixes


@pytest.mark.parametrize(
    ("target", "key", "about"),
    [
        ("AI-6", "AI-6", True),
        ("AI-60", "AI-6", False),
        ("$.action_items[5]", "AI-6", True),
        ("$.action_items[5].due_date", "AI-6", True),
        ("$.action_items[50]", "AI-6", False),
        ("$.action_items", "AI-6", False),
        ("/customer_impact", "/customer_impact", True),
        ("$.customer_impact", "/customer_impact", True),
        ("$.customer_impact.how_many", "/customer_impact", True),
        ("$.customer_impacts", "/customer_impact", False),
        ("$.response_analysis.missed[0].effect", "/response_analysis/missed/0", True),
        ("$.response_analysis.missed[1]", "/response_analysis/missed/0", False),
        (None, "AI-6", False),
    ],
)
def test_what_a_finding_targets_while_the_revision_is_current(target, key: str, about: bool) -> None:
    """The item's `$.` path is read from the packet, so an id-keyed item is found by its path too."""
    items = {
        item.key: item for item in validate_pir_review.review_items(validate_pir.load_document(FINISHED))
    }
    index = validate_pir_review.findings_by_place([{"target": target}])
    found = any(index.get(place) for place in validate_pir_review.places_of(key, items))
    assert found is about


def test_without_the_packet_an_id_keyed_item_is_found_by_its_id_only() -> None:
    """A stale or unreadable subject: the `$.` path of AI-6 is not known, a pointer key's still is."""
    index = validate_pir_review.findings_by_place(
        [{"target": "$.action_items[5]"}, {"target": "$.customer_impact.who"}]
    )
    assert not any(index.get(place) for place in validate_pir_review.places_of("AI-6", None))
    assert any(index.get(place) for place in validate_pir_review.places_of("/customer_impact", None))


def test_the_committed_reviews_judge_every_item_of_their_packets() -> None:
    for path, packet_path in ((GO_REVIEW, FINISHED), (READINESS, DRAFT)):
        review = json.loads(path.read_text(encoding="utf-8"))
        items = validate_pir_review.review_items(validate_pir.load_document(packet_path))
        assert list(review["checks"]) == [item.key for item in items], path.name
        for item in items:
            assert review["checks"][item.key]["kind"] == item.kind, (path.name, item.key)


def test_a_dropped_judgement_is_reported_while_the_revision_is_current(schema: dict) -> None:
    review = _go()
    del review["checks"]["AI-7"]
    findings = validate_pir_review.validate_review(review, schema)
    missing = [f for f in findings.errors if f.rule == "REVIEW-CHECK-MISSING"]
    assert [f.path for f in missing] == ["$.checks"] and "action_item AI-7" in missing[0].message
    review["status"] = "FAIL"
    review["findings"][0]["severity"] = "blocker"
    review["blocker_count"], review["non_blocker_count"] = 1, 1
    review["subject"]["revision"] = "packet-sha256:" + "e" * 64
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-CHECK-MISSING" not in _rules(findings), "a stale FAIL's item set is the old packet's"
    assert "REVIEW-CHECK-CONTRADICTED" not in _rules(findings), "AI-6 is not_met, so a blocker on it agrees"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda c: c.__setitem__("AI-8", {"kind": "action_item", "verdict": "met", "basis": "x" * 12}),
            "not an item",
        ),
        (
            lambda c: c["LL-1"].__setitem__("kind", "action_item"),
            "checked as 'action_item' but it is 'lesson'",
        ),
        (
            lambda c: c.__setitem__(
                "/review/stages/2", {"kind": "review_stage", "verdict": "met", "basis": "x" * 12}
            ),
            "not an item",
        ),
    ],
    ids=["invented-id", "wrong-kind", "invented-pointer"],
)
def test_a_judgement_on_something_the_packet_does_not_have(schema: dict, mutate, message: str) -> None:
    review = _go()
    mutate(review["checks"])
    unknown = [
        f
        for f in validate_pir_review.validate_review(review, schema).errors
        if f.rule == "REVIEW-CHECK-UNKNOWN"
    ]
    assert len(unknown) == 1 and message in unknown[0].message, [f.render() for f in unknown]


@pytest.mark.parametrize(
    "basis", ["Looks good.", "OK", "No issues found", "n/a", "See above.", "Checked.", "..."]
)
def test_a_basis_that_records_no_judgement(schema: dict, basis: str) -> None:
    review = _go()
    review["checks"]["RC-B"]["basis"] = basis
    findings = validate_pir_review.validate_review(review, schema)
    stock = [f for f in findings.items if f.rule == "REVIEW-CHECK-BASIS"]
    assert [f.path for f in stock] == ["$.checks.RC-B.basis"], [f.render() for f in findings.items]


@pytest.mark.parametrize(
    ("basis", "rule"),
    [
        ("Evidence TBD, but the chain reads as sound.", "REVIEW-PLACEHOLDER-TEXT"),
        ("ASSESSOR_JUDGEMENT_REQUIRED", "REVIEW-SENTINEL"),
        ("The chain holds; the engineer was careless, though.", "REVIEW-BLAME-LANGUAGE"),
    ],
)
def test_a_basis_is_the_reviewers_own_words(schema: dict, basis: str, rule: str) -> None:
    """Unfinished, a sentinel or blame in a basis is the rule that owns it, reported once, not also a stock basis."""
    review = _go()
    review["checks"]["RC-B"]["basis"] = basis
    findings = validate_pir_review.validate_review(review, schema)
    about = [f for f in findings.items if f.path == "$.checks.RC-B.basis"]
    assert [f.rule for f in about] == [rule], [f.render() for f in about]


def test_a_not_met_item_needs_a_finding_behind_it(schema: dict) -> None:
    review = _go()
    review["checks"]["AI-1"]["verdict"] = "not_met"
    findings = validate_pir_review.validate_review(review, schema)
    unfound = [f for f in findings.errors if f.rule == "REVIEW-CHECK-UNFOUND"]
    assert [f.path for f in unfound] == ["$.checks.AI-1.verdict"]
    review["findings"].append(
        {
            "id": "FIND-003",
            "severity": "info",
            "category": "action_item",
            "section": "action_items",
            "target": "AI-1",
            "evidence": "The clause to amend is named; the board that approves the amendment is not.",
            "rationale": "Nothing says who checks the amended policy reached the change board.",
            "required_fix": "Name the approving board and the date it meets.",
        }
    )
    review["non_blocker_count"] = 3
    findings = validate_pir_review.validate_review(review, schema)
    assert "REVIEW-CHECK-UNFOUND" not in _rules(findings), [f.render() for f in findings.errors]


@pytest.mark.parametrize("target", ["$.action_items[5]", "$.action_items[5].due_date", "/action_items/5"])
def test_a_path_target_on_an_id_keyed_item_counts_for_it(schema: dict, target: str) -> None:
    """The gate reports paths such as $.action_items[0].owner; a reviewer copying one is found and contradicted alike."""
    review = _go()
    review["findings"][0]["target"] = target
    assert review["checks"]["AI-6"]["verdict"] == "not_met"
    assert "REVIEW-CHECK-UNFOUND" not in _rules(validate_pir_review.validate_review(review, schema))
    review["checks"]["AI-6"]["verdict"] = "met"
    review["findings"][0]["severity"], review["status"] = "blocker", "FAIL"
    review["blocker_count"], review["non_blocker_count"] = 1, 1
    assert "REVIEW-CHECK-CONTRADICTED" in _rules(validate_pir_review.validate_review(review, schema))


def test_an_id_that_looks_like_a_pointer_does_not_collide_with_another_item() -> None:
    packet = validate_pir.load_document(FINISHED)
    packet["five_whys"][0]["id"] = "/action_items/0"
    keys = [item.key for item in validate_pir_review.review_items(packet)]
    assert "/five_whys/0" in keys and "/action_items/0" not in keys and "AI-1" in keys
    assert len(keys) == len(set(keys)) == 26


def test_a_packet_with_no_items_takes_an_empty_checks_block(tmp_path: Path, schema: dict) -> None:
    packet = validate_pir.load_document(DRAFT)
    for section in (
        "summary",
        "customer_impact",
        "response_analysis",
        "five_whys",
        "lessons",
        "corrective_actions",
        "action_items",
        "review",
    ):
        del packet[section]
    (tmp_path / "pirs").mkdir()
    target = tmp_path / "pirs" / "bare.yaml"
    target.write_text(json.dumps(packet), encoding="utf-8")
    review = _readiness()
    review["subject"]["path"], review["subject"]["revision"] = (
        "pirs/bare.yaml",
        validate_pir_review.packet_digest(target),
    )
    review["gate_evidence"] = validate_pir_review.gate_evidence_for(packet)
    review["checks"] = {}
    review["findings"], review["blocker_count"], review["non_blocker_count"] = [], 0, 0
    findings = validate_pir_review.validate_review(review, schema, tmp_path)
    assert not [f for f in findings.items if f.rule.startswith("REVIEW-CHECK") or f.path == "$.checks"], [
        f.render() for f in findings.items
    ]


def test_a_non_string_check_key_does_not_crash(schema: dict) -> None:
    review = _go()
    review["checks"][7] = {"kind": "lesson", "verdict": "met", "basis": "Typed in through the API."}
    findings = validate_pir_review.validate_review(review, schema)  # no exception
    unknown = [f for f in findings.errors if f.rule == "REVIEW-CHECK-UNKNOWN"]
    assert [f.path for f in unknown] == ["$.checks.7"], [f.render() for f in findings.items]


def test_the_cross_check_is_linear_in_the_reviews_size(schema: dict) -> None:
    """Checks times findings would be 9,000,000 comparisons; the index makes it a dictionary read each."""
    review = _go()
    review["checks"] = {
        f"AI-{n}": {"kind": "action_item", "verdict": "not_met", "basis": "Judged against the catalog entry."}
        for n in range(3000)
    }
    review["findings"] = [
        {
            "id": f"FIND-{n:03d}",
            "severity": "info",
            "category": "action_item",
            "section": "action_items",
            "target": f"$.action_items[{n}].owner",
            "evidence": "x" * 10,
            "rationale": "x" * 10,
            "required_fix": "x" * 10,
        }
        for n in range(3000)
    ]
    items = validate_pir_review.review_items(validate_pir.load_document(FINISHED))
    out = validate_pir_review.Findings()
    started = time.perf_counter()
    validate_pir_review.validate_check_entries(review, items, out)
    assert time.perf_counter() - started < 2.0


def test_a_finding_inside_a_pointer_keyed_item_counts_for_it(schema: dict) -> None:
    """The readiness review's FIND-005 targets $.customer_impact.how_many; the item is /customer_impact."""
    review = _readiness()
    assert review["checks"]["/customer_impact"]["verdict"] == "not_met"
    assert any(f["target"] == "$.customer_impact.how_many" for f in review["findings"])
    assert "REVIEW-CHECK-UNFOUND" not in _rules(validate_pir_review.validate_review(review, schema))


@pytest.mark.parametrize("waived", [False, True], ids=["unwaived", "waived"])
def test_a_met_item_cannot_carry_a_blocker(schema: dict, waived: bool) -> None:
    review = _go()
    review["checks"]["AI-6"]["verdict"] = "met"
    review["findings"][0]["severity"] = "blocker"
    review["blocker_count"], review["non_blocker_count"] = 1, 1
    if waived:
        review["findings"][0]["waiver"] = {
            "by": "GO, Digital Channels",
            "reason": "Accepted for the GO review.",
        }
        review["status"], review["waiver_count"] = "PASS_WITH_WAIVERS", 1
    else:
        review["status"] = "FAIL"
    findings = validate_pir_review.validate_review(review, schema)
    contradicted = [f for f in findings.errors if f.rule == "REVIEW-CHECK-CONTRADICTED"]
    assert [f.path for f in contradicted] == ["$.checks.AI-6.verdict"] and "FIND-001" in contradicted[
        0
    ].message
    assert "REVIEW-CHECK-UNFOUND" not in _rules(findings)


def test_a_warning_or_info_finding_on_a_met_item_is_allowed(schema: dict) -> None:
    review = _go()
    assert review["findings"][1]["severity"] == "info" and review["checks"]["Q-001"]["verdict"] == "met"
    assert not [f for f in validate_pir_review.validate_review(review, schema).errors]


def test_the_checks_block_is_required_and_closed(schema: dict) -> None:
    review = _go()
    del review["checks"]
    assert "REVIEW-SCHEMA" in _rules(validate_pir_review.validate_review(review, schema))
    review = _go()
    review["checks"]["AI-1"]["verdict"] = "partly"
    review["checks"]["AI-2"]["note"] = "an extra field"
    schema_errors = [
        f for f in validate_pir_review.validate_review(review, schema).errors if f.rule == "REVIEW-SCHEMA"
    ]
    assert {f.path for f in schema_errors} == {"$.checks.AI-1.verdict", "$.checks.AI-2"}


def test_a_pass_with_a_not_met_item_is_a_pass_with_a_recorded_shortfall(schema: dict) -> None:
    """The committed GO review passes with AI-6 not met: the finding on it is a warning for the GO forum."""
    review = _go()
    assert review["status"] == "PASS" and review["checks"]["AI-6"]["verdict"] == "not_met"
    assert review["findings"][0]["target"] == "AI-6" and review["findings"][0]["severity"] == "warning"
    assert validate_pir_review.validate_review(review, schema).errors == []


def test_validate_pir_review_verdict_v1_jsonl_contracts(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    from jsonschema import Draft202012Validator

    verdict_schema = json.loads(
        (REPO_ROOT / "schemas" / "verdict-v1.schema.json").read_text(encoding="utf-8")
    )
    validator = Draft202012Validator(verdict_schema)
    tool = str(REPO_ROOT / "tools" / "validate_pir_review.py")
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"ASSESSOR_TRIGGER_SOURCE", "ASSESSOR_CORRELATION_ID", "TRACEPARENT"}
    }

    # 1. Valid PASS and multi-path distinct run_ids
    res = subprocess.run(
        [sys.executable, tool, str(GO_REVIEW), str(READINESS), "--format", "json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert res.returncode == 0, res.stderr
    docs = [json.loads(ln) for ln in res.stdout.splitlines()]
    assert len(docs) == 2
    for doc in docs:
        assert list(validator.iter_errors(doc)) == []
        assert doc["assessor"] == "pir-review"
        assert doc["rules_declared"] == 30 and doc["rules_evaluated"] == 30
    assert docs[0]["run_context"]["run_id"] != docs[1]["run_context"]["run_id"]
    assert docs[0]["subject_id"] == "PIR-2026-0412"
    assert docs[0]["extensions"]["review_status"] == "PASS"
    assert docs[0]["extensions"]["reviewer_is_persona"] is True
    assert docs[1]["extensions"]["reviewer_is_persona"] is True

    # 2. PASS_WITH_WAIVERS, explicit FAIL, and forged PASS with blockers
    waived = _go()
    waived["findings"][0]["severity"] = "blocker"
    waived["findings"][0]["waiver"] = {"by": "Alice Smith", "reason": "Accepted for GO."}
    waived["status"] = "PASS_WITH_WAIVERS"
    waived["blocker_count"], waived["non_blocker_count"], waived["waiver_count"] = 1, 1, 1
    waived["checks"]["AI-6"]["verdict"] = "not_met"
    waived["reviewer"] = "Alice  Smith"
    waived_path = tmp_path / "waived.json"
    waived_path.write_text(json.dumps(waived), encoding="utf-8")

    forged = _go()
    forged["status"] = "PASS"
    forged["blocker_count"] = 99
    forged_path = tmp_path / "forged.json"
    forged_path.write_text(json.dumps(forged), encoding="utf-8")

    res2 = subprocess.run(
        [sys.executable, tool, str(waived_path), str(forged_path), "--format", "json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert res2.returncode == 1, res2.stderr
    d_waived, d_forged = [json.loads(ln) for ln in res2.stdout.splitlines()]
    assert list(validator.iter_errors(d_waived)) == []
    assert list(validator.iter_errors(d_forged)) == []
    assert d_waived["status"] == "PASS"
    assert d_waived["extensions"]["review_status"] == "PASS_WITH_WAIVERS"
    assert d_waived["extensions"]["reviewer_normalized"] == "alice smith"
    assert d_waived["extensions"]["reviewer_is_persona"] is False
    assert d_forged["status"] == "FAIL"
    assert d_forged["blocker_count"] >= 1
    assert all(f["section"] == "review" for f in d_forged["findings"])
    assert d_forged["extensions"]["review_status"] == "FAIL"
    assert d_forged["extensions"]["subject_revision"] is None

    # 3. Homoglyph and intraword persona detection
    for persona_str in ("pir-reviewer", "pir\u200breviewer", "\u0440ir-reviewer", "p-i-r-reviewer"):
        rev = _go()
        rev["reviewer"] = persona_str
        ext = validate_pir_review._review_extensions(rev, status="PASS", blocker_count=0)
        assert ext["reviewer_is_persona"] is True, persona_str

    # 4. Malformed JSON -> REVIEW-SCHEMA FAIL + missing file -> IO_ERROR
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{broken", encoding="utf-8")
    missing_json = tmp_path / "missing.json"
    res3 = subprocess.run(
        [sys.executable, tool, str(bad_json), str(missing_json), "--format", "json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert res3.returncode == 2
    d_bad, d_miss = [json.loads(ln) for ln in res3.stdout.splitlines()]
    assert list(validator.iter_errors(d_bad)) == []
    assert list(validator.iter_errors(d_miss)) == []
    assert d_bad["status"] == "FAIL" and d_bad["rules_evaluated"] == 0
    assert d_bad["findings"][0]["rule_id"] == "REVIEW-SCHEMA"
    assert d_bad["extensions"] == {
        "review_status": "FAIL",
        "review_stage": None,
        "reviewer": None,
        "reviewer_normalized": None,
        "reviewer_is_persona": False,
        "subject_path": None,
        "subject_revision": None,
    }
    assert d_miss["status"] == "ERROR" and d_miss["extensions"]["error_code"] == "IO_ERROR"

    # 5. Multi-path startup schema failure emits ONE SCHEMA_OR_CATALOG_ERROR
    res4 = subprocess.run(
        [
            sys.executable,
            tool,
            str(GO_REVIEW),
            str(READINESS),
            "--schema",
            str(tmp_path / "no-schema.json"),
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert res4.returncode == 2
    s_lines = res4.stdout.splitlines()
    assert len(s_lines) == 1
    s_doc = json.loads(s_lines[0])
    assert list(validator.iter_errors(s_doc)) == []
    assert s_doc["extensions"]["error_code"] == "SCHEMA_OR_CATALOG_ERROR"

    # 6. Missing PyYAML/jsonschema exits 2 with clean stderr
    blocker = (
        "import runpy, sys\n"
        "class _Block:\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        if name in ('yaml', 'jsonschema'):\n"
        "            raise ImportError(f'No module named {name}', name=name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "target = sys.argv[1]\n"
        "sys.argv = [target]\n"
        "runpy.run_path(target, run_name='__main__')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", blocker, tool],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2 and proc.stdout == "" and "dependency" in proc.stderr.lower()
