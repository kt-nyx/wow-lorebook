"""Permanent editorial policy reaches real phases without an experiment packet.

Native transport is captured, not called. These checks establish prompt wiring
and unchanged factual/structural scope, not the literary quality of a response.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_authoring import plain_page, plan_for, sources
from test_guide_review import ReviewRun, fixture

from pipeline.research.guide_authoring import plan_phase, write_phase
from pipeline.research.guide_editorial_policy import (
    CHAPTER_TITLE_POLICY,
    EDITORIAL_POLICY,
    EDITORIAL_REVIEW_CALIBRATION,
    HISTORY_SECTION_POLICY,
    IN_WORLD_VOICE_POLICY,
    RESEARCH_EDITORIAL_POLICY,
)
from pipeline.research.guide_history_experiment import (
    EXPERIMENTAL_HISTORY_VOICE,
    history_experiment_guidance,
)
from pipeline.research.guide_research import (
    BOUNDARY_INSTRUCTION,
    RECONCILE_INSTRUCTION,
    RESEARCH_INSTRUCTION,
)
from pipeline.research.guide_review import review_guide


@pytest.mark.parametrize("kind", ["zone", "instance"])
def test_default_planner_and_writer_receive_permanent_policy_without_experiment(tmp_path, kind):
    library, units = sources(tmp_path)
    page = plain_page(kind)
    selected, prepared, proposal = plan_for(page, library, units)
    calls, saved = [], {}
    packet = {"source_records": deepcopy(units), "required_chapter_account_keys": [
        key for chapter in proposal.chapters for key in chapter.account_keys]}
    before = deepcopy(packet)

    def phase(*args, **options):
        calls.append((args, options))
        return "captured"

    run = SimpleNamespace(library=library, phase=phase, save=lambda key, value: saved.update({key: value}))
    plan_phase(run, selection=selected, depiction_key="opening", packet=packet, max_turns=3)
    write_phase(run, selection=selected, prepared_plan=prepared, packet=packet, max_turns=2)
    assert len(calls) == 2
    for args, _ in calls:
        instruction, delivered = args[4], args[5]
        assert instruction.count(EDITORIAL_POLICY) == 1
        assert IN_WORLD_VOICE_POLICY in instruction
        assert CHAPTER_TITLE_POLICY in instruction
        assert HISTORY_SECTION_POLICY in instruction
        assert "history_experiment" not in delivered
        assert delivered["source_records"] == before["source_records"]
        assert delivered["guide_selection"] == selected.model_dump(mode="json")
    assert calls[0][1]["source_tools"] is True
    assert calls[1][1]["source_tools"] is False
    assert calls[1][0][5]["prepared_plan"] == prepared.model_dump(mode="json")
    assert packet == before


def test_independent_research_boundary_and_reconciliation_share_section_purposes():
    # POLICY was historically authoring-only: changing it alone leaves these
    # three independent source interpretations on the older product contract.
    for instruction in (RESEARCH_INSTRUCTION, BOUNDARY_INSTRUCTION, RECONCILE_INSTRUCTION):
        assert instruction.count(RESEARCH_EDITORIAL_POLICY) == 1
        assert HISTORY_SECTION_POLICY in instruction


def test_source_and_all_six_source_free_readers_receive_same_product_contract(tmp_path):
    draft, selected, prepared, basis, eid = fixture(tmp_path)
    run = ReviewRun(eid)
    result = review_guide(run, prepared_draft=draft, selection=selected, prepared_plan=prepared, basis=basis)
    assert result.passed and len(run.instructions) == 7
    assert len(result.reader_reviews) == 6
    for instruction in run.instructions:
        assert instruction.count(EDITORIAL_POLICY) == 1
        assert EDITORIAL_REVIEW_CALIBRATION in instruction
    assert run.calls[0][3]["source_tools"] is True
    for _, _, packet, options in run.calls[1:]:
        assert options["source_tools"] is False
        assert "source_records" not in packet and "prepared_plan" not in packet
    assert result.page_sha256 == draft.page_sha256


def test_legacy_experiment_adapter_keeps_current_length_scope_and_approved_voice():
    page = plain_page()
    guidance = history_experiment_guidance(page)
    assert guidance["length_reference"] == "supplied_current_manuscript_history_body"
    assert "no authority to change other sections" in guidance["instruction"]
    assert guidance["target_ratio"] == 1.0
    assert guidance["factual_authority"] is False
    assert guidance["temporary_experiment"] is True  # legacy diagnostic label, not the default voice switch
    assert guidance["voice_instruction"] == EXPERIMENTAL_HISTORY_VOICE == IN_WORLD_VOICE_POLICY
