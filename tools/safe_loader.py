#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mike Gigante <mike.gigante@gmail.com>
"""safe_loader.py: bounded YAML/JSON parsing, snippet-free error formatting, and path containment."""

from __future__ import annotations

import json
import math
from collections.abc import Hashable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import yaml

#: Maximum size for authored packets, overlays, catalogs, interviews, ledgers, and reviews (1 MiB).
PACKET_MAX_BYTES = 1 << 20
#: Backward-compatible alias retained for callers importing MAX_DOCUMENT_BYTES.
MAX_DOCUMENT_BYTES = PACKET_MAX_BYTES
#: Maximum size for JSON telemetry inputs (16 MiB); never applied to YAML-routed parses.
TELEMETRY_MAX_BYTES = 16 << 20
#: Maximum container nesting depth across mappings, lists, tuples, and sets.
MAX_DOCUMENT_DEPTH = 64
#: The tag PyYAML assigns to an unquoted `<<` merge key.
YAML_MERGE_TAG = "tag:yaml.org,2002:merge"
#: Standard supported document suffixes.
SUPPORTED_SUFFIXES = {".json", ".yaml", ".yml"}

_FORBIDDEN_YAML_TAGS = (
    "tag:yaml.org,2002:omap",
    "tag:yaml.org,2002:pairs",
    "tag:yaml.org,2002:set",
    "tag:yaml.org,2002:binary",
)


class SafeLoaderError(ValueError):
    """Fixed, non-echoing parse or bounds error raised by safe_loader."""


class SafeLoaderYAMLError(yaml.constructor.ConstructorError):
    """YAML error whose string representation omits raw source snippets."""

    def __str__(self) -> str:
        problem = self.problem or "invalid YAML"
        if self.problem_mark is not None:
            return f"{problem} (line {self.problem_mark.line + 1}, column {self.problem_mark.column + 1})"
        return problem


