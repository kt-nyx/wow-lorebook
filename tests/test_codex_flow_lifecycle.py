"""Whole-flow terminal accounting, without native inference or live ledgers."""

from __future__ import annotations

from importlib import import_module

import pytest
from test_codex_json_client import Client

from pipeline.ai.config import AISettings
from pipeline.ai.run_session import campaign_ledger, close_existing_codex_run, codex_run_session
from pipeline.common.io import read_json, write_json
from pipeline.common.run_context import RunContext
from pipeline.research.runtime import OutcomeUnknown, ResearchRuntimeError


@pytest.fixture
def ordinary_flow(tmp_path, monkeypatch):
    """Replace source/model stages, retaining the real flow and campaign ledger."""
    flow = import_module("pipeline.orchestrator.flow")
    from pipeline.ai import codex_research_client, config

    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("LOREBOOK_CODEX_CAMPAIGN_ID", "lifecycle")
    monkeypatch.setenv("LOREBOOK_CODEX_MAX_CALLS", "8")
    monkeypatch.setenv("LOREBOOK_CODEX_MAX_TOKENS", "1000")
    monkeypatch.setenv("LOREBOOK_CODEX_RUN_MAX_CALLS", "4")
    monkeypatch.setenv("LOREBOOK_CODEX_RUN_MAX_TOKENS", "500")
    monkeypatch.setattr(config, "load_ai_settings", lambda: AISettings())
    monkeypatch.setattr(config, "_codex_ready", lambda _path: True)
    client = Client()
    monkeypatch.setattr(codex_research_client, "CodexResearchClient", lambda *a, **k: client)
    monkeypatch.setattr(flow, "_run_stage_with_retry", lambda _name, function, **_kwargs: function())
    state = {"passed": True, "failure": None, "unknown": False, "stages": []}

    def model_stage(context, name):
        with codex_run_session(context):
            ledger = campaign_ledger()
            assert ledger.summary()["runs"][context.run_id]["status"] == "active"
            state["stages"].append(name)
            ledger.reserve(context.run_id, name, name, "json", input_tokens=10,
                           output_tokens=10, metadata={"fixture": True})
            ledger.mark_dispatched(context.run_id, name)
            if state["unknown"]:
                ledger.stop(context.run_id, name, "fixture interruption", unknown=True)
                raise OutcomeUnknown("fixture interruption")
            ledger.settle(context.run_id, name, input_tokens=10, output_tokens=3, cached_tokens=0)
            if state["failure"] == name:
                raise RuntimeError("fixture stage failure")

    def discovery(context, _manifest):
        model_stage(context, "discovery")
        return {}

    def draft(context, _packs, **_kwargs):
        model_stage(context, "draft")
        return []

    def outline(context, **_kwargs):
        model_stage(context, "outline")
        write_json(context.reports_dir / "outline_report.json", {"complete": state["passed"]})
        return []

    monkeypatch.setattr(flow, "run_ingest_stage", lambda context: {
        "source_manifest_path": context.data_dir / "source_manifest.json",
        "snapshots_path": context.data_dir / "snapshots.json",
    })
    monkeypatch.setattr(flow, "run_discovery_stage", discovery)
    monkeypatch.setattr(flow, "run_coalesce_stage", lambda *a, **k: [])
    for name in ("run_traverse_seed_stage", "run_traverse_quests_stage", "run_discovery_enrich_stage",
                 "run_glossary_terms_stage"):
        monkeypatch.setattr(flow, name, lambda *a, **k: {})
    monkeypatch.setattr(flow, "run_draft_stage", draft)
    monkeypatch.setattr(flow, "run_outline_stage", outline)
    monkeypatch.setattr(flow, "bundle_outline_preview", lambda context, _drafts: context.root_dir / "bundle")
    monkeypatch.setattr(flow, "run_linker_stage", lambda context, *a, **k: context.reports_dir / "links.json")
    monkeypatch.setattr(flow, "run_validate_stage", lambda context, *a, **k: {
        "passed": state["passed"],
        "validation_report_path": context.reports_dir / "validation.json",
        "fact_check_report_path": context.reports_dir / "facts.json",
        "fact_check_summary_path": context.reports_dir / "facts.md",
    })
    monkeypatch.setattr(flow, "run_addon_bundle_stage", lambda context: context.root_dir / "bundle")
    return flow, state, client


@pytest.mark.parametrize("outline", [False, True])
@pytest.mark.parametrize("passed", [False, True])
def test_only_whole_flow_closes_actual_run_and_allows_later_amendment(ordinary_flow, passed, outline):
    flow, state, client = ordinary_flow
    state["passed"] = passed
    result = flow.run_pipeline_flow.fn(run_id="ordinary-complete", outline_preview=outline)
    ledger = campaign_ledger()
    recorded = ledger.summary()
    assert state["stages"] == ["discovery", "outline" if outline else "draft"]
    assert recorded["runs"]["ordinary-complete"]["status"] == ("complete" if passed else "incomplete")
    assert recorded["charged_or_reserved_calls"] == 2
    assert recorded["reported_or_reserved_tokens"] == 26
    assert result["validate"]["passed"] == passed
    assert client.calls == []
    before_operations = recorded["operations"]
    ledger.increase_campaign_limits(max_calls=9, max_tokens=1000,
                                    authorization_reason="Fictional owner-approved amendment")
    amended = ledger.summary()
    assert amended["operations"] == before_operations
    assert amended["charged_or_reserved_calls"] == 2


