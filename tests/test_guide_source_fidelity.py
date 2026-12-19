"""The stages that derive story facts receive the same interpretation rules."""

import pytest

from pipeline.research.guide_authoring import PLAN_INSTRUCTION
from pipeline.research.guide_entries import CAST_INSTRUCTION
from pipeline.research.guide_research import (
    BOUNDARY_INSTRUCTION,
    RECONCILE_INSTRUCTION,
    RESEARCH_INSTRUCTION,
)
from pipeline.research.guide_source_fidelity import SOURCE_FIDELITY_POLICY


@pytest.mark.parametrize("instruction", [
    RESEARCH_INSTRUCTION, BOUNDARY_INSTRUCTION, RECONCILE_INSTRUCTION,
    CAST_INSTRUCTION, PLAN_INSTRUCTION,
])
def test_each_interpretation_stage_receives_complete_shared_guidance(instruction):
    assert instruction.count(SOURCE_FIDELITY_POLICY) == 1


def test_rules_preserve_qualifications_and_causal_meaning_without_prescribing_story_content():
    assert "previously accepted paraphrase is a proposal" in SOURCE_FIDELITY_POLICY
    assert "preserve the qualification with its claim" in SOURCE_FIDELITY_POLICY
    assert "motives attached to the action and time" in SOURCE_FIDELITY_POLICY
    assert "sequence of events alone does not establish cause" in SOURCE_FIDELITY_POLICY
    assert "extent and location of prior actions" in SOURCE_FIDELITY_POLICY
    assert "retain an explicit material" in SOURCE_FIDELITY_POLICY