class NoAliasLoader(yaml.SafeLoader):
    """SafeLoader refusing YAML aliases, merge keys, duplicate keys, and non-JSON YAML tags."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise SafeLoaderYAMLError(
                None,
                None,
                "YAML aliases (*name, <<: *name) are not accepted in a document",
                event.start_mark,
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        seen: set[Hashable] = set()
        for key_node, _ in node.value:
            if key_node.tag == YAML_MERGE_TAG:
                raise SafeLoaderYAMLError(
                    None,
                    None,
                    "YAML merge keys (<<) are not accepted in a document; write each key out where it belongs",
                    key_node.start_mark,
                )
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                continue
            if key in seen:
                raise SafeLoaderYAMLError(
                    None,
                    None,
                    "a key appears twice in one mapping; write each key once",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _refuse_forbidden_yaml_tag(loader: NoAliasLoader, node: yaml.Node) -> Any:
    del loader
    raise SafeLoaderYAMLError(
        None,
        None,
        f"YAML tag {node.tag} is not accepted in a document",
        node.start_mark,
    )


for _forbidden_tag in _FORBIDDEN_YAML_TAGS:
    NoAliasLoader.add_constructor(_forbidden_tag, _refuse_forbidden_yaml_tag)


def _refuse_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """`object_pairs_hook` for JSON: the mapping, unless a key appears twice in it."""
    mapping: dict[str, Any] = {}
    for key, value in pairs:
        if key in mapping:
            raise SafeLoaderError("a key appears twice in one object; write each key once")
        mapping[key] = value
    return mapping


def _refuse_nonfinite_constant(token: str) -> Any:
    del token
    raise SafeLoaderError("non-finite JSON constant (NaN/Infinity) is not accepted")


def nesting_depth(document: Any) -> int:
    """Maximum container nesting depth across dicts (keys and values), lists, tuples, and sets."""
    deepest = 0
    stack: list[tuple[Any, int]] = [(document, 1)]
    while stack:
        node, level = stack.pop()
        if isinstance(node, dict):
            deepest = max(deepest, level)
            next_level = level + 1
            for key, value in node.items():
                stack.append((key, next_level))
                stack.append((value, next_level))
        elif isinstance(node, list | tuple | set):
            deepest = max(deepest, level)
            next_level = level + 1
            for item in node:
                stack.append((item, next_level))
    return deepest


def _check_no_nonfinite_floats(document: Any) -> None:
    """Reject NaN/Infinity floats anywhere in parsed containers without recursion."""
    stack: list[Any] = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, float):
            if not math.isfinite(node):
                raise SafeLoaderError("non-finite float (NaN/Infinity) is not accepted")
        elif isinstance(node, dict):
            for key, value in node.items():
                stack.append(key)
                stack.append(value)
        elif isinstance(node, list | tuple | set):
            stack.extend(node)


def read_bounded_bytes(path: Path, *, max_bytes: int = PACKET_MAX_BYTES) -> bytes:
    """Read at most `max_bytes` bytes directly from `path`, refusing oversized streams."""
    if max_bytes < 0:
        raise SafeLoaderError("max_bytes must be non-negative")
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise SafeLoaderError(f"document exceeds the limit of at most {max_bytes} bytes")
    return raw


def read_bounded_text(path: Path, *, max_bytes: int = PACKET_MAX_BYTES) -> str:
    """Read and UTF-8 decode at most `max_bytes` bytes from `path`."""
    return read_bounded_bytes(path, max_bytes=max_bytes).decode("utf-8")


def _too_deep() -> SafeLoaderError:
    return SafeLoaderError(
        f"document nests more than {MAX_DOCUMENT_DEPTH} levels deep; an artifact may nest at most that"
    )


def _validate_parsed_tree(data: Any) -> Any:
    if nesting_depth(data) > MAX_DOCUMENT_DEPTH:
        raise _too_deep()
    _check_no_nonfinite_floats(data)
    return data


def parse_json_document_with_raw(path: Path, *, max_bytes: int = PACKET_MAX_BYTES) -> tuple[Any, bytes, str]:
    """Single-read any-suffix JSON loader returning `(data, raw_bytes, raw_text)`."""
    raw_bytes = read_bounded_bytes(path, max_bytes=max_bytes)
    text = raw_bytes.decode("utf-8")
    try:
        data = json.loads(
            text,
            object_pairs_hook=_refuse_repeated_keys,
            parse_constant=_refuse_nonfinite_constant,
        )
    except RecursionError:
        raise _too_deep() from None
    return _validate_parsed_tree(data), raw_bytes, text


def parse_json_document(path: Path, *, max_bytes: int = PACKET_MAX_BYTES) -> Any:
    """Parse a JSON artifact of any suffix with bounded size, depth, unique keys, and finite floats."""
    return parse_json_document_with_raw(path, max_bytes=max_bytes)[0]


def _parse_yaml_with_raw(path: Path, *, max_bytes: int) -> tuple[Any, bytes, str]:
    effective_max = min(max_bytes, PACKET_MAX_BYTES)
    raw_bytes = read_bounded_bytes(path, max_bytes=effective_max)
    text = raw_bytes.decode("utf-8")
    try:
        data = yaml.load(text, Loader=NoAliasLoader)
    except RecursionError:
        raise _too_deep() from None
    except SafeLoaderYAMLError:
        raise
    except yaml.YAMLError as exc:
        problem_mark = getattr(exc, "problem_mark", None)
        raw_problem = getattr(exc, "problem", None)
        problem = (
            f"{type(exc).__name__}: {raw_problem}" if raw_problem else f"{type(exc).__name__}: invalid YAML"
        )
        raise SafeLoaderYAMLError(None, None, problem, problem_mark) from None
    return _validate_parsed_tree(data), raw_bytes, text


def parse_document(
    path: Path, *, yaml_for_any_suffix: bool = False, max_bytes: int = PACKET_MAX_BYTES
) -> Any:
    """Parse a JSON or YAML artifact with bounded size, depth, and strict YAML safety."""
    suffix = path.suffix.lower()
    if suffix == ".json":
        return parse_json_document(path, max_bytes=max_bytes)
    if suffix in {".yaml", ".yml"} or yaml_for_any_suffix:
        return _parse_yaml_with_raw(path, max_bytes=max_bytes)[0]
    raise SafeLoaderError(
        f"unsupported packet format '{path.suffix}'; expected one of {sorted(SUPPORTED_SUFFIXES)}"
    )


def load_document_with_raw(
    path: Path, *, max_bytes: int = PACKET_MAX_BYTES
) -> tuple[dict[str, Any], bytes, str]:
    """Single bounded read returning `(mapping_doc, raw_bytes, raw_text)` for JSON or YAML."""
    suffix = path.suffix.lower()
    if suffix == ".json":
        data, raw_bytes, text = parse_json_document_with_raw(path, max_bytes=max_bytes)
    elif suffix in {".yaml", ".yml"}:
        data, raw_bytes, text = _parse_yaml_with_raw(path, max_bytes=max_bytes)
    else:
        raise SafeLoaderError(
            f"unsupported packet format '{path.suffix}'; expected one of {sorted(SUPPORTED_SUFFIXES)}"
        )
    if not isinstance(data, dict):
        raise SafeLoaderError("packet root must be a mapping")
    return data, raw_bytes, text


def load_document(path: Path, *, max_bytes: int = PACKET_MAX_BYTES) -> dict[str, Any]:
    """Load a mapping-root JSON or YAML artifact with bounded size and depth."""
    return load_document_with_raw(path, max_bytes=max_bytes)[0]


def contained_path(reference: str, repo_root: Path) -> Path | None:
    """Return resolved `repo_root / reference` when it resolves inside `repo_root`, else None."""
    if PurePosixPath(reference).is_absolute() or PureWindowsPath(reference).anchor:
        return None
    resolved_root = repo_root.resolve()
    resolved_target = (resolved_root / reference).resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError:
        return None
    return resolved_target


def format_safe_parse_error(exc: Exception) -> str:
    """Format a parse exception without echoing raw YAML lines, duplicate keys, or raw bytes."""
    if isinstance(exc, SafeLoaderError):
        return str(exc)
    if isinstance(exc, SafeLoaderYAMLError):
        return str(exc)
    if isinstance(exc, yaml.YAMLError):
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            return f"{type(exc).__name__}: invalid YAML (line {mark.line + 1}, column {mark.column + 1})"
        return f"{type(exc).__name__}: invalid YAML"
    if isinstance(exc, json.JSONDecodeError):
        return f"JSONDecodeError: {exc.msg} (line {exc.lineno}, column {exc.colno})"
    if isinstance(exc, UnicodeDecodeError):
        return f"UnicodeDecodeError: invalid {exc.encoding} byte sequence at offset {exc.start}"
    if isinstance(exc, ValueError):
        return "ValueError: invalid document value"
    return f"{type(exc).__name__}: parse error"
