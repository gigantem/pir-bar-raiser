# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""Unit tests for tools/lexicon_matcher.py."""

from __future__ import annotations

import lexicon_matcher
import pytest


def test_fold_and_homoglyph_matching() -> None:
    assert lexicon_matcher.fold("T\u200bBD") == "TBD"
    assert lexicon_matcher.fold("\u0440ir-reviewer") == "pir-reviewer"
    views = lexicon_matcher.lexicon_views("care-lessly and human\u200b.error")
    assert "human error" in views[0]
    assert "carelessly" in views[1]


def test_lexicon_terms_from_doc_refuses_empty() -> None:
    with pytest.raises(ValueError, match="no terms"):
        lexicon_matcher.lexicon_terms_from_doc({})
    with pytest.raises(ValueError, match="no terms"):
        lexicon_matcher.lexicon_terms_from_doc({"terms": []})


def test_blame_and_vague_action_matching_over_parsed_dicts() -> None:
    blame_doc = {"terms": [{"term": "human error", "pattern": r"\bhuman\s?errors?\b"}]}
    patterns = lexicon_matcher.blame_patterns_from_doc(blame_doc)
    assert lexicon_matcher.blame_terms_in("Caused by hum\u0430n-error.", patterns) == ["human error"]

    vague_doc = {
        "terms": [
            {
                "term": "monitor",
                "forms": ["monitor", "monitoring"],
                "satisfied_by": r"^(?=.*\balert\b)(?=.*\bthreshold\b)",
            }
        ]
    }
    terms = lexicon_matcher.vague_action_patterns_from_doc(vague_doc)
    openings = lexicon_matcher.vague_openings("Monitor queue depth with a new alert threshold.", terms)
    assert len(openings) == 1
    assert openings[0].term.term == "monitor"
    assert openings[0].later is False
    assert openings[0].term.satisfied_by is not None
    assert openings[0].term.satisfied_by.search(openings[0].sentence) is not None

    bare = lexicon_matcher.vague_openings("Fix pool. Monitor latency.", terms)
    assert len(bare) == 1
    assert bare[0].later is True
    assert bare[0].term.satisfied_by is not None
    assert bare[0].term.satisfied_by.search(bare[0].sentence) is None
