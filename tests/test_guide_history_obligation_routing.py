"""Current section obligations must not force present-status History chapters."""

from copy import deepcopy
from types import SimpleNamespace

from pipeline.research.guide_corrections import _accounts as correction_chapter_account_keys
from pipeline.research.guide_workflow import guide_chapter_account_keys
from pipeline.research.models import Account, SafeMaterial


def account(key, slots, *, essential=True):
    return Account(key=key, purpose="Explain the place", premise="A supported account",
        stakes="Its local significance", scope={"factions": [], "representation_refs": [],
            "qualification": None}, evidence_ids=["original"], constraint_keys=[],
        preferred_slots=slots, essential=essential)


def retained(key, kind):
    return SafeMaterial(key=key, statement="Supported material remains available",
        kind=kind, essential=True, evidence_ids=["original"], reason="Useful local context")


def test_essential_current_and_identity_context_remain_available_without_forcing_chapters():
    basis = SimpleNamespace(brief=SimpleNamespace(accounts=[
        account("origins", ["history"]), account("ongoing-effort", ["present"]),
        account("geography", ["identity", "location"]),
        account("past-and-present", ["history", "present"])]),
        boundary=SimpleNamespace(safe_material_to_retain=[
            retained("opening-condition", "entry_condition"),
            retained("current-participant", "early_role")]))
    before = deepcopy(basis)
    required, allowed = guide_chapter_account_keys(basis)
    assert required == {"origins", "past-and-present"}
    assert allowed == {"origins", "ongoing-effort", "geography", "past-and-present", "opening-condition"}
    assert correction_chapter_account_keys(basis) == (required, allowed)
    # Routing does not discard or reclassify source decisions or obligations.
    assert basis == before


def test_unspecified_essential_account_and_independent_past_cause_cannot_silently_disappear():
    basis = SimpleNamespace(brief=SimpleNamespace(accounts=[
        account("legacy-unplaced", []), account("optional", ["history"], essential=False),
        account("mixed-opening", ["history", "present"])]),
        boundary=SimpleNamespace(safe_material_to_retain=[
            retained("independent-past-cause", "public_history"),
            retained("mixed-opening", "entry_condition")]))
    required, allowed = guide_chapter_account_keys(basis)
    assert required == {"legacy-unplaced", "independent-past-cause", "mixed-opening"}
    assert allowed == {"legacy-unplaced", "optional", "independent-past-cause", "mixed-opening"}
    assert correction_chapter_account_keys(basis) == (required, allowed)
