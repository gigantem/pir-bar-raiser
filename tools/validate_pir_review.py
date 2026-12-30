#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""validate_pir_review.py: a reviewer-findings artifact says what it counted, about the packet it names.

Schema (schemas/pir-review.schema.json) plus the rules below, each with a stable `REVIEW-` id
so a finding can be named and asserted on by its id, as the packet and ledger findings
are. It exists for one defect: headline numbers typed rather than counted, a `blocker_count: 0` printed above
a blocker finding. So the counts are recomputed from the findings, and the status is derived
from them rather than read.

Two couplings are new here. The artifact carries the gate's own verdict (`gate_evidence`, copied
from the scaffold), and when `subject.revision` matches the packet on disk that evidence is
recomputed and must agree. And a review may not PASS a packet the gate rejects: the validator's
blockers are blockers. A FAIL review whose revision no longer matches the packet is reported as
stale (a warning), because a verdict on bytes that have since changed is history, not a verdict.
A passing review must be verifiable: with no revision, a
stale one, or an external subject, nothing here can show the gate passed the packet it names, so
PASS and PASS_WITH_WAIVERS are errors there.

The reviewer's own words are held to the PIR's standards: blameless, and finished (no placeholder
mark outside the evidence that quotes the packet). A waiver is accepted by a named person or team,
never the reviewer persona that found the risk. A passing review names every rule the gate warns
on, and is warned when a ledger it relies on still has open questions.

The judgements the gate cannot make are recorded one per packet item (`checks`): the summary, the
customer impact, each missed area, Five Whys chain, lesson, corrective action, action item, review
stage and open question, keyed by the item's id or, where it has none, its JSON pointer. Each
carries a verdict (met or not_met) and the basis the reviewer formed it on, held to what
catalogs/pir-review-checks.yaml says "met" means for that kind of item. The validator holds the key
set to the packet's items while the revision is current, refuses a basis that records no judgement,
and reads the verdicts against the findings: a not_met item is the target of a finding, and a met
item is not the target of a blocker. What it cannot tell is a false met from a true one; that is
the reviewer's judgement, and the signer reads it.

A scaffold (tools/render_pir_review_scaffold.py) cannot pass here: its `_scaffold` block fails
the schema and its ASSESSOR_JUDGEMENT_REQUIRED sentinels fail REVIEW-SENTINEL, which exists so
that a sentinel typed into a string field that happens to satisfy minLength is still caught.

Exit 0 when every artifact passes; 1 otherwise, listing each finding; 2 when it could not run (a
wrong argument, an unreadable schema, an artifact that cannot be opened, or a fault in the validator
itself, when that artifact's findings are incomplete). Each verdict and its findings are printed on
stdout; progress and the reason a run stopped go to stderr.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lexicon_matcher
import verdict_v1

try:
    import pir_interview
    import safe_loader
    import validate_pir
    import validate_pir_ledger
    import yaml
    from jsonschema import Draft202012Validator
except ImportError as _imp_exc:
    if __name__ == "__main__":
        print(
            f"ERROR: missing required runtime dependency ({_imp_exc.name or _imp_exc}); "
            "install the PIR requirements before running validate_pir_review.py",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    raise

TOOL_VERSION = "0.3.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA_PATH = REPO_ROOT / "schemas" / "pir-review.schema.json"
ERROR = validate_pir.ERROR
WARNING = validate_pir.WARNING
EXTERNAL_PREFIX = "external:"
DIGEST_PREFIX = "packet-sha256:"
JUDGEMENT = "ASSESSOR_JUDGEMENT_REQUIRED"
#: The sentinel however it is cased, separated or shortened ("assessor judgement required",
#: "ASSESSOR JUDGEMENT NEEDED", "ASSESSOR_JUDGEMENT_REQ."), its tail in capitals ("JUDGEMENT_REQUIRED
#: here") and the angle-bracket form of the same mark ("<judgement here>"): retyping it is not forming
#: the judgement it marks. Prose about a judgement ("no further judgement needed", "p99 < 1% on my
#: judgement > 200 ms") is not the mark: without "assessor" only capitals count, and the brackets hold
#: a few words, nothing else. Every alternative is bounded, so a long string is scanned in linear time.
JUDGEMENT_MARK = re.compile(
    r"(?i:assessor[\s_-]*judge?ment[\s_-]*(?:required|needed|req)\b)"
    r"|JUDGE?MENT[\s_-]*(?:REQUIRED|NEEDED|REQ)\b"
    r"|(?i:<[\w\s-]{0,40}judge?ment[\w\s-]{0,40}>)"
)


def judgement_mark(text: str) -> bool:
    """Whether `text` carries the sentinel, read through the packet validator's folding, so a
    zero-width space or a lookalike letter inside it does not hide it."""
    return JUDGEMENT_MARK.search(validate_pir.fold(text)) is not None


#: The reviewer persona's own name, read through the lexicon's folding (case, invisible characters,
#: lookalikes, any separator or none). It may form the judgements, but a waiver accepts a residual
#: risk on someone's behalf, and the persona that found it cannot.
REVIEWER_PERSONA = re.compile(r"(?<![a-z0-9])pir[\s.]*reviewers?(?![a-z0-9])", re.IGNORECASE)
#: reviews/<stem>/<YYYYMMDDTHHMMSSZ>-<reviewer>.json, the filing convention in reviews/README.md.
FILING_NAME = re.compile(r"^\d{8}T\d{6}Z-[a-z0-9-]+\.json$")

RULES: dict[str, str] = {
    "REVIEW-SCHEMA": ERROR,
    "REVIEW-SENTINEL": ERROR,
    "REVIEW-ID-SEQUENCE": ERROR,
    "REVIEW-COUNTS": ERROR,
    "REVIEW-STATUS": ERROR,
    "REVIEW-GATE-FAIL-PASSED": ERROR,
    "REVIEW-SUBJECT-UNRESOLVED": ERROR,
    "REVIEW-SUBJECT-ID": ERROR,
    "REVIEW-STAGE-AHEAD": ERROR,
    "REVIEW-SUBJECT-STALE": WARNING,
    "REVIEW-PASS-UNVERIFIED": ERROR,
    "REVIEW-GATE-EVIDENCE": ERROR,
    "REVIEW-LEDGER-UNRESOLVED": ERROR,
    "REVIEW-PATH-OUTSIDE": ERROR,
    "REVIEW-FINDING-SECTION": ERROR,
    "REVIEW-FINDING-RULE": ERROR,
    "REVIEW-BLAME-LANGUAGE": ERROR,
    "REVIEW-PARTY-PLACEHOLDER": ERROR,
    "REVIEW-FILING": ERROR,
    "REVIEW-COVERAGE": ERROR,
    "REVIEW-WAIVER-PARTY": ERROR,
    "REVIEW-PLACEHOLDER-TEXT": ERROR,
    "REVIEW-WARNING-UNADDRESSED": ERROR,
    "REVIEW-LEDGER-OPEN": WARNING,
    "REVIEW-LEDGER-AFTER-FILING": WARNING,
    "REVIEW-CHECK-MISSING": ERROR,
    "REVIEW-CHECK-UNKNOWN": ERROR,
    "REVIEW-CHECK-BASIS": ERROR,
    "REVIEW-CHECK-UNFOUND": ERROR,
    "REVIEW-CHECK-CONTRADICTED": ERROR,
}

#: The packet items a reviewer records one judgement on, in the order the review checklist walks
#: them: the kind, the pointer segments to the value or list, and whether its entries carry an id.
#: catalogs/pir-review-checks.yaml says what "met" means for each kind; tools/validate_catalogs.py
#: holds the catalog and the review schema to exactly these kinds.
ITEM_SOURCES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("summary", ("summary",), False),
    ("customer_impact", ("customer_impact",), False),
    ("missed_area", ("response_analysis", "missed"), False),
    ("five_whys_chain", ("five_whys",), True),
    ("lesson", ("lessons",), True),
    ("corrective_action", ("corrective_actions",), True),
    ("action_item", ("action_items",), True),
    ("review_stage", ("review", "stages"), False),
    ("open_question", ("review", "open_questions"), True),
)
ITEM_KINDS: tuple[str, ...] = tuple(kind for kind, _, _ in ITEM_SOURCES)
VERDICTS = ("met", "not_met")


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    message: str
    path: str = ""

    def render(self) -> str:
        where = f" (at {self.path})" if self.path else ""
        return f"{self.rule}: {self.message}{where}"


class Findings:
    def __init__(self) -> None:
        self.items: list[Finding] = []
        self.external: list[str] = []

    def rule(self, rule_id: str, message: str, path: str = "") -> None:
        if rule_id not in RULES:
            raise KeyError(f"unregistered review rule id {rule_id}")
        self.items.append(Finding(rule_id, RULES[rule_id], message, path))

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.items if f.severity == ERROR]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.items if f.severity == WARNING]


