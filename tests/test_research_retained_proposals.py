"""Native deltas cannot borrow the citation authority of locked old fields."""

import json
from copy import deepcopy

import httpx
import pytest
from test_research_stage import _client, _sources

from pipeline.research.guide_delivery import history_original_records, phase_original_ids
from pipeline.research.models import EditorialModel, validate_evidence_references
from pipeline.research.proposals import ProposalReconsiderationRequired, ProposalSession
from pipeline.research.runtime import ResearchRuntimeError, digest
from pipeline.research.stage import ResearchConfiguration, _history_reference_keys, _prepare


class Delta(EditorialModel):
    decision_context_sha256: str
    base_revision_sha256: str
    evidence_ids: list[str]


class Whole(EditorialModel):
    locked_evidence_ids: list[str]
    current_evidence_ids: list[str]


class CurrentReferences(EditorialModel):
    evidence_ids: list[str]


class LockedAdapter:
    wire_model = Delta
    context_sha256 = "c" * 64

    def __init__(self, locked):
        self.locked = list(locked)
        self.applied = 0

    def initial_state(self):
        return {"evidence_ids": []}

    def apply(self, state, proposal):
        self.applied += 1
        return {"evidence_ids": list(proposal.evidence_ids)}

    def assemble(self, state):
        return {"locked_evidence_ids": list(self.locked), "current_evidence_ids": state["evidence_ids"]}

    def feedback(self, state):
        return {}

    def validate_assembled_references(self, payload, offered, refs):
        if payload.locked_evidence_ids != self.locked:
            raise ValueError("Protected historical field changed")
        # The real selection adapter separately authenticates this exact locked
        # field. This small adapter tests only the shared phase boundary.
        validate_evidence_references(CurrentReferences(evidence_ids=payload.current_evidence_ids), offered)


def command(session, ids):
    return {"decision_context_sha256": session.adapter.context_sha256,
        "base_revision_sha256": digest(session.state), "evidence_ids": list(ids)}


def test_current_reference_check_precedes_apply_and_is_atomic():
    adapter = LockedAdapter(["old-original"])
    session = ProposalSession(adapter, Whole)
    before = session.audit()
    with pytest.raises(ValueError, match="Unknown evidence"):
        session.apply(command(session, ["old-original"]), operation_id="one", call_id="one",
            reference_validator=lambda value: validate_evidence_references(value, {"new-original"}))
    assert adapter.applied == 0
    assert session.audit() == before


def test_completed_commands_use_their_own_delivery_prefix():
    old = {"evidence_id": "ev-earlier", "document_id": "one", "text": "Earlier original."}
    later = {"evidence_id": "ev-later", "document_id": "two", "text": "Later original."}
    adapter = LockedAdapter(["retained-original"])
    source = ProposalSession(adapter, Whole)
    args = command(source, [later["evidence_id"]])
    payload = source.apply(args, operation_id="phase-1", call_id="command-1")
    history = [{"role": "user", "content": json.dumps({"source_records": [old]})},
        {"type": "function_call", "name": "submit", "call_id": "command-1", "arguments": json.dumps(args)},
        {"type": "function_call_output", "call_id": "source-2", "output": json.dumps({"source_records": [later]})}]
    assert set(history_original_records(history)) == {"ev-earlier", "ev-later"}

    def check(value, prefix):
        validate_evidence_references(value, set(history_original_records(prefix)))

    replay = ProposalSession(LockedAdapter(["retained-original"]), Whole)
    with pytest.raises(ValueError, match="Unknown evidence"):
        replay.verify_completed(source.audit(), history, terminal="submit", payload=payload.model_dump(mode="json"),
            reference_validator=check)
    assert replay.adapter.applied == 0
    # Moving the actual delivery before the command makes the same ID lawful.
    history.insert(1, history.pop())
    replay.verify_completed(source.audit(), history, terminal="submit", payload=payload.model_dump(mode="json"),
        reference_validator=check)


