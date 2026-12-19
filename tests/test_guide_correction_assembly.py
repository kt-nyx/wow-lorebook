"""Targeted responses assemble protected work through real binder/compiler checks."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_guide_authoring import draft_for, plan_for
from test_guide_correction_authoring import authoring_fixture, refinalize, reuse

from pipeline.research.guide_authoring import (
    LinkRepairPayload,
    LoreLinkOccurrence,
    WriterGap,
    bind_author_prose,
    finalize_bound_links,
    selection_from_page,
)
from pipeline.research.guide_correction_assembly import (
    TargetedCorrectionProblem,
    assemble_correction_output,
    extract_correction_output,
    freeze_structural_delta,
)
from pipeline.research.guide_correction_authoring import (
    AuthorizedCardEdit,
    reindex_authoring_metadata,
)
from pipeline.research.guide_correction_output import (
    AuthorizedGapUpdate,
    CardChangePermission,
    CorrectionOutputV1,
    GapEditPermission,
    TargetedAuthoringPolicyV2,
    UpdatedCardOutput,
)
from pipeline.research.guide_entries import GuideEntries
from pipeline.research.guide_maps import MapResolution
from pipeline.research.guide_stories import (
    EntryPrerequisite,
    QuestObservation,
    StoryDecisionPayload,
    story_family_id,
)
from pipeline.research.models import Question
from pipeline.research.runtime import digest


def entries_for(cards, eid, *, shared_group=False):
    quests = [QuestObservation(key=card.entry_ref, quest_id=None, title=card.title,
        wiki_url="https://warcraft.wiki.gg/wiki/" + card.entry_ref, document_id="fixture-document", evidence_ids=[eid],
        faction=card.faction, faction_evidence_ids=[eid], headings=[], relations=[], giver_text=None,
        giver_evidence_ids=[], field_evidence={}, gaps=[]) for card in cards]
    groups, maps = [], {}
    batches = [list(zip(cards, quests))] if shared_group and cards else [[pair] for pair in zip(cards, quests)]
    for batch in batches:
        anchor = batch[0][1]
        family = story_family_id("zone-greenwood", anchor)
        group = {"key": "group-" + anchor.key, "identity_anchor_quest_key": anchor.key,
            "member_quest_keys": [quest.key for _, quest in batch], "disposition": "major",
            "significance_reason": "The local concern shapes this place.", "evidence_ids": [eid], "joins": [],
            "entries": [], "gaps": []}
        for card, quest in batch:
            card.story_family_id = family
            route = "route-" + quest.key
            group["entries"].append({"route_key": route, "quest_key": quest.key, "kind": "principal",
                "faction": card.faction, "principal_evidence_ids": [eid], "reason": "A qualified opening.",
                "title": card.title, "call_to_action": card.call_to_action.text, "safe_surface_evidence_ids": [eid]})
            maps[family + "-" + route] = MapResolution(status="resolved", target=card.map_target,
                gaps=[], catalog_build="fixture", catalog_sha256="a" * 64, evidence_ids=[eid],
                faction=card.faction, giver_name=card.giver_name)
        groups.append(group)
    return GuideEntries(cast=None, story_decisions=StoryDecisionPayload.model_validate({"groups": groups,
        "omissions": [], "pair_decisions": [], "source_gaps": []}), story_cards=tuple(cards),
        map_resolutions=maps, quests=tuple(quests), offered_evidence_ids=frozenset({eid}),
        offered_documents=frozenset({"fixture-document"}), source_packet={}, phase_paths=(), gaps=())


def fixture(tmp_path, *, repaired=False, two_notes=True, multi_route=False):
    f = authoring_fixture(tmp_path)
    eid = f.units[0]["evidence_id"]
    page = f.prior.page.model_copy(deep=True)
    old_a = page.story_invitations[0]
    old_a.id, old_a.entry_ref, old_a.entry_variant_id = "old-a", "quest-old-a", "variant-old-a"
    old_b = old_a.model_copy(deep=True)
    old_b.id, old_b.entry_ref, old_b.entry_variant_id = "old-b", "quest-old-b", "variant-old-b"
    page.story_invitations = [old_b, old_a]
    parent_entries = entries_for(page.story_invitations, eid)
    added = []
    for key, faction in (("new-a", "alliance"), ("new-b", "horde")):
        card = old_a.model_copy(deep=True)
        card.id, card.entry_ref, card.entry_variant_id = key, "quest-" + key, "variant-" + key
        card.faction, card.title = faction, "The wardens need help"
        card.call_to_action.text = "Help the river wardens guard the woodland."
        added.append(card)
    added_entries = entries_for(added, eid, shared_group=multi_route)
    entries = replace(added_entries, story_cards=(*parent_entries.story_cards, *added_entries.story_cards),
        quests=(*parent_entries.quests, *added_entries.quests),
        story_decisions=added_entries.story_decisions.model_copy(update={
            "groups": [*parent_entries.story_decisions.groups, *added_entries.story_decisions.groups]}),
        map_resolutions={**parent_entries.map_resolutions, **added_entries.map_resolutions})
    links = [LoreLinkOccurrence(field_path="/story_invitations/1/call_to_action/text", exact_phrase="river wardens",
        target_id="invalid-old-target" if repaired else "river-wardens", target_uri=f.targets[0].wiki_url)]
    prior = draft_for(page, eid, links)
    questions = []
    if two_notes:
        for index, card in enumerate(added):
            key = "owned-note-" + str(index)
            prior.writer_gaps.append(WriterGap(key=key, field_path="/story_invitations",
                explanation="An initial invitation remains unverified; its prerequisites remain open.", material=True,
                evidence_ids=[eid]))
            questions.append(Question(key=key, question="Which prerequisites remain?", affected_keys=[card.entry_ref],
                material=True, status="open", evidence_ids=[eid], next_discriminating_source_or_null=None,
                resolution_or_null=None))
        prior.writer_gaps.append(WriterGap(key="unrelated-note", field_path="/story_invitations",
            explanation="An unrelated requirement remains open.", material=True, evidence_ids=[eid]))
    f.prior = prior
    # Parent selection order can legitimately differ from protected page order.
    f.parent_selection = selection_from_page(page, inventory_complete=True)
    f.parent_selection.story_invitations.reverse()
    _, f.parent_plan, f.proposal = plan_for(page, f.library, f.units, selection=f.parent_selection)
    f.accounts = [key for chapter in f.proposal.chapters for key in chapter.account_keys]
    f.bound = bind_author_prose(prior, prepared_plan=f.parent_plan, selection=f.parent_selection, library=f.library,
        offered_evidence_ids=set(f.library._records), lore_targets=f.targets, source_packet=f.packet)
    repair = LinkRepairPayload(bound_prose_sha256=f.bound.bound_prose_sha256,
        lore_links=[links[0].model_copy(update={"target_id": "river-wardens"})]) if repaired else None
    prepared = finalize_bound_links(f.bound, repair.lore_links if repair else links, library=f.library)
    selected_page = page.model_copy(deep=True)
    selected_page.story_invitations = [old_a, old_b, *added]
    selection = selection_from_page(selected_page, inventory_complete=True)
    plan = refinalize(f, selection)
    edits = [AuthorizedCardEdit(collection="story_invitations", card_id=card.id, action="added") for card in added]
    policy = TargetedAuthoringPolicyV2.model_validate({"prior_draft_sha256": digest(prior.model_dump(mode="json")),
        "parent_selection_sha256": digest(f.parent_selection.model_dump(mode="json")), "owner": "entries",
        "authoring_approval_raw_sha256": "a" * 64,
        "card_permissions": [{"owner_key": card.entry_ref, "collection": "story_invitations", "actions": ["added"]}
            for card in added],
        "gap_permissions": [{"prior_gap_key": gap.key, "prior_gap_sha256": digest(gap.model_dump(mode="json")),
            "question_key": gap.key, "collection": "story_invitations", "allow_relocation": True}
            for gap in prior.writer_gaps if gap.key != "unrelated-note"]})
    value = SimpleNamespace(f=f, prior=prior, selection=selection, plan=plan, edits=edits, policy=policy,
        parent_entries=parent_entries, entries=entries, questions=questions, prepared=prepared, repair=repair, added=added)
    value.delta = freeze(value)
    candidate_page = page.model_copy(deep=True)
    candidate_page.story_invitations = [old_a, added[0], old_b, added[1]]
    moved = reindex_authoring_metadata(prior, candidate_page)
    candidate = draft_for(candidate_page, eid, moved.lore_links)
    candidate.writer_gaps = moved.writer_gaps
    for allowance in value.delta.gap_allowances:
        gap = next(row for row in candidate.writer_gaps if row.key == allowance.prior_gap_key)
        gap.explanation = "A qualified invitation now exists; its prerequisites remain open."
        gap.field_path = "/story_invitations/" + str(next(i for i, card in enumerate(candidate_page.story_invitations)
            if card.id == allowance.card_id))
    candidate.lore_links += [LoreLinkOccurrence(field_path=f"/story_invitations/{index}/call_to_action/text",
        exact_phrase="river wardens", target_id="river-wardens") for index in (1, 3)]
    value.output = extract_correction_output(candidate, prior_draft=prior, delta=value.delta)
    value.candidate = candidate
    return value


def freeze(f, **kwargs):
    return freeze_structural_delta(**{"policy": f.policy, "prior_draft": f.prior,
        "parent_selection": f.f.parent_selection, "selection": f.selection, "edits": f.edits,
        "owner_questions": f.questions, "parent_entries": f.parent_entries, "entries": f.entries, **kwargs})


def assemble(f, **kwargs):
    return assemble_correction_output(**{"output": f.output, "policy": f.policy, "delta": f.delta,
        "prior_bound": f.f.bound, "prior_prepared": f.prepared, "retained_link_repair": f.repair,
        "parent_selection": f.f.parent_selection, "selection": f.selection, "prepared_plan": f.plan,
        "owner_questions": f.questions, "parent_entries": f.parent_entries, "entries": f.entries,
        "library": f.f.library, "fresh_offered_evidence_ids": set(f.f.library._records),
        "retained_authorized_evidence_ids": set(f.f.library._records), "lore_targets": f.f.targets,
        "source_packet": f.f.packet, **kwargs})


@pytest.mark.parametrize("repaired", [False, True])
def test_two_cards_two_notes_preserve_old_order_proofs_raw_and_effective_links(tmp_path, repaired):
    f = fixture(tmp_path, repaired=repaired)
    before = deepcopy(f.prior.model_dump(mode="json"))
    result = assemble(f)
    assert [card.id for card in result.draft.page.story_invitations] == ["old-b", "old-a", "new-a", "new-b"]
    assert result.draft.page.history_sections == f.prior.page.history_sections
    assert result.draft.lore_links[0] == f.prior.lore_links[0]
    assert result.effective_lore_links[0].target_uri == f.prior.lore_links[0].target_uri
    assert result.effective_lore_links[0].target_id == "river-wardens"
    assert result.prepared.status != "links_pending"
    assert [gap.field_path for gap in result.draft.writer_gaps[:2]] == ["/story_invitations/2", "/story_invitations/3"]
    assert result.draft.writer_gaps[-1] == f.prior.writer_gaps[-1]
    assert all(gap.material for gap in result.draft.writer_gaps)
    assert f.prior.model_dump(mode="json") == before
    if repaired:
        assert f.repair.bound_prose_sha256 == f.f.bound.bound_prose_sha256
        assert result.bound.bound_prose_sha256 != f.repair.bound_prose_sha256


def test_saved_candidate_extraction_ignores_unrelated_copying_drift(tmp_path):
    f = fixture(tmp_path)
    candidate = f.candidate.model_copy(deep=True)
    candidate.page.history_sections[0].body.text += " Unrelated copied drift."
    candidate.lore_links[0].target_uri = None
    output = extract_correction_output(candidate, prior_draft=f.prior, delta=f.delta)
    result = assemble(f, output=output)
    assert result.draft.page.history_sections == f.prior.page.history_sections
    assert result.draft.lore_links[0].target_uri == f.prior.lore_links[0].target_uri


@pytest.mark.parametrize("fault", ["extra_card", "missing_card", "duplicate_card", "wrong_delta", "wrong_gap_card", "missing_gap"])
def test_partial_response_rejects_off_target_or_incomplete_edits(tmp_path, fault):
    f = fixture(tmp_path)
    output = f.output.model_copy(deep=True)
    if fault == "extra_card":
        output.card_outputs.append(output.card_outputs[0].model_copy(update={"card_id": "unapproved-card"}))
    elif fault == "missing_card":
        output.card_outputs.pop()
    elif fault == "duplicate_card":
        output.card_outputs.append(output.card_outputs[0])
    elif fault == "wrong_delta":
        output.structural_delta_sha256 = "0" * 64
    elif fault == "wrong_gap_card":
        output.gap_updates[0].card_id = output.gap_updates[1].card_id
    else:
        output.gap_updates.pop()
    with pytest.raises(ValueError):
        assemble(f, output=output)


@pytest.mark.parametrize("fault", ["stale_row", "wrong_question", "ambiguous_question", "stale_policy"])
def test_freeze_requires_exact_owned_question_and_old_row(tmp_path, fault):
    f = fixture(tmp_path)
    if fault == "stale_row":
        f.policy.gap_permissions[0].prior_gap_sha256 = "0" * 64
    elif fault == "wrong_question":
        f.questions[0].affected_keys = ["unrelated-scope"]
    elif fault == "ambiguous_question":
        f.questions[0].affected_keys = [card.entry_ref for card in f.added]
    else:
        f.policy.parent_selection_sha256 = "0" * 64
    with pytest.raises(ValueError):
        freeze(f)


def test_fresh_claim_cannot_borrow_retained_proof_from_full_binder_union(tmp_path):
    f = fixture(tmp_path)
    proof = f.output.card_outputs[0].field_evidence[0].evidence_ids[0]
    with pytest.raises(ValueError):
        assemble(f, fresh_offered_evidence_ids=set(f.f.library._records) - {proof})


def test_gap_wire_cannot_remove_demote_or_rename_warning(tmp_path):
    f = fixture(tmp_path)
    raw = f.output.gap_updates[0].model_dump(mode="json")
    for key, value in (("material", False), ("remove", True), ("key", "renamed")):
        with pytest.raises(ValidationError):
            AuthorizedGapUpdate.model_validate({**raw, key: value})


def test_invalid_new_link_keeps_safely_bound_pending_candidate(tmp_path):
    f = fixture(tmp_path)
    output = f.output.model_copy(deep=True)
    output.card_outputs[0].lore_links[0].target_id = "unknown-new-target"
    result = assemble(f, output=output)
    assert result.prepared.status == "links_pending"
    assert result.bound.draft == result.draft
    assert result.effective_lore_links[0].target_uri == f.prior.lore_links[0].target_uri


def test_removal_keeps_authenticated_old_group_scope_when_successor_loses_group(tmp_path):
    f = fixture(tmp_path, two_notes=False)
    removed = f.prior.page.story_invitations[0]
    selection = f.f.parent_selection.model_copy(deep=True)
    selection.story_invitations = [row for row in selection.story_invitations if row.id != removed.id]
    entries = entries_for([card.model_copy(deep=True) for card in f.prior.page.story_invitations if card.id != removed.id],
        f.f.units[0]["evidence_id"])
    scope = next(group.key for group in f.parent_entries.story_decisions.groups if group.identity_anchor_quest_key == removed.entry_ref)
    assert scope not in {group.key for group in entries.story_decisions.groups}
    policy = f.policy.model_copy(update={"card_permissions": [CardChangePermission(owner_key=scope,
        collection="story_invitations", actions=["removed"])], "gap_permissions": []}, deep=True)
    edits = [AuthorizedCardEdit(collection="story_invitations", card_id=removed.id, action="removed")]
    delta = freeze(f, policy=policy, selection=selection, entries=entries, edits=edits)
    output = CorrectionOutputV1(prior_draft_sha256=delta.prior_draft_sha256,
        structural_delta_sha256=digest(delta.model_dump(mode="json")), card_outputs=[], gap_updates=[])
    result = assemble(f, policy=policy, delta=delta, output=output, selection=selection, entries=entries,
        prepared_plan=refinalize(f.f, selection))
    assert [card.id for card in result.draft.page.story_invitations] == ["old-a"]
    with pytest.raises(TargetedCorrectionProblem):
        freeze(f, policy=policy, selection=selection, entries=entries, parent_entries=entries, edits=edits)


def test_orphan_warning_on_removed_card_returns_owner(tmp_path):
    f = fixture(tmp_path, two_notes=False)
    f.prior.writer_gaps.append(WriterGap(key="old-warning", field_path="/story_invitations/0",
        explanation="An unresolved prerequisite.", material=True, evidence_ids=[]))
    f.policy.prior_draft_sha256 = digest(f.prior.model_dump(mode="json"))
    selection = f.f.parent_selection.model_copy(deep=True)
    removed = selection.story_invitations.pop()
    f.policy.card_permissions = [f.policy.card_permissions[0].model_copy(update={"owner_key": removed.entry_ref, "actions": ["removed"]})]
    with pytest.raises(TargetedCorrectionProblem, match="orphan"):
        freeze(f, selection=selection, edits=[AuthorizedCardEdit(collection="story_invitations", card_id=removed.id, action="removed")])


def test_binding_only_host_parent_reuses_old_repair_without_restamping(tmp_path):
    f = fixture(tmp_path, repaired=True)
    rebound = reuse(f.f, f.f.parent_selection, retained_link_repair=f.repair)
    # A genuine host wrapper change must still preserve the exact old repair identity.
    result = assemble(f, prior_bound=rebound.bound, prior_prepared=rebound.prepared,
        retained_link_derivation=rebound.receipt)
    assert result.prepared.status != "links_pending"
    assert result.effective_link_derivation.retained_derivation_sha256 == digest(rebound.receipt.model_dump(mode="json"))


@pytest.mark.parametrize("fault", ["bound", "proposals"])
def test_retained_repair_must_reproduce_exact_original_bound_and_prepared(tmp_path, fault):
    f = fixture(tmp_path, repaired=True)
    repair = f.repair.model_copy(deep=True)
    if fault == "bound":
        repair.bound_prose_sha256 = "0" * 64
    else:
        repair.lore_links[0].target_uri = None
    with pytest.raises(ValueError):
        assemble(f, retained_link_repair=repair)


@pytest.mark.parametrize("fault", [None, "extra_field", "wrong_old_derivation"])
def test_updated_field_and_targeted_to_targeted_preserve_accepted_effective_links(tmp_path, fault):
    f = fixture(tmp_path, repaired=True)
    first = assemble(f)
    edit = AuthorizedCardEdit(collection="story_invitations", card_id="new-a", action="updated",
        allowed_authored_suffixes=["title"])
    policy = TargetedAuthoringPolicyV2.model_validate({"prior_draft_sha256": digest(first.draft.model_dump(mode="json")),
        "parent_selection_sha256": digest(f.selection.model_dump(mode="json")), "owner": "entries",
        "authoring_approval_raw_sha256": "a" * 64, "card_permissions": [{"owner_key": "quest-new-a",
            "collection": "story_invitations", "actions": ["updated"], "existing_card_ids": ["new-a"],
            "allowed_authored_suffixes": ["title"]}]})
    delta = freeze_structural_delta(policy=policy, prior_draft=first.draft, parent_selection=f.selection,
        selection=f.selection, edits=[edit], owner_questions=f.questions, parent_entries=f.entries, entries=f.entries)
    updated = UpdatedCardOutput(collection="story_invitations", card_id="new-a",
        authored_fields=[{"field_suffix": "title", "value": "A renewed appeal"}],
        field_evidence=[{"field_suffix": "title", "evidence_ids": [f.f.units[0]["evidence_id"]]}], lore_links=[])
    output = CorrectionOutputV1(prior_draft_sha256=delta.prior_draft_sha256,
        structural_delta_sha256=digest(delta.model_dump(mode="json")), card_outputs=[updated], gap_updates=[])
    derivation = first.effective_link_derivation.model_copy(deep=True)
    if fault == "extra_field":
        updated.authored_fields.append(updated.authored_fields[0].model_copy(update={"field_suffix": "giver_name"}))
    elif fault == "wrong_old_derivation":
        derivation.effective_proposals_sha256 = "0" * 64
    kwargs = dict(policy=policy, delta=delta, output=output, prior_bound=first.bound, prior_prepared=first.prepared,
        parent_selection=f.selection, parent_entries=f.entries, retained_link_derivation=derivation)
    if fault is not None:
        with pytest.raises(ValueError):
            assemble(f, **kwargs)
        return
    result = assemble(f, **kwargs)
    assert result.draft.page.story_invitations[2].title == "A renewed appeal"
    assert result.draft.page.story_invitations[3] == first.draft.page.story_invitations[3]
    assert result.draft.writer_gaps == first.draft.writer_gaps
    assert result.prepared.status != "links_pending"
    assert result.effective_lore_links == first.effective_lore_links


def test_unknown_wire_fields_and_unproved_gap_question_alias_reject(tmp_path):
    f = fixture(tmp_path)
    raw = f.output.model_dump(mode="json")
    with pytest.raises(ValidationError):
        CorrectionOutputV1.model_validate({**raw, "history_sections": []})
    with pytest.raises(ValidationError, match="shared key"):
        GapEditPermission(prior_gap_key="old-gap", prior_gap_sha256="0" * 64,
            question_key="another-question", collection="story_invitations")


def multi_route_fixture(tmp_path):
    f = fixture(tmp_path, two_notes=False, multi_route=True)
    key = "shared-note"
    f.prior.writer_gaps.append(WriterGap(key=key, field_path="/story_invitations",
        explanation="Shared prerequisites remain open.", material=True, evidence_ids=[]))
    f.policy.prior_draft_sha256 = digest(f.prior.model_dump(mode="json"))
    group = f.entries.story_decisions.groups[-1]
    f.policy.gap_permissions = [GapEditPermission(prior_gap_key=key,
        prior_gap_sha256=digest(f.prior.writer_gaps[-1].model_dump(mode="json")), question_key=key,
        collection="story_invitations", allow_relocation=False)]
    f.questions = [Question(key=key, question="Which shared prerequisites remain?", affected_keys=[group.key], material=True,
        status="open", evidence_ids=[], next_discriminating_source_or_null=None, resolution_or_null=None)]
    f.f.bound = bind_author_prose(f.prior, prepared_plan=f.f.parent_plan, selection=f.f.parent_selection,
        library=f.f.library, offered_evidence_ids=set(f.f.library._records), lore_targets=f.f.targets,
        source_packet=f.f.packet)
    f.prepared = finalize_bound_links(f.f.bound, f.prior.lore_links, library=f.f.library)
    f.delta = freeze(f)
    f.candidate.writer_gaps = [f.prior.writer_gaps[-1].model_copy(update={
        "explanation": "Both qualified faction invitations exist; shared prerequisites remain open."})]
    f.output = extract_correction_output(f.candidate, prior_draft=f.prior, delta=f.delta)
    return f


def test_one_shared_question_updates_exact_section_note_for_two_faction_cards(tmp_path):
    f = multi_route_fixture(tmp_path)
    allowance = f.delta.gap_allowances[0]
    assert allowance.card_id is None and allowance.card_ids == ["new-a", "new-b"]
    assert f.output.gap_updates[0].card_id is None
    result = assemble(f)
    assert result.draft.writer_gaps[-1].field_path == "/story_invitations"
    assert result.draft.writer_gaps[-1].material is True


@pytest.mark.parametrize("fault", ["relocation", "arbitrary_card", "indexed_old_note"])
def test_shared_section_note_cannot_select_or_relocate_to_one_faction_card(tmp_path, fault):
    f = multi_route_fixture(tmp_path)
    if fault == "arbitrary_card":
        f.output.gap_updates[0].card_id = "new-a"
        with pytest.raises(ValueError, match="another owning card"):
            assemble(f)
    else:
        if fault == "relocation":
            f.policy.gap_permissions[0].allow_relocation = True
        else:
            f.prior.writer_gaps[-1].field_path = "/story_invitations/0"
            f.policy.prior_draft_sha256 = digest(f.prior.model_dump(mode="json"))
            f.policy.gap_permissions[0].prior_gap_sha256 = digest(f.prior.writer_gaps[-1].model_dump(mode="json"))
        with pytest.raises(TargetedCorrectionProblem, match="ambiguous"):
            freeze(f)


def test_one_card_keeps_its_exact_external_dependency_question_association(tmp_path):
    f = fixture(tmp_path)
    eid = f.f.units[0]["evidence_id"]
    prerequisite = f.entries.quests[0].model_copy(update={"key": "quest-external-unlock",
        "wiki_url": "https://warcraft.wiki.gg/wiki/External_Unlock"})
    group = f.entries.story_decisions.groups[-2]
    group.entries[0].prerequisite_dispositions = [EntryPrerequisite(target_url=prerequisite.wiki_url,
        disposition="mandatory", story_relation="external", evidence_ids=[eid], reason="An exact external prerequisite.")]
    f.entries = replace(f.entries, quests=(*f.entries.quests, prerequisite))
    f.questions[0].affected_keys = [prerequisite.key]
    delta = freeze(f)
    assert delta.gap_allowances[0].card_id == "new-a"
    assert delta.gap_allowances[0].relation_keys == [prerequisite.key]


@pytest.mark.parametrize("fault", [None, "no_work", "unauthorized_structure"])
def test_gap_only_output_has_no_artificial_card_edit(tmp_path, fault):
    f = fixture(tmp_path, two_notes=False)
    gap = WriterGap(key="old-entry-note", field_path="/story_invitations", explanation="The prerequisites remain open.",
        material=True, evidence_ids=[f.f.units[0]["evidence_id"]])
    f.prior.writer_gaps.append(gap)
    f.policy.prior_draft_sha256 = digest(f.prior.model_dump(mode="json"))
    card = f.prior.page.story_invitations[0]
    f.policy.card_permissions = [CardChangePermission(owner_key=card.entry_ref, collection="story_invitations",
        actions=["updated"], existing_card_ids=[card.id])]
    f.policy.gap_permissions = [GapEditPermission(prior_gap_key=gap.key, question_key=gap.key,
        prior_gap_sha256=digest(gap.model_dump(mode="json")), collection="story_invitations")]
    f.questions = [Question(key=gap.key, question="Which prerequisites remain?", affected_keys=[card.entry_ref],
        material=True, status="open", evidence_ids=[], next_discriminating_source_or_null=None, resolution_or_null=None)]
    f.selection, f.entries, f.edits, f.plan = f.f.parent_selection, f.parent_entries, [], f.f.parent_plan
    if fault == "no_work":
        f.policy.gap_permissions = []
    elif fault == "unauthorized_structure":
        f.selection = f.selection.model_copy(deep=True)
        f.selection.story_invitations[0].faction = "horde"
    if fault:
        with pytest.raises(ValueError):
            freeze(f)
        return
    f.delta = freeze(f)
    assert f.delta.edits == [] and len(f.delta.gap_allowances) == 1
    f.f.bound = bind_author_prose(f.prior, prepared_plan=f.plan, selection=f.selection, library=f.f.library,
        offered_evidence_ids=set(f.f.library._records), lore_targets=f.f.targets, source_packet=f.f.packet)
    f.prepared = finalize_bound_links(f.f.bound, f.prior.lore_links, library=f.f.library)
    f.output = CorrectionOutputV1(prior_draft_sha256=f.delta.prior_draft_sha256,
        structural_delta_sha256=digest(f.delta.model_dump(mode="json")), card_outputs=[],
        gap_updates=[AuthorizedGapUpdate(gap_key=gap.key, explanation="The invitation exists; prerequisites remain open.",
            evidence_ids=[f.f.units[0]["evidence_id"]], collection="story_invitations", card_id=card.id)])
    result = assemble(f)
    assert result.draft.page == f.prior.page
    assert result.draft.field_evidence == f.prior.field_evidence
    assert result.draft.writer_gaps[0].material is True
    assert result.draft.writer_gaps[0].field_path == gap.field_path


def test_structural_only_update_has_no_native_authored_output_slot(tmp_path):
    f = fixture(tmp_path, two_notes=False)
    f.selection = f.f.parent_selection.model_copy(deep=True)
    target = f.selection.story_invitations[0]
    target.map_target = target.map_target.model_copy(update={"x": 0.25})
    f.policy.card_permissions = [CardChangePermission(owner_key=target.entry_ref, collection="story_invitations",
        actions=["updated"], existing_card_ids=[target.id])]
    f.edits = [AuthorizedCardEdit(collection="story_invitations", card_id=target.id, action="updated")]
    f.delta = freeze(f)
    f.plan = refinalize(f.f, f.selection)
    f.output = CorrectionOutputV1(prior_draft_sha256=f.delta.prior_draft_sha256,
        structural_delta_sha256=digest(f.delta.model_dump(mode="json")), card_outputs=[], gap_updates=[])
    result = assemble(f, fresh_offered_evidence_ids=[])
    assert result.draft.page.story_invitations[1].map_target.x == 0.25
    assert result.draft.page.story_invitations[1].call_to_action == f.prior.page.story_invitations[1].call_to_action


def test_preserved_implicit_url_cannot_change_when_target_id_is_reused(tmp_path):
    f = fixture(tmp_path)
    f.prior.lore_links[0].target_uri = None
    f.policy.prior_draft_sha256 = digest(f.prior.model_dump(mode="json"))
    f.f.bound = bind_author_prose(f.prior, prepared_plan=f.f.parent_plan, selection=f.f.parent_selection,
        library=f.f.library, offered_evidence_ids=set(f.f.library._records), lore_targets=f.f.targets,
        source_packet=f.f.packet)
    f.prepared = finalize_bound_links(f.f.bound, f.prior.lore_links, library=f.f.library)
    f.delta = freeze(f)
    f.output.prior_draft_sha256 = f.delta.prior_draft_sha256
    f.output.structural_delta_sha256 = digest(f.delta.model_dump(mode="json"))
    for card in f.output.card_outputs:
        card.lore_links = []
    targets = [target.model_copy(update={"wiki_url": "https://warcraft.wiki.gg/wiki/Watcher_(east)"}) for target in f.f.targets]
    with pytest.raises(ValueError, match="original target identity"):
        assemble(f, lore_targets=targets)
