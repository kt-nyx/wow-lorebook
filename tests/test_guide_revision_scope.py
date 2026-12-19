"""A targeted prose correction preserves other reviewed text and its proof."""

import pytest
from test_guide_authoring import draft_for, plain_page, plan_for, sources

from pipeline.research.guide_authoring import (
    bind_author_prose,
    finalize_author_draft,
    validate_prose_revision,
)
from pipeline.research.guide_prose_repair import prose_revision_fields
from pipeline.research.models import Finding


def revision_fixture(tmp_path):
    library, units = sources(tmp_path)
    prior = draft_for(plain_page(), units[0]["evidence_id"])
    selection, plan, _ = plan_for(prior.page, library, units)

    def bind(draft):
        return bind_author_prose(draft, prepared_plan=plan, selection=selection, library=library,
            offered_evidence_ids=set(library._records), lore_targets=[])

    return prior, units, bind


def test_targeted_revision_preserves_other_fields_without_requiring_evidence_row_order(tmp_path):
    prior, units, bind = revision_fixture(tmp_path)
    next(item for item in prior.field_evidence if item.field_path == "/at_a_glance/text").evidence_ids = [
        units[0]["evidence_id"], units[1]["evidence_id"]]
    before = prior.model_dump(mode="json")
    candidate = prior.model_copy(deep=True)
    candidate.page.history_sections[0].body.text = "The wardens protected the settlement's wooded approaches."
    field = "/history_sections/0/body/text"
    next(item for item in candidate.field_evidence if item.field_path == field).evidence_ids = [units[1]["evidence_id"]]
    next(item for item in candidate.field_evidence if item.field_path == "/at_a_glance/text").evidence_ids.reverse()
    candidate.field_evidence.reverse()  # Same paths and bindings, different serialization order.
    validate_prose_revision(bind(candidate), prior_draft=prior, allowed_fields={field})
    assert prior.model_dump(mode="json") == before


@pytest.mark.parametrize("drift", ["glance", "evidence", "removed-evidence"])
def test_targeted_revision_rejects_unrelated_text_or_proof_changes(tmp_path, drift):
    prior, units, bind = revision_fixture(tmp_path)
    candidate = prior.model_copy(deep=True)
    if drift == "glance":
        candidate.page.at_a_glance.text = "An unrelated new description."
        expected = "untouched prose fields"
    else:
        proof = next(item for item in candidate.field_evidence if item.field_path == "/at_a_glance/text")
        if drift == "evidence":
            proof.evidence_ids = [units[1]["evidence_id"]]
        else:
            candidate.field_evidence.remove(proof)
        expected = "untouched field_evidence bindings"
    with pytest.raises(ValueError, match=expected):
        validate_prose_revision(bind(candidate), prior_draft=prior,
            allowed_fields={"/history_sections/0/body/text"})


def test_targeted_revision_rejects_reindexing_the_reviewed_cards(tmp_path):
    prior, _, bind = revision_fixture(tmp_path)
    candidate = prior.model_copy(deep=True)
    candidate.page.landmarks.reverse()
    # Existing structural binding permits an order choice, but a targeted
    # correction must retain the reviewed order underpinning its field paths.
    with pytest.raises(ValueError, match="reviewed entry order"):
        validate_prose_revision(bind(candidate), prior_draft=prior,
            allowed_fields={"/history_sections/0/body/text"})


def test_unrestricted_initial_binding_and_global_link_checks_remain_separate(tmp_path):
    prior, _, bind = revision_fixture(tmp_path)
    candidate = prior.model_copy(deep=True)
    candidate.page.at_a_glance.text = "A first manuscript may choose its own supported wording."
    candidate.page.history_sections[0].body.text = "An independently drafted account."
    bound = bind(candidate)
    assert bound.draft.page.at_a_glance.text == candidate.page.at_a_glance.text
    # Prose scope does not silently copy, approve or repair link proposals.
    validate_prose_revision(bound, prior_draft=prior,
        allowed_fields={"/at_a_glance/text", "/history_sections/0/body/text"})


def test_one_review_target_can_correct_both_stored_leaves_of_a_known_portrait(tmp_path):
    library, units = sources(tmp_path)
    prior = draft_for(plain_page("instance"), units[0]["evidence_id"])
    selection, plan, _ = plan_for(prior.page, library, units)
    prepared = finalize_author_draft(prior, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=[])
    index, original = next((i, actor) for i, actor in enumerate(prior.page.characters)
        if not actor.disclosure.identity_is_spoiler and not actor.disclosure.presence_is_spoiler)
    assert original.default == original.revealed
    path = f"/characters/{index}/default/description/text"
    finding = Finding(key="local-context", code="character-purpose", severity="minor", evidence_ids=[],
        targets=[dict(kind="page", key=selection.page_id, field_or_null=path)],
        explanation="The known inhabitant needs a clearer local purpose.", requested_action="rewrite",
        next_question_or_null=None)
    allowed = prose_revision_fields(draft=prior, plan=plan, prepared_draft=prepared,
        findings=[finding], reader_reviews=[], review_views=[])
    assert allowed == {path, f"/characters/{index}/revealed/description/text"}
    candidate = prior.model_copy(deep=True)
    actor = candidate.page.characters[index]
    actor.default.description.text = actor.revealed.description.text = "The keeper tends the archive's surviving records."
    bound = bind_author_prose(candidate, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=[])
    validate_prose_revision(bound, prior_draft=prior, allowed_fields=allowed)


def test_protected_portraits_do_not_gain_counterpart_permission_from_matching_text(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page("instance")
    index, actor = next((i, actor) for i, actor in enumerate(page.characters)
        if actor.disclosure.identity_is_spoiler and actor.default is not None
        and actor.default.name != actor.revealed.name)
    actor.default.description.text = actor.revealed.description.text
    prior = draft_for(page, units[0]["evidence_id"])
    selection, plan, _ = plan_for(prior.page, library, units)
    prepared = finalize_author_draft(prior, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=[])
    path = f"/characters/{index}/default/description/text"
    finding = Finding(key="safe-context", code="character-purpose", severity="minor", evidence_ids=[],
        targets=[dict(kind="page", key=selection.page_id, field_or_null=path)],
        explanation="The visible persona needs clearer local context.", requested_action="rewrite",
        next_question_or_null=None)
    assert prose_revision_fields(draft=prior, plan=plan, prepared_draft=prepared,
        findings=[finding], reader_reviews=[], review_views=[]) == {path}
