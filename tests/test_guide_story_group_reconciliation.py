"""Scoped accepted-account corrections preserve the full original partition."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_correction_entries import entry_owner_records, owner_request
from test_guide_stories import payload_for, quest_library

from pipeline.research.guide_correction_contracts import (
    GuideCorrectionMutation,
    GuideCorrectionRequestV2,
)
from pipeline.research.guide_decision_context import build_decision_context
from pipeline.research.guide_entries import GuideEntries
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    StoryJoin,
    observe_quests,
    validate_story_decisions,
)
from pipeline.research.guide_story_reconciliation import (
    GROUP_FIELDS,
    StoryGroupReconciliationAdapter,
    StoryGroupReconciliationProposal,
    validate_reconciliation_admission,
    validate_story_group_reconciliation,
)
from pipeline.research.models import Question
from pipeline.research.proposals import ProposalReconsiderationRequired, ProposalSession
from pipeline.research.runtime import digest


def reconciliation_case(tmp_path):
    library, offered = quest_library(tmp_path / "originals", [
        {"id": 101, "title": "The Empty Granary", "side": "Both", "previous": "None",
         "description": "A storm ruined the granary. Warden Lysa asks for food so the village can survive until repairs are made."},
        {"id": 102, "title": "Repair the Sluice", "side": "Both", "previous": "[[The Empty Granary]]",
         "description": "The relief effort uncovered the broken sluice. Lysa sends her helpers directly to repair it and restore the granary's water supply."},
        {"id": 103, "title": "The Lost Ledger", "side": "Both", "previous": "None",
         "description": "The archivist separately seeks a missing ledger to establish the town's old boundary rights."},
        {"id": 104, "title": "An Empty Basket", "side": "Both", "previous": "None",
         "description": "A routine request asks that an empty basket be carried to a neighbor."},
    ])
    quests = sorted(observe_quests(library, offered), key=lambda q: q.quest_id)
    groups = []
    for quest, key, title in zip(quests[:3], ("relief", "sluice", "ledger"),
            ("Relief for the Granary", "Repairing the Sluice", "The Lost Ledger"), strict=True):
        group = payload_for(quests, members=[quest.key])["groups"][0]
        group.update(key=key, significance_reason=library.record(quest.field_evidence["description"][0])["text"])
        group["entries"][0].update(title=title, giver_name="Warden Lysa")
        if key == "sluice":
            group["entries"][0]["prerequisite_dispositions"] = [{"target_url": quests[0].wiki_url,
                "disposition": "mandatory", "story_relation": "external",
                "evidence_ids": [*quest.relations[0].evidence_ids, *quests[0].field_evidence["description"]],
                "reason": "The original Previous field requires the earlier relief offer."}]
        groups.append(group)
    proof = [q.field_evidence["description"][0] for q in quests]
    question = Question(key="archive-boundary", question="Which old boundary does the ledger establish?",
        affected_keys=[quests[2].key], material=False, evidence_ids=[proof[2]], status="open",
        next_discriminating_source_or_null="The archivist's original account.", resolution_or_null=None)
    before = StoryDecisionPayload(groups=groups, omissions=[{"quest_key": quests[3].key,
        "reason": "The original identifies a routine errand rather than an independent account.", "evidence_ids": [proof[3]]}], pair_decisions=[
        {"left": quests[0].key, "right": quests[1].key, "decision": "split",
         "reason": "The accepted account distinguished immediate relief from rebuilding the water supply.", "evidence_ids": proof[:2]},
        {"left": quests[2].key, "right": quests[3].key, "decision": "keep_separate",
         "reason": "Boundary rights are independent of a routine basket delivery.", "evidence_ids": proof[2:]}],
        source_gaps=[question], research_notes=["Both relief and repair have supported local meaning; the ledger is a separate concern."])
    replacement = before.groups[0].model_copy(deep=True)
    replacement.member_quest_keys.append(quests[1].key)
    replacement.evidence_ids = proof[:2]
    replacement.significance_reason = "The community's relief leads directly into repairs that restore its granary."
    replacement.joins = [StoryJoin(left=quests[0].key, right=quests[1].key, provenance="observed_chain",
        evidence_ids=quests[1].relations[0].evidence_ids, reason="The second original records the direct handoff.")]
    moved = before.groups[1].entries[0].model_copy(deep=True)
    moved.route_key, moved.kind = "shared-repair", "later_join"
    moved.prerequisite_dispositions[0].story_relation = "same_story"
    replacement.entries.append(moved)
    # Validate nested values added above through their real production models.
    replacement = type(replacement).model_validate(replacement.model_dump(mode="json"))
    after = before.model_copy(deep=True)
    after.groups = [replacement, before.groups[2].model_copy(deep=True)]
    after.pair_decisions[0].decision = "merge"
    after.pair_decisions[0].reason = "The original directly joins the relief effort to the needed repairs."
    return SimpleNamespace(library=library, offered=offered, quests=quests, before=before,
        replacement=replacement, after=after, question=question, proof=proof)


def test_fictional_accepted_partition_and_merge_use_the_same_complete_original_universe(tmp_path):
    f = reconciliation_case(tmp_path)
    for value in (f.before, f.after):
        validate_story_decisions(value, quests=f.quests, library=f.library,
            offered_evidence_ids=f.offered, subject_page_id="zone-fixture")
    assert f.after.groups[0].identity_anchor_quest_key == f.before.groups[0].identity_anchor_quest_key
    assert f.after.groups[1].model_dump() == f.before.groups[2].model_dump()
    assert f.after.source_gaps == f.before.source_gaps
    assert f.after.pair_decisions[1].model_dump() == f.before.pair_decisions[1].model_dump()
    assert {q for g in f.before.groups for q in g.member_quest_keys} == {q for g in f.after.groups for q in g.member_quest_keys}
    assert deepcopy(f.before).groups[1].entries[0].kind == "principal"


def adapter_case(tmp_path, correction):
    f = reconciliation_case(tmp_path)
    entries = GuideEntries(cast=None, story_decisions=f.before, story_cards=(), map_resolutions={},
        quests=tuple(f.quests), offered_evidence_ids=frozenset(f.offered), offered_documents=frozenset(f.library.documents),
        source_packet={}, phase_paths=(), gaps=(), source_questions=(f.question,))
    allowed = [(key, field) for key in ("relief", "sluice") for field in sorted(GROUP_FIELDS)]
    allowed += [("zone-fixture", field) for field in ("pair_decisions", "research_notes")]
    request = owner_request(correction, entries, page="zone-fixture", affected=("relief", "sluice", "zone-fixture"),
        allowed=allowed, kind="story_group_reconciliation")
    inputs = SimpleNamespace(entries=entries, selection_proposal=None, artifact_roles=request.inputs,
        page_id=request.page_id, depiction_key=request.depiction_key, parent_manifest=request.parent_manifest,
        source_bindings=request.sources)
    context = build_decision_context(inputs, "entries").context
    request = GuideCorrectionRequestV2.model_validate_json(json.dumps({**request.model_dump(mode="json"),
        "schema_version": "guide_correction_request.v2", "decision_context": context.model_dump(mode="json"),
        "question_revisions": {q.key: q.question_sha256 for q in context.owner_question_versions}}))
    f.request = request
    f.entries = entries
    f.adapter = StoryGroupReconciliationAdapter(baseline=f.before, request=request)
    f.session = ProposalSession(f.adapter, StoryDecisionPayload)
    return f


def merge_proposal(f, **changes):
    before = f.before
    value = dict(decision_context_sha256=f.adapter.context_sha256,
        base_revision_sha256=digest(f.session.state), decision="merge",
        expected_group_sha256=[{"group_key": g.key, "expected_group_sha256": digest(g.model_dump(mode="json"))} for g in before.groups if g.key in {"relief", "sluice"}],
        expected_pair_decisions_sha256=digest([p.model_dump(mode="json") for p in before.pair_decisions]),
        expected_research_notes_sha256=digest(before.research_notes), survivor_group_key="relief",
        replacement_group=f.replacement.model_dump(mode="json"),
        entry_routes=[{"group_key": "relief", "route_key": "shared-main", "successor_route_key": "shared-main"},
                      {"group_key": "sluice", "route_key": "shared-main", "successor_route_key": "shared-repair"}],
        pair_decisions_or_null=[p.model_dump(mode="json") for p in f.after.pair_decisions],
        research_notes_or_null=None, question_updates=[], reason="The explicit handoff supports treating relief and repair as one account.",
        evidence_ids=f.proof[:2])
    return StoryGroupReconciliationProposal.model_validate({**value, **changes})


def apply(f, command):
    return f.session.apply(command.model_dump(mode="json"), operation_id="native-reconciliation-1", call_id="call-1")


def test_atomic_merge_preserves_the_unaffected_owner_and_real_route_identities(tmp_path, correction):
    f = adapter_case(tmp_path, correction)
    original = deepcopy(f.session.state)
    result = apply(f, merge_proposal(f))
    assert result == f.after
    assert original == f.adapter.initial_state()
    validate_story_group_reconciliation(f.before, result, request=f.request, quests=f.quests)
    validate_story_decisions(result, quests=f.quests, library=f.library,
        offered_evidence_ids=f.offered, subject_page_id="zone-fixture")
    assert result.groups[0].entries[0] == f.before.groups[0].entries[0]
    assert result.groups[0].entries[1].quest_key == f.before.groups[1].entries[0].quest_key
    assert result.groups[1] == f.before.groups[2] and result.omissions == f.before.omissions


@pytest.mark.parametrize("defect", ["context", "revision", "group-hash", "duplicate-group-hash", "pair-hash", "note-hash", "partial-route-map",
    "duplicate-route-map", "foreign-survivor", "changed-anchor", "dropped-member", "new-member", "promoted-principal",
    "changed-giver", "changed-faction", "changed-quest", "changed-survivor-route", "demoted-survivor", "outside-pair", "question-update"])
def test_invalid_merge_is_atomic_and_never_commits_partial_retirement(tmp_path, correction, defect):
    f = adapter_case(tmp_path, correction)
    command = merge_proposal(f).model_dump(mode="json")
    replacement = command["replacement_group"]
    if defect == "context":
        command["decision_context_sha256"] = "0" * 64
    elif defect == "revision":
        command["base_revision_sha256"] = "0" * 64
    elif defect == "group-hash":
        command["expected_group_sha256"][1]["expected_group_sha256"] = "0" * 64
    elif defect == "duplicate-group-hash":
        command["expected_group_sha256"].append(deepcopy(command["expected_group_sha256"][0]))
    elif defect == "pair-hash":
        command["expected_pair_decisions_sha256"] = "0" * 64
    elif defect == "note-hash":
        command["expected_research_notes_sha256"] = "0" * 64
    elif defect == "partial-route-map":
        command["entry_routes"].pop()
    elif defect == "duplicate-route-map":
        command["entry_routes"].append(deepcopy(command["entry_routes"][0]))
    elif defect == "foreign-survivor":
        command["survivor_group_key"] = replacement["key"] = "ledger"
    elif defect == "changed-anchor":
        replacement["identity_anchor_quest_key"] = f.quests[1].key
    elif defect == "dropped-member":
        replacement["member_quest_keys"].pop()
    elif defect == "new-member":
        replacement["member_quest_keys"].append("quest-new")
    elif defect == "promoted-principal":
        replacement["entries"][1]["kind"] = "principal"
    elif defect == "changed-giver":
        replacement["entries"][1]["giver_name"] = "Someone Else"
    elif defect == "changed-faction":
        replacement["entries"][1]["faction"] = "horde"
    elif defect == "changed-quest":
        replacement["entries"][1]["quest_key"] = f.quests[2].key
    elif defect == "changed-survivor-route":
        replacement["entries"][0]["route_key"] = command["entry_routes"][0]["successor_route_key"] = "renamed-principal"
    elif defect == "demoted-survivor":
        replacement["entries"][0]["kind"] = "later_join"
    elif defect == "outside-pair":
        command["pair_decisions_or_null"][1]["reason"] = "An unauthorized reinterpretation of the ledger and errand."
    else:
        updated = f.question.model_copy(update={"status": "resolved", "resolution_or_null": "A new assessment."})
        command["question_updates"] = [{"expected_question_sha256": digest(f.question.model_dump(mode="json")),
                                        "question": updated.model_dump(mode="json")}]
    original = deepcopy(f.session.audit())
    with pytest.raises(ValueError):
        apply(f, StoryGroupReconciliationProposal.model_validate(command))
    assert f.session.audit() == original


def test_source_backed_decline_is_a_terminal_reconsideration_not_a_merge(tmp_path, correction):
    f = adapter_case(tmp_path, correction)
    command = merge_proposal(f, decision="retain", survivor_group_key=None, replacement_group=None,
        entry_routes=[], pair_decisions_or_null=None,
        reason="Immediate food relief and later communal rebuilding can be independently meaningful despite the handoff.")
    result = apply(f, command)
    assert result == f.before and f.session.state["declined"] is True
    with pytest.raises(ProposalReconsiderationRequired, match="grouping retained"):
        f.adapter.validate_assembled_references(result, set(f.offered), set())
    assert len(f.session.audit()["commands"]) == 1


def admission_case(tmp_path, correction):
    f = adapter_case(tmp_path, correction)
    root = tmp_path / "bound-owner"
    story = save_binding(root, "story.json", {"payload": f.before.model_dump(mode="json")})
    universe = save_binding(root, "quests.json", [q.model_dump(mode="json") for q in f.quests])
    refs = {"story_decisions": story, "quest_universe": universe}
    inputs = tuple(role.model_copy(update={"artifacts": (refs[role.role],), "absence": None})
        if role.role in refs else role.model_copy(update={"artifacts": (), "absence": "not_yet_created"})
        if role.role == "page" else role for role in f.request.inputs)
    f.request = f.request.model_copy(update={"inputs": inputs, "parent_page_sha256": None})
    f.roots = {"parent": root}
    f.snapshot = SimpleNamespace(record_hashes=entry_owner_records(f.entries, page_id=f.request.page_id))
    return f


def test_admission_releases_only_bound_selected_meaning_records(tmp_path, correction):
    f = admission_case(tmp_path, correction)
    released = validate_reconciliation_admission(f.request, f.snapshot, f.roots)
    assert released == {("relief", "group_semantics"), ("sluice", "group_semantics"),
                        ("zone-fixture", "pair_decisions"), ("zone-fixture", "research_notes")}
    assert ("ledger", "group_semantics") not in released


@pytest.mark.parametrize("defect", ["old-kind", "old-version", "missing-domain", "unrelated-group", "omissions",
                                   "missing-universe", "stale-owner", "unobserved-member", "manuscript-v2"])
def test_admission_refuses_unbound_or_broader_group_permission(tmp_path, correction, defect):
    f = admission_case(tmp_path, correction)
    request = f.request
    if defect == "old-kind":
        request = request.model_copy(update={"kind": "missing_entry"})
    elif defect == "old-version":
        request = request.model_copy(update={"schema_version": "guide_correction_request.v1"})
    elif defect == "missing-domain":
        request = request.model_copy(update={"allowed_mutations": tuple(m for m in request.allowed_mutations
            if (m.target_key, m.field_name) != ("sluice", "joins"))})
    elif defect in {"unrelated-group", "omissions"}:
        extra = GuideCorrectionMutation(target_key="ledger" if defect == "unrelated-group" else "zone-fixture",
            field_name="entries" if defect == "unrelated-group" else "omissions")
        request = request.model_copy(update={"allowed_mutations": (*request.allowed_mutations, extra)})
    elif defect == "missing-universe":
        request = request.model_copy(update={"inputs": tuple(role.model_copy(update={"artifacts": (), "absence": "not_yet_created"})
            if role.role == "quest_universe" else role for role in request.inputs)})
    elif defect == "stale-owner":
        f.snapshot.record_hashes["sluice", "group_semantics"] = "0" * 64
    elif defect == "unobserved-member":
        ref = save_binding(f.roots["parent"], "incomplete-quests.json", [q.model_dump(mode="json") for q in f.quests if q.quest_id != 102])
        request = request.model_copy(update={"inputs": tuple(role.model_copy(update={"artifacts": (ref,)})
            if role.role == "quest_universe" else role for role in request.inputs)})
    else:
        ref = save_binding(f.roots["parent"], "existing-page.json", {"a": "saved manuscript requires explicit V3 policy"})
        request = request.model_copy(update={"parent_page_sha256": ref.canonical_payload_sha256, "inputs": tuple(role.model_copy(update={"artifacts": (ref,), "absence": None})
            if role.role == "page" else role for role in request.inputs)})
    with pytest.raises(ValueError):
        validate_reconciliation_admission(request, f.snapshot, f.roots)


def test_native_mapped_parent_fixture_has_three_independent_cards(tmp_path, monkeypatch):
    from story_reconciliation_fixture import mapped_pair

    parent = mapped_pair(tmp_path, monkeypatch)
    assert parent.report["complete"], parent.report
    page = json.loads((parent.directory / "guides/zone-grove/revision-0/page.json").read_bytes())
    assert len(page["story_invitations"]) == 3


def test_distinct_survivor_routes_can_retain_the_same_quest_and_offer_identity(tmp_path, correction):
    f = adapter_case(tmp_path, correction)
    referral = f.before.groups[0].entries[0].model_copy(deep=True)
    referral.route_key, referral.kind = "shared-referral", "optional_breadcrumb"
    f.before.groups[0].entries.append(referral)
    f.replacement.entries.insert(1, referral.model_copy(deep=True))
    f.after.groups[0] = f.replacement.model_copy(deep=True)
    validate_story_decisions(f.before, quests=f.quests, library=f.library,
        offered_evidence_ids=f.offered, subject_page_id="zone-fixture")
    f.adapter = StoryGroupReconciliationAdapter(baseline=f.before, request=f.request)
    f.session = ProposalSession(f.adapter, StoryDecisionPayload)
    proposal = merge_proposal(f)
    proposal.entry_routes.append(type(proposal.entry_routes[0])(
        group_key="relief", route_key="shared-referral", successor_route_key="shared-referral"))
    result = apply(f, proposal)
    assert result == f.after
    assert result.groups[0].entries[:2] == f.before.groups[0].entries
    validate_story_decisions(result, quests=f.quests, library=f.library,
        offered_evidence_ids=f.offered, subject_page_id="zone-fixture")


def test_retain_after_a_source_invalid_provisional_merge_restores_the_original_owner(tmp_path, correction):
    f = adapter_case(tmp_path, correction)
    bad = f.replacement.model_copy(deep=True)
    bad.joins[0].right = f.quests[2].key  # Full story validation must reject an outside endpoint.
    provisional = apply(f, merge_proposal(f, replacement_group=bad.model_dump(mode="json")))
    with pytest.raises(ValueError):
        validate_story_decisions(provisional, quests=f.quests, library=f.library,
            offered_evidence_ids=f.offered, subject_page_id="zone-fixture")
    retained = apply(f, merge_proposal(f, decision="retain", survivor_group_key=None, replacement_group=None,
        entry_routes=[], pair_decisions_or_null=None, reason="The original independent-account interpretation is retained."))
    assert retained == f.before
    with pytest.raises(ProposalReconsiderationRequired):
        f.adapter.validate_assembled_references(retained, set(f.offered), set())
    assert len(f.session.audit()["commands"]) == 2



def test_reconciliation_wire_schema_uses_the_real_native_strict_contract(tmp_path, correction):
    from jsonschema import Draft202012Validator

    from pipeline.ai.turns import _strict_schema
    from pipeline.research.models import schema_for_model

    schema = schema_for_model(StoryGroupReconciliationProposal)
    _strict_schema(schema)
    Draft202012Validator(schema).validate(merge_proposal(adapter_case(tmp_path, correction)).model_dump(mode="json"))



@pytest.mark.parametrize("decline", [False, True])
def test_native_outer_reconciliation_preserves_proof_and_cold_loads(tmp_path, monkeypatch, correction, decline):
    from story_reconciliation_fixture import correction_request, mapped_pair

    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_corrections import execute_guide_correction
    from pipeline.research.guide_owner_inputs import owner_state

    parent = mapped_pair(tmp_path / "ordinary", monkeypatch)
    assert parent.report["complete"], parent.report
    f = correction_request(tmp_path, monkeypatch, parent, correction[0], decline=decline)
    original_manifest = (parent.directory / "run-manifest.json").read_bytes()
    if not decline:
        roots = {**f.loaded.artifact_roots, "authorization": f.path.parent}
        permission = f.request.authoring_policy.card_permissions[0]
        for change in ({"actions": ["added"]}, {"actions": ["updated"], "allowed_authored_suffixes": ["title"]},
                       {"owner_key": "relief"}):
            invalid = permission.model_copy(update=change)
            policy = f.request.authoring_policy.model_copy(update={"card_permissions": [invalid]})
            candidate = f.request.model_copy(update={"authoring_policy": policy})
            with pytest.raises(ValueError, match="story_reconciliation_"):
                validate_reconciliation_admission(candidate, f.snapshot, roots)
        assert not f.runner.dispatches
    result = execute_guide_correction(f.path, parent.directory, tmp_path / "dispatch-seed", settings=f.settings,
        campaign_root=f.campaign)
    assert (parent.directory / "run-manifest.json").read_bytes() == original_manifest
    successor = json.loads((f.child / "correction/successor.json").read_bytes())
    if decline:
        assert successor["owner_decision"] == "blocked" and successor["selected_result"] == "parent"
        assert f.runner.calls == ["submit_story_decisions"]
        assert not list(f.child.glob("guides/**/page.json"))
        return
    assert result.report["complete"], result.report
    assert successor["owner_decision"] == "accepted" and successor["selected_result"] == "successor"
    assert "submit_story_decisions" in f.runner.calls
    assert not {"submit_entry_sources", "submit_entry_maps", "submit_guide_plan", "submit_guide_draft", "submit_guide_correction"} & set(f.runner.calls)
    cold = load_parent_inputs(f.child, "zone-grove", seed_root=tmp_path / "cold-seed")
    before, after = f.loaded.entries, cold.entries
    assert before.quests == after.quests and before.source_questions == after.source_questions
    assert [g.key for g in after.story_decisions.groups] == ["relief", "ledger"]
    assert after.story_decisions.groups[1] == before.story_decisions.groups[2]
    assert after.story_decisions.omissions == before.story_decisions.omissions
    assert set(after.map_resolutions) == set(before.map_resolutions) - {f.retired_route}
    assert all(value == before.map_resolutions[key] for key, value in after.map_resolutions.items())
    assert f.retired_card.id not in {card.id for card in cold.selection.story_invitations}
    old = f.loaded.prepared_draft.page.model_dump(mode="json")
    new = cold.prepared_draft.page.model_dump(mode="json")
    assert new == {**old, "story_invitations": [card for card in old["story_invitations"] if card["id"] != f.retired_card.id]}
    assert cold.selection.landmarks == f.loaded.selection.landmarks
    assert cold.library.source_view == f.loaded.library.source_view
    assert cold.owner_inputs.provenance.producers.entries != f.loaded.owner_inputs.provenance.producers.entries
    assert owner_state(cold.entries) != owner_state(before)
    archive = f.child / "correction/authoring-approval" / (f.request.authoring_approval.raw_sha256 + ".json")
    original_approval = (f.path.parent / "authoring-approval.json").read_bytes()
    assert b"\n  " in original_approval  # Deliberately noncanonical JSON formatting.
    assert archive.read_bytes() == original_approval
    archive.write_bytes(original_approval + b"\n")
    try:
        with pytest.raises((ValueError, OSError)):
            load_parent_inputs(f.child, "zone-grove", seed_root=tmp_path / "tampered-approval-seed")
    finally:
        archive.write_bytes(original_approval)
    held = tmp_path / "held-test-approval.json"
    archive.rename(held)
    try:
        with pytest.raises((ValueError, OSError)):
            load_parent_inputs(f.child, "zone-grove", seed_root=tmp_path / "missing-approval-seed")
    finally:
        held.rename(archive)
    row = result.report["pages"]["zone-grove"]
    assert row["source_disposition"] == "pass" and row["reader_dispositions"] == ["pass"] * 6
