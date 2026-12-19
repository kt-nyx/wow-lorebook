"""Scoped entry return uses the whole partition and the real map finalizers."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_entries import basis_for
from test_guide_entry_scope import decision_for
from test_guide_entry_scope import scope as scope
from test_guide_maps import observation, qualified_catalog
from test_guide_stories import payload_for, quest_library

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideCorrectionMutation,
    GuideCorrectionRecordBinding,
)
from pipeline.research.guide_correction_entries import (
    correction_entry_packet_projection,
    entry_owner_records,
    run_entry_correction,
    run_entry_scope_review,
    validate_entry_partition_change,
)
from pipeline.research.guide_entries import (
    EntryMapPayload,
    EntryMapProposal,
    EntrySourcePayload,
    GuideEntries,
    SelectionProposal,
    finalize_selection,
    qualify_entry_map,
)
from pipeline.research.guide_entry_scope import (
    EntryClaimScopeReview,
    EntryScopeInputs,
    bind_entry_scope_application,
    entry_claim_scope_inputs,
)
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    story_family_id,
    story_invitations,
    validate_story_decisions,
)
from pipeline.research.models import Question, validate_reference_keys
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _offered


@pytest.fixture(autouse=True)
def fake_phase_archive_audit(monkeypatch):
    # These domain tests use FakeRun rather than a native phase archive. The
    # real journal/view audit has separate transport and saved-run regressions.
    monkeypatch.setattr("pipeline.research.guide_correction_inputs.audit_correction_map_sources",
        lambda *args, **kwargs: {"schema_version": "guide_correction_map_sources.v2", "fixture": "no source action"})


class FakeRun:
    def __init__(self, tmp_path, library, outputs, *, sources=None):
        self.directory = tmp_path / "child"
        self.library = library
        self.sources = sources or SimpleNamespace(quest_offer_variants=lambda ids: [], view=library.source_view)
        if not hasattr(self.sources, "registry"):
            self.sources.registry = SimpleNamespace(export_state=lambda: {})
        self.config = ResearchConfiguration(editorial_input_target=220000)
        self.outputs = outputs
        self.calls, self.saved = [], {}

    def remaining_before_phase(self, *_):
        return 40

    def save(self, path, value):
        previous = self.saved.setdefault(path, deepcopy(value))
        assert previous == value

    def phase(self, page, name, role, model, instruction, packet, **kwargs):
        self.calls.append((name, kwargs["source_tools"], deepcopy(packet)))
        value = self.outputs[name]
        payload = value(packet) if callable(value) else value
        payload = model.model_validate_json(payload.model_dump_json())
        ids, _, refs = _offered(packet)
        validate_reference_keys(payload, refs)
        kwargs["semantic_validator"](payload, ids)
        return SimpleNamespace(payload=payload, offered=ids, artifact_path=f"editorial/{page}/{name}.json")


def owner_request(correction, before, *, page, affected, allowed, kind="missing_entry", depiction="standing"):
    request, _, _ = correction
    mutations = tuple(GuideCorrectionMutation(target_key=key, field_name=field) for key, field in allowed)
    records = entry_owner_records(before, page_id=page)
    preserved = tuple(GuideCorrectionRecordBinding(target_key=key[0], field_name=key[1], canonical_sha256=value)
                      for key, value in records.items() if key not in set(allowed))
    return request.model_copy(update={"page_id": page, "depiction_key": depiction, "kind": kind,
        "affected_keys": tuple(affected), "allowed_mutations": mutations, "preserved_records": preserved,
        "question_revisions": {q.key: digest(q.model_dump(mode="json")) for q in before.source_questions}})


def basic(tmp_path, *, growth=False, unknown_faction=False):
    rows = [{"id": 101, "title": "A First Appeal", "previous": "None"}]
    if not unknown_faction:
        rows[0]["side"] = "Both"
    if growth:
        rows.append({"id": 102, "title": "A New Observation", "side": "Both", "previous": "[[A First Appeal]]"})
    library, offered = quest_library(tmp_path / "sources", rows)
    quests = observe_quests(library, offered)
    basis = basis_for(library, PageMetadata("zone-fixture", "zone", "Western Plaguelands",
                                           "https://warcraft.wiki.gg/wiki/Fixture"))
    raw = payload_for(quests, members=[quests[0].key])
    raw["omissions"] = []  # New observation is deliberately outside the old partition.
    raw["groups"][0]["entries"][0]["kind"] = "principal" if growth else "unresolved"
    raw["groups"][0]["entries"][0]["giver_name"] = "Warden Lysa"
    decisions = StoryDecisionPayload.model_validate(raw)
    parent = GuideEntries(None, decisions, (), {}, tuple(quests), frozenset(offered), frozenset(library.documents),
        basis.source_packet, (), () if growth else ("A selected major story has no supported principal initial entry",),
        basis.inventory, ())
    return library, quests, basis, parent


def retained_cross_owner_questions():
    fixture = json.loads((Path(__file__).parent / "fixtures/guide-correction-retained-questions.v1.json").read_bytes())
    for row in fixture["questions"]:
        assert digest(row) == fixture["question_sha256"][row["key"]]
    return [Question.model_validate(row) for row in fixture["questions"]]


def test_exact_retained_landmark_and_derived_map_targets_survive_global_validation():
    questions = retained_cross_owner_questions()
    payload = StoryDecisionPayload(groups=[], omissions=[], pair_decisions=[], source_gaps=questions)
    packet = {"subject": {"id": "zone-western-plaguelands"},
        "prior_source_questions": [q.model_dump(mode="json") for q in questions]}
    with pytest.raises(ValueError, match="uther-s-tomb"):
        validate_reference_keys(payload, _offered(packet)[2])
    projected, _ = correction_entry_packet_projection(packet, questions=questions,
        audit_path="editorial/zone-western-plaguelands/correction-entry-decision-metadata-audit.json")
    targets = {row["key"] for row in projected["prior_question_targets"]}
    assert "uther-s-tomb" in targets
    assert "story-80fe12f8783b21b7ce4b-andorhal-horde" in targets
    assert "story-5d492d3995e959d3f8d7-the-long-trip-home" in targets
    validate_reference_keys(payload, _offered(projected)[2])
    validate_question_continuity(payload.source_gaps, questions)
    assert payload.source_gaps == questions
    invented = payload.model_copy(deep=True)
    invented.source_gaps[0].affected_keys.append("invented-unoffered-place")
    with pytest.raises(ValueError, match="invented-unoffered-place"):
        validate_reference_keys(invented, _offered(projected)[2])


def test_story_metadata_audit_preserves_every_actual_original_and_owner_record():
    questions = retained_cross_owner_questions()
    packet = {"source_records": [{"evidence_id": "ev-offered", "document_id": "doc-original", "text": "Original passage."}],
        "source_selection": {"mandatory_evidence_ids": ["ev-offered"], "selected_evidence_ids": ["ev-offered"],
            "omitted_evidence_ids": ["ev-not-delivered"], "overflow": False},
        "quest_observations": [{"key": "quest-first", "original_field": "Unknown conjunction remains unknown."}],
        "retained_story_decisions": {"groups": [{"key": "old-story", "disposition": "major"}]},
        "prior_source_questions": [q.model_dump(mode="json") for q in questions]}
    before = deepcopy(packet)
    projected, audit = correction_entry_packet_projection(packet, questions=questions,
        audit_path="editorial/page/correction-entry-decision-metadata-audit.json")
    assert packet == before
    for key in ("source_records", "quest_observations", "retained_story_decisions", "prior_source_questions"):
        assert canonical_bytes(projected[key]) == canonical_bytes(before[key])
    assert audit["source_selection"] == before["source_selection"]
    assert audit["original_packet_sha256"] == digest(before)
    assert projected["correction_entry_metadata_audit"]["artifact_digest"] == digest(audit)
    assert projected["source_selection"] == {"mandatory_evidence_count": 1, "selected_evidence_count": 1,
        "omitted_evidence_count": 1, "overflow": False}
    assert _offered(projected)[:2] == _offered(before)[:2]
    assert "ev-not-delivered" not in _offered(projected)[0]


@pytest.mark.parametrize("source_followup", [False, True])
def test_normal_missing_entry_runs_real_source_and_map_qualification(tmp_path, correction, source_followup):
    library, quests, basis, parent = basic(tmp_path)
    proposal = parent.story_decisions.model_copy(deep=True)
    proposal.groups[0].entries[0].kind = "principal"
    route = story_family_id(basis.metadata.id, quests[0]) + "-shared-main"
    maps = EntryMapPayload(entries=[EntryMapProposal(route_key=route, coordinates=observation(quests[0]),
                                                    external_coordinate_id=None)], questions=[])
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=("records", "shared-main", basis.metadata.id, route),
        allowed=(("records", "entries"), (basis.metadata.id, "gaps"), (route, "map_resolutions")))
    run = FakeRun(tmp_path, library, {"correction-entry-decision": proposal, "correction-entry-maps": maps,
        "correction-entry-sources": EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[])})
    inputs = SimpleNamespace(basis=basis, entries=parent, library=library, map_proposals={})
    result = run_entry_correction(run, inputs, request, map_catalog=qualified_catalog(), source_followup=source_followup)
    assert not result.entries.gaps and len(result.entries.story_cards) == 1
    assert result.entries.map_resolutions[route].target.ui_map_id == 22
    assert result.entries.map_resolutions[route].target.quest_id == 101
    assert parent.story_decisions.groups[0].entries[0].kind == "unresolved"
    assert [row[0] for row in run.calls] == (["correction-entry-sources"] if source_followup else []) + ["correction-entry-decision", "correction-entry-maps"]
    for name, _, body in run.calls:
        if name == "correction-entry-maps":
            continue
        scope = body["correction_request"]
        assert set(scope) == {"request_sha256", "page_id", "depiction_key", "kind", "affected_keys",
                              "allowed_mutations", "preserved_records", "question_revisions", "finding"}
        assert scope["request_sha256"] == digest(request.model_dump(mode="json"))
        assert scope["page_id"] == request.page_id and scope["depiction_key"] == request.depiction_key
        assert scope["kind"] == request.kind and scope["affected_keys"] == list(request.affected_keys)
        assert scope["allowed_mutations"] == [row.model_dump(mode="json") for row in request.allowed_mutations]
        assert scope["preserved_records"] == [{"target_key": row.target_key, "field_name": row.field_name}
                                              for row in request.preserved_records]
        assert scope["question_revisions"] == request.question_revisions
        assert scope["finding"] == {"explanation": request.justification.explanation,
                                    "original_evidence_ids": list(request.justification.original_evidence_ids)}
        assert not {"inputs", "execution", "profile", "sources", "justification_artifact", "adjudication",
                    "adjudication_artifact", "parent_manifest", "root_manifest"} & set(scope)
        assert body["source_records"]  # Original source delivery is retained.


@pytest.mark.parametrize("phase", ["sources", "maps"])
def test_named_question_scope_rejects_other_assessment_in_source_and_map_returns(tmp_path, correction, phase):
    library, quests, basis, parent = basic(tmp_path)
    questions = [Question(key=key, question="Does the original establish this access condition?", material=False,
        affected_keys=[basis.metadata.id], evidence_ids=[next(iter(parent.offered_evidence_ids))], status="open",
        next_discriminating_source_or_null="The initial offer", resolution_or_null=None)
        for key in ("invitation-map-targets", "hearthglen-invitation-access", "derrington-bulwark-start", "del-gahrron-hearthglen-start")]
    parent = replace(parent, source_questions=tuple(questions),
        story_decisions=parent.story_decisions.model_copy(update={"source_gaps": questions}))
    proposal = parent.story_decisions.model_copy(deep=True)
    proposal.groups[0].entries[0].kind = "principal"
    route = story_family_id(basis.metadata.id, quests[0]) + "-shared-main"
    outside = questions[-1].model_copy(update={"status": "resolved", "resolution_or_null": "An unauthorized new assessment."})
    returned = [*questions[:3], outside]
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=("records", "shared-main", basis.metadata.id, route, *(q.key for q in questions[:3])),
        allowed=(("records", "entries"), (basis.metadata.id, "gaps"), (basis.metadata.id, "questions"), (route, "map_resolutions")))
    run = FakeRun(tmp_path, library, {"correction-entry-decision": proposal,
        "correction-entry-sources": EntrySourcePayload(coverage_evidence_ids=[], questions=returned, research_notes=[]),
        "correction-entry-maps": EntryMapPayload(entries=[], questions=returned)})
    with pytest.raises(CorrectionContractProblem, match="outside_scope:del-gahrron"):
        run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library, map_proposals={}),
            request, map_catalog=qualified_catalog(), source_followup=phase == "sources")
    call = next(body for name, _, body in run.calls if name == "correction-entry-" + phase)
    assert call["correction_request"]["editable_question_keys"] == sorted(q.key for q in questions[:3])


def test_failed_map_remains_visible_without_a_card_or_qualified_map_claim(tmp_path, correction):
    library, quests, basis, parent = basic(tmp_path)
    proposal = parent.story_decisions.model_copy(deep=True)
    proposal.groups[0].entries[0].kind = "principal"
    route = story_family_id(basis.metadata.id, quests[0]) + "-shared-main"
    coordinates = observation(quests[0])
    coordinates.map_identity.ui_map_id = 153
    maps = EntryMapPayload(entries=[EntryMapProposal(route_key=route, coordinates=coordinates, external_coordinate_id=None)], questions=[])
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=("records", "shared-main", basis.metadata.id, route),
        allowed=(("records", "entries"), (basis.metadata.id, "gaps"), (route, "map_resolutions")))
    run = FakeRun(tmp_path, library, {"correction-entry-decision": proposal, "correction-entry-maps": maps})
    result = run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library, map_proposals={}),
                                 request, map_catalog=qualified_catalog())
    assert result.entries.map_resolutions[route].status == "gap"
    assert result.entries.story_cards == () and result.entries.gaps
    assert result.checks["map_qualification"] == "failed"


def test_map_source_delivery_cannot_escape_full_quest_partition(tmp_path, correction):
    library, quests, basis, parent = basic(tmp_path, growth=True)
    first_ids = {eid for eid in parent.offered_evidence_ids if library.record(eid)["document_id"] == quests[0].document_id}
    late_ids = set(parent.offered_evidence_ids) - first_ids
    parent = replace(parent, quests=(quests[0],), offered_evidence_ids=frozenset(first_ids))
    basis = replace(basis, boundary=basis.boundary.model_copy(update={"entry_basis_evidence_ids": quests[0].field_evidence["description"]}))
    route = story_family_id(basis.metadata.id, quests[0]) + "-shared-main"
    maps = EntryMapPayload(entries=[EntryMapProposal(route_key=route, coordinates=observation(quests[0]),
                                                   external_coordinate_id=None)], questions=[])
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=(route, basis.metadata.id), allowed=((route, "map_resolutions"), (basis.metadata.id, "gaps")))

    class MapReadRun(FakeRun):
        def phase(self, *args, **kwargs):
            result = super().phase(*args, **kwargs)
            if args[1].endswith("-maps"):
                result.offered.update(late_ids)
            return result

    run = MapReadRun(tmp_path, library, {"correction-entry-decision": parent.story_decisions, "correction-entry-maps": maps})
    with pytest.raises(CorrectionContractProblem, match="map_source_growth_requires_entry_return"):
        run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library, map_proposals={}),
                             request, map_catalog=qualified_catalog())
    assert not any(path.endswith("-owner-check.json") for path in run.saved)


@pytest.mark.parametrize("declared_new_key", [False, True])
def test_missing_entry_source_followup_cannot_grow_quest_universe(tmp_path, correction, declared_new_key):
    library, quests, basis, parent = basic(tmp_path, growth=True)
    first_ids = {eid for eid in parent.offered_evidence_ids if library.record(eid)["document_id"] == quests[0].document_id}
    late_ids = set(parent.offered_evidence_ids) - first_ids
    parent = replace(parent, quests=(quests[0],), offered_evidence_ids=frozenset(first_ids))
    basis = replace(basis, boundary=basis.boundary.model_copy(update={"entry_basis_evidence_ids": quests[0].field_evidence["description"]}))
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=("records", quests[1].key) if declared_new_key else ("records",),
        allowed=(("records", "entries"),))

    class SourceReadRun(FakeRun):
        def phase(self, *args, **kwargs):
            result = super().phase(*args, **kwargs)
            result.offered.update(late_ids)
            return result

    run = SourceReadRun(tmp_path, library, {"correction-entry-sources":
        EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[])})
    error = "source_growth_not_authorized" if declared_new_key else "unlisted_source_growth"
    with pytest.raises(CorrectionContractProblem, match=error):
        run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library, map_proposals={}),
            request, map_catalog=qualified_catalog(), source_followup=True)
    assert [call[0] for call in run.calls] == ["correction-entry-sources"]
    assert parent.quests == (quests[0],)


def test_unresolved_true_start_remains_blocked(tmp_path, correction):
    library, quests, basis, parent = basic(tmp_path, unknown_faction=True)
    proposal = parent.story_decisions.model_copy(deep=True)
    proposal.groups[0].entries[0].kind = "principal"
    proposal.groups[0].entries[0].faction = "unknown"
    request = owner_request(correction, parent, page=basis.metadata.id, affected=("records", "shared-main"),
                            allowed=(("records", "entries"),))
    with pytest.raises(ValueError, match="unresolved original quest-field"):
        run = FakeRun(tmp_path, library, {"correction-entry-decision": proposal})
        run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library, map_proposals={}),
                             request, map_catalog=qualified_catalog())
    assert parent.story_cards == ()
    assert len(run.calls) == 1


def test_growth_uses_full_universe_preserves_old_partition_and_revalidates_retained_map(tmp_path, correction):
    library, quests, basis, parent = basic(tmp_path, growth=True)
    entry = parent.story_decisions.groups[0].entries[0]
    route = story_family_id(basis.metadata.id, quests[0]) + "-shared-main"
    map_proposal = EntryMapProposal(route_key=route, coordinates=observation(quests[0]), external_coordinate_id=None)
    retained = qualify_entry_map(map_proposal, entry=entry, group=parent.story_decisions.groups[0], quests=quests,
        library=library, sources=None, map_catalog=qualified_catalog(), depiction_key="standing",
        offered_evidence_ids=parent.offered_evidence_ids)
    parent = replace(parent, map_resolutions={route: retained})
    changed = parent.story_decisions.model_copy(deep=True)
    changed.groups[0].member_quest_keys.append(quests[1].key)
    from pipeline.research.guide_stories import StoryJoin

    changed.groups[0].joins.append(StoryJoin(left=quests[0].key, right=quests[1].key, provenance="observed_chain",
        evidence_ids=quests[1].field_evidence["previous"], reason="The new original explicitly follows this appeal."))
    allowed = (("records", "member_quest_keys"), ("records", "joins"))
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=("records", quests[1].key), allowed=allowed, kind="source_universe_growth")
    # A focused old partition is not the entire already loaded source universe.
    with pytest.raises(CorrectionContractProblem, match="full_quest_universe"):
        validate_entry_partition_change(parent, parent.story_decisions, request=request, quests=quests)
    run = FakeRun(tmp_path, library, {"correction-entry-decision": changed})
    result = run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library,
        map_proposals={route: map_proposal}), request, map_catalog=qualified_catalog())
    assert len(result.entries.quests) == len(quests)
    assert result.entries.map_resolutions[route] == retained
    assert result.entries.story_decisions.groups[0].joins == changed.groups[0].joins
    assert len(run.calls) == 1  # Retained map is re-finalized without a new model/provider call.
    bad = changed.model_copy(deep=True)
    bad.groups[0].significance_reason = "A new unrelated meaning."
    with pytest.raises(CorrectionContractProblem, match="outside_scope"):
        validate_entry_partition_change(parent, bad, request=request, quests=quests)


@pytest.mark.parametrize("authorized", [False, True])
def test_only_explicit_map_correction_revisits_an_unchanged_entry_map(tmp_path, correction, authorized):
    library, quests, basis, parent = basic(tmp_path)
    decisions = parent.story_decisions.model_copy(deep=True)
    entry = decisions.groups[0].entries[0]
    entry.kind = "principal"
    route = story_family_id(basis.metadata.id, quests[0]) + "-shared-main"
    old_coordinates = observation(quests[0])
    old_coordinates.map_identity.ui_map_id = 153
    old_proposal = EntryMapProposal(route_key=route, coordinates=old_coordinates, external_coordinate_id=None)
    old_map = qualify_entry_map(old_proposal, entry=entry, group=decisions.groups[0], quests=quests,
        library=library, sources=None, map_catalog=qualified_catalog(), depiction_key="standing",
        offered_evidence_ids=parent.offered_evidence_ids)
    assert old_map.status == "gap"
    parent = replace(parent, story_decisions=decisions, map_resolutions={route: old_map})
    prior = old_map.model_dump(mode="json")
    maps = EntryMapPayload(entries=[EntryMapProposal(route_key=route, coordinates=observation(quests[0]),
        external_coordinate_id=None)], questions=[])
    allowed = ((basis.metadata.id, "gaps"),) + (((route, "map_resolutions"),) if authorized else ())
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=(route, basis.metadata.id), allowed=allowed)
    run = FakeRun(tmp_path, library, {"correction-entry-decision": decisions, "correction-entry-maps": maps})
    result = run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library,
        map_proposals={route: old_proposal}), request, map_catalog=qualified_catalog())
    assert [row[0] for row in run.calls] == ["correction-entry-decision"] + (["correction-entry-maps"] if authorized else [])
    assert result.entries.map_resolutions[route].status == ("resolved" if authorized else "gap")
    assert bool(result.entries.story_cards) is authorized
    assert parent.map_resolutions[route].model_dump(mode="json") == prior


@pytest.mark.parametrize("change", ["unlisted", "remove", "change_old_join", "omit_without_scope"])
def test_growth_does_not_authorize_unlisted_owner_changes(tmp_path, correction, change):
    _, quests, basis, parent = basic(tmp_path, growth=True)
    proposal = parent.story_decisions.model_copy(deep=True)
    proposal.groups[0].member_quest_keys.append(quests[1].key)
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=("records", quests[1].key), allowed=(("records", "member_quest_keys"), ("records", "entries")),
        kind="source_universe_growth")
    if change == "unlisted":
        proposal.groups[0].entries[0].title = "Drift in the old route"
    elif change == "remove":
        proposal.groups[0].entries = []
    elif change == "change_old_join":
        proposal.groups[0].significance_reason += " New meaning."
    else:
        from pipeline.research.guide_stories import StoryOmission

        proposal.groups[0].member_quest_keys.pop()
        proposal.omissions.append(StoryOmission(quest_key=quests[1].key, reason="A separate observed account.",
                                                evidence_ids=quests[1].evidence_ids))
    with pytest.raises(CorrectionContractProblem):
        validate_entry_partition_change(parent, proposal, request=request, quests=quests)


def test_growth_allows_a_source_backed_new_omission_when_explicitly_scoped(tmp_path, correction):
    library, quests, basis, parent = basic(tmp_path, growth=True)
    proposal = parent.story_decisions.model_copy(deep=True)
    from pipeline.research.guide_stories import StoryOmission

    proposal.omissions.append(StoryOmission(quest_key=quests[1].key, reason="A separate smaller account.",
                                            evidence_ids=quests[1].field_evidence["description"]))
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=(basis.metadata.id, quests[1].key), allowed=((basis.metadata.id, "omissions"),), kind="source_universe_growth")
    validate_entry_partition_change(parent, proposal, request=request, quests=quests)
    validate_story_decisions(proposal, quests=quests, library=library, offered_evidence_ids=parent.offered_evidence_ids)
    assert parent.story_decisions.omissions == []


def test_one_validated_scope_reaches_prerequisite_access_story_completeness_and_selection(scope, tmp_path):
    values = scope["values"]
    inputs = entry_claim_scope_inputs(**values)
    decision = decision_for(inputs, scope["description"])
    app = bind_entry_scope_application(decision, inputs=inputs, owner_records=values["owner_records"],
        library=values["library"], offered_evidence_ids=values["offered_evidence_ids"])
    group = values["group"].model_copy(deep=True)
    group.entries[0].kind = "principal"
    payload = StoryDecisionPayload(groups=[group], omissions=values["omissions"], pair_decisions=[],
                                   source_gaps=[values["question"]])
    validate_story_decisions(payload, quests=values["quests"], library=values["library"],
        offered_evidence_ids=values["offered_evidence_ids"], entry_scopes=(app,))
    entry = group.entries[0]
    quest = next(q for q in values["quests"] if q.key == entry.quest_key)
    variant = quest.offer_variants[0]
    coordinates = observation(quest).model_copy(update={"quest_id": variant.quest_id, "npc_id": variant.npc_id,
        "giver_name": variant.giver_name, "faction": variant.faction,
        "giver_evidence_ids": variant.evidence_ids, "faction_evidence_ids": variant.evidence_ids})
    route = story_family_id("zone-town", quest) + "-" + entry.route_key
    resolution = qualify_entry_map(EntryMapProposal(route_key=route, coordinates=coordinates,
        external_coordinate_id=variant.external_coordinate_id), entry=entry, group=group, quests=values["quests"],
        library=values["library"], sources=scope["active"], map_catalog=qualified_catalog(), depiction_key="standing",
        offered_evidence_ids=values["offered_evidence_ids"], entry_scopes=(app,))
    assert resolution.status == "resolved"
    assert resolution.story_access["entry_claim_scope_sha256"]
    cards, gaps = story_invitations(payload, zone_id="zone-town", quests=values["quests"], maps={route: resolution},
        entry_scopes=(app,), library=values["library"], offered_evidence_ids=values["offered_evidence_ids"])
    assert len(cards) == 1 and not gaps
    _, missing_map = story_invitations(payload, zone_id="zone-town", quests=values["quests"], maps={},
        entry_scopes=(app,), library=values["library"], offered_evidence_ids=values["offered_evidence_ids"])
    assert any("map destination unavailable" in gap for gap in missing_map)
    basis = basis_for(values["library"], PageMetadata("zone-town", "zone", "The Town", "https://warcraft.wiki.gg/wiki/Town"))
    entries = GuideEntries(None, payload, tuple(cards), {route: resolution}, tuple(values["quests"]),
        frozenset(values["offered_evidence_ids"]), frozenset(values["library"].documents), basis.source_packet,
        (), (), basis.inventory, (values["question"],), (app,))
    proposal = SelectionProposal(landmarks=[], characters=[], questions=[values["question"]],
        coverage=[dict(section=s, complete=True, evidence_ids=[scope["description"]], reason="Qualified source inventory.")
                  for s in ("landmarks", "story_invitations")])
    selected = finalize_selection(proposal, basis=basis, entries=entries, library=values["library"])
    assert selected.inventory_complete
    assert values["question"].status == "open" and values["question"].material
    assert all(p.disposition == "unresolved" for p in entry.prerequisite_dispositions)
    other = Question(key="actual-map-unknown", question="Which phase supplies the actual start?", affected_keys=[entry.route_key],
        material=True, status="open", evidence_ids=[scope["description"]], resolution_or_null=None,
        next_discriminating_source_or_null="An exact start proof.")
    remaining = finalize_selection(proposal.model_copy(update={"questions": [values["question"], other]}),
        basis=basis, entries=entries, library=values["library"])
    assert not remaining.inventory_complete and other.question in remaining.inventory_gaps
    assert len(scope["calls"]) == 2


def test_scope_native_phase_warrants_do_not_expand_from_metadata(scope, tmp_path):
    values = scope["values"]
    inputs = entry_claim_scope_inputs(**values)
    def output(packet):
        phase_inputs = EntryScopeInputs(canonical_bytes(packet["scope_review_inputs"]).decode())
        decision = decision_for(phase_inputs, scope["description"])
        return EntryClaimScopeReview(disposition="supported", decision=decision, reason="Independent exact-original judgment.")
    run = FakeRun(tmp_path, values["library"], {"correction-entry-scope": output})
    app = run_entry_scope_review(run, page_id="zone-town", inputs=inputs, owner_records=values["owner_records"])
    assert app and run.calls[0][1] is False
    assert run.calls[0][0] == "correction-entry-scope"
    packet = run.calls[0][2]
    assert set(app.original_delivery_ids) == _offered(packet)[0]
    available = {row["evidence_id"] for row in packet["scope_review_inputs"]["originals"]}
    assert scope["description"] in available


def test_scope_phase_rejects_a_metadata_only_warrant(scope, tmp_path):
    values = scope["values"]
    values["group"].evidence_ids.append("ev-000000000000")
    inputs = entry_claim_scope_inputs(**values)
    def output(packet):
        assert "ev-000000000000" in packet["scope_review_inputs"]["group"]["evidence_ids"]
        assert "ev-000000000000" not in _offered(packet)[0]
        phase_inputs = EntryScopeInputs(canonical_bytes(packet["scope_review_inputs"]).decode())
        decision = decision_for(phase_inputs, scope["description"])
        decision.opening_support[0].evidence_ids = ["ev-000000000000"]
        return EntryClaimScopeReview(disposition="supported", decision=decision, reason="This false warrant must be rejected.")
    run = FakeRun(tmp_path, values["library"], {"correction-entry-scope": output})
    with pytest.raises(ValueError, match="positive originals"):
        run_entry_scope_review(run, page_id="zone-town", inputs=inputs, owner_records=values["owner_records"])


def test_source_view_change_invalidates_scope_before_any_owner_permission(scope):
    values = scope["values"]
    inputs = entry_claim_scope_inputs(**values)
    application = bind_entry_scope_application(decision_for(inputs, scope["description"]), inputs=inputs,
        owner_records=values["owner_records"], library=values["library"],
        offered_evidence_ids=values["offered_evidence_ids"])
    entry = values["group"].entries[0]
    quest = next(q for q in values["quests"] if q.key == entry.quest_key)
    values["library"].view_digest = "0" * 64
    with pytest.raises(ValueError, match="source reader"):
        application.apply("access", entry=entry, quest=quest, library=values["library"],
                          offered_evidence_ids=values["offered_evidence_ids"])


@pytest.mark.parametrize("supported", [True, False])
@pytest.mark.parametrize("source_followup", [False, True])
def test_owner_prepares_one_fresh_scope_review_before_maps(scope, correction, tmp_path, supported, source_followup):
    values = scope["values"]
    library, quests = values["library"], values["quests"]
    basis = replace(basis_for(library, PageMetadata("zone-town", "zone", "The Town",
                    "https://warcraft.wiki.gg/wiki/Town")), boundary=values["boundary"])
    decisions = StoryDecisionPayload(groups=[values["group"]], omissions=values["omissions"],
        pair_decisions=[], source_gaps=[values["question"]])
    parent = GuideEntries(None, decisions, (), {}, tuple(quests), frozenset(values["offered_evidence_ids"]),
        frozenset(library.documents), basis.source_packet, (), ("Readiness rule remains unknown",),
        basis.inventory, (values["question"],))
    proposal = decisions.model_copy(deep=True)
    entry = proposal.groups[0].entries[0]
    entry.kind = "principal"
    quest = next(q for q in quests if q.key == entry.quest_key)
    variant = quest.offer_variants[0]
    route = story_family_id("zone-town", quest) + "-" + entry.route_key
    coordinates = observation(quest).model_copy(update={"quest_id": variant.quest_id, "npc_id": variant.npc_id,
        "giver_name": variant.giver_name, "faction": variant.faction,
        "giver_evidence_ids": variant.evidence_ids, "faction_evidence_ids": variant.evidence_ids})
    maps = EntryMapPayload(entries=[EntryMapProposal(route_key=route, coordinates=coordinates,
        external_coordinate_id=variant.external_coordinate_id)], questions=[values["question"]])
    request = owner_request(correction, parent, page="zone-town", affected=(entry.route_key, route, quest.key, proposal.groups[0].key, "zone-town"),
        allowed=((proposal.groups[0].key, "entries"), ("zone-town", "gaps"),
                 ("zone-town", "evidence_ids"), (route, "map_resolutions")))

    def review(packet):
        rows = packet["scope_review_inputs"]["originals"]
        external_docs = {q.document_id for q in quests if q.key != quest.key}
        assert external_docs <= {row["document_id"] for row in rows if row["field_name"] == "description"}
        if not supported:
            return EntryClaimScopeReview(disposition="uncertain", decision=None, reason="The original introduction is not established.")
        frozen = EntryScopeInputs(canonical_bytes(packet["scope_review_inputs"]).decode())
        return EntryClaimScopeReview(disposition="supported", decision=decision_for(frozen, scope["description"]),
                                    reason="Both readings retain this introduction.")

    run = FakeRun(tmp_path, library, {"correction-entry-decision": proposal,
        "correction-entry-scope": review, "correction-entry-maps": maps,
        "correction-entry-sources": EntrySourcePayload(coverage_evidence_ids=[], questions=[values["question"]], research_notes=[])},
        sources=scope["active"])
    result = run_entry_correction(run, SimpleNamespace(basis=basis, entries=parent, library=library,
        original_selection_payload={"questions": [values["question"].model_dump(mode="json")]}, map_proposals={}),
        request, map_catalog=qualified_catalog(), source_followup=source_followup)
    expected_sources = ["correction-entry-sources"] if source_followup else []
    assert [call[0] for call in run.calls] == expected_sources + ["correction-entry-decision", "correction-entry-scope"] + (
        ["correction-entry-maps"] if supported else [])
    assert all(call[1] is (call[0] == "correction-entry-sources") for call in run.calls)
    assert values["question"].status == "open" and values["question"].material
    assert parent.story_decisions.groups[0].entries[0].kind == "unresolved"
    assert len(result.retained_scopes) == int(supported)
    assert len(result.entries.story_cards) == int(supported)
    if not supported:
        assert result.entries.story_decisions.groups[0].entries[0].kind == "unresolved"
        assert "The original introduction is not established." in result.entries.gaps
        assert result.checks["map_qualification"] == "failed"
