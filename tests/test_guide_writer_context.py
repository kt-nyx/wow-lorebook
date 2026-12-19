"""Writing preserves selected meanings without inheriting qualification archives."""
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_guide_cast import setup as cast_setup
from test_guide_entries import basis_for, entries_for
from test_guide_entry_authoring_scope import qualified as qualified
from test_guide_entry_scope import scope as scope
from test_guide_inventory import candidate, source
from test_guide_stories import payload_for, quest_library

from pipeline.ai.codex_research_client import CodexInputCounter
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.research.guide_authoring import (
    POLICY,
    WRITE_INSTRUCTION,
    WRITER_CONTEXT_INSTRUCTION,
    AuthorDraftPayload,
    GuideSelection,
    PlanProposal,
    PreparedGuidePlan,
    finalize_guide_plan,
    planned_field_evidence_paths,
)
from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import SelectionProposal, finalize_selection
from pipeline.research.guide_maps import MapResolution
from pipeline.research.guide_models import CandidateMetadata
from pipeline.research.guide_owner_inputs import GuideOwnerInputState
from pipeline.research.guide_public_selection import (
    PublicSelectionAssessment,
    PublicSelectionProposal,
    build_public_selection_assignment,
    effective_public_obligations,
    freeze_public_selection,
)
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.guide_stories import (
    EntryPrerequisite,
    StoryDecisionPayload,
    observe_quests,
    story_family_id,
    story_invitations,
)
from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
from pipeline.research.guide_writer_context import build_writer_assignment
from pipeline.research.models import PageBriefPayload, Question, schema_for_model
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _Run


def plan_for(basis, selection, library):
    eid = next(iter(basis.offered_evidence_ids))
    accounts = {account.key for account in basis.brief.accounts}
    proposal = PlanProposal.model_validate({"main_story": "Explain the supported local account and why it matters.",
        "chapters": [{"id": key, "purpose": purpose, "developments": [purpose], "introductions": [],
            "account_keys": sorted(accounts) if index == 0 else [], "transition_to_next": None, "evidence_ids": [eid]}
            for index, (key, purpose) in enumerate((("origins", "Explain the earlier cause"), ("opening", "Explain the opening stakes")))],
        "unresolved_questions": []})
    plan = finalize_guide_plan(proposal, selection=selection, depiction_key="standing", library=library,
        offered_evidence_ids=set(basis.offered_evidence_ids), required_account_keys=accounts, allowed_account_keys=accounts)
    return proposal, plan


def zone_inputs(tmp_path):
    library, offered = quest_library(tmp_path)
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    quests = observe_quests(library, offered)
    decisions = StoryDecisionPayload.model_validate(payload_for(quests))
    family = story_family_id(basis.metadata.id, quests[0])
    resolution = MapResolution(status="resolved", target={"ui_map_id": 22, "x": .35, "y": .62,
        "destination_id": "warden-camp", "quest_id": 101}, gaps=[], catalog_build="retained-build",
        catalog_sha256="a" * 64, evidence_ids=quests[0].evidence_ids, faction="shared", giver_name="Warden Lysa",
        entry_document_id=quests[0].document_id, entry_wiki_url=quests[0].wiki_url,
        coordinate_provenance={"private_provider_recipe": "not prose meaning"})
    route = family + "-shared-main"
    cards, _ = story_invitations(decisions, zone_id=basis.metadata.id, quests=quests, maps={route: resolution})
    entries = replace(entries_for(basis), quests=tuple(quests), story_decisions=decisions,
        story_cards=tuple(cards), map_resolutions={route: resolution})
    question = Question(key="availability", question="What initial condition applies?", affected_keys=[route],
        material=True, status="open", evidence_ids=quests[0].field_evidence["description"],
        next_discriminating_source_or_null=None, resolution_or_null="Keep unsupported personal readiness unknown.")
    selection_proposal = SelectionProposal.model_validate({"landmarks": [], "characters": [], "questions": [question],
        "coverage": [{"section": section, "complete": False, "evidence_ids": [], "reason": "Unresolved actual start remains private"}
                     for section in ("landmarks", "story_invitations")]})
    selection = finalize_selection(selection_proposal, basis=basis, entries=entries, library=library)
    proposal, plan = plan_for(basis, selection, library)
    return SimpleNamespace(library=library, basis=basis, entries=entries, selection=selection,
        selected=selection_proposal, proposal=proposal, plan=plan, route=route)


def assignment(f, scope=None):
    return build_writer_assignment(f.basis, f.selection, f.entries, f.selected,
        plan_proposal=f.proposal, prepared_plan=f.plan, publication_scope=scope or {})


