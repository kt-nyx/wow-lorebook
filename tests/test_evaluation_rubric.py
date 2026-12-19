from __future__ import annotations

import json
from copy import deepcopy

import pytest

from pipeline.evaluation.calibration import (
    CalibrationObservation,
    load_calibration_suite,
    score_calibration,
)
from pipeline.evaluation.packets import (
    ROLE_INSTRUCTIONS,
    build_blind_pair_packet,
    build_newcomer_packet,
    build_source_assessor_packet,
    build_source_intent_packet,
)
from pipeline.evaluation.rubric import (
    READER_DIMENSIONS,
    SOURCE_DIMENSIONS,
    NewcomerPayload,
    SourceIntentPayload,
    Warrant,
    _warrants,
    applicable_criteria,
    swapped_pair_consistency,
    validate_pairwise_payload,
    validate_role_payload,
    visible_fields,
)


@pytest.fixture
def case():
    return next(item for item in load_calibration_suite()[0] if item.case_id == "cultural-meaning")


def visible(case):
    key, text = next(iter(visible_fields(case.views[0]).items()))
    return {"kind": "visible", "ref_id": key, "quote": text}


def original(case):
    return {"kind": "source", "ref_id": case.evidence[0].id, "quote": case.evidence[0].text}


def reader(case):
    exemptions = applicable_criteria(case, "newcomer")
    return {
        "criteria": [{"criterion": key, "state": "not_applicable" if exemptions[key] else "pass",
                      "explanation": exemptions[key] or "The words explain the local practice and its consequence.",
                      "warrants": [] if exemptions[key] else [visible(case)], "finding_ids": []}
                     for key in READER_DIMENSIONS],
        "learned": [{"id": "meaning-1", "meaning": "Shared local work sustains the village.", "warrants": [visible(case)]}],
        "findings": [],
    }


def intent(case):
    return {
        "evidence_status": "adequate", "explanation": "Retained originals establish the central opening condition.",
        "questions": [{"id": "question-1", "question": "What explains the established condition?",
                       "importance": "essential", "importance_reason": "This makes the opening intelligible.",
                       "expected_safe_meaning": "The local practice explains the current condition.",
                       "source_warrants": [original(case)], "uncertainty": "No claim beyond retained originals."}],
    }


def assessor(case):
    warrants = [visible(case), original(case)]
    return {
        "criteria": [{"criterion": key, "state": "pass", "explanation": "The actual words convey supported safe meaning.",
                      "warrants": warrants, "finding_ids": []} for key in SOURCE_DIMENSIONS],
        "fields": [{"field_id": visible(case)["ref_id"], "status": "supported", "explanation": "The condition and consequence are supported.",
                    "warrants": warrants, "assertions": [{"claim": visible(case)["quote"], "status": "supported",
                    "explanation": "These originals support the scope and relationship.", "warrants": warrants}]}],
        "intent_dispositions": [{"question_id": "question-1", "disposition": "covered",
                                  "explanation": "The safe meaning is taught.", "warrants": warrants, "finding_ids": []}],
        "reader_grounding": [{"proposition_id": "meaning-1", "status": "taught",
                              "explanation": "Visible words convey this supported connection.", "warrants": warrants}],
        "findings": [],
    }


def finding(case, criterion="causal_story", materiality="material"):
    return {"id": "finding-1", "criterion": criterion, "target": visible(case)["ref_id"], "kind": "confusion",
            "materiality": materiality, "claim_or_missing_relationship": "The central connection is unexplained.",
            "warrants": [visible(case)], "reader_effect": "The reader cannot explain why the fields remain usable.",
            "earliest_demonstrated_stage": "unknown", "confidence": "unknown", "stage_evidence": [],
            "correction_stage": "drafting", "proposed_correction": "Explain the local work and consequence.",
            "preserved_meaning": "Keep the established local condition.", "uncertainty_or_counterevidence": "Earlier stages were not inspected."}


def validate_assessor(case, payload):
    return validate_role_payload("source_assessor", payload, case, case.views[0],
                                 SourceIntentPayload.model_validate(intent(case)), NewcomerPayload.model_validate(reader(case)))


