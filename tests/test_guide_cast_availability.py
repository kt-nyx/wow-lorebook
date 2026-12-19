"""An actor's form, conditional availability and disclosure remain independent."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from test_guide_cast import check, published, setup

from pipeline.addon.guide_v2 import project_guide
from pipeline.contracts.guide_v2 import ViewContext
from pipeline.research.guide_cast import (
    CastActorProposal,
    CastResearchPayload,
    FinalizedCast,
    finalize_cast_research,
)
from pipeline.research.models import schema_for_model


def conditional_actor(tmp_path, kind="spirit"):
    condition = "Only a ringing bell makes Guard 1 perceptible within the citadel."
    original = (f"<p>Guard 1 is an existing {kind} in Observed Citadel and an ally to both Alliance and Horde. "
                + condition + "</p>")
    payload, options = setup(tmp_path, 1, first_presence=original)
    actor = payload.actors[0]
    actor.presence_kind = kind
    actor.presence_description = f"An existing {kind}, perceptible while the bell rings"
    actor.conditional_presence = True
    library = options["library"]
    row = library.record(actor.presence_evidence_ids[0])
    proof = library.read(row["document_id"], selection=row["block_id"], start=row["text"].index(condition),
                         max_chars=len(condition))["units"][0]
    assert proof["text"] == condition
    actor.conditional_presence_evidence_ids = [proof["evidence_id"]]
    options["offered_evidence_ids"] = {*options["offered_evidence_ids"], proof["evidence_id"]}
    return payload, options


@pytest.mark.parametrize("kind", ["spirit", "voice"])
def test_existing_conditional_forms_preserve_condition_proof_initial_role_and_default_card(tmp_path, kind):
    payload, options = conditional_actor(tmp_path, kind)
    cast = finalize_cast_research(payload, **options, require_explicit_presence=True)
    actor, = cast.inventory.actors
    assert actor.conditional_presence and not actor.later_created
    assert cast.actors[0].proposal.presence_kind == kind
    condition_id, = payload.actors[0].conditional_presence_evidence_ids
    condition = next(proof for proof in cast.actors[0].source_evidence if proof.evidence_id == condition_id)
    assert condition.source_ref in actor.source_refs
    assert options["library"].resolve(condition.source_ref)["text"].startswith("Only a ringing bell")
    page, proofs = published(cast)
    assert not page.characters[0].disclosure.presence_is_spoiler
    assert page.characters[0].initial_roles.shared == "ally"
    assert project_guide(page, ViewContext())["characters"]
    assert check(page, cast, proofs, options).disposition == "pass"


@pytest.mark.parametrize("kind", ["ordinary", "spirit", "voice"])
def test_unconditional_availability_is_explicit_and_does_not_come_from_form(tmp_path, kind):
    payload, options = setup(tmp_path, 1, first_presence=(
        f"<p>Guard 1 is an existing {kind} in Observed Citadel, always present and an ally to Alliance and Horde.</p>"))
    actor = payload.actors[0]
    actor.presence_kind = kind
    actor.conditional_presence = False
    cast = finalize_cast_research(payload, **options, require_explicit_presence=True)
    assert not cast.inventory.actors[0].conditional_presence
    assert not cast.inventory.actors[0].later_created


def test_protected_presence_does_not_imply_conditional_availability(tmp_path):
    payload, options = setup(tmp_path, 1, first_presence=(
        "<p>Guard 1 is a current guardian in Observed Citadel and an ally to Alliance and Horde. "
        "Guard 1 is always present, but the guardian's hidden identity and presence are only revealed later.</p>"))
    actor = payload.actors[0]
    actor.conditional_presence = False
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = actor.presence_evidence_ids
    actor.disclosure_basis = "explicit_presence_secret"
    cast = finalize_cast_research(payload, **options, require_explicit_presence=True)
    assert not cast.inventory.actors[0].conditional_presence
    assert not cast.inventory.actors[0].later_created
    page, proofs = published(cast)
    assert not project_guide(page, ViewContext())["characters"]
    assert check(page, cast, proofs, options).disposition == "pass"


@pytest.mark.parametrize("kind,legacy_condition", [("spirit", False), ("voice", False), ("conditional", True)])
def test_legacy_missing_decision_keeps_historical_derivation_but_cannot_qualify_new_research(tmp_path, kind, legacy_condition):
    payload, options = setup(tmp_path, 1)
    raw = payload.model_dump(mode="json")
    raw["actors"][0]["presence_kind"] = kind
    raw["actors"][0].pop("conditional_presence")
    raw["actors"][0].pop("conditional_presence_evidence_ids")
    legacy = CastResearchPayload.model_validate(raw)
    assert legacy.actors[0].conditional_presence is None
    historical = finalize_cast_research(legacy, **options)
    assert historical.inventory.actors[0].conditional_presence is legacy_condition
    saved = historical.model_dump(mode="json")
    assert FinalizedCast.model_validate(saved).inventory.actors[0].conditional_presence is legacy_condition
    with pytest.raises(ValueError, match="explicit conditional_presence"):
        finalize_cast_research(legacy, **options, require_explicit_presence=True)


def test_new_wire_schema_requests_both_fields_and_strict_boolean_decision(tmp_path):
    schema = schema_for_model(CastResearchPayload)["$defs"]["CastActorProposal"]
    assert {"conditional_presence", "conditional_presence_evidence_ids"} <= set(schema["required"])
    payload, _ = setup(tmp_path, 1)
    raw = payload.actors[0].model_dump(mode="json")
    raw["conditional_presence"] = 1
    with pytest.raises(ValidationError):
        CastActorProposal.model_validate(raw)


@pytest.mark.parametrize("fault", ["missing", "unoffered", "derived", "context", "rejected", "false-with-proof"])
def test_condition_decision_needs_its_own_delivered_original_proof(tmp_path, fault):
    payload, options = conditional_actor(tmp_path)
    actor = payload.actors[0]
    condition_id = actor.conditional_presence_evidence_ids[0]
    if fault == "missing":
        actor.conditional_presence_evidence_ids = []
    elif fault == "unoffered":
        options["offered_evidence_ids"].remove(condition_id)
    elif fault == "derived":
        options["library"]._records[condition_id]["source_provenance"] = "legacy_derived_parser_observation"
    elif fault == "context":
        options["library"]._records[condition_id]["pointer_status"] = "context_only"
    elif fault == "rejected":
        options["rejected_scope_evidence_ids"] = [condition_id]
    else:
        actor.conditional_presence = False
    with pytest.raises(ValueError):
        finalize_cast_research(payload, **options, require_explicit_presence=True)


def test_later_creation_keeps_existing_guards_and_explicit_condition_proof(tmp_path):
    payload, options = setup(tmp_path, 1, first_later_created=True)
    actor = payload.actors[0]
    actor.presence_kind = "later_created"
    actor.roles = []
    actor.no_badge_reason = "No actor exists at the opening"
    actor.no_badge_evidence_ids = actor.presence_evidence_ids
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = actor.presence_evidence_ids
    actor.disclosure_basis = "explicit_presence_secret"
    actor.conditional_presence = False
    with pytest.raises(ValueError, match="unconditional"):
        finalize_cast_research(payload, **options, require_explicit_presence=True)
    actor.conditional_presence = True
    actor.conditional_presence_evidence_ids = actor.presence_evidence_ids
    cast = finalize_cast_research(payload, **options, require_explicit_presence=True)
    assert cast.inventory.actors[0].later_created and cast.inventory.actors[0].conditional_presence
    page, proofs = published(cast)
    assert not page.characters[0].initial_roles.model_dump(exclude_none=True)
    assert not project_guide(page, ViewContext())["characters"]
    assert check(page, cast, proofs, options).disposition == "pass"


def test_legacy_conditional_kind_cannot_be_declared_unconditional(tmp_path):
    payload, options = setup(tmp_path, 1)
    payload.actors[0].presence_kind = "conditional"
    payload.actors[0].conditional_presence = False
    with pytest.raises(ValueError, match="unconditional"):
        finalize_cast_research(payload, **options, require_explicit_presence=True)
