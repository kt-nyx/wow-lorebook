"""New rights are explicit; old reconciliation still cannot promote starts."""
from copy import deepcopy

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_story_group_reconciliation import adapter_case, merge_proposal

from pipeline.research.guide_correction_authoring import validate_dependent_planning_proposal
from pipeline.research.guide_correction_contracts import (
    GuideCorrectionRequestV4,
    parse_correction_request_json,
)
from pipeline.research.guide_stories import validate_story_decisions
from pipeline.research.guide_story_reconciliation import StoryGroupReconciliationAdapter
from pipeline.research.proposals import ProposalSession
from pipeline.research.runtime import canonical_bytes, digest


def v4_request(request, **changes):
    approval = request.justification_artifact
    value = {**request.model_dump(mode="json"), "schema_version": "guide_correction_request.v4",
        "authoring_approval": approval.model_dump(mode="json"),
        "authoring_policy": {"prior_draft_sha256": "1" * 64, "parent_selection_sha256": "2" * 64,
            "owner": "entries", "authoring_approval_raw_sha256": approval.raw_sha256,
            "card_permissions": [{"owner_key": "sluice", "collection": "story_invitations", "actions": ["added", "removed"]}]},
        "route_permissions": [{"group_key": "relief", "route_key": "shared-main", "successor_group_key": "sluice",
            "successor_route_key": "shared-start", "allow_principal": True},
            {"group_key": "sluice", "route_key": "shared-main", "successor_group_key": "sluice",
             "successor_route_key": "shared-main", "allow_principal": False}],
        "dependent_planning": None, "composition_return": "preserve_legacy_targeted", **changes}
    return GuideCorrectionRequestV4.model_validate_json(canonical_bytes(value))


def test_new_contract_promotes_a_retained_route_and_preserves_the_surviving_family(tmp_path, correction):
    f = adapter_case(tmp_path, correction)
    replacement = deepcopy(f.replacement)
    replacement.key = "sluice"
    replacement.identity_anchor_quest_key = f.before.groups[1].identity_anchor_quest_key
    replacement.entries[0].route_key = "shared-start"
    replacement.entries[1].route_key = "shared-main"
    command = merge_proposal(f, survivor_group_key="sluice", replacement_group=replacement.model_dump(mode="json"),
        entry_routes=[{"group_key": "relief", "route_key": "shared-main", "successor_route_key": "shared-start"},
                      {"group_key": "sluice", "route_key": "shared-main", "successor_route_key": "shared-main"}])
    with pytest.raises(ValueError, match="new_principal|survivor_principal"):
        f.adapter.apply(f.session.state, command)
    request = v4_request(f.request)
    assert parse_correction_request_json(request.model_dump_json()) == request
    adapter = StoryGroupReconciliationAdapter(baseline=f.before, request=request)
    session = ProposalSession(adapter, type(f.before))
    command = command.model_copy(update={"decision_context_sha256": adapter.context_sha256,
        "base_revision_sha256": digest(session.state)})
    result = session.apply(command.model_dump(mode="json"), operation_id="correction-1", call_id="call-1")
    validate_story_decisions(result, quests=f.quests, library=f.library,
        offered_evidence_ids=f.offered, subject_page_id="zone-fixture")
    assert [group.key for group in result.groups] == ["sluice", "ledger"]
    assert result.groups[0].entries[0].kind == "principal"
    assert result.groups[0].entries[0].quest_key == f.before.groups[0].entries[0].quest_key
    assert result.groups[0].entries[1].kind == "later_join"
    assert result.groups[1] == f.before.groups[2]
    assert result.source_gaps == f.before.source_gaps and result.omissions == f.before.omissions
    unauthorized = request.model_copy(update={"route_permissions": request.route_permissions[1:]})
    with pytest.raises(ValueError, match="new_principal"):
        StoryGroupReconciliationAdapter(baseline=f.before, request=unauthorized).apply(session.state, command)


