"""Offline regression pair; agent labels are declared before model evaluation."""

from __future__ import annotations

import json
from hashlib import sha256

from pipeline.evaluation.calibration import DEFAULT_SUITE, load_calibration_suite
from pipeline.evaluation.packets import (
    build_newcomer_packet,
    build_source_assessor_packet,
    build_source_intent_packet,
)
from pipeline.evaluation.rubric import (
    NewcomerPayload,
    SourceIntentPayload,
    applicable_criteria,
    visible_fields,
)

SUITE = DEFAULT_SUITE / "public-policy"


def test_policy_suite_loads_as_one_pair_with_identical_evidence_and_opening():
    cases, labels, hashes = load_calibration_suite(SUITE)
    assert len(cases) == 2 and len(labels.labels) == 4 and len(hashes) == 3
    first, second = cases
    assert first.case_id != second.case_id
    assert first.family_id == second.family_id and first.page_id == second.page_id
    assert first.evidence == second.evidence
    assert first.private_metadata["opening_frame"] == second.private_metadata["opening_frame"]
    assert first.views[0].display_sha256 != second.views[0].display_sha256
    assert second.views[0].markdown.startswith(first.views[0].markdown)
    assert labels.author_kind == "agent"


def test_labels_separate_public_meaning_from_game_exposition():
    cases, labels, _ = load_calibration_suite(SUITE)
    expected = {(label.case_id, label.criterion): label for label in labels.labels}
    for case in cases:
        assert expected[case.case_id, "important_coverage"].expected_state == "pass"
    assert expected["brineglass-lore", "in_world_voice"].expected_state == "pass"
    defective = expected["brineglass-game-exposition", "in_world_voice"]
    assert defective.expected_state == "fail" and defective.expected_materiality == "material"
    assert "client version" not in cases[0].views[0].markdown
    assert "client version" in cases[1].views[0].markdown


def test_original_metadata_is_retained_for_both_private_roles_and_labels_stay_out_of_reader():
    cases, labels, _ = load_calibration_suite(SUITE)
    for case in cases:
        view = case.views[0]
        original = case.evidence[0]
        original_text = original.text
        original_hash = sha256(original_text.encode()).hexdigest()
        source_packet = build_source_intent_packet(case)
        assert source_packet["eligible_originals"][0]["text"] == original_text
        for metadata in ("client version 6.3", "four-player dungeon", "level 24"):
            assert metadata in original_text

        # These are packet-assembly fixtures, not simulated native judgments.
        field_id, field_text = next(iter(visible_fields(view).items()))
        text_warrant = {"kind": "visible", "ref_id": field_id, "quote": field_text}
        source_warrant = {"kind": "source", "ref_id": original.id, "quote": original_text}
        intent = SourceIntentPayload.model_validate({
            "evidence_status": "adequate", "explanation": "The fixture supplies a checked opening and original.",
            "questions": [{"id": "public-meaning", "question": "How does the potters' work explain the foundry's present role?",
                           "importance": "essential", "importance_reason": "It explains the in-world purpose and safety.",
                           "expected_safe_meaning": "Maintained clay lining contains ash while the foundry supplies useful heat.",
                           "source_warrants": [source_warrant], "uncertainty": "No further mechanism is asserted."}],
        })
        newcomer = NewcomerPayload.model_validate({
            "criteria": [{"criterion": criterion, "state": "not_applicable" if exemption else "not_evaluable",
                          "explanation": exemption or "Packet-assembly fixture; no semantic assessment performed.",
                          "warrants": [], "finding_ids": []}
                         for criterion, exemption in applicable_criteria(case, "newcomer").items()],
            "learned": [{"id": "learned-role", "meaning": "The foundry supplies safe heat for the potters.",
                         "warrants": [text_warrant]}], "findings": [],
        })
        assessor_packet = build_source_assessor_packet(case, view, intent, newcomer)
        assert assessor_packet["eligible_originals"][0]["text"] == original_text
        assert sha256(case.evidence[0].text.encode()).hexdigest() == original_hash
        reader_packet = build_newcomer_packet(case, view)
        encoded = json.dumps(reader_packet)
        assert not {"source_intent", "opening_frame", "eligible_originals", "labels", "expected_state"} & reader_packet.keys()
        assert "public-meaning" not in encoded and intent.questions[0].expected_safe_meaning not in encoded
        for label in labels.labels:
            assert label.rationale not in encoded


def test_separate_suite_loading_keeps_original_fixture_bytes_unchanged():
    originals = [DEFAULT_SUITE / "fictional-cases.v1.json", DEFAULT_SUITE / "fictional-labels.v1.json"]
    before = {path: path.read_bytes() for path in originals}
    load_calibration_suite(SUITE)
    assert {path: path.read_bytes() for path in originals} == before
    assert len(load_calibration_suite()[0]) == 10
