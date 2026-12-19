"""Source-free selection may correct bad metadata without weakening its guards."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace

import httpx
import pytest

from pipeline.research.guide_cast import CastResearchPayload, finalize_cast_research
from pipeline.research.guide_entries import SelectionProposal, selection_phase
from pipeline.research.models import Question
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import ResearchRuntimeError
from pipeline.research.stage import ResearchConfiguration, _prepare
from tests.test_guide_cast_rank_coverage import pending_setup
from tests.test_guide_entries import basis_for, entries_for, selection_unit_owner_inputs
from tests.test_research_stage import _client


@pytest.mark.parametrize(("research_turns", "never_correct", "expected_calls", "succeeds"), [
    (20, False, 3, True),
    (4, False, 2, False),
    (20, True, 4, False),
])
def test_actual_selection_corrects_on_third_attempt_or_stops_at_existing_shared_bound(
    tmp_path, research_turns, never_correct, expected_calls, succeeds, monkeypatch,
):
    selection_unit_owner_inputs(monkeypatch)
    payload, options = pending_setup(tmp_path, first_presence=(
        "<p>Guard 1 is a current guardian in Observed Citadel and an ally to both factions. "
        "The current encounter account leaves its exact rank unknown. Its identity is concealed at the opening "
        "and revealed later; no different safe persona is established.</p>"))
    actor = payload.actors[0]
    actor.disclosure.identity_is_spoiler = True
    actor.identity_disclosure_evidence_ids = actor.presence_evidence_ids
    actor.disclosure_basis = "explicit_identity_reveal"
    source = tmp_path / "input"
    source.mkdir()
    primary = options["library"].source_view.capture_digests[0]
    (source / "capture-input.json").write_text(json.dumps(dict(schema_version="capture_research_input.v1",
        store_path="../objects", source_view_ref=options["library"].source_view.digest,
        bindings={primary: dict(project_page_id="instance-citadel", entity_type="instance", source_role="primary",
            parent_zone_id="zone-valley")}, requested_pages=[dict(entity_id="instance-citadel", entity_type="instance",
                parent_zone_id="zone-valley", primary_capture_digest=primary)])), encoding="utf-8")
    calls, feedback, packets = [], [], []

    def provider(request):
        body = json.loads(request.content)
        assert [tool["name"] for tool in body["tools"]] == ["submit_guide_selection"]
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        packets.append(deepcopy(packet))
        if body["input"][-1].get("type") == "function_call_output":
            feedback.append(json.loads(body["input"][-1]["output"])["error"])
        attempt = len(calls) + 1
        questions = deepcopy(packet["prior_source_questions"])
        choice = dict(actor_id=frozen.actors[0].id, safe_default_name=None, default_name_evidence_ids=[])
        if attempt == 1:
            questions[0]["resolution_or_null"] = "The actor is included, so the private uncertainty is considered resolved."
        elif attempt == 2 or never_correct:
            choice.update(safe_default_name=actor.candidate.observed_name,
                default_name_evidence_ids=actor.candidate.identity_evidence_ids)
        value = SelectionProposal.model_validate(dict(landmarks=[], characters=[choice], coverage=[dict(section="characters",
            complete=True, evidence_ids=actor.candidate.identity_evidence_ids, reason="Every frozen identity is represented.")],
            questions=questions)).model_dump(mode="json")
        calls.append(attempt)
        return httpx.Response(200, json=dict(id=f"turn-{attempt}", status="completed", output=[dict(type="function_call",
            name="submit_guide_selection", arguments=json.dumps(value), call_id=f"call-{attempt}")],
            usage=dict(input_tokens=1000, output_tokens=100)))

    client, ledger = _client(tmp_path, provider)
    run = _prepare(source, tmp_path / "run", client, ledger, "selection-correction",
        ResearchConfiguration(publication_format="guide-v2", research_turns=research_turns), False)
    try:
        for doc in run.library.documents:
            run.library.read(doc, max_chars=30000)
        # Binding the fixture capture as the requested primary gives its reader
        # records new host handles. Keep the identical originals, not stale IDs.
        ids = {old: next(eid for eid, row in run.library._records.items()
                         if row["text"] == record["text"] and row["kind"] == record["kind"])
               for old, record in options["library"]._records.items()}

        def rebound(value):
            if isinstance(value, dict):
                return {key: rebound(child) for key, child in value.items()}
            if isinstance(value, list):
                return [rebound(child) for child in value]
            return ids.get(value, value) if isinstance(value, str) else value

        payload = CastResearchPayload.model_validate(rebound(payload.model_dump(mode="json")))
        actor = payload.actors[0]
        questions = [Question.model_validate(rebound(question.model_dump(mode="json"))) for question in options["source_questions"]]
        options.update(library=run.library, offered_evidence_ids=set(run.library._records),
            offered_documents=set(run.library.documents), source_questions=questions,
            rank_only_floor={row.key: row.rank_only_coverage for row in payload.rows})
        frozen = finalize_cast_research(payload, **options)
        basis = basis_for(run.library, PageMetadata("instance-citadel", "instance", "Observed Citadel",
            "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley"),
            depiction="opening", representation="retail-citadel")
        entries = replace(entries_for(basis, cast=frozen), source_questions=tuple(options["source_questions"]))
        original_questions = [question.model_dump(mode="json") for question in entries.source_questions]
        if succeeds:
            result = selection_phase(run, basis, entries)
            assert not result.selection.inventory_complete
            assert any(row.provisional_obligations for row in result.proposal.coverage)
            assert all(obligation.state == "pending" for row in result.proposal.coverage
                       for obligation in row.provisional_obligations)
            assert result.selection.characters[0].default_identity is None
            assert result.proposal.questions == list(entries.source_questions)
        else:
            with pytest.raises(ResearchRuntimeError, match="within phase allowance"):
                selection_phase(run, basis, entries)
        assert len(calls) == expected_calls
        assert run.state.data["counters"]["instance-citadel-research"] == expected_calls
        assert all(packet["prior_source_questions"] == original_questions for packet in packets)
        assert [question.model_dump(mode="json") for question in entries.source_questions] == original_questions
        assert "exact original question revision" in feedback[0]
        if len(feedback) > 1:
            assert "cannot expose its canonical name" in feedback[1]
    finally:
        run.sources.close()
