"""Owned changes retain protected state and still face complete phase checks."""

from __future__ import annotations

import json
from copy import deepcopy

import httpx
import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError
from test_research_stage import _client, _sources

from pipeline.research.guide_entries import finalize_roster_floor
from pipeline.research.guide_roster_proposals import (
    RosterFloorAdapter,
    RosterFloorPayload,
    RosterFloorProblem,
)
from pipeline.research.models import Question, schema_for_model
from pipeline.research.proposals import ProposalSession
from pipeline.research.runtime import ResearchRuntimeError, digest
from pipeline.research.stage import ResearchConfiguration, _prepare


def row(eid="ev-identity", name="Keeper"):
    return dict(observed_name=name, classification="participant", evidence_ids=[eid],
                classification_evidence_ids=[eid], reason="An observed present participant.", rank_only_coverage=None)


def question(eid="ev-identity", key="original"):
    return Question(key=key, question="What is the current role?", affected_keys=["zone-grove"],
                    material=True, next_discriminating_source_or_null="Read the current role account.",
                    status="open", evidence_ids=[eid], resolution_or_null=None)


def session(prior=None):
    return ProposalSession(RosterFloorAdapter(context={"subject": "zone-grove"}, prior_questions=prior or []),
                           RosterFloorPayload)


def arguments(proposals, proposal):
    feedback = proposals.feedback()
    return {"decision_context_sha256": feedback["decision_context_sha256"],
            "base_revision_sha256": feedback["base_revision_sha256"], "proposal": proposal}


def initial(proposals, rows=None):
    return arguments(proposals, dict(kind="initial_floor", rows=rows or [row()],
        inspected_evidence_ids=["ev-identity"], source_coverage_evidence_ids=["ev-identity"], new_questions=[]))


def replace_row(proposals, new_row, address=None):
    directory = proposals.feedback()["row_directory"][0]
    return dict(kind="replace_row", row_address=address or directory["row_address"],
                expected_row_sha256=directory["row_sha256"], row=new_row)


def apply(proposals, value, n=1):
    return proposals.apply(value, operation_id=f"phase-{n}", call_id=f"call-{n}")


def test_owned_floor_retains_questions_and_independent_draft_address():
    original = question()
    proposals = session([original])
    payload = apply(proposals, initial(proposals))
    assert payload.questions == [original]
    original_digest = digest(original.model_dump(mode="json"))
    directory = proposals.feedback()["row_directory"][0]
    old_row = deepcopy(payload.rows[0].model_dump(mode="json"))
    changed = row("ev-new-document")
    payload = apply(proposals, arguments(proposals, dict(kind="correct_floor", operations=[replace_row(proposals, changed)])), 2)
    assert proposals.feedback()["row_directory"][0]["row_address"] == directory["row_address"]
    assert proposals.feedback()["row_directory"][0]["row_sha256"] != directory["row_sha256"]
    assert digest(payload.questions[0].model_dump(mode="json")) == original_digest
    assert old_row["evidence_ids"] == ["ev-identity"]


@pytest.mark.parametrize("defect", ["context", "revision", "row-revision", "unknown-row", "duplicate", "prior-question", "second-initial"])
def test_invalid_commands_are_atomic(defect):
    proposals = session([question()])
    apply(proposals, initial(proposals))
    before = proposals.audit()
    command = replace_row(proposals, row("ev-corrected"))
    operations = [command]
    value = arguments(proposals, dict(kind="correct_floor", operations=operations))
    if defect == "context":
        value["decision_context_sha256"] = "0" * 64
    elif defect == "revision":
        value["base_revision_sha256"] = "0" * 64
    elif defect == "row-revision":
        command["expected_row_sha256"] = "0" * 64
    elif defect == "unknown-row":
        command["row_address"] = "invented"
    elif defect == "duplicate":
        operations.append(deepcopy(command))
    elif defect == "prior-question":
        operations.append(dict(kind="add_question", question=question().model_dump(mode="json")))
    else:
        value = initial(proposals)
    with pytest.raises(ValueError):
        apply(proposals, value, 2)
    assert proposals.audit() == before


