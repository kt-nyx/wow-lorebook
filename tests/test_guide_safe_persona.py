"""A sourced public persona remains visible while its canonical identity stays protected."""

from __future__ import annotations

import json

import pytest

from pipeline.addon.guide_v2 import project_guide
from pipeline.contracts.guide_v2 import CharacterPortrait, InstanceGuideV2, ViewContext
from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_entries import SelectionProposal, finalize_selection
from pipeline.research.projection import PageMetadata
from tests.test_guide_cast import setup as cast_setup
from tests.test_guide_entries import basis_for, entries_for


def test_public_persona_is_visible_without_exposing_protected_identity_or_aliases(tmp_path):
    canonical = "Hidden Archivist"
    persona = "Lantern Guide"
    secret_alias = "Vault Custodian"
    canonical_url = "https://warcraft.wiki.gg/wiki/Hidden_Archivist"
    payload, options = cast_setup(tmp_path, count=1, first_presence=(
        "<p>Guard 1 greets visitors to Observed Citadel as Lantern Guide, an ally to both factions. "
        "Lantern Guide is the public persona of Hidden Archivist, also called Vault Custodian. "
        "That underlying identity is revealed only after the opening. "
        '<a href="https://warcraft.wiki.gg/wiki/Hidden_Archivist">Hidden Archivist</a> tends the archive.</p>'
    ))
    actor = payload.actors[0]
    actor.candidate.observed_name = canonical
    actor.candidate.wiki_url = canonical_url
    actor.aliases = ["Guard 1", persona, secret_alias]
    actor.disclosure.identity_is_spoiler = True
    actor.identity_disclosure_evidence_ids = actor.candidate.identity_evidence_ids
    actor.disclosure_basis = "explicit_identity_reveal"
    actor.disclosure_reason = "The public guide's underlying identity is protected at the opening."
    frozen = finalize_cast_research(payload, **options)
    library = options["library"]
    metadata = PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley", instance_type="dungeon")
    basis = basis_for(library, metadata)
    entries = entries_for(basis, cast=frozen)
    proof = actor.candidate.identity_evidence_ids
    proposal = SelectionProposal.model_validate(dict(landmarks=[], characters=[dict(
        actor_id=frozen.actors[0].id, safe_default_name=persona, default_name_evidence_ids=proof)],
        coverage=[dict(section="characters", complete=True, evidence_ids=proof,
            reason="The qualified actor and its public persona are represented.")], questions=[]))
    selected = finalize_selection(proposal, basis=basis, entries=entries, library=library)
    character = selected.characters[0]
    assert selected.inventory_complete
    assert character.initial_roles.shared == "ally"
    assert character.default_identity.name == persona
    assert character.default_identity.approved_names == [persona]
    assert character.default_identity.wiki_url is None and character.default_identity.image is None
    assert character.revealed_identity.name == canonical
    assert character.revealed_identity.wiki_url == canonical_url

    def portrait(spec, text):
        return CharacterPortrait.model_validate({**spec.model_dump(exclude={"approved_names"}),
            "description": {"text": text}})

    page = InstanceGuideV2.model_validate(dict(schema_version="instance_guide.v2", instance_id=metadata.id,
        parent_zone_id=metadata.parent_zone_id, name=metadata.name, wiki_url=metadata.wiki_url,
        at_a_glance={"text": "An old citadel shelters its archive."}, overview={"text": "Its guide welcomes visitors."},
        history_sections=[dict(id="archive", heading="The archive", body={"text": "The citadel preserves old records."})],
        characters=[dict(id=character.id, audience=character.audience, initial_roles=character.initial_roles,
            disclosure=character.disclosure, default=portrait(character.default_identity, "The guide welcomes visitors."),
            revealed=portrait(character.revealed_identity, "The archivist tends the archive."))]))
    concealed = project_guide(page, ViewContext(faction="Alliance", disclosure="concealed"))
    visible = json.dumps(concealed)
    assert persona in visible
    assert all(secret not in visible for secret in [canonical, secret_alias, canonical_url, "Guard 1"])
    assert "approved_names" not in visible and "aliases" not in visible

    proposal.characters[0].safe_default_name = canonical
    with pytest.raises(ValueError, match="cannot expose its canonical name"):
        finalize_selection(proposal, basis=basis, entries=entries, library=library)
