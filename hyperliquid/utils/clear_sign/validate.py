"""Strict shape check for Hyperliquid actions.

A matching hash proves the app described the action it asks you to sign. It does not prove the preview showed
everything in it. This check rejects any field the spec does not know, and any value of the wrong kind, so an
action cannot carry something the user was never shown. Behaviour mirrors ts/src/validate.ts exactly.
"""

from __future__ import annotations

from typing import Any

import re

from .action_schemas import ACTION_SCHEMAS

_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")
_HEX = re.compile(r"^0x[0-9a-fA-F]*$")


def _is_int(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    return isinstance(v, int) or (isinstance(v, float) and v.is_integer())


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _leaf_ok(kind: str, v: Any) -> bool:
    if kind == "int":
        return _is_int(v)
    if kind == "num":
        return _is_num(v)
    if kind == "bool":
        return isinstance(v, bool)
    if kind == "str":
        return isinstance(v, str)
    if kind == "scalar":
        return isinstance(v, str) or _is_num(v)
    if kind == "addr":
        return isinstance(v, str) and bool(_ADDR.match(v))
    if kind == "hex":
        return isinstance(v, str) and bool(_HEX.match(v))
    if kind == "object":
        return isinstance(v, dict)
    return False


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def check(node: Any, v: Any, path: str = "") -> list[str]:
    """Return problems as 'path: reason' strings, in deterministic order."""
    if isinstance(node, str):
        return [] if _leaf_ok(node, v) else [f"{path or 'value'}: expected {node}"]
    if "lit" in node:
        return [] if v == node["lit"] and type(v) is type(node["lit"]) else [f"{path or 'value'}: unexpected value"]
    if "enum" in node:
        return [] if isinstance(v, str) and v in node["enum"] else [f"{path or 'value'}: not an allowed value"]
    if "opt" in node:
        if v is None:
            return [] if node.get("null") else [f"{path or 'value'}: must not be null"]
        return check(node["opt"], v, path)
    if "arr" in node:
        if not isinstance(v, list):
            return [f"{path or 'value'}: expected a list"]
        out: list[str] = []
        for i, item in enumerate(v):
            out += check(node["arr"], item, f"{path}[{i}]")
        return out
    if "tuple" in node:
        items = node["tuple"]
        if not isinstance(v, list) or len(v) != len(items):
            return [f"{path or 'value'}: expected a list of {len(items)}"]
        out = []
        for i, (sub, item) in enumerate(zip(items, v)):
            out += check(sub, item, f"{path}[{i}]")
        return out
    if "union" in node:
        for option in node["union"]:
            if not check(option, v, path):
                return []
        return [f"{path or 'value'}: does not match any allowed form"]
    if "obj" in node:
        return check_fields(node["obj"], v, path)
    return [f"{path or 'value'}: unsupported schema"]


def check_fields(fields: dict[str, Any], v: Any, path: str = "") -> list[str]:
    if not isinstance(v, dict):
        return [f"{path or 'value'}: expected an object"]
    out: list[str] = []
    for key in sorted(v):
        if key not in fields:
            out.append(f"{_join(path, key)}: unknown field")
    for key in sorted(fields):
        sub = fields[key]
        if key not in v:
            if not (isinstance(sub, dict) and "opt" in sub):
                out.append(f"{_join(path, key)}: missing")
            continue
        out += check(sub, v[key], _join(path, key))
    return out


def action_problems(action: Any) -> list[str] | None:
    """None if the action type has no schema; otherwise the problems of the closest matching variant."""
    if not isinstance(action, dict):
        return ["action: expected an object"]
    t = action.get("type")
    variants = ACTION_SCHEMAS.get(t) if isinstance(t, str) else None
    if variants is None:
        return None
    body = {k: x for k, x in action.items() if k != "type"}
    best: list[str] | None = None
    for fields in variants:
        p = check_fields(fields, body)
        if not p:
            return []
        if best is None or len(p) < len(best):
            best = p
    return best or []
