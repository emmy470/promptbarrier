from urllib import request

import pytest

from promptbarrier.assertions import AssertionResult
from promptbarrier.assertions.json_schema import evaluate_json_schema
from promptbarrier.config import ConfigError
from promptbarrier.models import JsonSchemaAssertion


@pytest.fixture
def schema_assertion() -> JsonSchemaAssertion:
    return JsonSchemaAssertion(
        type="json_schema",
        json_schema={
            "type": "object",
            "required": ["items"],
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["quantity"],
                        "properties": {"quantity": {"type": "integer"}},
                    },
                },
            },
        },
    )


def test_validates_nested_json_with_surrounding_whitespace(
    schema_assertion: JsonSchemaAssertion,
) -> None:
    result = evaluate_json_schema(schema_assertion, '  {\n"items": [{"quantity": 2}]\n}\n')

    assert result == AssertionResult(True)


@pytest.mark.parametrize(
    ("output", "location", "keyword"),
    [
        ("{}", "$", "required"),
        (
            '{"items":[{"quantity":1},{"quantity":"synthetic-value"}]}',
            '$["items"][1]["quantity"]',
            "type",
        ),
    ],
)
def test_reports_the_first_schema_location_and_keyword(
    schema_assertion: JsonSchemaAssertion, output: str, location: str, keyword: str
) -> None:
    result = evaluate_json_schema(schema_assertion, output)

    assert not result.passed
    assert result.reason and location in result.reason and keyword in result.reason
    assert "synthetic-value" not in result.reason


@pytest.mark.parametrize(
    "output",
    [
        "",
        '```json\n{"items": []}\n```',
        '{"items": []} trailing',
        '{"items": [], "items": []}',
        "NaN",
        "-Infinity",
        "1e400",
    ],
)
def test_rejects_ambiguous_or_invalid_json_even_when_schema_is_true(output: str) -> None:
    assertion = JsonSchemaAssertion(type="json_schema", json_schema=True)

    assert evaluate_json_schema(assertion, output) == AssertionResult(
        False, "回复须为一个有效的 JSON 值"
    )


@pytest.mark.parametrize("schema", [True, False])
def test_supports_boolean_schemas_and_a_null_instance(schema: bool) -> None:
    assertion = JsonSchemaAssertion(type="json_schema", json_schema=schema)

    assert evaluate_json_schema(assertion, "null").passed is schema


def test_uses_the_declared_json_schema_draft() -> None:
    assertion = JsonSchemaAssertion(
        type="json_schema",
        json_schema={
            "$schema": "http://json-schema.org/draft-04/schema#",
            "type": "number",
            "minimum": 0,
            "exclusiveMinimum": True,
        },
    )

    assert evaluate_json_schema(assertion, "0.25").passed
    assert not evaluate_json_schema(assertion, "0").passed


def test_resolves_references_within_the_schema() -> None:
    assertion = JsonSchemaAssertion(
        type="json_schema",
        json_schema={"$defs": {"order_id": {"type": "string"}}, "$ref": "#/$defs/order_id"},
    )

    assert evaluate_json_schema(assertion, '"DEMO-001"').passed
    assert not evaluate_json_schema(assertion, "1").passed


def test_unresolved_references_are_config_errors_without_network_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject(*args: object, **kwargs: object) -> None:
        pytest.fail("schema validation attempted to fetch a remote reference")

    monkeypatch.setattr(request, "urlopen", reject)
    assertion = JsonSchemaAssertion(
        type="json_schema", json_schema={"$ref": "https://schema.example.test/order.json"}
    )

    with pytest.raises(ConfigError, match="本地解析"):
        evaluate_json_schema(assertion, "{}")


def test_infinite_schema_recursion_is_reported_as_a_config_error() -> None:
    assertion = JsonSchemaAssertion(type="json_schema", json_schema={"$ref": "#"})

    with pytest.raises(ConfigError, match="递归限制"):
        evaluate_json_schema(assertion, "{}")
