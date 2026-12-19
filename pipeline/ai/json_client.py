"""Run ordinary JSON completions through the same qualified Codex transport.

A caller must bind one session whose campaign and run already exist. Binding is
shared deliberately across worker threads; a complete-call lock serializes their
native invocations. This module cannot create a campaign or reset an allowance.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.ai.config import AISettings
from pipeline.ai.turns import (
    ModelTurn,
    ResearchResponseError,
    _check_completed,
    build_response_body,
)
from pipeline.research.runtime import (
    ResearchRuntimeError,
    RunState,
    atomic_json,
    digest,
    run_lock,
    safe_id,
)

_EMPTY_SCHEMA = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
_JSON_TEXT_SCHEMA = {
    "type": "object", "properties": {"json_text": {"type": "string"}},
    "required": ["json_text"], "additionalProperties": False,
}
_BINDING_LOCK = threading.Lock()
_SESSION: CodexJSONSession | None = None
_BINDING_DEPTH = 0


class CodexJSONSession:
    """Share an explicitly attached run/client across ordinary completion callers.

    ``before_dispatch`` admits a new operation; it may still fail a transport
    guard before native dispatch. Original receipts determine actual dispatch.
    ``on_turn`` also receives replays and completed negative/invalid judgments;
    reporters must use ``turn.replayed`` to avoid counting usage twice.
    """

    def __init__(
        self, client: CodexResearchClient, *, run_id: str, run_dir: Path,
        before_dispatch: Callable[[str], None] | None = None,
        on_turn: Callable[[str, ModelTurn], None] | None = None,
        runtime_state: RunState | None = None,
    ) -> None:
        self.client, self.run_id, self.run_dir = client, safe_id(run_id), Path(run_dir)
        if (runtime_state is not None
                and runtime_state.path.resolve() != (self.run_dir / "runtime-state.json").resolve()):
            raise ResearchRuntimeError("JSON session runtime state belongs to a different run directory")
        self.runtime_state = runtime_state
        self.before_dispatch, self.on_turn = before_dispatch, on_turn
        self._call_lock = threading.Lock()
        self._state_path = self.run_dir / "json-session-state.json"
        self._profile = digest(client.execution_record())

    def _session_state(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "schema_version": "codex_json_session.v1", "run_id": self.run_id,
            "execution_digest": self._profile, "next_sequence": 1,
        }
        if self._state_path.exists():
            saved = json.loads(self._state_path.read_text(encoding="utf-8"))
            if any(saved.get(key) != state[key] for key in ("schema_version", "run_id", "execution_digest")):
                raise ResearchRuntimeError("JSON session identity/settings changed; use a fresh run")
            state = saved
        else:
            atomic_json(self._state_path, state)
        return state

    def _operation_id(self, state: dict[str, Any]) -> str:
        sequence = state["next_sequence"]
        if type(sequence) is not int or sequence < 1:
            raise ResearchRuntimeError("Invalid JSON session operation sequence")
        state["next_sequence"] = sequence + 1
        atomic_json(self._state_path, state)
        return f"json-{sequence:06d}"

    def complete(
        self, *, settings: AISettings, system_prompt: str, user_prompt: str,
        response_json_schema: dict[str, Any] | None = None,
        response_schema_name: str = "structured_output", model: str | None = None,
        reasoning_effort: str | None = None, timeout_seconds: int | None = None,
        operation_id: str | None = None, verbosity: str | None = None,
        previous_response_id: str | None = None,
    ) -> dict[str, Any]:
        if not settings.enabled or settings.provider != "codex_subscription":
            raise ResearchRuntimeError("Codex inference is disabled or its provider is unsupported")
        if verbosity is not None or previous_response_id is not None:
            raise ValueError("Codex JSON completion does not support verbosity or remote response IDs")
        if (settings.model if model is None else model) != self.client.model:
            raise ValueError("Requested model differs from the bound Codex profile")
        if (settings.reasoning_effort if reasoning_effort is None else reasoning_effort) != self.client.reasoning_effort:
            raise ValueError("Requested reasoning effort differs from the bound Codex profile")
        if (settings.request_timeout_seconds if timeout_seconds is None else timeout_seconds) != self.client.timeout_seconds:
            raise ValueError("Requested timeout differs from the bound Codex profile")
        schema = response_json_schema if response_json_schema is not None else _JSON_TEXT_SCHEMA
        instructions = system_prompt
        if response_json_schema is None:
            instructions += ("\nReturn the requested JSON object encoded as the json_text string in "
                             "submit_json. Preserve the requested object's fields inside that string.")
        tool = {"type": "function", "name": "submit_json", "strict": True,
                "description": "Submit the complete requested JSON object.", "parameters": schema}
        body = build_response_body(
            instructions=instructions, input_items=[{"role": "user", "content": user_prompt}],
            response_schema=_EMPTY_SCHEMA, schema_name=response_schema_name,
            tools=[tool], max_output_tokens=self.client.max_output_tokens,
            model=self.client.model, reasoning_effort=self.client.reasoning_effort,
            service_tier=self.client.service_tier,
        )
        body["tool_choice"] = {"type": "function", "name": "submit_json"}
        with self._call_lock, run_lock(self.run_dir / "json-session-ownership"):
            state = self._session_state()
            selected_id = safe_id(operation_id) if operation_id is not None else self._operation_id(state)
            receipt = self.run_dir / "model-operations" / selected_id / "codex-response-receipt.json"
            if self.before_dispatch is not None and not receipt.is_file():
                self.before_dispatch(selected_id)
            try:
                turn = cast(ModelTurn, self.client.perform_model_turn(
                    body, operation_id=selected_id, run_id=self.run_id,
                    run_dir=self.run_dir, role="json",
                    **({"state": self.runtime_state} if self.runtime_state is not None else {}),
                ))
            except Exception as exc:
                completed = getattr(exc, "turn", None)
                if completed is not None and self.on_turn is not None:
                    self.on_turn(selected_id, completed)
                raise
            if self.on_turn is not None:
                self.on_turn(selected_id, turn)
            _check_completed(turn)
            calls = turn.function_calls
            if len(calls) != 1 or calls[0].get("name") != "submit_json":
                raise ResearchResponseError("Codex JSON completion returned an unexpected action", turn)
            try:
                value = json.loads(calls[0]["arguments"])
                Draft202012Validator(schema).validate(value)
                if response_json_schema is None:
                    value = json.loads(value["json_text"])
                if not isinstance(value, dict):
                    raise ValueError("Expected a JSON object")
            except (ValueError, KeyError, TypeError, ValidationError) as exc:
                raise ResearchResponseError("Codex completion did not contain the requested JSON object", turn) from exc
            return value


@contextmanager
def bind_json_session(session: CodexJSONSession) -> Iterator[CodexJSONSession]:
    """Bind one explicit session for the caller and its worker threads."""
    global _SESSION, _BINDING_DEPTH
    with _BINDING_LOCK:
        if _SESSION is not None and _SESSION is not session:
            raise ResearchRuntimeError("A different Codex JSON session is already bound")
        _SESSION = session
        _BINDING_DEPTH += 1
    try:
        yield session
    finally:
        with _BINDING_LOCK:
            _BINDING_DEPTH -= 1
            if not _BINDING_DEPTH:
                _SESSION = None


def json_completion(settings: AISettings, **kwargs: Any) -> dict[str, Any]:
    """Complete JSON using the bound run; never construct an implicit allowance."""
    with _BINDING_LOCK:
        session = _SESSION
    if session is None:
        raise ResearchRuntimeError("JSON completion requires an explicitly bound Codex run/session")
    return session.complete(settings=settings, **kwargs)


def active_json_session() -> CodexJSONSession | None:
    """Return the deliberately shared binding, including from worker threads."""
    with _BINDING_LOCK:
        return _SESSION
