"""Only exact independent source decisions can qualify provisional rank coverage."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_authoring import draft_for, plan_for
from test_guide_cast import published
from test_guide_cast_rank_coverage import pending_setup
from test_guide_review import GuideSourceReview, ReviewRun, basis_for

from pipeline.addon.guide_v2 import project_guide
from pipeline.contracts.guide_v2 import ViewContext
from pipeline.research.guide_authoring import (
    AuthorDraftPayload,
    PlanProposal,
    finalize_author_draft,
)
from pipeline.research.guide_cast import finalize_cast_research, validate_cast_publication
from pipeline.research.guide_models import GuideResearchPayload
from pipeline.research.guide_research import GuideBasis
from pipeline.research.guide_review import review_guide
from pipeline.research.guide_workflow import compose_guide
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import atomic_json
from pipeline.research.stage import ResearchConfiguration


def fixture(tmp_path, *, later_created=False):
    payload, options = pending_setup(tmp_path, first_later_created=later_created)
    if later_created:
        actor = payload.actors[0]
        actor.roles = []
        actor.no_badge_reason = "No opening relationship exists for the later-created guardian."
        actor.no_badge_evidence_ids = actor.presence_evidence_ids
        actor.presence_kind = "later_created"
        actor.conditional_presence = True
        actor.conditional_presence_evidence_ids = actor.presence_evidence_ids
        actor.disclosure.presence_is_spoiler = True
        actor.presence_disclosure_evidence_ids = actor.presence_evidence_ids
        actor.disclosure_basis = "explicit_presence_secret"
    cast = finalize_cast_research(payload, **options)
    page, proofs = published(cast)
    page.history_sections.append(page.history_sections[0].model_copy(update={"id": "legacy"}))
    library = options["library"]
    units = list(library._records.values())
    eid = units[0]["evidence_id"]
    selection, plan, _ = plan_for(page, library, units)
    draft = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=options["offered_evidence_ids"], lore_targets=[])
    basis = basis_for(library, units)
    basis.brief.open_questions = deepcopy(options["source_questions"])
    return cast, options, draft, selection, plan, basis, proofs, eid


def decision(record, *, disposition="approve"):
    return dict(row_key=record["pending"]["row_key"], pending_sha256=record["pending_sha256"],
        cast_sha256=record["cast_sha256"], page_sha256=record["page_sha256"], disposition=disposition,
        evidence_ids=record["pending"]["proposal"]["evidence_ids"],
        reason="The originals support complete mandatory actor coverage while private rank remains unanswered.")


@pytest.mark.parametrize("approval", ["approve", "reject", "missing"])
@pytest.mark.parametrize("prose_defect", [False, True])
def test_source_coverage_acceptance_is_explicit_and_independent_of_prose_verdict(tmp_path, approval, prose_defect):
    cast, options, draft, selection, plan, basis, proofs, eid = fixture(tmp_path)
    before = deepcopy((cast.model_dump(mode="json"), basis.brief.model_dump(mode="json")))

    def change(model, data, packet):
        if model is GuideSourceReview:
            assert packet["rank_coverage_inputs"][0]["pending"]["row_key"] == cast.pending_rank_coverage[0].row_key
            assert packet["rank_coverage_inputs"][0]["pending"]["original_questions"] == [
                question.model_dump(mode="json") for question in options["source_questions"]]
            assert packet["checked_basis"]["brief"]["open_questions"][0]["status"] == "source_unavailable"
            if approval != "missing":
                data["rank_coverage_decisions"] = [decision(record, disposition=approval)
                    for record in packet["rank_coverage_inputs"]]
            if approval == "reject":
                data["disposition"] = "blocked"
            if prose_defect:
                data["disposition"] = "revise"
                data["fields"][0].update(verdict="revise", reason="The history omits a supported causal connection.")

    run = ReviewRun(eid, change)
    run.library = options["library"]
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis, cast=cast)
    assert result.passed is (approval == "approve" and not prose_defect)
    assert bool(result.rank_coverage_gaps) is (approval != "approve")
    assert bool(result.cast_semantic_review) is result.passed
    if approval == "approve":
        assert result.source_review.rank_coverage_decisions
    for _, _, packet, _ in run.calls[1:]:
        assert "rank_coverage_inputs" not in packet and "pending_rank_coverage" not in str(packet)
    assert "rank_coverage" not in draft.page.model_dump_json()
    assert before == (cast.model_dump(mode="json"), basis.brief.model_dump(mode="json"))
    published_check = validate_cast_publication(draft.page, cast, field_proofs=proofs,
        library=options["library"], offered_evidence_ids=options["offered_evidence_ids"],
        offered_documents=options["offered_documents"], semantic_review=result.cast_semantic_review)
    assert (published_check.disposition == "pass") is result.passed


@pytest.mark.parametrize("fault", ["pending", "cast", "page", "proof", "row"])
def test_source_review_rejects_stale_invented_or_unoffered_rank_approval(tmp_path, fault):
    cast, options, draft, selection, plan, basis, _proofs, eid = fixture(tmp_path)

    def change(model, data, packet):
        if model is not GuideSourceReview:
            return
        approval = decision(packet["rank_coverage_inputs"][0])
        if fault == "proof":
            approval["evidence_ids"] = ["unoffered-original"]
        elif fault == "row":
            approval["row_key"] = "invented-row"
        else:
            approval[f"{fault}_sha256"] = "0" * 64
        data["rank_coverage_decisions"] = [approval]

    run = ReviewRun(eid, change)
    run.library = options["library"]
    with pytest.raises(ValueError):
        review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis, cast=cast)


def test_rank_rejection_is_a_source_issue_without_fabricating_findings(tmp_path):
    cast, options, draft, selection, plan, basis, _proofs, eid = fixture(tmp_path)

    def change(model, data, packet):
        if model is GuideSourceReview:
            data["rank_coverage_decisions"] = [decision(record, disposition="reject")
                for record in packet["rank_coverage_inputs"]]

    run = ReviewRun(eid, change)
    run.library = options["library"]
    with pytest.raises(ValueError, match="disposition contradicts"):
        review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis, cast=cast)


def test_rank_coverage_counts_a_qualified_concealed_real_record_without_exposing_its_presence(tmp_path):
    cast, options, draft, selection, plan, basis, proofs, eid = fixture(tmp_path, later_created=True)
    assert draft.page.characters[0].default is None and draft.page.characters[0].revealed is not None
    assert not project_guide(draft.page, ViewContext())["characters"]

    def change(model, data, packet):
        if model is GuideSourceReview:
            data["rank_coverage_decisions"] = [decision(record) for record in packet["rank_coverage_inputs"]]

    run = ReviewRun(eid, change)
    run.library = options["library"]
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis, cast=cast)
    assert result.passed and not result.rank_coverage_gaps
    check = validate_cast_publication(draft.page, cast, field_proofs=proofs, library=options["library"],
        offered_evidence_ids=options["offered_evidence_ids"], offered_documents=options["offered_documents"],
        semantic_review=result.cast_semantic_review)
    assert check.disposition == "pass"


@pytest.mark.parametrize(("review", "approve"), [(False, False), (True, False), (True, True)])
def test_composition_does_not_confuse_structural_writing_with_cast_approval(tmp_path, review, approve):
    cast, options, prepared, selection, _plan, basis, _proofs, eid = fixture(tmp_path)
    page = prepared.page
    _selected, _prepared, proposal = plan_for(page, options["library"], list(options["library"]._records.values()))
    for chapter in proposal.chapters:
        chapter.account_keys = [basis.brief.accounts[0].key]
    basis = GuideBasis(metadata=PageMetadata(page.instance_id, "instance", page.name, page.wiki_url,
        parent_zone_id=page.parent_zone_id), brief=basis.brief, boundary=basis.boundary, inventory=None,
        research=GuideResearchPayload(brief=basis.brief, candidates=[], coverage=[]),
        offered_evidence_ids=frozenset(options["offered_evidence_ids"]),
        offered_documents=frozenset(options["offered_documents"]), source_packet=basis.source_packet,
        phase_paths=(), blockers=(), reconciled=True)

    def change(model, data, packet):
        if model is GuideSourceReview and approve:
            data["rank_coverage_decisions"] = [decision(record) for record in packet["rank_coverage_inputs"]]

    class CompositionRun(ReviewRun):
        def __init__(self):
            super().__init__(eid, change)
            self.library = options["library"]
            self.directory = tmp_path / "composition"
            self.manifest = {"artifacts": {}}
            self.config = ResearchConfiguration(guide_revision_limit=0)

        def remaining_before_phase(self, *_args):
            return 40

        def phase_attempts(self, *_args):
            return 0

        def save(self, path, payload):
            atomic_json(self.directory / path, payload)

        def phase(self, page_id, name, role, model, instruction, packet, **kwargs):
            if model not in {PlanProposal, AuthorDraftPayload}:
                return super().phase(page_id, name, role, model, instruction, packet, **kwargs)
            payload = proposal if model is PlanProposal else draft_for(page, eid)
            self.calls.append((name, role, deepcopy(packet), kwargs))
            kwargs["semantic_validator"](payload, options["offered_evidence_ids"])
            return SimpleNamespace(payload=payload, offered=options["offered_evidence_ids"],
                artifact_path=f"editorial/{page_id}/{name}.json")

    result = compose_guide(CompositionRun(), basis, selection, depiction_key="opening", cast=cast,
        extra_packet={"independent_cast": cast.model_dump(mode="json")}, review=review)
    assert result["complete"] is (review and approve)
    assert result["cast_coverage_approval_pending"] is not (review and approve)
    assert result["status"] == ("preview_ready" if review and approve else "incomplete" if review else "review_pending")
    assert not result["human_approval"]