def test_selected_opening_access_and_current_unknown_survive_without_partition_archive(tmp_path):
    f = zone_inputs(tmp_path)
    entry = f.entries.story_decisions.groups[0].entries[0]
    entry.prerequisite_dispositions = [EntryPrerequisite(target_url="https://warcraft.wiki.gg/wiki/The_First_Call",
        disposition="mandatory", story_relation="external", evidence_ids=entry.principal_evidence_ids,
        reason="The known condition applies; do not describe unrestricted access.")]
    # Reparse typed unit input. Upstream qualification is tested independently;
    # this test checks that exporting its meaning cannot erase the condition.
    f.entries = replace(f.entries, story_decisions=StoryDecisionPayload.model_validate(f.entries.story_decisions.model_dump(mode="json")))
    before = f.entries.story_decisions.model_dump(mode="json")
    result = assignment(f)
    opening = result.context.invitations[0]
    assert opening.opening.prerequisite_dispositions[0].reason == entry.prerequisite_dispositions[0].reason
    assert opening.opening.title == entry.title and opening.opening.call_to_action == entry.call_to_action
    assert opening.significance_reason == f.entries.story_decisions.groups[0].significance_reason
    assert opening.map.target == f.selection.story_invitations[0].map_target
    assert result.context.current_questions == f.selected.questions
    assert not result.context.section_states[1].complete and result.context.inventory_gaps
    packet = result.packet()
    assert not {"candidate_inventory", "story_decisions", "map_resolutions", "selection_proposal"} & packet.keys()
    assert "private_provider_recipe" not in json.dumps(packet)
    assert f.entries.story_decisions.model_dump(mode="json") == before


def test_dependency_responsibility_excludes_unselected_joins_and_provider_recipe(tmp_path):
    f = zone_inputs(tmp_path)
    f.entries.story_decisions.groups[0].joins.append({"left": "quest-101", "right": "quest-102",
        "provenance": "semantic_interpretation", "evidence_ids": ["join-qualification-only"], "reason": "Host-only grouping proof"})
    f.entries.map_resolutions[f.route].evidence_ids.append("provider-receipt-only")
    result = assignment(f)
    assert "join-qualification-only" not in result.required_original_ids
    assert "provider-receipt-only" not in result.required_original_ids
    assert set(f.proposal.chapters[0].evidence_ids) <= result.required_original_ids
    assert set(f.entries.story_decisions.groups[0].entries[0].principal_evidence_ids) <= result.required_original_ids
    packed = select_guide_sources(f.library, offered_evidence_ids=f.basis.offered_evidence_ids,
        required_evidence_ids=result.required_original_ids)
    assert result.required_original_ids <= packet_original_records(packed).keys()


def test_actual_static_entry_scope_and_full_independent_opening_are_exported(tmp_path):
    f = zone_inputs(tmp_path)
    # Same shape as the existing qualified_entry_publication_scope host result;
    # its actual authority is checked upstream, not invented by this exporter.
    scope = {"entry_claim_scope_decisions": [{"retained_question": f.selected.questions[0].model_dump(mode="json"),
        "published_claim": "Static opening invitation", "excluded_precision": "Individual readiness remains unknown"}]}
    result = assignment(f, scope)
    assert result.packet()["publication_scope"] == scope
    assert result.packet()["independent_boundary"] == f.basis.boundary.model_dump(mode="json")
    assert result.packet()["brief"] == f.basis.brief.model_dump(mode="json")
    assert result.context.current_questions[0].resolution_or_null == "Keep unsupported personal readiness unknown."


def test_real_qualified_static_scope_keeps_unknown_without_resurrecting_omitted_duty(qualified):
    values, basis, entries, selection, questions = qualified
    authored = authoring_basis_with_entry_dispositions(basis, questions, entries=entries, selection=selection,
        library=values["library"], offered_evidence_ids=set(values["offered_evidence_ids"]))
    selected = SelectionProposal(landmarks=[], characters=[], questions=questions, coverage=[
        {"section": section, "complete": True, "evidence_ids": [next(iter(values["offered_evidence_ids"]))],
         "reason": "Current qualified opening is retained"} for section in ("landmarks", "story_invitations")])
    proposal, plan = plan_for(authored, selection, values["library"])
    result = build_writer_assignment(authored, selection, entries, selected, plan_proposal=proposal,
        prepared_plan=plan, publication_scope=authored.source_packet["publication_scope"])
    scope_packet = result.packet()["publication_scope"]["entry_claim_scope_decisions"][0]
    assert scope_packet["retained_question"] == questions[0].model_dump(mode="json")
    assert scope_packet["supported_public_opening"]["call_to_action"] == entries.story_cards[0].call_to_action.text
    assert scope_packet["excluded_precision"]
    assert questions[0].status == "open" and result.context.current_questions[0].status == "open"
    assert "Required opening" not in {omission.subject for omission in result.context.brief.omissions}
    assert "Mixed map precision" in {omission.subject for omission in result.context.brief.omissions}


