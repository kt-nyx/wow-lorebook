"""Actual stage binding shares one Codex session and existing request limits."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from test_codex_json_client import SCHEMA, Client

from pipeline.ai.config import AISettings
from pipeline.ai.json_client import active_json_session, json_completion
from pipeline.ai.run_session import codex_run_session, with_codex_run
from pipeline.common.io import read_json
from pipeline.common.request_capture import RequestLimitReached, capture_requests, request_stage
from pipeline.common.run_context import RunContext


def test_worker_calls_share_session_and_obey_capture_limit(tmp_path, monkeypatch):
    from pipeline.ai import codex_research_client, config

    settings = AISettings()
    client = Client()
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setattr(config, "load_ai_settings", lambda: settings)
    monkeypatch.setattr(config, "_codex_ready", lambda path: True)
    monkeypatch.setattr(codex_research_client, "CodexResearchClient", lambda *a, **k: client)
    context = RunContext("ordinary", tmp_path / "runs" / "ordinary")

    @with_codex_run
    def stage(context):
        with codex_run_session(context) as inner:
            assert inner is active_json_session()
            with ThreadPoolExecutor(max_workers=1) as workers:
                return workers.submit(
                    lambda: json_completion(
                        settings,
                        system_prompt="Check",
                        user_prompt="Evidence",
                        response_json_schema=SCHEMA,
                    )
                ).result()

    folder = context.reports_dir / "requests"
    with capture_requests(folder, source_limit=0, model_limit=1) as capture, request_stage("draft"):
        assert stage(context) == {"ok": True}
        with pytest.raises(RequestLimitReached):
            stage(context)
        assert capture.attempts["model"] == 1 and capture.denied["model"] == 1
        assert capture.model_tokens["input"] == 12 and capture.model_tokens["output"] == 3
        assert capture.stage_model_tokens["draft"]["responses_reporting_usage"] == 1
    assert len(client.calls) == 1
    report = read_json(folder / "requests.json")
    assert report["codex_operations"][0]["usage_known"] is True
    assert report["codex_operations"][0]["backend"] == "codex_subscription"
    assert report["actual_credit_charge"] is None
    assert active_json_session() is None


def test_disabled_offline_stage_never_constructs_client(tmp_path, monkeypatch):
    from pipeline.ai import codex_research_client, config

    monkeypatch.setattr(config, "load_ai_settings", lambda: AISettings(enabled=False))

    def forbidden(*args, **kwargs):
        raise AssertionError("Offline stage tried to construct native Codex")

    monkeypatch.setattr(codex_research_client, "CodexResearchClient", forbidden)
    context = RunContext("offline", tmp_path / "offline")
    with codex_run_session(context) as session:
        assert session is None
    assert not context.root_dir.exists()


def test_enabled_but_unavailable_codex_does_not_block_no_llm_stage(tmp_path, monkeypatch):
    from pipeline.ai import codex_research_client, config

    monkeypatch.setattr(config, "load_ai_settings", lambda: AISettings(enabled=True))
    monkeypatch.setattr(config, "_codex_ready", lambda path: False)
    monkeypatch.setattr(codex_research_client, "CodexResearchClient",
                        lambda *a, **k: pytest.fail("Offline stage constructed native Codex"))

    @with_codex_run
    def no_llm_stage(context):
        assert active_json_session() is None
        return "deterministic output"

    context = RunContext("offline", tmp_path / "offline")
    assert no_llm_stage(context) == "deterministic output"
    assert not context.root_dir.exists()