@pytest.mark.parametrize("unknown", [False, True])
def test_flow_exception_keeps_active_state_and_unknown_reservation(ordinary_flow, unknown):
    flow, state, client = ordinary_flow
    state.update(failure="discovery", unknown=unknown)
    with pytest.raises(OutcomeUnknown if unknown else RuntimeError, match="fixture"):
        flow.run_pipeline_flow.fn(run_id="ordinary-interrupted")
    ledger = campaign_ledger()
    recorded = ledger.summary()
    assert recorded["runs"]["ordinary-interrupted"]["status"] == "active"
    assert recorded["charged_or_reserved_calls"] == 1
    assert recorded["reported_or_reserved_tokens"] == (20 if unknown else 13)
    assert recorded["operations"][0]["status"] == ("outcome_unknown" if unknown else "completed")
    with pytest.raises(ResearchRuntimeError, match="active runs, blocked state or uncertain"):
        ledger.increase_campaign_limits(max_calls=9, max_tokens=1000, authorization_reason="Fixture")
    assert client.calls == []


def test_direct_stage_sessions_remain_open_until_explicit_flow_terminal(ordinary_flow, tmp_path, monkeypatch):
    _flow, _state, client = ordinary_flow
    context = RunContext("ordinary-stages", tmp_path / "runs" / "ordinary-stages")
    with codex_run_session(context):
        pass
    with codex_run_session(context):
        pass
    ledger = campaign_ledger()
    assert ledger.summary()["runs"][context.run_id]["status"] == "active"
    before = read_json(ledger.path)
    # A terminal close must respect recorded limits, not impose current env defaults.
    monkeypatch.setenv("LOREBOOK_CODEX_MAX_CALLS", "900")
    monkeypatch.setenv("LOREBOOK_CODEX_MAX_TOKENS", "9000000")
    assert close_existing_codex_run(context, complete=True)
    after = read_json(ledger.path)
    assert after["runs"][context.run_id]["status"] == "complete"
    assert after["operations"] == before["operations"]
    assert (after["max_calls"], after["max_tokens"]) == (8, 1000)
    assert client.calls == []


def test_terminal_close_never_creates_campaign_or_attaches_unseen_run(tmp_path, monkeypatch):
    monkeypatch.setenv("WOW_LORE_ARTIFACTS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("LOREBOOK_CODEX_CAMPAIGN_ID", "no-model")
    context = RunContext("offline", tmp_path / "runs" / "offline")
    assert close_existing_codex_run(context, complete=True) is False
    assert not (tmp_path / "codex").exists()
    ledger = campaign_ledger()
    before = ledger.path.read_bytes()
    assert close_existing_codex_run(context, complete=True) is False
    assert ledger.path.read_bytes() == before


def test_terminal_close_refuses_unsettled_operation_without_changing_ledger(ordinary_flow, tmp_path):
    _flow, _state, _client = ordinary_flow
    context = RunContext("guarded", tmp_path / "runs" / "guarded")
    with codex_run_session(context):
        pass
    ledger = campaign_ledger()
    ledger.reserve(context.run_id, "unsettled", "fingerprint", "json", input_tokens=10,
                   output_tokens=10, metadata={})
    ledger.mark_dispatched(context.run_id, "unsettled")
    before = ledger.path.read_bytes()
    with pytest.raises(OutcomeUnknown, match="uncertain"):
        close_existing_codex_run(context, complete=True)
    assert ledger.path.read_bytes() == before


def test_terminal_close_preserves_other_run_unknown_history(ordinary_flow, tmp_path):
    _flow, _state, _client = ordinary_flow
    context = RunContext("current", tmp_path / "runs" / "current")
    with codex_run_session(context):
        pass
    ledger = campaign_ledger()
    ledger.attach_run("older", max_calls=4, max_tokens=500)
    ledger.reserve("older", "unknown", "fingerprint", "json", input_tokens=20,
                   output_tokens=10, metadata={"historical_fixture": True})
    ledger.mark_dispatched("older", "unknown")
    ledger.stop("older", "unknown", "old uncertainty", unknown=True)
    before = read_json(ledger.path)
    assert close_existing_codex_run(context, complete=True)
    after = read_json(ledger.path)
    assert after["operations"] == before["operations"]
    assert after["blocked"] == before["blocked"]
    assert after["runs"]["older"] == before["runs"]["older"]
    assert ledger.summary()["reported_or_reserved_tokens"] == 30


def test_research_flow_does_not_close_ordinary_campaign(ordinary_flow, tmp_path, monkeypatch):
    flow, _state, _client = ordinary_flow
    sentinel = {"route": "research-guide-preview"}
    monkeypatch.setattr(flow, "run_research_stage", lambda *a, **k: sentinel)
    monkeypatch.setattr(flow, "close_existing_codex_run", lambda *a, **k: pytest.fail("Research route used old lifecycle"))
    assert flow.run_pipeline_flow.fn(research_source=tmp_path, run_id="research-codex-fixture") is sentinel