def test_selected_landmark_keeps_significance_local_introduction_type_and_navigation(tmp_path):
    library, reads = source(tmp_path)
    site = candidate(reads, "capital city", name="Sunspire", scope={"depiction_key": "standing",
        "representation_refs": ["requested-zone-grove"], "applicability": "current",
        "evidence_ids": candidate(reads, "capital city", name="Sunspire").scope.evidence_ids,
        "qualification": "Its local capital role applies at the opening"},
        wiki_url="https://warcraft.wiki.gg/wiki/Sunspire", type_description="A capital city",
        local_relation="The valley's capital provides the region's civic centre")
    basis = basis_for(library, PageMetadata("zone-valley", "zone", "Observed Valley",
        "https://warcraft.wiki.gg/wiki/Observed_Valley"), candidates=[site])
    entries = entries_for(basis)
    selected = SelectionProposal(landmarks=[{"candidate_id": basis.inventory.candidates[0].id, "place_type": "city",
        "type_label": "Capital city", "type_evidence_ids": site.type_evidence_ids,
        "significance_evidence_ids": site.local_relation_evidence_ids, "significance_reason": "The capital anchors civic life"}],
        characters=[], questions=[], coverage=[{"section": s, "complete": True,
        "evidence_ids": site.identity_evidence_ids, "reason": "The selected local subjects are covered"}
        for s in ("landmarks", "story_invitations")])
    selection = finalize_selection(selected, basis=basis, entries=entries, library=library)
    proposal, plan = plan_for(basis, selection, library)
    result = build_writer_assignment(basis, selection, entries, selected,
        plan_proposal=proposal, prepared_plan=plan, publication_scope={})
    meaning = result.context.landmarks[0]
    assert meaning.significance_reason == selected.landmarks[0].significance_reason
    assert meaning.candidate.local_relation == site.local_relation
    assert meaning.candidate.type_description == site.type_description
    assert meaning.candidate.scope == site.scope and meaning.candidate.wiki_url == selection.landmarks[0].wiki_url
    assert set(site.local_relation_evidence_ids) <= result.required_original_ids


@pytest.mark.parametrize("change", ["missing_route", "wrong_faction", "wrong_selected_card"])
def test_selected_opening_cannot_be_replaced_by_another_route(tmp_path, change):
    f = zone_inputs(tmp_path)
    if change == "missing_route":
        f.entries = replace(f.entries, map_resolutions={})
    elif change == "wrong_faction":
        f.entries.story_decisions.groups[0].entries[0].faction = "horde"
    else:
        f.entries.story_cards[0].entry_ref = "quest-104"
    with pytest.raises(ValueError, match="qualified"):
        assignment(f)


def test_instance_presence_relationship_and_disclosure_meaning_survive(tmp_path):
    payload, options = cast_setup(tmp_path, count=2, first_later_created=True)
    actor = payload.actors[0]
    actor.presence_kind = "later_created"
    actor.roles = []
    actor.no_badge_reason = "Not active at the opening; do not invent an initial relationship"
    actor.no_badge_evidence_ids = list(actor.presence_evidence_ids)
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = list(actor.presence_evidence_ids)
    actor.disclosure_basis = "explicit_presence_secret"
    cast = finalize_cast_research(payload, **options)
    library = options["library"]
    basis = basis_for(library, PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-grove"),
        depiction="opening", representation="retail-citadel")
    entries = entries_for(basis, cast=cast)
    selected = SelectionProposal.model_validate({"landmarks": [],
        "characters": [{"actor_id": actor.id, "safe_default_name": None, "default_name_evidence_ids": []} for actor in cast.actors],
        "coverage": [{"section": "characters", "complete": True, "evidence_ids": [next(iter(library._records))],
                      "reason": "Both qualified actors retained"}], "questions": []})
    selection = finalize_selection(selected, basis=basis, entries=entries, library=library)
    proposal, plan = plan_for(basis, selection, library)
    result = build_writer_assignment(basis, selection, entries, selected,
        plan_proposal=proposal, prepared_plan=plan, publication_scope={})
    actor = result.context.characters[0]
    assert actor.presence_kind == "later_created" and actor.conditional_presence
    assert not actor.roles and actor.disclosure_basis == "explicit_presence_secret"
    assert selection.characters[0].default_identity is None
    assert actor.candidate.local_relation == cast.actors[0].proposal.candidate.local_relation
    assert set(actor.presence_evidence_ids) <= result.required_original_ids