def test_v4_source_checkpoint_needs_no_fabricated_manuscript_approval(tmp_path, correction):
    f = adapter_case(tmp_path, correction)
    request = v4_request(f.request, parent_page_sha256=None, authoring_policy=None, authoring_approval=None)
    assert parse_correction_request_json(request.model_dump_json()) == request
    invalid = request.model_dump(mode="json")
    invalid["parent_page_sha256"] = "1" * 64
    with pytest.raises(ValueError, match="retained manuscript"):
        GuideCorrectionRequestV4.model_validate_json(canonical_bytes(invalid))


def test_dependent_planning_retires_only_explicit_answered_links(tmp_path, correction):
    from test_guide_authoring import plain_page, plan_for, sources

    library, units = sources(tmp_path / "plan")
    _, _, prior = plan_for(plain_page(), library, units)
    f = adapter_case(tmp_path / "story", correction)
    original = f.question
    blocker = "The missing detail was copied into planning without an owner link."
    prior.unresolved_questions = [blocker, "An unrelated plan-owned question."]
    request = v4_request(f.request,
        dependent_planning={"parent_proposal_sha256": digest(prior.model_dump(mode="json")),
            "allowed_paths": ["/unresolved_questions"], "question_links": [{"blocker_text": blocker,
                "question_key": original.key, "question_sha256": digest(original.model_dump(mode="json"))}]})
    answered = original.model_copy(update={"status": "resolved", "resolution_or_null": "The original charter establishes the boundary."})
    proposal = prior.model_copy(update={"unresolved_questions": [prior.unresolved_questions[1]]})
    validate_dependent_planning_proposal(proposal, request=request,
        prior_proposal=prior, current_questions=[answered])
    for invalid in (prior, proposal.model_copy(update={"unresolved_questions": []}),
                    proposal.model_copy(update={"main_story": "Unrelated revised history."})):
        with pytest.raises(ValueError):
            validate_dependent_planning_proposal(invalid, request=request,
                prior_proposal=prior, current_questions=[answered])
    with pytest.raises(ValueError):
        validate_dependent_planning_proposal(proposal, request=request,
            prior_proposal=prior, current_questions=[original])