def test_positive_evidence_and_private_role_isolation(case):
    private = {**case.private_metadata, "writer_plan": "PLAN_SENTINEL", "hidden_cast": "CAST_SENTINEL"}
    case = case.model_copy(update={"private_metadata": private, "provenance": {"label": "LABEL_SENTINEL"}})
    source_intent = validate_role_payload("source_intent", intent(case), case)
    newcomer = validate_role_payload("newcomer", reader(case), case, case.views[0])
    packet = build_newcomer_packet(case, case.views[0])
    text = json.dumps(packet)
    assert case.evidence[0].text not in text
    for forbidden in ("PLAN_SENTINEL", "CAST_SENTINEL", "LABEL_SENTINEL", "expected_safe_meaning", "question-1", "source_intent", "opening_frame"):
        assert forbidden not in text
    importance = json.dumps(build_source_intent_packet(case))
    assert "PLAN_SENTINEL" not in importance and "visible_view" not in importance and "selected_revision" not in importance
    final = build_source_assessor_packet(case, case.views[0], source_intent, newcomer)
    assert final["source_intent"] and final["newcomer"]
    assert "PLAN_SENTINEL" not in json.dumps(final)
    assert validate_assessor(case, assessor(case))


def test_public_view_context_is_whitelisted_and_reveal_does_not_supply_private_material(case):
    original = case.views[0]
    revealed = original.model_copy(update={
        "key": f"view-{original.context.faction.lower()}-revealed",
        "context": original.context.model_copy(update={"disclosure": "revealed"}),
    })
    changed = case.model_copy(update={"views": (*case.views, revealed),
        "private_metadata": {**case.private_metadata, "hidden_cast": "PRIVATE_CAST_SENTINEL"}})
    concealed_packet = build_newcomer_packet(changed, original)
    revealed_packet = build_newcomer_packet(changed, revealed)
    assert concealed_packet["visible_view"]["public_view_context"] == {
        "faction": original.context.faction, "disclosure": "concealed"}
    assert revealed_packet["visible_view"]["public_view_context"] == {
        "faction": original.context.faction, "disclosure": "revealed"}
    assert concealed_packet["visible_view"]["markdown"] == revealed_packet["visible_view"]["markdown"]
    assert "PRIVATE_CAST_SENTINEL" not in json.dumps(revealed_packet)
    assert "opening_frame" not in revealed_packet and "eligible_originals" not in revealed_packet


def test_source_packets_retain_archived_qualifiers_without_writer_metadata(case):
    qualifiers = {
        "headings": ["Earlier settlement"],
        "context_spans": [{"kind": "qualifier", "text": "Before the flood"}],
        "context_handles": ["context-1"], "content_status": "historical",
        "table": {"header": "Former residents"}, "field_name": "residents",
        "url": "https://example.invalid/settlement", "writer_plan": "PRIVATE_WRITER_PLAN",
    }
    evidence = case.evidence[0].model_copy(update={"qualifiers": qualifiers})
    case = case.model_copy(update={"evidence": (evidence,)})
    packet = build_source_intent_packet(case)
    retained = packet["eligible_originals"][0]["source_qualifiers"]
    assert retained == {key: value for key, value in qualifiers.items() if key != "writer_plan"}
    assert "PRIVATE_WRITER_PLAN" not in json.dumps(packet)
    assert "Before the flood" not in json.dumps(build_newcomer_packet(case, case.views[0]))


def test_packets_supply_only_their_role_criterion_definitions(case):
    newcomer = validate_role_payload("newcomer", reader(case), case, case.views[0])
    source_intent = validate_role_payload("source_intent", intent(case), case)
    reader_packet = build_newcomer_packet(case, case.views[0])
    assert set(reader_packet["criterion_rules"]) == set(READER_DIMENSIONS)
    source_packet = build_source_assessor_packet(case, case.views[0], source_intent, newcomer)
    assert set(source_packet["criterion_rules"]) == set(SOURCE_DIMENSIONS)
    assert "criterion_rules" not in build_source_intent_packet(case)


def test_quote_repair_feedback_identifies_all_distinct_offenders_without_source_answers():
    bad = Warrant(kind="source", ref_id="source-1", quote="First second")
    missing = Warrant(kind="source", ref_id="unknown", quote="A guessed quotation")
    sources = {"source-1": "First {{file|image}} second\n| third"}
    with pytest.raises(ValueError) as rejected:
        _warrants([bad, bad, missing], {}, sources, reader=False)
    details = json.loads(str(rejected.value).split(": ", 1)[1])["invalid_warrants"]
    assert len(details) == 2
    assert {item["reason"] for item in details} == {"unknown_reference", "not_contiguous_original_text"}
    assert details[0]["quote"] == bad.quote and details[1]["ref_id"] == missing.ref_id
    assert sources["source-1"] not in str(rejected.value)
    # Separate contiguous quotations are valid; stripped or joined text is not.
    _warrants([Warrant(kind="source", ref_id="source-1", quote="First"),
               Warrant(kind="source", ref_id="source-1", quote="second\n| third")], {}, sources, reader=False)