def _public_obligations(basis, library):
    # Independently assessed synthetic inputs, not native producer admission.
    frame = basis.brief.depiction.model_copy(update={"local_situation": basis.boundary.entry_situation}, deep=True)
    brief = basis.brief.model_copy(update={"depiction": frame}, deep=True)
    basis = replace(basis, brief=brief, research=basis.research.model_copy(update={"brief": brief}, deep=True))
    assignment = build_public_selection_assignment(basis, library=library,
        source_owner_sha256="a" * 64, entry_owner_sha256="b" * 64)
    proposal = PublicSelectionProposal.model_validate({"decisions": [{"obligation_id": row.obligation_id,
        "decision": "retain", "public_meaning": {"statement": row.minimum_meaning, "section": "present",
            "necessary_context": [], "qualifications": row.required_qualifications, "evidence_ids": row.evidence_ids},
        "evidence_ids": row.evidence_ids, "reason": "The institutional meaning explains this place."}
        for row in assignment.obligations]})
    eid = next(iter(basis.offered_evidence_ids))
    assessment = PublicSelectionAssessment.model_validate({"proposal_sha256": digest(proposal.model_dump(mode="json")),
        "decisions": [{"obligation_id": row.obligation_id, "source_supported": True, "opening_safe": True,
            "necessary_meaning_preserved": True, "context_and_qualification_preserved": True,
            "evidence_ids": [eid], "reason": "Independent original assessment."} for row in proposal.decisions],
        "no_missing_important_meaning": True, "source_authorities_compatible": True,
        "findings": [], "evidence_ids": [eid], "disposition": "pass"})
    records = {row["evidence_id"]: row for row in assignment.source_records}
    values = dict(assignment=assignment, library=library, proposer_originals=records, assessor_originals=records)
    selected = freeze_public_selection(proposal, assessment, **values)
    return basis, effective_public_obligations(selected, **values)


@pytest.mark.parametrize("genuine_magic", [False, True])
def test_v2_actual_writer_packet_excludes_private_availability_and_keeps_world_facts(tmp_path, genuine_magic):
    original = ("<p>Guard 1 is a guardian spirit in Observed Citadel and an ally to both Alliance and Horde. "
        + ("The enchanted bell makes the spirit perceptible at dawn." if genuine_magic else
           "The guardian becomes available after completing the introductory quest.") + "</p>")
    payload, options = cast_setup(tmp_path, count=1, first_presence=original)
    actor = payload.actors[0]
    actor.presence_kind = "spirit"
    actor.presence_description = "PRIVATE AVAILABILITY: technical activation condition, not public lore"
    actor.conditional_presence = True
    actor.conditional_presence_evidence_ids = list(actor.presence_evidence_ids)
    actor.candidate.metadata = [CandidateMetadata(field="availability-note", value="PRIVATE METADATA: activation",
        evidence_ids=list(actor.presence_evidence_ids))]
    actor.candidate.uncertainties = ["PRIVATE UNCERTAINTY: an unread activation requirement"]
    # Typed reparsing preserves the same producer contract as production.
    actor = type(actor).model_validate(actor.model_dump(mode="json"))
    if genuine_magic:
        actor.candidate.local_relation = "The enchanted bell makes this guardian spirit perceptible at dawn."
    payload.actors[0] = actor
    cast = finalize_cast_research(payload, **options)
    library = options["library"]
    basis = basis_for(library, PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-grove"),
        depiction="opening", representation="retail-citadel")
    basis, effective = _public_obligations(basis, library)
    entries = entries_for(basis, cast=cast)
    selected = SelectionProposal.model_validate({"landmarks": [],
        "characters": [{"actor_id": row.id, "safe_default_name": None, "default_name_evidence_ids": []} for row in cast.actors],
        "coverage": [{"section": "characters", "complete": True, "evidence_ids": [next(iter(library._records))],
                      "reason": "Qualified current guardian retained"}], "questions": []})
    selection = finalize_selection(selected, basis=basis, entries=entries, library=library)
    proposal, plan = plan_for(basis, selection, library)
    before = cast.model_dump(mode="json")
    assignment = build_writer_assignment(basis, selection, entries, selected, plan_proposal=proposal,
        prepared_plan=plan, publication_scope={}, projection_version="v2", effective_public_obligations=effective)
    packet = assignment.packet()
    character = packet["writer_context"]["characters"][0]
    assert packet["writer_context"]["schema_version"] == "guide_writer_context.v2"
    assert character["actual_form"] == "spirit" and character["roles"][0]["relationship"] == "ally"
    assert not {"conditional_presence", "conditional_presence_evidence_ids", "presence_description"} & character.keys()
    assert "PRIVATE" not in json.dumps(packet)
    assert character["candidate"]["local_relation"] == actor.candidate.local_relation
    assert ("perceptible at dawn" in json.dumps(packet)) is genuine_magic
    assert assignment.context.brief == effective.public_brief
    assert packet["writer_context"]["effective_public_obligations"]["selection_sha256"] == effective.selection_sha256
    assert cast.model_dump(mode="json") == before
    # The historical projection still reads the original contract unchanged.
    historical = build_writer_assignment(basis, selection, entries, selected, plan_proposal=proposal,
        prepared_plan=plan, publication_scope={})
    assert historical.context.characters[0].conditional_presence
    assert historical.context.characters[0].presence_description == actor.presence_description


