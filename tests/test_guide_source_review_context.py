"""Independent review keeps all decisions while receiving its own originals."""
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_guide_authoring import draft_for, plain_page
from test_guide_authoring import plan_for as prepared_plan_for
from test_guide_authoring import sources as original_sources
from test_guide_cast import published
from test_guide_cast_rank_coverage import pending_setup
from test_guide_entries import basis_for, entries_for
from test_guide_review import ReviewRun
from test_guide_writer_context import zone_inputs

from pipeline.ai.codex_research_client import CodexInputCounter
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    BoundAuthorProse,
    LinkRepairPayload,
    LoreLinkOccurrence,
    PlanProposal,
    PreparedDraft,
    PreparedGuidePlan,
    bind_author_prose,
    finalize_bound_links,
    finalize_link_repair,
)
from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import SelectionProposal
from pipeline.research.guide_owner_inputs import GuideOwnerInputState
from pipeline.research.guide_review import (
    SOURCE_CONTEXT_INSTRUCTION,
    SOURCE_INSTRUCTION,
    GuideSourceReview,
    _references_only,
    guide_review_views,
    review_guide,
    source_review_packet_projection,
)
from pipeline.research.guide_source_review_context import build_source_review_assignment
from pipeline.research.models import (
    BoundaryCheckPayload,
    PageBriefPayload,
    schema_for_model,
    validate_evidence_references,
)
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import canonical_bytes
from pipeline.research.stage import ResearchConfiguration, _Run


def fixture(tmp_path):
    f = zone_inputs(tmp_path)
    page = plain_page("zone")
    page.zone_id = f.selection.page_id
    page.landmarks = []
    page.story_invitations = [card.model_copy(deep=True) for card in f.entries.story_cards]
    page.name, page.wiki_url = f.selection.name, f.selection.wiki_url
    for chapter, planned in zip(page.history_sections, f.plan.plan.chapters, strict=True):
        chapter.id = planned.id
    eid = next(iter(f.basis.offered_evidence_ids))
    draft = draft_for(page, eid)
    bound = bind_author_prose(draft, prepared_plan=f.plan, selection=f.selection, library=f.library,
        offered_evidence_ids=f.basis.offered_evidence_ids, lore_targets=[])
    prepared = finalize_bound_links(bound, [], library=f.library)
    f.bound, f.prepared, f.eid = bound, prepared, eid
    return f


def assignment(f):
    return build_source_review_assignment(basis=f.basis, selection=f.selection, prepared_plan=f.plan,
        bound_prose=f.bound, prepared_draft=f.prepared, plan_proposal=f.proposal,
        entries=f.entries, selection_proposal=f.selected, publication_scope={})


def test_full_grouping_exclusions_alternatives_and_current_questions_remain_independent(tmp_path):
    f = fixture(tmp_path)
    group = f.entries.story_decisions.groups[0]
    group.entries.append(group.entries[0].model_copy(update={"route_key": "later-route", "kind": "later_join"}))
    result = assignment(f)
    assert result.context.story_decisions == f.entries.story_decisions
    assert result.context.story_decisions.groups[0].entries[-1].kind == "later_join"
    assert result.context.map_resolutions == f.entries.map_resolutions
    assert result.context.selection_proposal == f.selected
    assert result.context.selection_proposal.questions[0].status == "open"
    assert result.host_audit["original_field_sources"]
    assert result.host_audit["native_field_evidence"] == [row.model_dump(mode="json") for row in f.bound.draft.field_evidence]
    assert "source_refs" not in result.chapter_plan["plan"]["chapters"][0]
    assert result.chapter_plan["plan"]["chapters"][0]["source_evidence_ids"] == f.proposal.chapters[0].evidence_ids


def test_field_mapping_is_exact_native_binding_and_cannot_hide_a_changed_manuscript(tmp_path):
    f = fixture(tmp_path)
    result = assignment(f)
    assert result.field_original_ids["/at_a_glance/text"] == tuple(f.bound.draft.field_evidence[0].evidence_ids)
    f.prepared.page.at_a_glance.text += " A different unsupported claim."
    with pytest.raises(ValueError, match="bound manuscript"):
        assignment(f)


