#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""lexicon_matcher.py: stdlib-only, zero-I/O Unicode-folded blame and vague-action matcher."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: Unicode categories dropped during folding: invisible format chars and combining marks.
INVISIBLE_CATEGORIES = frozenset({"Cf", "Mn", "Me"})
#: Scripts whose combining marks folding drops and whose lookalikes map to Latin.
ALPHABETIC_SCRIPTS = ("LATIN", "GREEK", "CYRILLIC")
#: A run of letters, and a Latin letter inside it: lookalikes map to Latin only in mixed-script words.
MIXED_SCRIPT_WORD = re.compile(r"[^\W\d_]+")
LATIN_LETTER = re.compile(r"[A-Za-z]")

#: Cyrillic and Greek letters that render like Latin letters.
CONFUSABLES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u0501\u04cf\u043a\u043c\u043d\u0442\u0432"
    "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0425\u0406\u0408\u0405"
    "\u03b1\u03bf\u03c1\u03b9\u03ba\u03bd\u03c5"
    "\u0391\u0392\u0395\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7\u0396",
    "aeopcyxijsdlkmhtbABEKMHOPCTXIJSaopikvuABEHIKMNOPTYXZ",
)

#: Runs of whitespace, hyphens and dashes, underscores, slashes and markdown emphasis between words.
SEPARATORS = re.compile(r"[\s\-\u2010-\u2015\u2212_*~`/]+")
#: A full stop between a letter and a lower-case letter ("human.error").
JOINING_DOT = re.compile(r"(?<=[^\W\d_])\.(?=[a-z])")
#: In-word separators ("care-lessly", "care.lessly") removed in the joined lexicon view.
INTRAWORD = re.compile(r"(?<=[^\W_])(?:[\-\u2010-\u2015\u2212_*~`/]|\.(?=[a-z]))+(?=[^\W_])")

#: Subject and modal preambles that may open an action item before its verb.
VAGUE_SUBJECT = (
    r"(?:we|they|i|(?:(?:the|our)\s+)?(?:[\w&/]+\s+){0,3}?(?:team|teams|squad|group|owner|owners|lead|leads|"
    r"champion|champions|practice|function|sre|sres|ops|dba|dbas|engineering|platform|on\s?call|coe))"
)
VAGUE_MODAL = (
    r"(?:will|shall|should|must|to|needs?\s+to|is\s+to|are\s+to|(?:is|are)\s+going\s+to|plans?\s+to|"
    r"intends?\s+to|agreed\s+to)"
)
VAGUE_PREAMBLE = rf"(?:(?:{VAGUE_SUBJECT})\s+)?{VAGUE_MODAL}\s+(?:(?:also|then|further|first|jointly)\s+)?"
CLAUSE_BREAK = re.compile(r"[,;:]\s*|\s+-\s+")
ACTION_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")
LEADING_ASIDE = re.compile(r"^\s*(?:[(\[][^()\[\]]{0,200}[)\]]\s*)+")


@dataclass(frozen=True)
class VagueTerm:
    """One vague-action lexicon entry, compiled."""

    term: str
    opening: re.Pattern[str]
    satisfied_by: re.Pattern[str] | None


@dataclass(frozen=True)
class VagueOpening:
    """A lexicon term that opens a sentence or clause of an action item."""

    term: VagueTerm
    sentence: str
    later: bool


def read_lookalikes(word: re.Match[str]) -> str:
    """Translate Cyrillic/Greek lookalikes to Latin when the word also holds a Latin letter."""
    text = word.group()
    return text.translate(CONFUSABLES) if LATIN_LETTER.search(text) else text


