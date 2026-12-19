"""Local structured-turn contract, independent of authentication or HTTP clients.

The request/output shape retains the existing host function-loop vocabulary.
It does not contact an API. Codex execution receipts remain the transport record;
normalized function calls are synthetic actions executed only by Lorebook.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, cast

from jsonschema import Draft202012Validator

from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes

MODEL = "gpt-6.2-sol"


def _strict_schema(schema: dict[str, Any]) -> None:
    """Check the schema's current value; reuse successful structure checks only."""
    try:
        canonical = canonical_bytes(schema)
    except (TypeError, ValueError):
        _check_strict_schema(schema)
        return
    if not _same_json_value(schema, json.loads(canonical)):
        _check_strict_schema(schema)
        return
    _validated_strict_schema(canonical)


def _same_json_value(original: Any, decoded: Any) -> bool:
    """Serialization must not bless a schema by changing Python value types."""
    if type(original) is not type(decoded):
        return False
    if isinstance(original, dict):
        return (original.keys() == decoded.keys() and all(type(key) is str
            and _same_json_value(value, decoded[key]) for key, value in original.items()))
    if isinstance(original, list):
        return len(original) == len(decoded) and all(
            _same_json_value(left, right) for left, right in zip(original, decoded, strict=True))
    return original == decoded


@lru_cache(maxsize=64)
def _validated_strict_schema(canonical_schema: bytes) -> None:
    """Cache schema structure, never submitted actions, payloads or provenance."""
    _check_strict_schema(json.loads(canonical_schema))


def _check_strict_schema(schema: dict[str, Any]) -> None:
    Draft202012Validator.check_schema(schema)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("type") == "object":
                properties = value.get("properties", {})
                if value.get("additionalProperties") is not False or set(
                    value.get("required", [])
                ) != set(properties):
                    raise ValueError("Strict schemas require every object property and forbid extras")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(schema)


def build_response_body(
    *, instructions: str, input_items: list[dict[str, Any]],
    response_schema: dict[str, Any], schema_name: str,
    tools: list[dict[str, Any]] | None = None, max_output_tokens: int = 10_000,
    model: str = MODEL, reasoning_effort: str = "medium",
    service_tier: str = "codex_subscription",
) -> dict[str, Any]:
    """Build a detached normalized host request; never dispatch it over HTTP."""
    _strict_schema(response_schema)
    for tool in tools or []:
        if tool.get("type") != "function" or tool.get("strict") is not True:
            raise ValueError("Host tools must be strict functions")
        _strict_schema(tool["parameters"])
    body: dict[str, Any] = {
        "model": model, "instructions": instructions, "input": input_items,
        "store": False, "service_tier": service_tier,
        "reasoning": {"effort": reasoning_effort}, "max_output_tokens": max_output_tokens,
        "text": {"format": {"type": "json_schema", "name": schema_name,
                            "strict": True, "schema": response_schema}},
    }
    if tools:
        body.update(tools=tools, parallel_tool_calls=False)
    return cast(dict[str, Any], json.loads(canonical_bytes(body)))


@dataclass(frozen=True)
class ModelTurn:
    payload: dict[str, Any]
    response_schema: dict[str, Any]
    replayed: bool = False
    elapsed_seconds: float | None = None
    dispatched_at: str | None = None
    received_at: str | None = None

    @property
    def timing(self) -> dict[str, str | float | None]:
        return {"elapsed_seconds": self.elapsed_seconds, "dispatched_at": self.dispatched_at,
                "received_at": self.received_at}

    @property
    def status(self) -> str:
        return str(self.payload.get("status", "unknown"))

    @property
    def output(self) -> list[dict[str, Any]]:
        return list(self.payload.get("output", []))

    @property
    def usage(self) -> dict[str, Any]:
        return dict(self.payload.get("usage", {}))

    @property
    def function_calls(self) -> list[dict[str, Any]]:
        return [item for item in self.output if item.get("type") == "function_call"]

    @property
    def text(self) -> str:
        return "".join(
            block["text"] for item in self.output if item.get("type") == "message"
            for block in item.get("content", [])
            if block.get("type") == "output_text" and isinstance(block.get("text"), str)
        )

    def json_object(self) -> dict[str, Any]:
        """Validate completed retained text without another model invocation."""
        _check_completed(self)
        if self.function_calls:
            raise ResearchResponseError("Turn requests an action, not terminal text", self)
        try:
            value = json.loads(self.text)
        except (ValueError, TypeError) as exc:
            raise ResearchResponseError("Completed turn does not contain valid JSON", self) from exc
        if not isinstance(value, dict):
            raise ResearchResponseError("Structured turn must be a JSON object", self)
        if list(Draft202012Validator(self.response_schema).iter_errors(value)):
            raise ResearchResponseError("Completed turn does not match its frozen JSON schema", self)
        return value


class ResearchResponseError(ResearchRuntimeError):
    def __init__(self, message: str, turn: ModelTurn | None = None) -> None:
        super().__init__(message)
        self.turn = turn


def _check_completed(turn: ModelTurn) -> None:
    if turn.status != "completed" or turn.payload.get("error") is not None:
        raise ResearchResponseError(f"Turn is not a completed verdict: {turn.status}", turn)
    output = turn.payload.get("output")
    if not isinstance(output, list) or not output or not all(isinstance(item, dict) for item in output):
        raise ResearchResponseError("Turn has no complete output items", turn)
    for item in output:
        if item.get("status") in {"incomplete", "in_progress", "failed"}:
            raise ResearchResponseError("Turn contains an unfinished output item", turn)
        if item.get("type") == "message":
            for block in item.get("content", []):
                if block.get("type") == "refusal":
                    raise ResearchResponseError("Model refused the request", turn)
    if not turn.text and not turn.function_calls:
        raise ResearchResponseError("Turn has neither terminal text nor function calls", turn)
