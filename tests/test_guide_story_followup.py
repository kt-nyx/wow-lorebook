"""A bounded story-source return can turn an unread offer into a mapped entry."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_guide_entries import basis_for
from test_guide_maps import observation, qualified_catalog
from test_guide_stories import payload_for, quest_library
from test_research_stage import _client

from pipeline.research.guide_entries import (
    EntryMapPayload,
    EntrySourcePayload,
    research_guide_entries,
)
from pipeline.research.guide_stories import StoryDecisionPayload, adjudicate_stories, observe_quests
from pipeline.research.models import Question
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import atomic_json
from pipeline.research.stage import ResearchConfiguration, _prepare
from pipeline.research.wire import expand_source_records


@pytest.mark.parametrize("mode", ["unread", "resolved", "no-turns", "basis-revisits-exhausted"])
def test_story_gap_has_one_bounded_source_return_before_principal_maps(tmp_path: Path, mode: str):
    library, _ = quest_library(tmp_path, [{"id": 101, "title": "A Local Call", "side": "Both", "previous": "None"}])
    directory = tmp_path / "input"
    directory.mkdir()
    primary = library.source_view.capture_digests[0]
    (directory / "capture-input.json").write_text(json.dumps({
        "schema_version": "capture_research_input.v1", "store_path": "../objects",
        "source_view_ref": library.source_view.digest,
        "bindings": {primary: {"project_page_id": "zone-grove", "entity_type": "zone", "source_role": "primary"}},
        "requested_pages": [{"entity_id": "zone-grove", "entity_type": "zone", "primary_capture_digest": primary}],
    }), encoding="utf-8")
    calls, decisions = [], []
    doc = giver_eid = None

    def question(*, resolved=False, proof=()):
        return dict(key="local-original-offer", question="What original appeal starts the local story?",
            affected_keys=["quest-101", "shared-main"], material=True,
            next_discriminating_source_or_null="Read the original offer's Description field.",
            status="resolved" if resolved else "open", evidence_ids=[giver_eid, *proof],
            resolution_or_null="The delivered original introduces the wardens' initial appeal." if resolved else None)

    def provider(request):
        body = json.loads(request.content)
        terminal = body["tools"][-1]["name"]
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        calls.append(terminal)
        action = terminal
        if terminal == "submit_entry_sources":
            if "provisional_story_decisions" not in packet:
                value = dict(coverage_evidence_ids=[giver_eid], questions=[], research_notes=[])
            elif "output" not in body["input"][-1]:
                assert packet["prior_source_questions"][0] == question()
                assert "coordinate" in body["instructions"].casefold()
                assert not any(row.get("field_name") == "description"
                               for row in expand_source_records(packet["source_records"]))
                action, value = "read_source", dict(document_id=doc, selection=None, start=0, max_chars=6000)
            else:
                received = json.loads(body["input"][-1]["output"])
                assert "units" in received, received
                originals = expand_source_records(received["units"])
                proof = [row["evidence_id"] for row in originals]
                extra = {**question(proof=proof), "key": "local-prerequisite", "question": "Does this offer have a mandatory predecessor?"}
                value = dict(coverage_evidence_ids=proof, questions=[question(resolved=True, proof=proof), extra], research_notes=[])
        elif terminal == "submit_story_decisions":
            originals = expand_source_records(packet["source_records"])
            quests = observe_quests(run.library, {row["evidence_id"] for row in originals})
            proof = quests[0].field_evidence.get("description", [])
            if proof:
                value = payload_for(quests)
                if decisions:
                    prior = packet["prior_source_questions"][0]
                    proof = list(dict.fromkeys([eid for eid in prior["evidence_ids"] if eid != giver_eid] + proof))
                value["source_gaps"] = [question(resolved=True, proof=proof)]
                if decisions:
                    extra = next(question for question in packet["context_source_questions"] if question["key"] == "local-prerequisite")
                    value["source_gaps"].append({**extra, "status": "resolved", "resolution_or_null": "The original previous field explicitly says None."})
                    assert set(prior["evidence_ids"]) <= set(value["source_gaps"][0]["evidence_ids"])
                    projection = packet["quest_field_projection"]
                    assert projection["artifact_path"].endswith("-followup.json")
                    saved = json.loads((run.directory / projection["artifact_path"]).read_text(encoding="utf-8"))
                    assert saved["additional_evidence_ids"] and saved["original_evidence_ids"]
                    assert packet["provisional_story_decisions"]["groups"][0]["entries"][0]["kind"] == "unresolved"
            else:
                assert not decisions
                value = dict(groups=[dict(key="records", identity_anchor_quest_key="quest-101", member_quest_keys=["quest-101"],
                    disposition="major", significance_reason="The original giver identifies the local appeal.",
                    evidence_ids=[giver_eid], joins=[], entries=[dict(route_key="shared-main", quest_key="quest-101",
                        kind="unresolved", faction="shared", principal_evidence_ids=[], reason="The original offer is unread.",
                        title="The Town's Forgotten Records", call_to_action="Meet the wardens.", safe_surface_evidence_ids=[giver_eid])],
                    gaps=["The original offer is unread."])], omissions=[], pair_decisions=[], source_gaps=[question()])
            decisions.append(value)
        else:
            assert terminal == "submit_entry_maps"
            assert len(decisions) == (1 if mode == "resolved" else 2)
            assert packet["prior_source_questions"][0]["status"] == "resolved"
            originals = expand_source_records(packet["source_records"])
            quests = observe_quests(run.library, {row["evidence_id"] for row in originals})
            value = dict(entries=[dict(route_key=packet["principal_routes"][0]["key"],
                coordinates=observation(quests[0]).model_dump(mode="json"), external_coordinate_id=None)],
                questions=packet["prior_source_questions"])
        if action == terminal:
            model = {"submit_entry_sources": EntrySourcePayload, "submit_story_decisions": StoryDecisionPayload,
                     "submit_entry_maps": EntryMapPayload}[terminal]
            value = model.model_validate(value).model_dump(mode="json")
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": action, "arguments": json.dumps(value), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    config = ResearchConfiguration(publication_format="guide-v2", research_turns=96)
    run = _prepare(directory, tmp_path / "run", client, ledger, "story-source-return", config, False)
    try:
        doc = next(iter(run.library.documents))
        for field in run.library._captures[doc].fields:
            if field.name == "description":
                if mode != "resolved":
                    continue
            if field.text:
                run.library.read(doc, selection=f"field:{field.id}")
        quests = observe_quests(run.library, set(run.library._records))
        giver_eid = quests[0].giver_evidence_ids[0]
        basis = basis_for(run.library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
        if mode == "no-turns":
            for number in range(86):
                run.state.consume("zone-grove-research", f"earlier-research-{number}")
        if mode == "basis-revisits-exhausted":
            for number in range(config.max_revisits):
                run.state.consume("zone-grove-revisits", f"earlier-basis-revisit-{number}")
        entries = research_guide_entries(run, basis, depiction_key="standing",
            representation_refs=["requested-zone-grove"], map_catalog=qualified_catalog())
        assert len(entries.source_questions) == (1 if mode in {"resolved", "no-turns"} else 2)
        if mode == "no-turns":
            assert calls == ["submit_entry_sources", "submit_story_decisions"]
            assert entries.source_questions[0].status == "open" and not entries.story_cards
            assert entries.gaps and not run.state.data["counters"].get("zone-grove-revisits", 0)
            if mode == "no-turns":
                assert run.state.data["counters"]["zone-grove-research"] == 88
        else:
            assert len(entries.story_cards) == 1 and not entries.gaps
            assert entries.source_questions[0].status == "resolved"
            assert len(calls) == (3 if mode == "resolved" else 6)
            assert run.state.data["counters"].get("zone-grove-revisits", 0) == (2 if mode == "basis-revisits-exhausted" else 0)
            if mode != "resolved":
                assert all(question.status == "resolved" for question in entries.source_questions)
                before = dict(run.state.data["counters"])
                run.state.data["deadline"] = 0
                atomic_json(run.state.path, run.state.data)
                replay = research_guide_entries(run, basis, depiction_key="standing",
                    representation_refs=["requested-zone-grove"], map_catalog=qualified_catalog())
                assert replay.story_cards == entries.story_cards and replay.source_questions == entries.source_questions
                assert run.state.data["counters"] == before and len(calls) == 6
    finally:
        run.sources.close()


def test_story_readjudication_rejects_lost_or_changed_original_questions(tmp_path: Path):
    library, offered = quest_library(tmp_path)
    quests = observe_quests(library, offered)
    prior = Question(key="original-offer", question="Which original offer starts this story?", affected_keys=["old-provisional-group"],
        material=True, status="open", evidence_ids=quests[0].giver_evidence_ids,
        next_discriminating_source_or_null="Read the original offer.", resolution_or_null=None)
    value = StoryDecisionPayload.model_validate(payload_for(quests))
    value.source_gaps = [prior.model_copy(update={"status": "resolved",
        "evidence_ids": list(dict.fromkeys([*prior.evidence_ids, *quests[0].field_evidence["description"]])),
        "resolution_or_null": "The original dialogue establishes the first appeal."})]

    def phase(*args, **kwargs):
        assert not kwargs["source_tools"]
        assert args[5]["prior_source_questions"] == [prior.model_dump(mode="json")]
        validate = kwargs["semantic_validator"]
        validate(value, set(offered))
        for fault in ("drop", "text", "scope", "material", "proof"):
            changed = value.model_copy(deep=True)
            if fault == "drop":
                changed.source_gaps = []
            else:
                question = changed.source_gaps[0]
                if fault == "text":
                    question.question = "A different issue?"
                elif fault == "scope":
                    question.affected_keys = [quests[1].key]
                elif fault == "material":
                    question.material = False
                else:
                    question.evidence_ids = quests[0].field_evidence["description"]
            with pytest.raises(ValueError, match="source question|Source question"):
                validate(changed, set(offered))
        changed = value.model_copy(deep=True)
        changed.source_gaps[0].key = "new-question-borrowing-old-target"
        with pytest.raises(ValueError, match="Story questions must name"):
            validate(changed, set(offered))
        return SimpleNamespace(payload=value)

    result = adjudicate_stories(SimpleNamespace(library=library, phase=phase), "zone-grove", quests=quests,
        source_packet={}, prior_questions=[prior])
    assert result.source_gaps[0].status == "resolved"
