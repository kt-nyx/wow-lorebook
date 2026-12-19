"""Ordinary AI callers share the qualified runner and one explicit run allowance."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import pytest

from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.ai.config import AISettings
from pipeline.ai.json_client import CodexJSONSession, bind_json_session, json_completion
from pipeline.ai.turns import ModelTurn, ResearchResponseError
from pipeline.research.runtime import OutcomeUnknown, ResearchRuntimeError, atomic_json

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}},
          "required": ["ok"], "additionalProperties": False}


class Client:
    model = "gpt-6.2-sol"
    reasoning_effort = "medium"
    service_tier = "codex_subscription"
    max_output_tokens = 1000
    timeout_seconds = 600

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.arguments: dict[str, Any] = {"ok": True}
        self.failure: Exception | None = None
        self.action = "submit_json"
        self.active = self.max_active = 0

    def execution_record(self) -> dict[str, Any]:
        return {"backend": "codex_subscription", "model": self.model}

    def perform_model_turn(self, body: dict[str, Any], **kwargs: Any) -> ModelTurn:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            self.calls.append({"body": body, **kwargs})
            if self.failure:
                raise self.failure
            time.sleep(0.005)
            receipt = kwargs["run_dir"] / "model-operations" / kwargs["operation_id"] / "codex-response-receipt.json"
            replayed = receipt.is_file()
            atomic_json(receipt, {"fake": True})
            return ModelTurn({"status": "completed", "usage": {"input_tokens": 12, "output_tokens": 3},
                              "output": [{"type": "function_call", "name": self.action,
                                          "arguments": json.dumps(self.arguments)}]}, {}, replayed=replayed)
        finally:
            self.active -= 1


def _session(tmp_path: Path, client: Client | None = None, **kwargs: Any) -> tuple[CodexJSONSession, Client]:
    selected = client or Client()
    return CodexJSONSession(cast(CodexResearchClient, selected), run_id="one", run_dir=tmp_path, **kwargs), selected


def _complete(session: CodexJSONSession, **kwargs: Any) -> dict[str, Any]:
    return session.complete(settings=AISettings(), system_prompt="Original instructions", user_prompt="Evidence",
                            response_json_schema=SCHEMA, **kwargs)


def test_completion_requires_explicit_session_and_forces_only_json_submission(tmp_path: Path) -> None:
    with pytest.raises(ResearchRuntimeError, match="explicitly bound"):
        json_completion(AISettings(), system_prompt="Write", user_prompt="Evidence")
    session, client = _session(tmp_path)
    with bind_json_session(session):
        assert json_completion(AISettings(), system_prompt="Write", user_prompt="Evidence",
                               response_json_schema=SCHEMA) == {"ok": True}
    body = client.calls[0]["body"]
    assert body["tool_choice"] == {"type": "function", "name": "submit_json"}
    assert [tool["name"] for tool in body["tools"]] == ["submit_json"]
    assert body["tools"][0]["parameters"] == SCHEMA
    assert client.calls[0]["role"] == "json"


def test_no_schema_uses_json_string_envelope_and_keeps_local_object_validation(tmp_path: Path) -> None:
    session, client = _session(tmp_path)
    client.arguments = {"json_text": '{"varying": ["魔法", 2]}'}
    result = session.complete(settings=AISettings(), system_prompt="Return a varying object", user_prompt="Evidence")
    assert result == {"varying": ["魔法", 2]}
    client.arguments = {"json_text": "[]"}
    with pytest.raises(ResearchResponseError, match="requested JSON object"):
        session.complete(settings=AISettings(), system_prompt="Return object", user_prompt="Evidence")


def test_profile_mismatches_and_unsupported_options_fail_before_dispatch(tmp_path: Path) -> None:
    session, client = _session(tmp_path)
    for kwargs in ({"model": "other"}, {"reasoning_effort": "high"}, {"timeout_seconds": 0},
                   {"timeout_seconds": 900}, {"verbosity": "low"}, {"previous_response_id": "remote"}):
        with pytest.raises(ValueError):
            _complete(session, **kwargs)
    assert not client.calls and not (tmp_path / "json-session-state.json").exists()


def test_callbacks_distinguish_new_invocations_from_explicit_receipt_replay(tmp_path: Path) -> None:
    admitted: list[str] = []
    reported: list[tuple[str, bool]] = []
    session, client = _session(tmp_path, before_dispatch=admitted.append,
                               on_turn=lambda operation, turn: reported.append((operation, turn.replayed)))
    assert _complete(session, operation_id="fixed") == _complete(session, operation_id="fixed")
    assert admitted == ["fixed"] and reported == [("fixed", False), ("fixed", True)]
    client.failure = OutcomeUnknown("No acknowledgement")
    with pytest.raises(OutcomeUnknown):
        _complete(session, operation_id="unknown")
    assert len(client.calls) == 3  # The failed invocation is never automatically repeated.


def test_completed_invalid_payload_is_reported_without_an_automatic_retry(tmp_path: Path) -> None:
    reported = []
    session, client = _session(tmp_path, on_turn=lambda operation, turn: reported.append(turn.usage))
    client.arguments = {"ok": "wrong type"}
    with pytest.raises(ResearchResponseError):
        _complete(session)
    assert reported == [{"input_tokens": 12, "output_tokens": 3}] and len(client.calls) == 1


def test_sequence_survives_session_recreation_and_profile_change_is_rejected(tmp_path: Path) -> None:
    session, client = _session(tmp_path)
    _complete(session)
    recreated, _ = _session(tmp_path, client)
    _complete(recreated)
    assert [call["operation_id"] for call in client.calls] == ["json-000001", "json-000002"]
    other = Client()
    other.model = "different-model"
    changed, _ = _session(tmp_path, other)
    with pytest.raises(ResearchRuntimeError, match="identity/settings"):
        changed.complete(settings=AISettings(model="different-model"), system_prompt="", user_prompt="",
                         operation_id="explicit")


def test_binding_reaches_worker_threads_serializes_calls_and_rejects_another_session(tmp_path: Path) -> None:
    session, client = _session(tmp_path)
    other, _ = _session(tmp_path / "other")
    with bind_json_session(session), bind_json_session(session):
        with pytest.raises(ResearchRuntimeError, match="different"):
            with bind_json_session(other):
                pass
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda index: json_completion(
                AISettings(), system_prompt="Write", user_prompt=str(index), response_json_schema=SCHEMA), range(4)))
    assert results == [{"ok": True}] * 4 and client.max_active == 1
    assert len({call["operation_id"] for call in client.calls}) == 4
    with pytest.raises(ResearchRuntimeError, match="explicitly bound"):
        json_completion(AISettings(), system_prompt="", user_prompt="")