def fold(text: str) -> str:
    """Compatibility-decompose `text`, drop invisible marks on Latin/Greek/Cyrillic, and fold lookalikes."""
    if text.isascii():
        return text
    kept: list[str] = []
    base_is_alphabetic = False
    for char in unicodedata.normalize("NFKD", text):
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        if category in ("Mn", "Me"):
            if base_is_alphabetic or not kept:
                continue
        else:
            base_is_alphabetic = unicodedata.name(char, "").startswith(ALPHABETIC_SCRIPTS)
        kept.append(char)
    return MIXED_SCRIPT_WORD.sub(read_lookalikes, "".join(kept))


def lexicon_views(text: str) -> tuple[str, str]:
    """Return separator-collapsed and intraword-joined folded views of `text`."""
    folded = fold(text)
    return SEPARATORS.sub(" ", JOINING_DOT.sub(" ", folded)), SEPARATORS.sub(" ", INTRAWORD.sub("", folded))


def blame_terms_in(text: str, patterns: list[tuple[str, re.Pattern[str]]]) -> list[str]:
    """Return every lexicon term matched in either folded view of `text`."""
    views = lexicon_views(text)
    return [term for term, pattern in patterns if any(pattern.search(view) for view in views)]


def lexicon_terms_from_doc(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract non-empty `terms` entries from a pre-parsed lexicon mapping."""
    terms = doc.get("terms") if isinstance(doc, Mapping) else None
    if not isinstance(terms, list) or not terms:
        raise ValueError(
            "lexicon carries no terms; a lexicon with nothing in it would silently disable a rule"
        )
    return terms


def blame_patterns_from_doc(doc: Mapping[str, Any]) -> list[tuple[str, re.Pattern[str]]]:
    """Compile `(term, regex)` pairs from a pre-parsed blame-lexicon document."""
    return [
        (str(t["term"]), re.compile(str(t["pattern"]), re.IGNORECASE)) for t in lexicon_terms_from_doc(doc)
    ]


def vague_action_patterns_from_doc(doc: Mapping[str, Any]) -> list[VagueTerm]:
    """Compile `VagueTerm` entries from a pre-parsed vague-action-lexicon document."""
    compiled: list[VagueTerm] = []
    for entry in lexicon_terms_from_doc(doc):
        forms = entry.get("forms") or [entry["term"]]
        alternatives = "|".join(
            r"\s+".join(re.escape(word) for word in SEPARATORS.split(str(form)) if word)
            for form in [entry["term"], *forms]
        )
        satisfied = entry.get("satisfied_by")
        compiled.append(
            VagueTerm(
                str(entry["term"]),
                re.compile(rf"^\W*(?:{VAGUE_PREAMBLE})?(?:{alternatives})\b", re.IGNORECASE),
                re.compile(str(satisfied), re.IGNORECASE) if satisfied else None,
            )
        )
    return compiled


def opening_term(text: str, vague: list[VagueTerm]) -> VagueTerm | None:
    """Return the lexicon term that opens `text` after any leading aside, or None."""
    text = LEADING_ASIDE.sub("", text)
    for entry in vague:
        if entry.opening.search(text):
            return entry
    return None


def action_sentences(statement: str) -> list[str]:
    """Split `statement` into folded sentences after stripping leading asides."""
    sentences: list[str] = []
    for line in statement.splitlines():
        collapsed = LEADING_ASIDE.sub("", lexicon_views(line)[0].strip())
        sentences.extend(sentence for sentence in ACTION_SENTENCE_BREAK.split(collapsed) if sentence)
    return sentences


def vague_openings(statement: str, vague: list[VagueTerm]) -> list[VagueOpening]:
    """Return the opening vague term for the first sentence (any clause) and each later sentence."""
    sentences = action_sentences(statement)
    if not sentences:
        return []
    openings: list[VagueOpening] = []
    for clause in CLAUSE_BREAK.split(sentences[0]):
        entry = opening_term(clause, vague)
        if entry is not None:
            openings.append(VagueOpening(entry, sentences[0], later=False))
            break
    for sentence in sentences[1:]:
        entry = opening_term(sentence, vague)
        if entry is not None:
            openings.append(VagueOpening(entry, sentence, later=True))
    return openings
