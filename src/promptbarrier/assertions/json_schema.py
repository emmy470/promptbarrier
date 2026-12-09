"""Validate a complete JSON reply with the schema's declared draft."""

import json

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from jsonschema.validators import validator_for
from referencing import Registry
from referencing.exceptions import Unresolvable

from promptbarrier.assertions import AssertionResult
from promptbarrier.config import ConfigError
from promptbarrier.json_output import decode_json_output
from promptbarrier.models import JsonSchemaAssertion


def evaluate_json_schema(assertion: JsonSchemaAssertion, output: str) -> AssertionResult:
    schema = assertion.json_schema
    validator_class = validator_for(schema, default=Draft202012Validator)
    # A local registry resolves references without fetching arbitrary URIs.
    validator = validator_class(schema, registry=Registry())
    try:
        instance = decode_json_output(output)
    except (ValueError, RecursionError):
        return AssertionResult(False, "回复须为一个有效的 JSON 值")

    try:
        validator.validate(instance)
    except ValidationError as exc:
        path = "$" + "".join(f"[{json.dumps(part)}]" for part in exc.absolute_path)
        keyword = exc.validator or "false"
        return AssertionResult(False, f"回复在 {path} 未满足 JSON Schema 的 {keyword} 约束")
    except Unresolvable:
        raise ConfigError("JSON Schema 引用无法在本地解析") from None
    except RecursionError:
        raise ConfigError("JSON Schema 校验超过递归限制") from None
    return AssertionResult(True)
