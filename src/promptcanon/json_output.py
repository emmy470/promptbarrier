"""Decode a model reply as one unambiguous JSON value."""

import json
from math import isfinite
from typing import Never

from pydantic import JsonValue


def decode_json_output(text: str) -> JsonValue:
    result: JsonValue = json.loads(
        text,
        parse_constant=_reject_constant,
        parse_float=_finite_float,
        object_pairs_hook=_unique_object,
    )
    return result


def _reject_constant(value: str) -> Never:
    raise ValueError("Invalid JSON number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not isfinite(number):
        raise ValueError("JSON number is outside the supported range")
    return number


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result