def test_native_v4_requalifies_new_principal_map_and_card_in_one_transaction(tmp_path, monkeypatch, correction):
    """Real native receipt, whole-source validators, assembly, seven reviews, cold load."""
    from story_reconciliation_fixture import (
        ReconciliationRunner,
        correction_request,
        mapped_pair,
        original_records,
    )
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.research.guide_authoring import AuthorDraftPayload, authored_fields
    from pipeline.research.guide_correction_assembly import extract_correction_output
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_correction_output import GuideStructuralDeltaV2
    from pipeline.research.guide_corrections import execute_guide_correction
    from pipeline.research.guide_stories import story_family_id

    parent = mapped_pair(tmp_path / "ordinary", monkeypatch)
    assert parent.report["complete"], parent.report
    f = correction_request(tmp_path, monkeypatch, parent, correction[0])

    class PrincipalRunner(ReconciliationRunner):
        def response(self, prompt):
            terminal = prompt["enabled_actions"][-1]["name"]
            packet, records, _ = original_records(prompt)
            if terminal == "submit_guide_correction":
                self.calls.append(terminal)
                delta = GuideStructuralDeltaV2.model_validate(packet["targeted_correction"]["allowance"])
                raw = deepcopy(packet["prior_manuscript"])
                prior_cards = {card["id"]: card for card in raw["story_invitations"]}
                raw["story_invitations"] = [deepcopy(prior_cards[card["id"]]) if card["id"] in prior_cards else
                    {**deepcopy(card), "title": "Relief for the Granary", "call_to_action": {
                        "text": "Warden Lysa requests food to sustain the village."}}
                    for card in packet["guide_selection"]["story_invitations"]]
                from pipeline.addon.guide_v2 import validate_guide

                page = validate_guide(raw)
                candidate = AuthorDraftPayload(page=page, field_evidence=[{"field_path": path,
                    "evidence_ids": [record["evidence_id"] for record in records]} for path in authored_fields(page)],
                    writer_gaps=[], lore_links=[])
                return {"name": terminal, "arguments": extract_correction_output(candidate,
                    prior_draft=self.loaded.protected_authoring.raw_draft, delta=delta).model_dump(mode="json")}
            action = super().response(prompt)
            if terminal == "submit_story_decisions":
                command = action["arguments"]
                replacement = command["replacement_group"]
                replacement["key"] = command["survivor_group_key"] = "sluice"
                replacement["identity_anchor_quest_key"] = self.loaded.entries.story_decisions.groups[1].identity_anchor_quest_key
                replacement["entries"][0]["route_key"] = "shared-start"
                replacement["entries"][1]["route_key"] = "shared-main"
                command["entry_routes"][0]["successor_route_key"] = "shared-start"
                command["entry_routes"][1]["successor_route_key"] = "shared-main"
            return action

    runner = PrincipalRunner(f.loaded)
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    groups = {group.key: group for group in f.loaded.entries.story_decisions.groups}
    quests = {quest.key: quest for quest in f.loaded.entries.quests}
    families = {key: story_family_id(f.loaded.page_id, quests[groups[key].identity_anchor_quest_key])
        for key in ("relief", "sluice")}
    added_route = families["sluice"] + "-shared-start"
    allowed = {(row.target_key, row.field_name) for row in f.request.allowed_mutations}
    allowed |= {(families["relief"] + "-shared-main", "map_resolutions"), (added_route, "map_resolutions")}
    affected = tuple(sorted({key for key, _ in allowed}))
    justification = f.request.justification.model_copy(update={"target_keys": affected})
    adjudication = f.request.adjudication.model_copy(update={"target_keys": affected,
        "justification_sha256": digest(justification.model_dump(mode="json"))})

    def authorize(name, value):
        return save_binding(f.path.parent, name, value).model_copy(update={"root_id": "authorization"})

    raw = f.request.model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v4", affected_keys=list(affected),
        allowed_mutations=[dict(target_key=key, field_name=field) for key, field in sorted(allowed)],
        preserved_records=[dict(target_key=key, field_name=field, canonical_sha256=value)
            for (key, field), value in sorted(f.snapshot.record_hashes.items()) if (key, field) not in allowed],
        justification=justification.model_dump(mode="json"), adjudication=adjudication.model_dump(mode="json"),
        justification_artifact=authorize("v4-justification.json", justification.model_dump(mode="json")).model_dump(mode="json"),
        adjudication_artifact=authorize("v4-adjudication.json", adjudication.model_dump(mode="json")).model_dump(mode="json"),
        route_permissions=v4_request(adapter_case(tmp_path / "unit", correction).request).model_dump(mode="json")["route_permissions"],
        dependent_planning=None, composition_return="preserve_legacy_targeted")
    raw["authoring_policy"]["card_permissions"] = [{"owner_key": key, "collection": "story_invitations",
        "actions": ["removed", "added"] if key == "sluice" else ["removed"],
        "existing_card_ids": [card.id for card in f.loaded.selection.story_invitations if card.story_family_id == families[key]]}
        for key in ("relief", "sluice")]
    request = GuideCorrectionRequestV4.model_validate_json(canonical_bytes(raw))
    f.path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    result = execute_guide_correction(f.path, parent.directory, tmp_path / "dispatch-seed", settings=f.settings,
        campaign_root=f.campaign)
    assert result.report["complete"], result.report
    cold = load_parent_inputs(f.child, "zone-grove", seed_root=tmp_path / "cold-seed")
    assert cold.entries.quests == f.loaded.entries.quests
    assert cold.entries.story_decisions.groups[0].key == "sluice"
    assert cold.entries.story_decisions.groups[0].entries[0].kind == "principal"
    assert added_route in cold.entries.map_resolutions
    assert cold.entries.map_resolutions[added_route].target.quest_id == 201
    assert cold.entries.story_decisions.groups[1] == f.loaded.entries.story_decisions.groups[2]
    assert len(cold.selection.story_invitations) == 2
    assert cold.prepared_draft.page.history_sections == f.loaded.prepared_draft.page.history_sections
    assert {"submit_story_decisions", "submit_entry_maps", "submit_guide_correction"} <= set(runner.calls)
    assert "submit_entry_sources" not in runner.calls
