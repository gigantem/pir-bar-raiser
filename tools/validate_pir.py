#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""validate_pir.py: the PIR gate, and the producer of the gap report the interview is built from.

Two layers:

1. **Schema** (schemas/pir-packet.schema.json): presence, types, closed vocabularies, identifier
   formats. Reported as PIR-SCHEMA.
2. **Semantics**: ordering, derivation, traceability and the lexicons. Every finding carries a
   stable rule id (``PIR-...``), the template section it belongs to, a severity and a path, so
   it can be named, counted, grouped by section by the interview generator, and asserted on
   individually.

Exit code: 1 when any packet carries an error-severity finding, 0 otherwise, and 2 when it could not
run: a wrong argument, an unreadable schema or one without the timestamp and date shapes, a packet
that cannot be opened, or a fault in the validator itself, when a packet's findings are incomplete.
Warnings never change the exit code unless ``--warnings-as-errors`` is given; they are still written
to the gap report, because the interview asks about them too. Each verdict and its findings are
printed on stdout; progress and the reason a run stopped go to stderr.

The lexicons are read from catalogs/ so that there is one definition of "blaming" and "vague"
shared by the validator, the interview and the template appendix.
"""

from __future__ import annotations

import argparse
import functools
import itertools
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

if sys.version_info < (3, 12):  # noqa: UP036 - the floor guard is for interpreters below the target
    raise RuntimeError(
        f"validate_pir.py requires Python 3.12 or later; running under {sys.version.split()[0]}. "
        "Run the PIR tools with a Python 3.12 or later interpreter."
    )

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lexicon_matcher
import verdict_v1
from lexicon_matcher import (
    ACTION_SENTENCE_BREAK as ACTION_SENTENCE_BREAK,
)
from lexicon_matcher import (
    ALPHABETIC_SCRIPTS as ALPHABETIC_SCRIPTS,
)
from lexicon_matcher import (
    CLAUSE_BREAK as CLAUSE_BREAK,
)
from lexicon_matcher import (
    CONFUSABLES as CONFUSABLES,
)
from lexicon_matcher import (
    INTRAWORD as INTRAWORD,
)
from lexicon_matcher import (
    INVISIBLE_CATEGORIES as INVISIBLE_CATEGORIES,
)
from lexicon_matcher import (
    JOINING_DOT as JOINING_DOT,
)
from lexicon_matcher import (
    LATIN_LETTER as LATIN_LETTER,
)
from lexicon_matcher import (
    LEADING_ASIDE as LEADING_ASIDE,
)
from lexicon_matcher import (
    MIXED_SCRIPT_WORD as MIXED_SCRIPT_WORD,
)
from lexicon_matcher import (
    SEPARATORS as SEPARATORS,
)
from lexicon_matcher import (
    VAGUE_MODAL as VAGUE_MODAL,
)
from lexicon_matcher import (
    VAGUE_PREAMBLE as VAGUE_PREAMBLE,
)
from lexicon_matcher import (
    VAGUE_SUBJECT as VAGUE_SUBJECT,
)
from lexicon_matcher import (
    VagueOpening as VagueOpening,
)
from lexicon_matcher import (
    VagueTerm as VagueTerm,
)
from lexicon_matcher import (
    action_sentences as action_sentences,
)
from lexicon_matcher import (
    blame_terms_in as blame_terms_in,
)
from lexicon_matcher import (
    fold as fold,
)
from lexicon_matcher import (
    lexicon_views as lexicon_views,
)
from lexicon_matcher import (
    opening_term as opening_term,
)
from lexicon_matcher import (
    read_lookalikes as read_lookalikes,
)
from lexicon_matcher import (
    vague_openings as vague_openings,
)

try:
    import safe_loader
    import yaml
    from jsonschema import Draft202012Validator
    from safe_loader import (
        MAX_DOCUMENT_BYTES as MAX_DOCUMENT_BYTES,
    )
    from safe_loader import (
        MAX_DOCUMENT_DEPTH as MAX_DOCUMENT_DEPTH,
    )
    from safe_loader import (
        PACKET_MAX_BYTES as PACKET_MAX_BYTES,
    )
    from safe_loader import (
        SUPPORTED_SUFFIXES as SUPPORTED_SUFFIXES,
    )
    from safe_loader import (
        TELEMETRY_MAX_BYTES as TELEMETRY_MAX_BYTES,
    )
    from safe_loader import (
        YAML_MERGE_TAG as YAML_MERGE_TAG,
    )
    from safe_loader import (
        NoAliasLoader as NoAliasLoader,
    )
    from safe_loader import (
        SafeLoaderError as SafeLoaderError,
    )
    from safe_loader import (
        SafeLoaderYAMLError as SafeLoaderYAMLError,
    )
    from safe_loader import (
        _refuse_repeated_keys as _refuse_repeated_keys,
    )
    from safe_loader import (
        contained_path as contained_path,
    )
    from safe_loader import (
        load_document as load_document,
    )
    from safe_loader import (
        nesting_depth as nesting_depth,
    )
    from safe_loader import (
        parse_document as parse_document,
    )
    from safe_loader import (
        parse_json_document as parse_json_document,
    )
    from safe_loader import (
        read_bounded_text as read_bounded_text,
    )
except ImportError as _imp_exc:
    if __name__ == "__main__":
        print(
            f"ERROR: missing required runtime dependency ({_imp_exc.name or _imp_exc}); "
            "install the PIR requirements before running validate_pir.py",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    raise

TOOL_VERSION = "0.3.0"

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA_PATH = REPO_ROOT / "schemas" / "pir-packet.schema.json"
BLAME_LEXICON_PATH = REPO_ROOT / "catalogs" / "blame-lexicon.yaml"
VAGUE_ACTION_LEXICON_PATH = REPO_ROOT / "catalogs" / "vague-action-lexicon.yaml"

ERROR = "error"
WARNING = "warning"

# ------------------------------------------------------------------------------ the rule table
#
# Every rule this validator can emit, with the template section it belongs to and its default
# severity. tools/validate_catalogs.py asserts that catalogs/pir-section-expectations.yaml lists
# exactly these ids under exactly these sections, so a rule cannot exist without a home in the
# guidance and the guidance cannot name a rule that does not fire.
RULES: dict[str, tuple[str, str]] = {
    "PIR-SCHEMA": ("cross_cutting", ERROR),
    "PIR-BLAME-LANGUAGE": ("cross_cutting", ERROR),
    "PIR-ID-DUPLICATE": ("cross_cutting", ERROR),
    "PIR-ID-AMBIGUOUS": ("cross_cutting", WARNING),
    "PIR-OWNER-PLACEHOLDER": ("cross_cutting", ERROR),
    "PIR-DATE-INVALID": ("cross_cutting", ERROR),
    "PIR-EVIDENCE-PLACEHOLDER": ("cross_cutting", ERROR),
    "PIR-PLACEHOLDER-TEXT": ("cross_cutting", ERROR),
    "PIR-TIME-ORDER": ("document_control", ERROR),
    "PIR-TIMESTAMPS-COLLAPSED": ("document_control", ERROR),
    "PIR-TIMINGS-DECLARED": ("document_control", ERROR),
    "PIR-TIMINGS-ZERO": ("document_control", WARNING),
    "PIR-DUE-DRAFT-LATE": ("document_control", WARNING),
    "PIR-DUE-PUBLISH-LATE": ("document_control", WARNING),
    "PIR-DUE-BEFORE-INCIDENT": ("document_control", ERROR),
    "PIR-SUMMARY-SERVICE": ("summary", ERROR),
    "PIR-SUMMARY-NUMBER": ("summary", ERROR),
    "PIR-SUMMARY-DATE": ("summary", ERROR),
    "PIR-TIMELINE-ORDER": ("timeline", ERROR),
    "PIR-TIMELINE-PHASE-MISSING": ("timeline", ERROR),
    "PIR-TIMELINE-ANCHOR": ("timeline", ERROR),
    "PIR-TIMELINE-NO-DIAGNOSIS": ("timeline", WARNING),
    "PIR-FIGURES-NONE": ("metrics", ERROR),
    "PIR-FIGURE-BASELINE": ("metrics", ERROR),
    "PIR-FIGURE-ANNOTATED": ("metrics", ERROR),
    "PIR-METRIC-SUMMARY-EMPTY": ("metrics", ERROR),
    "PIR-METRIC-AVERAGE": ("metrics", WARNING),
    "PIR-IMPACT-QUANTIFIED": ("customer_impact", ERROR),
    "PIR-IMPACT-DURATION": ("customer_impact", ERROR),
    "PIR-MISSED-AREAS": ("response_analysis", ERROR),
    "PIR-CHANNELS-NONE": ("response_analysis", ERROR),
    "PIR-CHANNEL-NO-CHAIN": ("response_analysis", ERROR),
    "PIR-CHAIN-UNKNOWN-CHANNEL": ("response_analysis", ERROR),
    "PIR-CHAIN-KINDS": ("five_whys", ERROR),
    "PIR-CHAIN-PRIOR-ACTIONS": ("five_whys", ERROR),
    "PIR-WHY-DEPTH": ("five_whys", ERROR),
    "PIR-WHY-SHALLOW": ("five_whys", WARNING),
    "PIR-ROOTCAUSE-ACTOR": ("five_whys", ERROR),
    "PIR-WHY-REPEATED": ("five_whys", WARNING),
    "PIR-CHAIN-DUPLICATE": ("five_whys", WARNING),
    "PIR-LESSONS-NONE": ("lessons", ERROR),
    "PIR-LESSON-RC-UNKNOWN": ("lessons", ERROR),
    "PIR-RC-NO-LESSON": ("lessons", ERROR),
    "PIR-CA-NONE": ("corrective_actions", ERROR),
    "PIR-CA-LL-UNKNOWN": ("corrective_actions", ERROR),
    "PIR-LESSON-NO-CA": ("corrective_actions", ERROR),
    "PIR-CA-NO-HALVING": ("corrective_actions", WARNING),
    "PIR-AI-NONE": ("action_items", ERROR),
    "PIR-AI-CA-UNKNOWN": ("action_items", ERROR),
    "PIR-CA-NO-AI": ("action_items", ERROR),
    "PIR-AI-VAGUE": ("action_items", ERROR),
    "PIR-AI-VAGUE-LATER-SENTENCE": ("action_items", WARNING),
    "PIR-AI-NOT-AGREED": ("action_items", ERROR),
    "PIR-AI-DUE-BEFORE-INCIDENT": ("action_items", ERROR),
    "PIR-AI-DUE-FAR": ("action_items", ERROR),
    "PIR-GO-REVIEW-NO-TEAM": ("review", ERROR),
    "PIR-REVIEW-BEFORE-MITIGATION": ("review", ERROR),
    "PIR-REVIEW-STAGE-ORDER": ("review", WARNING),
    "PIR-PUBLISHED-NO-REVIEW": ("review", ERROR),
    "PIR-PUBLISHED-OPEN-QUESTION": ("review", ERROR),
}

#: Minimum whys for a chain to count as a chain; below WHY_TYPICAL_FLOOR it is a warning.
WHY_MINIMUM = 3
WHY_TYPICAL_FLOOR = 4

#: The deck: draft within 2 to 3 business days, publish within 1 to 2 weeks. Calendar
#: approximations, so the rule stays a warning rather than a verdict on a public holiday.
DRAFT_DUE_MAX_DAYS = 5
PUBLISH_DUE_MAX_DAYS = 14

#: An action item is a concrete, trackable step. One due more than a year after the incident was
#: resolved is a placeholder date ("2099-12-31") or a programme; a programme is tracked as dated
#: milestones within the year.
ACTION_DUE_MAX_DAYS = 365

#: An incident resolved within a minute of its impact starting has no duration on paper: every
#: timing rounds to 0 and no time rule can see it. A near miss (no customer impact, so the first four
#: instants coincide) is legitimate when its resolution took time, so the bound is on the whole span.
COLLAPSED_SPAN = timedelta(minutes=1)
#: Three or more timings of 0 minutes: a near miss, or a lifecycle typed as one instant. A warning,
#: because the first is honest.
ZERO_TIMINGS_MINIMUM = 3

#: The review stages in the order they happen: team, then GO, then executive GO. Stakeholder
#: alignment has no place in the sequence.
REVIEW_STAGE_ORDER = ("team", "go", "exec_go")

#: Values that name nobody, matched against the whole value once it is normalised (lower case,
#: whitespace collapsed, surrounding punctuation and a leading article removed; see `core_text`).
#: A denylist: it proves a value IS a placeholder, never that a value IS a person or a team.
PLACEHOLDER_OWNERS: tuple[str, ...] = (
    "tbd",
    "tba",
    "tbc",
    "todo",
    "unknown",
    "n/a",
    "na",
    "n.a",
    "none",
    "nobody",
    "no one",
    "unassigned",
    "pending",
    "owner",
    "someone",
    "anyone",
    "everyone",
)

#: Bare role words: they say what someone does, not who agreed (accountability is named). Whole-value
#: only, so "Order Capture product owner (A. Example)" and "Platform team" still pass.
ROLE_WORDS: tuple[str, ...] = (
    "product owner",
    "pir owner",
    "service owner",
    "source owner",
    "team",
    "team lead",
    "lead",
    "manager",
    "engineering manager",
    "incident manager",
    "engineer",
    "developer",
    "operator",
    "on-call",
    "on call",
    "oncall",
    "on-call engineer",
    "facilitator",
)

#: Values that name a channel or a tool rather than someone accountable or someone who can be asked:
#: an owner, a reviewer, a waiver's party or a ledger's answerer that is "ChatGPT" or "the interview"
#: names nobody. A denylist matched against the whole normalised value, like the two above: it
#: proves a value IS generic, never that a value IS a person, so "A. Example (Order Capture product
#: owner)" passes and "ChatGPT" does not.
CHANNELS_AND_TOOLS: tuple[str, ...] = (
    "interview",
    "chat",
    "agent",
    "assistant",
    "ai",
    "llm",
    "bot",
    "model",
    "chatgpt",
    "claude",
    "copilot",
    "gemini",
    "me",
    "myself",
    "i",
)

#: Marks of unfinished text that no name, answer or piece of evidence carries, wherever they appear:
#: "Owner: TBD", "N/A (tbc)", "HUMAN_CONFIRM_OWNER", "???".
PLACEHOLDER_MARKS = re.compile(
    r"\b(?:tbd|tba|tbc|todo|fixme)\b|human_confirm|assessor_judgement_required|\?{2,}"
    r"|\bto be (?:decided|confirmed|determined|assigned|agreed)\b",
    re.IGNORECASE,
)

#: A value that opens by naming nobody: "None yet", "Pending confirmation", "Unknown at this time".
#: Owners and answerers only; evidence may legitimately open with "None of the three alerts fired".
LEADING_PLACEHOLDER = re.compile(r"^(?:unknown|n/?a|none|nobody|no one|unassigned|pending|someone|anyone)\b")

#: Whole values that cite no evidence and claim no effect.
EVIDENCE_PLACEHOLDERS: frozenset[str] = frozenset(
    (
        *PLACEHOLDER_OWNERS,
        "see above",
        "see below",
        "as above",
        "same as above",
        "same",
        "ditto",
        "various",
        "misc",
        "other",
        "nothing",
        "evidence",
        "link",
        "url",
        "here",
        "yes",
        "no",
        "ok",
        "prevents recurrence",
        "will prevent recurrence",
        "stops recurrence",
    )
)

#: Timeline phases that must appear, and the lifecycle timestamp each must agree with.
ANCHORED_PHASES: dict[str, str] = {
    "impact_start": "impact_start",
    "detection": "detected_at",
    "mitigated": "mitigated_at",
    "resolved": "resolved_at",
}

REQUIRED_MISSED_AREAS = ("detection", "diagnosis", "remediation")
REQUIRED_CHAIN_KINDS = ("failure", "detection", "resolution")
HALVING_IMPROVEMENTS = frozenset({"ttd", "ttk", "ttr"})

#: A sentence of a root cause whose subject is a person and whose verb is what they did: one why
#: short of the process. Subject position only, sentence by sentence: "The on-call rota
#: failed to include a database specialist" names a rota, not a person, and passes; "The engineers
#: deployed" and a second sentence "An SRE then ran the script" do not.
ACTOR_NOUNS = (
    r"(?:engineers?|operators?|developers?|devs?|sres?|dbas?|admins?|administrators?|responders?|"
    r"on-?call(?:\s+(?:engineers?|responders?|persons?|people|staff))?|persons?|people|individuals?|"
    r"team\s+members?|staff(?:\s+members?)?|employees?|contractors?|someone|somebody|he|she|they)"
)
#: What a person did, past tense and active: an explicit list rather than any "-ed" word, so a cause
#: phrased from the responder's side ("Responders lacked the diagnostic metric") is not mistaken
#: for one. Passive forms ("The engineer was paged") are not actions and are not matched.
ACTOR_VERBS = (
    r"(?:made|forgot|missed|failed|ran|changed|deployed|typed|clicked|pushed|merged|ignored|overlooked|"
    r"skipped|approved|misconfigured|mistyped|misread|executed|applied|released|restarted|deleted|dropped|"
    r"removed|entered|chose|decided|neglected|committed|rolled|raised|lowered|increased|reduced|decreased|"
    r"set|modified|edited|updated|upgraded|downgraded|configured|reconfigured|disabled|enabled|turned|"
    r"killed|stopped|started|triggered|scaled|resized|migrated|shipped|reverted|bypassed|overrode|"
    r"silenced|muted|snoozed|acknowledged|closed|assumed|used|tested|put|took|wrote|broke|left|sent|"
    r"(?:did|had|has|have|was|were|could|would)(?:\s+not|n't|nt)\s+\w+|should\s+have\s+\w+)"
)
ACTOR_ROOT_CAUSE = re.compile(
    r"^\s*(?:[a-z]+,\s+)?(?:(?:because|when|after|since|as|so)\s+)?"
    r"(?:(?:the|an?|our|one|two|three|several|some|a\s+few|multiple|both|that|this)\s+)?"
    r"(?:[\w-]+\s+){0,2}?" + ACTOR_NOUNS + r"\s+"
    r"(?:(?:had|has|have|then|also|accidentally|mistakenly|inadvertently|wrongly|incorrectly|"
    r"manually|just|simply|never)\s+)*" + ACTOR_VERBS + r"\b",
    re.IGNORECASE,
)
SENTENCE_BREAK = re.compile(r"(?<=[.!?;])\s+")
AVERAGE_WORDS = re.compile(r"\b(?:averag(?:e|ed|es|ing)|avg|mean)\b", re.IGNORECASE)
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DAY = (
    r"(?:[0-3]?\d(?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"eleventh|twelfth|thirteenth|fourteenth|fifteenth|sixteenth|seventeenth|eighteenth|nineteenth|"
    r"twentieth|thirtieth|(?:twenty|thirty)[\s-](?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth))"
)
_YEAR = r"(?:19|20)\d{2}"
#: A summary says when: a year, a numeric date, or a month next to a day or a year ("3 September",
#: "the third of September", "Sep 3", "September 2026"). A month prefix inside another word
#: ("decreased", "separate", "marketing") or a bare "may" is not a date.
SUMMARY_DATE = re.compile(
    rf"\b{_YEAR}\b|\b\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?\b"
    rf"|\b{_DAY}(?:\s+of)?\s+{_MONTH}\b|\b{_MONTH}\.?\s+(?:{_DAY}|{_YEAR})\b",
    re.IGNORECASE,
)
#: An identifier with digits in it: "INC-2026-0412", "CHG-88213", "CA-1", "p99". Its digits are neither a
#: figure nor a date ("INC-2026-0412" is not "in 2026").
ID_TOKEN = re.compile(r"\b[A-Za-z]+(?:[-\u2010-\u2015\u2212_/.]?[A-Za-z]*\d)+[A-Za-z]*\b")
#: Digits that are not figures: identifiers, ISO dates and timestamps, times of day, and dates in
#: words. What is left must carry the figure.
NOT_A_FIGURE = re.compile(
    rf"{ID_TOKEN.pattern}"
    rf"|\b\d{{4}}-\d{{2}}-\d{{2}}(?:T[0-9:.]+(?:Z|[+-]\d{{2}}:?\d{{2}})?)?"
    rf"|\b\d{{1,2}}:\d{{2}}(?::\d{{2}})?\b"
    rf"|{SUMMARY_DATE.pattern}",
    re.IGNORECASE,
)
DIGIT = re.compile(r"\d")
NOT_DETERMINED = "not determined:"
#: Punctuation between words, so "see: Q-001" reads as "see above" once the id is read as "above".
PUNCTUATION_RUN = re.compile(r"[^\w\s]+")
#: The zeros that open a number, so "AI-01" and "AI-1" read as the same id.
LEADING_ZEROS = re.compile(r"(?<!\d)0+(?=\d)")


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    section: str
    message: str
    path: str = ""

    def render(self) -> str:
        where = f" (at {self.path})" if self.path else ""
        return f"{self.rule}: {self.message}{where}"


class Findings:
    """Accumulates findings; `rule()` is the only way to add one, so every id is in RULES."""

    def __init__(self) -> None:
        self.items: list[Finding] = []

    def rule(self, rule_id: str, message: str, path: str = "", severity: str | None = None) -> None:
        if rule_id not in RULES:
            raise KeyError(f"unregistered rule id {rule_id}; add it to RULES and the catalog")
        section, default_severity = RULES[rule_id]
        self.items.append(Finding(rule_id, severity or default_severity, section, message, path))

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.items if f.severity == ERROR]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.items if f.severity == WARNING]


# ------------------------------------------------------------------------------------- loading


def load_schema(path: Path = DEFAULT_SCHEMA_PATH) -> dict[str, Any]:
    """The packet schema, refused unless it carries the timestamp and date shapes the time rules read."""
    with path.open(encoding="utf-8") as handle:
        schema = json.load(handle)
    if not isinstance(schema, dict):
        raise ValueError("schema root must be a JSON object")
    schema_shape(schema, "timestamp")
    schema_shape(schema, "date")
    return schema


def schema_shape(schema: dict[str, Any], name: str) -> re.Pattern[str]:
    """The compiled `$defs.<name>.pattern` of `schema`.

    The date rules judge only a value this shape accepts, so a schema without it would switch every
    time rule off without a word; such a schema is refused instead."""
    defs = schema.get("$defs")
    shape = defs.get(name) if isinstance(defs, dict) else None
    pattern = shape.get("pattern") if isinstance(shape, dict) else None
    if not isinstance(pattern, str):
        raise ValueError(
            f"the schema has no $defs.{name}.pattern; the date rules read the {name} shape from it, "
            "and without it they would check nothing"
        )
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"the schema's $defs.{name}.pattern is not a regular expression: {exc}") from exc


def load_lexicon_terms(path: Path) -> list[dict[str, Any]]:
    doc = safe_loader.load_document(path)
    return lexicon_matcher.lexicon_terms_from_doc(doc)


def blame_patterns(path: Path = BLAME_LEXICON_PATH) -> list[tuple[str, re.Pattern[str]]]:
    return lexicon_matcher.blame_patterns_from_doc(safe_loader.load_document(path))


def vague_action_patterns(path: Path = VAGUE_ACTION_LEXICON_PATH) -> list[VagueTerm]:
    return lexicon_matcher.vague_action_patterns_from_doc(safe_loader.load_document(path))


def has_figure(text: str) -> bool:
    """True when `text` carries a digit that is a figure rather than part of an id, a date or a time."""
    return DIGIT.search(NOT_A_FIGURE.sub(" ", fold(text))) is not None


# ------------------------------------------------------------------------------------- helpers


def format_error_path(error_path: list[Any]) -> str:
    formatted = "$"
    for item in error_path:
        formatted += f"[{item}]" if isinstance(item, int) else f".{item}"
    return formatted


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return verdict_v1.parse_rfc3339_timestamp(value, to_utc=False)
    except ValueError:
        return None


def parse_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def whole_minutes(later: datetime, earlier: datetime) -> int:
    return int((later - earlier).total_seconds() // 60)


#: Each of the deck's five timings as the pair of lifecycle instants it runs between.
KEY_TIMING_SPANS: dict[str, tuple[str, str]] = {
    "time_to_detect_minutes": ("detected_at", "impact_start"),
    "time_to_know_minutes": ("cause_confirmed_at", "detected_at"),
    "time_to_remediate_minutes": ("mitigated_at", "cause_confirmed_at"),
    "customer_impact_minutes": ("mitigated_at", "impact_start"),
    "time_to_resolve_minutes": ("resolved_at", "impact_start"),
}


def derive_key_timings(timestamps: dict[str, datetime]) -> dict[str, int]:
    """The deck's five timings, in whole minutes, from the five lifecycle instants."""
    return {
        key: max(0, whole_minutes(timestamps[later], timestamps[earlier]))
        if key == "time_to_remediate_minutes"
        else whole_minutes(timestamps[later], timestamps[earlier])
        for key, (later, earlier) in KEY_TIMING_SPANS.items()
    }