def test_forbidden_reader_source_citation_never_echoes_source_content():
    secret = "Source knowledge absent from the selected visible text."
    with pytest.raises(ValueError, match="Newcomer may cite visible text only") as rejected:
        _warrants([Warrant(kind="source", ref_id="source-1", quote=secret)], {}, {"source-1": secret}, reader=True)
    assert secret not in str(rejected.value)


@pytest.mark.parametrize("mutation", ["quote", "field", "source", "empty_pass", "empty_learned"])
def test_reader_rejects_invented_or_unwarranted_evidence(case, mutation):
    payload = reader(case)
    if mutation == "quote":
        payload["learned"][0]["warrants"][0]["quote"] = "Words the page never used."
    elif mutation == "field":
        payload["learned"][0]["warrants"][0]["ref_id"] = "/concealed/identity"
    elif mutation == "source":
        payload["learned"][0]["warrants"] = [original(case)]
    elif mutation == "empty_pass":
        payload["criteria"][0]["warrants"] = []
    else:
        payload["learned"] = []
    with pytest.raises(ValueError):
        validate_role_payload("newcomer", payload, case, case.views[0])


def test_minor_only_reader_block_is_rejected_not_converted_to_pass(case):
    payload = reader(case)
    issue = finding(case, materiality="minor")
    payload["findings"] = [issue]
    criterion = next(item for item in payload["criteria"] if item["criterion"] == "causal_story")
    criterion.update(state="fail", finding_ids=[issue["id"]])
    with pytest.raises(ValueError, match="material reader harm"):
        validate_role_payload("newcomer", payload, case, case.views[0])
    issue["materiality"] = "material"
    assert validate_role_payload("newcomer", payload, case, case.views[0])


def test_host_applicability_and_hidden_inventory_are_not_model_choices(case):
    payload = reader(case)
    payload["criteria"][0]["state"] = "not_applicable"
    with pytest.raises(ValueError, match="applicability"):
        validate_role_payload("newcomer", payload, case, case.views[0])
    view = case.views[0].model_copy(update={"authored_fields": {"/hidden": "SECRET"}})
    case = case.model_copy(update={"views": (view,)})
    with pytest.raises(ValueError, match="exact visible"):
        build_newcomer_packet(case, view)


@pytest.mark.parametrize("missing", ["intent", "reader", "field", "assertion"])
def test_source_assessor_must_account_for_every_unit(case, missing):
    payload = assessor(case)
    if missing == "intent":
        payload["intent_dispositions"] = []
    elif missing == "reader":
        payload["reader_grounding"] = []
    elif missing == "field":
        payload["fields"] = []
    else:
        payload["fields"][0]["assertions"] = []
    with pytest.raises(ValueError):
        validate_assessor(case, payload)


def test_outside_lore_can_be_recorded_without_automatically_blaming_guide(case):
    payload = assessor(case)
    payload["reader_grounding"][0].update(status="outside_text", explanation="The original supports this, but the cited visible sentence does not teach it.")
    result = validate_assessor(case, payload)
    assert result.reader_grounding[0].status == "outside_text"
    assert all(item.state == "pass" for item in result.criteria)
    payload["reader_grounding"][0].update(status="taught", warrants=[original(case)])
    with pytest.raises(ValueError, match="visible teaching"):
        validate_assessor(case, payload)


def test_sparse_truth_can_fail_essential_coverage_without_failing_facts(case):
    payload = assessor(case)
    issue = finding(case, "important_coverage")
    issue.update(target="guide", kind="omission", warrants=[original(case)])
    payload["findings"] = [issue]
    criterion = next(item for item in payload["criteria"] if item["criterion"] == "important_coverage")
    criterion.update(state="fail", finding_ids=[issue["id"]])
    payload["intent_dispositions"][0].update(disposition="missing", finding_ids=[issue["id"]])
    result = validate_assessor(case, payload)
    assert result.criteria[0].state == "pass" and criterion["state"] == "fail"
    criterion.update(state="pass")
    with pytest.raises(ValueError):
        validate_assessor(case, payload)


def test_source_pass_cannot_retain_actionable_minor_timing_defect(case):
    payload = assessor(case)
    issue = finding(case, "local_timing", "minor")
    issue.update(kind="disclosure", warrants=[visible(case), original(case)])
    payload["findings"] = [issue]
    judgment = next(item for item in payload["criteria"] if item["criterion"] == "local_timing")
    judgment["finding_ids"] = [issue["id"]]
    with pytest.raises(ValueError, match="actionable unresolved"):
        validate_assessor(case, payload)
    judgment["state"] = "fail"
    assert validate_assessor(case, payload)


