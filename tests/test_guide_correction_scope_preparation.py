"""Independent checks of the bounded scope-review deferral."""

from dataclasses import replace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_entries import owner_request
from test_guide_entries import basis_for
from test_guide_entry_scope import scope as scope

from pipeline.research.guide_correction_contracts import CorrectionContractProblem
from pipeline.research.guide_correction_entries import (
    _pending_scope_draft,
    prepare_correction_scope_inputs,
)
from pipeline.research.guide_entries import GuideEntries
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest


def preparation(scope, correction):
    values = scope["values"]
    group = values["group"].model_copy(deep=True)
    group.entries[0].kind = "principal"
    draft = StoryDecisionPayload(groups=[group], omissions=values["omissions"], pair_decisions=[], source_gaps=[values["question"]])
    basis = replace(basis_for(values["library"], PageMetadata("zone-town", "zone", "The Town",
        "https://warcraft.wiki.gg/wiki/Town")), boundary=values["boundary"])
    parent = GuideEntries(None, draft, (), {}, tuple(values["quests"]), frozenset(values["offered_evidence_ids"]),
        frozenset(values["library"].documents), {}, (), (), basis.inventory, (values["question"],))
    request = owner_request(correction, parent, page="zone-town", affected=(group.key,), allowed=((group.key, "entries"),))
    return dict(basis=basis, draft=draft, quests=values["quests"], questions=[values["question"]], request=request,
        library=values["library"], offered_evidence_ids=values["offered_evidence_ids"],
        source_phase_packet_sha256=digest({"actual": "owner packet"}), selection_payload={"old": "selection"})


def test_deferral_changes_only_one_principal_kind_without_changing_proof_or_question(scope, correction):
    args = preparation(scope, correction)
    original = args["draft"].model_dump(mode="json")
    prepared = prepare_correction_scope_inputs(**args)
    assert prepared is not None
    deferred = _pending_scope_draft(args["draft"], prepared).model_dump(mode="json")
    deferred["groups"][0]["entries"][0]["kind"] = "principal"
    assert deferred == original == args["draft"].model_dump(mode="json")
    assert prepared.inputs.packet()["owner_bindings"]


def test_two_exact_scope_candidates_stop_before_any_independent_dispatch(scope, correction):
    args = preparation(scope, correction)
    group = args["draft"].groups[0]
    question = args["questions"][0].model_copy(update={"affected_keys": [group.key]})
    args["questions"] = [question]
    args["request"] = args["request"].model_copy(update={"question_revisions": {question.key: digest(question.model_dump(mode="json"))}})
    group.entries.append(group.entries[0].model_copy(update={"route_key": "other-candidate"}, deep=True))
    with pytest.raises(CorrectionContractProblem, match="one_exact_question"):
        prepare_correction_scope_inputs(**args)


@pytest.mark.parametrize("flaw", ["unknown-faction", "stale-question", "no-description-proof"])
def test_ineligible_scope_keeps_ordinary_principal_guards(scope, correction, flaw):
    args = preparation(scope, correction)
    if flaw == "unknown-faction":
        args["draft"].groups[0].entries[0].faction = "unknown"
    elif flaw == "stale-question":
        args["questions"] = [args["questions"][0].model_copy(update={"question": "Different question"})]
    else:
        entry = args["draft"].groups[0].entries[0]
        for row in entry.prerequisite_dispositions:
            row.evidence_ids = []
    assert prepare_correction_scope_inputs(**args) is None
    assert _pending_scope_draft(args["draft"], None) is args["draft"]
