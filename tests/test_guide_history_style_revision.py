"""Owner-requested shortening stays inside authenticated History body fields."""

from types import SimpleNamespace

import pytest
from test_guide_review_checkpoint import linked_parent, review_for
from test_guide_revision_scope import revision_fixture

from pipeline.research.guide_authoring import validate_prose_revision
from pipeline.research.guide_workflow import (
    _compose_guide,
    history_only_review_findings,
    history_revision_scope,
    validate_history_revision_display,
    validate_history_revision_links,
)
from pipeline.research.models import Finding


def test_history_request_uses_actual_checkpoint_and_effective_repaired_links(tmp_path, monkeypatch):
    fixture = linked_parent(tmp_path, monkeypatch)
    checkpoint, loaded, basis = review_for(fixture)
    prior, fields, effective = history_revision_scope(checkpoint, basis=basis,
        selection=loaded.selection, owner_inputs=checkpoint.owner_inputs,
        planning_inputs=checkpoint.planning_inputs, depiction_key=loaded.depiction_key,
        library=loaded.library)
    assert fields == frozenset(f"/history_sections/{i}/body/text" for i in range(len(prior.page.history_sections)))
    assert prior == fixture.raw
    assert effective == fixture.prepared.link_assembly.assembled_proposals
    assert effective[0].target_id != prior.lore_links[0].target_id
    with pytest.raises(ValueError, match="qualified manuscript"):
        history_revision_scope(SimpleNamespace(), basis=basis, selection=loaded.selection,
            owner_inputs=checkpoint.owner_inputs, planning_inputs=checkpoint.planning_inputs,
            depiction_key=loaded.depiction_key, library=loaded.library)


@pytest.mark.parametrize("fault", ["instruction", "guidance", "chapter"])
def test_invalid_owner_style_request_fails_before_any_phase(tmp_path, monkeypatch, fault):
    fixture = linked_parent(tmp_path, monkeypatch)
    checkpoint, loaded, basis = review_for(fixture)
    guidance = {"scope": "history_only", "page_id": loaded.selection.page_id,
        "chapters": [{"chapter_id": chapter.id} for chapter in checkpoint.raw_author_payload.page.history_sections]}
    if fault == "guidance":
        guidance["page_id"] = "unrelated"
    if fault == "chapter":
        guidance["chapters"] = []
    run = SimpleNamespace(library=loaded.library)
    with pytest.raises(ValueError, match="owner instruction|baseline"):
        _compose_guide(run, basis, loaded.selection, depiction_key=loaded.depiction_key,
            owner_inputs=checkpoint.owner_inputs, planning_inputs=checkpoint.planning_inputs,
            initial_history_revision=checkpoint,
            history_revision_instruction="" if fault == "instruction" else "Shorten History only.",
            history_revision_guidance=guidance)
    assert not hasattr(run, "guide_output_stage")


@pytest.mark.parametrize("fault", ["heading", "glance", "proof"])
def test_every_writer_answer_preserves_chapters_other_text_and_proofs(tmp_path, fault):
    prior, units, bind = revision_fixture(tmp_path)
    candidate = prior.model_copy(deep=True)
    candidate.page.history_sections[0].body.text = "The wardens guarded their settlement."
    if fault == "heading":
        candidate.page.history_sections[0].heading = "Replacement heading"
    elif fault == "glance":
        candidate.page.at_a_glance.text = "Changed outside History."
    else:
        next(row for row in candidate.field_evidence if row.field_path == "/at_a_glance/text").evidence_ids = [units[1]["evidence_id"]]
    with pytest.raises(ValueError, match="untouched"):
        validate_prose_revision(bind(candidate), prior_draft=prior, allowed_fields={"/history_sections/0/body/text"})


def test_untouched_effective_links_and_compiled_display_are_preserved(tmp_path, monkeypatch):
    fixture = linked_parent(tmp_path, monkeypatch)
    prior = fixture.raw
    candidate = prior.model_copy(deep=True)
    accepted = fixture.prepared.link_assembly.assembled_proposals
    candidate.lore_links = list(accepted)
    allowed = frozenset({"/history_sections/0/body/text"})
    validate_history_revision_links(candidate, prior=prior, allowed_fields=allowed, effective_links=accepted)
    candidate.lore_links = []
    with pytest.raises(ValueError, match="untouched accepted lore link"):
        validate_history_revision_links(candidate, prior=prior, allowed_fields=allowed, effective_links=accepted)
    revised = fixture.prepared.model_copy(deep=True)
    revised.page.history_sections[0].body.text = "Short history."
    revised.page.history_sections[0].body.segments = []
    validate_history_revision_display(revised, prior=fixture.prepared)
    revised.page.at_a_glance.segments = []
    with pytest.raises(ValueError, match="displayed field"):
        validate_history_revision_display(revised, prior=fixture.prepared)


def test_actual_review_findings_cannot_broaden_history_only_permission(tmp_path):
    prior, _, bind = revision_fixture(tmp_path)
    bound = bind(prior)
    from pipeline.research.guide_authoring import finalize_bound_links

    prepared = finalize_bound_links(bound, [], library=None)
    def finding(path):
        return Finding(key=path.replace("/", "-"), code="context", severity="minor", evidence_ids=[],
            targets=[dict(kind="page", key=prior.page.zone_id, field_or_null=path)],
            explanation="Needs clarification.", requested_action="rewrite", next_question_or_null=None)
    inside, outside = finding("/history_sections/0/body/text"), finding("/at_a_glance/text")
    source, readers = history_only_review_findings([inside, outside], (),
        allowed_fields=frozenset({"/history_sections/0/body/text"}), draft=prior,
        plan=SimpleNamespace(), prepared_draft=prepared, review_views=[])
    assert source == (inside,) and not readers
    assert outside.explanation == "Needs clarification."  # Original complete review is not rewritten.