def test_new_question_collision_and_schema_failure_preserve_initial_draft():
    proposals = session([question()])
    value = initial(proposals)
    value["proposal"]["new_questions"] = [question().model_dump(mode="json")]
    before = proposals.audit()
    with pytest.raises(ValueError, match="protected prior key"):
        apply(proposals, value)
    assert proposals.audit() == before
    value["proposal"]["new_questions"] = []
    value["proposal"]["rows"][0]["evidence_ids"] = []
    with pytest.raises(ValueError):
        apply(proposals, value)
    assert proposals.audit() == before


def test_complete_floor_guards_remain_after_assembly():
    from types import SimpleNamespace

    proposals = session()
    payload = apply(proposals, initial(proposals, [row(name="Missing Name")]))
    library = SimpleNamespace(record=lambda eid: {"document_id": "one", "text": "Keeper is present."})
    with pytest.raises(ValueError, match="observed_name='Missing Name'.*field=evidence_ids"):
        finalize_roster_floor(payload, library=library, offered_evidence_ids=["ev-identity"], roster_evidence_ids=["ev-identity"])
    changed = arguments(proposals, dict(kind="correct_floor", operations=[replace_row(proposals, row())]))
    payload = apply(proposals, changed, 2)
    rows, gaps = finalize_roster_floor(payload, library=library, offered_evidence_ids=["ev-identity"], roster_evidence_ids=["ev-identity"])
    assert len(rows) == 1 and not gaps
    with pytest.raises(ValueError, match="skipped inspected structural"):
        finalize_roster_floor(payload, library=library, offered_evidence_ids=["ev-identity", "ev-missing"],
                              roster_evidence_ids=["ev-identity", "ev-missing"])


