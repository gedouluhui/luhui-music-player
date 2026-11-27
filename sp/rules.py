"""Bounded JSON rule AST for smart playlists.

The module accepts data only: field/operator names come from fixed allowlists and
all user values become SQLite parameters. It never accepts SQL or executable code.
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any

FIELD_SPECS: dict[str, tuple[str | None, str]] = {
    "title": ("t.title", "text"),
    "artist": ("t.artist", "text"),
    "album": ("t.album", "text"),
    "album_artist": ("t.album_artist", "text"),
    "genre": ("t.genre", "text"),
    "year": ("t.year", "number"),
    "duration": ("t.duration", "number"),
    "bitrate": ("t.bitrate", "number"),
    "sample_rate": ("t.sample_rate", "number"),
    "added_at": ("t.added_at", "number"),
    "favorite": (None, "bool"),
    "play_count": (None, "number"),
}
LEAF_OPS = {"eq", "neq", "contains", "gt", "gte", "lt", "lte", "in", "is_null", "not_null"}
NULL_OPS = {"is_null", "not_null"}
MAX_DEPTH = 8
MAX_NODES = 64
MAX_CHILDREN = 8
MAX_IN_VALUES = 64


class RuleError(ValueError):
    """A rule is malformed, unsupported or exceeds the safety budget."""


def _fail(message: str):
    raise RuleError(message)


def _scalar(value: Any, kind: str, field: str) -> Any:
    if kind == "text":
        if not isinstance(value, str):
            _fail(f"字段 {field} 需要文本值")
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            _fail(f"字段 {field} 需要数值")
        if not math.isfinite(float(value)):
            _fail(f"字段 {field} 的数值必须是有限值")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            _fail(f"字段 {field} 需要 true 或 false")
        return value
    _fail(f"不支持的字段类型：{kind}")


def _validate(node: Any, depth: int, counter: list[int]) -> dict:
    if depth > MAX_DEPTH:
        _fail(f"规则嵌套不能超过 {MAX_DEPTH} 层")
    counter[0] += 1
    if counter[0] > MAX_NODES:
        _fail(f"规则节点不能超过 {MAX_NODES} 个")
    if not isinstance(node, dict):
        _fail("规则节点必须是对象")
    op = node.get("op")
    if op in ("and", "or"):
        if set(node) != {"op", "rules"} or not isinstance(node.get("rules"), list):
            _fail(f"{op} 规则只能包含 op 和 rules")
        children = node["rules"]
        if not 1 <= len(children) <= MAX_CHILDREN:
            _fail(f"{op} 需要 1–{MAX_CHILDREN} 个子规则")
        return {"op": op, "rules": [_validate(child, depth + 1, counter) for child in children]}
    if op == "not":
        if set(node) != {"op", "rule"}:
            _fail("not 规则只能包含 op 和 rule")
        return {"op": op, "rule": _validate(node["rule"], depth + 1, counter)}
    if op not in LEAF_OPS:
        _fail("不支持的规则操作")
    allowed = {"field", "op"} if op in NULL_OPS else {"field", "op", "value"}
    if set(node) != allowed:
        _fail("条件字段不符合规则格式")
    field = node.get("field")
    if field not in FIELD_SPECS:
        _fail("不支持的规则字段")
    _column, kind = FIELD_SPECS[field]
    result = {"field": field, "op": op}
    if op in NULL_OPS:
        if kind == "bool":
            _fail("布尔字段不支持空值判断")
        return result
    if op == "in":
        values = node.get("value")
        if not isinstance(values, list) or not 1 <= len(values) <= MAX_IN_VALUES:
            _fail(f"in 需要 1–{MAX_IN_VALUES} 个值")
        result["value"] = [_scalar(value, kind, field) for value in values]
    else:
        if op == "contains" and kind != "text":
            _fail("contains 只能用于文本字段")
        if op in ("gt", "gte", "lt", "lte") and kind == "bool":
            _fail("布尔字段不支持大小比较")
        result["value"] = _scalar(node.get("value"), kind, field)
    return result


def validate_rule(rule: Any) -> dict:
    """Return a normalized deep copy or raise RuleError."""
    return _validate(copy.deepcopy(rule), 0, [0])


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _leaf_sql(node: dict, alias: str) -> tuple[str, list[Any]]:
    field, op = node["field"], node["op"]
    column, kind = FIELD_SPECS[field]
    if field == "favorite":
        expression = f"EXISTS (SELECT 1 FROM favorites f WHERE f.track_id = {alias}.id)"
    elif field == "play_count":
        expression = f"(SELECT COUNT(*) FROM plays p WHERE p.track_id = {alias}.id)"
    else:
        expression = f"{alias}.{column.split('.', 1)[1]}"
    if op == "is_null":
        return f"{expression} IS NULL", []
    if op == "not_null":
        return f"{expression} IS NOT NULL", []
    if op == "in":
        placeholders = ",".join("?" for _ in node["value"])
        return f"{expression} IN ({placeholders})", list(node["value"])
    if op == "contains":
        return f"{expression} LIKE ? ESCAPE '\\'", ["%" + _escape_like(node["value"]) + "%"]
    operator = {"eq": "=", "neq": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
    return f"{expression} {operator} ?", [node["value"]]


def _compile(node: dict, alias: str) -> tuple[str, list[Any]]:
    if node["op"] in ("and", "or"):
        parts = [_compile(child, alias) for child in node["rules"]]
        return "(" + f" {node['op'].upper()} ".join(part[0] for part in parts) + ")", [
            value for part in parts for value in part[1]
        ]
    if node["op"] == "not":
        sql, args = _compile(node["rule"], alias)
        return f"(NOT {sql})", args
    return _leaf_sql(node, alias)


def compile_rule(rule: Any, alias: str = "t") -> tuple[str, list[Any]]:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
        raise RuleError("表别名格式不合法")
    return _compile(validate_rule(rule), alias)
