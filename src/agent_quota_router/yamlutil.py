"""A tiny YAML subset loader (mappings, lists, scalars). No external dependency."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def load_yaml(path: str | Path) -> Any:
    text = Path(path).read_text(encoding="utf-8")
    return parse_yaml(text)


def parse_yaml(text: str) -> Any:
    lines = [
        (i + 1, raw.rstrip())
        for i, raw in enumerate(text.splitlines())
        if raw.strip() and not raw.lstrip().startswith("#")
    ]
    value, next_idx = _parse_block(lines, 0, 0)
    if next_idx != len(lines):
        raise ValueError(f"Unexpected content at line {lines[next_idx][0]}")
    return value


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _parse_block(lines: list[tuple[int, str]], idx: int, min_indent: int) -> tuple[Any, int]:
    if idx >= len(lines):
        return {}, idx
    _, content = lines[idx]
    indent = _indent(content)
    if indent < min_indent:
        return {}, idx
    if content.lstrip().startswith("- "):
        return _parse_list(lines, idx, indent)
    return _parse_map(lines, idx, indent)


def _parse_map(lines: list[tuple[int, str]], idx: int, indent: int) -> tuple[dict[str, Any], int]:
    result: dict[str, Any] = {}
    while idx < len(lines):
        lineno, content = lines[idx]
        current = _indent(content)
        if current < indent:
            break
        if current > indent:
            raise ValueError(f"Unexpected indent at line {lineno}")
        if content.lstrip().startswith("- "):
            raise ValueError(f"List item in a mapping at line {lineno}")
        stripped = content.strip()
        if ":" not in stripped:
            raise ValueError(f"Expected key: value at line {lineno}")
        key, remainder = stripped.split(":", 1)
        key = key.strip()
        remainder = remainder.strip()
        idx += 1
        if remainder:
            result[key] = _parse_scalar(remainder)
        else:
            value, idx = _parse_block(lines, idx, indent + 1)
            result[key] = value
    return result, idx


def _parse_list(lines: list[tuple[int, str]], idx: int, indent: int) -> tuple[list[Any], int]:
    result: list[Any] = []
    while idx < len(lines):
        lineno, content = lines[idx]
        current = _indent(content)
        if current < indent:
            break
        if current > indent or not content.lstrip().startswith("- "):
            raise ValueError(f"Unexpected list item at line {lineno}")
        remainder = content.lstrip()[2:].strip()
        idx += 1
        if not remainder:
            value, idx = _parse_block(lines, idx, indent + 2)
            result.append(value)
        elif remainder.endswith(":") and (":" not in remainder[:-1]):
            key = remainder[:-1].strip()
            value, idx = _parse_block(lines, idx, indent + 2)
            result.append({key: value})
        elif ":" in remainder and not remainder.startswith(("'", '"')):
            key, raw = remainder.split(":", 1)
            item: dict[str, Any] = {key.strip(): _parse_scalar(raw.strip())}
            nested, idx = _parse_map(lines, idx, indent + 2)
            item.update(nested)
            result.append(item)
        else:
            result.append(_parse_scalar(remainder))
    return result, idx


def _parse_scalar(raw: str) -> Any:
    if raw == "" or raw in {"null", "~", "Null", "NULL"}:
        return None
    if raw in {"true", "True", "TRUE"}:
        return True
    if raw in {"false", "False", "FALSE"}:
        return False
    if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
        return raw[1:-1]
    try:
        if raw.startswith(("0", "+", "-")) and raw.replace(".", "", 1).lstrip("+-").isdigit() is False:
            pass
        if "." in raw or "e" in raw.lower():
            return float(raw)
        return int(raw)
    except ValueError:
        return raw