def test_disputed_importance_stays_visible_and_cannot_grant_coverage_pass(case):
    payload = assessor(case)
    payload["intent_dispositions"][0].update(disposition="disputed", explanation="The assessor disputes essentiality; keep this disagreement.")
    with pytest.raises(ValueError, match="unresolved essential"):
        validate_assessor(case, payload)
    payload["criteria"][1].update(state="not_evaluable")
    assert validate_assessor(case, payload).intent_dispositions[0].disposition == "disputed"


def test_source_local_correction_does_not_require_reader_failure(case):
    payload = assessor(case)
    issue = finding(case, "factual_support", "minor")
    issue.update(kind="incorrect_claim", warrants=[visible(case), original(case)])
    payload["findings"] = [issue]
    payload["criteria"][0].update(state="fail", finding_ids=[issue["id"]])
    payload["fields"][0]["status"] = "contradicted"
    payload["fields"][0]["assertions"][0]["status"] = "contradicted"
    assert validate_assessor(case, payload).criteria[0].state == "fail"
    assert all(item["state"] != "fail" for item in reader(case)["criteria"])


def test_no_frame_or_eligible_original_cannot_grant_a_source_pass(case):
    no_frame = case.model_copy(update={"private_metadata": {}})
    with pytest.raises(ValueError, match="checked opening"):
        validate_role_payload("source_intent", intent(no_frame), no_frame)
    no_original = case.model_copy(update={"evidence": ()})
    with pytest.raises(ValueError, match="unknown reference"):
        validate_role_payload("source_intent", intent(case), no_original)


def pair_result(case_a, case_b, preference="tie"):
    warrants = []
    for label, case in (("A", case_a), ("B", case_b)):
        warrant = deepcopy(visible(case))
        warrant["ref_id"] = label + ":" + warrant["ref_id"]
        warrants.append(warrant)
    return {"decisions": [{"criterion": key, "preference": preference, "explanation": "Both texts convey an intelligible account.",
                           "warrants": warrants} for key in ("clarity", "focus", "voice", "apparent_understanding")]}


def test_pair_packets_hide_origins_and_keep_ties_and_order_uncertainty(case):
    cases = {item.case_id: item for item in load_calibration_suite()[0]}
    other = cases["cultural-omission"]
    assert case.family_id == other.family_id and case.page_id == other.page_id
    assert case.evidence == other.evidence and case.private_metadata == other.private_metadata
    packet = build_blind_pair_packet(case.views[0], other.views[0])
    text = json.dumps(packet)
    for forbidden in (case.case_id, other.case_id, "fictional-excerpt-v1", "original-1", "opening_frame", "expected_state", "family_id"):
        assert forbidden not in text
    first = validate_pairwise_payload(pair_result(case, other), case.views[0], other.views[0])
    swapped = validate_pairwise_payload(pair_result(other, case), other.views[0], case.views[0])
    assert set(swapped_pair_consistency(first, swapped).values()) == {"tie"}
    first = validate_pairwise_payload(pair_result(case, other, "A"), case.views[0], other.views[0])
    swapped = validate_pairwise_payload(pair_result(other, case, "A"), other.views[0], case.views[0])
    assert set(swapped_pair_consistency(first, swapped).values()) == {"uncertain"}


def test_calibration_labels_are_separate_balanced_and_missing_grades_stay_denominators():
    cases, labels, hashes = load_calibration_suite()
    summary = score_calibration(labels, [CalibrationObservation(case_id="honest-mystery", criterion="causal_story", machine_state="fail")])
    assert len(cases) == 10 and len(hashes) == 3
    counts = summary["counts"]
    assert counts["expected_defects"] == counts["expected_acceptable"] == 5
    assert counts["distinct_case_families"] == 9
    assert counts["missing_or_invalid"] == 9 and counts["false_blocks"] == 1 and counts["missed_defects"] == 0
    for case in cases:
        text = json.dumps(build_newcomer_packet(case, case.views[0]))
        assert "expected_state" not in text and "rationale" not in text
    assert "outside_text" in ROLE_INSTRUCTIONS["source_assessor"]


def test_calibration_does_not_count_missing_or_unevaluable_as_a_semantic_miss():
    _, labels, _ = load_calibration_suite()
    observation = CalibrationObservation(case_id="missing-condition", criterion="important_coverage", machine_state="not_evaluable")
    summary = score_calibration(labels, [observation])
    assert summary["counts"]["state_disagreements"] == 1
    assert summary["counts"]["missed_defects"] == 0
    with pytest.raises(ValueError, match="one observation"):
        score_calibration(labels, [observation, observation])
