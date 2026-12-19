"""A mixed identity submission stays rejected with enough context to correct it."""

from copy import deepcopy

import pytest
from test_guide_opening_contact import contact_case, coordinates, validate
from test_guide_story_access import access_catalog

from pipeline.research.guide_maps import resolve_opening_contact_map


def test_npc_only_contact_proof_still_resolves_and_mixed_proof_names_its_error(tmp_path):
    case = contact_case(tmp_path)
    opening = validate(case)
    proposal = coordinates(case)
    wrong_id = case.narrative.field_evidence["description"][0]
    # Narrative proof is necessary and valid in its own scope, not NPC identity.
    proposal.route_scope_evidence_ids = [wrong_id]
    arguments = {
        "opening": opening,
        "catalog": access_catalog(),
        "library": case.library,
        "offered_evidence_ids": case.offered,
        "depiction_key": "standing",
    }
    resolved = resolve_opening_contact_map(proposal, **arguments)
    assert resolved.status == "resolved" and resolved.target.ui_map_id == 33

    mixed = proposal.model_copy(deep=True)
    mixed.contact_evidence_ids.append(wrong_id)
    before = deepcopy(mixed.model_dump(mode="json"))
    with pytest.raises(ValueError, match="Opening-contact coordinate proof") as caught:
        resolve_opening_contact_map(mixed, **arguments)
    message = str(caught.value)
    assert wrong_id in message
    assert case.narrative.document_id in message
    assert opening.contact_document_id in message
    assert "contact_evidence_ids" in message
    assert mixed.model_dump(mode="json") == before
    assert proposal.route_scope_evidence_ids == [wrong_id]