def exact_key_timings(timestamps: dict[str, datetime]) -> dict[str, float]:
    """The same five timings in exact (fractional) minutes, so honest rounding can be told from error."""
    return {
        key: max(0.0, (timestamps[later] - timestamps[earlier]).total_seconds() / 60)
        if key == "time_to_remediate_minutes"
        else (timestamps[later] - timestamps[earlier]).total_seconds() / 60
        for key, (later, earlier) in KEY_TIMING_SPANS.items()
    }


def core_text(value: str) -> str:
    """`value` folded, lower-cased and compared as a whole: whitespace collapsed, surrounding
    punctuation and a leading article removed. An empty result means the value was nothing but
    punctuation."""
    core = " ".join(fold(value).lower().split())
    core = core.strip(" .,:;!?'\"`*_-()[]{}<>@/\\\u2010\u2011\u2012\u2013\u2014\u2015\u2026")
    return re.sub(r"^(?:the|an?)\s+", "", core)


def placeholder_mark(value: Any) -> str | None:
    """The unfinished-text mark anywhere in `value`, folded, or None."""
    if not isinstance(value, str):
        return None
    match = PLACEHOLDER_MARKS.search(fold(value))
    return match.group() if match else None


def owner_placeholder(value: Any) -> str | None:
    """Why `value` names nobody accountable (a placeholder, a bare role, a channel or a tool, nothing),
    or None."""
    if not isinstance(value, str):
        return None
    mark = placeholder_mark(value)
    if mark:
        return mark
    core = core_text(value)
    if not core:
        return "nothing but punctuation"
    if core in PLACEHOLDER_OWNERS or core in ROLE_WORDS or core in CHANNELS_AND_TOOLS:
        return core
    leading = LEADING_PLACEHOLDER.match(core)
    return leading.group() if leading else None


