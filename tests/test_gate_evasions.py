# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""The ways a packet, a ledger or a review could slip past the gate are caught, and the legitimate
prose beside them is not: blame, placeholders and evidence, dates, timings, pointers, the summary,
vague actions, actors, and the rules' own items.

Each defect class has a mutation fixture under examples/*/bad/ that proves it through the gate; these
tests carry the full lists, both polarities, so a widened or narrowed denylist shows here first.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import json_pointer
import pir_fixtures
import pytest
import validate_pir
import validate_pir_ledger
import validate_pir_review
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
GOOD = REPO_ROOT / "examples" / "good" / "order-capture-pool-exhaustion.yaml"
RESOLVED = REPO_ROOT / "examples" / "ledgers" / "good" / "order-capture-draft-L01-resolved.yaml"
GO_REVIEW = REPO_ROOT / "examples" / "reviews" / "good" / "order-capture-go-review.json"
CYRILLIC_A = chr(0x430)
NBSP, ZWSP = chr(0xA0), chr(0x200B)


@pytest.fixture(scope="module")
def gate():
    return validate_pir.load_schema(), validate_pir.blame_patterns(), validate_pir.vague_action_patterns()


def _packet() -> dict:
    return copy.deepcopy(yaml.safe_load(GOOD.read_text(encoding="utf-8")))


def _rules(packet: dict, gate) -> set[str]:
    return {f.rule for f in validate_pir.validate_packet(packet, *gate).items}


# ------------------------------------------------------------------------ the blame lexicon


@pytest.mark.parametrize(
    "text",
    [
        "Human-error",
        "Humanerror",
        f"Human{NBSP}error",
        f"Hum{CYRILLIC_A}n error",
        f"Human er{ZWSP}ror",
        "**Human** **error**",
        "care-lessly",
        "recklessly and irresponsibly",
        "culpable",
        "inattentive",
        "should be disciplined",
        "user error",
        "pilot error",
        "fat-fingered the config",
        "this was their fault",
        "they should have tested it",
        "should've known",
        "lazily",
        "blaming the deployer",
        "placed on a performance improvement plan",
    ],
)
def test_blame_evasions_are_caught(text: str) -> None:
    assert validate_pir.blame_terms_in(
        f"In the end {text}, as the record shows.", validate_pir.blame_patterns()
    )


@pytest.mark.parametrize(
    "text",
    [
        "The review is blameless.",
        "Lazy loading of the pool configuration.",
        "Settings are lazily evaluated at start-up.",
        "The pods and their fault tolerance held.",
        "A fault domain boundary was crossed.",
        "The canary should have caught it.",
        "The alert failed to fire for ten minutes.",
        "A configuration mistake reached production.",
        "The users saw an error page.",
    ],
)
def test_legitimate_process_prose_is_not_blame(text: str) -> None:
    assert validate_pir.blame_terms_in(text, validate_pir.blame_patterns()) == []


def test_the_review_holds_all_of_its_own_prose_to_the_lexicon() -> None:
    schema = validate_pir_review.load_schema()
    base = json.loads(GO_REVIEW.read_text(encoding="utf-8"))
    assert "REVIEW-BLAME-LANGUAGE" not in {
        f.rule for f in validate_pir_review.validate_review(base, schema).items
    }
    for mutate, path in (
        (
            lambda r: r.__setitem__("summary", "Sound, though the outage was human error by the deployer."),
            "$.summary",
        ),
        (lambda r: r.__setitem__("notes", ["The deployer was negligent."]), "$.notes[0]"),
        (lambda r: r["findings"][0].__setitem__("target", "careless engineer"), "$.findings[0].target"),
    ):
        review = copy.deepcopy(base)
        mutate(review)
        found = [
            f
            for f in validate_pir_review.validate_review(review, schema).items
            if f.rule == "REVIEW-BLAME-LANGUAGE"
        ]
        assert [f.path for f in found] == [path]


def test_rule_ids_naming_blame_are_not_blame() -> None:
    """'PIR-BLAME-LANGUAGE' contains 'blame'; the review's closed vocabulary is not prose."""
    review = json.loads(GO_REVIEW.read_text(encoding="utf-8"))
    paths = [path for path, _ in validate_pir_review.review_prose(review)]
    assert "$.gate_evidence.rule_ids[0]" not in paths and not any(
        ".rule" in p or "category" in p for p in paths
    )


# ------------------------------------------------------------- placeholders and evidence


@pytest.mark.parametrize(
    "owner",
    [
        "TBC",
        "the team",
        "@someone",
        "N/A (tbd)",
        "Owner: TBD",
        "???",
        "To be decided",
        "nobody",
        "unassigned",
        "pending",
        "n.a.",
        "Unknown!",
        "TBD (will confirm)",
        "Product owner",
        "HUMAN_CONFIRM_OWNER",
        "HUMAN_CONFIRM: ask the team",
        "-",
        "None yet",
        "the on-call engineer",
    ],
)
def test_owners_that_name_nobody_accountable_are_caught(owner: str) -> None:
    assert validate_pir.is_placeholder_owner(owner), owner


@pytest.mark.parametrize(
    "owner", ["ChatGPT", "Claude", "Copilot", "Gemini", "the assistant", "AI", "me", "LLM"]
)
def test_an_owner_that_is_a_channel_or_a_tool_names_nobody(owner: str) -> None:
    """The list the ledger already held its answerers to: a tool cannot agree to own anything."""
    assert validate_pir.is_placeholder_owner(owner), owner


def test_every_owner_field_is_held_to_the_tool_list(gate) -> None:
    packet = _packet()
    packet["document_control"]["pir_owner"] = "ChatGPT"
    packet["action_items"][0]["owner"] = "Claude"
    packet["review"]["open_questions"][0]["owner"] = "Copilot"
    findings = validate_pir.validate_packet(packet, *gate)
    paths = {finding.path for finding in findings.errors if finding.rule == "PIR-OWNER-PLACEHOLDER"}
    assert paths == {
        "$.document_control.pir_owner",
        "$.action_items[0].owner",
        "$.review.open_questions[0].owner",
    }


@pytest.mark.parametrize(
    "owner",
    [
        "Order Capture product owner (A. Example)",
        "Platform team",
        "A. Example",
        "Order Capture SRE",
        "Change Management practice lead",
        "D. Case (Change Management practice lead)",
    ],
)
def test_accountable_owners_pass(owner: str) -> None:
    assert not validate_pir.is_placeholder_owner(owner), owner


@pytest.mark.parametrize(
    "answerer", ["ChatGPT", "Claude", "Copilot", "me", "the assistant", "Product owner", "TBD"]
)
def test_answerers_who_cannot_be_asked_are_generic(answerer: str) -> None:
    assert validate_pir_ledger.generic_answerer(answerer), answerer


def test_a_named_person_with_a_role_is_not_generic() -> None:
    assert validate_pir_ledger.generic_answerer("Product Owner Smith") is None
    assert validate_pir_ledger.generic_answerer("A. Example (Order Capture product owner)") is None


# --------------------------------------------------------------------- placeholder text anywhere

#: Placeholder text planted in the worked example, field by field: each once passed the gate with exit 0,
#: because only owners and evidence were read for placeholders.
PLACEHOLDER_TEXT = [
    ("$.five_whys[0].root_cause", "HUMAN_CONFIRM_ROOT_CAUSE: ask the owner what allowed the change through."),
    ("$.five_whys[0].root_cause", "TBD after further analysis."),
    ("$.five_whys[0].whys[4].because", "To be confirmed with the owner."),
    ("$.five_whys[0].problem_statement", "TBD ???????"),
    (
        "$.lessons[0].statement",
        "To be determined once the root cause analysis has been completed by the team.",
    ),
    ("$.corrective_actions[0].statement", "To be decided at the GO review (TBD)."),
    ("$.action_items[0].statement", "ASSESSOR_JUDGEMENT_REQUIRED: name the concrete first step."),
    ("$.action_items[0].statement", "To be confirmed with the Change Management practice."),
    ("$.response_analysis.channels_of_inquiry[0].statement", "TBD by owner"),
    ("$.response_analysis.went_well[0]", "HUMAN_CONFIRM_WENT_WELL"),
    ("$.metrics.figures[0].caption", "HUMAN_CONFIRM: describe the figure here."),
    ("$.metrics.summary[0].metric", "???"),
    ("$.metrics.summary[0].normal_baseline", "TBD"),
    ("$.customer_impact.contacted", "HUMAN_CONFIRM: who was contacted"),
    ("$.customer_impact.data_integrity", "TBD - reconcile later"),
    ("$.document_control.incident_manager", "TBD"),
    ("$.document_control.title", "HUMAN_CONFIRM_TITLE here"),
    ("$.review.open_questions[0].question", "HUMAN_CONFIRM ???"),
    ("$.review.stages[1].outcome", "TBD after the meeting"),
]


def _pointer(path: str) -> str:
    """`$.a[0].b` as the JSON pointer `/a/0/b`."""
    return "/" + path[2:].replace("[", ".").replace("]", "").replace(".", "/")


def _with(path: str, text: str) -> dict:
    packet = _packet()
    pir_fixtures.apply_mutation(packet, {"op": "replace", "path": _pointer(path), "value": text})
    return packet


def _placeholder_paths(packet: dict, gate) -> list[str]:
    return [
        f.path for f in validate_pir.validate_packet(packet, *gate).items if f.rule == "PIR-PLACEHOLDER-TEXT"
    ]


@pytest.mark.parametrize(
    ("path", "text"), PLACEHOLDER_TEXT, ids=[f"{p}={t[:24]}" for p, t in PLACEHOLDER_TEXT]
)
def test_placeholder_text_in_any_field_is_a_blocker(path: str, text: str, gate) -> None:
    assert _placeholder_paths(_with(path, text), gate) == [path]


@pytest.mark.parametrize(
    "text",
    [
        "The limit is to be raised only together with a matching pool change.",
        "Alert text with a stray '?' was rendered as written.",
        "The runbook was confirmed with the Change Management practice on 4 September.",
        "Outbound todos queue drained by 09:40.",
    ],
)
def test_prose_near_the_placeholder_marks_is_not_placeholder_text(text: str, gate) -> None:
    assert _placeholder_paths(_with("$.lessons[0].statement", text), gate) == []


@pytest.mark.parametrize(
    ("path", "text", "rule"),
    [
        ("$.action_items[0].owner", "TBD", "PIR-OWNER-PLACEHOLDER"),
        ("$.document_control.pir_owner", "HUMAN_CONFIRM_PIR_OWNER", "PIR-OWNER-PLACEHOLDER"),
        ("$.timeline[0].evidence", "TBD", "PIR-EVIDENCE-PLACEHOLDER"),
        ("$.action_items[0].prevents_recurrence", "TBD", "PIR-EVIDENCE-PLACEHOLDER"),
    ],
)
def test_a_field_another_placeholder_rule_judges_is_asked_about_once(
    path: str, text: str, rule: str, gate
) -> None:
    """One gap, one question: the owner and evidence rules keep their fields."""
    rules = [f.rule for f in validate_pir.validate_packet(_with(path, text), *gate).items if f.path == path]
    assert rule in rules and "PIR-PLACEHOLDER-TEXT" not in rules, rules


def test_an_open_question_may_wait_for_its_answer_until_publication(gate) -> None:
    """In a draft an open question has no answer yet; once published, PIR-PUBLISHED-OPEN-QUESTION
    holds the answer, so this rule leaves it alone at every status."""
    draft = _with("$.review.open_questions[0].answer", "TBD")
    assert _placeholder_paths(draft, gate) == []
    draft["status"] = "published"
    rules = {f.rule for f in validate_pir.validate_packet(draft, *gate).items}
    assert "PIR-PUBLISHED-OPEN-QUESTION" in rules and "PIR-PLACEHOLDER-TEXT" not in rules


@pytest.mark.parametrize(
    "example", ["examples/good/order-capture-pool-exhaustion.yaml", "examples/draft/order-capture-draft.yaml"]
)
def test_the_worked_examples_carry_no_placeholder_text(example: str, gate) -> None:
    assert _placeholder_paths(validate_pir.load_document(REPO_ROOT / example), gate) == []


@pytest.mark.parametrize(
    "evidence", ["TBD", "...", "n/a", "see above", "Various", "Nothing.", "-", "Prevents recurrence."]
)
def test_evidence_that_cites_nothing_is_caught(evidence: str) -> None:
    assert validate_pir.evidence_placeholder(evidence), evidence


@pytest.mark.parametrize(
    "evidence",
    [
        "Grafana: order-capture overview, error-rate panel",
        "None of the three alerts fired (alertmanager log)",
        "Unknown-host errors in the API log from 09:11",
    ],
)
def test_real_evidence_passes(evidence: str) -> None:
    assert validate_pir.evidence_placeholder(evidence) is None


@pytest.mark.parametrize("answer", ["No", "None", "Yes, from 09:12.", "Not determined: the logs rotated."])
def test_short_real_answers_are_answers(answer: str) -> None:
    assert validate_pir_ledger.non_answer(answer) is None


@pytest.mark.parametrize("answer", ["TBD", "   ", "pending", "???", "Unknown."])
def test_non_answers_are_caught(answer: str) -> None:
    assert validate_pir_ledger.non_answer(answer)


def test_every_evidence_field_is_checked(gate) -> None:
    packet = _packet()
    targets = [path for path, _ in validate_pir.evidence_fields(packet)]
    for prefix in (
        "$.timeline[0].evidence",
        "$.metrics.figures[0].source",
        "$.customer_impact.how_counted",
        "$.response_analysis.missed[0].gap",
        "$.response_analysis.missed[0].effect",
        "$.five_whys[0].whys[0].evidence",
        "$.action_items[0].prevents_recurrence",
    ):
        assert prefix in targets, prefix


# ---------------------------------------------------------------------------- dates


@pytest.mark.parametrize(
    ("pointer", "value"),
    [
        ("/document_control/timestamps/impact_start", "2026-09-03T25:00:00+10:00"),
        ("/document_control/timestamps/resolved_at", "2026-02-30T09:12:00+10:00"),
        ("/document_control/timestamps/detected_at", "2026-09-03T09:21:00+24:00"),
        ("/document_control/draft_due", "2026-13-01"),
        ("/timeline/0/at", "2026-09-03T09:61:00+10:00"),
        ("/action_items/0/due_date", "2026-02-30"),
        ("/review/open_questions/0/answer_due", "2026-04-31"),
    ],
)
def test_every_date_the_calendar_rejects_is_reported(pointer: str, value: str, gate) -> None:
    packet = _packet()
    pir_fixtures.apply_mutation(packet, {"op": "replace", "path": pointer, "value": value})
    findings = [f for f in validate_pir.validate_packet(packet, *gate).items if f.rule == "PIR-DATE-INVALID"]
    assert len(findings) == 1 and findings[0].severity == "error"


def test_a_malformed_date_is_the_schemas_finding_not_this_rule(gate) -> None:
    packet = _packet()
    packet["action_items"][0]["due_date"] = "next week"
    rules = _rules(packet, gate)
    assert "PIR-SCHEMA" in rules and "PIR-DATE-INVALID" not in rules


# ---------------------------------------------------------------- timings and cancellations


def test_a_float_timing_equal_to_the_derived_one_passes(gate) -> None:
    packet = _packet()
    packet["key_timings"]["time_to_detect_minutes"] = float(packet["key_timings"]["time_to_detect_minutes"])
    assert "PIR-TIMINGS-DECLARED" not in _rules(packet, gate)


def test_one_live_action_item_is_enough_for_a_corrective_action(gate) -> None:
    packet = _packet()
    packet["action_items"][0]["status"] = "cancelled"  # AI-2 still implements CA-1
    assert "PIR-CA-NO-AI" not in _rules(packet, gate)


# ------------------------------------------------------------------- pointers and questions


@pytest.mark.parametrize("segment", ["-1", "+1", " 1", "01"])
def test_only_canonical_array_indices_resolve(segment: str) -> None:
    with pytest.raises(json_pointer.PointerError, match="not a list index"):
        json_pointer.resolve({"rows": [1, 2, 3]}, f"/rows/{segment}")


def test_canonical_indices_still_resolve() -> None:
    assert json_pointer.resolve({"rows": [1, 2, 3]}, "/rows/0") == 1
    assert json_pointer.resolve({"rows": list(range(11))}, "/rows/10") == 10


def test_an_external_interview_is_refused_too() -> None:
    schema = validate_pir_ledger.load_schema()
    ledger = yaml.safe_load(RESOLVED.read_text(encoding="utf-8"))
    ledger["scope"]["interview"] = "external:SRE/interviews/order-capture-I01.yaml"
    found = [
        f
        for f in validate_pir_ledger.validate_ledger(ledger, schema).items
        if f.rule == "LEDGER-SCOPE-EXTERNAL"
    ]
    assert [f.path for f in found] == ["$.scope.interview"]


def test_external_evidence_is_still_only_reported() -> None:
    """source_artifacts and answer_source may live elsewhere; only the two files the ledger is held against may not."""
    schema = validate_pir_ledger.load_schema()
    ledger = yaml.safe_load(RESOLVED.read_text(encoding="utf-8"))
    findings = validate_pir_ledger.validate_ledger(ledger, schema)
    assert not findings.errors and findings.external


# ------------------------------------------------------------------------- summary


@pytest.mark.parametrize(
    "summary",
    [
        "Order Capture API errors decreased in a separate marketing push; 11% of submissions failed.",
        "Order Capture API may fail again; 11% of submissions failed in the window.",
        "Order Capture API failed (INC-2026-0412); 11% of submissions failed.",
        "Order Capture API failed for 74 minutes at 09:12; 11% of submissions failed.",
    ],
)
def test_a_summary_that_does_not_say_when_is_caught(summary: str, gate) -> None:
    packet = _packet()
    packet["summary"] = summary
    assert "PIR-SUMMARY-DATE" in _rules(packet, gate)


@pytest.mark.parametrize(
    "when",
    [
        "on 3 September 2026",
        "on the third of September",
        "on Sep 3",
        "in September 2026",
        "on 2026-09-03",
        "on 3/9",
    ],
)
def test_a_summary_that_says_when_passes(when: str, gate) -> None:
    packet = _packet()
    packet["summary"] = (
        f"Order Capture API experienced an 11% error rate {when}; about 4,200 submissions failed."
    )
    assert "PIR-SUMMARY-DATE" not in _rules(packet, gate)


@pytest.mark.parametrize(
    "summary",
    [
        "Order Capture API experienced errors (INC-2026-0412) on 3 September 2026.",
        "Order Capture API experienced errors from 09:12 to 10:26 on 2026-09-03 after CHG-88213.",
        "Order Capture API experienced errors on 3 September 2026; CA-1 to CA-4 follow.",
    ],
)
def test_digits_in_ids_dates_and_times_are_not_figures(summary: str, gate) -> None:
    packet = _packet()
    packet["summary"] = summary
    assert "PIR-SUMMARY-NUMBER" in _rules(packet, gate)


@pytest.mark.parametrize("figure", ["11%", "4,200 submissions", "74 minutes", "p99 of 2.4 s", "3x the norm"])
def test_a_figure_beside_an_id_counts(figure: str, gate) -> None:
    packet = _packet()
    packet["summary"] = f"Order Capture API (INC-2026-0412) on 3 September 2026: {figure}."
    assert "PIR-SUMMARY-NUMBER" not in _rules(packet, gate)


# ---------------------------------------------------------------------- vague actions


def _vague(statement: str, gate) -> list[validate_pir.Finding]:
    packet = _packet()
    packet["action_items"][0]["statement"] = statement
    return [f for f in validate_pir.validate_packet(packet, *gate).items if f.rule == "PIR-AI-VAGUE"]


@pytest.mark.parametrize(
    "statement",
    [
        "We will investigate the connection pool sizing.",
        "Team to investigate the connection pool sizing.",
        "The Order Capture team will look into pool sizing.",
        "Investigation of connection pool sizing.",
        "Look at the connection pool sizing.",
        "Analyse connection pool usage across services.",
        "Analyze connection pool usage across services.",
        "Assessment of the change policy.",
        "Raise awareness of pool limits.",
        "By 2026-10-10, review the change policy.",
        "Platform team to also evaluate pool defaults.",
        "Keep an eye on pool saturation.",
        "Investigate the alert.",
        "Re-evaluate the connection pool sizing relationship.",
        "Reassess pool defaults across services.",
    ],
)
def test_vague_openings_block(statement: str, gate) -> None:
    findings = _vague(statement, gate)
    assert [f.severity for f in findings] == [validate_pir.ERROR], statement


@pytest.mark.parametrize(
    "statement",
    [
        "Monitor pool saturation with a new alert at 80%, paging on-call, owned by the SRE champion.",
        "Investigate whether pool size must scale with concurrency, record the answer in the capacity runbook, and decide the default in the change policy.",
        "Evaluate the two pool-sizing options and choose one for the change policy.",
    ],
)
def test_a_vague_opening_that_names_its_output_is_a_warning(statement: str, gate) -> None:
    findings = _vague(statement, gate)
    assert [f.severity for f in findings] == [validate_pir.WARNING], statement


@pytest.mark.parametrize(
    "statement",
    [
        "Add an alert to monitor pool saturation at 80% of max connections.",
        "Add a saturation panel so responders can review pool state without an ad-hoc query.",
        "Engineering to add a load-test stage to the pipeline.",
        "Amend the change policy so that capacity changes are reviewed as performance-impacting.",
        "Reviewers sign off capacity changes in the change board.",
    ],
)
def test_concrete_actions_are_not_vague(statement: str, gate) -> None:
    assert _vague(statement, gate) == []


# ---------------------------------------------------------------------------- actors


@pytest.mark.parametrize(
    "root_cause",
    [
        "The engineers deployed the change without a load test.",
        "The SRE deployed the change without a load test.",
        "An operator mistakenly ran the migration twice.",
        "Change policy is weak. An SRE then ran the script by hand.",
        "Because the engineer had not tested the change, it reached production.",
        "They deployed without a canary.",
        "The on-call engineer ignored the page.",
        "The engineer raised the concurrency limit without raising the pool.",
        "Ultimately, a developer disabled the alert during the batch window.",
    ],
)
def test_a_root_cause_that_stops_at_a_person_is_caught(root_cause: str, gate) -> None:
    packet = _packet()
    packet["five_whys"][0]["root_cause"] = root_cause
    assert "PIR-ROOTCAUSE-ACTOR" in _rules(packet, gate)


@pytest.mark.parametrize(
    "root_cause",
    [
        "The on-call rota failed to include a database specialist.",
        "The deploy pipeline ran no load test for configuration changes.",
        "Engineering standards do not require a canary for configuration changes.",
        "The operator runbook omits the pool check, so responders cannot see saturation.",
        "Change policy treats capacity-affecting configuration as low risk.",
        "Responders lacked the diagnostic metric because the template omits saturation.",
        "The on-call engineer was paged 15 minutes after impact started because the alert window is 10 minutes.",
    ],
)
def test_a_process_root_cause_is_not_an_actor(root_cause: str, gate) -> None:
    packet = _packet()
    packet["five_whys"][0]["root_cause"] = root_cause
    assert "PIR-ROOTCAUSE-ACTOR" not in _rules(packet, gate)


# ------------------------------------------------------------------------ rule items


def test_honest_rounding_of_a_timing_passes_and_a_real_disagreement_does_not(gate) -> None:
    packet = _packet()
    packet["document_control"]["timestamps"]["cause_confirmed_at"] = "2026-09-03T10:05:40+10:00"
    # time to remediate is now 20 min 20 s: 20 and 21 are both honest; 22 is not.
    for declared, expected in ((20, False), (21, False), (22, True)):
        packet["key_timings"]["time_to_remediate_minutes"] = declared
        assert ("PIR-TIMINGS-DECLARED" in _rules(packet, gate)) is expected, declared


def test_a_zero_length_incident_is_reported_once_and_a_zero_detect_time_is_not(gate) -> None:
    packet = _packet()
    stamps = packet["document_control"]["timestamps"]
    stamps["detected_at"] = stamps["impact_start"]
    packet["key_timings"]["time_to_detect_minutes"] = 0
    packet["key_timings"]["time_to_know_minutes"] = 53
    assert "PIR-TIMESTAMPS-COLLAPSED" not in _rules(packet, gate)
    for key in ("cause_confirmed_at", "mitigated_at", "resolved_at"):
        stamps[key] = stamps["impact_start"]
    assert "PIR-TIMESTAMPS-COLLAPSED" in _rules(packet, gate)


@pytest.mark.parametrize(
    ("field", "due", "caught"),
    [
        ("draft_due", "2020-01-01", True),
        ("publish_due", "2026-09-02", True),
        ("draft_due", "2026-09-03", False),
        ("publish_due", "2026-09-17", False),
    ],
)
def test_a_pir_due_before_the_incident_was_mitigated_is_caught(
    field: str, due: str, caught: bool, gate
) -> None:
    packet = _packet()
    packet["document_control"][field] = due
    assert ("PIR-DUE-BEFORE-INCIDENT" in _rules(packet, gate)) is caught


@pytest.mark.parametrize(("due", "far"), [("2027-09-03", False), ("2027-09-04", True), ("2099-12-31", True)])
def test_a_due_date_more_than_a_year_out_is_caught(due: str, far: bool, gate) -> None:
    packet = _packet()
    packet["action_items"][0]["due_date"] = due
    assert ("PIR-AI-DUE-FAR" in _rules(packet, gate)) is far


@pytest.mark.parametrize(
    ("how_many", "caught"),
    [
        ("not determined: n/a", True),
        ("not determined: unknown", True),
        ("Not determined: TBD", True),
        ("not determined:", True),
        ("Some customers; see INC-2026-0412.", True),
        ("Customers between 09:12 and 10:26.", True),
        ("not determined: gateway logs for the window were rotated before the count was run", False),
        ("4,180 failed submissions from 3,090 customers", False),
    ],
)
def test_the_impact_count_and_its_escape_hatch(how_many: str, caught: bool, gate) -> None:
    packet = _packet()
    packet["customer_impact"]["how_many"] = how_many
    assert ("PIR-IMPACT-QUANTIFIED" in _rules(packet, gate)) is caught


def _go_review() -> dict:
    return copy.deepcopy(json.loads(GO_REVIEW.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    "judgement", ["OK", "Looks good.", "LGTM", "No issues.", "n/a", "Checked.", "See above."]
)
def test_a_stock_coverage_entry_records_no_judgement(judgement: str) -> None:
    review = _go_review()
    review["coverage"]["lessons"] = judgement
    findings = validate_pir_review.validate_review(review, validate_pir_review.load_schema())
    assert any(f.rule == "REVIEW-COVERAGE" and f.path == "$.coverage.lessons" for f in findings.items), (
        judgement
    )


def test_a_coverage_entry_may_open_with_no_issues_and_say_what_was_checked() -> None:
    review = _go_review()
    review["coverage"]["lessons"] = (
        "No issues: each lesson traces to its root cause and says what was believed."
    )
    findings = validate_pir_review.validate_review(review, validate_pir_review.load_schema())
    assert findings.items == [], [f.render() for f in findings.items]


@pytest.mark.parametrize("party", ["Claude", "ChatGPT", "the assistant", "me"])
def test_a_tool_neither_reviews_nor_accepts_a_waived_risk(party: str) -> None:
    review = _go_review()
    review["reviewer"] = party
    review["findings"][0]["waiver"] = {"by": party, "reason": "Accepted as residual risk for this release."}
    findings = validate_pir_review.validate_review(review, validate_pir_review.load_schema())
    paths = {f.path for f in findings.items if f.rule == "REVIEW-PARTY-PLACEHOLDER"}
    assert paths == {"$.reviewer", "$.findings[0].waiver.by"}, party


def test_the_reviewer_persona_is_a_party() -> None:
    review = _go_review()
    assert review["reviewer"] == "pir-reviewer"
    findings = validate_pir_review.validate_review(review, validate_pir_review.load_schema())
    assert not [f for f in findings.items if f.rule == "REVIEW-PARTY-PLACEHOLDER"]


def test_coverage_is_held_to_the_blame_standard() -> None:
    review = _go_review()
    review["coverage"]["five_whys"] = "The chains are fine, though the deployer was careless."
    findings = validate_pir_review.validate_review(review, validate_pir_review.load_schema())
    assert any(f.rule == "REVIEW-BLAME-LANGUAGE" and f.path == "$.coverage.five_whys" for f in findings.items)


@pytest.mark.parametrize(
    ("relative", "misfiled"),
    [
        ("reviews/x.json", True),
        ("reviews/order-capture/archive/20260912T090000Z-pir-reviewer.json", True),
        ("reviews/order-capture/20260912T090000Z-pir-reviewer.json", False),
        ("elsewhere/x.json", False),
    ],
)
def test_only_the_stem_depth_is_a_review_filing(tmp_path: Path, relative: str, misfiled: bool) -> None:
    review = _go_review()
    review["subject"]["path"] = "pirs/order-capture.yaml"
    out = validate_pir_review.Findings()
    validate_pir_review.validate_filing(review, tmp_path / relative, tmp_path, out)
    assert any(f.rule == "REVIEW-FILING" for f in out.items) is misfiled


# ------------------------------------------------------------------- folding, every list

LRM, VS16, CGJ, ACUTE, RLI, INVISIBLE_TIMES = (
    chr(0x200E),
    chr(0xFE0F),
    chr(0x034F),
    chr(0x0301),
    chr(0x2067),
    chr(0x2062),
)
CYRILLIC_TE = chr(0x0422)


@pytest.mark.parametrize(
    "owner",
    [
        f"T{ZWSP}BD",
        f"{CYRILLIC_TE}BD",
        f"{ZWSP}Product owner",
        f"HUMAN_{ZWSP}CONFIRM_OWNER",
        f"T{LRM}BD",
        f"T{VS16}BD",
        f"T{CGJ}BD",
        f"n{RLI}one yet",
        f"Product owne{ACUTE}r",
    ],
)
def test_owner_lists_read_folded_text(owner: str) -> None:
    """The placeholder, role and leading-placeholder lists read the text as the blame lexicon does."""
    assert validate_pir.is_placeholder_owner(owner), ascii(owner)


@pytest.mark.parametrize("evidence", [f"{ZWSP}see above", f"T{LRM}BD", f"dit{CGJ}to"])
def test_evidence_lists_read_folded_text(evidence: str) -> None:
    assert validate_pir.evidence_placeholder(evidence), ascii(evidence)


@pytest.mark.parametrize(
    "text",
    [
        f"hum{LRM}an error",
        f"huma{ACUTE}n error",
        f"hum{VS16}an error",
        f"hum{CGJ}an error",
        f"hum{RLI}an error",
        f"hum{INVISIBLE_TIMES}an error",
        "human.error",
        "human/error",
        "care.lessly",
    ],
)
def test_blame_reads_the_wider_invisible_set_and_separators(text: str) -> None:
    assert validate_pir.blame_terms_in(
        f"In the end {text}, as the record shows.", validate_pir.blame_patterns()
    )


@pytest.mark.parametrize(
    "text",
    [
        "The change was approved by a human. Error budgets were not consulted.",
        "The config moved from v2.1 to v2.4 at 09:12.",
        "The runbook lives at ops/human-factors/error-budgets.md.",
    ],
)
def test_a_full_stop_that_ends_a_sentence_does_not_join_words(text: str) -> None:
    assert validate_pir.blame_terms_in(text, validate_pir.blame_patterns()) == []


@pytest.mark.parametrize(
    "owner",
    [
        "José Núñez (Order Capture team lead)",
        "Zoë Brontë",
        "François Châtelet, Change Management practice lead",
        "Сергей Петров",
    ],
)
def test_a_real_accented_name_folds_without_a_finding(owner: str, gate) -> None:
    assert not validate_pir.is_placeholder_owner(owner), owner
    packet = _packet()
    packet["action_items"][0]["owner"] = owner
    packet["document_control"]["pir_owner"] = owner
    assert not {"PIR-OWNER-PLACEHOLDER", "PIR-PLACEHOLDER-TEXT", "PIR-BLAME-LANGUAGE"} & _rules(packet, gate)


def test_fold_drops_marks_and_format_characters_and_leaves_ascii_alone() -> None:
    assert validate_pir.fold(f"José T{ZWSP}B{LRM}D huma{ACUTE}n {CYRILLIC_TE}BD") == "Jose TBD human TBD"
    plain = "Order Capture API, 11% 5xx (09:12-10:26 AEST)"
    assert validate_pir.fold(plain) is plain


# ---------------------------------------------------------- vague actions, every sentence


def _vague_findings(statement: str, gate) -> list[tuple[str, str]]:
    packet = _packet()
    packet["action_items"][0]["statement"] = statement
    return [
        (f.rule, f.severity)
        for f in validate_pir.validate_packet(packet, *gate).items
        if f.rule.startswith("PIR-AI-VAGUE")
    ]


@pytest.mark.parametrize(
    "statement",
    [
        "Agreed at the GO review. Investigate the alert thresholds and the pool sizing.",
        "See CA-2. Investigate the alert thresholds and look into the pool sizing.",
        "Add the saturation panel to the template. Review it with each service team.",
        "Add the saturation panel to the template. (Each team to confirm) Monitor adoption.",
    ],
)
def test_a_vague_verb_opening_a_later_sentence_is_a_warning(statement: str, gate) -> None:
    assert _vague_findings(statement, gate) == [("PIR-AI-VAGUE-LATER-SENTENCE", validate_pir.WARNING)]


@pytest.mark.parametrize(
    "statement",
    [
        "(Owner to confirm scope) Investigate the pool sizing.",
        "[Scope TBC with the COE] Review the change policy.",
        "By 2026-10-10, (pending budget) assess the pool defaults.",
        "Investigate the alert thresholds. Record in the wiki. Decision.",
        "Monitor the connection pool. Alert. 80%.",
    ],
)
def test_a_leading_aside_or_stuffed_sentences_do_not_lift_the_block(statement: str, gate) -> None:
    assert _vague_findings(statement, gate) == [("PIR-AI-VAGUE", validate_pir.ERROR)]


def test_a_later_sentence_that_names_its_output_is_not_a_finding(gate) -> None:
    statement = (
        "Add the saturation panel to the template. Monitor pool saturation with a new alert at 80%, "
        "paging the Order Capture on-call."
    )
    assert _vague_findings(statement, gate) == []


def test_the_first_sentence_blocks_and_each_later_one_is_reported_too(gate) -> None:
    statement = "Investigate the alert thresholds. Review the pool defaults."
    assert _vague_findings(statement, gate) == [
        ("PIR-AI-VAGUE", validate_pir.ERROR),
        ("PIR-AI-VAGUE-LATER-SENTENCE", validate_pir.WARNING),
    ]


def test_a_verb_mid_way_through_a_later_sentence_is_allowed(gate) -> None:
    statement = (
        "Add a saturation panel to the standard template. Teams can then review pool state without an "
        "ad-hoc query."
    )
    assert _vague_findings(statement, gate) == []


def test_keywords_in_the_verbs_own_sentence_still_downgrade_it(gate) -> None:
    """A known limit, left to the reviewer's check of the item: within one sentence, clauses joined
    by semicolons can carry the remediation's keywords without saying anything ("Review the change
    policy; update; decision."). The warning makes a passing review address it."""
    assert _vague_findings("Review the change policy; update; decision.", gate) == [
        ("PIR-AI-VAGUE", validate_pir.WARNING)
    ]


def test_a_long_aside_is_scanned_in_linear_time(gate) -> None:
    import time

    statement = "(" + "x" * 50_000 + " Investigate the pool."
    started = time.perf_counter()
    _vague_findings(statement, gate)
    assert time.perf_counter() - started < 2


def test_the_worked_examples_open_no_sentence_with_a_vague_verb(gate) -> None:
    for example in sorted((REPO_ROOT / "examples" / "good").glob("*.yaml")):
        packet = yaml.safe_load(example.read_text(encoding="utf-8"))
        findings = validate_pir.validate_packet(packet, *gate).items
        assert not [f for f in findings if f.rule.startswith("PIR-AI-VAGUE")], example.name


def test_marks_in_other_scripts_are_kept_so_different_words_stay_different() -> None:
    """A Devanagari or Thai vowel sign is part of the word: dropping it would make two different
    whys compare equal."""
    devanagari_kul, devanagari_kal = "\u0915\u0941\u0932", "\u0915\u0932"
    thai_a, thai_b = "\u0e44\u0e21\u0e48\u0e14\u0e35", "\u0e44\u0e21\u0e49\u0e14\u0e35"
    assert validate_pir.core_text(devanagari_kul) != validate_pir.core_text(devanagari_kal)
    assert validate_pir.core_text(thai_a) != validate_pir.core_text(thai_b)


def test_a_word_wholly_in_cyrillic_keeps_its_letters() -> None:
    """Lookalikes are read as Latin only inside a word that also holds a Latin letter: a Russian
    abbreviation that happens to look like "TBC" is not a placeholder."""
    assert validate_pir.placeholder_mark("\u0417\u0430\u043c\u0435\u043d\u0430 \u0422\u0412\u0421") is None
    assert validate_pir.placeholder_mark("\u0422\u043ed\u043e") == "Todo"


def test_a_full_stop_before_a_capital_is_a_sentence_end_not_a_join() -> None:
    assert (
        validate_pir.blame_terms_in("Paged the human.Error budgets were fine.", validate_pir.blame_patterns())
        == []
    )


def test_every_later_sentence_is_read_past_a_satisfied_one(gate) -> None:
    statements = [
        "Add a pool limit. Monitor pool saturation with a new alert at 80%. Investigate the cause.",
        "Monitor pool saturation with a new alert at 80%. Investigate the cause.",
    ]
    assert _vague_findings(statements[0], gate) == [("PIR-AI-VAGUE-LATER-SENTENCE", validate_pir.WARNING)]
    assert _vague_findings(statements[1], gate) == [
        ("PIR-AI-VAGUE", validate_pir.WARNING),
        ("PIR-AI-VAGUE-LATER-SENTENCE", validate_pir.WARNING),
    ]


@pytest.mark.parametrize(
    "statement",
    ["(Per A. Example) Investigate the pool.", "(Owner: A. Example) Investigate the pool and fix it."],
)
def test_an_initial_inside_a_leading_aside_does_not_end_the_sentence(statement: str, gate) -> None:
    assert _vague_findings(statement, gate) == [("PIR-AI-VAGUE", validate_pir.ERROR)]


@pytest.mark.parametrize(
    "statement", ["Add an alert\nInvestigate the pool.", "Add an alert:\n- Investigate the pool."]
)
def test_a_line_break_ends_a_sentence(statement: str, gate) -> None:
    assert _vague_findings(statement, gate) == [("PIR-AI-VAGUE-LATER-SENTENCE", validate_pir.WARNING)]


def test_the_actor_rule_still_reads_a_semicolon_as_a_sentence_break(gate) -> None:
    packet = _packet()
    packet["five_whys"][0]["root_cause"] = (
        "The change was never load tested; the engineer deployed it at 09:12."
    )
    assert "PIR-ROOTCAUSE-ACTOR" in _rules(packet, gate)


# --------------------------------------------------------------------------- packet arithmetic


def _lifecycle(packet: dict, **instants: str) -> dict:
    """The packet with the named lifecycle instants replaced and the declared timings dropped, so
    only the rule under test speaks to the timestamps."""
    packet.pop("key_timings", None)
    packet["document_control"]["timestamps"].update(instants)
    return packet


def _findings(packet: dict, gate, rule: str) -> list[validate_pir.Finding]:
    return [f for f in validate_pir.validate_packet(packet, *gate).items if f.rule == rule]


AT_IMPACT = "2026-09-03T09:12:00+10:00"
ONE_INSTANT = {"detected_at": AT_IMPACT, "cause_confirmed_at": AT_IMPACT, "mitigated_at": AT_IMPACT}


@pytest.mark.parametrize(
    ("resolved_at", "collapsed"),
    [
        (AT_IMPACT, True),
        ("2026-09-03T09:12:01+10:00", True),
        ("2026-09-03T09:12:59+10:00", True),
        ("2026-09-02T23:12:30Z", True),
        ("2026-09-03T09:13:00+10:00", False),
        ("2026-09-03T10:47:00+10:00", False),
    ],
)
def test_a_lifecycle_under_a_minute_is_collapsed_whatever_resolved_at_says(
    resolved_at: str, collapsed: bool, gate
) -> None:
    packet = _lifecycle(_packet(), **ONE_INSTANT, resolved_at=resolved_at)
    assert bool(_findings(packet, gate, "PIR-TIMESTAMPS-COLLAPSED")) is collapsed


def test_a_near_miss_is_a_warning_not_a_block(gate) -> None:
    """Customer impact of 0 minutes is legitimate (a near miss): the first four instants coincide and
    resolution takes time. Three or more zero timings are worth a person's eye, never a block."""
    packet = _lifecycle(_packet(), **ONE_INSTANT)
    zeros = _findings(packet, gate, "PIR-TIMINGS-ZERO")
    assert [f.severity for f in zeros] == [validate_pir.WARNING]
    assert "4 of the five timings" in zeros[0].message
    assert not _findings(packet, gate, "PIR-TIMESTAMPS-COLLAPSED")


def test_a_collapsed_lifecycle_is_reported_once_not_twice(gate) -> None:
    packet = _lifecycle(_packet(), **ONE_INSTANT, resolved_at="2026-09-03T09:12:01+10:00")
    assert not _findings(packet, gate, "PIR-TIMINGS-ZERO")


def test_resolution_before_impact_is_the_order_rule_not_a_collapse(gate) -> None:
    packet = _lifecycle(_packet(), **ONE_INSTANT, resolved_at="2026-09-03T09:11:30+10:00")
    rules = _rules(packet, gate)
    assert "PIR-TIME-ORDER" in rules
    assert not {"PIR-TIMESTAMPS-COLLAPSED", "PIR-TIMINGS-ZERO"} & rules


def test_two_zero_timings_are_not_a_finding(gate) -> None:
    packet = _lifecycle(_packet(), detected_at=AT_IMPACT, cause_confirmed_at=AT_IMPACT)
    assert not _findings(packet, gate, "PIR-TIMINGS-ZERO")
    assert not _findings(_packet(), gate, "PIR-TIMINGS-ZERO")


@pytest.mark.parametrize(
    ("duration", "caught"),
    [
        ("See FIG-1 for the window.", True),
        ("Unknown; refer to INC-2026-0412.", True),
        ("From 09:12 to 10:26.", True),
        ("On 2026-09-03.", True),
        ("Through the morning of 3 September.", True),
        ("Not known.", True),
        ("74 minutes", False),
        ("About 2 hours, from 09:12.", False),
        ("74 minutes of failed submissions (09:12 to 10:26), plus 21 minutes of delayed delivery.", False),
    ],
)
def test_a_duration_needs_a_figure_not_digits_in_an_id_a_date_or_a_time(
    duration: str, caught: bool, gate
) -> None:
    packet = _packet()
    packet["customer_impact"]["duration"] = duration
    assert bool(_findings(packet, gate, "PIR-IMPACT-DURATION")) is caught


@pytest.mark.parametrize(
    ("reason", "caught"),
    [
        ("see Q-001", True),
        ("See Q-001.", True),
        ("Q-001", True),
        ("as Q-001", True),
        ("Q-001, FIG-2", True),
        # Limits, judged in the customer-impact check: the list holds "see above", not every way of
        # pointing elsewhere.
        ("refer to Q-001", False),
        ("see Q-001 and Q-002", False),
        ("the gateway logs were rotated before the count; see Q-001", False),
    ],
)
def test_a_not_determined_reason_that_is_only_a_reference_gives_none(reason: str, caught: bool, gate) -> None:
    packet = _packet()
    packet["customer_impact"]["how_many"] = f"not determined: {reason}"
    found = _findings(packet, gate, "PIR-IMPACT-QUANTIFIED")
    assert bool(found) is caught
    if caught:
        assert "only a reference to Q-001" in found[0].message


@pytest.mark.parametrize(
    ("value", "caught"),
    [
        ("11% averaged over the window", True),
        ("Averages 0.2%", True),
        ("averaging 470 per minute", True),
        ("0.2% on average", True),
        ("leverages 0.2% headroom", False),
        ("Peak 11%", False),
    ],
)
def test_every_form_of_average_is_an_average(value: str, caught: bool, gate) -> None:
    packet = _packet()
    packet["metrics"]["summary"][0]["normal_baseline"] = value
    assert bool(_findings(packet, gate, "PIR-METRIC-AVERAGE")) is caught


@pytest.mark.parametrize(
    ("collection", "index", "value", "ambiguous"),
    [
        ("action_items", 1, "AI-01", True),
        ("corrective_actions", 1, "CA-001", True),
        ("action_items", 0, "AI-01", False),
        ("action_items", 1, "AI-10", False),
    ],
)
def test_ids_that_differ_only_by_leading_zeros_are_ambiguous(
    collection: str, index: int, value: str, ambiguous: bool, gate
) -> None:
    """AI-01 beside AI-1 is a clash; AI-01 alone is only a numbering style."""
    packet = _packet()
    packet[collection][index]["id"] = value
    found = _findings(packet, gate, "PIR-ID-AMBIGUOUS")
    assert len(found) == int(ambiguous)
    assert all(f.severity == validate_pir.WARNING for f in found)


def test_an_exact_duplicate_is_the_duplicate_rule_alone(gate) -> None:
    packet = _packet()
    packet["action_items"][1]["id"] = "AI-1"
    rules = _rules(packet, gate)
    assert "PIR-ID-DUPLICATE" in rules
    assert "PIR-ID-AMBIGUOUS" not in rules


@pytest.mark.parametrize(
    ("date", "early"),
    [("2026-09-02", True), ("2025-01-01", True), ("2026-09-03", False), ("2026-09-08", False)],
)
def test_a_review_stage_before_mitigation_is_refused(date: str, early: bool, gate) -> None:
    packet = _packet()
    packet["review"]["stages"][0]["date"] = date
    found = _findings(packet, gate, "PIR-REVIEW-BEFORE-MITIGATION")
    assert [f.path for f in found] == (["$.review.stages[0].date"] if early else [])


@pytest.mark.parametrize(
    ("stages", "warned"),
    [
        ([("team", "2026-09-08"), ("go", "2026-09-07")], ["$.review.stages[1].date"]),
        ([("go", "2026-09-07"), ("team", "2026-09-08")], ["$.review.stages[0].date"]),
        ([("team", "2026-09-08"), ("go", "2026-09-08")], []),
        (
            [("team", "2026-09-08"), ("go", "2026-09-12"), ("exec_go", "2026-09-10")],
            ["$.review.stages[2].date"],
        ),
        ([("team", "2026-09-08"), ("exec_go", "2026-09-07")], ["$.review.stages[1].date"]),
        ([("stakeholder_alignment", "2026-09-05"), ("team", "2026-09-08")], []),
    ],
)
def test_review_stages_run_in_order(stages: list[tuple[str, str]], warned: list[str], gate) -> None:
    packet = _packet()
    template = packet["review"]["stages"][0]
    packet["review"]["stages"] = [{**template, "stage": kind, "date": day} for kind, day in stages]
    found = _findings(packet, gate, "PIR-REVIEW-STAGE-ORDER")
    assert [f.path for f in found] == warned
    assert all(f.severity == validate_pir.WARNING for f in found)


def test_a_malformed_stage_date_or_lifecycle_is_left_to_its_own_rule(gate) -> None:
    packet = _packet()
    packet["review"]["stages"][0]["date"] = "2026-13-01"
    packet["document_control"]["timestamps"]["mitigated_at"] = "not a time"
    rules = _rules(packet, gate)
    assert "PIR-DATE-INVALID" in rules
    assert not {"PIR-REVIEW-BEFORE-MITIGATION", "PIR-REVIEW-STAGE-ORDER"} & rules


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        ("reviews/s/20260912T090000Z-pir-reviewer.json", "2026-09-12T09:00:00+00:00"),
        ("reviews/s/20261312T090000Z-pir-reviewer.json", None),
        ("reviews/s/notes.json", None),
        ("reviews/20260912T090000Z-pir-reviewer.json", None),
        ("elsewhere/s/20260912T090000Z-pir-reviewer.json", None),
    ],
)
def test_a_filed_review_names_when_it_was_filed(tmp_path: Path, relative: str, expected: str | None) -> None:
    filed = validate_pir_review.filed_at(tmp_path / relative, tmp_path)
    assert (filed.isoformat() if filed else None) == expected


@pytest.mark.parametrize(
    ("answered_at", "late"),
    [
        ("2099-01-01", True),
        ("2026-09-13", True),
        ("2026-09-12T09:00:01Z", True),
        ("2026-09-12T19:00:01+10:00", True),
        ("2026-09-12T19:00:00+10:00", False),
        ("2026-09-12", False),
        ("2026-09-12T08:59:59Z", False),
        ("2026-09-07", False),
    ],
)
def test_a_ledger_answer_after_the_review_was_filed_is_reported(
    tmp_path: Path, answered_at: str, late: bool
) -> None:
    ledger = yaml.safe_load(RESOLVED.read_text(encoding="utf-8"))
    ledger["questions"][0]["answered_at"] = answered_at
    (tmp_path / "clarifications").mkdir()
    (tmp_path / "clarifications" / "l.yaml").write_text(yaml.safe_dump(ledger), encoding="utf-8")
    review = _go_review()
    review["clarification_ledgers"] = ["clarifications/l.yaml"]
    out = validate_pir_review.Findings()
    filed = tmp_path / "reviews" / "s" / "20260912T090000Z-pir-reviewer.json"
    validate_pir_review.validate_ledger_dates(review, filed, tmp_path, out)
    assert [(f.rule, f.severity, f.path) for f in out.items] == (
        [("REVIEW-LEDGER-AFTER-FILING", validate_pir.WARNING, "$.clarification_ledgers[0]")] if late else []
    )
    unfiled = validate_pir_review.Findings()
    validate_pir_review.validate_ledger_dates(review, None, tmp_path, unfiled)
    assert unfiled.items == []


def test_a_bare_date_is_late_only_once_it_has_begun_everywhere(tmp_path: Path) -> None:
    """A review filed at 11:00 UTC on the 12th was filed on the 13th east of UTC+13, so an answer
    dated the 13th may have come first; one filed at 09:00 UTC was not."""
    assert validate_pir_ledger.after(
        validate_pir_ledger.parse_ledger_date("2026-09-13"),
        validate_pir.parse_timestamp("2026-09-12T09:59:59Z"),
    )
    assert not validate_pir_ledger.after(
        validate_pir_ledger.parse_ledger_date("2026-09-13"),
        validate_pir.parse_timestamp("2026-09-12T11:00:00Z"),
    )


def test_late_answers_are_reported_once_per_ledger(tmp_path: Path) -> None:
    ledger = yaml.safe_load(RESOLVED.read_text(encoding="utf-8"))
    for question in ledger["questions"]:
        question["answered_at"] = "2099-01-01"
    (tmp_path / "l.yaml").write_text(yaml.safe_dump(ledger), encoding="utf-8")
    review = _go_review()
    review["clarification_ledgers"] = ["l.yaml"]
    out = validate_pir_review.Findings()
    filed = tmp_path / "reviews" / "s" / "20260912T090000Z-pir-reviewer.json"
    validate_pir_review.validate_ledger_dates(review, filed, tmp_path, out)
    assert len(out.items) == 1
    assert all(f"{q['id']} (2099-01-01)" in out.items[0].message for q in ledger["questions"])


@pytest.mark.parametrize("stamp", ["20261399T000000Z", "20260230T090000Z", "20260912T240000Z"])
def test_a_filing_name_for_no_real_time_is_misfiled(tmp_path: Path, stamp: str) -> None:
    """Otherwise an impossible stamp would switch the answer-date bound off unseen."""
    review = _go_review()
    review["subject"]["path"] = "pirs/s.yaml"
    out = validate_pir_review.Findings()
    validate_pir_review.validate_filing(
        review, tmp_path / "reviews" / "s" / f"{stamp}-pir-reviewer.json", tmp_path, out
    )
    assert [f.rule for f in out.items] == ["REVIEW-FILING"]
    assert "no real time" in out.items[0].message


def test_a_stage_is_judged_against_mitigation_in_its_own_offset(gate) -> None:
    """Mitigated at 01:00 on the 3rd at +10:00 is the 2nd in UTC: a review on the 2nd is still early."""
    packet = _lifecycle(
        _packet(),
        impact_start="2026-09-03T00:10:00+10:00",
        detected_at="2026-09-03T00:20:00+10:00",
        cause_confirmed_at="2026-09-03T00:40:00+10:00",
        mitigated_at="2026-09-03T01:00:00+10:00",
        resolved_at="2026-09-03T01:30:00+10:00",
    )
    packet["review"]["stages"][0]["date"] = "2026-09-02"
    assert [f.path for f in _findings(packet, gate, "PIR-REVIEW-BEFORE-MITIGATION")] == [
        "$.review.stages[0].date"
    ]


def test_a_duplicate_beside_a_zero_padded_twin_is_reported_once_each(gate) -> None:
    packet = _packet()
    packet["action_items"][1]["id"] = "AI-01"
    packet["action_items"][2]["id"] = "AI-01"
    rules = [
        f.rule for f in validate_pir.validate_packet(packet, *gate).items if f.rule.startswith("PIR-ID-")
    ]
    assert sorted(rules) == ["PIR-ID-AMBIGUOUS", "PIR-ID-DUPLICATE"]


@pytest.mark.parametrize(
    "duration",
    [
        f"See FIG{chr(0x2011)}1 for the window.",
        f"See FIG{chr(0x2013)}1.",
        f"See {chr(0xFF26)}{chr(0xFF29)}{chr(0xFF27)}-1.",
    ],
)
def test_an_id_spelled_with_another_dash_or_fullwidth_letters_is_still_an_id(duration: str, gate) -> None:
    packet = _packet()
    packet["customer_impact"]["duration"] = duration
    assert _findings(packet, gate, "PIR-IMPACT-DURATION")


@pytest.mark.parametrize(
    "reason", ["see: Q-001", "see - Q-001", f"see Q{chr(0x2011)}001", f"see {chr(0xFF31)}-001"]
)
def test_a_reference_reason_is_read_through_punctuation_and_folding(reason: str, gate) -> None:
    packet = _packet()
    packet["customer_impact"]["how_many"] = f"not determined: {reason}"
    assert _findings(packet, gate, "PIR-IMPACT-QUANTIFIED")


@pytest.mark.parametrize("value", [f"aver{chr(0x301)}age 3%", f"a{ZWSP}verage 3%"])
def test_an_average_hidden_by_a_mark_or_an_invisible_is_an_average(value: str, gate) -> None:
    packet = _packet()
    packet["metrics"]["summary"][0]["normal_baseline"] = value
    assert _findings(packet, gate, "PIR-METRIC-AVERAGE")