@dataclass(frozen=True)
class Item:
    """One packet item the review judges: its check key (the id, or the pointer when it has none),
    its kind, and the `$.` path and the pointer a finding's `target` may name it by."""

    key: str
    kind: str
    path: str
    pointer: str


def pointer_path(pointer: str) -> str:
    """An RFC 6901 pointer in the `$.` form findings and validator paths use: /a/b/0 -> $.a.b[0]."""
    path = "$"
    for segment in pointer.split("/")[1:]:
        path += f"[{segment}]" if segment.isdigit() else f".{segment}"
    return path


def review_items(packet: dict[str, Any]) -> list[Item]:
    """Every item of `packet` a review records a judgement on, in checklist order. An entry whose id
    is not a unique non-empty string, or looks like a pointer, is keyed by its pointer, so a packet the
    gate also rejects still has a well-defined item set."""
    items: list[Item] = []
    seen: set[str] = set()
    for kind, where, has_id in ITEM_SOURCES:
        node: Any = packet
        for part in where[:-1]:
            node = validate_pir.mapping(node).get(part)
        parent = validate_pir.mapping(node)
        pointer = "/" + "/".join(where)
        if not has_id and kind in ("summary", "customer_impact"):
            if where[-1] in parent:
                items.append(Item(pointer, kind, pointer_path(pointer), pointer))
                seen.add(pointer)
            continue
        for index, entry in enumerate(validate_pir.sequence(parent.get(where[-1]))):
            entry_pointer = f"{pointer}/{index}"
            identifier = entry.get("id") if has_id and isinstance(entry, dict) else None
            key = entry_pointer
            if (
                isinstance(identifier, str)
                and identifier
                and not identifier.startswith("/")
                and identifier not in seen
            ):
                key = identifier
            seen.add(key)
            items.append(Item(key, kind, pointer_path(entry_pointer), entry_pointer))
    return items


# ------------------------------------------------------------------------------------- loading


