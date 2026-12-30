# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""Unit tests for tools/safe_loader.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import safe_loader
import yaml


def test_stream_bounded_reads_and_yaml_cap_under_telemetry_limit(tmp_path: Path) -> None:
    json_path = tmp_path / "telemetry.json"
    big_payload = json.dumps({"payload": "x" * (safe_loader.PACKET_MAX_BYTES + 1024)})
    json_path.write_text(big_payload, encoding="utf-8")

    with pytest.raises(safe_loader.SafeLoaderError, match="at most"):
        safe_loader.read_bounded_bytes(json_path)

    parsed_json = safe_loader.parse_document(json_path, max_bytes=safe_loader.TELEMETRY_MAX_BYTES)
    assert isinstance(parsed_json, dict)

    yaml_path = tmp_path / "oversized.yaml"
    yaml_path.write_text("payload: '" + ("y" * (safe_loader.PACKET_MAX_BYTES + 64)) + "'\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderError, match="at most"):
        safe_loader.parse_document(yaml_path, max_bytes=safe_loader.TELEMETRY_MAX_BYTES)

    any_suffix = tmp_path / "oversized.txt"
    any_suffix.write_text(
        "payload: '" + ("z" * (safe_loader.PACKET_MAX_BYTES + 64)) + "'\n", encoding="utf-8"
    )
    with pytest.raises(safe_loader.SafeLoaderError, match="at most"):
        safe_loader.parse_document(
            any_suffix, yaml_for_any_suffix=True, max_bytes=safe_loader.TELEMETRY_MAX_BYTES
        )


def test_load_document_with_raw_and_mapping_root_enforcement(tmp_path: Path) -> None:
    yaml_path = tmp_path / "doc.yaml"
    raw = b"id: PIR-2026-0001\r\nstatus: draft\r\n"
    yaml_path.write_bytes(raw)
    doc, raw_bytes, raw_text = safe_loader.load_document_with_raw(yaml_path)
    assert doc["id"] == "PIR-2026-0001"
    assert raw_bytes == raw
    assert raw_text == raw.decode("utf-8")

    list_path = tmp_path / "list.yaml"
    list_path.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderError, match="mapping"):
        safe_loader.load_document(list_path)


def test_nonfinite_floats_rejected_across_json_and_yaml(tmp_path: Path) -> None:
    nan_json = tmp_path / "nan.json"
    nan_json.write_text('{"x": NaN}', encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderError, match="non-finite"):
        safe_loader.parse_json_document(nan_json)

    inf_yaml = tmp_path / "inf.yaml"
    inf_yaml.write_text("x: .inf\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderError, match="non-finite"):
        safe_loader.parse_document(inf_yaml)

    nan_key_yaml = tmp_path / "nan_key.yaml"
    nan_key_yaml.write_text(".nan: 1\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderError, match="non-finite"):
        safe_loader.parse_document(nan_key_yaml)


def test_nesting_depth_covers_dict_list_tuple_set_and_recursion(tmp_path: Path) -> None:
    nested: object = "leaf"
    for _ in range(safe_loader.MAX_DOCUMENT_DEPTH):
        nested = (nested,)
    assert safe_loader.nesting_depth(nested) == safe_loader.MAX_DOCUMENT_DEPTH
    assert safe_loader.nesting_depth({(1, 2): {3}}) == 2

    deep_json = tmp_path / "deep.json"
    depth = safe_loader.MAX_DOCUMENT_DEPTH + 2
    deep_json.write_text("[" * depth + "1" + "]" * depth, encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderError, match="levels deep"):
        safe_loader.parse_json_document(deep_json)


def test_no_alias_loader_refuses_aliases_merge_dupes_and_forbidden_tags_without_snippets(
    tmp_path: Path,
) -> None:
    alias_path = tmp_path / "alias.yaml"
    alias_path.write_text("a: &a [1]\nb: *a\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderYAMLError, match="aliases"):
        safe_loader.parse_document(alias_path)

    merge_path = tmp_path / "merge.yaml"
    merge_path.write_text("base: {a: 1}\nchild:\n  <<: {a: 1}\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderYAMLError, match="merge key"):
        safe_loader.parse_document(merge_path)

    dupe_path = tmp_path / "dupe.yaml"
    dupe_path.write_text("secret_key_name: 1\nsecret_key_name: 2\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderYAMLError, match="appears twice") as exc_info:
        safe_loader.parse_document(dupe_path)
    assert "secret_key_name" not in str(exc_info.value)
    assert "secret_key_name" not in safe_loader.format_safe_parse_error(exc_info.value)

    for tag_name, content in (
        ("omap", "x: !!omap [a: 1]\n"),
        ("pairs", "x: !!pairs [a: 1]\n"),
        ("set", "x: !!set {a: null}\n"),
        ("binary", "x: !!binary R0lGODlh\n"),
    ):
        tag_path = tmp_path / f"{tag_name}.yaml"
        tag_path.write_text(content, encoding="utf-8")
        with pytest.raises(safe_loader.SafeLoaderYAMLError, match="not accepted"):
            safe_loader.parse_document(tag_path)

    syntax_path = tmp_path / "syntax.yaml"
    syntax_path.write_text("token: [unterminated_secret_value\n", encoding="utf-8")
    with pytest.raises(safe_loader.SafeLoaderYAMLError) as syn_info:
        safe_loader.parse_document(syntax_path)
    assert "unterminated_secret_value" not in str(syn_info.value)
    assert "unterminated_secret_value" not in safe_loader.format_safe_parse_error(syn_info.value)


def test_format_safe_parse_error_and_contained_path(tmp_path: Path) -> None:
    assert (
        safe_loader.format_safe_parse_error(ValueError("leaked_secret"))
        == "ValueError: invalid document value"
    )
    assert safe_loader.format_safe_parse_error(RuntimeError("boom")) == "RuntimeError: parse error"
    assert "line 1" in safe_loader.format_safe_parse_error(json.JSONDecodeError("bad", "{", 0))
    assert "offset 0" in safe_loader.format_safe_parse_error(
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")
    )
    assert "YAMLError" in safe_loader.format_safe_parse_error(yaml.YAMLError("raw_secret"))

    assert safe_loader.contained_path("a/b.yaml", tmp_path) == tmp_path / "a/b.yaml"
    assert safe_loader.contained_path("../escape.yaml", tmp_path) is None
    assert safe_loader.contained_path("/etc/passwd", tmp_path) is None