def test_shared_review_consumer_delivers_independent_dependencies_and_keeps_six_views(tmp_path):
    f = fixture(tmp_path)
    run = ReviewRun(f.eid)
    run.library = f.library
    run.config = SimpleNamespace(editorial_input_target=40000)
    result = review_guide(run, prepared_draft=f.prepared, selection=f.selection, prepared_plan=f.plan,
        basis=f.basis, cast=None, bound_prose=f.bound, plan_proposal=f.proposal, entries=f.entries,
        selection_proposal=f.selected)
    packet = run.calls[0][2]
    assert packet["story_context"]["story_decisions"] == _references_only(f.entries.story_decisions.model_dump(mode="json"))
    assert "writer_evidence_ids" in packet["authored_fields"][0]
    assert "source_pointer_definitions" not in packet
    assert "omitted_evidence_ids" not in packet["source_selection"]
    assert result.views == guide_review_views(f.prepared.page)
    assert len(run.calls) == 7
    audit = run.saved["editorial/zone-grove/guide-review-0-source-metadata-audit.json"]
    assert audit["assignment"]["original_field_sources"]
    assert audit["source_selection"]["omitted_evidence_ids"] is not None
    assert set(assignment(f).required_original_ids) <= packet_original_records(packet).keys()


def test_native_plan_evidence_cannot_be_relabelled_by_the_consumer(tmp_path):
    f = fixture(tmp_path)
    run = ReviewRun(f.eid)
    run.library = f.library
    run.config = SimpleNamespace(editorial_input_target=40000)
    proposal = f.proposal.model_copy(deep=True)
    proposal.chapters[0].evidence_ids = ["not-actually-delivered"]
    with pytest.raises(ValueError, match="not delivered"):
        review_guide(run, prepared_draft=f.prepared, selection=f.selection, prepared_plan=f.plan,
            basis=f.basis, bound_prose=f.bound, plan_proposal=proposal, entries=f.entries,
            selection_proposal=f.selected)
    assert not run.calls


