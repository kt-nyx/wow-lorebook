"""A valid owner bundle cannot authorize unrelated authoring arguments."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_entries import basis_for, entries_for
from test_guide_inventory import source

from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import SelectionProposal, finalize_selection
from pipeline.research.guide_models import GuideResearchPayload
from pipeline.research.guide_owner_inputs import _verified_owner_inputs
from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions, compose_guide
from pipeline.research.models import Question
from pipeline.research.projection import PageMetadata


def qualified_arguments(tmp_path):
    library, _ = source(tmp_path)
    basis = basis_for(library, PageMetadata("zone-valley", "zone", "Observed Valley",
        "https://warcraft.wiki.gg/wiki/Observed_Valley"))
    ids = sorted(basis.offered_evidence_ids)
    old = Question(key="opening-route", question="Where does the initial route begin?",
        affected_keys=["local-story"], material=True, status="open", evidence_ids=ids[:1],
        next_discriminating_source_or_null="Original opening account", resolution_or_null=None)
    raw = basis.research.model_dump(mode="json")
    raw["brief"]["open_questions"] = [old.model_dump(mode="json")]
    raw["question_routes"] = [{"question_key": old.key, "phase": "entries"}]
    research = GuideResearchPayload.model_validate(raw)
    basis = replace(basis, research=research, brief=research.brief)
    entries = replace(entries_for(basis), source_questions=(old,))
    current = old.model_copy(update={"status": "resolved", "evidence_ids": ids[:2],
        "resolution_or_null": "The supplied original opening account establishes the route."})
    proposal = SelectionProposal(landmarks=[], characters=[], questions=[current], coverage=[
        {"section": section, "complete": True, "evidence_ids": ids[:1], "reason": "The current subjects are covered."}
        for section in ("landmarks", "story_invitations")])
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=library)
    # Unit-only producer context. Native authentication is covered by the saved
    # owner-input qualification; source bytes and the seal are real here.
    records = packet_original_records(basis.source_packet)
    cap = _verified_owner_inputs(basis=basis, entries=entries, selection_proposal=proposal, selection=selection,
        library=library, records=records, by_owner={"basis": set(records), "entries": set(records),
            "selection": set(records)})
    authored = authoring_basis_with_entry_dispositions(basis, proposal.questions, library=library,
        offered_evidence_ids=set(records), entries=entries, selection=selection)
    extras = {"candidate_inventory": basis.inventory.model_dump(mode="json"),
        "selection_proposal": proposal.model_dump(mode="json"), "child_type_evidence_ids": [],
        "independent_cast": None, "story_decisions": None, "qualified_story_cards": [], "map_resolutions": {}}
    return library, basis, authored, selection, cap, extras


@pytest.mark.parametrize("change", [None, "selection", "brief", "context", "child_source"])
def test_authoring_binds_consumer_arguments_but_accepts_lawful_question_disposition(tmp_path, monkeypatch, change):
    library, retained_basis, basis, selection, cap, extras = qualified_arguments(tmp_path)
    assert basis.brief != retained_basis.brief  # The lawful derived brief must pass.
    calls = []

    class PlanningReached(Exception):
        pass

    def planner(_run, **options):
        calls.append(options)
        assert options["packet"]["brief"] == basis.brief.model_dump(mode="json")
        assert set(cap.selection_proposal.questions[0].evidence_ids) <= packet_original_records(options["packet"]).keys()
        raise PlanningReached

    monkeypatch.setattr("pipeline.research.guide_workflow.plan_phase", planner)
    if change == "selection":
        selection = selection.model_copy(update={"name": "A different public guide"})
    elif change == "brief":
        changed = basis.brief.model_copy(deep=True)
        changed.open_questions[0].resolution_or_null = "An unrelated unqualified resolution."
        basis = replace(basis, brief=changed)
    elif change == "context":
        extras = deepcopy(extras)
        extras["map_resolutions"] = {"unqualified-route": {"status": "resolved"}}
    elif change == "child_source":
        extras = {**extras, "child_type_evidence_ids": ["metadata-only-child-type"]}
    run = SimpleNamespace(library=library, manifest={},
        config=SimpleNamespace(editorial_input_target=40000, targeted_research_turns=12))
    expected = PlanningReached if change is None else ValueError
    with pytest.raises(expected):
        compose_guide(run, basis, selection, depiction_key="standing", extra_packet=extras, owner_inputs=cap)
    assert bool(calls) is (change is None)


@pytest.mark.parametrize("change", [None, "scope_text", "dropped_scope"])
def test_authoring_consumer_preserves_nonempty_qualified_guide_scope(tmp_path, change):
    from test_guide_question_scope import research, scoped_boundary

    from pipeline.research.guide_owner_inputs import owner_state
    from pipeline.research.guide_workflow import validate_authoring_owner_inputs

    library, basis, _, selection, old_owner, extras = qualified_arguments(tmp_path)
    eid = next(iter(old_owner.source_records))
    payload = research(eid)
    checked = scoped_boundary(payload, eid)
    qualified = replace(basis, research=payload, brief=payload.brief, boundary=checked)
    # The source judgment is the same explicit prequalified unit seam as the
    # owner factory fixtures. This checks consumer identity, not entailment.
    owner = _verified_owner_inputs(basis=qualified, entries=old_owner.entries, library=library,
        records=old_owner.source_records, by_owner=old_owner.by_owner,
        selection_proposal=old_owner.selection_proposal, selection=selection)
    authored = authoring_basis_with_entry_dispositions(qualified, owner.selection_proposal.questions,
        library=library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=selection)
    current = replace(authored, boundary=authored.boundary.model_copy(deep=True))
    if change == "scope_text":
        current.boundary.question_scope_decisions[0].excluded_precision = "Different unqualified precision"
    elif change == "dropped_scope":
        current.boundary.question_scope_decisions = []
    assert owner_state(authored) == owner_state(current)  # Old archive hash domain cannot see this field.
    if change is None:
        assert validate_authoring_owner_inputs(owner, current, selection, library=library, extra_packet=extras)
    else:
        with pytest.raises(ValueError, match="qualified entry dispositions"):
            validate_authoring_owner_inputs(owner, current, selection, library=library, extra_packet=extras)
