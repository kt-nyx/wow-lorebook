"""The normalized turn contract is local and does not require an API provider."""

from copy import deepcopy
from typing import Any

import pytest
from jsonschema.exceptions import SchemaError

from pipeline.ai import turns
from pipeline.ai.turns import ModelTurn, ResearchResponseError, build_response_body

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}},
          "required": ["ok"], "additionalProperties": False}


def test_local_request_detaches_inputs_and_checks_strict_nested_objects() -> None:
    inputs = [{"role": "user", "content": "Original"}]
    body = build_response_body(instructions="Use supplied evidence", input_items=inputs,
                               response_schema=SCHEMA, schema_name="result")
    inputs[0]["content"] = "Changed"
    assert body["input"][0]["content"] == "Original"
    assert body["model"] == "gpt-6.2-sol" and body["store"] is False
    with pytest.raises(ValueError, match="Strict schemas"):
        build_response_body(instructions="", input_items=[], response_schema={"type": "object"}, schema_name="bad")


def test_completed_retained_text_is_locally_validated_and_replay_timing_survives() -> None:
    turn = ModelTurn({"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": '{"ok":true}'},
    ]}]}, SCHEMA, replayed=True, elapsed_seconds=1.25)
    assert turn.json_object() == {"ok": True}
    assert turn.replayed and turn.timing["elapsed_seconds"] == 1.25


@pytest.mark.parametrize("payload", [
    {"status": "incomplete", "output": []},
    {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal"}]}]},
    {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"ok":"wrong"}'}]}]},
])
def test_incomplete_refusal_and_schema_failure_never_become_json_success(payload: dict[str, Any]) -> None:
    build_response_body(instructions="", input_items=[], response_schema=SCHEMA, schema_name="result")
    with pytest.raises(ResearchResponseError):
        ModelTurn(payload, SCHEMA).json_object()


def test_schema_success_cache_uses_current_canonical_value_and_is_bounded() -> None:
    turns._validated_strict_schema.cache_clear()
    schema = deepcopy(SCHEMA)
    turns._strict_schema(schema)
    turns._strict_schema(dict(reversed(list(schema.items()))))
    assert turns._validated_strict_schema.cache_info().hits == 1
    schema["properties"]["ok"]["type"] = "string"
    turns._strict_schema(schema)
    assert turns._validated_strict_schema.cache_info().misses == 2
    for index in range(65):
        turns._strict_schema({**SCHEMA, "title": f"Result {index}"})
    assert turns._validated_strict_schema.cache_info().currsize == 64


@pytest.mark.parametrize(("mutation", "error"), [
    ({"type": "invalid-json-schema-type"}, SchemaError),
    ({"required": []}, ValueError),
])
def test_mutated_invalid_schema_is_rejected_each_time_without_caching(mutation, error) -> None:
    turns._validated_strict_schema.cache_clear()
    schema = deepcopy(SCHEMA)
    turns._strict_schema(schema)
    schema.update(mutation)
    for _ in range(2):
        with pytest.raises(error):
            turns._strict_schema(schema)
    info = turns._validated_strict_schema.cache_info()
    assert info.misses == 3 and info.currsize == 1


def test_warm_json_schema_cannot_bless_mutated_tuple_required() -> None:
    turns._validated_strict_schema.cache_clear()
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    turns._strict_schema(schema)
    schema["required"] = ()
    for _ in range(2):
        with pytest.raises(SchemaError):
            turns._strict_schema(schema)
    assert schema["required"] == ()
    info = turns._validated_strict_schema.cache_info()
    assert info.currsize == 1 and info.hits == 0 and info.misses == 1


@pytest.mark.parametrize("extra", [{1: "unknown keyword"}, {"default": {"legacy"}}])
def test_non_json_schema_values_keep_legacy_uncached_validation(extra) -> None:
    turns._validated_strict_schema.cache_clear()
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False, **extra}
    before = deepcopy(schema)
    turns._strict_schema(schema)
    turns._strict_schema(schema)
    assert schema == before
    assert turns._validated_strict_schema.cache_info().currsize == 0


def test_valid_tuple_default_keeps_legacy_guard_and_request_detachment() -> None:
    turns._validated_strict_schema.cache_clear()
    schema = {**SCHEMA, "default": ("legacy",)}
    turns._strict_schema(schema)
    body = build_response_body(instructions="", input_items=[], response_schema=schema, schema_name="result")
    assert schema["default"] == ("legacy",)
    assert body["text"]["format"]["schema"]["default"] == ["legacy"]
    assert turns._validated_strict_schema.cache_info().currsize == 0
