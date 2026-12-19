"""Draft calls use the shared Codex backend and never retry uncertain execution."""

from types import SimpleNamespace

import pytest

from pipeline.generate.draft import llm
from pipeline.generate.draft.trace import DraftTraceContext
from pipeline.research.runtime import OutcomeUnknown


def _settings() -> SimpleNamespace:
    return SimpleNamespace(provider_ready=True, model="gpt-6.2-sol", reasoning_effort="medium")


def test_draft_preserves_schema_profile_and_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    schema = {"type": "object", "properties": {"text": {"type": "string"}},
              "required": ["text"], "additionalProperties": False}

    def complete(settings, **kwargs):
        calls.append((settings, kwargs))
        return {"text": "The school endures."}

    monkeypatch.setattr(llm, "json_completion", complete)
    trace = DraftTraceContext("instance-school", "staged")
    settings = _settings()
    result = llm.draft_json_completion(settings, system_prompt="Write a guide.", user_prompt="Source text.",
                                       response_json_schema=schema, response_schema_name="school", trace=trace)
    assert result == {"text": "The school endures."}
    assert len(calls) == 1 and calls[0][0] is settings
    assert calls[0][1]["response_json_schema"] is schema
    assert calls[0][1]["reasoning_effort"] == "medium"
    assert "verbosity" not in calls[0][1]
    assert trace.llm_call_count == 1 and trace._rows[0]["model"] == "gpt-6.2-sol"


def test_unknown_codex_outcome_is_not_a_content_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = []
    monkeypatch.setattr(llm, "load_ai_settings", _settings)

    def uncertain(*args, **kwargs):
        attempts.append(kwargs)
        raise OutcomeUnknown("The native execution outcome is unknown")

    monkeypatch.setattr(llm, "json_completion", uncertain)
    with pytest.raises(OutcomeUnknown):
        llm.llm_json_with_retry(required_keys=("text",), response_json_schema={"type": "object"},
                                system_prompt="Write.", user_prompt="Sources.", max_attempts=3)
    assert len(attempts) == 1


def test_known_invalid_content_still_uses_bounded_correction(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = []
    monkeypatch.setattr(llm, "load_ai_settings", _settings)

    def complete(*args, **kwargs):
        attempts.append(kwargs)
        return {} if len(attempts) == 1 else {"text": "The school endures."}

    monkeypatch.setattr(llm, "json_completion", complete)
    result = llm.llm_json_with_retry(required_keys=("text",), response_json_schema={"type": "object"},
                                     system_prompt="Write.", user_prompt="Sources.", max_attempts=2)
    assert result == {"text": "The school endures."} and len(attempts) == 2