def load_schema(path: Path = DEFAULT_SCHEMA_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        schema = json.load(handle)
    if not isinstance(schema, dict):
        raise ValueError(f"{path}: schema root must be a JSON object")
    return schema


def load_review_with_raw(path: Path) -> tuple[dict[str, Any], bytes]:
    """A review artifact and its raw bytes, read as JSON with the loader's bounds."""
    data, raw_bytes, _ = safe_loader.parse_json_document_with_raw(path)
    if not isinstance(data, dict):
        raise safe_loader.SafeLoaderError("review root must be a JSON object")
    return data, raw_bytes


def load_review(path: Path) -> dict[str, Any]:
    """A review artifact, read as JSON whatever its suffix, with the loader's bounds: at most
    MAX_DOCUMENT_BYTES and MAX_DOCUMENT_DEPTH, and no key written twice."""
    return load_review_with_raw(path)[0]


def packet_digest(packet_path: Path) -> str:
    """sha256 over the packet's raw bytes, the repo-wide revision formula (shared with the scaffold)."""
    return DIGEST_PREFIX + hashlib.sha256(packet_path.read_bytes()).hexdigest()


def packet_findings(packet: dict[str, Any]) -> validate_pir.Findings:
    """The packet gate's findings, with the repository's own schema and lexicons."""
    return validate_pir.validate_packet(
        packet,
        validate_pir.load_schema(),
        validate_pir.blame_patterns(),
        validate_pir.vague_action_patterns(),
    )


def gate_evidence_for(packet: dict[str, Any]) -> dict[str, Any]:
    """What the gate says about a packet, in the shape the review records. Shared with the scaffold."""
    return evidence_from(packet_findings(packet))


def evidence_from(findings: validate_pir.Findings) -> dict[str, Any]:
    """The review's `gate_evidence` block for a set of packet findings."""
    return {
        "derived_by": "tools/render_pir_review_scaffold.py",
        "validator_status": "FAIL" if findings.errors else "PASS",
        "error_count": len(findings.errors),
        "warning_count": len(findings.warnings),
        "rule_ids": sorted({f.rule for f in findings.items}),
    }


# ------------------------------------------------------------------------------------- rules


def validate_schema(review: dict[str, Any], schema: dict[str, Any], out: Findings) -> None:
    for error in sorted(Draft202012Validator(schema).iter_errors(review), key=lambda e: list(e.path)):
        out.rule(
            "REVIEW-SCHEMA",
            f"schema violation: {error.message}",
            validate_pir.format_error_path(list(error.path)),
        )


def validate_sentinels(review: dict[str, Any], out: Findings) -> None:
    for path, text in validate_pir.iter_strings(review):
        if judgement_mark(text):
            out.rule(
                "REVIEW-SENTINEL",
                "a judgement field still carries the scaffold sentinel; this is not a review",
                path,
            )


def finding_list(review: dict[str, Any]) -> list[dict[str, Any]]:
    findings = review.get("findings")
    return [f for f in findings if isinstance(f, dict)] if isinstance(findings, list) else []


def expected_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    blockers = [f for f in findings if f.get("severity") == "blocker"]
    waived = [f for f in findings if isinstance(f.get("waiver"), dict)]
    return {
        "blocker_count": len(blockers),
        "non_blocker_count": len(findings) - len(blockers),
        "waiver_count": len(waived),
    }


def expected_status(findings: list[dict[str, Any]]) -> str:
    unwaived_blockers = [
        f for f in findings if f.get("severity") == "blocker" and not isinstance(f.get("waiver"), dict)
    ]
    if unwaived_blockers:
        return "FAIL"
    if any(isinstance(f.get("waiver"), dict) for f in findings):
        return "PASS_WITH_WAIVERS"
    return "PASS"


def validate_findings(review: dict[str, Any], sections: set[str], out: Findings) -> None:
    findings = finding_list(review)
    for index, finding in enumerate(findings):
        fid = str(finding.get("id"))
        expected = f"FIND-{index + 1:03d}"
        if fid != expected:
            out.rule(
                "REVIEW-ID-SEQUENCE",
                f"{fid} is out of sequence; expected {expected}",
                f"$.findings[{index}].id",
            )
        section = finding.get("section")
        if isinstance(section, str) and section not in sections:
            out.rule(
                "REVIEW-FINDING-SECTION",
                f"{fid} names section {section!r}, which is not a template section in the catalog",
                f"$.findings[{index}].section",
            )
        rule = finding.get("rule")
        if isinstance(rule, str) and rule not in validate_pir.RULES:
            out.rule(
                "REVIEW-FINDING-RULE",
                f"{fid} cites {rule}, which the validator does not define",
                f"$.findings[{index}].rule",
            )

    actual = expected_counts(findings)
    declared = {key: review.get(key) for key in actual}
    if all(isinstance(value, int) for value in declared.values()) and declared != actual:
        out.rule("REVIEW-COUNTS", f"counts {declared} do not match the findings {actual}", "$")

    status = review.get("status")
    should_be = expected_status(findings)
    if isinstance(status, str) and status in {"PASS", "FAIL", "PASS_WITH_WAIVERS"} and status != should_be:
        out.rule(
            "REVIEW-STATUS",
            f"status is {status} but the findings make it {should_be} (FAIL exactly when an unwaived blocker exists; "
            f"PASS_WITH_WAIVERS when every blocker is waived or any finding is)",
            "$.status",
        )


#: Every field of a finding the reviewer writes in their own words.
FINDING_PROSE = ("evidence", "rationale", "required_fix", "clarification_question", "target")


def review_prose(review: dict[str, Any]):
    """Every field of the review written in the reviewer's own words: (path, text). Rule ids, categories
    and other closed vocabulary are left out on purpose: "PIR-BLAME-LANGUAGE" itself contains "blame"."""
    if isinstance(review.get("summary"), str):
        yield "$.summary", review["summary"]
    coverage = review.get("coverage")
    if isinstance(coverage, dict):
        for section, judgement in coverage.items():
            if isinstance(judgement, str):
                yield f"$.coverage.{section}", judgement
    notes = review.get("notes")
    if isinstance(notes, str):
        yield "$.notes", notes
    elif isinstance(notes, list):
        for index, note in enumerate(notes):
            if isinstance(note, str):
                yield f"$.notes[{index}]", note
    for index, finding in enumerate(finding_list(review)):
        for field in FINDING_PROSE:
            if isinstance(finding.get(field), str):
                yield f"$.findings[{index}].{field}", finding[field]
        waiver = finding.get("waiver")
        if isinstance(waiver, dict) and isinstance(waiver.get("reason"), str):
            yield f"$.findings[{index}].waiver.reason", waiver["reason"]
    for key, entry in check_entries(review).items():
        if isinstance(entry.get("basis"), str):
            yield f"$.checks.{key}.basis", entry["basis"]


#: The fields of a finding that quote or point at the packet rather than judge it: the packet's own
#: "TBD" belongs in the evidence that reports it.
QUOTING_FIELDS = ("evidence", "target")


def own_words(review: dict[str, Any]):
    """The review's prose less the fields that quote the packet: (path, text)."""
    for path, text in review_prose(review):
        if not (path.startswith("$.findings[") and path.rsplit(".", 1)[-1] in QUOTING_FIELDS):
            yield path, text


def validate_placeholders(review: dict[str, Any], out: Findings) -> None:
    """The reviewer's own words are finished: no "TBD", "???", "TODO" or HUMAN_CONFIRM in a summary, a
    coverage judgement, a rationale, a fix, a question, a note or a waiver's reason. A sentinel left in
    is REVIEW-SENTINEL's, so it is reported once."""
    for path, text in own_words(review):
        mark = validate_pir.placeholder_mark(text)
        if mark and not judgement_mark(text):
            out.rule(
                "REVIEW-PLACEHOLDER-TEXT",
                f"{mark!r} marks unfinished text; write the judgement, or record FAIL until it is formed",
                path,
            )


def validate_blame(review: dict[str, Any], blame: list[tuple[str, re.Pattern[str]]], out: Findings) -> None:
    """The reviewer's own prose is held to the same standard as the PIR (deck: avoid blame in review),
    all of it: the summary, the notes, every finding's prose and every waiver's reason."""
    for path, text in review_prose(review):
        terms = validate_pir.blame_terms_in(text, blame)
        if terms:
            out.rule(
                "REVIEW-BLAME-LANGUAGE",
                f"'{terms[0]}' makes the review about a person; name the process gap instead",
                path,
            )


#: Whole-value coverage entries that record no judgement: they would be true of any packet. A
#: judgement may open with "No issues:" and go on to say what was checked; it may not stop there.
STOCK_JUDGEMENTS = frozenset(
    {
        "ok",
        "okay",
        "fine",
        "good",
        "all good",
        "looks good",
        "looks fine",
        "looks ok",
        "lgtm",
        "checked",
        "reviewed",
        "done",
        "no issues",
        "no issues found",
        "no problems",
        "no comments",
        "no findings",
        "nothing to add",
        "nothing found",
        "nothing to report",
        "as expected",
        "acceptable",
        "satisfactory",
        "not reviewed",
        "not checked",
        "skipped",
    }
)


def stock_judgement(value: str) -> str | None:
    """Why a coverage entry records no judgement, or None."""
    reason = validate_pir.evidence_placeholder(value)
    if reason:
        return reason
    core = validate_pir.core_text(value)
    return core if core in STOCK_JUDGEMENTS else None


def validate_coverage(review: dict[str, Any], sections: list[str], out: Findings) -> None:
    """Every template section was looked at, and the review says what was found there:
    a PASS with no findings and no coverage would otherwise record nothing at all."""
    coverage = review.get("coverage")
    if not isinstance(coverage, dict):
        return  # REVIEW-SCHEMA reports a missing or malformed coverage block
    for section in sections:
        if section not in coverage:
            out.rule(
                "REVIEW-COVERAGE",
                f"coverage has no judgement for section {section!r}; say what was checked there and what was found",
                "$.coverage",
            )
    for section, judgement in coverage.items():
        if section not in sections:
            out.rule(
                "REVIEW-COVERAGE",
                f"coverage names {section!r}, which is not a template section in the catalog",
                f"$.coverage.{section}",
            )
        elif isinstance(judgement, str) and not judgement_mark(judgement):
            reason = stock_judgement(judgement)
            if reason:
                out.rule(
                    "REVIEW-COVERAGE",
                    f"coverage for {section!r} records no judgement ({reason!r}); say what was checked and what was found",
                    f"$.coverage.{section}",
                )


def check_entries(review: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The review's recorded judgements, those that are mappings under string keys; the schema reports
    the rest."""
    checks = review.get("checks")
    if not isinstance(checks, dict):
        return {}
    return {key: entry for key, entry in checks.items() if isinstance(key, str) and isinstance(entry, dict)}


def target_prefixes(target: str) -> list[str]:
    """`target` and, for a `$.` path, every path it lies inside: $.a.b[0].c -> [$.a.b[0].c, $.a.b[0], $.a.b,
    $.a, $]. A finding on a path inside an item is about that item; an item's own id has no inside."""
    if not target.startswith("$"):
        return [target]
    prefixes = [target]
    position = max(target.rfind("."), target.rfind("["))
    while position > 0:
        target = target[:position]
        prefixes.append(target)
        position = max(target.rfind("."), target.rfind("["))
    return prefixes


def findings_by_place(findings: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Each finding under its target and under every path its target lies inside, built once so the
    cross-check reads each check in constant time whatever the review's size."""
    index: dict[str, list[dict[str, Any]]] = {}
    for finding in findings:
        target = finding.get("target")
        if isinstance(target, str):
            for place in target_prefixes(target):
                index.setdefault(place, []).append(finding)
    return index


def places_of(key: str, items: dict[str, Item] | None) -> list[str]:
    """Where a finding about the item checked at `key` may point: the key itself (an id, or a pointer),
    and the item's `$.` path and pointer, read from the packet's items when they are known (the
    revision is current) or derived from a pointer key when they are not."""
    if items is not None and key in items:
        return [key, items[key].path, items[key].pointer]
    if key.startswith("/"):
        return [key, pointer_path(key)]
    return [key]


def validate_check_entries(review: dict[str, Any], items: list[Item] | None, out: Findings) -> None:
    """Each recorded judgement, read on its own and against the findings: its basis says something
    (never a stock "Looks good" or a placeholder), a not_met item is the target of a finding (the
    shortfall has a required fix), and a met item is not the target of a blocker (a met item cannot
    block). A finding targets an item by its id, its pointer, its `$.` path or a path inside it; the
    `$.` path of an id-keyed item is known only while the revision is current. A sentinel left in a
    basis is REVIEW-SENTINEL's and a placeholder mark in one is REVIEW-PLACEHOLDER-TEXT's, so each is
    reported once."""
    by_place = findings_by_place(finding_list(review))
    by_key = {item.key: item for item in items} if items is not None else None
    for key, entry in check_entries(review).items():
        basis = entry.get("basis")
        if isinstance(basis, str) and not judgement_mark(basis) and not validate_pir.placeholder_mark(basis):
            reason = stock_judgement(basis)
            if reason:
                out.rule(
                    "REVIEW-CHECK-BASIS",
                    f"the basis for {key} records no judgement ({reason!r}); say what in the packet or its "
                    "sources shows the verdict",
                    f"$.checks.{key}.basis",
                )
        verdict = entry.get("verdict")
        about: list[dict[str, Any]] = []
        for place in places_of(key, by_key):
            about.extend(f for f in by_place.get(place, []) if f not in about)
        if verdict == "not_met" and not about:
            out.rule(
                "REVIEW-CHECK-UNFOUND",
                f"{key} is not_met but no finding targets it; record the finding with its required fix, or "
                "judge the item met and say on what basis",
                f"$.checks.{key}.verdict",
            )
        elif verdict == "met":
            blockers = [f for f in about if f.get("severity") == "blocker"]
            if blockers:
                out.rule(
                    "REVIEW-CHECK-CONTRADICTED",
                    f"{key} is met but {blockers[0].get('id')} is a blocker on it; a met item cannot block: "
                    "judge it not_met, or lower the finding",
                    f"$.checks.{key}.verdict",
                )


def validate_check_set(review: dict[str, Any], items: list[Item], out: Findings) -> None:
    """The recorded judgements are exactly the packet's items, each as its own kind: one judgement
    per item, none dropped, none invented. Read only while the revision is current, because the item
    set is derived from the packet on disk."""
    checks = review.get("checks")
    if not isinstance(checks, dict):
        return  # REVIEW-SCHEMA reports a missing or malformed checks block
    by_key = {item.key: item for item in items}
    for item in items:
        if item.key not in checks:
            out.rule(
                "REVIEW-CHECK-MISSING",
                f"no judgement is recorded for the {item.kind} {item.key}; the scaffold renders one per item",
                "$.checks",
            )
    for key, entry in checks.items():
        found = by_key.get(key)
        if found is None:
            out.rule(
                "REVIEW-CHECK-UNKNOWN",
                f"{key} is not an item of the packet (an id, or the pointer of an item without one)",
                f"$.checks.{key}",
            )
        elif isinstance(entry, dict) and isinstance(entry.get("kind"), str) and entry["kind"] != found.kind:
            out.rule(
                "REVIEW-CHECK-UNKNOWN",
                f"{key} is checked as {entry['kind']!r} but it is {found.kind!r}",
                f"$.checks.{key}.kind",
            )


def validate_parties(review: dict[str, Any], out: Findings) -> None:
    """Who formed the judgements, and who accepted each waived risk, are named (accountability is named).
    The test is an owner's: a placeholder, a bare role, a channel, a tool or "me" names nobody, while
    the persona "pir-reviewer" and a named person do."""
    reason = validate_pir.owner_placeholder(review.get("reviewer"))
    if reason:
        out.rule(
            "REVIEW-PARTY-PLACEHOLDER",
            f"reviewer names nobody ({reason!r}); name the persona or person",
            "$.reviewer",
        )
    for index, finding in enumerate(finding_list(review)):
        waiver = finding.get("waiver")
        by = waiver.get("by") if isinstance(waiver, dict) else None
        reason = validate_pir.owner_placeholder(by)
        if reason:
            out.rule(
                "REVIEW-PARTY-PLACEHOLDER",
                f"{finding.get('id')} is waived by nobody accountable ({reason!r}); name who accepted the residual risk",
                f"$.findings[{index}].waiver.by",
            )
        elif isinstance(by, str) and any(
            REVIEWER_PERSONA.search(view) for view in validate_pir.lexicon_views(by)
        ):
            out.rule(
                "REVIEW-WAIVER-PARTY",
                f"{finding.get('id')} is waived by the reviewer persona; the persona finds the risk but cannot "
                "accept it: name the person or team who did",
                f"$.findings[{index}].waiver.by",
            )


def check_reference(label: str, reference: Any, repo_root: Path, rule_id: str, out: Findings) -> Path | None:
    if not isinstance(reference, str) or not reference:
        return None
    if reference.startswith(EXTERNAL_PREFIX):
        out.external.append(f"{label}: {reference[len(EXTERNAL_PREFIX) :]}")
        return None
    target = validate_pir.contained_path(reference, repo_root)
    if target is None:
        out.rule(
            "REVIEW-PATH-OUTSIDE",
            f"{reference} leaves the repository root, so it is not opened; a cited path is relative to the root "
            f"and stays inside it (prefix it '{EXTERNAL_PREFIX}' if it deliberately lives elsewhere)",
            label,
        )
        return None
    if not target.is_file():
        out.rule(
            rule_id,
            f"{reference} does not resolve (prefix it '{EXTERNAL_PREFIX}' if it deliberately lives elsewhere)",
            label,
        )
        return None
    return target


#: The packet's statuses in the order a PIR moves through them (schemas/pir-packet.schema.json).
PACKET_STATUS_ORDER = ("draft", "in_team_review", "in_go_review", "published")
#: The least advanced packet status each review stage can be held at. A review may not claim a stage the packet has not reached; reviewing a packet that has
#: moved further (a readiness audit of a published PIR) is allowed.
STAGE_NEEDS_STATUS = {
    "readiness": "draft",
    "team": "in_team_review",
    "go": "in_go_review",
    "exec_go": "in_go_review",
}

#: Statuses that assert the packet is fit for its stage; a FAIL asserts nothing about the gate.
PASSING = frozenset({"PASS", "PASS_WITH_WAIVERS"})


def claims_a_pass(review: dict[str, Any]) -> bool:
    """Whether the review's status is PASS or PASS_WITH_WAIVERS; a status of another type claims nothing."""
    status = review.get("status")
    return isinstance(status, str) and status in PASSING


def unverified_pass(review: dict[str, Any], why: str, out: Findings) -> None:
    out.rule(
        "REVIEW-PASS-UNVERIFIED",
        f"status is {review.get('status')} but {why}, so nothing shows the gate passes the packet reviewed; "
        f"re-render the scaffold against the packet as it is now and review that, or record FAIL",
        "$.subject",
    )


def validate_subject(review: dict[str, Any], repo_root: Path, out: Findings) -> list[Item] | None:
    """The subject's cross-file checks. Returns the packet's items when the review is of the packet's
    current bytes, so the recorded judgements can be held to them; None otherwise."""
    subject = validate_pir.mapping(review.get("subject"))
    passing = claims_a_pass(review)
    path = subject.get("path")
    if passing and isinstance(path, str) and path.startswith(EXTERNAL_PREFIX):
        unverified_pass(review, "the packet is external and cannot be read here", out)
    packet_path = check_reference(
        "$.subject.path", subject.get("path"), repo_root, "REVIEW-SUBJECT-UNRESOLVED", out
    )
    for index, ledger in enumerate(review.get("clarification_ledgers") or []):
        ledger_path = check_reference(
            f"$.clarification_ledgers[{index}]", ledger, repo_root, "REVIEW-LEDGER-UNRESOLVED", out
        )
        if passing and ledger_path is not None:
            validate_ledger_settled(ledger_path, f"$.clarification_ledgers[{index}]", out)
    if packet_path is None:
        return None
    try:
        packet, raw_packet_bytes, _ = safe_loader.load_document_with_raw(packet_path)
    except OSError as exc:
        out.rule("REVIEW-SUBJECT-UNRESOLVED", f"packet could not be read: {exc}", "$.subject.path")
        return None
    except (ValueError, yaml.YAMLError) as exc:
        out.rule(
            "REVIEW-SUBJECT-UNRESOLVED",
            f"packet could not be read: {safe_loader.format_safe_parse_error(exc)}",
            "$.subject.path",
        )
        return None
    gate = packet_findings(packet)
    if subject.get("id") != packet.get("id"):
        out.rule(
            "REVIEW-SUBJECT-ID",
            f"subject.id is {subject.get('id')!r} but the packet declares {packet.get('id')!r}",
            "$.subject.id",
        )
    stage, status = review.get("review_stage"), packet.get("status")
    needed = STAGE_NEEDS_STATUS.get(stage) if isinstance(stage, str) else None
    # An unknown stage is REVIEW-SCHEMA's to report, an unknown status the packet validator's.
    if (
        needed is not None
        and status in PACKET_STATUS_ORDER
        and PACKET_STATUS_ORDER.index(status) < PACKET_STATUS_ORDER.index(needed)
    ):
        out.rule(
            "REVIEW-STAGE-AHEAD",
            f"review_stage is {stage!r} but the packet's status is {status!r}; a {stage} review needs a "
            f"packet at {needed!r} or later, so this review claims a stage the PIR has not reached",
            "$.review_stage",
        )

    revision = subject.get("revision")
    current = DIGEST_PREFIX + verdict_v1.compute_subject_sha256(raw_packet_bytes)
    if not isinstance(revision, str):
        if passing:
            reason = "is null (no digest was observed)" if revision is None else "is not a digest"
            unverified_pass(review, f"subject.revision {reason}", out)
        return None
    if revision != current:
        if passing:
            unverified_pass(
                review,
                f"the packet has changed since it was reviewed (reviewed {revision[:23]}..., now {current[:23]}...)",
                out,
            )
            return None
        out.rule(
            "REVIEW-SUBJECT-STALE",
            f"the packet has changed since this review (reviewed {revision[:23]}..., now {current[:23]}...); "
            f"the verdict is history, not a verdict on the current packet",
            "$.subject.revision",
        )
        return None
    # Only now is the review known to be of these bytes: a stale pass is already an error, and a
    # stale FAIL is history, whose item set is the old packet's.
    items = review_items(packet)
    validate_check_set(review, items, out)
    if passing:
        validate_warnings_addressed(review, gate, out)
    declared = review.get("gate_evidence")
    if isinstance(declared, dict):
        fresh = evidence_from(gate)
        if declared != fresh:
            out.rule(
                "REVIEW-GATE-EVIDENCE",
                f"gate_evidence {declared} disagrees with a fresh run of the validator {fresh}; it is copied from the scaffold, never typed",
                "$.gate_evidence",
            )
    return items


def validate_ledger_settled(ledger_path: Path, label: str, out: Findings) -> None:
    """A passing review that relies on a ledger with questions still open says so (a warning): the
    owner has not yet answered everything the gate asked."""
    try:
        ledger = validate_pir.load_document(ledger_path)
    except OSError as exc:
        out.rule("REVIEW-LEDGER-UNRESOLVED", f"ledger could not be read: {exc}", label)
        return
    except (ValueError, yaml.YAMLError) as exc:
        out.rule(
            "REVIEW-LEDGER-UNRESOLVED",
            f"ledger could not be read: {safe_loader.format_safe_parse_error(exc)}",
            label,
        )
        return
    status = ledger.get("status")
    if status != "RESOLVED":
        out.rule(
            "REVIEW-LEDGER-OPEN",
            f"the review passes, but this ledger's status is {status!r}: questions are still open; record "
            "what the review relied on, or wait for the ledger to be RESOLVED",
            label,
        )


def cites(review: dict[str, Any], rule_id: str) -> bool:
    """Whether a finding names `rule_id` as its rule, or a finding or coverage entry mentions it."""
    mention = re.compile(rf"(?<![A-Z0-9-]){re.escape(rule_id)}(?![A-Z0-9-])")
    for finding in finding_list(review):
        if finding.get("rule") == rule_id:
            return True
    for path, text in review_prose(review):
        if (path.startswith("$.findings[") or path.startswith("$.coverage.")) and mention.search(text):
            return True
    return False


def validate_warnings_addressed(review: dict[str, Any], gate: validate_pir.Findings, out: Findings) -> None:
    """A passing review has looked at every warning the gate raised: each warned rule is a finding's
    rule, or is named in a finding or a coverage entry with what the reviewer made of it. The gate's
    warnings are the softer guidance the review is for; passing over one in silence is not a review."""
    for rule_id in sorted({finding.rule for finding in gate.warnings}):
        if not cites(review, rule_id):
            out.rule(
                "REVIEW-WARNING-UNADDRESSED",
                f"the gate warns {rule_id} on this packet and the review passes without a word on it; record a "
                "finding, or say in the section's coverage why it does not matter here",
                "$.findings",
            )


def validate_gate_coupling(review: dict[str, Any], out: Findings) -> None:
    evidence = review.get("gate_evidence")
    if not isinstance(evidence, dict):
        return
    if evidence.get("validator_status") == "FAIL" and claims_a_pass(review):
        out.rule(
            "REVIEW-GATE-FAIL-PASSED",
            f"status is {review.get('status')} but the validator FAILs this packet ({evidence.get('error_count')} error(s)); "
            f"a review cannot pass a packet the gate rejects",
            "$.status",
        )


def validate_filing(
    review: dict[str, Any], artifact_path: Path | None, repo_root: Path, out: Findings
) -> None:
    """An artifact under reviews/<stem>/ reviews pirs/<stem>.yaml, whether or not that packet exists: a
    review filed under a stem it does not review is misfiled either way."""
    if artifact_path is None:
        return
    try:
        relative = artifact_path.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return
    if not relative.parts or relative.parts[0] != "reviews":
        return
    if len(relative.parts) != 3:
        # Only reviews/<stem>/<file>.json is a review; any other depth escapes the stem binding.
        out.rule(
            "REVIEW-FILING",
            f"{relative} is not filed as reviews/<stem>/<YYYYMMDDTHHMMSSZ>-<reviewer>.json",
            "$",
        )
        return
    stem = relative.parts[1]
    if not FILING_NAME.match(relative.name):
        out.rule("REVIEW-FILING", f"{relative} is not named <YYYYMMDDTHHMMSSZ>-<reviewer>.json", "$")
    elif filed_at(artifact_path, repo_root) is None:
        out.rule(
            "REVIEW-FILING",
            f"{relative} is named for {relative.name[:16]}, which is no real time; name it for when it was filed",
            "$",
        )
    subject = validate_pir.mapping(review.get("subject"))
    expected = f"pirs/{stem}.yaml"
    if subject.get("path") != expected:
        out.rule(
            "REVIEW-FILING",
            f"filed under reviews/{stem}/ but subject.path is {subject.get('path')!r}, not {expected}",
            "$.subject.path",
        )


def filed_at(artifact_path: Path | None, repo_root: Path) -> datetime | None:
    """When a review filed as reviews/<stem>/<YYYYMMDDTHHMMSSZ>-<reviewer>.json says it was filed, or
    None for a review not filed so, or named for a time the calendar rejects (REVIEW-FILING reports
    both)."""
    if artifact_path is None:
        return None
    try:
        relative = artifact_path.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return None
    if len(relative.parts) != 3 or relative.parts[0] != "reviews" or not FILING_NAME.match(relative.name):
        return None
    try:
        return datetime.strptime(relative.name[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def validate_ledger_dates(
    review: dict[str, Any], artifact_path: Path | None, repo_root: Path, out: Findings
) -> None:
    """A filed review cannot rely on an answer given after it was filed: the filing time in its name is
    the upper bound a ledger's own dates lack (a warning, since the answer may only be misdated)."""
    filed = filed_at(artifact_path, repo_root)
    if filed is None:
        return
    for index, reference in enumerate(validate_pir.sequence(review.get("clarification_ledgers"))):
        ledger_path = (
            validate_pir.contained_path(reference, repo_root) if isinstance(reference, str) else None
        )
        if ledger_path is None or not ledger_path.is_file():
            continue  # REVIEW-LEDGER-UNRESOLVED or REVIEW-PATH-OUTSIDE reports it
        try:
            ledger = validate_pir.load_document(ledger_path)
        except (OSError, ValueError, yaml.YAMLError):
            continue  # REVIEW-LEDGER-UNRESOLVED reports an unreadable ledger
        late = [
            f"{question.get('id')} ({question['answered_at']})"
            for question in validate_pir.sequence(ledger.get("questions"))
            if isinstance(question, dict)
            and isinstance(question.get("answered_at"), str)
            and (answered := validate_pir_ledger.parse_ledger_date(question["answered_at"])) is not None
            and validate_pir_ledger.after(answered, filed)
        ]
        if late:
            out.rule(
                "REVIEW-LEDGER-AFTER-FILING",
                f"{reference} records answers given after this review was filed "
                f"({filed.strftime('%Y-%m-%dT%H:%M:%SZ')}): {', '.join(late)}; a review cannot rely on an answer "
                "not yet given, so when were they, really?",
                f"$.clarification_ledgers[{index}]",
            )


def validate_review(
    review: dict[str, Any],
    schema: dict[str, Any],
    repo_root: Path = REPO_ROOT,
    artifact_path: Path | None = None,
) -> Findings:
    out = Findings()
    validate_schema(review, schema, out)
    validate_sentinels(review, out)
    sections = list(pir_interview.load_section_catalog())
    validate_findings(review, set(sections), out)
    validate_coverage(review, sections, out)
    validate_blame(review, validate_pir.blame_patterns(), out)
    validate_placeholders(review, out)
    validate_parties(review, out)
    validate_gate_coupling(review, out)
    items = validate_subject(review, repo_root, out)
    validate_check_entries(review, items, out)
    validate_filing(review, artifact_path, repo_root, out)
    validate_ledger_dates(review, artifact_path, repo_root, out)
    return out


# --------------------------------------------------------------------------------------- CLI


def _non_blank_str(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _review_subject_id(review: dict[str, Any] | None) -> str | None:
    if not isinstance(review, dict):
        return None
    subject = review.get("subject")
    if not isinstance(subject, dict):
        return None
    return _non_blank_str(subject.get("id"))


def _review_finding_to_verdict_v1(finding: Finding) -> dict[str, Any]:
    return {
        "rule_id": finding.rule,
        "severity": "BLOCKER" if finding.severity == ERROR else "WARNING",
        "section": "review",
        "path": finding.path,
        "source_line": None,
        "message": finding.message,
        "remediation": None,
    }


def _review_extensions(review: dict[str, Any] | None, *, status: str, blocker_count: int) -> dict[str, Any]:
    if not isinstance(review, dict):
        return {
            "review_status": "FAIL",
            "review_stage": None,
            "reviewer": None,
            "reviewer_normalized": None,
            "reviewer_is_persona": False,
            "subject_path": None,
            "subject_revision": None,
        }
    reviewer_raw = review.get("reviewer")
    reviewer = _non_blank_str(reviewer_raw)
    reviewer_normalized = (
        (" ".join(lexicon_matcher.fold(reviewer_raw).casefold().split()) or None)
        if isinstance(reviewer_raw, str)
        else None
    )
    reviewer_is_persona = isinstance(reviewer_raw, str) and any(
        REVIEWER_PERSONA.search(view) for view in lexicon_matcher.lexicon_views(reviewer_raw)
    )
    raw_subject = review.get("subject")
    subject: dict[str, Any] = raw_subject if isinstance(raw_subject, dict) else {}
    subject_path = subject.get("path") if isinstance(subject.get("path"), str) else None
    subject_revision = _non_blank_str(subject.get("revision"))
    raw_status = review.get("status")
    review_status = (
        raw_status
        if isinstance(raw_status, str) and raw_status in {"PASS", "PASS_WITH_WAIVERS", "FAIL"}
        else "FAIL"
    )
    if blocker_count > 0 or status != "PASS":
        review_status = "FAIL"
        subject_revision = None
    return {
        "review_status": review_status,
        "review_stage": _non_blank_str(review.get("review_stage")),
        "reviewer": reviewer,
        "reviewer_normalized": reviewer_normalized,
        "reviewer_is_persona": reviewer_is_persona,
        "subject_path": subject_path,
        "subject_revision": subject_revision,
    }


def validate_path(
    path: Path,
    schema: dict[str, Any],
    repo_root: Path,
    *,
    output_format: str = "summary",
    catalog_sha256: str | None = None,
    correlation_id: str | None = None,
    trigger_source: str | None = None,
) -> int:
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
        review, raw_bytes = load_review_with_raw(path)
    except OSError as exc:
        # Missing, unreadable or a directory: nothing was validated, so this is exit 2, not a gap.
        print(f"ERROR {path} cannot be opened, so nothing was validated: {exc}", file=sys.stderr)
        if output_format == "json":
            err_env = verdict_v1.build_error_envelope(
                assessor="pir-review",
                classification="STANDARD",
                error_code="IO_ERROR",
                error_message=f"review cannot be opened: {exc}",
                run_context=_ctx(),
                subject_id=None,
                subject_path=path,
                subject_sha256=None,
            )
            sys.stdout.write(verdict_v1.dumps_verdict(err_env, indent=None))
        return 2
    except (ValueError, json.JSONDecodeError) as exc:
        safe_msg = safe_loader.format_safe_parse_error(exc)
        if output_format == "summary":
            print(f"FAIL {path}\n  - REVIEW-SCHEMA: review could not be read: {safe_msg}")
        else:
            parse_findings = Findings()
            parse_findings.rule("REVIEW-SCHEMA", f"review could not be read: {safe_msg}", "$")
            env = verdict_v1.build_verdict_envelope(
                assessor="pir-review",
                subject_id=None,
                subject_path=path,
                subject_sha256=None,
                status="FAIL",
                classification="STANDARD",
                rules_declared=len(RULES),
                rules_evaluated=0,
                findings=[_review_finding_to_verdict_v1(f) for f in parse_findings.items],
                run_context=_ctx(),
                extensions=_review_extensions(None, status="FAIL", blocker_count=1),
            )
            sys.stdout.write(verdict_v1.dumps_verdict(env, indent=None))
        return 1

    subject_sha256 = verdict_v1.compute_subject_sha256(raw_bytes)
    try:
        findings = validate_review(review, schema, repo_root, path)
    except Exception as exc:  # the CLI's boundary: one artifact's fault must not hide the others
        fault = validate_pir.validator_fault(path, exc)
        if output_format == "json":
            err_env = verdict_v1.build_error_envelope(
                assessor="pir-review",
                classification="STANDARD",
                error_code="INTERNAL_ERROR",
                error_message=fault,
                run_context=_ctx(),
                subject_id=_review_subject_id(review),
                subject_path=path,
                subject_sha256=subject_sha256,
            )
            sys.stdout.write(verdict_v1.dumps_verdict(err_env, indent=None))
        return 2

    verdict = "FAIL" if findings.errors else "PASS"
    if output_format == "summary":
        suffix = (
            f" ({len(findings.external)} external reference(s) not resolved here)"
            if findings.external
            else ""
        )
        print(f"{verdict} {path}{suffix}")
        for finding in findings.errors:
            print(f"  - {finding.render()}")
        for finding in findings.warnings:
            print(f"  - warning {finding.render()}")
        for reference in findings.external:
            print(f"  external: {reference}")
    else:
        env = verdict_v1.build_verdict_envelope(
            assessor="pir-review",
            subject_id=_review_subject_id(review),
            subject_path=path,
            subject_sha256=subject_sha256,
            status=verdict,
            classification="STANDARD",
            rules_declared=len(RULES),
            rules_evaluated=len(RULES),
            findings=[_review_finding_to_verdict_v1(f) for f in findings.items],
            run_context=_ctx(),
            extensions=_review_extensions(review, status=verdict, blocker_count=len(findings.errors)),
        )
        sys.stdout.write(verdict_v1.dumps_verdict(env, indent=None))
    return 1 if findings.errors else 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate PIR reviewer-findings artifacts against schema and semantic rules."
    )
    parser.add_argument("paths", nargs="+", help="Review artifacts (.json).")
    parser.add_argument("--schema", default=str(DEFAULT_SCHEMA_PATH), help="Schema to enforce.")
    parser.add_argument(
        "--repo-root",
        default=str(Path.cwd()),
        help="Directory cited paths are relative to. Defaults to the current directory: run from the "
        "root of the repository that holds pirs/ and reviews/.",
    )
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
    try:
        schema = load_schema(schema_path)
        catalog_sha256 = verdict_v1.compute_catalog_sha256(
            [
                validate_pir.BLAME_LEXICON_PATH,
                validate_pir.VAGUE_ACTION_LEXICON_PATH,
                pir_interview.SECTIONS_PATH,
                validate_pir.DEFAULT_SCHEMA_PATH,
                schema_path,
            ],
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
                assessor="pir-review",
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
    repo_root = Path(args.repo_root)
    exit_code = 0
    for raw in args.paths:
        exit_code = max(
            exit_code,
            validate_path(
                Path(raw),
                schema,
                repo_root,
                output_format=args.format,
                catalog_sha256=catalog_sha256,
                correlation_id=args.correlation_id,
                trigger_source=args.trigger_source,
            ),
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
