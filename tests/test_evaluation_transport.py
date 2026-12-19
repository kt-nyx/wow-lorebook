"""Review execution reuses native guards without changing generation callers."""

from pathlib import Path
from typing import cast

import pytest
from test_codex_json_client import SCHEMA, Client
from test_codex_research_client import Runner, _client

from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.ai.config import AISettings
from pipeline.ai.json_client import CodexJSONSession
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import ResearchRuntimeError, RunState, atomic_json, run_lock


def _complete(session: CodexJSONSession, operation: str = "first") -> dict:
    return session.complete(
        settings=AISettings(request_timeout_seconds=session.client.timeout_seconds),
        system_prompt="Use this text only", user_prompt="Fictional evidence",
        response_json_schema=SCHEMA, operation_id=operation,
    )


@pytest.mark.parametrize("supplied", [False, True])
def test_session_forwards_only_explicit_runtime_state(tmp_path: Path, supplied: bool) -> None:
    client = Client()
    state = RunState(tmp_path, {"review": True}, {"json": 1}) if supplied else None
    session = CodexJSONSession(cast(CodexResearchClient, client), run_id="one",
                               run_dir=tmp_path, runtime_state=state)
    assert _complete(session) == {"ok": True}
    assert client.calls[0]["role"] == "json"
    if supplied:
        assert client.calls[0]["state"] is state
    else:
        assert "state" not in client.calls[0]


def test_session_rejects_runtime_state_from_another_run(tmp_path: Path) -> None:
    client = Client()
    state = RunState(tmp_path / "other", {"review": True}, {"json": 1})
    with pytest.raises(ResearchRuntimeError, match="different run directory"):
        CodexJSONSession(cast(CodexResearchClient, client), run_id="one", run_dir=tmp_path,
                         runtime_state=state)
    assert not client.calls and not (tmp_path / "json-session-state.json").exists()


def test_session_native_deadline_clamp_and_expired_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, ledger, runner = _client(
        tmp_path, monkeypatch, Runner(action={"name": "submit_json", "arguments": {"ok": True}}))
    run = tmp_path / "run"
    state = RunState(run, {"review": True}, {"json": 1}, deadline_seconds=30)
    session = CodexJSONSession(client, run_id="one", run_dir=run, runtime_state=state)
    assert _complete(session) == {"ok": True}
    assert 0 < runner.dispatches[0]["timeout"] <= 30 < client.timeout_seconds
    assert state.data["counters"] == {"json": 1}
    before = ledger.summary()
    state.data["deadline"] = 0
    atomic_json(state.path, state.data)
    assert _complete(session) == {"ok": True}
    assert len(runner.dispatches) == 1 and ledger.summary() == before
    assert state.data["counters"] == {"json": 1}
    with pytest.raises(ResearchRuntimeError, match="Original research deadline reached"):
        _complete(session, "second")
    assert len(runner.dispatches) == 1


@pytest.mark.parametrize("limits", [{"json": 0}, {"reader": 1}])
def test_session_native_allowance_blocks_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limits: dict[str, int],
) -> None:
    client, _, runner = _client(tmp_path, monkeypatch)
    run = tmp_path / "run"
    state = RunState(run, {"review": True}, limits)
    session = CodexJSONSession(client, run_id="one", run_dir=run, runtime_state=state)
    with pytest.raises(ResearchRuntimeError, match="allowance.*json"):
        _complete(session)
    assert not runner.dispatches


def test_existing_only_ledger_refuses_missing_file_and_default_still_creates(tmp_path: Path) -> None:
    path = tmp_path / "campaign.json"
    with pytest.raises(ResearchRuntimeError, match="ledger is missing"):
        CodexCampaignLedger(path, "campaign", require_existing=True)
    assert not path.exists()
    created = CodexCampaignLedger(path, "campaign")
    assert created.summary()["charged_or_reserved_calls"] == 0


def test_existing_only_ledger_preserves_exact_identity_limits_and_usage(tmp_path: Path) -> None:
    path = tmp_path / "campaign.json"
    ledger = CodexCampaignLedger(path, "campaign", max_calls=2, max_tokens=100)
    ledger.attach_run("one", max_calls=2, max_tokens=100)
    ledger.reserve("one", "first", "fingerprint", "json", input_tokens=10,
                   output_tokens=20, metadata={})
    before = path.read_bytes()
    reopened = CodexCampaignLedger(path, "campaign", max_calls=2, max_tokens=100,
                                   require_existing=True)
    assert path.read_bytes() == before
    assert reopened.summary() == ledger.summary()
    for identity, calls, tokens in (("other", 2, 100), ("campaign", 3, 100), ("campaign", 2, 101)):
        with pytest.raises(ResearchRuntimeError, match="identity or fixed guards changed"):
            CodexCampaignLedger(path, identity, max_calls=calls, max_tokens=tokens,
                                require_existing=True)
        assert path.read_bytes() == before


def test_existing_only_missing_check_uses_existing_ledger_lock(tmp_path: Path) -> None:
    path = tmp_path / "campaign.json"
    with run_lock(path.with_name(path.name + ".lock")):
        with pytest.raises(ResearchRuntimeError, match="already owned"):
            CodexCampaignLedger(path, "campaign", require_existing=True)
    assert not path.exists()
