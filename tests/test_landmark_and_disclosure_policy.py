"""New editorial choices stay consistent without rewriting archive meaning."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_guide_cast import check, published, setup
from test_guide_entries import basis_for, entries_for, selection_unit_owner_inputs
from test_guide_inventory import candidate, source

from pipeline.addon.guide_v2 import project_guide
from pipeline.contracts.guide_v2 import Landmark, ViewContext
from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_entries import SelectionProposal, selection_phase
from pipeline.research.guide_landmarks import validate_new_landmark_labels
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import ResearchConfiguration


def test_new_selection_uses_catalog_but_archived_descriptive_labels_still_read():
    old = Landmark(id="old-fort", name="Old Fort", place_type="ruins",
        type_label="Ruined Island Fortress", summary={"text": "The old island fortress."})
    assert Landmark.model_validate_json(old.model_dump_json()) == old
    with pytest.raises(ValueError, match="catalog type label"):
        validate_new_landmark_labels([old])
    validate_new_landmark_labels([old.model_copy(update={"type_label": "Ruin"})])
    validate_new_landmark_labels([SimpleNamespace(type_label="Academy")])
    validate_new_landmark_labels([SimpleNamespace(type_label="Mine")])


def test_native_fresh_selection_rejects_improvised_label_before_writing(tmp_path, monkeypatch):
    selection_unit_owner_inputs(monkeypatch)
    library, reads = source(tmp_path)
    city = candidate(reads, "capital city", name="Sunspire", type_description="capital city")
    metadata = PageMetadata("zone-valley", "zone", "Observed Valley",
        "https://warcraft.wiki.gg/wiki/Observed_Valley")
    basis = basis_for(library, metadata, candidates=[city], depiction="current-frame",
        representation="selected-retail")
    eid = city.identity_evidence_ids[0]
    proposal = SelectionProposal.model_validate(dict(landmarks=[dict(
        candidate_id=basis.inventory.candidates[0].id, place_type="city", type_label="Ancient Golden Capital",
        type_evidence_ids=[eid], significance_evidence_ids=[eid], significance_reason="A major settlement.")],
        characters=[], coverage=[dict(section=name, complete=True, evidence_ids=[eid],
            reason="Original coverage account.") for name in ["landmarks", "story_invitations"]], questions=[]))

    class Runner:
        config = ResearchConfiguration(publication_format="guide-v2")
        directory = tmp_path / "run"

        def __init__(self):
            self.library = library

        def save(self, *_):
            pass

        def remaining_before_phase(self, *_):
            return 20

        def phase(self, *args, **kwargs):
            assert "Ruin" in args[5]["landmark_type_catalog"]
            kwargs["semantic_validator"](proposal, set(basis.offered_evidence_ids))
            raise AssertionError("Invalid selection reached writing")

    with pytest.raises(ValueError, match="catalog type label"):
        selection_phase(Runner(), basis, entries_for(basis))


def routine_actor(tmp_path):
    payload, options = setup(tmp_path, 1, first_presence=(
        "<p>Guard 1 is a known stone guardian intended to defend Observed Citadel. "
        "Its routine reassembly happens after visitors arrive. Its role as the "
        "citadel's enemy guardian is already stated before that appearance.</p>"
    ))
    actor = payload.actors[0]
    actor.presence_kind = "later_created"
    actor.conditional_presence = True
    actor.conditional_presence_evidence_ids = list(actor.presence_evidence_ids)
    actor.presence_description = "A known guardian whose routine reassembly occurs later."
    actor.roles[0].relationship = "enemy"
    actor.roles[0].reason = "The opening account already establishes its guard role."
    actor.disclosure_basis = "known_routine_appearance"
    actor.presence_disclosure_evidence_ids = list(actor.presence_evidence_ids)
    actor.disclosure_reason = "Ordinary appearance timing reveals no new identity or plot involvement."
    return payload, options


def test_known_routine_reassembly_retains_timing_and_visible_enemy_profile(tmp_path):
    payload, options = routine_actor(tmp_path)
    cast = finalize_cast_research(payload, **options)
    assert cast.inventory.actors[0].later_created
    assert cast.inventory.actors[0].conditional_presence
    page, proofs = published(cast)
    for portrait in (page.characters[0].default, page.characters[0].revealed):
        assert portrait is not None
        portrait.description.text = "Guard 1 is a stone guardian intended to defend the citadel."
        portrait.description.segments = []
    for disclosure in ("concealed", "revealed"):
        visible = project_guide(page, ViewContext(disclosure=disclosure))["characters"][0]
        assert visible["name"] == "Guard 1" and visible["role"] == "Enemy"
    assert check(page, cast, proofs, options).disposition == "pass"


def test_routine_appearance_cannot_remove_an_independent_identity_secret(tmp_path):
    payload, options = routine_actor(tmp_path)
    actor = payload.actors[0]
    actor.disclosure.identity_is_spoiler = True
    actor.identity_disclosure_evidence_ids = list(actor.presence_evidence_ids)
    with pytest.raises(ValidationError, match="Disclosure basis"):
        finalize_cast_research(payload, **options)
    actor.disclosure_basis = "routine_appearance_identity_reveal"
    cast = finalize_cast_research(payload, **options)
    assert cast.actors[0].proposal.disclosure.identity_is_spoiler
    assert not cast.actors[0].proposal.disclosure.presence_is_spoiler


def test_routine_nonreveal_requires_real_read_originals_and_no_presence_flag(tmp_path):
    payload, options = routine_actor(tmp_path)
    actor = payload.actors[0]
    actor.presence_disclosure_evidence_ids = []
    with pytest.raises(ValidationError, match="positive original presence evidence"):
        finalize_cast_research(payload, **options)
    actor.presence_disclosure_evidence_ids = ["unread-original"]
    with pytest.raises(ValueError, match="unread|delivered|unknown|offered"):
        finalize_cast_research(payload, **options)
    actor.presence_disclosure_evidence_ids = list(actor.presence_evidence_ids)
    actor.disclosure.presence_is_spoiler = True
    with pytest.raises(ValidationError, match="presence revelation"):
        finalize_cast_research(payload, **options)