def is_placeholder_owner(value: Any) -> bool:
    return owner_placeholder(value) is not None


def evidence_placeholder(value: Any) -> str | None:
    """Why `value` cites nothing (a placeholder mark, a stock non-answer, nothing), or None."""
    if not isinstance(value, str):
        return None
    mark = placeholder_mark(value)
    if mark:
        return mark
    core = core_text(value)
    if not core:
        return "nothing but punctuation"
    return core if core in EVIDENCE_PLACEHOLDERS else None


def iter_strings(node: Any, path: str = "$"):
    """Every string in the document with its path, for whole-document lexicon checks."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from iter_strings(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from iter_strings(value, f"{path}[{index}]")


def mapping(value: object) -> dict[str, Any]:
    """`value` when it is a mapping, else an empty one: how a rule reads an optional section, so a
    missing or malformed section is reported by its own rule rather than crashing this one."""
    return value if isinstance(value, dict) else {}


def sequence(value: object) -> list[Any]:
    """`value` when it is a list, else an empty one; the list twin of `mapping`."""
    return value if isinstance(value, list) else []


def strings_at(items: Any, key: str) -> set[str]:
    """The string values of `key` across the mappings in `items`. A value of any other type names
    nothing a rule could match, and the schema reports it."""
    return {
        value
        for item in sequence(items)
        if isinstance(item, dict) and isinstance(value := item.get(key), str)
    }


def ids_of(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    return [str(item["id"]) for item in items if isinstance(item, dict) and "id" in item]


# ------------------------------------------------------------------------------------- schema


def validate_schema(packet: dict[str, Any], schema: dict[str, Any], out: Findings) -> None:
    validator = Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(packet), key=lambda item: list(item.path)):
        out.rule("PIR-SCHEMA", f"schema violation: {error.message}", format_error_path(list(error.path)))


# ------------------------------------------------------------------------------ cross-cutting


def validate_blame_language(
    packet: dict[str, Any], out: Findings, patterns: list[tuple[str, re.Pattern[str]]]
) -> None:
    for path, text in iter_strings(packet):
        for term in blame_terms_in(text, patterns):
            out.rule(
                "PIR-BLAME-LANGUAGE",
                f"'{term}' makes this about a person, not a process; restate the gap in process, design or tooling terms",
                path,
            )


def validate_unique_ids(packet: dict[str, Any], out: Findings) -> None:
    # Timeline rows carry no id, so the timeline is not listed: an entry for it would check nothing.
    collections = {
        "$.metrics.figures": ids_of(
            (packet.get("metrics") or {}).get("figures") if isinstance(packet.get("metrics"), dict) else None
        ),
        "$.response_analysis.channels_of_inquiry": ids_of(
            (packet.get("response_analysis") or {}).get("channels_of_inquiry")
            if isinstance(packet.get("response_analysis"), dict)
            else None
        ),
        "$.five_whys": ids_of(packet.get("five_whys")),
        "$.lessons": ids_of(packet.get("lessons")),
        "$.corrective_actions": ids_of(packet.get("corrective_actions")),
        "$.action_items": ids_of(packet.get("action_items")),
        "$.review.open_questions": ids_of(
            (packet.get("review") or {}).get("open_questions")
            if isinstance(packet.get("review"), dict)
            else None
        ),
    }
    for path, ids in collections.items():
        seen: set[str] = set()
        first_spelling: dict[str, str] = {}
        for identifier in ids:
            if identifier in seen:
                out.rule("PIR-ID-DUPLICATE", f"{identifier} appears more than once", path)
            spelling = first_spelling.setdefault(LEADING_ZEROS.sub("", identifier), identifier)
            if spelling != identifier and identifier not in seen:
                out.rule(
                    "PIR-ID-AMBIGUOUS",
                    f"{identifier} and {spelling} differ only by leading zeros, so a reference to either is "
                    "ambiguous; number the items one way",
                    path,
                )
            seen.add(identifier)


def _pir_owner_message(reason: str) -> str:
    return f"pir_owner names nobody accountable ({reason!r}); the product owner owns and presents the PIR"


def _item_owner_message(item_id: object, reason: str) -> str:
    return f"{item_id} has no accountable owner ({reason!r}); name the person or team who agreed to it"


def _question_owner_message(question_id: object, reason: str) -> str:
    return f"{question_id} has no accountable owner for its answer ({reason!r})"


def owner_fields(packet: dict[str, Any]) -> Iterator[tuple[str, Any, Callable[[str], str]]]:
    """Every field that names who is accountable: (path, value, the message for a placeholder given
    its reason)."""
    control = mapping(packet.get("document_control"))
    if "pir_owner" in control:
        yield "$.document_control.pir_owner", control.get("pir_owner"), _pir_owner_message
    for index, item in enumerate(sequence(packet.get("action_items"))):
        if isinstance(item, dict):
            message = functools.partial(_item_owner_message, item.get("id", "<no id>"))
            yield f"$.action_items[{index}].owner", item.get("owner"), message
    for index, question in enumerate(sequence(mapping(packet.get("review")).get("open_questions"))):
        if isinstance(question, dict):
            message = functools.partial(_question_owner_message, question.get("id", "<no id>"))
            yield f"$.review.open_questions[{index}].owner", question.get("owner"), message


def validate_owners(packet: dict[str, Any], out: Findings) -> None:
    for path, value, message in owner_fields(packet):
        reason = owner_placeholder(value)
        if reason:
            out.rule("PIR-OWNER-PLACEHOLDER", message(reason), path)


def date_fields(packet: dict[str, Any]):
    """Every date or timestamp field in the packet: (path, value, is_timestamp)."""
    control = mapping(packet.get("document_control"))
    stamps = mapping(control.get("timestamps"))
    for key, value in stamps.items():
        yield f"$.document_control.timestamps.{key}", value, True
    for key in ("draft_due", "publish_due"):
        yield f"$.document_control.{key}", control.get(key), False
    for index, row in enumerate(packet.get("timeline") or []):
        if isinstance(row, dict):
            yield f"$.timeline[{index}].at", row.get("at"), True
    for index, item in enumerate(packet.get("action_items") or []):
        if isinstance(item, dict):
            yield f"$.action_items[{index}].due_date", item.get("due_date"), False
    review = mapping(packet.get("review"))
    for index, stage in enumerate(review.get("stages") or []):
        if isinstance(stage, dict):
            yield f"$.review.stages[{index}].date", stage.get("date"), False
    for index, question in enumerate(review.get("open_questions") or []):
        if isinstance(question, dict):
            yield f"$.review.open_questions[{index}].answer_due", question.get("answer_due"), False


def validate_dates(packet: dict[str, Any], schema: dict[str, Any], out: Findings) -> None:
    """A date the schema's shape accepts but the calendar does not (hour 25, 30 February, +24:00).

    The schema bounds digit counts only; without this rule such a value parsed to nothing and every
    time rule (order, declared timings, due dates, anchors) would be silently skipped.
    """
    timestamp_shape, date_shape = schema_shape(schema, "timestamp"), schema_shape(schema, "date")
    for path, value, is_timestamp in date_fields(packet):
        if not isinstance(value, str):
            continue
        shape, parse = (timestamp_shape, parse_timestamp) if is_timestamp else (date_shape, parse_date)
        if shape.search(value) and parse(value) is None:
            kind = "time" if is_timestamp else "date"
            out.rule(
                "PIR-DATE-INVALID",
                f"{value!r} is shaped like a {kind} but is not a real one (check the month, day, hour and offset); every rule that reads it is blind until it is",
                path,
            )


def evidence_fields(packet: dict[str, Any]):
    """Every field that cites evidence or states an effect: (path, value)."""
    for index, row in enumerate(packet.get("timeline") or []):
        if isinstance(row, dict):
            yield f"$.timeline[{index}].evidence", row.get("evidence")
    metrics = mapping(packet.get("metrics"))
    for index, figure in enumerate(metrics.get("figures") or []):
        if isinstance(figure, dict):
            yield f"$.metrics.figures[{index}].source", figure.get("source")
    impact = mapping(packet.get("customer_impact"))
    yield "$.customer_impact.how_counted", impact.get("how_counted")
    analysis = mapping(packet.get("response_analysis"))
    for index, missed in enumerate(analysis.get("missed") or []):
        if isinstance(missed, dict):
            for field in ("gap", "effect"):
                yield f"$.response_analysis.missed[{index}].{field}", missed.get(field)
    for chain_index, chain in enumerate(packet.get("five_whys") or []):
        if isinstance(chain, dict):
            for why_index, why in enumerate(chain.get("whys") or []):
                if isinstance(why, dict):
                    yield f"$.five_whys[{chain_index}].whys[{why_index}].evidence", why.get("evidence")
    for index, item in enumerate(packet.get("action_items") or []):
        if isinstance(item, dict):
            yield f"$.action_items[{index}].prevents_recurrence", item.get("prevents_recurrence")


def validate_evidence(packet: dict[str, Any], out: Findings) -> None:
    for path, value in evidence_fields(packet):
        reason = evidence_placeholder(value)
        if reason:
            out.rule(
                "PIR-EVIDENCE-PLACEHOLDER",
                f"{value!r} cites nothing ({reason!r}); name the dashboard, log, record or decision it comes from",
                path,
            )


def answer_fields(packet: dict[str, Any]):
    """Every open question's answer: (path, value). An open question has no answer yet in a draft,
    and once the packet is published PIR-PUBLISHED-OPEN-QUESTION holds it."""
    for index, question in enumerate(sequence(mapping(packet.get("review")).get("open_questions"))):
        if isinstance(question, dict):
            yield f"$.review.open_questions[{index}].answer", question.get("answer")


def validate_placeholder_text(packet: dict[str, Any], out: Findings) -> None:
    """Unfinished text anywhere in the packet: a HUMAN_CONFIRM or ASSESSOR_JUDGEMENT_REQUIRED left in,
    TBD and its kin, `??`, "to be determined". The marks are `placeholder_mark`'s, the same the owner
    and evidence rules use; the fields those rules and the open-question rule already judge are left
    to them, so one gap is asked about once."""
    judged = {path for path, _, _ in owner_fields(packet)}
    judged |= {path for path, _ in evidence_fields(packet)}
    judged |= {path for path, _ in answer_fields(packet)}
    for path, value in iter_strings(packet):
        mark = placeholder_mark(value) if path not in judged else None
        if mark:
            out.rule(
                "PIR-PLACEHOLDER-TEXT",
                f"placeholder text ({mark!r}) stands where content belongs; replace it with what a source "
                "or a named person says, or leave the field out so the gap is asked about",
                path,
            )


# ------------------------------------------------------------------------- document control


def lifecycle_timestamps(packet: dict[str, Any]) -> dict[str, datetime] | None:
    control = packet.get("document_control")
    if not isinstance(control, dict) or not isinstance(control.get("timestamps"), dict):
        return None
    parsed = {key: parse_timestamp(value) for key, value in control["timestamps"].items()}
    needed = ("impact_start", "detected_at", "cause_confirmed_at", "mitigated_at", "resolved_at")
    result: dict[str, datetime] = {}
    for key in needed:
        value = parsed.get(key)
        if value is None:
            return None  # PIR-SCHEMA or PIR-DATE-INVALID has reported the malformed or missing instant
        result[key] = value
    return result


RESTORATION_TIME_ORDER: tuple[str, ...] = (
    "impact_start",
    "detected_at",
    "mitigated_at",
    "resolved_at",
)
DIAGNOSIS_TIME_ORDER: tuple[str, ...] = (
    "detected_at",
    "cause_confirmed_at",
    "resolved_at",
)


def validate_time_order(timestamps: dict[str, datetime], out: Findings) -> None:
    seen_pairs: set[tuple[str, str]] = set()
    for chain in (RESTORATION_TIME_ORDER, DIAGNOSIS_TIME_ORDER):
        for earlier, later in itertools.pairwise(chain):
            if (earlier, later) in seen_pairs:
                continue
            seen_pairs.add((earlier, later))
            if timestamps[later] < timestamps[earlier]:
                out.rule(
                    "PIR-TIME-ORDER",
                    f"{later} ({timestamps[later].isoformat()}) is before {earlier} ({timestamps[earlier].isoformat()})",
                    f"$.document_control.timestamps.{later}",
                )
    if collapsed(timestamps):
        out.rule(
            "PIR-TIMESTAMPS-COLLAPSED",
            f"the lifecycle runs from {timestamps['impact_start'].isoformat()} to {timestamps['resolved_at'].isoformat()}, "
            f"under a minute: the incident has no duration, so every timing is 0 and no time rule can see the "
            f"incident; record when each instant actually happened",
            "$.document_control.timestamps",
        )
        return
    zeros = [key for key, minutes in derive_key_timings(timestamps).items() if minutes == 0]
    if len(zeros) >= ZERO_TIMINGS_MINIMUM and timestamps["resolved_at"] >= timestamps["impact_start"]:
        out.rule(
            "PIR-TIMINGS-ZERO",
            f"{len(zeros)} of the five timings are 0 minutes ({', '.join(zeros)}): a near miss with no customer "
            f"impact is legitimate, and the customer impact says so; otherwise record when each instant actually "
            f"happened",
            "$.document_control.timestamps",
        )


def collapsed(timestamps: dict[str, datetime]) -> bool:
    """Whether the incident resolved within a minute of its impact starting (and not before it, which
    is PIR-TIME-ORDER's)."""
    span = timestamps["resolved_at"] - timestamps["impact_start"]
    return timedelta(0) <= span < COLLAPSED_SPAN


def validate_declared_timings(packet: dict[str, Any], timestamps: dict[str, datetime], out: Findings) -> None:
    declared = packet.get("key_timings")
    if not isinstance(declared, dict):
        return
    derived = derive_key_timings(timestamps)
    exact = exact_key_timings(timestamps)
    for key, value in declared.items():
        # The schema's "integer" admits 15.0, so a float is compared too; bool is not a timing.
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        # Within a minute of the exact span is honest rounding: 9 min 40 s may be declared 9 or 10.
        if key in derived and is_number and abs(value - exact[key]) >= 1:
            out.rule(
                "PIR-TIMINGS-DECLARED",
                f"{key} is declared as {value} but the lifecycle timestamps give {derived[key]}; timestamps drive metrics, so correct one or the other",
                f"$.key_timings.{key}",
            )


def validate_due_dates(packet: dict[str, Any], timestamps: dict[str, datetime], out: Findings) -> None:
    control = packet["document_control"]
    mitigated = timestamps["mitigated_at"].date()
    draft_due = parse_date(control.get("draft_due"))
    publish_due = parse_date(control.get("publish_due"))
    if draft_due and draft_due > mitigated + timedelta(days=DRAFT_DUE_MAX_DAYS):
        out.rule(
            "PIR-DUE-DRAFT-LATE",
            f"draft_due {draft_due} is more than {DRAFT_DUE_MAX_DAYS} days after mitigation ({mitigated}); the deck asks for a draft within 2 to 3 business days while memory and metrics are fresh",
            "$.document_control.draft_due",
        )
    for field, due in (("draft_due", draft_due), ("publish_due", publish_due)):
        if due and due < mitigated:
            # A PIR cannot be drafted before the incident is mitigated; a past date is a placeholder.
            out.rule(
                "PIR-DUE-BEFORE-INCIDENT",
                f"{field} {due} is before the incident was mitigated ({mitigated}); record the date the PIR is actually due",
                f"$.document_control.{field}",
            )
    if publish_due and publish_due > mitigated + timedelta(days=PUBLISH_DUE_MAX_DAYS):
        out.rule(
            "PIR-DUE-PUBLISH-LATE",
            f"publish_due {publish_due} is more than {PUBLISH_DUE_MAX_DAYS} days after mitigation ({mitigated}); the deck asks for publication within 1 to 2 weeks",
            "$.document_control.publish_due",
        )


# -------------------------------------------------------------------------------------- summary


def validate_summary(packet: dict[str, Any], out: Findings) -> None:
    summary = packet.get("summary")
    control = packet.get("document_control")
    if not isinstance(summary, str) or not isinstance(control, dict):
        return
    services = control.get("services")
    primary = (
        services[0] if isinstance(services, list) and services and isinstance(services[0], str) else None
    )
    if primary and primary.lower() not in summary.lower():
        out.rule(
            "PIR-SUMMARY-SERVICE",
            f"summary does not name the primary service '{primary}'; the pattern starts '<Application> experienced <metric>'",
            "$.summary",
        )
    if not has_figure(summary):
        out.rule(
            "PIR-SUMMARY-NUMBER",
            "summary carries no figure (digits in an id, a date or a time do not count); state the metric and the customer impact in figures",
            "$.summary",
        )
    if not SUMMARY_DATE.search(ID_TOKEN.sub(" ", summary)):
        out.rule(
            "PIR-SUMMARY-DATE",
            "summary does not say when; the pattern is '<Application> experienced <metric> at <date time>'",
            "$.summary",
        )


# ------------------------------------------------------------------------------------- timeline


def validate_timeline(packet: dict[str, Any], timestamps: dict[str, datetime] | None, out: Findings) -> None:
    rows = packet.get("timeline")
    if not isinstance(rows, list):
        return
    parsed: list[tuple[int, datetime, str]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        at = parse_timestamp(row.get("at"))
        if at is not None and isinstance(row.get("phase"), str):
            parsed.append((index, at, row["phase"]))

    for (prev_index, prev_at, _), (index, at, _) in itertools.pairwise(parsed):
        if at < prev_at:
            out.rule(
                "PIR-TIMELINE-ORDER",
                f"row {index} ({at.isoformat()}) is earlier than row {prev_index} ({prev_at.isoformat()}); the timeline must read forwards",
                f"$.timeline[{index}].at",
            )

    phases_present = {phase for _, _, phase in parsed}
    for phase in ANCHORED_PHASES:
        if phase not in phases_present:
            out.rule(
                "PIR-TIMELINE-PHASE-MISSING",
                f"no timeline row has phase '{phase}'; the reader cannot see where that moment was",
                "$.timeline",
            )
    if "diagnosis" not in phases_present:
        out.rule(
            "PIR-TIMELINE-NO-DIAGNOSIS",
            "no diagnosis rows: record each hypothesis and the evidence that proved or rejected it, or time to know is invisible",
            "$.timeline",
        )

    if timestamps is None:
        return
    for phase, key in ANCHORED_PHASES.items():
        candidates = [(index, at) for index, at, row_phase in parsed if row_phase == phase]
        if not candidates:
            continue
        # The FIRST detection row is the first signal; the lifecycle 'detected_at' is defined the same way.
        # impact_start, mitigated and resolved are single moments, so any row carrying that phase must match.
        checked = [candidates[0]] if phase == "detection" else candidates
        for index, at in checked:
            if at != timestamps[key]:
                out.rule(
                    "PIR-TIMELINE-ANCHOR",
                    f"the '{phase}' row at {at.isoformat()} disagrees with document_control.timestamps.{key} ({timestamps[key].isoformat()})",
                    f"$.timeline[{index}].at",
                )


# -------------------------------------------------------------------------------------- metrics


def validate_metrics(packet: dict[str, Any], out: Findings) -> None:
    metrics = packet.get("metrics")
    if not isinstance(metrics, dict):
        return
    figures = metrics.get("figures")
    if not isinstance(figures, list) or not figures:
        out.rule(
            "PIR-FIGURES-NONE",
            "no figures: include at least the customer-facing metric over the incident window",
            "$.metrics.figures",
        )
    else:
        dict_figures = [f for f in figures if isinstance(f, dict)]
        if not any(f.get("baseline_compared") is True for f in dict_figures):
            out.rule(
                "PIR-FIGURE-BASELINE",
                "no figure is compared with a normal baseline; show the same window on a comparable day",
                "$.metrics.figures",
            )
        if not any(f.get("annotated") is True for f in dict_figures):
            out.rule(
                "PIR-FIGURE-ANNOTATED",
                "no figure is annotated with impact start, detection, mitigation and resolution",
                "$.metrics.figures",
            )
    summary = metrics.get("summary")
    if not isinstance(summary, list) or not summary:
        out.rule(
            "PIR-METRIC-SUMMARY-EMPTY",
            "the metric summary is empty; name each metric, its baseline and its value during the incident",
            "$.metrics.summary",
        )
        return
    for index, row in enumerate(summary):
        if not isinstance(row, dict):
            continue
        for field in ("metric", "normal_baseline", "during_incident"):
            value = row.get(field)
            if isinstance(value, str) and AVERAGE_WORDS.search(fold(value)):
                out.rule(
                    "PIR-METRIC-AVERAGE",
                    f"metric summary row {index} uses an average in '{field}'; averages hide the shape of the failure, use the most granular metric available",
                    f"$.metrics.summary[{index}].{field}",
                )


# ------------------------------------------------------------------------------ customer impact


def validate_customer_impact(packet: dict[str, Any], out: Findings) -> None:
    impact = packet.get("customer_impact")
    if not isinstance(impact, dict):
        return
    how_many = impact.get("how_many")
    if isinstance(how_many, str):
        stated = how_many.strip()
        if stated.lower().startswith(NOT_DETERMINED):
            # The escape hatch needs its reason: "not determined: n/a" says nothing.
            reason = missing_reason(stated[len(NOT_DETERMINED) :])
            if reason:
                out.rule(
                    "PIR-IMPACT-QUANTIFIED",
                    f"how_many is 'not determined' without a reason ({reason}); say here why it could not be counted",
                    "$.customer_impact.how_many",
                )
        elif not has_figure(stated):
            out.rule(
                "PIR-IMPACT-QUANTIFIED",
                "how_many carries no number (digits in an id, a date or a time do not count); give the count and its basis, or write 'not determined: <why>'",
                "$.customer_impact.how_many",
            )
    duration = impact.get("duration")
    if isinstance(duration, str) and not has_figure(duration):
        out.rule(
            "PIR-IMPACT-DURATION",
            "duration carries no number (digits in an id, a date or a time of day do not count); state the "
            "impact window in minutes or hours",
            "$.customer_impact.duration",
        )


def missing_reason(why: str) -> str | None:
    """Why a 'not determined:' reason gives none, or None. A placeholder or a stock phrase gives none,
    and so does a reference alone: "Q-001" is only where a reason might be, and "see Q-001" is the
    list's "see above" with an id for "above"."""
    stock = evidence_placeholder(why)
    if stock:
        return repr(stock)
    why = fold(why)
    references = ID_TOKEN.findall(why)
    if references and (
        evidence_placeholder(ID_TOKEN.sub(" ", why))
        or evidence_placeholder(PUNCTUATION_RUN.sub(" ", ID_TOKEN.sub(" above ", why)))
    ):
        return f"only a reference to {', '.join(references)}"
    return None


# ---------------------------------------------------------------------------- response analysis


def validate_response_analysis(packet: dict[str, Any], out: Findings) -> set[str]:
    """Returns the set of declared channel ids, for the chain checks."""
    analysis = packet.get("response_analysis")
    if not isinstance(analysis, dict):
        return set()
    missed = analysis.get("missed")
    areas = strings_at(missed, "area")
    for area in REQUIRED_MISSED_AREAS:
        if area not in areas:
            out.rule(
                "PIR-MISSED-AREAS",
                f"response_analysis.missed has no '{area}' entry; say what slowed {area} down and what it cost, or that nothing did and why",
                "$.response_analysis.missed",
            )
    channels = ids_of(analysis.get("channels_of_inquiry"))
    if not channels:
        out.rule(
            "PIR-CHANNELS-NONE",
            "no channels of inquiry; list each distinct problem that contributed so each gets a Five Whys chain",
            "$.response_analysis.channels_of_inquiry",
        )
    return set(channels)


# ------------------------------------------------------------------------------------ five whys


def validate_five_whys(packet: dict[str, Any], channels: set[str], out: Findings) -> set[str]:
    """Returns the set of root-cause ids, for the lesson checks."""
    chains = packet.get("five_whys")
    if not isinstance(chains, list):
        return set()
    dict_chains = [c for c in chains if isinstance(c, dict)]
    chained_channels = strings_at(dict_chains, "channel")
    for channel in sorted(channels):
        if channel not in chained_channels:
            out.rule(
                "PIR-CHANNEL-NO-CHAIN",
                f"{channel} has no Five Whys chain; every channel of inquiry is explained by one",
                "$.five_whys",
            )
    for index, chain in enumerate(dict_chains):
        chain_channel = chain.get("channel")
        if isinstance(chain_channel, str) and chain_channel not in channels:
            out.rule(
                "PIR-CHAIN-UNKNOWN-CHANNEL",
                f"{chain.get('id', '<no id>')} follows channel {chain_channel}, which response_analysis does not declare",
                f"$.five_whys[{index}].channel",
            )

    kinds = strings_at(dict_chains, "kind")
    for kind in REQUIRED_CHAIN_KINDS:
        if kind not in kinds:
            out.rule(
                "PIR-CHAIN-KINDS",
                f"no Five Whys chain of kind '{kind}'; the deck asks for separate chains that follow the failure, the detection gap and the slow fix",
                "$.five_whys",
            )
    control = packet.get("document_control")
    if isinstance(control, dict) and control.get("repeat_incident") is True and "prior_actions" not in kinds:
        out.rule(
            "PIR-CHAIN-PRIOR-ACTIONS",
            "repeat_incident is true but no chain of kind 'prior_actions' asks why the previous actions did not prevent this",
            "$.five_whys",
        )

    for index, chain in enumerate(dict_chains):
        chain_id = chain.get("id", "<no id>")
        whys = chain.get("whys")
        count = len(whys) if isinstance(whys, list) else 0
        if count < WHY_MINIMUM:
            out.rule(
                "PIR-WHY-DEPTH",
                f"{chain_id} has {count} why(s); fewer than {WHY_MINIMUM} has not reached a process cause",
                f"$.five_whys[{index}].whys",
            )
        elif count < WHY_TYPICAL_FLOOR:
            out.rule(
                "PIR-WHY-SHALLOW",
                f"{chain_id} has {count} whys; four to six is typical, check the chain has reached a cause that would hold regardless of who was on shift",
                f"$.five_whys[{index}].whys",
            )
        root_cause = chain.get("root_cause")
        if isinstance(root_cause, str) and any(
            ACTOR_ROOT_CAUSE.search(sentence) for sentence in SENTENCE_BREAK.split(root_cause)
        ):
            out.rule(
                "PIR-ROOTCAUSE-ACTOR",
                f"{chain_id}'s root cause names an actor's action; that is where the chain starts, ask why the process allowed it",
                f"$.five_whys[{index}].root_cause",
            )
        seen: dict[str, int] = {}
        for why_index, why in enumerate(whys if isinstance(whys, list) else []):
            answer = why.get("because") if isinstance(why, dict) else None
            because = core_text(answer) if isinstance(answer, str) else ""
            if because and because in seen:
                out.rule(
                    "PIR-WHY-REPEATED",
                    f"{chain_id} gives the same answer at why {why_index + 1} as at why {seen[because] + 1}; a repeated why adds depth on paper only",
                    f"$.five_whys[{index}].whys[{why_index}].because",
                )
            seen.setdefault(because, why_index)

    signatures: dict[tuple[str, ...], str] = {}
    for index, chain in enumerate(dict_chains):
        whys = sequence(chain.get("whys"))
        signature = tuple(
            core_text(w["because"]) for w in whys if isinstance(w, dict) and isinstance(w.get("because"), str)
        )
        if not signature:
            continue
        chain_id = str(chain.get("id", "<no id>"))
        if signature in signatures:
            out.rule(
                "PIR-CHAIN-DUPLICATE",
                f"{chain_id} repeats {signatures[signature]}'s whys answer for answer; each chain follows its own problem",
                f"$.five_whys[{index}].whys",
            )
        signatures.setdefault(signature, chain_id)
    return set(ids_of(dict_chains))


# ------------------------------------------------------------- lessons, corrective actions, AIs


def validate_traceability(packet: dict[str, Any], root_causes: set[str], out: Findings) -> None:
    lessons = [item for item in packet.get("lessons") or [] if isinstance(item, dict)]
    actions = [item for item in packet.get("corrective_actions") or [] if isinstance(item, dict)]
    items = [item for item in packet.get("action_items") or [] if isinstance(item, dict)]

    if not lessons:
        out.rule("PIR-LESSONS-NONE", "no lessons learned; each root cause yields at least one", "$.lessons")
    if not actions:
        out.rule(
            "PIR-CA-NONE", "no corrective actions; each lesson yields at least one", "$.corrective_actions"
        )
    if not items:
        out.rule(
            "PIR-AI-NONE", "no action items; each corrective action yields at least one", "$.action_items"
        )

    lesson_ids = {str(item.get("id")) for item in lessons}
    action_ids = {str(item.get("id")) for item in actions}

    referenced_root_causes: set[str] = set()
    for index, lesson in enumerate(lessons):
        rc = lesson.get("root_cause")
        if isinstance(rc, str):
            referenced_root_causes.add(rc)
            if rc not in root_causes:
                out.rule(
                    "PIR-LESSON-RC-UNKNOWN",
                    f"{lesson.get('id')} derives from {rc}, which no Five Whys chain defines",
                    f"$.lessons[{index}].root_cause",
                )
    for rc in sorted(root_causes - referenced_root_causes):
        out.rule(
            "PIR-RC-NO-LESSON",
            f"{rc} has no lesson; a root cause nobody learned from will recur",
            "$.lessons",
        )

    addressed_lessons: set[str] = set()
    improvements: set[str] = set()
    for index, action in enumerate(actions):
        for lesson_id in action.get("addresses") or []:
            if isinstance(lesson_id, str):
                addressed_lessons.add(lesson_id)
                if lesson_id not in lesson_ids:
                    out.rule(
                        "PIR-CA-LL-UNKNOWN",
                        f"{action.get('id')} addresses {lesson_id}, which is not a lesson in this PIR",
                        f"$.corrective_actions[{index}].addresses",
                    )
        for improvement in action.get("improves") or []:
            if isinstance(improvement, str):
                improvements.add(improvement)
    for lesson_id in sorted(lesson_ids - addressed_lessons):
        out.rule(
            "PIR-LESSON-NO-CA",
            f"{lesson_id} has no corrective action; a lesson with nothing done about it is a wish",
            "$.corrective_actions",
        )
    if actions and not (improvements & HALVING_IMPROVEMENTS):
        out.rule(
            "PIR-CA-NO-HALVING",
            "no corrective action improves time to detect, time to know or time to remediate; the deck asks what would halve each",
            "$.corrective_actions",
        )

    covered_actions: set[str] = set()
    for index, item in enumerate(items):
        ca = item.get("corrective_action")
        if isinstance(ca, str):
            if item.get("status") != "cancelled":  # a cancelled task will never happen
                covered_actions.add(ca)
            if ca not in action_ids:
                out.rule(
                    "PIR-AI-CA-UNKNOWN",
                    f"{item.get('id')} implements {ca}, which is not a corrective action in this PIR",
                    f"$.action_items[{index}].corrective_action",
                )
    for action_id in sorted(action_ids - covered_actions):
        out.rule(
            "PIR-CA-NO-AI",
            f"{action_id} has no action item that is not cancelled; a corrective action with no task never happens",
            "$.action_items",
        )


def validate_action_items(
    packet: dict[str, Any],
    timestamps: dict[str, datetime] | None,
    out: Findings,
    vague: list[VagueTerm],
) -> None:
    status = packet.get("status")
    agreement_is_blocking = status in ("in_go_review", "published")
    incident_date = timestamps["resolved_at"].date() if timestamps else None
    for index, item in enumerate(packet.get("action_items") or []):
        if not isinstance(item, dict):
            continue
        item_id = item.get("id", "<no id>")
        statement = item.get("statement")
        for opening in vague_openings(statement, vague) if isinstance(statement, str) else []:
            entry = opening.term
            # The output must be named in the sentence the verb opens, not stuffed into another.
            satisfied = (
                entry.satisfied_by is not None and entry.satisfied_by.search(opening.sentence) is not None
            )
            if opening.later:
                if not satisfied:
                    out.rule(
                        "PIR-AI-VAGUE-LATER-SENTENCE",
                        f"a later sentence of {item_id} opens with '{entry.term}', which has no done state; name the output, where it lands and the decision it feeds, or confirm the first sentence is the task",
                        f"$.action_items[{index}].statement",
                    )
            elif satisfied:
                out.rule(
                    "PIR-AI-VAGUE",
                    f"{item_id} opens with '{entry.term}' but names the output its remediation asks for; confirm that output is what marks it done",
                    f"$.action_items[{index}].statement",
                    severity=WARNING,
                )
            else:
                out.rule(
                    "PIR-AI-VAGUE",
                    f"{item_id} opens with '{entry.term}', which has no done state; name the output, where it lands and the decision it feeds",
                    f"$.action_items[{index}].statement",
                )
        if item.get("owner_agreed") is False:
            out.rule(
                "PIR-AI-NOT-AGREED",
                f"{item_id}'s owner has not agreed to it; never blindly assign action items"
                + ("" if agreement_is_blocking else " (blocking from GO review)"),
                f"$.action_items[{index}].owner_agreed",
                severity=ERROR if agreement_is_blocking else WARNING,
            )
        due = parse_date(item.get("due_date"))
        if due and incident_date and due < incident_date:
            out.rule(
                "PIR-AI-DUE-BEFORE-INCIDENT",
                f"{item_id} is due {due}, before the incident was resolved ({incident_date})",
                f"$.action_items[{index}].due_date",
            )
        if due and incident_date and due > incident_date + timedelta(days=ACTION_DUE_MAX_DAYS):
            out.rule(
                "PIR-AI-DUE-FAR",
                f"{item_id} is due {due}, more than {ACTION_DUE_MAX_DAYS} days after the incident was resolved ({incident_date}); "
                f"a placeholder date is not tracking, and a programme is split into milestones due within the year",
                f"$.action_items[{index}].due_date",
            )


# --------------------------------------------------------------------------------------- review


def validate_review(packet: dict[str, Any], timestamps: dict[str, datetime] | None, out: Findings) -> None:
    review = packet.get("review")
    status = packet.get("status")
    if not isinstance(review, dict):
        return
    validate_stage_dates(review, timestamps, out)
    stages = strings_at(review.get("stages"), "stage")
    if status == "in_go_review" and "team" not in stages:
        out.rule(
            "PIR-GO-REVIEW-NO-TEAM",
            "status is in_go_review but no team review outcome is recorded; reviews are sequential",
            "$.review.stages",
        )
    if status == "published":
        for stage in ("team", "go"):
            if stage not in stages:
                out.rule(
                    "PIR-PUBLISHED-NO-REVIEW",
                    f"status is published but no '{stage}' review outcome is recorded",
                    "$.review.stages",
                )
        for index, question in enumerate(review.get("open_questions") or []):
            answer = question.get("answer") if isinstance(question, dict) else None
            # A placeholder ("TBD", "Unknown.") is not an answer.
            if isinstance(question, dict) and (answer in (None, "") or evidence_placeholder(answer)):
                out.rule(
                    "PIR-PUBLISHED-OPEN-QUESTION",
                    f"status is published but {question.get('id', '<no id>')} is unanswered",
                    f"$.review.open_questions[{index}].answer",
                )


def validate_stage_dates(
    review: dict[str, Any], timestamps: dict[str, datetime] | None, out: Findings
) -> None:
    """A review reads a written PIR, so none is dated before the incident was mitigated (an error), and
    the stages run in order: a GO review dated before the team review, or an executive GO before the
    GO, is a warning."""
    dated: list[tuple[int, str, date]] = []
    for index, stage in enumerate(sequence(review.get("stages"))):
        day = parse_date(stage.get("date")) if isinstance(stage, dict) else None
        if day is None:
            continue  # PIR-SCHEMA or PIR-DATE-INVALID has reported it
        kind = str(stage.get("stage"))
        dated.append((index, kind, day))
        if timestamps is not None and day < (mitigated := timestamps["mitigated_at"].date()):
            out.rule(
                "PIR-REVIEW-BEFORE-MITIGATION",
                f"the {kind} review is dated {day}, before the incident was mitigated ({mitigated}); record the "
                "date it actually happened",
                f"$.review.stages[{index}].date",
            )
    earliest: dict[str, date] = {}
    for _, kind, day in dated:
        earliest[kind] = min(day, earliest.get(kind, day))
    for index, kind, day in dated:
        if kind not in REVIEW_STAGE_ORDER:
            continue
        for before in REVIEW_STAGE_ORDER[: REVIEW_STAGE_ORDER.index(kind)]:
            if before in earliest and day < earliest[before]:
                out.rule(
                    "PIR-REVIEW-STAGE-ORDER",
                    f"the {kind} review ({day}) is dated before the {before} review ({earliest[before]}); reviews "
                    "run in order, team then GO then executive GO",
                    f"$.review.stages[{index}].date",
                )


# ----------------------------------------------------------------------------------- orchestration


def validate_packet(
    packet: dict[str, Any],
    schema: dict[str, Any],
    blame: list[tuple[str, re.Pattern[str]]],
    vague: list[VagueTerm],
) -> Findings:
    out = Findings()
    validate_schema(packet, schema, out)
    validate_blame_language(packet, out, blame)
    validate_unique_ids(packet, out)
    validate_owners(packet, out)
    validate_dates(packet, schema, out)
    validate_evidence(packet, out)
    validate_placeholder_text(packet, out)

    timestamps = lifecycle_timestamps(packet)
    if timestamps is not None:
        validate_time_order(timestamps, out)
        validate_declared_timings(packet, timestamps, out)
        validate_due_dates(packet, timestamps, out)
    validate_summary(packet, out)
    validate_timeline(packet, timestamps, out)
    validate_metrics(packet, out)
    validate_customer_impact(packet, out)
    channels = validate_response_analysis(packet, out)
    root_causes = validate_five_whys(packet, channels, out)
    validate_traceability(packet, root_causes, out)
    validate_action_items(packet, timestamps, out, vague)
    validate_review(packet, timestamps, out)
    return out


def _non_blank_str(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _subject_id_of(packet: dict[str, Any] | None) -> str | None:
    if not isinstance(packet, dict):
        return None
    control = packet.get("document_control")
    if not isinstance(control, dict):
        return None
    return _non_blank_str(control.get("incident_id"))


def _packet_extensions(packet: dict[str, Any] | None, *, warnings_as_errors: bool) -> dict[str, Any]:
    raw_control = packet.get("document_control") if isinstance(packet, dict) else None
    control: dict[str, Any] = raw_control if isinstance(raw_control, dict) else {}
    raw_repeat = control.get("repeat_incident")
    extensions: dict[str, Any] = {
        "pir_id": _non_blank_str(packet.get("id")) if isinstance(packet, dict) else None,
        "packet_status": _non_blank_str(packet.get("status")) if isinstance(packet, dict) else None,
        "severity": _non_blank_str(control.get("severity")),
        "repeat_incident": raw_repeat if isinstance(raw_repeat, bool) else None,
    }
    if warnings_as_errors:
        extensions["warnings_as_errors"] = True
    return extensions


def _finding_to_verdict_v1(finding: Finding) -> dict[str, Any]:
    return {
        "rule_id": finding.rule,
        "severity": "BLOCKER" if finding.severity == ERROR else "WARNING",
        "section": finding.section,
        "path": finding.path,
        "source_line": None,
        "message": finding.message,
        "remediation": None,
    }


def _atomic_write_text(path: Path, content: str) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def gap_report_entry(
    path: Path,
    packet: dict[str, Any] | None,
    findings: Findings,
    *,
    failing: bool,
    subject_sha256: str | None = None,
    run_context: dict[str, Any] | None = None,
    warnings_as_errors: bool = False,
    rules_evaluated: int | None = None,
) -> dict[str, Any]:
    """One packet's `verdict-v1` entry; `failing` is the verdict the exit code gave it."""
    ctx = run_context if run_context is not None else verdict_v1.build_run_context(tool_version=TOOL_VERSION)
    return verdict_v1.build_verdict_envelope(
        assessor="pir",
        subject_id=_subject_id_of(packet),
        subject_path=path,
        subject_sha256=subject_sha256,
        status="FAIL" if failing else "PASS",
        classification="STANDARD",
        rules_declared=len(RULES),
        rules_evaluated=len(RULES) if rules_evaluated is None else rules_evaluated,
        findings=[_finding_to_verdict_v1(f) for f in findings.items],
        run_context=ctx,
        extensions=_packet_extensions(packet, warnings_as_errors=warnings_as_errors),
    )


def validate_path(
    path: Path,
    schema: dict[str, Any],
    blame: list[tuple[str, re.Pattern[str]]],
    vague: list[VagueTerm],
    warnings_as_errors: bool,
    *,
    catalog_sha256: str | None = None,
    correlation_id: str | None = None,
    trigger_source: str | None = None,
    output_format: str = "summary",
) -> tuple[int, dict[str, Any]]:
    started = time.monotonic()

    def _ctx() -> dict[str, Any]:
        return verdict_v1.build_run_context(
            tool_version=TOOL_VERSION,
            correlation_id=correlation_id,
            trigger_source=trigger_source,
            catalog_sha256=catalog_sha256,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    print(f"VALIDATING {path}", file=sys.stderr)
    try:
        packet, raw_bytes, _ = safe_loader.load_document_with_raw(path)
    except OSError as exc:
        # Missing, unreadable or a directory: nothing was validated, so this is exit 2, not a gap.
        print(f"ERROR {path} cannot be opened, so nothing was validated: {exc}", file=sys.stderr)
        return 2, verdict_v1.build_error_envelope(
            assessor="pir",
            classification="STANDARD",
            error_code="IO_ERROR",
            error_message=f"packet cannot be opened: {exc}",
            run_context=_ctx(),
            subject_id=None,
            subject_path=path,
            subject_sha256=None,
        )
    except (ValueError, yaml.YAMLError) as exc:
        safe_msg = safe_loader.format_safe_parse_error(exc)
        findings = Findings()
        findings.rule("PIR-SCHEMA", f"packet could not be read: {safe_msg}", "$")
        if output_format == "summary":
            print(f"FAIL {path}\n  - {findings.items[0].render()}")
        return 1, gap_report_entry(
            path,
            None,
            findings,
            failing=True,
            subject_sha256=None,
            run_context=_ctx(),
            warnings_as_errors=warnings_as_errors,
            rules_evaluated=0,
        )

    subject_sha256 = verdict_v1.compute_subject_sha256(raw_bytes)
    try:
        findings = validate_packet(packet, schema, blame, vague)
    except Exception as exc:  # the CLI's boundary: one packet's fault must not hide the others
        fault = validator_fault(path, exc)
        return 2, verdict_v1.build_error_envelope(
            assessor="pir",
            classification="STANDARD",
            error_code="INTERNAL_ERROR",
            error_message=fault,
            run_context=_ctx(),
            subject_id=_subject_id_of(packet),
            subject_path=path,
            subject_sha256=subject_sha256,
        )
    failing = bool(findings.errors) or (warnings_as_errors and bool(findings.warnings))
    if output_format == "summary":
        verdict = "FAIL" if failing else "PASS"
        suffix = f" ({len(findings.warnings)} warning(s))" if findings.warnings and not failing else ""
        print(f"{verdict} {path}{suffix}")
        for finding in findings.errors:
            print(f"  - {finding.render()}")
        for finding in findings.warnings:
            print(f"  - warning {finding.render()}")
    return (
        1 if failing else 0,
        gap_report_entry(
            path,
            packet,
            findings,
            failing=failing,
            subject_sha256=subject_sha256,
            run_context=_ctx(),
            warnings_as_errors=warnings_as_errors,
            rules_evaluated=len(RULES),
        ),
    )


def validator_fault(path: Path, exc: Exception) -> str:
    """Report a validator that failed part-way through `path`, on stderr, and return the reason.

    Its findings so far are incomplete, so nothing may be read into them: the caller exits 2, as for a
    file that cannot be opened. This is a fault in the tool, not a gap in the artifact."""
    reason = (
        f"the validator failed on this file ({type(exc).__name__}: {exc}), so its findings are incomplete; "
        "this is a fault in the validator, not a gap in the artifact"
    )
    print(f"ERROR {path}: {reason}", file=sys.stderr)
    return reason


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate PIR packets and emit the gap report the interview is built from."
    )
    parser.add_argument("paths", nargs="+", help="PIR packet files (.yaml, .yml or .json).")
    parser.add_argument("--schema", default=str(DEFAULT_SCHEMA_PATH), help="Schema to enforce.")
    parser.add_argument(
        "--gap-report", help="Write a JSON gap report covering every packet validated to this path."
    )
    parser.add_argument("--warnings-as-errors", action="store_true", help="Exit non-zero on warnings too.")
    parser.add_argument(
        "--format",
        choices=["summary", "json"],
        default="summary",
        help="Stdout format: human summary (default) or compact verdict-v1 JSONL.",
    )
    parser.add_argument("--correlation-id", default=None, help="Optional correlation identifier.")
    parser.add_argument(
        "--trigger-source",
        default=None,
        help="Execution trigger source (interactive, automated, scheduled, or ci).",
    )
    args = parser.parse_args(argv)
    try:
        verdict_v1.build_run_context(tool_version=TOOL_VERSION, trigger_source=args.trigger_source)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    schema_path = Path(args.schema)
    packet_paths = [Path(raw) for raw in args.paths]

    gap_report_path: Path | None = Path(args.gap_report) if args.gap_report else None
    if gap_report_path is not None:
        try:
            verdict_v1.validate_output_path(
                gap_report_path,
                protected_paths=[*packet_paths, schema_path],
            )
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            if args.format == "json":
                ctx = verdict_v1.build_run_context(
                    tool_version=TOOL_VERSION,
                    correlation_id=args.correlation_id,
                    trigger_source=args.trigger_source,
                    catalog_sha256=None,
                )
                err_env = verdict_v1.build_error_envelope(
                    assessor="pir",
                    classification="STANDARD",
                    error_code="INVALID_ARGUMENTS",
                    error_message=str(exc),
                    run_context=ctx,
                    subject_id=None,
                    subject_path=None,
                    subject_sha256=None,
                )
                sys.stdout.write(verdict_v1.dumps_verdict(err_env, indent=None))
            return 2

    try:
        schema = load_schema(schema_path)
        blame = blame_patterns()
        vague = vague_action_patterns()
        catalog_sha256 = verdict_v1.compute_catalog_sha256(
            [BLAME_LEXICON_PATH, VAGUE_ACTION_LEXICON_PATH, schema_path],
            REPO_ROOT,
        )
    except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if args.format == "json":
            ctx = verdict_v1.build_run_context(
                tool_version=TOOL_VERSION,
                correlation_id=args.correlation_id,
                trigger_source=args.trigger_source,
                catalog_sha256=None,
            )
            err_env = verdict_v1.build_error_envelope(
                assessor="pir",
                classification="STANDARD",
                error_code="SCHEMA_OR_CATALOG_ERROR",
                error_message=str(exc),
                run_context=ctx,
                subject_id=None,
                subject_path=None,
                subject_sha256=None,
            )
            sys.stdout.write(verdict_v1.dumps_verdict(err_env, indent=None))
        return 2

    exit_code = 0
    entries: list[dict[str, Any]] = []
    for path in packet_paths:
        code, entry = validate_path(
            path,
            schema,
            blame,
            vague,
            args.warnings_as_errors,
            catalog_sha256=catalog_sha256,
            correlation_id=args.correlation_id,
            trigger_source=args.trigger_source,
            output_format=args.format,
        )
        exit_code = max(exit_code, code)
        entries.append(entry)

    if gap_report_path is not None:
        try:
            _atomic_write_text(gap_report_path, json.dumps(entries, indent=2, allow_nan=False) + "\n")
        except OSError as exc:
            print(f"ERROR: cannot write gap report {gap_report_path}: {exc}", file=sys.stderr)
            if args.format == "json":
                ctx = verdict_v1.build_run_context(
                    tool_version=TOOL_VERSION,
                    correlation_id=args.correlation_id,
                    trigger_source=args.trigger_source,
                    catalog_sha256=catalog_sha256,
                )
                err_env = verdict_v1.build_error_envelope(
                    assessor="pir",
                    classification="STANDARD",
                    error_code="IO_ERROR",
                    error_message=f"cannot write gap report: {exc}",
                    run_context=ctx,
                    subject_id=None,
                    subject_path=None,
                    subject_sha256=None,
                )
                sys.stdout.write(verdict_v1.dumps_verdict(err_env, indent=None))
            return 2
        print(f"gap report written to {gap_report_path}", file=sys.stderr)

    if args.format == "json":
        for entry in entries:
            sys.stdout.write(verdict_v1.dumps_verdict(entry, indent=None))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