@pytest.mark.parametrize("repair", [False, True])
def test_only_actual_compiled_label_witnesses_become_required_even_when_native_ids_empty(tmp_path, repair):
    library, units = original_sources(tmp_path,
        extra_html="<p>The river wardens guard these woods and tend the woodland.</p>")
    prose_id, label_id, unused_id = units[-1]["evidence_id"], units[0]["evidence_id"], units[1]["evidence_id"]
    page = plain_page("zone")
    page.landmarks, page.story_invitations = [], []
    page.at_a_glance.text = "The river wardens guard these woods."
    selection, plan, proposal = prepared_plan_for(page, library, [units[-1]], mode="core_prose_diagnostic")
    basis = basis_for(library, PageMetadata(page.zone_id, "zone", page.name, page.wiki_url))

    def prose_proof(value):
        if isinstance(value, dict):
            return {key: [prose_id] if key.endswith("evidence_ids") and isinstance(item, list) and item else prose_proof(item)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [prose_proof(item) for item in value]
        return value

    basis = replace(basis, brief=PageBriefPayload.model_validate(prose_proof(basis.brief.model_dump(mode="json"))),
        boundary=BoundaryCheckPayload.model_validate(prose_proof(basis.boundary.model_dump(mode="json"))))
    targets = [ApprovedLoreTarget(id="wardens", wiki_url="https://warcraft.wiki.gg/wiki/River_wardens",
        evidence_ids=[label_id], labels=["river wardens"]),
        ApprovedLoreTarget(id="unused", wiki_url="https://warcraft.wiki.gg/wiki/Watcher_(east)",
        evidence_ids=[unused_id], labels=["Watcher"])]
    chosen = LoreLinkOccurrence(field_path="/at_a_glance/text", exact_phrase="river wardens",
        target_id="wardens", context_evidence_ids=[])
    raw = draft_for(page, prose_id, [chosen.model_copy(update={"target_id": "invalid-native-target"}) if repair else chosen])
    bound = bind_author_prose(raw, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=targets)
    prepared = (finalize_link_repair(bound, LinkRepairPayload(bound_prose_sha256=bound.bound_prose_sha256,
        lore_links=[chosen]), library=library) if repair else finalize_bound_links(bound, raw.lore_links, library=library))
    assert bound.draft.lore_links[0].context_evidence_ids == []
    assert prepared.link_assembly.original_proposals[0].context_evidence_ids == []
    assert prepared.link_assembly.assembled_proposals[0].context_evidence_ids == [label_id]
    result = build_source_review_assignment(basis=basis, selection=selection, prepared_plan=plan,
        bound_prose=bound, prepared_draft=prepared, plan_proposal=proposal, entries=None,
        selection_proposal=None, publication_scope={})
    assert label_id in result.required_original_ids
    assert prose_id in result.required_original_ids
    assert unused_id not in result.required_original_ids


def test_full_cast_floor_roles_disclosure_and_pending_questions_are_not_selected_only(tmp_path):
    payload, options = pending_setup(tmp_path, first_later_created=True)
    actor = payload.actors[0]
    actor.presence_kind = "later_created"
    actor.conditional_presence = True
    actor.conditional_presence_evidence_ids = list(actor.presence_evidence_ids)
    actor.roles = []
    actor.no_badge_reason = "No opening relationship for this later-created actor"
    actor.no_badge_evidence_ids = list(actor.presence_evidence_ids)
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = list(actor.presence_evidence_ids)
    actor.disclosure_basis = "explicit_presence_secret"
    cast = finalize_cast_research(payload, **options)
    library = options["library"]
    page, _ = published(cast)
    page.history_sections.append(page.history_sections[0].model_copy(update={"id": "later-setting"}))
    selection, plan, proposal = prepared_plan_for(page, library, list(library._records.values()))
    basis = basis_for(library, PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley"),
        depiction="opening", representation="retail-citadel")
    entries = entries_for(basis, cast=cast)
    selected = SelectionProposal(landmarks=[], characters=[], questions=options["source_questions"], coverage=[])
    raw = draft_for(page, next(iter(library._records)))
    bound = bind_author_prose(raw, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=basis.offered_evidence_ids, lore_targets=[])
    prepared = finalize_bound_links(bound, [], library=library)
    result = build_source_review_assignment(basis=basis, selection=selection, prepared_plan=plan,
        bound_prose=bound, prepared_draft=prepared, plan_proposal=proposal, entries=entries,
        selection_proposal=selected, publication_scope={})
    view = result.context.independent_cast
    assert len(view.rows) == len(cast.rows) and len(view.actors) == len(cast.actors)
    assert [row.proposal for row in view.rows] == [row.proposal for row in cast.rows]
    assert [actor.proposal for actor in view.actors] == [actor.proposal for actor in cast.actors]
    assert view.required_roster_keys == cast.required_roster_keys
    assert view.actors[0].proposal.disclosure.presence_is_spoiler
    assert view.actors[0].proposal.roles == []
    assert view.pending_rank_coverage[0].original_questions == cast.pending_rank_coverage[0].original_questions
    assert result.host_audit["full_cast"] == cast.model_dump(mode="json")


def test_actual04_control_preserves312_originals_and_three_complete_displays(tmp_path):
    root = Path(__file__).resolve().parents[1]
    run = root / "artifacts/runs/research-codex-owner-handoff-20261124-wpl-authorized-continuation-04"
    if not run.exists():
        pytest.skip("Actual linked WPL04 data is local")
    parent = run.with_name("research-codex-owner-handoff-20261124-wpl-authorized-continuation-03")
    manifest = json.loads((run / "run-manifest.json").read_bytes())
    state = GuideOwnerInputState.model_validate_json((run / manifest["guide_owner_input_states"]["zone-western-plaguelands"]).read_bytes())
    editorial = run / "editorial/zone-western-plaguelands"
    old = json.loads((editorial / "guide-review-0-source-failed.json").read_bytes())["phase_packet"]
    basis = replace(state.basis, brief=PageBriefPayload.model_validate(old["checked_basis"]["brief"]))
    bound = BoundAuthorProse.model_validate_json((editorial / "guide-bound-prose-0.json").read_bytes())
    prepared = PreparedDraft.model_validate_json((run / "guides/zone-western-plaguelands/revision-0/prepared-draft.json").read_bytes())
    plan = PreparedGuidePlan.model_validate_json((parent / "editorial/zone-western-plaguelands/prepared-guide-plan.json").read_bytes())
    proposal = PlanProposal.model_validate(json.loads((parent / "editorial/zone-western-plaguelands/guide-plan-0.json").read_bytes())["payload"])
    result = build_source_review_assignment(basis=basis, selection=state.selection, prepared_plan=plan,
        bound_prose=bound, prepared_draft=prepared, plan_proposal=proposal, entries=state.entries,
        selection_proposal=state.selection_proposal, publication_scope=old.get("publication_scope", {}))
    packet = deepcopy(old)
    packet.pop("source_pointer_definitions")
    packet.pop("source_review_metadata_audit")
    packet["story_context"] = _references_only(result.context.model_dump(mode="json"))
    packet["independent_cast"] = packet["story_context"].pop("independent_cast")
    packet["chapter_plan"] = result.chapter_plan
    packet["authored_fields"] = [{"key": row["key"], "field_path": row["field_path"], "text": row["text"],
        "writer_evidence_ids": list(result.field_original_ids[row["field_path"]])} for row in old["authored_fields"]]
    projected, audit = source_review_packet_projection(packet, audit_path="editorial/control-source-audit.json",
        assignment_audit=result.host_audit)
    assert packet_original_records(projected) == packet_original_records(old)
    assert len(packet_original_records(projected)) == 312
    assert canonical_bytes(projected["source_records"]) == canonical_bytes(old["source_records"])
    assert projected["public_page"] == old["public_page"]
    assert projected["projections"] == old["projections"] and len(projected["projections"]) == 6
    assert projected["projection_displays"] == old["projection_displays"] and len(projected["projection_displays"]) == 3
    assert result.context.story_decisions == state.entries.story_decisions
    inventory = state.entries.candidate_inventory or basis.inventory
    assert [row.proposal for row in result.context.candidate_inventory.candidates] == [row.proposal for row in inventory.candidates]
    assert [row.proposal for row in result.context.candidate_inventory.coverage] == [row.proposal for row in inventory.coverage]
    assert result.context.map_resolutions == state.entries.map_resolutions
    not_delivered = result.required_original_ids - packet_original_records(projected).keys()
    assert not_delivered  # CONTROL does not claim the ordinary dependency set was delivered.
    from test_guide_review import source_answer
    proposed = source_answer(projected, next(iter(not_delivered)))
    with pytest.raises(ValueError, match="Unknown evidence IDs"):
        validate_evidence_references(GuideSourceReview.model_validate(proposed), set(packet_original_records(projected)))
    assert audit["assignment"]["original_field_sources"]
    client = SimpleNamespace(**{key: manifest["frozen"]["client"][key] for key in ("model", "reasoning_effort", "service_tier", "max_output_tokens")})
    shell = SimpleNamespace(config=ResearchConfiguration.from_record(manifest["frozen"]["configuration"]), client=client)
    terminal = {"type": "function", "name": "submit_guide_source_review", "strict": True,
        "description": "Submit the complete validated semantic artifact and end this phase.", "parameters": schema_for_model(GuideSourceReview)}
    body = _Run.request_body(shell, SOURCE_INSTRUCTION + SOURCE_CONTEXT_INSTRUCTION,
        [{"role": "user", "content": canonical_bytes(projected).decode()}], [terminal], terminal=terminal["name"])
    estimate = CodexInputCounter(CodexTokenEstimate(client.model))(body)
    assert estimate < manifest["frozen"]["client"]["max_input_tokens"]
    (tmp_path / "source-review-control.json").write_bytes(canonical_bytes({"classification": "typed_saved_data_CONTROL_not_cold_qualification",
        "original_records_unchanged": 312, "complete_distinct_displays_unchanged": 3,
        "ordinary_required_ids_not_CONTROL_source_set": len(result.required_original_ids),
        "complete_terminal_request_estimate": estimate, "new_calls": 0, "new_imports": 0}))
