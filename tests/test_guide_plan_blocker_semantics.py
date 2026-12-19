"""Private research notes must not masquerade as nonblocking plan gaps."""

from copy import deepcopy
from types import SimpleNamespace

from pipeline.research.guide_authoring import (
    PLAN_INSTRUCTION,
    PlanProposal,
    finalize_author_draft,
    finalize_guide_plan,
    plan_phase,
)
from tests.test_guide_authoring import draft_for, plain_page, plan_for, sources


def test_even_a_self_described_nonblocking_plan_question_still_blocks(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    selection, _, proposal = plan_for(page, library, units)
    issue = "Private, nonblocking: an unused identifier remains uncertain."
    proposal.unresolved_questions = [issue]
    accounts = [f"account-{index}" for index in range(len(page.history_sections))]
    prepared_plan = finalize_guide_plan(
        proposal,
        selection=selection,
        depiction_key="opening",
        library=library,
        offered_evidence_ids=set(library._records),
        required_account_keys=accounts,
        allowed_account_keys=accounts,
    )
    assert prepared_plan.gaps == [issue]
    assert prepared_plan.plan.unresolved_questions == [issue]
    prepared = finalize_author_draft(
        draft_for(page, units[0]["evidence_id"]),
        prepared_plan=prepared_plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[],
    )
    assert not prepared.structurally_complete
    assert issue in prepared.gaps


def test_native_planner_receives_blocker_only_semantics_without_losing_private_research(tmp_path):
    library, units = sources(tmp_path)
    selection, _, _ = plan_for(plain_page(), library, units)
    packet = {
        "source_records": units,
        "research_questions": [{"text": "Unused precision", "blocking": False}],
        "publication_scope": {"excluded_assertions": ["Uncertain exact identifier"]},
    }
    original = deepcopy(packet)
    calls = []
    run = SimpleNamespace(
        library=library,
        save=lambda *args: None,
        phase=lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    plan_phase(run, selection=selection, depiction_key="opening", packet=packet, max_turns=2)
    args, _ = calls[0]
    assert args[3] is PlanProposal
    assert PLAN_INSTRUCTION in args[4]
    assert "Every item makes the plan incomplete" in args[4]
    assert "Keep nonblocking research questions" in args[4]
    description = args[3].model_json_schema()["properties"]["unresolved_questions"]["description"]
    assert "Every item makes the plan incomplete" in description
    assert "qualified source owner" in description
    assert args[5]["research_questions"] == original["research_questions"]
    assert args[5]["publication_scope"] == original["publication_scope"]
    assert packet == original
