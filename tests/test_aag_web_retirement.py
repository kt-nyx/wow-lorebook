"""Retired producers fail before model dispatch; archive/offline work survives."""

from types import SimpleNamespace

import pytest

from pipeline.research.runtime import ResearchRuntimeError


@pytest.mark.parametrize("terminal", ["submit_guide_caption", "submit_guide_draft", "submit_caption_observations",
    "submit_place_research", "submit_aag_descriptive_notes"])
def test_native_dispatch_refuses_old_aag_even_through_a_stale_caller(tmp_path, terminal):
    from pipeline.ai.codex_research_client import CodexResearchClient

    # The retirement check must run before needing metadata, a lock or a ledger.
    client = object.__new__(CodexResearchClient)
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        client.perform_model_turn({"tools": [{"name": terminal}]}, operation_id="old",
            run_id="old", run_dir=tmp_path / "untouched", role="writer")
    assert not (tmp_path / "untouched").exists()


def test_legacy_whole_zone_generation_refuses_before_authentication(monkeypatch):
    from pipeline.generate.draft import llm

    monkeypatch.setattr(llm, "load_ai_settings", lambda: pytest.fail("Retired generation reached authentication"))
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        llm.llm_json_with_retry(required_keys=("at_a_glance",), response_json_schema={},
            system_prompt="old", user_prompt="old")


def test_legacy_whole_instance_generation_refuses_before_authentication(monkeypatch):
    from pipeline.generate.draft import llm

    monkeypatch.setattr(llm, "load_ai_settings", lambda: pytest.fail("Retired generation reached authentication"))
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        llm.llm_json_with_retry(required_keys=("identity_header",), response_json_schema={},
            response_schema_name="instance_draft_body", system_prompt="old", user_prompt="old")


def test_live_fragment_synthesizer_is_retired_but_offline_fixture_remains(monkeypatch):
    from pipeline.generate.draft import prose_synthesis

    monkeypatch.delenv("WOW_LORE_WIKI_FIRST_NO_LLM", raising=False)
    monkeypatch.setattr(prose_synthesis, "load_ai_settings", lambda: SimpleNamespace(provider_ready=True))
    items = [{"source_id": "archive", "snippet": "An old stone hall stands above the river."}]
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        prose_synthesis.synthesize_at_a_glance(items)
    monkeypatch.setenv("WOW_LORE_WIKI_FIRST_NO_LLM", "1")
    text, sources = prose_synthesis.synthesize_at_a_glance(items)
    assert text and sources == ["archive"]


def test_legacy_driver_refuses_guide_before_setting_up_generation(tmp_path, monkeypatch):
    import json

    from pipeline.generate.draft import prose_synthesis
    from pipeline.generate.draft_writer import run_draft_writer

    monkeypatch.setattr(prose_synthesis, "llm_synthesis_active", lambda: True)
    fact = tmp_path / "zone.json"
    fact.write_text(json.dumps({"entity_type": "zone"}), encoding="utf-8")
    with pytest.raises(ResearchRuntimeError, match="generation is retired"):
        run_draft_writer(SimpleNamespace(), [fact])
