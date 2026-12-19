"""Independent cast floors survive writing, disclosure and relationship choices."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from pipeline.addon.guide_v2 import project_guide
from pipeline.contracts.guide_v2 import CharacterEntry, InstanceGuideV2, ViewContext
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_cast import (
    CastActorProposal,
    CastResearchPayload,
    CastSemanticReview,
    CharacterFieldProof,
    finalize_cast_research,
    validate_cast_publication,
)
from pipeline.research.models import PageBriefPayload
from pipeline.research.normalization import normalize_html
from pipeline.research.runtime import digest


def setup(tmp_path, count=12, *, first_later_created=False, first_presence=None):
    store = CaptureStore(tmp_path / "objects")
    body = "<h2>Current inhabitants</h2>" + "".join(
        (first_presence if n == 1 and first_presence is not None else
         "<p>Guard 1 does not exist when visitors arrive. This stone guardian is intended to defend Observed Citadel. It takes shape later and attacks intruders.</p>"
         if n == 1 and first_later_created else
         f"<p>Guard {n} is a current guardian in Observed Citadel. Guard {n} is an {'ally' if n == 1 else 'enemy'} to both Alliance and Horde. Guard {n} watches the gate.</p>")
        for n in range(1, count + 1)
    )
    raw = body.encode()
    cap = normalize_html(
        raw,
        identity=SourceIdentity(
            wiki_id="warcraft-en",
            page_id=50,
            revision_id=60,
            canonical_title="Observed Citadel",
            canonical_url="https://warcraft.wiki.gg/wiki/Observed_Citadel",
        ),
        raw_object_hash=store.put_raw(raw),
    )
    store.put_capture(cap)
    view = SourceView(capture_digests=(cap.digest,))
    store.put_view(view)
    library = CaptureLibrary(
        store,
        view,
        bindings={
            cap.digest: CaptureBinding(
                project_page_id="instance-citadel", entity_type="instance", source_role="primary"
            )
        },
    )
    doc = next(iter(library.documents))
    units = library.read(doc, max_chars=30000)["units"]
    actors = []
    rows = []
    for n, unit in enumerate(units, 1):
        eid = unit["evidence_id"]
        actors.append(
            dict(
                candidate=dict(
                    key=f"guard-{n}",
                    kind="character",
                    observed_name=f"Guard {n}",
                    identity_evidence_ids=[eid],
                    type_description="guardian",
                    type_evidence_ids=[eid],
                    local_relation="Guards the citadel",
                    local_relation_evidence_ids=[eid],
                    scope=dict(
                        depiction_key="opening",
                        representation_refs=["retail-citadel"],
                        applicability="current",
                        evidence_ids=[eid],
                        qualification=None,
                    ),
                    audience="shared",
                    audience_evidence_ids=[eid],
                ),
                presence_kind="ordinary",
                presence_description="Current guardian in the citadel",
                presence_evidence_ids=[eid],
                roles=[
                    dict(
                        audience="shared",
                        relationship="ally" if n == 1 else "enemy",
                        evidence_ids=[eid],
                        reason="Explicit initial relationship",
                    )
                ],
                no_badge_reason=None,
                no_badge_evidence_ids=[],
                disclosure={},
                identity_disclosure_evidence_ids=[],
                presence_disclosure_evidence_ids=[],
                disclosure_basis="ordinary_known_identity",
                disclosure_reason="Already known presence",
            )
        )
        rows.append(
            dict(
                key=f"row-{n}",
                observed_name=f"Guard {n}",
                classification="mini_boss" if n == 2 else "boss",
                actor_keys=[f"guard-{n}"],
                evidence_ids=[eid],
                classification_evidence_ids=[eid],
                reason="Synthetic inspected roster entry",
            )
        )
    payload = CastResearchPayload.model_validate(
        dict(
            rows=rows,
            actors=actors,
            source_coverage_evidence_ids=[units[0]["evidence_id"]],
            source_gaps=[],
        )
    )
    brief = PageBriefPayload.model_validate(
        dict(
            depiction=dict(
                label="Citadel",
                representation="Current retained incarnation",
                local_situation="Opening state",
                status="unresolved",
                evidence_ids=[],
                entry_basis=dict(
                    representation_evidence_ids=[],
                    local_state_evidence_ids=[],
                    reason="Separate boundary review",
                ),
                alternative_or_null=None,
            ),
            accounts=[],
            constraints=[],
            open_questions=[],
            omissions=[],
        )
    )
    options = dict(
        brief=brief,
        library=library,
        instance_id="instance-citadel",
        depiction_key="opening",
        offered_evidence_ids=set(library._records),
        offered_documents=set(library.documents),
        applicable_representation_refs={"retail-citadel"},
        observed_roster_keys=[row.key for row in payload.rows],
        required_roster_keys=[row.key for row in payload.rows],
    )
    return payload, options


def published(cast):
    entries = []
    proofs = []
    for actor in cast.actors:
        proposal = actor.proposal
        portrait = dict(
            name=proposal.candidate.observed_name,
            description=dict(
                text=proposal.candidate.observed_name + " watches the gate.", segments=[]
            ),
        )
        entries.append(
            CharacterEntry.model_validate(
                dict(
                    id=actor.id,
                    audience=proposal.candidate.audience,
                    initial_roles={role.audience: role.relationship for role in proposal.roles},
                    disclosure=proposal.disclosure.model_dump(),
                    default=None if proposal.disclosure.presence_is_spoiler else portrait,
                    revealed=portrait,
                )
            )
        )
        for view in ("default", "revealed"):
            if view == "default" and proposal.disclosure.presence_is_spoiler:
                continue
            for field in ("name", "description"):
                proofs.append(
                    CharacterFieldProof(
                        character_id=actor.id,
                        field_path=f"/{view}/{field}",
                        evidence_ids=proposal.candidate.identity_evidence_ids,
                    )
                )
    page = InstanceGuideV2.model_validate(
        dict(
            schema_version="instance_guide.v2",
            instance_id="instance-citadel",
            parent_zone_id="zone-valley",
            name="Observed Citadel",
            wiki_url="https://warcraft.wiki.gg/wiki/Observed_Citadel",
            at_a_glance={"text": "An old fortress watches the road."},
            overview={"text": "The fortress once sheltered the river wardens."},
            history_sections=[
                dict(
                    id="foundation",
                    heading="The river wardens",
                    body={
                        "text": "The river wardens, guardians of the valley, raised this fortress."
                    },
                )
            ],
            characters=[entry.model_dump(mode="json") for entry in entries],
        )
    )
    return page, proofs


def check(page, cast, proofs, options, review=True, **kwargs):
    receipt = (
        CastSemanticReview(
            inventory_sha256=digest(cast.model_dump(mode="json")),
            page_sha256=digest(page.model_dump(mode="json")),
            disposition="pass",
            reviewed_actor_ids=[entry.id for entry in page.characters],
            complete_roster_reviewed=True,
            reason="Synthetic independent review",
        )
        if review
        else None
    )
    return validate_cast_publication(
        page,
        cast,
        field_proofs=proofs,
        library=options["library"],
        offered_evidence_ids=options["offered_evidence_ids"],
        offered_documents=options["offered_documents"],
        semantic_review=receipt,
        **kwargs,
    )


def test_all_required_actors_and_miniboss_survive_more_than_ten(tmp_path):
    payload, options = setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    assert len(cast.inventory.actors) == 12
    assert all(actor.inclusion == "required" for actor in cast.inventory.actors)
    assert cast.inventory.actors[1].encounter_classification == "mini_boss"
    page, proofs = published(cast)
    assert check(page, cast, proofs, options).disposition == "pass"
    assert len(project_guide(page, ViewContext())["characters"]) == 12
    page.characters = page.characters[:10]
    assert check(page, cast, proofs, options).disposition == "blocked"


def test_writer_empty_rows_cannot_erase_independent_roster(tmp_path):
    payload, options = setup(tmp_path, 2)
    empty = payload.model_copy(update={"rows": [], "actors": []})
    cast = finalize_cast_research(empty, **options)
    assert len(cast.gaps) == 2
    page, proofs = published(cast)
    assert check(page, cast, proofs, options).disposition == "blocked"


def test_friendly_encounter_participant_stays_ally_in_both_views(tmp_path):
    payload, options = setup(tmp_path, 2)
    cast = finalize_cast_research(payload, **options)
    page, proofs = published(cast)
    assert cast.inventory.actors[0].encounter_classification == "boss"
    for disclosure in ("concealed", "revealed"):
        card = project_guide(page, ViewContext(disclosure=disclosure))["characters"][0]
        assert card["role"] == "Ally" and "boss" not in str(card).lower()
    assert check(page, cast, proofs, options).disposition == "pass"


def test_selected_significant_participant_is_retained_outside_required_encounter_floor(tmp_path):
    payload, options = setup(tmp_path, 1)
    payload.rows[0].classification = "participant"
    options["required_roster_keys"] = []
    cast = finalize_cast_research(payload, **options)
    assert cast.inventory.actors[0].inclusion == "significant"
    page, proofs = published(cast)
    assert check(page, cast, proofs, options).disposition == "pass"
    page.characters = []
    result = check(page, cast, proofs, options)
    assert result.disposition == "blocked"
    assert any("Selected significant actor" in gap for gap in result.gaps)


def test_ordinary_participant_exclusion_keeps_source_row_without_forcing_a_portrait(tmp_path):
    payload, options = setup(tmp_path, 4)
    payload.rows[2].classification = "participant"
    ordinary = payload.rows[3]
    ordinary.classification = "participant"
    ordinary.actor_keys = []
    ordinary.reason = "An ordinary guardian type, without a distinct story role warranting a portrait"
    payload.actors.pop()
    options["required_roster_keys"] = ["row-1", "row-2"]

    cast = finalize_cast_research(payload, **options)
    assert not cast.gaps
    assert [actor.inclusion for actor in cast.inventory.actors] == [
        "required",
        "required",
        "significant",
    ]
    retained = cast.rows[3]
    assert retained.proposal == ordinary
    assert retained.actor_ids == []
    assert {proof.evidence_id for proof in retained.source_evidence} == set(
        ordinary.evidence_ids + ordinary.classification_evidence_ids
    )
    page, proofs = published(cast)
    assert check(page, cast, proofs, options).disposition == "pass"
    assert len(project_guide(page, ViewContext())["characters"]) == 3

    page.characters.pop()
    result = check(page, cast, proofs, options)
    assert any("Selected significant actor" in gap for gap in result.gaps)
    assert result.disposition == "blocked"

    payload.rows.pop()
    incomplete = finalize_cast_research(payload, **options)
    assert "Inspected roster row remains unresolved: row-4" in incomplete.gaps


@pytest.mark.parametrize("classification", ["boss", "mini_boss", "duplicate_form"])
def test_required_encounter_kinds_cannot_omit_actor_mapping(tmp_path, classification):
    payload, options = setup(tmp_path, 1)
    payload.rows[0].classification = classification
    payload.rows[0].actor_keys = []
    with pytest.raises(ValidationError, match="must map to real actor records"):
        finalize_cast_research(payload, **options)


def test_unmapped_participant_cannot_bypass_independent_required_floor(tmp_path):
    payload, options = setup(tmp_path, 1)
    payload.rows[0].classification = "participant"
    payload.rows[0].actor_keys = []
    payload.rows[0].reason = "Attempted exclusion despite independent required coverage"
    payload.actors = []
    cast = finalize_cast_research(payload, **options)
    assert "Required roster row has no supported required actor mapping: row-1" in cast.gaps
    page, proofs = published(cast)
    result = check(page, cast, proofs, options)
    assert result.disposition == "blocked"
    assert "Independent required roster floor is not fully covered" in result.gaps


@pytest.mark.parametrize("field", ["reason", "evidence_ids", "classification_evidence_ids"])
def test_unmapped_participant_keeps_reason_and_original_proof_requirements(tmp_path, field):
    payload, options = setup(tmp_path, 1)
    row = payload.rows[0]
    row.classification = "participant"
    row.actor_keys = []
    setattr(row, field, "" if field == "reason" else [])
    options["required_roster_keys"] = []
    with pytest.raises(ValidationError):
        finalize_cast_research(payload, **options)


def test_roster_identity_feedback_reports_all_row_and_actor_mismatches(tmp_path):
    payload, options = setup(tmp_path, 3)
    for index, row in enumerate(payload.rows):
        row.actor_keys = [f"guard-{(index + 1) % 3 + 1}"]
    payload.rows[0].observed_name = "Unread guardian"
    with pytest.raises(ValueError) as error:
        finalize_cast_research(payload, **options)
    feedback = str(error.value)
    assert "Roster row name has not been read in its original evidence: row-1" in feedback
    assert feedback.count("Roster mapping does not identify its actor or observed alias") == 3
    for row, actor in (("row-1", "guard-2"), ("row-2", "guard-3"), ("row-3", "guard-1")):
        assert f"row={row}, actor={actor}" in feedback
    assert "literally read private alias" in feedback


def test_groups_keep_distinct_people_and_duplicate_forms_reuse_actor(tmp_path):
    payload, options = setup(tmp_path, 2)
    group = payload.rows[0].model_copy(
        update={
            "actor_keys": ["guard-1", "guard-2"],
            "evidence_ids": [*payload.rows[0].evidence_ids, *payload.rows[1].evidence_ids],
        }
    )
    form = payload.rows[1].model_copy(
        update={"classification": "duplicate_form", "actor_keys": ["guard-2"]}
    )
    payload = payload.model_copy(update={"rows": [group, form]})
    cast = finalize_cast_research(payload, **options)
    assert len(cast.inventory.actors) == 2
    assert len(cast.rows[0].actor_ids) == 2
    assert cast.rows[1].actor_ids == [cast.inventory.actors[1].id]
    page, proofs = published(cast)
    assert check(page, cast, proofs, options).covered_roster_keys == ["row-1", "row-2"]


def test_unknown_relationship_is_reviewed_no_badge_not_neutral(tmp_path):
    payload, options = setup(tmp_path, 2, first_later_created=True)
    actor = payload.actors[0]
    actor.roles = []
    actor.no_badge_reason = "No initial relationship exists for this later-created actor"
    actor.no_badge_evidence_ids = actor.presence_evidence_ids
    actor.presence_kind = "later_created"
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = actor.presence_evidence_ids
    actor.disclosure_basis = "explicit_presence_secret"
    cast = finalize_cast_research(payload, **options)
    assert cast.inventory.actors[0].later_created and cast.inventory.actors[0].conditional_presence
    page, proofs = published(cast)
    default = project_guide(page, ViewContext())
    assert "Guard 1" not in str(default)
    revealed = project_guide(page, ViewContext(disclosure="revealed"))["characters"][0]
    assert revealed["name"] == "Guard 1" and "role" not in revealed
    assert check(page, cast, proofs, options).disposition == "pass"
    assert check(page, cast, proofs, options).covered_roster_keys == ["row-1", "row-2"]
    page.characters.pop(0)
    assert check(page, cast, proofs, options).disposition == "blocked"
    actor.no_badge_evidence_ids = []
    with pytest.raises(ValidationError, match="no-badge"):
        finalize_cast_research(payload, **options)


def test_later_created_actor_cannot_use_future_hostility_as_an_initial_role(tmp_path):
    payload, options = setup(tmp_path, 1, first_later_created=True)
    actor = payload.actors[0]
    actor.presence_kind = "later_created"
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = actor.presence_evidence_ids
    actor.disclosure_basis = "explicit_presence_secret"
    actor.roles[0].relationship = "enemy"
    actor.roles[0].reason = "At its first active appearance it attacks intruders"
    assert "attacks intruders" in options["library"].record(actor.roles[0].evidence_ids[0])["text"]
    with pytest.raises(ValidationError, match="no relationship at the guide opening"):
        finalize_cast_research(payload, **options)


def test_later_created_actor_cannot_publish_its_presence_as_ordinary_known_identity(tmp_path):
    payload, options = setup(tmp_path, 1, first_later_created=True)
    actor = payload.actors[0]
    actor.presence_kind = "later_created"
    actor.roles = []
    actor.no_badge_reason = "No actor exists at the opening"
    actor.no_badge_evidence_ids = actor.presence_evidence_ids
    with pytest.raises(ValidationError, match="protected presence"):
        finalize_cast_research(payload, **options)


@pytest.mark.parametrize("presence_kind", ["ordinary", "conditional", "spirit", "voice"])
def test_existing_presence_kinds_keep_supported_opening_ally_and_default_card(tmp_path, presence_kind):
    payload, options = setup(tmp_path, 1)
    payload.actors[0].presence_kind = presence_kind
    cast = finalize_cast_research(payload, **options)
    page, proofs = published(cast)
    for disclosure in ("concealed", "revealed"):
        visible = project_guide(page, ViewContext(disclosure=disclosure))["characters"][0]
        assert visible["name"] == "Guard 1" and visible["role"] == "Ally"
    assert check(page, cast, proofs, options).disposition == "pass"


def test_unknown_audience_remains_blocking_not_shared(tmp_path):
    payload, options = setup(tmp_path, 1)
    payload.actors[0].candidate.audience = "unknown"
    cast = finalize_cast_research(payload, **options)
    assert cast.inventory.actors[0].audience == "unknown" and any(
        "Audience" in gap for gap in cast.gaps
    )


def test_conditional_presence_does_not_automatically_become_spoiler(tmp_path):
    payload, options = setup(tmp_path, 1)
    payload.actors[0].presence_kind = "conditional"
    cast = finalize_cast_research(payload, **options)
    assert cast.inventory.actors[0].conditional_presence
    assert not cast.actors[0].proposal.disclosure.presence_is_spoiler
    page, proofs = published(cast)
    assert check(page, cast, proofs, options).disposition == "pass"


def test_hidden_real_record_counts_as_required_coverage(tmp_path):
    payload, options = setup(tmp_path, 1)
    actor = payload.actors[0]
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = actor.presence_evidence_ids
    actor.disclosure_basis = "explicit_presence_secret"
    cast = finalize_cast_research(payload, **options)
    page, proofs = published(cast)
    assert project_guide(page, ViewContext())["characters"] == []
    assert len(project_guide(page, ViewContext(disclosure="revealed"))["characters"]) == 1
    assert check(page, cast, proofs, options).disposition == "pass"


def test_depth_only_cannot_establish_secret_and_positive_proof_is_required(tmp_path):
    payload, _ = setup(tmp_path, 1)
    raw = payload.actors[0].model_dump(mode="json")
    raw["disclosure_basis"] = "deep_in_instance"
    with pytest.raises(ValidationError):
        CastActorProposal.model_validate(raw)
    raw["disclosure_basis"] = "explicit_identity_reveal"
    raw["disclosure"]["identity_is_spoiler"] = True
    with pytest.raises(ValidationError, match="positive"):
        CastActorProposal.model_validate(raw)


def test_old_cast_and_objects_do_not_satisfy_required_floor(tmp_path):
    payload, options = setup(tmp_path, 2)
    payload.rows[0].classification = "historical"
    payload.rows[0].actor_keys = []
    payload.rows[1].classification = "incidental_object"
    payload.rows[1].actor_keys = []
    payload.actors = []
    cast = finalize_cast_research(payload, **options)
    assert not cast.inventory.actors and len(cast.gaps) == 2


def test_role_change_or_missing_field_proof_blocks_publication(tmp_path):
    payload, options = setup(tmp_path, 1)
    cast = finalize_cast_research(payload, **options)
    page, proofs = published(cast)
    page.characters[0].initial_roles.shared = "enemy"
    assert check(page, cast, proofs, options).disposition == "blocked"
    page.characters[0].initial_roles.shared = "ally"
    assert check(page, cast, proofs[1:], options).disposition == "blocked"
    assert check(page, cast, proofs, options, review=False).disposition == "blocked"


def test_stale_semantic_review_does_not_certify_edited_text(tmp_path):
    payload, options = setup(tmp_path, 1)
    cast = finalize_cast_research(payload, **options)
    page, proofs = published(cast)
    receipt = CastSemanticReview(
        inventory_sha256=digest(cast.model_dump(mode="json")),
        page_sha256=digest(page.model_dump(mode="json")),
        disposition="pass",
        reviewed_actor_ids=[entry.id for entry in page.characters],
        complete_roster_reviewed=True,
        reason="Independent check",
    )
    page.overview.text = "An edited paragraph."
    result = validate_cast_publication(
        page,
        cast,
        field_proofs=proofs,
        library=options["library"],
        offered_evidence_ids=options["offered_evidence_ids"],
        offered_documents=options["offered_documents"],
        semantic_review=receipt,
    )
    assert result.disposition == "blocked"


def test_unread_and_wrong_scope_proofs_are_rejected(tmp_path):
    payload, options = setup(tmp_path, 1)
    with pytest.raises(ValueError, match="delivered"):
        finalize_cast_research(payload, **{**options, "offered_evidence_ids": set()})
    with pytest.raises(ValueError, match="rejected"):
        finalize_cast_research(
            payload,
            **{**options, "rejected_scope_evidence_ids": payload.actors[0].presence_evidence_ids},
        )
