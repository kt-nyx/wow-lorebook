"""Missing prose connections can use originals without reopening frozen selection."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_guide_authoring import draft_for, plain_page, plan_for, sources
from test_guide_review import basis_for, reader_answer

from pipeline.research.guide_authoring import (
    authored_fields,
    bind_author_prose,
    finalize_author_draft,
)
from pipeline.research.guide_prose_repair import (
    ProseSourceRepairPayload,
    editable_prose_fields,
    prose_revision_fields,
    prose_revision_findings,
    repair_prose_sources,
    validate_prose_source_repair,
)
from pipeline.research.guide_review import GuideReaderReview, ReaderDecision, guide_review_views
from pipeline.research.models import Finding
from pipeline.research.runtime import ResearchRuntimeError
from pipeline.research.stage import _offered


def fixture(tmp_path):
    library, units = sources(tmp_path, extra_html="<p>The wardens tend the trees because their roots protect the settlement.</p>")
    page = plain_page()
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    finding = Finding(key="missing-cause", code="prior-causal-bridge", severity="material", evidence_ids=[units[0]["evidence_id"]],
        targets=[dict(kind="page", key=selection.page_id, field_or_null="/history_sections/0/body/text")],
        explanation="The existing paragraph does not explain the wardens' purpose.", requested_action="retrieve",
        next_question_or_null="Read the wardens' earlier account.")
    return library, units, selection, plan, draft, finding


@pytest.mark.parametrize("missing_binding", [False, pytest.param(True, id="missing-field-binding")])
def test_focused_source_pass_delivers_a_new_original_and_preserves_fixed_inputs(tmp_path, missing_binding):
    library, units, selection, plan, draft, finding = fixture(tmp_path)
    eid, new_id = units[0]["evidence_id"], units[-1]["evidence_id"]
    if missing_binding:
        draft.field_evidence = [item for item in draft.field_evidence
                                if item.field_path != "/history_sections/0/body/text"]
    before = deepcopy((selection.model_dump(), plan.model_dump(), draft.model_dump(), finding.model_dump()))

    def phase(page, name, role, model, _instruction, packet, **kwargs):
        assert page == selection.page_id and name == "guide-prose-sources-0" and role == page + "-research"
        assert kwargs["source_tools"] is True and kwargs["max_turns"] == 2
        assert packet["retrieve_requests"][0]["finding"] == finding.model_dump(mode="json")
        assert packet["affected_prose"] == [dict(field_path="/history_sections/0/body/text",
            text=draft.page.history_sections[0].body.text, evidence_ids=[] if missing_binding else [eid])]
        assert packet["frozen_plan"]["plan_sha256"] == plan.plan_sha256
        assert packet["frozen_plan"]["selection_sha256"] == plan.selection_sha256
        assert new_id not in _offered(packet)[0]  # Cached/read by the fixture is not delivered to this role yet.
        record = library.record(new_id)
        delivered = library.read(record["document_id"], selection=record["block_id"])["units"]
        ids = _offered(packet)[0] | {unit["evidence_id"] for unit in delivered}
        result = model(dispositions=[dict(request_key=packet["retrieve_requests"][0]["request_key"], status="resolved",
            evidence_ids=[new_id], note="The original establishes the safe missing cause.")])
        kwargs["semantic_validator"](result, ids)
        return SimpleNamespace(payload=result, offered=ids, artifact_path="editorial/prose-sources.json")

    run = SimpleNamespace(library=library, directory=tmp_path, config=SimpleNamespace(editorial_input_target=100000, targeted_research_turns=16),
        remaining_before_phase=lambda *_: 2, phase=phase)
    result = repair_prose_sources(run, basis=basis_for(library, units), selection=selection, plan=plan, draft=draft,
        findings=[finding], offered_evidence_ids={unit["evidence_id"] for unit in units[:-1]})
    assert new_id in result.offered_evidence_ids and not result.gaps and not result.blocked
    assert before == (selection.model_dump(), plan.model_dump(), draft.model_dump(), finding.model_dump())


@pytest.mark.parametrize("fault", ["unoffered", "context-only", "legacy", "nonexact"])
def test_positive_repair_requires_delivered_exact_citable_originals(tmp_path, fault):
    library, units, *_ = fixture(tmp_path)
    eid = units[0]["evidence_id"]
    row = library._records[eid]
    offered = {eid}
    if fault == "unoffered":
        offered = set()
    elif fault == "context-only":
        row["pointer_status"] = "context_only"
    elif fault == "legacy":
        row["source_provenance"] = "legacy_derived_parser_observation"
    else:
        row["text"] += " An unsupported addition."
    payload = ProseSourceRepairPayload(dispositions=[dict(request_key="known", status="resolved", evidence_ids=[eid], note="A positive claim.")])
    with pytest.raises(ValueError, match="not delivered|exact original"):
        validate_prose_source_repair(payload, request_keys=["known"], library=library, offered_evidence_ids=offered)


def test_repair_cannot_replace_manuscript_or_drop_duplicate_or_invent_requests(tmp_path):
    library, units, *_ = fixture(tmp_path)
    item = dict(request_key="known", status="resolved", evidence_ids=[units[0]["evidence_id"]], note="Original proof.")
    with pytest.raises(ValidationError):
        ProseSourceRepairPayload.model_validate(dict(dispositions=[item], page={"text": "Replacement prose"}))
    with pytest.raises(ValidationError, match="needs original evidence"):
        ProseSourceRepairPayload(dispositions=[{**item, "evidence_ids": []}])
    for dispositions in ([], [item, item], [{**item, "request_key": "invented"}]):
        with pytest.raises(ValueError, match="exactly once"):
            validate_prose_source_repair(ProseSourceRepairPayload(dispositions=dispositions), request_keys=["known"],
                library=library, offered_evidence_ids={units[0]["evidence_id"]})


@pytest.mark.parametrize("status", ["unresolved", "source_unavailable", "budget", "stopped", "structural", "rewrite-only"])
def test_unavailable_unresolved_or_frozen_structural_work_stays_explicit_and_no_extra_cycles(tmp_path, status):
    library, units, selection, plan, draft, finding = fixture(tmp_path)
    if status == "structural":
        finding.targets[0].field_or_null = "/landmarks"
    elif status == "rewrite-only":
        finding.requested_action = "rewrite"
    calls = []

    def phase(*args, **_kwargs):
        calls.append(args[1])
        if status == "stopped":
            raise ResearchRuntimeError("Source deadline exhausted")
        packet = args[5]
        return SimpleNamespace(payload=ProseSourceRepairPayload(dispositions=[dict(
            request_key=packet["retrieve_requests"][0]["request_key"], status=status, evidence_ids=[], note="The missing connection is not established.")]),
            offered=_offered(packet)[0], artifact_path="prose-sources.json")

    run = SimpleNamespace(library=library, directory=tmp_path, config=SimpleNamespace(editorial_input_target=100000, targeted_research_turns=16),
        remaining_before_phase=lambda *_: 0 if status == "budget" else 3, phase=phase)
    result = repair_prose_sources(run, basis=basis_for(library, units), selection=selection, plan=plan, draft=draft,
        findings=[finding], offered_evidence_ids={unit["evidence_id"] for unit in units})
    assert bool(calls) == (status in {"unresolved", "source_unavailable", "stopped"})
    assert bool(result.gaps) == (status != "rewrite-only")
    assert result.blocked == (status != "rewrite-only")


def reader_fixture(tmp_path, kind="zone"):
    library, units = sources(tmp_path)
    page = plain_page(kind)
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    prepared = finalize_author_draft(draft, prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    return library, units, selection, plan, draft, prepared, guide_review_views(prepared.page)


def reader_decision(view, finding):
    review = GuideReaderReview.model_validate({**reader_answer(), "disposition": "revise", "findings": [finding]})
    return ReaderDecision((view.key,), view.display_sha256, review, "editorial/reader-review.json")


def capture_repair_run(tmp_path, library, eid, packets):
    def phase(_page, _name, _role, model, _instruction, packet, **kwargs):
        packets.append(packet)
        ids = _offered(packet)[0]
        payload = model(dispositions=[dict(request_key=item["request_key"], status="resolved",
            evidence_ids=[eid], note="The supplied original establishes this existing prose connection.")
            for item in packet["retrieve_requests"]])
        kwargs["semantic_validator"](payload, ids)
        return SimpleNamespace(payload=payload, offered=ids, artifact_path="editorial/prose-sources.json")
    return SimpleNamespace(library=library, directory=tmp_path,
        config=SimpleNamespace(editorial_input_target=100000, targeted_research_turns=16),
        remaining_before_phase=lambda *_: 3, phase=phase)


@pytest.mark.parametrize("kind,disclosure", [("zone", "concealed"), ("instance", "concealed"), ("instance", "revealed")])
def test_reader_retrieval_maps_filtered_card_identity_and_shown_portrait(tmp_path, kind, disclosure):
    library, units, selection, plan, draft, prepared, views = reader_fixture(tmp_path, kind)
    if kind == "zone":
        collection, leaf = "story_invitations", "/call_to_action/text"
        view, visible_index, full_index = next((view, index, full_index)
            for view in views if view.context.disclosure == disclosure
            for index, entry in enumerate(view.display[collection])
            for full_index, original in enumerate(draft.page.story_invitations)
            if original.id == entry["id"] and index != full_index)
        canonical = f"/{collection}/{full_index}" + leaf
    else:
        collection, leaf = "characters", "/description/text"
        entry = next(item for item in draft.page.characters if item.default is not None and item.default != item.revealed)
        view, visible_index = next((view, index) for view in views if view.context.disclosure == disclosure
            for index, visible in enumerate(view.display[collection]) if visible["id"] == entry.id)
        full_index = next(index for index, original in enumerate(draft.page.characters) if original.id == entry.id)
        variant = "default" if disclosure == "concealed" else "revealed"
        canonical = f"/{collection}/{full_index}/{variant}" + leaf
    path = f"/{collection}/{visible_index}" + leaf
    finding = Finding(key="missing-context", code="prior-causal-bridge", severity="material", evidence_ids=[],
        targets=[dict(kind="projected_text", key=path, field_or_null=None)],
        explanation="The visible existing card needs earlier context.", requested_action="retrieve", next_question_or_null="Read the earlier account.")
    packets = []
    run = capture_repair_run(tmp_path, library, units[0]["evidence_id"], packets)
    decision = reader_decision(view, finding)
    result = repair_prose_sources(run, basis=basis_for(library, units), selection=selection, plan=plan, draft=draft,
        findings=[], offered_evidence_ids=set(library._records), prepared_draft=prepared,
        reader_reviews=[decision], review_views=views)
    assert not result.gaps and not result.blocked
    request = packets[0]["retrieve_requests"][0]
    assert request["field_paths"] == [canonical]
    assert request["finding"] == finding.model_dump(mode="json")
    assert request["origin"]["view_keys"] == [view.key]
    assert packets[0]["affected_prose"][0]["text"] == view.display[collection][visible_index][leaf.split("/")[1]]["text"]
    source, readers, gaps = prose_revision_findings(draft=draft, plan=plan, prepared_draft=prepared,
        findings=[], reader_reviews=[decision], review_views=views)
    assert not gaps
    assert prose_revision_fields(draft=draft, plan=plan, prepared_draft=prepared,
        findings=source, reader_reviews=readers, review_views=views) == frozenset({canonical})


def test_revision_fields_union_reviewers_and_shared_history_without_permissions_from_passed_views(tmp_path):
    _library, _units, selection, plan, draft, prepared, views = reader_fixture(tmp_path)
    alliance = next(view for view in views if view.context.faction == "Alliance" and view.context.disclosure == "concealed")
    horde = next(view for view in views if view.context.faction == "Horde" and view.context.disclosure == "concealed")
    unknown = next(view for view in views if view.context.faction == "unknown" and view.context.disclosure == "concealed")
    source = Finding(key="regional-state", code="state-context", severity="material", evidence_ids=[],
        targets=[dict(kind="page", key=selection.page_id, field_or_null="/currently/text")],
        explanation="The current state needs a clearer connection.", requested_action="rewrite", next_question_or_null=None)
    first = Finding(key="shared-history", code="causal-bridge", severity="material", evidence_ids=[],
        targets=[dict(kind="projected_text", key="/history_sections/0/body/text", field_or_null=None)],
        explanation="The shared historical paragraph needs its earlier cause.", requested_action="rewrite", next_question_or_null=None)
    second = first.model_copy(update={"key": "later-history", "targets": [first.targets[0].model_copy(
        update={"key": "/history_sections/1/body/text"})]})
    a_review = reader_decision(alliance, first)
    h_review = reader_decision(horde, second)
    h_review = ReaderDecision(h_review.view_keys, h_review.display_sha256,
        h_review.review.model_copy(update={"findings": [second, first]}), h_review.phase_path)
    passed = ReaderDecision((unknown.key,), unknown.display_sha256,
        GuideReaderReview.model_validate(reader_answer()), "editorial/passed-view.json")
    source_findings, readers, gaps = prose_revision_findings(draft=draft, plan=plan, prepared_draft=prepared,
        findings=[source], reader_reviews=[a_review, h_review, passed], review_views=views)
    assert not gaps and len(readers) == 2
    fields = prose_revision_fields(draft=draft, plan=plan, prepared_draft=prepared,
        findings=source_findings, reader_reviews=readers, review_views=views)
    assert fields == frozenset({"/currently/text", "/history_sections/0/body/text", "/history_sections/1/body/text"})
    assert all(view.display["history_sections"][0]["body"]["text"] == draft.page.history_sections[0].body.text for view in views)
    assert prose_revision_fields(draft=draft, plan=plan, prepared_draft=prepared,
        findings=[], reader_reviews=[passed], review_views=views) == frozenset()


@pytest.mark.parametrize("mismatched_view", [False, True])
def test_reader_request_identity_and_same_finding_source_provenance_stay_distinct(tmp_path, mismatched_view):
    library, units, selection, plan, draft, prepared, views = reader_fixture(tmp_path)
    view = views[0]
    path = "/history_sections/0/body/text"
    finding = Finding(key="shared-key", code="prior-causal-bridge", severity="material", evidence_ids=[],
        targets=[dict(kind="page", key=selection.page_id, field_or_null=path)],
        explanation="The paragraph needs an earlier cause.", requested_action="retrieve", next_question_or_null="Read the earlier account.")
    decision = reader_decision(view, finding)
    if mismatched_view:
        decision = ReaderDecision(decision.view_keys, "0" * 64, decision.review, decision.phase_path)
    packets = []
    run = capture_repair_run(tmp_path, library, units[0]["evidence_id"], packets)
    result = repair_prose_sources(run, basis=basis_for(library, units), selection=selection, plan=plan, draft=draft,
        findings=[] if mismatched_view else [finding], offered_evidence_ids=set(library._records), prepared_draft=prepared,
        reader_reviews=[decision], review_views=views)
    if mismatched_view:
        assert not packets and result.gaps and "projection" in result.gaps[0]
    else:
        requests = packets[0]["retrieve_requests"]
        assert not result.gaps and {item["origin"]["kind"] for item in requests} == {"source", "reader"}
        assert requests[0]["request_key"] != requests[1]["request_key"]
        assert all(item["finding"] == finding.model_dump(mode="json") and item["field_paths"] == [path] for item in requests)


@pytest.mark.parametrize("structural_path", ["/story_invitations", "/landmarks/0/wiki_url"])
@pytest.mark.parametrize("action", ["rewrite", "retrieve", "omit", "revise_brief"])
@pytest.mark.parametrize("mismatched_view", [False, True])
def test_revision_eligibility_keeps_exact_reader_binding_and_excludes_structural_work(tmp_path, action, mismatched_view, structural_path):
    _library, _units, selection, plan, draft, prepared, views = reader_fixture(tmp_path)
    view = views[0]
    prose = Finding(key="needed-cause", code="prior-causal-bridge", severity="material", evidence_ids=[],
        targets=[dict(kind="projected_text", key="/history_sections/0/body/text", field_or_null=None)],
        explanation="The existing paragraph needs its earlier cause.", requested_action=action,
        next_question_or_null="Read the earlier account." if action == "retrieve" else None)
    structural = Finding(key="missing-entry", code="entry-coverage", severity="material", evidence_ids=[],
        targets=[dict(kind="page", key=selection.page_id, field_or_null=structural_path)],
        explanation="A major story still needs its first entry.", requested_action="retrieve",
        next_question_or_null="Read the original first offer.")
    decision = reader_decision(view, prose)
    if mismatched_view:
        decision = ReaderDecision(decision.view_keys, "0" * 64, decision.review, decision.phase_path)
    source_findings, reader_reviews, gaps = prose_revision_findings(draft=draft, plan=plan, prepared_draft=prepared,
        findings=[structural], reader_reviews=[decision], review_views=views)
    assert not source_findings
    if mismatched_view:
        assert not reader_reviews and gaps and "projection" in gaps[0]
    else:
        assert not gaps and len(reader_reviews) == 1
        assert reader_reviews[0].review.findings == [prose]
        assert reader_reviews[0].display_sha256 == decision.display_sha256
        assert reader_reviews[0].view_keys == decision.view_keys


@pytest.mark.parametrize("action", ["omit", "revise_brief"])
@pytest.mark.parametrize(("kind", "path"), [("zone", "/history_sections/0"), ("zone", "/history_sections/0/body"),
    ("zone", "/landmarks/0"), ("instance", "/characters")])
def test_leaf_only_editorial_actions_cannot_remove_or_revise_structural_containers(tmp_path, action, kind, path):
    _library, _units, selection, plan, draft, prepared, views = reader_fixture(tmp_path, kind)
    finding = Finding(key="structural-edit", code="outside-authored-leaf", severity="material", evidence_ids=[],
        targets=[dict(kind="page", key=selection.page_id, field_or_null=path)],
        explanation="This action targets a container rather than an authored string.", requested_action=action,
        next_question_or_null=None)
    source, readers, gaps = prose_revision_findings(draft=draft, plan=plan, prepared_draft=prepared,
        findings=[finding], reader_reviews=[reader_decision(views[0], finding)], review_views=views)
    assert not source and not readers and not gaps


@pytest.mark.parametrize("kind,path", [("zone", "/name"), ("zone", "/landmarks/0/name"),
    ("zone", "/landmarks/0/type_label"), ("zone", "/story_invitations/0/giver_name"),
    ("instance", "/characters/0/revealed/name")])
def test_proof_required_identity_leaves_never_authorize_prose_revision(tmp_path, kind, path):
    _library, _units, selection, plan, draft, prepared, views = reader_fixture(tmp_path, kind)
    if path.endswith("giver_name") and draft.page.story_invitations[0].giver_name is None:
        draft.page.story_invitations[0].giver_name = "An observed giver"
    assert path in authored_fields(draft.page)  # Still requires original proof.
    assert path not in editable_prose_fields(draft)
    finding = Finding(key="identity-rewrite", code="identity-context", severity="material", evidence_ids=[],
        targets=[dict(kind="page", key=selection.page_id, field_or_null=path)],
        explanation="The reviewed identity needs an owning decision.", requested_action="rewrite", next_question_or_null=None)
    source, readers, gaps = prose_revision_findings(draft=draft, plan=plan, prepared_draft=prepared,
        findings=[finding], reader_reviews=[reader_decision(views[0], finding)], review_views=views)
    assert not source and not readers and not gaps


@pytest.mark.parametrize("kind,collection", [("zone", "landmarks"), ("zone", "story_invitations"),
    ("instance", "characters")])
def test_whole_card_rewrite_maps_only_editable_prose_leaves(tmp_path, kind, collection):
    _library, _units, selection, plan, draft, prepared, views = reader_fixture(tmp_path, kind)
    view = next(view for view in views if view.context.disclosure == "revealed" and view.display[collection])
    card_id = view.display[collection][0]["id"]
    index = next(i for i, item in enumerate(getattr(draft.page, collection)) if item.id == card_id)
    path = f"/{collection}/0"
    finding = Finding(key="card-context", code="card-context", severity="minor", evidence_ids=[],
        targets=[dict(kind="projected_text", key=view.key, field_or_null=path)],
        explanation="Explain the existing card more clearly.", requested_action="rewrite", next_question_or_null=None)
    source, readers, gaps = prose_revision_findings(draft=draft, plan=plan, prepared_draft=prepared,
        findings=[], reader_reviews=[reader_decision(view, finding)], review_views=views)
    assert not gaps and readers
    expected = {field for field in editable_prose_fields(draft) if field.startswith(f"/{collection}/{index}/")
                and (collection != "characters" or "/revealed/" in field)}
    if collection == "characters" and not (draft.page.characters[index].disclosure.identity_is_spoiler
                                            or draft.page.characters[index].disclosure.presence_is_spoiler):
        expected.add(f"/characters/{index}/default/description/text")
    assert prose_revision_fields(draft=draft, plan=plan, prepared_draft=prepared,
        findings=source, reader_reviews=readers, review_views=views) == expected
    assert expected and not any(field.endswith(("/name", "/type_label", "/giver_name")) for field in expected)


def test_actual_saved_valley_label_edit_is_structural_and_stays_frozen(tmp_path):
    saved = json.loads((Path(__file__).parent / "fixtures/guide-prose-revision-boundary.v1.json").read_text(encoding="utf-8"))
    library, units = sources(tmp_path)
    page = plain_page()
    template = page.landmarks[0]
    page.landmarks = [template.model_copy(deep=True, update={"id": f"landmark-{i}"}) for i in range(11)]
    page.landmarks[10].type_label = saved["prior_label"]
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    prepared = finalize_author_draft(draft, prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    findings = [Finding.model_validate(item) for item in saved["findings"]]
    assert {finding.targets[0].field_or_null for finding in findings} == {"/landmarks/10/type_label", "/story_invitations"}
    assert prose_revision_findings(draft=draft, plan=plan, prepared_draft=prepared,
        findings=findings, reader_reviews=[], review_views=[]) == ((), (), ())
    changed = draft.model_copy(deep=True)
    changed.page.landmarks[10].type_label = saved["rejected_label"]
    with pytest.raises(ValueError, match="frozen page/card identity"):
        bind_author_prose(changed, prepared_plan=plan, selection=selection,
            library=library, offered_evidence_ids=set(library._records), lore_targets=[])