@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize("defect", ["identity", "undelivered"])
def test_real_phase_small_correction_restart_and_full_saved_artifact(tmp_path, interrupt, defect):
    requests = []
    eid = None

    def provider(request):
        body = json.loads(request.content)
        requests.append(deepcopy(body))
        packet = json.loads(body["input"][0]["content"])
        protocol = packet["proposal_protocol"] if len(body["input"]) == 1 else json.loads(body["input"][-1]["output"])["proposal_protocol"]
        if len(body["input"]) == 1:
            proposal = dict(kind="initial_floor", rows=[row(eid if defect == "identity" else "ev-undelivered", "Wrong name")],
                inspected_evidence_ids=[eid], source_coverage_evidence_ids=[eid], new_questions=[])
        else:
            assert ("Wrong name" if defect == "identity" else "Unknown evidence IDs") in body["input"][-1]["output"]
            directory = protocol["row_directory"][0]
            if defect == "identity":
                assert directory["row"] == row(eid, "Wrong name")
            proposal = dict(kind="correct_floor", operations=[dict(kind="replace_row",
                row_address=directory["row_address"], expected_row_sha256=directory["row_sha256"], row=row(eid, "The Grove"))])
        value = {k: protocol[k] for k in ("decision_context_sha256", "base_revision_sha256")}
        value["proposal"] = proposal
        return httpx.Response(200, json={"id": f"turn-{len(requests)}", "status": "completed", "output": [{
            "type": "function_call", "name": "submit_roster_floor", "arguments": json.dumps(value), "call_id": f"call-{len(requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    run = _prepare(source, tmp_path / "run", client, ledger, "owned-phase", ResearchConfiguration(), False)
    eid = run.library.orientation("zone-grove", max_chars=6000)["units"][0]["evidence_id"]
    original = question(eid)
    adapter = RosterFloorAdapter(context={"page": "zone-grove"}, prior_questions=[original])
    packet = {"subject": {"id": "zone-grove"}, "source_records": [{k: v for k, v in run.library.record(eid).items() if k != "pointer"}],
              "prior_source_questions": [original.model_dump(mode="json")]}

    def validate(value, offered):
        finalize_roster_floor(value, library=run.library, offered_evidence_ids=offered, roster_evidence_ids=[eid])

    real_turn = client.perform_model_turn
    attempt_counter = 0

    def perform(body, **kwargs):
        nonlocal attempt_counter
        attempt_counter += 1
        if interrupt and attempt_counter == 2:
            raise RuntimeError("simulated interruption before reservation")
        return real_turn(body, **kwargs)

    client.perform_model_turn = perform

    def phase():
        return run.phase("zone-grove", "floor", "zone-grove-research", RosterFloorPayload, "Inspect this original.",
            packet, terminal="submit_roster_floor", max_turns=3, source_tools=False,
            semantic_validator=validate, proposal_adapter=adapter)

    try:
        if interrupt:
            with pytest.raises(RuntimeError, match="before reservation"):
                phase()
        result = phase()
        assert len(requests) == 2  # Restart reuses the exact first recorded response.
        assert result.payload.questions == [original]
        assert result.payload.rows[0].observed_name == "The Grove"
        assert len(result.payload.rows) == 1  # A replacement never appends a second actor.
        saved = json.loads((run.directory / result.artifact_path).read_text())
        assert len(saved["proposal_audit"]["commands"]) == 2
        assert saved["payload"] == result.payload.model_dump(mode="json")
        assert phase().payload == result.payload and len(requests) == 2
        assert run.state.data["counters"]["zone-grove-research"] == 2
        assert len(requests[1]["input"]) == 3 and requests[1]["input"][1] == saved["history"][1]
        # A changed context cannot consume a completed artifact as its own.
        changed = RosterFloorAdapter(context={"page": "different"}, prior_questions=[original])
        with pytest.raises(ResearchRuntimeError, match="Completed phase input changed"):
            run.phase("zone-grove", "floor", "zone-grove-research", RosterFloorPayload, "Inspect this original.",
                packet, terminal="submit_roster_floor", max_turns=3, source_tools=False, proposal_adapter=changed)
    finally:
        run.sources.close()


@pytest.mark.parametrize("repair_on_last_attempt", [False, True])
def test_roster_invalid_terminal_bound_stops_additive_repairs_but_allows_final_fix(tmp_path, repair_on_last_attempt):
    requests = []
    eid = None

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        protocol = (packet["proposal_protocol"] if len(requests) == 1 else
                    json.loads(body["input"][-1]["output"])["proposal_protocol"])
        if len(requests) == 1:
            proposal = dict(kind="initial_floor", rows=[row(eid, "Wrong name")],
                inspected_evidence_ids=[eid], source_coverage_evidence_ids=[eid], new_questions=[])
        elif repair_on_last_attempt and len(requests) == 4:
            # Retain the first correct addition; remove the bad original and repeated copy.
            directory = {r["row_address"]: r for r in protocol["row_directory"]}
            proposal = dict(kind="correct_floor", operations=[dict(kind="remove_row", row_address=address,
                expected_row_sha256=directory[address]["row_sha256"])
                for address in ["draft-row-0001", "draft-row-0003"]])
        else:
            proposal = dict(kind="correct_floor", operations=[dict(kind="add_row", row=row(eid, "The Grove"))])
        value = {k: protocol[k] for k in ("decision_context_sha256", "base_revision_sha256")}
        value["proposal"] = proposal
        return httpx.Response(200, json={"id": f"turn-{len(requests)}", "status": "completed", "output": [{
            "type": "function_call", "name": "submit_roster_floor", "arguments": json.dumps(value),
            "call_id": f"call-{len(requests)}"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    run = _prepare(source, tmp_path / "run", client, ledger, "bounded-roster", ResearchConfiguration(), False)
    eid = run.library.orientation("zone-grove", max_chars=6000)["units"][0]["evidence_id"]
    packet = {"subject": {"id": "zone-grove"},
              "source_records": [{k: v for k, v in run.library.record(eid).items() if k != "pointer"}]}

    def phase():
        return run.phase("zone-grove", "floor", "zone-grove-research", RosterFloorPayload, "Inspect this original.",
            packet, terminal="submit_roster_floor", max_turns=8, source_tools=False, terminal_invalid_limit=4,
            semantic_validator=lambda value, offered: finalize_roster_floor(value, library=run.library,
                offered_evidence_ids=offered, roster_evidence_ids=[eid]),
            proposal_adapter=RosterFloorAdapter(context={"page": "zone-grove"}, prior_questions=[]))

    try:
        if repair_on_last_attempt:
            result = phase()
            assert [r.observed_name for r in result.payload.rows] == ["The Grove"]
        else:
            with pytest.raises(ResearchRuntimeError, match="bounded terminal correction exhausted"):
                phase()
            failed = json.loads((run.directory / "editorial/zone-grove/floor-failed.json").read_text())
            assert failed["stop_kind"] == "invalid_terminals"
            assert len(failed["proposal_audit"]["state"]["rows"]) == 4
            assert failed["proposal_audit"]["state"]["rows"][0]["row"]["observed_name"] == "Wrong name"
        assert len(requests) == run.state.data["counters"]["zone-grove-research"] == 4
    finally:
        run.sources.close()


def test_completed_audit_binds_actual_wire_arguments():
    proposals = session()
    value = initial(proposals)
    payload = apply(proposals, value)
    history = [{"type": "function_call", "name": "submit_roster_floor", "call_id": "call-1", "arguments": json.dumps(value)}]
    restored = session()
    restored.verify_completed(proposals.audit(), history, terminal="submit_roster_floor", payload=payload.model_dump(mode="json"))
    history[0]["arguments"] = "{}"
    with pytest.raises(ValueError, match="recorded model call"):
        session().verify_completed(proposals.audit(), history, terminal="submit_roster_floor", payload=payload.model_dump(mode="json"))


def test_public_wire_schema_only_allows_the_current_floor_state():
    proposals = session()
    wrong = arguments(proposals, dict(kind="correct_floor", operations=[dict(kind="add_row", row=row())]))
    initial_schema = schema_for_model(proposals.wire_model_for_current_state())
    with pytest.raises(SchemaError):
        Draft202012Validator(initial_schema).validate(wrong)
    assert "CorrectFloor" not in initial_schema.get("$defs", {})
    apply(proposals, initial(proposals))
    correction_schema = schema_for_model(proposals.wire_model_for_current_state())
    with pytest.raises(SchemaError):
        Draft202012Validator(correction_schema).validate(initial(proposals))
    assert "InitialFloor" not in correction_schema.get("$defs", {})


def test_feedback_keeps_identity_and_duplicate_failures_and_only_repeats_needed_records():
    from types import SimpleNamespace

    proposals = session()
    before = deepcopy(proposals.state)
    payload = apply(proposals, initial(proposals, [row(name="Missing"), row(), row(), row(name="Other")]))
    library = SimpleNamespace(record=lambda eid: {"document_id": eid, "text": "Keeper Other" if eid == "ev-identity" else "Missing"})

    def error(value):
        with pytest.raises(RosterFloorProblem) as caught:
            finalize_roster_floor(value, library=library, offered_evidence_ids=["ev-identity", "ev-missing"],
                                  roster_evidence_ids=["ev-identity"])
        return caught.value

    initial_error = error(payload)
    first = proposals.feedback(previous_state=before, error=initial_error)
    assert first["draft_status"] == "stored_not_approved" and first["initialized"]
    assert first["catalogue_scope"] == "full_once" and len(first["row_directory"]) == 4
    assert {v["code"] for v in first["violations"]} == {"identity_name_missing", "duplicate_source_actor"}
    assert first["violations"][1]["row_addresses"] == ["draft-row-0002", "draft-row-0003"]
    assert first["row_directory"][0]["row"] == row(name="Missing")
    assert "row" not in first["row_directory"][3]  # Unaffected rows need no repeated payload.
    assert "REPLACE_ROW" in first["instruction"] and "leaves the rejected original" in first["instruction"]
    before = deepcopy(proposals.state)
    payload = apply(proposals, arguments(proposals, dict(kind="correct_floor", operations=[dict(
        kind="add_question", question=question(key="new-source-issue").model_dump(mode="json"))])), 2)
    later = proposals.feedback(previous_state=before, error=error(payload))
    assert later["catalogue_scope"] == "changed_and_failing_only"
    assert {r["row_address"] for r in later["row_directory"]} == {"draft-row-0001", "draft-row-0002", "draft-row-0003"}
    assert len(later["new_question_directory"]) == 1
    assert all("row" in r for r in later["row_directory"])
    later["row_directory"][0]["row"]["evidence_ids"].append("not-a-source")
    assert proposals.state["rows"][0]["row"]["evidence_ids"] == ["ev-identity"]
    before = deepcopy(proposals.state)
    directory = {r["row_address"]: r for r in first["row_directory"]}
    payload = apply(proposals, arguments(proposals, dict(kind="correct_floor", operations=[
        dict(kind="replace_row", row_address="draft-row-0001", expected_row_sha256=directory["draft-row-0001"]["row_sha256"],
             row=row("ev-missing", "Missing")),
        dict(kind="remove_row", row_address="draft-row-0003", expected_row_sha256=directory["draft-row-0003"]["row_sha256"])])), 3)
    assert len(finalize_roster_floor(payload, library=library, offered_evidence_ids=["ev-identity", "ev-missing"],
                                    roster_evidence_ids=["ev-identity"])[0]) == 3
    change = proposals.feedback(previous_state=before, error=ValueError("Another owner check"))
    assert [r["row_address"] for r in change["row_directory"]] == ["draft-row-0001"]
    assert change["removed_row_addresses"] == ["draft-row-0003"]
    assert change["new_question_directory"] == []


def test_bounded_roster_errors_keep_both_failure_kinds_visible():
    identities = [dict(code="identity_name_missing", row_indices=[index], observed_name=f"Name {index}",
                       field="evidence_ids") for index in range(10)]
    duplicates = [dict(code="duplicate_source_actor", row_indices=[10, 11], observed_name="Repeated",
                       field="row_identity")]
    problem = RosterFloorProblem(identities, duplicates)
    assert len(problem.violations) == 8 and problem.total_violations == 11
    assert [v["code"] for v in problem.violations].count("identity_name_missing") == 7
    assert problem.violations[-1]["code"] == "duplicate_source_actor"


@pytest.mark.parametrize("bad_command", ["stale", "schema"])
def test_structural_rejection_keeps_current_semantic_failures_and_exact_restart(tmp_path, bad_command):
    requests = []
    eid = None

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        protocol = (json.loads(body["input"][0]["content"])["proposal_protocol"] if len(requests) == 1
                    else json.loads(body["input"][-1]["output"])["proposal_protocol"])
        value = {key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")}
        if len(requests) == 1:
            value["proposal"] = dict(kind="initial_floor", rows=[row(eid, "Wrong name")],
                inspected_evidence_ids=[eid], source_coverage_evidence_ids=[eid], new_questions=[])
        else:
            record = protocol["row_directory"][0]
            value["proposal"] = dict(kind="correct_floor", operations=[dict(kind="replace_row",
                row_address=record["row_address"], expected_row_sha256=record["row_sha256"], row=row(eid, "The Grove"))])
            if len(requests) == 2:
                if bad_command == "stale":
                    value["base_revision_sha256"] = "0" * 64
                else:
                    value["unrecognized_field"] = True
            else:
                prior_error = json.loads(body["input"][-1]["output"])
                assert prior_error["error"] != protocol["active_validation_error"]
                assert protocol["violations"][0]["code"] == "identity_name_missing"
                assert protocol["catalogue_scope"] == "changed_and_failing_only"
                assert record["row_address"] == "draft-row-0001"
        return httpx.Response(200, json={"id": f"turn-{len(requests)}", "status": "completed", "output": [{
            "type": "function_call", "name": "submit_roster_floor", "arguments": json.dumps(value),
            "call_id": f"call-{len(requests)}"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    run = _prepare(source, tmp_path / "run", client, ledger, "persistent-floor-failure", ResearchConfiguration(), False)
    eid = run.library.orientation("zone-grove", max_chars=6000)["units"][0]["evidence_id"]
    packet = {"subject": {"id": "zone-grove"}, "source_records": [
        {key: value for key, value in run.library.record(eid).items() if key != "pointer"}]}
    adapter = RosterFloorAdapter(context=packet, prior_questions=[])
    original = client.perform_model_turn
    attempts = 0

    def perform(body, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            raise RuntimeError("interrupt after structural rejection")
        return original(body, **kwargs)

    client.perform_model_turn = perform

    def phase():
        return run.phase("zone-grove", "floor", "zone-grove-research", RosterFloorPayload, "Inspect this original.",
            packet, terminal="submit_roster_floor", max_turns=4, source_tools=False, proposal_adapter=adapter,
            semantic_validator=lambda payload, offered: finalize_roster_floor(payload, library=run.library,
                offered_evidence_ids=offered, roster_evidence_ids=[eid]))

    try:
        with pytest.raises(RuntimeError, match="structural rejection"):
            phase()
        result = phase()
        saved = json.loads((run.directory / result.artifact_path).read_bytes())
        assert len(requests) == 3 and len(saved["proposal_audit"]["commands"]) == 2
        assert result.payload.rows[0].observed_name == "The Grove"
        assert phase().payload == result.payload and len(requests) == 3
    finally:
        run.sources.close()
