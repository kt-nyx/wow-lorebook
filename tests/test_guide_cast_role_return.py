"""Opening relationships change only after explicit source and independent review."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_guide_authoring import draft_for, plan_for
from test_guide_cast import published, setup
from test_guide_entries import basis_for, entries_for

from pipeline.research.guide_authoring import bind_author_prose, finalize_bound_links
from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_cast_role_return import (
    CastRoleAuthoringReceipt,
    CastRoleReturnAssessment,
    CastRoleReturnProposal,
    CastRoleReturnReceipt,
    CastRoleReturnResult,
    CastRoleReturnRow,
    apply_cast_role_return,
    cast_role_return_context,
    project_cast_role_page,
    rebind_cast_role_authoring,
    role_preserved_records,
    role_state_sha256,
    validate_role_assessment,
    validate_role_proposal,
)
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_entries import SelectionProposal, finalize_selection
from pipeline.research.guide_owner_inputs import owner_state
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, *, later_created=False):
    payload, options = setup(tmp_path, 3, first_later_created=later_created)
    payload.actors[0].roles = []
    payload.actors[0].no_badge_reason = "The earlier source judgment withheld a relationship."
    payload.actors[0].no_badge_evidence_ids = list(payload.actors[0].presence_evidence_ids)
    if later_created:
        actor = payload.actors[0]
        actor.presence_kind = "later_created"
        actor.disclosure.presence_is_spoiler = True
        actor.presence_disclosure_evidence_ids = list(actor.presence_evidence_ids)
        actor.disclosure_basis = "explicit_presence_secret"
    cast = finalize_cast_research(payload, **options)
    metadata = PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley", instance_type="dungeon")
    basis = basis_for(options["library"], metadata, depiction="opening", representation="retail-citadel")
    entries = entries_for(basis, cast=cast)
    eid = cast.actors[0].proposal.presence_evidence_ids[0]
    proposal = SelectionProposal.model_validate(dict(landmarks=[],
        characters=[dict(actor_id=a.id, safe_default_name=None, default_name_evidence_ids=[]) for a in cast.actors],
        coverage=[dict(section="characters", complete=True, evidence_ids=[eid], reason="Retained current roster.")],
        questions=[]))
    selected = finalize_selection(proposal, basis=basis, entries=entries, library=options["library"])
    key = cast.actors[0].id
    scope = SimpleNamespace(prior_cast_sha256=digest(cast.model_dump(mode="json")),
        actor_role_revisions={key: role_state_sha256(cast.actors[0])}, actor_evidence_ids={key: (eid,)})
    context = cast_role_return_context(basis, entries, selected, scope)
    owner = CastRoleReturnProposal(context_sha256=digest(context), disposition="ready",
        rows=[CastRoleReturnRow(actor_id=key, roles=[dict(audience="shared", relationship="ally",
            evidence_ids=[eid], reason="The original describes an opening ally.")],
            no_badge_reason=None, no_badge_evidence_ids=[])], reason="Source-supported opening relationship.")
    check = CastRoleReturnAssessment(context_sha256=digest(context), proposal_sha256=digest(owner.model_dump(mode="json")),
        disposition="pass", rows=[dict(actor_id=key, supported=True, opening_safe=True,
            qualification_preserved=True, evidence_ids=[eid], reason="Independent reading supports this opening role.")],
        reason="Exact original and opening boundary reviewed.")
    return basis, entries, selected, proposal, scope, owner, check, options


def apply(parts, **changes):
    basis, entries, selected, _, scope, proposal, check, _ = parts
    return apply_cast_role_return(basis, entries, selected, scope, changes.get("proposal", proposal),
        changes.get("assessment", check), delivered_evidence_ids=changes.get("delivered", entries.offered_evidence_ids))


def test_source_reviewed_ally_is_not_forced_to_enemy_and_retains_every_other_fact(tmp_path):
    parts = fixture(tmp_path)
    _, before, _, _, _, _, _, _ = parts
    after = apply(parts)
    assert after.cast.actors[0].proposal.roles[0].relationship == "ally"
    assert after.cast.actors[0].proposal.no_badge_reason is None
    left, right = owner_state(before), owner_state(after)
    for value in (left, right):
        proposal = value["cast"]["actors"][0]["proposal"]
        for field in ("roles", "no_badge_reason", "no_badge_evidence_ids"):
            proposal.pop(field)
    assert left == right
    assert before.cast.actors[0].proposal.roles == []


def test_real_selector_derivation_and_page_projection_change_only_targeted_badge(tmp_path):
    parts = fixture(tmp_path)
    basis, entries, selected, proposal, scope, _, _, options = parts
    after = apply(parts)
    new = finalize_selection(proposal, basis=basis, entries=after, library=options["library"])
    assert new.characters[0].initial_roles.shared == "ally"
    page, _ = published(entries.cast)
    result = project_cast_role_page(page, selected, new, scope.actor_role_revisions)
    assert result.characters[0].initial_roles.shared == "ally"
    old, current = page.model_dump(mode="json"), result.model_dump(mode="json")
    old["characters"][0]["initial_roles"] = current["characters"][0]["initial_roles"]
    assert old == current
    assert result.at_a_glance == page.at_a_glance
    assert result.history_sections == page.history_sections


@pytest.mark.parametrize("defect", ["blocked", "unsupported", "future", "qualification", "digest", "missing", "duplicate", "foreign"])
def test_independent_check_cannot_silently_clear_a_source_problem(tmp_path, defect):
    parts = fixture(tmp_path)
    raw = parts[6].model_dump(mode="json")
    if defect == "blocked":
        raw["disposition"] = "blocked"
    elif defect in {"unsupported", "future", "qualification"}:
        raw["rows"][0][{"unsupported": "supported", "future": "opening_safe", "qualification": "qualification_preserved"}[defect]] = False
    elif defect == "digest":
        raw["proposal_sha256"] = "0" * 64
    elif defect == "missing":
        raw["rows"] = []
    elif defect == "duplicate":
        raw["rows"] *= 2
    elif defect == "foreign":
        raw["rows"][0]["evidence_ids"] = ["ev-never-delivered"]
    check = CastRoleReturnAssessment.model_validate_json(canonical_bytes(raw))
    with pytest.raises(ValueError):
        apply(parts, assessment=check)


@pytest.mark.parametrize("defect", ["context", "missing", "duplicate", "foreign", "blocked"])
def test_source_owner_cannot_expand_actors_or_borrow_evidence(tmp_path, defect):
    parts = fixture(tmp_path)
    raw = parts[5].model_dump(mode="json")
    if defect == "context":
        raw["context_sha256"] = "0" * 64
    elif defect == "missing":
        raw["rows"] = []
    elif defect == "duplicate":
        raw["rows"] *= 2
    elif defect == "foreign":
        raw["rows"][0]["roles"][0]["evidence_ids"] = ["ev-foreign"]
    else:
        raw["disposition"] = "blocked"
    proposal = CastRoleReturnProposal.model_validate_json(canonical_bytes(raw))
    with pytest.raises(ValueError):
        apply(parts, proposal=proposal)


@pytest.mark.parametrize("defect", ["cast", "role", "actor", "evidence", "delivery"])
def test_exact_old_scope_and_admitted_originals_are_required(tmp_path, defect):
    parts = fixture(tmp_path)
    scope = parts[4]
    if defect == "cast":
        scope.prior_cast_sha256 = "0" * 64
    elif defect == "role":
        scope.actor_role_revisions[next(iter(scope.actor_role_revisions))] = "0" * 64
    elif defect == "actor":
        scope.actor_role_revisions["missing-actor"] = "0" * 64
    elif defect == "evidence":
        scope.actor_evidence_ids[next(iter(scope.actor_evidence_ids))] = ("ev-foreign",)
    with pytest.raises(ValueError):
        apply(parts, **({"delivered": set()} if defect == "delivery" else {}))


def test_future_enemy_cannot_become_an_opening_badge(tmp_path):
    parts = fixture(tmp_path, later_created=True)
    with pytest.raises(ValueError, match="initial|Later-created"):
        apply(parts)


@pytest.mark.parametrize("extra", ["disclosure", "candidate", "presence_kind"])
def test_native_role_row_does_not_grant_identity_or_spoiler_rights(extra):
    raw = dict(actor_id="guardian", roles=[], no_badge_reason="No opening relationship exists.",
        no_badge_evidence_ids=["ev-original"])
    raw[extra] = {}
    with pytest.raises(ValidationError):
        CastRoleReturnRow.model_validate_json(canonical_bytes(raw))


@pytest.mark.parametrize("field", ["history", "caption", "identity", "disclosure", "other_role"])
def test_page_projection_rejects_unrelated_selection_or_page_changes(tmp_path, field):
    parts = fixture(tmp_path)
    basis, entries, selected, proposal, scope, _, _, options = parts
    new = finalize_selection(proposal, basis=basis, entries=apply(parts), library=options["library"])
    if field == "identity":
        new.characters[0].revealed_identity.name = "Invented Identity"
    elif field == "disclosure":
        new.characters[0].disclosure.presence_is_spoiler = True
    elif field == "other_role":
        new.characters[1].initial_roles.shared = "neutral"
    page, _ = published(entries.cast)
    if field == "history":
        # A mutated selection's non-role data must fail. There is deliberately
        # no manuscript rewrite API in this component.
        new.name = "Another Place"
    elif field == "caption":
        new.parent_zone_id = "zone-another"
    with pytest.raises(ValueError, match="more than targeted"):
        project_cast_role_page(page, selected, new, scope.actor_role_revisions)


def test_supported_no_badge_is_a_valid_terminal_answer_not_automatic_neutral(tmp_path):
    parts = fixture(tmp_path)
    basis, entries, selected, _, scope, owner, check, _ = parts
    raw = owner.model_dump(mode="json")
    raw["rows"][0].update(roles=[], no_badge_reason="Source does not support an opening relationship.",
        no_badge_evidence_ids=list(scope.actor_evidence_ids[next(iter(scope.actor_evidence_ids))]))
    proposal = CastRoleReturnProposal.model_validate_json(canonical_bytes(raw))
    check = check.model_copy(update={"proposal_sha256": digest(proposal.model_dump(mode="json"))})
    context = cast_role_return_context(basis, entries, selected, scope)
    validate_role_proposal(proposal, context, entries.offered_evidence_ids)
    validate_role_assessment(check, proposal, context, entries.offered_evidence_ids)
    result = apply(parts, proposal=proposal, assessment=check)
    assert result.cast.actors[0].proposal.roles == []
    assert result.cast.actors[0].proposal.no_badge_reason


def test_source_role_row_rejects_simultaneous_badge_and_no_badge(tmp_path):
    row = fixture(tmp_path)[5].rows[0].model_dump(mode="json")
    row.update(no_badge_reason="Unknown", no_badge_evidence_ids=["ev-original"])
    with pytest.raises(ValidationError, match="obsolete no-badge"):
        CastRoleReturnRow.model_validate_json(canonical_bytes(row))


def test_role_authoring_factory_keeps_actual_draft_and_compiled_text_without_a_writer(tmp_path):
    parts = fixture(tmp_path)
    basis, entries, selected, selector, scope, proposal, assessment, options = parts
    library = options["library"]
    after = apply(parts)
    new_selection = finalize_selection(selector, basis=basis, entries=after, library=library)
    page, _ = published(entries.cast)
    eid = proposal.rows[0].roles[0].evidence_ids[0]
    _, parent_plan, plan_proposal = plan_for(page, library, [{"evidence_id": eid}], selection=selected)
    draft = draft_for(page, eid)
    bound = bind_author_prose(draft, prepared_plan=parent_plan, selection=selected, library=library,
        offered_evidence_ids=entries.offered_evidence_ids, lore_targets=[], source_packet=basis.source_packet)
    prepared = finalize_bound_links(bound, [], library=library)
    context = cast_role_return_context(basis, entries, selected, scope)
    binding = GuideArtifactBinding(root_id="unit", path="request.json", raw_sha256="1" * 64,
        canonical_payload_sha256="2" * 64)
    scope.model_dump = lambda **kwargs: dict(prior_cast_sha256=scope.prior_cast_sha256,
        actor_role_revisions=scope.actor_role_revisions, actor_evidence_ids=scope.actor_evidence_ids)
    receipt = CastRoleReturnReceipt(authority=binding, scope_sha256=digest(scope.model_dump()),
        context_sha256=digest(context), owner_phase=binding, assessment_phase=binding,
        proposal_sha256=digest(proposal.model_dump(mode="json")), assessment_sha256=digest(assessment.model_dump(mode="json")),
        original_records_sha256="3" * 64, successor_entries_sha256=digest(owner_state(after)),
        successor_selection_sha256=digest(new_selection.model_dump(mode="json")), previous=None)
    role_result = CastRoleReturnResult(after, new_selection, receipt, {})
    accounts = [key for chapter in plan_proposal.chapters for key in chapter.account_keys]
    result = rebind_cast_role_authoring(role_result, scope, original_draft_payload=draft.model_dump(mode="json"),
        prior_bound=bound, plan_proposal=plan_proposal, parent_plan=parent_plan, parent_selection=selected,
        parent_plan_proposal_sha256=digest(plan_proposal.model_dump(mode="json")), selection=new_selection,
        depiction_key="opening", library=library, offered_evidence_ids=entries.offered_evidence_ids,
        lore_targets=[], source_packet=basis.source_packet, required_account_keys=accounts,
        allowed_account_keys=accounts, prior_prepared=prepared)
    assert isinstance(result.receipt, CastRoleAuthoringReceipt)
    assert result.receipt.writer_phases == result.receipt.writing_calls == 0
    assert result.receipt.writer_operation_id is None and not result.receipt.prose_changed
    assert not result.receipt.binding_only_revalidation and not result.receipt.whole_plain_page_preserved
    assert result.receipt.field_evidence_preserved and result.receipt.raw_link_intentions_preserved
    assert result.prepared.page.characters[0].initial_roles.shared == "ally"
    expected = deepcopy(draft.model_dump(mode="json"))
    expected["page"]["characters"][0]["initial_roles"]["shared"] = "ally"
    assert result.bound.draft.model_dump(mode="json") == expected
    assert result.plan.plan.chapters == parent_plan.plan.chapters
    assert result.prepared.page.at_a_glance == prepared.page.at_a_glance
    assert bound.draft == draft
    before_records = role_preserved_records(entries, selected, draft, plan_proposal, parent_plan, scope.actor_role_revisions)
    after_records = role_preserved_records(after, new_selection, result.bound.draft,
        plan_proposal, result.plan, scope.actor_role_revisions)
    assert before_records == after_records
    with_receipt = replace(after, source_packet={**after.source_packet, "cast_role_return": receipt.model_dump(mode="json")},
        phase_paths=(*after.phase_paths, binding.path, binding.path))
    assert role_preserved_records(with_receipt, new_selection, result.bound.draft,
        plan_proposal, result.plan, scope.actor_role_revisions) == before_records
    changed = result.bound.draft.model_copy(deep=True)
    changed.page.history_sections[0].body.text += " Invented causal detail."
    assert role_preserved_records(with_receipt, new_selection, changed,
        plan_proposal, result.plan, scope.actor_role_revisions)["raw_author_payload"] != before_records["raw_author_payload"]
    with pytest.raises(ValueError, match="appended native phases"):
        role_preserved_records(replace(with_receipt, phase_paths=after.phase_paths), new_selection,
            result.bound.draft, plan_proposal, result.plan, scope.actor_role_revisions)
    for key, value in (("writing_calls", 1), ("writer_phases", 1), ("prose_changed", True),
            ("binding_only_revalidation", True), ("field_evidence_preserved", False),
            ("raw_link_intentions_preserved", False)):
        with pytest.raises(ValidationError):
            CastRoleAuthoringReceipt.model_validate_json(canonical_bytes({**result.receipt.model_dump(mode="json"), key: value}))
