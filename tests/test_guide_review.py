"""Review actual projections without letting sources teach the novice reader."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from test_guide_authoring import draft_for, plain_page, plan_for, sources
from test_research_stage import _brief, _client, _sources

from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    LoreLinkOccurrence,
    finalize_author_draft,
)
from pipeline.research.guide_review import (
    CORE_PROSE_DIMENSIONS,
    DIMENSIONS,
    GuideReaderReview,
    GuideSourceReview,
    _references_only,
    _source_projections,
    _story_question_targets,
    guide_review_views,
    review_guide,
    validate_reader_review,
)
from pipeline.research.guide_stories import QuestObservation, StoryDecisionPayload, story_family_id
from pipeline.research.models import (
    BoundaryCheckPayload,
    PageBriefPayload,
    validate_evidence_references,
    validate_reference_keys,
)
from pipeline.research.runtime import digest
from pipeline.research.stage import ResearchConfiguration, _offered, _prepare


def source_answer(packet, eid):
    return dict(disposition="pass", fields=[dict(field_paths=[item["field_path"] for item in packet["authored_fields"]],
        verdict="supported", evidence_ids=[eid], reason="Synthetic original-source review")],
        projections=[dict(view_keys=[item["key"] for item in packet["projections"]], verdict="supported",
        evidence_ids=[eid], reason="Synthetic exact-view review")], required_entries_reviewed=True,
        findings=[], open_questions=[], notes=[], rank_coverage_decisions=[])


def reader_answer(dimensions=DIMENSIONS):
    return dict(disposition="pass", dimensions=[dict(dimension=dimension, verdict="pass",
        reason="Synthetic independent reader judgment") for dimension in dimensions], findings=[], notes=[])


class ReviewRun:
    def __init__(self, eid, change=None):
        self.eid, self.change, self.calls = eid, change, []
        self.instructions = []
        self.library = None
        self.saved = {}

    def save(self, relative, payload):
        self.saved[relative] = deepcopy(payload)

    def phase(self, page_id, name, role, model, instruction, packet, **kwargs):
        self.calls.append((name, role, deepcopy(packet), kwargs))
        self.instructions.append(instruction)
        data = source_answer(packet, self.eid) if model is GuideSourceReview else reader_answer(packet["dimensions"])
        if self.change:
            self.change(model, data, packet)
        payload = model.model_validate(data)
        evidence, _, references = _offered(packet)
        if self.library is None:
            records = packet.get("source_records", [])
            by_id = {record["evidence_id"]: record for record in records}
            self.library = SimpleNamespace(record=lambda key: {**by_id[key], "pointer_status": "resolved"},
                pointer_for=lambda key: key, resolve=lambda key, **kwargs: by_id[key])
        validate_evidence_references(payload, evidence)
        validate_reference_keys(payload, references)
        kwargs["semantic_validator"](payload, evidence)
        return SimpleNamespace(payload=payload, offered=evidence, artifact_path=f"editorial/{page_id}/{name}.json")


def basis_for(library, units):
    eid = units[0]["evidence_id"]
    return SimpleNamespace(ready=True, source_packet={"source_records": [
        {key: value for key, value in unit.items() if key != "pointer"} for unit in units]},
        brief=PageBriefPayload.model_validate(_brief(eid)),
        boundary=BoundaryCheckPayload.model_validate(dict(entry_situation="A supported local opening",
            entry_basis_evidence_ids=[eid], constraints=[], safe_material_to_retain=[], findings=[],
            disposition="pass", open_questions=[])))


def fixture(tmp_path, *, kind="zone", mode="complete_guide"):
    library, units = sources(tmp_path)
    page = plain_page(kind)
    selected, plan, _ = plan_for(page, library, units, mode=mode)
    prepared = finalize_author_draft(draft_for(page, units[0]["evidence_id"]), prepared_plan=plan,
        selection=selected, library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    return prepared, selected, plan, basis_for(library, units), units[0]["evidence_id"]


def test_all_six_public_contexts_receive_independent_reader_judgments(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    run = ReviewRun(eid)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert result.passed and len(result.views) == 6
    assert len(result.reader_reviews) == 6
    assert len(run.calls) == 7 and all(call[1] == "zone-greenwood-review" for call in run.calls)
    assert len({(call[2]["view"]["context"]["faction"], call[2]["view"]["context"]["disclosure"])
                for call in run.calls[1:]}) == 6
    assert all(len(reader.view_keys) == 1 for reader in result.reader_reviews)
    assert run.calls[0][3]["source_tools"] is True
    assert all(not call[3]["source_tools"] for call in run.calls[1:])
    assert {key for group in result.reader_reviews for key in group.view_keys} == {view.key for view in result.views}
    assert result.page_sha256 == digest(draft.page.model_dump(mode="json"))
    packet = run.calls[0][2]
    assert len(packet["projections"]) == 6 and len(packet["projection_displays"]) == 3
    for metadata, view in zip(packet["projections"], result.views, strict=True):
        assert metadata == {"key": view.key, "context": view.context.model_dump(mode="json"),
                            "display_sha256": view.display_sha256, "display_id": view.display_sha256}
        assert packet["projection_displays"][metadata["display_id"]] == view.display
    legacy_packet = {key: value for key, value in packet.items() if key != "projection_displays"}
    legacy_packet["projections"] = [
        {"key": view.key, "context": view.context.model_dump(mode="json"), "display": view.display}
        for view in result.views]
    assert _offered(packet) == _offered(legacy_packet)
    assert packet["source_records"] == basis.source_packet["source_records"]
    assert packet["public_page"] == draft.page.model_dump(mode="json")
    audit = run.saved[packet["source_review_metadata_audit"]["artifact_path"]]
    assert result.source_packet_sha256 == audit["original_packet_digest"]


@pytest.mark.parametrize("independent_rejection", [False, True])
def test_source_dispatch_shares_opening_role_meanings_without_forcing_acceptance(tmp_path, independent_rejection):
    from pipeline.research.guide_cast import OPENING_RELATIONSHIP_GUIDANCE
    from pipeline.research.guide_cast_role_return import CHECK_INSTRUCTION, OWNER_INSTRUCTION

    draft, selection, plan, basis, eid = fixture(tmp_path, kind="instance")

    def source_check(model, data, packet):
        if model is GuideSourceReview and independent_rejection:
            data["disposition"] = "revise"
            data["fields"][0].update(verdict="uncertain",
                reason="Synthetic independent counterevidence leaves opening applicability unsupported.")

    run = ReviewRun(eid, source_check)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    source_instruction = run.instructions[0]
    assert source_instruction.count(OPENING_RELATIONSHIP_GUIDANCE) == 1
    assert OPENING_RELATIONSHIP_GUIDANCE in OWNER_INSTRUCTION
    assert OPENING_RELATIONSHIP_GUIDANCE in CHECK_INSTRUCTION
    assert "mere combat eligibility or data about later combat is insufficient" in source_instruction
    assert "friendly or helpful opening conduct takes precedence" in source_instruction
    assert "Preserve identity and presence protection" in source_instruction
    assert "upstream role qualification is not factual authority" in source_instruction
    assert "delivered originals and counterevidence" in source_instruction
    assert result.passed is not independent_rejection
    assert run.calls[0][2]["public_page"] == draft.page.model_dump(mode="json")
    from pipeline.research.stage import _Run

    shell = SimpleNamespace(config=ResearchConfiguration(publication_format="guide-v2"),
        client=SimpleNamespace(model="gpt-6.2-sol", reasoning_effort="high", service_tier="auto", max_output_tokens=4096))
    body = _Run.request_body(shell, source_instruction, [], [])
    assert OPENING_RELATIONSHIP_GUIDANCE in body["instructions"]
    assert "not a later encounter rank or mechanical aggression" not in body["instructions"]
    assert "qualified ordinary hostility or danger at that opening can support" in body["instructions"]
    assert "friendly or helpful opening\nconduct takes precedence over later forced combat" in body["instructions"]


def test_valid_relationship_policy_does_not_erase_reader_prose_badge_ambiguity(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path, kind="instance")

    def reader_check(model, data, packet):
        if model is GuideReaderReview:
            data["disposition"] = "revise"
            dimension = next(item for item in data["dimensions"] if item["dimension"] == "card_usefulness")
            dimension.update(verdict="revise", reason="The portrait text leaves its displayed relationship unclear.")

    run = ReviewRun(eid, reader_check)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert result.source_review.disposition == "pass"
    assert not result.passed
    assert any("portrait text leaves its displayed relationship unclear" in gap for gap in result.gaps)
    assert run.calls[0][2]["public_page"] == draft.page.model_dump(mode="json")


def test_identical_source_displays_share_one_exact_copy_without_losing_any_context():
    page = plain_page()
    page.story_invitations = []
    views = guide_review_views(page)
    packet = _source_projections(views)
    assert len(views) == len(packet["projections"]) == 6
    assert len(packet["projection_displays"]) == 1
    assert {item["key"] for item in packet["projections"]} == {view.key for view in views}
    assert {(item["context"]["faction"], item["context"]["disclosure"])
            for item in packet["projections"]} == {
                (faction, disclosure) for faction in ("Alliance", "Horde", "unknown")
                for disclosure in ("concealed", "revealed")}
    assert all(packet["projection_displays"][item["display_id"]] == view.display
               for item, view in zip(packet["projections"], views, strict=True))


@pytest.mark.parametrize("source_gap", [False, True])
def test_faction_filtered_empty_affairs_reader_gets_no_hidden_inventory_and_source_keeps_coverage(tmp_path, source_gap):
    library, units = sources(tmp_path)
    eid = units[0]["evidence_id"]
    page = plain_page()
    page.story_invitations = [card for card in page.story_invitations if card.faction == "alliance"]
    assert page.story_invitations
    page.story_invitations[0].title = "A Private Alliance Invitation"
    selection, plan, _ = plan_for(page, library, units)
    draft = finalize_author_draft(draft_for(page, eid), prepared_plan=plan,
        selection=selection, library=library, offered_evidence_ids=set(library._records), lore_targets=[])

    def change(model, data, packet):
        if source_gap and model is GuideSourceReview:
            data["disposition"] = "revise"
            data["fields"][0].update(verdict="uncertain", reason="Missing eligible opening remains unresolved")

    run = ReviewRun(eid, change)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan,
        basis=basis_for(library, units))
    assert result.passed is not source_gap
    if source_gap:
        assert any("Missing eligible opening" in gap for gap in result.gaps)
    # The source editor still sees every qualified card and every faction view.
    source_packet = run.calls[0][2]
    assert source_packet["public_page"] == page.model_dump(mode="json")
    assert source_packet["frozen_selection"]["story_invitations"]
    assert len(source_packet["projections"]) == 6
    empty_readers = [(packet, instruction) for (_, _, packet, _), instruction
                     in zip(run.calls[1:], run.instructions[1:], strict=True)
                     if packet["view"]["context"]["faction"] != "Alliance"]
    assert empty_readers
    for packet, instruction in empty_readers:
        assert "Local Affairs" not in packet["view"]["markdown"]
        assert "A Private Alliance Invitation" not in json.dumps(packet)
        assert "frozen_selection" not in packet and "public_page" not in packet
        assert "absence alone" in instruction and "source editor checks selection completeness" in instruction
        assert "Faction-filtered absence alone is not a coverage defect" in packet["scope_note"]
        assert "card_usefulness" in packet["dimensions"]


def test_novice_never_receives_originals_plan_hidden_portraits_or_technical_identifiers(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path, kind="instance")
    run = ReviewRun(eid)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert result.passed and len(result.reader_reviews) == 6
    source_packet = run.calls[0][2]
    assert len(source_packet["projection_displays"]) == 6
    assert source_packet["public_page"] == draft.page.model_dump(mode="json")
    for metadata, view in zip(source_packet["projections"], result.views, strict=True):
        assert source_packet["projection_displays"][metadata["display_id"]] == view.display
    for _, _, packet, _ in run.calls[1:]:
        serialized = json.dumps(packet, ensure_ascii=False)
        assert "source_records" not in serialized and "chapter_plan" not in serialized and "independent_cast" not in serialized
        assert "npc_id" not in serialized and "map_target" not in serialized and "asset_id" not in serialized
        assert "audience" not in serialized and "initial_roles" not in serialized
        if packet["view"]["context"]["disclosure"] == "concealed":
            assert "Arcanist Veyra" not in serialized and "Ash_Witness" not in serialized
        assert all(field["key"].startswith("/") for field in packet["view"]["visible_fields"])


@pytest.mark.parametrize("fault", ["missing-field", "duplicate-field", "missing-view", "duplicate-view", "unproved", "false-pass"])
def test_source_coverage_cannot_be_self_certified_by_partial_or_contradictory_checks(tmp_path, fault):
    draft, selection, plan, basis, eid = fixture(tmp_path)

    def change(model, data, packet):
        if model is not GuideSourceReview:
            return
        if fault == "missing-field":
            data["fields"][0]["field_paths"].pop()
        elif fault == "duplicate-field":
            data["fields"][0]["field_paths"].append(data["fields"][0]["field_paths"][0])
        elif fault == "missing-view":
            data["projections"][0]["view_keys"].pop()
        elif fault == "duplicate-view":
            data["projections"][0]["view_keys"].append(data["projections"][0]["view_keys"][0])
        elif fault == "unproved":
            data["fields"][0]["evidence_ids"] = []
        else:
            data["fields"][0]["verdict"] = "uncertain"

    with pytest.raises(ValueError):
        review_guide(ReviewRun(eid, change), prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)


def test_real_source_and_reader_failures_remain_actionable_without_fabricated_approval(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path)

    def change(model, data, packet):
        data["disposition"] = "revise"
        if model is GuideSourceReview:
            data["fields"][0].update(verdict="uncertain", reason="A necessary causal explanation lacks proof")
        else:
            data["dimensions"][2].update(verdict="revise", reason="The chapter does not explain why the city fell")

    result = review_guide(ReviewRun(eid, change), prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert not result.passed and result.cast_semantic_review is None
    assert any("causal explanation" in gap for gap in result.gaps)
    assert any("why the city fell" in gap for gap in result.gaps)


@pytest.mark.parametrize("fault", [None, "unknown-target", "unoffered-evidence"])
def test_source_editor_can_retain_frozen_question_scope_for_missing_invitation(tmp_path, fault):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    missing_route = "story-quiet-records-letter-access"
    question = dict(key="missing-letter-map", question="Where is the supported initial contact?",
        affected_keys=[missing_route], material=True, next_discriminating_source_or_null=None,
        status="budget_limited", evidence_ids=[eid], resolution_or_null=None)

    def change(model, data, packet):
        if model is GuideSourceReview:
            data["disposition"] = "revise"
            data["open_questions"] = [deepcopy(question)]
            if fault == "unknown-target":
                data["open_questions"][0]["affected_keys"] = ["invented-letter-access"]
            elif fault == "unoffered-evidence":
                data["open_questions"][0]["evidence_ids"] = ["unread-letter-original"]

    run = ReviewRun(eid, change)
    context = {"selection_proposal": {"questions": [question]}}
    if fault:
        with pytest.raises(ValueError, match="Unknown"):
            review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan,
                basis=basis, story_context=context)
        return
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan,
        basis=basis, story_context=context)
    assert not result.passed
    assert result.source_review.open_questions[0].affected_keys == [missing_route]
    source_packet = run.calls[0][2]
    assert source_packet["prior_question_targets"] == [{"key": missing_route}]
    assert _offered(source_packet)[:2] == _offered(basis.source_packet)[:2]
    assert missing_route not in {card.id for card in draft.page.story_invitations}
    assert all("prior_question_targets" not in packet and "story_context" not in packet
               for _, _, packet, _ in run.calls[1:])


@pytest.mark.parametrize("reviewer", ["source", "reader"])
def test_true_included_clauses_do_not_excuse_missing_safe_consequence_of_a_central_past_choice(tmp_path, reviewer):
    draft, selection, plan, basis, eid = fixture(tmp_path)

    def change(model, data, packet):
        if (model is GuideSourceReview) != (reviewer == "source"):
            return
        data["disposition"] = "revise"
        data["findings"] = [dict(key="unfinished-past-bargain", code="causal-completeness", severity="material",
            targets=[dict(kind="projected_text", key="/history_sections/0/body/text", field_or_null=None)],
            evidence_ids=[eid] if reviewer == "source" else [],
            explanation="The history introduces a central past bargain but never explains its known safe consequence",
            requested_action="rewrite", next_question_or_null=None)]

    run = ReviewRun(eid, change)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert not result.passed
    assert any("known safe consequence" in gap for gap in result.gaps)
    # Each independent role receives the rule; a truth-only source review cannot
    # erase an actual omitted explanation identified by either role.
    assert "causal completeness" in run.instructions[0]
    assert all("ongoing conflict can properly remain" in instruction for instruction in run.instructions[1:])


def test_safe_wiki_gateway_link_survives_prose_review_without_demanding_external_article_safety(tmp_path):
    library, units = sources(tmp_path)
    eid = units[0]["evidence_id"]
    page = plain_page()
    selection, plan, _ = plan_for(page, library, units)
    target = ApprovedLoreTarget(id="river-wardens", wiki_url="https://warcraft.wiki.gg/wiki/River_wardens",
                               labels=["river wardens"], evidence_ids=[eid])
    draft = draft_for(page, eid)
    draft.lore_links = [LoreLinkOccurrence(field_path="/history_sections/0/body/text", exact_phrase="river wardens",
        target_id=target.id, target_uri=target.wiki_url, context_evidence_ids=[], context_text=None)]
    prepared = finalize_author_draft(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=[target])
    run = ReviewRun(eid)
    result = review_guide(run, prepared_draft=prepared, selection=selection, prepared_plan=plan,
        basis=basis_for(library, units), source_tools=False)
    assert result.passed
    assert all(not call[3]["source_tools"] for call in run.calls)
    assert prepared.page.references[0].wiki_url == target.wiki_url
    assert all(any(link["url"] == target.wiki_url for link in call[2]["view"]["visible_links"]) for call in run.calls[1:])
    assert "external wiki article contains later events" in run.instructions[0]
    assert all("when deliberately read outside the addon" in instruction for instruction in run.instructions[1:])


def test_core_diagnostic_can_get_feedback_but_cannot_pass_as_a_complete_guide(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path, mode="core_prose_diagnostic")
    run = ReviewRun(eid)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert result.source_review.disposition == "pass" and not result.passed
    assert not run.calls[0][3]["source_tools"]
    assert any("Diagnostic" in gap or "diagnostic" in gap for gap in result.gaps)
    assert all(call[2]["dimensions"] == list(CORE_PROSE_DIMENSIONS) for call in run.calls[1:])
    assert all("card_usefulness" not in [item.dimension for item in decision.review.dimensions]
               for decision in result.reader_reviews)


def test_core_review_does_not_send_intentionally_missing_entry_inventory_as_a_prose_defect(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    page.landmarks, page.story_invitations = [], []
    selection, plan, _ = plan_for(page, library, units, complete=False, mode="core_prose_diagnostic")
    selection.inventory_gaps = ["Intentionally excluded entry inventories"]
    selection, plan, _ = plan_for(page, library, units, mode="core_prose_diagnostic", selection=selection)
    prepared = finalize_author_draft(draft_for(page, units[0]["evidence_id"]), prepared_plan=plan,
        selection=selection, library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    run = ReviewRun(units[0]["evidence_id"])
    result = review_guide(run, prepared_draft=prepared, selection=selection, prepared_plan=plan,
        basis=basis_for(library, units), story_context={"gap": "No entry maps researched"})
    packet = run.calls[0][2]
    assert packet["frozen_selection"]["landmarks"] == packet["frozen_selection"]["story_invitations"] == []
    assert "inventory_gaps" not in packet["frozen_selection"] and "inventory_complete" not in packet["frozen_selection"]
    assert "gaps" not in packet["chapter_plan"] and packet["story_context"] == {}
    assert result.source_review.required_entries_reviewed and result.source_review.disposition == "pass"
    assert all(decision.review.disposition == "pass" for decision in result.reader_reviews)
    assert not result.passed and "Intentionally excluded entry inventories" in result.gaps


def test_core_review_still_reports_missing_context_in_actual_prose(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path, mode="core_prose_diagnostic")

    def change(model, data, packet):
        if model is GuideReaderReview:
            data["disposition"] = "revise"
            next(item for item in data["dimensions"] if item["dimension"] == "introductions").update(
                verdict="revise", reason="The named institution's purpose is never explained")

    result = review_guide(ReviewRun(eid, change), prepared_draft=draft, selection=selection,
        prepared_plan=plan, basis=basis)
    assert any("institution's purpose" in gap for gap in result.gaps)


def test_complete_guide_still_requires_card_usefulness_and_inventory_coverage(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path)

    def change(model, data, packet):
        if model is GuideReaderReview:
            assert packet["dimensions"] == list(DIMENSIONS)
            data["disposition"] = "revise"
            next(item for item in data["dimensions"] if item["dimension"] == "card_usefulness").update(
                verdict="revise", reason="The story card gives no useful local direction")
        else:
            assert "inventory_complete" in packet["frozen_selection"] and "gaps" in packet["chapter_plan"]

    result = review_guide(ReviewRun(eid, change), prepared_draft=draft, selection=selection,
        prepared_plan=plan, basis=basis)
    assert not result.passed and any("no useful local direction" in gap for gap in result.gaps)


def test_changed_exact_prose_is_rejected_before_any_review_dispatch(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    draft.page.currently.text = "Changed after writing."
    run = ReviewRun(eid)
    with pytest.raises(ValueError, match="changed before review"):
        review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert not run.calls


def test_reader_findings_use_actual_visible_fields_and_do_not_cite_source_knowledge():
    payload = reader_answer()
    payload["dimensions"].pop()
    with pytest.raises(ValueError, match="each declared"):
        validate_reader_review(GuideReaderReview.model_validate(payload))


def test_missing_independent_cast_actor_blocks_even_if_writer_selection_calls_it_complete(tmp_path):
    from test_guide_cast import published, setup

    from pipeline.research.guide_cast import finalize_cast_research

    payload, options = setup(tmp_path, 1)
    cast = finalize_cast_research(payload, **options)
    page, _ = published(cast)
    page.history_sections.append(page.history_sections[0].model_copy(update={"id": "legacy"}))
    library = options["library"]
    units = list(library._records.values())
    eid = units[0]["evidence_id"]
    selection, plan, _ = plan_for(page, library, units)
    prepared = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    result = review_guide(ReviewRun(eid), prepared_draft=prepared, selection=selection,
        prepared_plan=plan, basis=basis_for(library, units), cast=cast)
    assert result.passed and result.cast_semantic_review is not None
    assert result.cast_semantic_review.page_sha256 == prepared.page_sha256
    assert result.cast_semantic_review.inventory_sha256 == digest(cast.model_dump(mode="json"))
    page.characters = []
    selection, plan, _ = plan_for(page, library, units)
    prepared = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    result = review_guide(ReviewRun(eid), prepared_draft=prepared, selection=selection,
        prepared_plan=plan, basis=basis_for(library, units), cast=cast)
    assert not result.passed and result.cast_semantic_review is None
    assert any("cast lacks real" in gap for gap in result.gaps)


@pytest.mark.parametrize("different", [False, True])
def test_source_packet_omits_only_an_identical_context_cast_without_mutating_input_or_review_coverage(tmp_path, different):
    from test_guide_cast import published, setup

    from pipeline.research.guide_authoring import authored_fields
    from pipeline.research.guide_cast import finalize_cast_research

    payload, options = setup(tmp_path, 1)
    cast = finalize_cast_research(payload, **options)
    page, _ = published(cast)
    page.history_sections.append(page.history_sections[0].model_copy(update={"id": "legacy"}))
    library = options["library"]
    units = list(library._records.values())
    eid = units[0]["evidence_id"]
    selection, plan, _ = plan_for(page, library, units)
    draft = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    basis = basis_for(library, units)
    original_cast = cast.model_dump(mode="json")
    context = dict(independent_cast=deepcopy(original_cast), candidate_inventory=cast.inventory.model_dump(mode="json"),
        selection_proposal={"coverage": [{"reason": "Retained private coverage", "evidence_id": eid}]},
        qualified_story_cards=[], story_decisions=None, map_resolutions={})
    if different:
        context["independent_cast"]["gaps"] = ["A distinct retained source qualification"]
    before = deepcopy(context)

    class SourcePacketObserved(Exception):
        pass

    def inspect(model, _data, _packet):
        assert model is GuideSourceReview
        raise SourcePacketObserved

    run = ReviewRun(eid, inspect)
    with pytest.raises(SourcePacketObserved):
        review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis,
            cast=cast, story_context=context)
    packet = deepcopy(run.calls[0][2])
    audit = run.saved[packet["source_review_metadata_audit"]["artifact_path"]]
    for occurrence in audit["source_pointer_occurrences"]:
        owner = packet
        for key in occurrence["path"][:-1]:
            owner = owner[key]
        reference = owner[occurrence["path"][-1]]["source_pointer_ref"]
        owner[occurrence["path"][-1]] = deepcopy(packet["source_pointer_definitions"][reference])
    assert packet["independent_cast"] == _references_only(original_cast)
    assert ("independent_cast" in packet["story_context"]) is different
    expected_context = _references_only(before)
    if not different:
        del expected_context["independent_cast"]
    assert packet["story_context"] == expected_context
    assert context == before and cast.model_dump(mode="json") == original_cast
    assert packet["public_page"] == draft.page.model_dump(mode="json")
    assert {item["field_path"]: item["text"] for item in packet["authored_fields"]} == authored_fields(draft.page)
    assert packet["source_records"] == basis.source_packet["source_records"]
    views = guide_review_views(draft.page)
    assert len(packet["projections"]) == 6
    assert packet["projections"] == _source_projections(views)["projections"]
    assert packet["projection_displays"] == _source_projections(views)["projection_displays"]
    original_packet = {**packet, "story_context": _references_only(before)}
    assert _offered(packet) == _offered(original_packet)


def test_private_reference_metadata_does_not_deliver_an_unread_original(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    run = ReviewRun(eid)
    review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis,
        story_context={"private_proof": {"evidence_id": "unread-proof"}})
    packet = run.calls[0][2]
    assert packet["story_context"]["private_proof"] == {"referenced_evidence_id": "unread-proof"}
    assert "unread-proof" not in _offered(packet)[0]


def test_source_free_reader_can_target_visible_json_pointer(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path)

    def change(model, data, packet):
        if model is GuideReaderReview:
            data["disposition"] = "revise"
            data["findings"] = [dict(key="missing-context", code="reader-context", severity="material",
                targets=[dict(kind="projected_text", key="/history_sections/0/body/text", field_or_null=None)],
                evidence_ids=[], explanation="The institution is named without explaining its purpose",
                requested_action="rewrite", next_question_or_null=None)]

    result = review_guide(ReviewRun(eid, change), prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert not result.passed and any("institution is named" in gap for gap in result.gaps)


@pytest.mark.parametrize("fault", ["context-only", "derived", "changed-original"])
def test_supported_review_requires_exact_original_passage_not_just_an_offered_handle(tmp_path, fault):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    library, units = sources(tmp_path)
    assert units[0]["evidence_id"] == eid
    if fault == "context-only":
        library._records[eid]["pointer"] = None
        library._records[eid]["pointer_status"] = "context_only"
    elif fault == "derived":
        library._records[eid]["source_provenance"] = "legacy_derived_parser_observation"
    else:
        library._records[eid]["text"] += " A changed claim."
    run = ReviewRun(eid)
    run.library = library
    with pytest.raises(ValueError, match="exact original"):
        review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)


def test_review_returns_delivered_original_ids_for_source_bound_rewrites(tmp_path):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    result = review_guide(ReviewRun(eid), prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert eid in result.offered_evidence_ids
    assert result.offered_evidence_ids == tuple(sorted(result.offered_evidence_ids))


def test_actual_phase_runner_accounts_and_replays_source_and_independent_reader(tmp_path):
    requests = []

    def provider(request):
        body = json.loads(request.content)
        packet = json.loads(body["input"][-1]["content"])
        terminal = body["tools"][-1]["name"]
        requests.append((terminal, packet))
        data = source_answer(packet, eid) if terminal == "submit_guide_source_review" else reader_answer()
        return httpx.Response(200, json={"id": f"review-{len(requests)}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(data), "call_id": f"call-{len(requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "source"), tmp_path / "run", client, ledger, "guide-review",
        ResearchConfiguration(publication_format="guide-v2"), False)
    units = run.library.orientation("zone-grove", max_chars=6000)["units"]
    eid = units[0]["evidence_id"]
    page = plain_page()
    page.zone_id, page.name = "zone-grove", "The Grove"
    page.landmarks, page.story_invitations = [], []
    selection, plan, _ = plan_for(page, run.library, units)
    prepared = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=run.library, offered_evidence_ids=set(run.library._records), lore_targets=[])
    basis = basis_for(run.library, units)
    try:
        first = review_guide(run, prepared_draft=prepared, selection=selection, prepared_plan=plan, basis=basis, max_turns=1)
        second = review_guide(run, prepared_draft=prepared, selection=selection, prepared_plan=plan, basis=basis, max_turns=1)
        assert first == second and first.passed
        assert len(requests) == 7 and run.state.data["counters"]["zone-grove-review"] == 7
        assert requests[0][0] == "submit_guide_source_review" and requests[1][0] == "submit_guide_reader_review"
        assert "source_records" not in json.dumps(requests[1][1])
    finally:
        run.sources.close()


def test_validation_of_all_views_does_not_disclose_default_hidden_presence(tmp_path):
    draft, _, _, _, _ = fixture(tmp_path, kind="instance")
    views = guide_review_views(draft.page)
    assert len({view.key for view in views}) == 6
    for view in views:
        if view.context.disclosure == "concealed":
            assert "Ash_Witness" not in json.dumps(view.display)
    assert len({view.display_sha256 for view in views}) == 6


@pytest.mark.parametrize("source_defect", [False, True])
def test_approved_narrow_scope_keeps_unknown_private_and_cannot_override_source_defect(tmp_path, source_defect):
    from test_guide_question_scope import research, scoped_boundary

    draft, selection, plan, basis, eid = fixture(tmp_path)
    payload = research(eid)
    payload.brief.open_questions[0].affected_keys = [selection.page_id]
    checked = scoped_boundary(payload, eid)
    checked.constraints[0].subject = selection.page_id
    payload.brief.constraints = [item.model_copy(deep=True) for item in checked.constraints]
    basis.brief, basis.boundary, basis.research = payload.brief, checked, payload
    basis.offered_evidence_ids = frozenset(row["evidence_id"] for row in basis.source_packet["source_records"])
    original = payload.model_dump(mode="json")

    def change(model, data, packet):
        if source_defect and model is GuideSourceReview:
            data["disposition"] = "revise"
            data["findings"] = [dict(key="excluded-precision-reappeared", code="scope-violation", severity="material",
                targets=[dict(kind="page", key=selection.page_id, field_or_null="/history_sections/0/body/text")],
                evidence_ids=[eid], explanation="The supplied field asserts precision excluded by its independent scope check.",
                requested_action="rewrite", next_question_or_null=None)]

    run = ReviewRun(eid, change)
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert result.passed is not source_defect
    if source_defect:
        assert any("precision excluded" in gap for gap in result.gaps)
    packet = run.calls[0][2]
    assert packet["publication_scope"]["question_scope_decisions"][0]["question_key"] == "precise-timing"
    assert packet["publication_scope"]["remaining_material_basis_question_keys"] == []
    assert packet["checked_basis"]["brief"]["open_questions"][0]["status"] == "open"
    assert packet["checked_basis"]["brief"]["omissions"][0]["essential"]
    assert packet["checked_basis"]["boundary"]["constraints"] == checked.model_dump(mode="json")["constraints"]
    assert payload.model_dump(mode="json") == original
    for _, _, reader, _ in run.calls[1:]:
        assert "publication_scope" not in reader and "precise-timing" not in json.dumps(reader)
    assert "publication_scope" not in draft.page.model_dump(mode="json")


def story_target_entries(eid):
    quests = tuple(QuestObservation(key=key, quest_id=None, title="A local beginning",
        wiki_url="https://warcraft.wiki.gg/wiki/" + key, document_id="quest-" + key,
        evidence_ids=[eid], faction="shared", faction_evidence_ids=[eid], headings=[],
        relations=[], giver_text=None, giver_evidence_ids=[], field_evidence={}, gaps=[])
        for key in ("one-opening", "two-opening"))
    decisions = StoryDecisionPayload.model_validate(dict(groups=[dict(key="group-" + quest.key,
        identity_anchor_quest_key=quest.key, member_quest_keys=[quest.key], disposition="major",
        significance_reason="A substantial local development", evidence_ids=[eid], joins=[], gaps=[],
        entries=[dict(route_key="local-contact", quest_key=quest.key, kind="unresolved", faction="shared",
            principal_evidence_ids=[eid], reason="Map proof remains unresolved", title="A beginning",
            call_to_action="Speak with the local keeper.", safe_surface_evidence_ids=[eid])])
        for quest in quests], omissions=[], pair_decisions=[], source_gaps=[]))
    return SimpleNamespace(story_decisions=decisions, quests=quests)


@pytest.mark.parametrize("fault", [None, "unknown-target", "unoffered-evidence", "untyped-context-key"])
def test_source_editor_can_question_unpublished_qualified_routes_without_prior_questions(tmp_path, fault):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    entries = story_target_entries(eid)
    routes = [story_family_id(selection.page_id, quest) + "-local-contact" for quest in entries.quests]
    # The same short route label belongs to two DIFFERENT stories. Neither
    # qualified route is a public invitation or an earlier question target.
    assert len(set(routes)) == 2
    assert not set(routes) & {card.id for card in draft.page.story_invitations}
    question = dict(key="missing-contact-proof", question="Can these original openings be mapped safely?",
        affected_keys=routes, material=True, next_discriminating_source_or_null=None,
        status="budget_limited", evidence_ids=[eid], resolution_or_null=None)

    def change(model, data, packet):
        if model is not GuideSourceReview:
            return
        data.update(disposition="revise", open_questions=[deepcopy(question)])
        if fault == "unknown-target":
            data["open_questions"][0]["affected_keys"] = ["invented-qualified-route"]
        elif fault == "untyped-context-key":
            data["open_questions"][0]["affected_keys"] = ["unverified-map-dictionary-key"]
        elif fault == "unoffered-evidence":
            data["open_questions"][0]["evidence_ids"] = ["unread-contact-original"]

    run = ReviewRun(eid, change)
    context = dict(story_decisions=entries.story_decisions.model_dump(mode="json"),
        map_resolutions={**{route: {"status": "source_gap"} for route in routes},
            "unverified-map-dictionary-key": {"status": "source_gap"}},
        selection_proposal={"questions": []})
    kwargs = dict(prepared_draft=draft, selection=selection, prepared_plan=plan,
        basis=basis, entries=entries, story_context=context)
    if fault:
        with pytest.raises(ValueError, match="Unknown"):
            review_guide(run, **kwargs)
        assert len(run.calls) == 1
        return
    result = review_guide(run, **kwargs)
    assert not result.passed  # Valid question addresses do not turn uncertainty into a pass.
    assert result.source_review.open_questions[0].affected_keys == routes
    assert len(run.calls) == 7  # Source review no longer prevents all six readers.
    packet = run.calls[0][2]
    targets = packet["question_target_catalog"]
    assert {target["key"] for target in targets if target["kind"] == "story_route"} == set(routes)
    assert {target["group_key"] for target in targets} == {group.key for group in entries.story_decisions.groups}
    assert _offered(packet)[:2] == _offered(basis.source_packet)[:2]
    assert all("question_target_catalog" not in item and "story_context" not in item
               for _, _, item, _ in run.calls[1:])


def test_source_review_does_not_manufacture_route_targets_without_the_observed_anchor():
    entries = story_target_entries("original")
    entries.quests = entries.quests[1:]
    with pytest.raises(ValueError, match="no observed story anchor"):
        _story_question_targets("zone-greenwood", entries)
