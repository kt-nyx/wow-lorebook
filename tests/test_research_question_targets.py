"""Retained host questions keep their target namespace, never source authority."""

import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest
from test_research_stage import _client, _sources

from pipeline.research.models import Question, validate_reference_keys
from pipeline.research.stage import (
    ResearchConfiguration,
    _host_question_target_keys,
    _offered,
    _prepare,
)


def question(target="retained-outside-owner"):
    return dict(key="retained-question", question="Which original establishes the remaining condition?",
        affected_keys=[target], material=True, next_discriminating_source_or_null="An original account",
        status="open", evidence_ids=[], resolution_or_null=None)


@pytest.mark.parametrize("collection", ["prior_source_questions", "context_source_questions", "source_questions",
    "questions", "source_gaps", "open_questions"])
def test_only_valid_host_question_collections_add_reference_targets(collection):
    packet = {collection: [question()], "prior_question_targets": [{"key": "compatible-old-explicit-target"}]}
    before = deepcopy(packet)
    evidence, documents, refs = _offered(packet)
    assert _host_question_target_keys(packet) == {"retained-outside-owner"}
    assert "compatible-old-explicit-target" in refs
    assert not evidence and not documents and packet == before
    validate_reference_keys(Question.model_validate(question()), refs | _host_question_target_keys(packet))
    with pytest.raises(ValueError, match="invented-target"):
        validate_reference_keys(Question.model_validate(question("invented-target")), refs | _host_question_target_keys(packet))


def test_nested_host_brief_and_retained_story_wrappers_keep_exact_targets():
    packet = {"checked_basis": {"research": {"brief": {"open_questions": [question("brief-target")]}}},
        "retained_story_decisions": {"source_gaps": [question("retained-story-target")]},
        "entries": {"story_decisions": {"source_gaps": [question("entry-story-target")]}}}
    assert _host_question_target_keys(packet) == {"brief-target", "retained-story-target", "entry-story-target"}


@pytest.mark.parametrize("container", ["source_records", "orientation", "provider", "provider_proof",
    "source_discovery_leads", "raw_native_history", "history", "prior_history", "tool_result", "terminal_payload"])
def test_source_provider_history_and_terminal_containers_cannot_grant_targets(container):
    packet = {container: {"questions": [question("untrusted-target")],
        "brief": {"open_questions": [question("also-untrusted")]}}}
    assert not _host_question_target_keys(packet)
    assert "untrusted-target" not in _offered(packet)[2]
    assert not _host_question_target_keys({"checked_basis": packet})


@pytest.mark.parametrize("mutation", ["extra", "missing", "wrong-type", "not-a-question"])
def test_unvalidated_similar_dictionaries_do_not_register_target_keys(mutation):
    value = question()
    if mutation == "extra":
        value["provider_claim"] = True
    elif mutation == "missing":
        del value["question"]
    elif mutation == "wrong-type":
        value["material"] = "true"
    else:
        value = {"affected_keys": ["retained-outside-owner"]}
    assert not _host_question_target_keys({"questions": [value]})


def test_actual_brewery_retained_targets_resolve_without_evidence_or_document_grants():
    saved = json.loads((Path(__file__).parent / "fixtures/brewery-retained-question-reference.v1.json").read_text(encoding="utf-8"))
    original = Question.model_validate(saved["prior_question"])
    returned = Question.model_validate(saved["changed_question"])
    packet = {"subject": {"id": "instance-stormstout-brewery"},
        "prior_source_questions": [original.model_dump(mode="json")]}
    evidence, documents, refs = _offered(packet)
    with pytest.raises(ValueError, match="Unknown affected_keys"):
        validate_reference_keys(returned, refs)
    targets = _host_question_target_keys(packet)
    validate_reference_keys(returned, refs | targets)
    assert targets - refs == {"ancestral-brewmaster", "auntie-stormstout", "chen-stormstout", "hoptallus", "ook-ook",
        "uncle-gao", "yan-zhu", "yeasty-brew-alemental"}
    assert not evidence and not documents
    # Reference reachability does not authorize the actual changed prior Question.
    assert returned != original and not set(original.evidence_ids).issubset(returned.evidence_ids)


def test_phase_registers_host_question_targets_on_initial_execution_and_saved_replay(tmp_path):
    payload = question()
    calls = []

    def provider(request):
        calls.append(request)
        return httpx.Response(200, json={"id": "question-turn", "status": "completed", "output": [
            {"type": "function_call", "name": "submit_question", "arguments": json.dumps(payload), "call_id": "question-call"}],
            "usage": {"input_tokens": 100, "output_tokens": 30}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "source"), tmp_path / "run", client, ledger, "question-catalogue",
        ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        packet = {"subject": {"id": "zone-grove"}, "prior_source_questions": [payload]}
        first = run.phase("zone-grove", "retained-question", "zone-grove-research", Question, "Retain the exact question.",
            packet, terminal="submit_question", max_turns=1, source_tools=False)
        assert first.payload == Question.model_validate(payload) and not first.offered
        replay = run.phase("zone-grove", "retained-question", "zone-grove-research", Question, "Retain the exact question.",
            packet, terminal="submit_question", max_turns=1, source_tools=False)
        assert replay.payload == first.payload and len(calls) == 1
    finally:
        run.sources.close()
