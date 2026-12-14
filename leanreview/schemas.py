"""LLM の出力 (JSON) の形と、その簡易検証。"""
from __future__ import annotations

from typing import Any, Dict, List

_STR = {"type": "string"}
_STR_LIST = {"type": "array", "items": _STR}


def _obj(props: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_ATOM = _obj({"id": _STR, "gloss": _STR})

STRUCTURE = _obj({
    "summary": _STR,
    "main_question": _STR,
    "main_claim": _STR,
    "criteria": {"type": "array", "items": _obj({
        "name": _STR,
        "rating": {"type": "string", "enum": ["十分", "一部不足", "不足", "判断できない"]},
        "comment": _STR,
        "quote": _STR,
    })},
    "strengths": _STR_LIST,
    "concerns": _STR_LIST,
    "questions_for_author": _STR_LIST,
    "instructions_found_in_paper": _STR_LIST,
})

ARGUMENT = _obj({
    "arguments": {"type": "array", "items": _obj({
        "id": _STR,
        "title": _STR,
        "atoms": {"type": "array", "items": _ATOM},
        "premises": {"type": "array", "items": _obj({
            "id": _STR, "formula": _STR, "gloss": _STR, "quote": _STR,
        })},
        "conclusion": _obj({"formula": _STR, "gloss": _STR, "quote": _STR}),
        "caveats": _STR_LIST,
    })},
})

HIDDEN = _obj({
    "candidates": {"type": "array", "items": _obj({
        "argument_id": _STR,
        "formula": _STR,
        "gloss": _STR,
        "new_atoms": {"type": "array", "items": _ATOM},
        "rationale": _STR,
        "quote": _STR,
    })},
})

NOVELTY = ["新しさが明確", "違いの説明が要る", "すでに述べられている可能性", "判断できない"]
RELATIONS = ["同じ主張", "反対・緊張", "支持・補強", "方法の先例", "背景"]

PRIOR = _obj({
    "claims": {"type": "array", "items": _obj({
        "id": _STR,
        "claim": _STR,
        "quote": _STR,
        "novelty": {"type": "string", "enum": NOVELTY},
        "comment": _STR,
    })},
    "works": {"type": "array", "items": _obj({
        "id": _STR,
        "claim_ids": _STR_LIST,
        "authors": _STR,
        "year": _STR,
        "title": _STR,
        "container": _STR,
        "doi": _STR,
        "url": _STR,
        "relation": {"type": "string", "enum": RELATIONS},
        "relevance": _STR,
        "paper_quote": _STR,
    })},
    "questions_for_author": {"type": "array", "items": _obj({
        "question": _STR,
        "work_ids": _STR_LIST,
    })},
    "search_queries": _STR_LIST,
})

SCHEMAS = {"structure": STRUCTURE, "argument": ARGUMENT, "hidden": HIDDEN, "prior": PRIOR}

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool}


def validate(schema: Dict[str, Any], data: Any, path: str = "$") -> List[str]:
    """このプロジェクトで使う範囲の JSON Schema (type/properties/required/items/enum) を検査する。"""
    errors: List[str] = []
    expected = schema.get("type")
    if expected in _TYPES and not isinstance(data, _TYPES[expected]):
        return ["%s: %s が必要です" % (path, expected)]
    if "enum" in schema and data not in schema["enum"]:
        errors.append("%s: %r は %s のどれかである必要があります" % (path, data, "/".join(schema["enum"])))
    if expected == "object":
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in data:
                errors.append("%s: %s がありません" % (path, key))
        for key, value in data.items():
            if key in props:
                errors.extend(validate(props[key], value, "%s.%s" % (path, key)))
            elif schema.get("additionalProperties") is False:
                errors.append("%s: 想定外の項目 %s" % (path, key))
    if expected == "array" and "items" in schema:
        for i, item in enumerate(data):
            errors.extend(validate(schema["items"], item, "%s[%d]" % (path, i)))
    return errors
