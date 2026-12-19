"""Error-specific roster repair binds bookkeeping without granting factual approval."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError
from test_research_owned_proposals import arguments, initial, row

from pipeline.research.guide_entries import finalize_roster_floor
from pipeline.research.guide_roster_proposals import (
    ROSTER_ROW_REPAIR_POLICY,
    RosterFloorAdapter,
    RosterFloorPayload,
    RosterFloorProblem,
)
from pipeline.research.models import schema_for_model
from pipeline.research.proposals import ProposalSession
from pipeline.research.runtime import digest


def session():
    return ProposalSession(RosterFloorAdapter(context={"roster_row_repair_policy": ROSTER_ROW_REPAIR_POLICY},
                                            prior_questions=[]), RosterFloorPayload)


def failing(p, classification="participant"):
    value = initial(p, [row("ev-role", "Keeper")])
    value["proposal"]["rows"][0]["classification"] = classification
    value["proposal"]["inspected_evidence_ids"] = ["ev-role"]
    value["proposal"]["source_coverage_evidence_ids"] = ["ev-role"]
    before = deepcopy(p.state)
    payload = p.apply(value, operation_id="floor-1", call_id="call-1")
    library = SimpleNamespace(record=lambda eid: {"document_id": "one", "text": {
        "ev-role": "An ally watches the hall.", "ev-name": "Keeper guards this hall."}[eid]})
    with pytest.raises(RosterFloorProblem) as error:
        finalize_roster_floor(payload, library=library, offered_evidence_ids=["ev-role", "ev-name"], roster_evidence_ids=[])
    feedback = p.feedback(previous_state=before, error=error.value)
    return value, feedback, library


def repair(eid="ev-name", name="Keeper", address="draft-row-0001"):
    return {"proposal": {"kind": "repair_rows", "repairs": [dict(kind="replace_identity", row_address=address,
                                                                 observed_name=name, evidence_ids=[eid])]}}


def history(initial_args, feedback, repair_args):
    return [dict(type="function_call", name="submit_roster_floor", call_id="call-1", arguments=json.dumps(initial_args)),
            dict(type="function_call_output", call_id="call-1", output=json.dumps({"proposal_protocol": feedback})),
            dict(type="function_call", name="submit_roster_floor", call_id="call-2", arguments=json.dumps(repair_args))]


def test_identity_repair_schema_is_narrow_and_preserves_other_owned_fields():
    p = session()
    _, feedback, library = failing(p)
    before = deepcopy(p.state["rows"][0]["row"])
    assert feedback["identity_row_repair"]["row_hashes"] == {"draft-row-0001": digest(before)}
    assert feedback["violations"][0]["identity_source_leads"] == ["ev-name"]
    schema = schema_for_model(p.wire_model_for_current_state())
    Draft202012Validator(schema).validate(repair())
    with pytest.raises(SchemaError):
        Draft202012Validator(schema).validate(arguments(p, {"kind": "correct_floor", "operations": [
            {"kind": "add_row", "row": row()}]}))
    seen = []
    value = p.apply(repair(), operation_id="floor-2", call_id="call-2", reference_validator=lambda command: seen.append(
        command.model_dump(mode="json")))
    assert seen == [repair()]
    expected = {**before, "evidence_ids": ["ev-name"]}
    assert value.rows[0].model_dump(mode="json") == expected
    assert len(value.rows) == 1 and not value.questions
    rows, gaps = finalize_roster_floor(value, library=library, offered_evidence_ids=["ev-role", "ev-name"], roster_evidence_ids=[])
    assert len(rows) == 1 and not gaps
    command = p.audit()["commands"][-1]
    assert command["arguments"] == repair()
    assert command["host_binding"]["schema_version"] == "roster_row_repair_binding.v1"


@pytest.mark.parametrize("defect", ["wrong-target", "duplicate", "required-remove", "unread", "still-wrong"])
def test_repair_never_approves_or_expands_scope(defect):
    p = session()
    _, _, library = failing(p, classification="boss" if defect == "required-remove" else "participant")
    value = repair()
    if defect == "wrong-target":
        value["proposal"]["repairs"][0]["row_address"] = "draft-row-9999"
    elif defect == "duplicate":
        value["proposal"]["repairs"] *= 2
    elif defect == "required-remove":
        value["proposal"]["repairs"] = [dict(kind="remove_optional", row_address="draft-row-0001", reason="Not relevant.")]
    elif defect == "unread":
        value = repair(eid="ev-unread")
    else:
        value = repair(name="Invented")
    before = p.audit()
    if defect in {"wrong-target", "duplicate", "required-remove", "unread"}:
        def references(command):
            if "ev-unread" in json.dumps(command.model_dump(mode="json")):
                raise ValueError("Unread original")
        with pytest.raises(ValueError):
            p.apply(value, operation_id="floor-2", call_id="call-2", reference_validator=references)
        assert p.audit() == before
    else:
        payload = p.apply(value, operation_id="floor-2", call_id="call-2")
        with pytest.raises(RosterFloorProblem):
            finalize_roster_floor(payload, library=library, offered_evidence_ids=["ev-role", "ev-name"], roster_evidence_ids=[])


def test_effective_payload_replays_from_exact_native_feedback_not_fake_native_arguments():
    p = session()
    first, feedback, _ = failing(p)
    payload = p.apply(repair(), operation_id="floor-2", call_id="call-2")
    audit = p.audit()
    session().verify_completed(audit, history(first, feedback, repair()), terminal="submit_roster_floor",
                               payload=payload.model_dump(mode="json"))
    for defect in ("row-hash", "binding", "missing-feedback"):
        h, a = history(first, feedback, repair()), deepcopy(audit)
        if defect == "row-hash":
            f = deepcopy(feedback)
            f["identity_row_repair"]["row_hashes"]["draft-row-0001"] = "0" * 64
            h[1]["output"] = json.dumps({"proposal_protocol": f})
        elif defect == "binding":
            a["commands"][-1]["host_binding"]["effective_arguments_sha256"] = "0" * 64
        else:
            h.pop(1)
        with pytest.raises(ValueError):
            session().verify_completed(a, h, terminal="submit_roster_floor", payload=payload.model_dump(mode="json"))


def test_nonidentity_feedback_clears_gate_and_legacy_policy_keeps_old_grammar():
    p = session()
    failing(p)
    p.feedback(previous_state=deepcopy(p.state), error=ValueError("Unrelated coverage question"))
    assert p.wire_model_for_current_state().__name__ == "CorrectionRosterFloorSubmission"
    old = ProposalSession(RosterFloorAdapter(context={}, prior_questions=[]), RosterFloorPayload)
    value = initial(old)
    previous = deepcopy(old.state)
    old.apply(value, operation_id="old-1", call_id="old-1")
    old.feedback(previous_state=previous, error=RosterFloorProblem([
        dict(code="identity_name_missing", row_indices=[0], observed_name="Keeper", field="evidence_ids")], []))
    assert old.wire_model_for_current_state().__name__ == "CorrectionRosterFloorSubmission"
    assert "host_binding" not in old.audit()["commands"][0]


def test_replay_does_not_resurrect_identity_gate_after_later_nonidentity_feedback():
    p = session()
    first, identity_feedback, _ = failing(p)
    second = repair()
    p.apply(second, operation_id="floor-2", call_id="call-2")
    other_feedback = p.feedback(previous_state=deepcopy(p.state), error=ValueError("Coverage needs correction"))
    third = arguments(p, {"kind": "correct_floor", "operations": [
        {"kind": "replace_coverage", "evidence_ids": ["ev-name"]}]})
    payload = p.apply(third, operation_id="floor-3", call_id="call-3")
    h = history(first, identity_feedback, second) + [
        dict(type="function_call_output", call_id="call-2", output=json.dumps({"proposal_protocol": other_feedback})),
        dict(type="function_call", name="submit_roster_floor", call_id="call-3", arguments=json.dumps(third))]
    session().verify_completed(p.audit(), h, terminal="submit_roster_floor", payload=payload.model_dump(mode="json"))
