"""Unanswered precision can leave readiness only through an independent scope check."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_guide_research import boundary
from test_research_stage import _brief, _client, _sources

from pipeline.research.guide_models import (
    GuideBoundaryCheckPayload,
    GuideQuestionScopeDecision,
    GuideResearchPayload,
)
from pipeline.research.guide_research import (
    GuideBasis,
    _basis_blockers,
    _validate_continuity,
    _validate_reconciliation,
    effective_basis_obligations,
    guide_publication_scope_packet,
    guide_question_scope_inputs,
    research_guide_basis,
    validate_guide_boundary_scope,
)
from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
from pipeline.research.models import BoundaryCheckPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest
from pipeline.research.stage import ResearchConfiguration, _prepare
from pipeline.research.wire import expand_source_records


def research(eid="original"):
    brief = _brief(eid)
    brief["open_questions"] = [dict(key="precise-timing", question="When did the distant damage first occur?",
        affected_keys=["zone-grove"], material=True, next_discriminating_source_or_null="Compare original local accounts",
        status="open", evidence_ids=[eid], resolution_or_null=None)]
    brief["omissions"] = [dict(subject="Precise damage timing", reason="The original does not establish a date.",
        essential=True, evidence_ids=[eid])]
    return GuideResearchPayload(brief=brief, candidates=[], coverage=[],
        question_routes=[dict(question_key="precise-timing", phase="basis")],
        omission_links=[dict(omission_subject="Precise damage timing", question_keys=["precise-timing"])])


def scoped_boundary(payload, eid="original"):
    value = boundary(eid)
    value["safe_material_to_retain"] = [dict(key="standing-purpose", statement="The institution protects the farms.",
        kind="public_history", essential=True, evidence_ids=[eid], reason="Its longstanding purpose is established.")]
    value["constraints"] = [dict(key="exclude-precise-timing", subject="zone-grove",
        scope=dict(factions=[], representation_refs=[], qualification="Whole checked guide; no precise date asserted."),
        disposition="context_only", text="Do not publish the exact date of the distant damage.", material=True,
        evidence_ids=[eid], reason="The useful standing account does not depend on this precision.")]
    value["question_scope_decisions"] = [dict(question_key="precise-timing",
        question_revision_sha256=guide_question_scope_inputs(payload, BoundaryCheckPayload.model_validate(boundary(eid)))[0]["question_revision_sha256"],
        omission_subjects=["Precise damage timing"], excluded_precision="the exact date of the distant damage",
        retained_safe_material_keys=["standing-purpose"], exclusion_constraint_key="exclude-precise-timing",
        evidence_ids=[eid], reason="Retain the supported purpose while excluding a date that is unnecessary to explain it.")]
    return GuideBoundaryCheckPayload.model_validate(value)


def obligations(payload, checked):
    return effective_basis_obligations(payload, checked, offered_evidence_ids={"original"})


def original_library(**changes):
    record = {"text": "An exact original passage.", "pointer_status": "resolved", "document_id": "document"}
    record.update(changes)
    return SimpleNamespace(record=lambda eid: record, pointer_for=lambda eid: object(),
                           resolve=lambda pointer, document_id: {"text": record["text"]})


def test_default_and_legacy_pass_do_not_dispose_of_material_unknowns():
    payload = research()
    for checked in (BoundaryCheckPayload.model_validate(boundary("original")),
                    GuideBoundaryCheckPayload.model_validate(boundary("original"))):
        assert len(obligations(payload, checked).questions) == 1
        assert len(obligations(payload, checked).omissions) == 1
        assert _basis_blockers(payload, checked, reconciled=True) == [
            "Unresolved material question: precise-timing", "Essential omission in brief: Precise damage timing"]
    assert "question_scope_decisions" not in BoundaryCheckPayload.model_json_schema()["properties"]
    raw = payload.model_dump(mode="json")
    raw["question_scope_decisions"] = scoped_boundary(payload).question_scope_decisions
    with pytest.raises(ValueError, match="Extra inputs"):
        GuideResearchPayload.model_validate(raw)


@pytest.mark.parametrize("model", [BoundaryCheckPayload, GuideBoundaryCheckPayload])
def test_default_publication_scope_preserves_existing_basis_without_research_snapshot(model):
    basis = SimpleNamespace(boundary=model.model_validate(boundary("original")))
    assert guide_publication_scope_packet(basis, offered_evidence_ids=set()) == {}


def test_checked_narrow_scope_projects_readiness_without_changing_original_records():
    payload = research()
    original = payload.model_dump(mode="json")
    checked = scoped_boundary(payload)
    validate_guide_boundary_scope(payload, checked, prior_boundary=BoundaryCheckPayload.model_validate(boundary("original")),
                                  offered_evidence_ids={"original"}, library=original_library())
    effective = obligations(payload, checked)
    assert effective.questions == effective.omissions == ()
    assert effective.scope_decisions == tuple(checked.question_scope_decisions)
    assert _basis_blockers(payload, checked, reconciled=True, offered_evidence_ids={"original"}) == []
    assert _basis_blockers(payload, checked, reconciled=False, offered_evidence_ids={"original"}) == [
        "Research has not been reconciled with the independent boundary"]
    assert payload.model_dump(mode="json") == original
    assert payload.brief.open_questions[0].status == "open"
    assert payload.brief.open_questions[0].material and payload.brief.omissions[0].essential


@pytest.mark.parametrize("mutation", ["question", "proof", "affected", "phase", "omission", "links", "representation", "opening"])
def test_scope_rejects_changed_question_ownership_omission_or_actual_frame(mutation):
    payload = research()
    checked = scoped_boundary(payload)
    if mutation == "question":
        payload.brief.open_questions[0].question += " Or its essential cause?"
    elif mutation == "proof":
        payload.brief.open_questions[0].evidence_ids.append("new-original")
    elif mutation == "affected":
        payload.brief.open_questions[0].affected_keys.append("institution")
    elif mutation == "phase":
        payload.question_routes[0].phase = "entries"
    elif mutation == "omission":
        payload.brief.omissions[0].reason = "A different missing explanation."
    elif mutation == "links":
        payload.omission_links[0].question_keys.append("a-required-cause")
    elif mutation == "representation":
        payload.brief.depiction.representation = "another-era"
    else:
        checked.entry_situation = "A different local opening after the damage."
    with pytest.raises(ValueError, match="Stale|existing unanswered"):
        obligations(payload, checked)


@pytest.mark.parametrize("mutation", ["unknown-question", "wrong-omission", "missing-omission", "unknown-safe", "optional-safe",
    "unknown-constraint", "nonmaterial-constraint", "wrong-disposition", "wrong-subject", "wrong-faction", "wrong-representation", "unbound-text",
    "unoffered-decision", "unoffered-exclusion", "unoffered-safe"])
def test_scope_rejects_unbound_unoffered_or_insufficient_private_authority(mutation):
    payload = research()
    checked = scoped_boundary(payload)
    decision = checked.question_scope_decisions[0]
    if mutation == "unknown-question":
        decision.question_key = "unknown"
    elif mutation == "wrong-omission":
        decision.omission_subjects = ["A different omission"]
    elif mutation == "missing-omission":
        decision.omission_subjects = []
    elif mutation == "unknown-safe":
        decision.retained_safe_material_keys = ["unknown"]
    elif mutation == "optional-safe":
        checked.safe_material_to_retain[0].essential = False
    elif mutation == "unknown-constraint":
        decision.exclusion_constraint_key = "unknown"
    elif mutation == "nonmaterial-constraint":
        checked.constraints[0].material = False
    elif mutation == "wrong-disposition":
        checked.constraints[0].disposition = "established"
    elif mutation == "wrong-subject":
        checked.constraints[0].subject = "another-zone"
    elif mutation == "wrong-faction":
        checked.constraints[0].scope.factions = ["Horde"]
    elif mutation == "wrong-representation":
        checked.constraints[0].scope.representation_refs = ["another-era"]
    elif mutation == "unbound-text":
        checked.constraints[0].text = "A constraint about something else."
    elif mutation == "unoffered-decision":
        decision.evidence_ids = ["unread"]
    elif mutation == "unoffered-exclusion":
        checked.constraints[0].evidence_ids.append("unread")
    else:
        checked.safe_material_to_retain[0].evidence_ids.append("unread")
    with pytest.raises(ValueError):
        obligations(payload, checked)


@pytest.mark.parametrize("fault", ["subject", "proof", "both"])
def test_scope_constraint_feedback_distinguishes_subject_keys_from_missing_proof(fault):
    payload = research()
    checked = scoped_boundary(payload)
    if fault in {"subject", "both"}:
        checked.constraints[0].subject = payload.brief.omissions[0].subject
    if fault in {"proof", "both"}:
        checked.question_scope_decisions[0].evidence_ids.append("additional-original")
    with pytest.raises(ValueError) as raised:
        effective_basis_obligations(payload, checked, offered_evidence_ids={"original", "additional-original"})
    message = str(raised.value)
    assert "exclude-precise-timing" in message and "precise-timing" in message
    assert ("subject must exactly match question.affected_keys" in message) == (fault in {"subject", "both"})
    assert ("evidence_ids must include every decision.evidence_ids ID" in message) == (fault in {"proof", "both"})
    if fault in {"subject", "both"}:
        assert "zone-grove" in message and "omission label is not a subject key" in message
    if fault in {"proof", "both"}:
        assert "missing: additional-original" in message


def test_scope_input_exposes_existing_guards_without_changing_the_bound_revision():
    payload = research()
    packet = guide_question_scope_inputs(payload, BoundaryCheckPayload.model_validate(boundary("original")))[0]
    requirements = packet.pop("exclusion_constraint_requirements")
    revision = packet.pop("question_revision_sha256")
    assert digest(packet) == revision
    assert requirements["allowed_subject_keys"] == payload.brief.open_questions[0].affected_keys
    assert requirements["material"] is True and requirements["disposition"] == "context_only"
    assert requirements["scope"] == {"factions": [], "representation_refs": []}
    assert "every decision.evidence_ids" in requirements["evidence_ids"]
    assert "question.affected_keys" in GuideQuestionScopeDecision.model_fields["exclusion_constraint_key"].description


def test_scope_needs_prior_independent_pass_and_unchanged_opening():
    payload = research()
    checked = scoped_boundary(payload)
    for prior in (None, BoundaryCheckPayload.model_validate(boundary("original", disposition="revise"))):
        with pytest.raises(ValueError, match="previously passed"):
            validate_guide_boundary_scope(payload, checked, prior_boundary=prior, offered_evidence_ids={"original"})
    prior = BoundaryCheckPayload.model_validate(boundary("original"))
    prior.entry_situation = "An earlier independently checked opening."
    with pytest.raises(ValueError, match="unchanged"):
        validate_guide_boundary_scope(payload, checked, prior_boundary=prior, offered_evidence_ids={"original"})
    raw = checked.model_dump(mode="json")
    raw["disposition"] = "revise"
    with pytest.raises(ValueError, match="boundary pass"):
        GuideBoundaryCheckPayload.model_validate(raw)


@pytest.mark.parametrize("failure", ["derived", "unresolved", "missing-pointer", "different-original", "no-library"])
def test_phase_acceptance_checks_actual_original_proof_not_only_offered_identifiers(failure):
    payload = research()
    checked = scoped_boundary(payload)
    library = original_library()
    if failure == "derived":
        library = original_library(source_provenance="legacy_derived_parser_observation")
    elif failure == "unresolved":
        library = original_library(pointer_status="unresolved")
    elif failure == "missing-pointer":
        library.pointer_for = lambda eid: None
    elif failure == "different-original":
        library.resolve = lambda pointer, document_id: {"text": "A different source passage."}
    else:
        library = None
    with pytest.raises(ValueError, match="original"):
        validate_guide_boundary_scope(payload, checked,
            prior_boundary=BoundaryCheckPayload.model_validate(boundary("original")),
            offered_evidence_ids={"original"}, library=library)


@pytest.mark.parametrize("other_phase", ["basis", "entries"])
def test_mixed_omission_retains_unanswered_required_cause_or_entry_component(other_phase):
    payload = research()
    question = payload.brief.open_questions[0].model_copy(deep=True)
    question.key, question.question = "required-component", "What required cause or entry has not been established?"
    payload.brief.open_questions.append(question)
    payload.question_routes.append(payload.question_routes[0].model_copy(update={"question_key": question.key, "phase": other_phase}))
    payload.omission_links[0].question_keys.append(question.key)
    checked = scoped_boundary(payload)
    assert [item.subject for item in obligations(payload, checked).omissions] == ["Precise damage timing"]
    if other_phase == "basis":
        assert [item.key for item in obligations(payload, checked).questions] == ["required-component"]
    question.status, question.resolution_or_null = "resolved", "The original now establishes this required component."
    assert obligations(payload, checked).omissions == ()


def test_material_constraints_and_unsupported_frame_cannot_be_scoped_away():
    payload = research()
    checked = scoped_boundary(payload)
    payload.brief.constraints.append(checked.constraints[0].model_copy(update={
        "key": "essential-cause", "disposition": "unresolved"}))
    assert _basis_blockers(payload, checked, reconciled=True, offered_evidence_ids={"original"}) == [
        "Unresolved material constraint: essential-cause"]
    payload.brief.depiction.status = "unresolved"
    with pytest.raises(ValueError, match="frame"):
        obligations(payload, checked)


def test_reconciliation_keeps_unknown_omission_and_exclusion_but_accepts_unrelated_positive_edits():
    prior = research()
    checked = scoped_boundary(prior)
    current = prior.model_copy(deep=True)
    current.brief.constraints = deepcopy(checked.constraints)
    current.brief.depiction.label = "A clearer label"
    current.brief.depiction.evidence_ids.append("new-positive-proof")
    current.brief.depiction.entry_basis.representation_evidence_ids.append("new-positive-proof")
    current.brief.accounts[0].premise = "A clearer supported explanation of the same institution."
    _validate_continuity(current, prior)
    _validate_reconciliation(current, prior, checked, offered_evidence_ids={"original", "new-positive-proof"})
    for mutation in ("resolve", "drop-omission", "drop-exclusion", "drop-positive-account"):
        changed = current.model_copy(deep=True)
        if mutation == "resolve":
            changed.brief.open_questions[0].status = "resolved"
            changed.brief.open_questions[0].resolution_or_null = "Pretend the fact was answered."
        elif mutation == "drop-omission":
            changed.brief.omissions = []
        elif mutation == "drop-exclusion":
            changed.brief.constraints = []
        else:
            changed.brief.accounts = []
        with pytest.raises(ValueError):
            _validate_reconciliation(changed, prior, checked, offered_evidence_ids={"original", "new-positive-proof"})


def test_publication_scope_stays_bound_when_only_entry_answers_and_omissions_change():
    payload = research()
    entry = payload.brief.open_questions[0].model_copy(update={"key": "entry-start"}, deep=True)
    payload.brief.open_questions.append(entry)
    payload.question_routes.append(payload.question_routes[0].model_copy(update={"question_key": entry.key, "phase": "entries"}))
    payload.brief.omissions.append(payload.brief.omissions[0].model_copy(update={"subject": "Required local start"}))
    payload.omission_links.append(payload.omission_links[0].model_copy(update={
        "omission_subject": "Required local start", "question_keys": [entry.key]}))
    checked = scoped_boundary(payload)
    payload.brief.constraints = deepcopy(checked.constraints)
    basis = GuideBasis(metadata=PageMetadata("zone-grove", "zone", "Grove", "https://warcraft.wiki.gg/wiki/Grove"),
        brief=payload.brief, boundary=checked, inventory=None, research=payload,
        offered_evidence_ids=frozenset({"original"}), offered_documents=frozenset(), source_packet={},
        phase_paths=(), blockers=(), reconciled=True)
    before = guide_publication_scope_packet(basis, offered_evidence_ids={"original"})
    final = entry.model_copy(update={"status": "resolved", "resolution_or_null": "The original start is established."})
    authoring = authoring_basis_with_entry_dispositions(basis, [final], library=original_library(),
                                                       offered_evidence_ids={"original"})
    assert guide_publication_scope_packet(authoring, offered_evidence_ids={"original"}) == before
    assert before["remaining_material_basis_question_keys"] == before["remaining_essential_basis_omission_subjects"] == []
    assert payload.brief.open_questions[1].status == "open" and payload.brief.omissions[1].essential
    assert authoring.brief.open_questions[0].status == "open" and authoring.brief.omissions[0].essential


@pytest.mark.parametrize("first_recheck_approves", [True, False])
def test_actual_bounded_recheck_accepts_scope_without_source_calls_and_replays_unchanged(tmp_path: Path, first_recheck_approves):
    calls = []
    original_research = None

    def provider(request):
        nonlocal original_research
        body = json.loads(request.content)
        terminal = body["tools"][-1]["name"]
        packet = json.loads(body["input"][-1]["content"])
        rows = packet.get("source_records", packet.get("orientation", {}).get("units", []))
        if isinstance(rows, dict):
            rows = expand_source_records(rows)
        eid = next(row["evidence_id"] for row in rows if "green woodland" in row["text"])
        calls.append(terminal)
        if terminal == "submit_boundary_check":
            assert "provisional_research" not in packet and "AUTHOR_PROPOSED_OPENING" not in json.dumps(packet)
            if "scope_review_inputs" in packet and (first_recheck_approves or calls.count(terminal) > 2):
                assert original_research is not None
                checked = scoped_boundary(original_research, eid)
                assert checked.question_scope_decisions[0].question_revision_sha256 == packet["scope_review_inputs"][0]["question_revision_sha256"]
                value = checked.model_dump(mode="json")
            else:
                value = GuideBoundaryCheckPayload.model_validate(boundary(eid)).model_dump(mode="json")
        else:
            payload = research(eid)
            if original_research is None:
                original_research = payload.model_copy(deep=True)
            if "active_research_questions" in packet:
                assert packet["active_research_questions"][0]["status"] == "open"
                assert "independent scope adjudication" in body["instructions"]
            if terminal == "submit_reconciled_research":
                payload.brief.constraints = deepcopy(GuideBoundaryCheckPayload.model_validate(packet["independent_boundary"]).constraints)
                assert [tool["name"] for tool in body["tools"]] == [terminal]
            value = payload.model_dump(mode="json")
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(value), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    run = _prepare(source, tmp_path / "run", client, ledger, "scoped-basis", ResearchConfiguration(publication_format="guide-v2"), False)
    metadata = PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove")
    packet = {"subject": {"id": metadata.id}, "orientation": run.library.orientation("zone-grove", max_chars=6000),
              "representation_candidates": [{"representation_ref": "requested-zone-grove"}]}
    try:
        result = research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
                                      representation_refs=["requested-zone-grove"])
        assert result.ready and result.reconciled
        expected = ["submit_guide_research", "submit_boundary_check", "submit_guide_research", "submit_boundary_check"]
        if not first_recheck_approves:
            expected.extend(["submit_guide_research", "submit_boundary_check"])
        expected.append("submit_reconciled_research")
        assert calls == expected
        assert result.brief.open_questions[0] == original_research.brief.open_questions[0]
        assert result.brief.omissions == original_research.brief.omissions
        assert result.research.question_routes == original_research.question_routes
        assert result.brief.constraints[0].disposition == "context_only"
        assert isinstance(result.boundary, GuideBoundaryCheckPayload) and result.boundary.question_scope_decisions
        counters = deepcopy(run.state.data["counters"])
        assert counters["zone-grove-research"] == (3 if first_recheck_approves else 4)
        assert counters["zone-grove-revisits"] == (1 if first_recheck_approves else 2)
        replay = research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
                                      representation_refs=["requested-zone-grove"])
        assert replay == result and calls == expected and run.state.data["counters"] == counters
    finally:
        run.sources.close()