def test_actual_wpl03_control_keeps_all_476_originals_and_context(tmp_path):
    root = Path(__file__).resolve().parents[1]
    run = root / "artifacts/runs/research-codex-owner-handoff-20261124-wpl-authorized-continuation-03"
    if not run.exists():
        pytest.skip("Actual saved WPL03 diagnostic is local")
    manifest = json.loads((run / "run-manifest.json").read_bytes())
    # Parse typed saved values only. This is a CONTROL size/meaning check, not
    # cold producer verification and never a serialized-capability shortcut.
    state = GuideOwnerInputState.model_validate_json((run / manifest["guide_owner_input_states"]["zone-western-plaguelands"]).read_bytes())
    editorial = run / "editorial/zone-western-plaguelands"
    old = json.loads(json.loads((editorial / "guide-draft-0-failed.json").read_bytes())["history"][0]["content"])
    basis = replace(state.basis, brief=PageBriefPayload.model_validate(old["brief"]))
    selected = GuideSelection.model_validate(old["guide_selection"])
    plan = PreparedGuidePlan.model_validate(old["prepared_plan"])
    proposal = PlanProposal.model_validate(json.loads((editorial / "guide-plan-0.json").read_bytes())["payload"])
    result = build_writer_assignment(basis, selected, state.entries, state.selection_proposal,
        plan_proposal=proposal, prepared_plan=plan, publication_scope=old.get("publication_scope", {}))
    preserved = {key: deepcopy(old[key]) for key in ("source_records", "source_selection", "approved_lore_targets", "writer_metadata_audit")}
    packet = {**result.packet(), **preserved, "guide_selection": selected.model_dump(mode="json"),
        "prepared_plan": plan.model_dump(mode="json"), "planned_field_evidence_paths": planned_field_evidence_paths(selected, plan)}
    assert len(packet_original_records(packet)) == 476
    assert packet_original_records(packet) == packet_original_records(old)
    assert canonical_bytes(packet["source_records"]) == canonical_bytes(old["source_records"])
    assert packet["approved_lore_targets"] == old["approved_lore_targets"]
    assert len(result.context.landmarks) == 11 and len(result.context.invitations) == 5
    assert result.context.current_questions == state.selection_proposal.questions
    assert result.required_original_ids <= packet_original_records(packet).keys()
    frozen = manifest["frozen"]
    client = SimpleNamespace(**{key: frozen["client"][key] for key in ("model", "reasoning_effort", "service_tier", "max_output_tokens")})
    shell = SimpleNamespace(config=ResearchConfiguration.from_record(frozen["configuration"]), client=client)
    tool = {"type": "function", "name": "submit_guide_draft", "strict": True,
        "description": "Submit the complete validated semantic artifact and end this phase.", "parameters": schema_for_model(AuthorDraftPayload)}
    body = _Run.request_body(shell, POLICY + WRITE_INSTRUCTION + WRITER_CONTEXT_INSTRUCTION,
        [{"role": "user", "content": canonical_bytes(packet).decode()}], [tool], terminal="submit_guide_draft")
    estimate = CodexInputCounter(CodexTokenEstimate(client.model))(body)
    assert estimate < frozen["client"]["max_input_tokens"]
    (tmp_path / "control-measurement.json").write_bytes(canonical_bytes({"classification": "saved_typed_values_control_not_cold_qualification",
        "originals_unchanged": 476, "required_semantic_ids": len(result.required_original_ids), "complete_request_estimate": estimate,
        "new_calls": 0, "new_imports": 0}))