def test_real_phase_keeps_locked_authority_out_of_native_pool(tmp_path):
    requests = []
    adapter = fresh = retained = None

    class TargetDelta(Delta):
        affected_keys: list[str]

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        protocol = (json.loads(body["input"][0]["content"])["proposal_protocol"] if len(requests) == 1
            else json.loads(body["input"][-1]["output"])["proposal_protocol"])
        if len(requests) == 2:
            assert adapter.applied == 0  # Raw invalid delta never reached assembly.
            assert "Unknown evidence" in body["input"][-1]["output"]
        args = {key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")}
        args["evidence_ids"] = [retained if len(requests) == 1 else fresh]
        args["affected_keys"] = ["zone-grove"]
        return httpx.Response(200, json={"id": str(len(requests)), "status": "completed", "output": [{
            "type": "function_call", "name": "submit_delta", "arguments": json.dumps(args),
            "call_id": f"call-{len(requests)}"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "sources"), tmp_path / "run", client, ledger, "retained-delta",
        ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        rows = run.library.orientation("zone-grove", max_chars=6000)["units"]
        actual, cached = rows[:2]
        fresh, retained = actual["evidence_id"], cached["evidence_id"]
        adapter = LockedAdapter([retained])
        adapter.wire_model = TargetDelta
        packet = {"subject": {"id": "zone-grove"},
            "source_records": [{k: v for k, v in actual.items() if k != "pointer"}],
            "locked_context": {"evidence_id": retained, "document_id": cached["document_id"]}}

        def phase():
            return run.phase("zone-grove", "delta", "zone-grove-research", Whole, "Reconcile the owned field.",
                packet, terminal="submit_delta", max_turns=3, source_tools=False, proposal_adapter=adapter)

        result = phase()
        assert result.payload.locked_evidence_ids == [retained]
        assert result.payload.current_evidence_ids == [fresh]
        assert result.offered == phase_original_ids(result) == {fresh}
        saved = json.loads((run.directory / result.artifact_path).read_bytes())
        assert saved["original_delivery"]["evidence_ids"] == [fresh]
        assert len(saved["proposal_audit"]["commands"]) == 1
        assert phase().payload == result.payload and len(requests) == 2

        changed = deepcopy(saved)
        changed["payload"]["locked_evidence_ids"] = [fresh]
        replay_adapter = LockedAdapter([retained])
        replay_adapter.wire_model = TargetDelta
        with pytest.raises(ValueError, match="Saved complete payload differs"):
            ProposalSession(replay_adapter, Whole).verify_completed(changed["proposal_audit"],
                changed["history"], terminal="submit_delta", payload=changed["payload"])
    finally:
        run.sources.close()


def test_history_reference_keys_decode_only_host_envelopes():
    history = [
        {"role": "user", "content": json.dumps({"subject": {"id": "zone-grove"},
            "source_records": [{"text": '{"id":"inside-source-prose"}'}]})},
        {"type": "function_call", "arguments": json.dumps({"key": "model-invented"})},
        {"type": "function_call_output", "output": json.dumps({"binding": {"key": "new-host-handle"}})},
        {"role": "assistant", "content": '{"id":"model-prose"}'},
    ]
    assert _history_reference_keys(history) == {"zone-grove", "new-host-handle"}


def test_valid_reconsideration_pauses_once_and_keeps_command_and_state(tmp_path):
    requests = []
    fresh = None

    class ReconsiderDelta(Delta):
        reconsider_target_key: str

    class ReconsiderAdapter(LockedAdapter):
        wire_model = ReconsiderDelta

        def initial_state(self):
            return {"evidence_ids": [], "remaining_question_keys": ["unreconciled-question"]}

        def apply(self, state, proposal):
            assert proposal.reconsider_target_key == "locked-choice"
            state["evidence_ids"] = list(proposal.evidence_ids)
            state["reconsideration_target"] = proposal.reconsider_target_key
            self.pending = list(state["remaining_question_keys"])
            return state

        def validate_assembled_references(self, payload, offered, refs):
            super().validate_assembled_references(payload, offered, refs)
            # The valid escalation is not a malformed incomplete answer that
            # must spend more turns filling unrelated remaining questions.
            assert self.pending == ["unreconciled-question"]
            raise ProposalReconsiderationRequired("A protected choice needs its owning review")

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        protocol = json.loads(body["input"][0]["content"])["proposal_protocol"]
        args = {key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")}
        args["evidence_ids"] = [fresh]
        args["reconsider_target_key"] = "locked-choice"
        return httpx.Response(200, json={"id": "one", "status": "completed", "output": [{
            "type": "function_call", "name": "submit_delta", "arguments": json.dumps(args), "call_id": "one"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "sources"), tmp_path / "run", client, ledger, "reconsider-delta",
        ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        row = run.library.orientation("zone-grove", max_chars=6000)["units"][0]
        fresh = row["evidence_id"]
        with pytest.raises(ResearchRuntimeError, match="paused_reconsideration"):
            run.phase("zone-grove", "delta", "zone-grove-research", Whole, "Inspect this owned change.",
                {"source_records": [{k: v for k, v in row.items() if k != "pointer"}],
                    "locked_choice": {"key": "locked-choice"}},
                terminal="submit_delta", max_turns=4, source_tools=False,
                proposal_adapter=ReconsiderAdapter(["retained-original"]))
        assert len(requests) == 1
        failed = json.loads((run.directory / "editorial/zone-grove/delta-failed.json").read_bytes())
        assert failed["stop_kind"] == "reconsideration_required"
        assert len(failed["proposal_audit"]["commands"]) == 1
        assert failed["proposal_audit"]["state"]["evidence_ids"] == [fresh]
        assert failed["proposal_audit"]["state"]["remaining_question_keys"] == ["unreconciled-question"]
        assert failed["proposal_audit"]["state"]["reconsideration_target"] == "locked-choice"
        assert failed["last_terminal"]["arguments"]["evidence_ids"] == [fresh]
        assert json.loads(failed["history"][-1]["output"])["status"] == "reconsideration_required"
        assert not (run.directory / "editorial/zone-grove/delta.json").exists()
    finally:
        run.sources.close()
