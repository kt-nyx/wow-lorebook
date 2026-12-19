"""Effective research may retain source effects without crediting unseen output."""

import json
from hashlib import sha256

import pytest

from pipeline.research.guide_correction_inputs import ParentInputProblem, _journal, _Phase, _Root
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _offered, _source_result


@pytest.mark.parametrize("changed", [None, "ordinary_phase", "native_arguments", "prepared_output",
                                     "prefix_conflict", "failed_lineage"])
def test_effective_prepared_tail_keeps_exact_effects_without_factual_delivery(tmp_path, monkeypatch, changed):
    action = {"name": "read_source", "arguments": {"document_id": "doc-tail", "start": 0, "max_chars": 40},
              "operation_id": "research-8-source-1", "offered": True,
              "delivery_path": "source-deliveries/research-8-source-1.json"}
    row = {"evidence_id": "ev-tail", "document_id": "doc-tail", "text": "A prepared unseen original."}
    original = {"units": [row], "unread": 0}
    prepared = _source_result(original)
    request = {"name": action["name"], "arguments": action["arguments"]}
    receipt = {"status": "completed", "request": request, "fingerprint": digest(request),
        "result": original, "result_hash": digest(original), "before_view": "before", "after_view": "after",
        "issued_records": {row["evidence_id"]: row}, "candidates": {}, "registry_state": {}}
    receipt["effects_hash"] = digest({key: receipt[key] for key in (
        "after_view", "issued_records", "candidates", "registry_state")})
    prefix = [{"role": "user", "content": json.dumps({"source_records": []})}]
    cause = {"type": "function_call", "name": action["name"], "arguments": json.dumps(action["arguments"]),
             "call_id": "tail-call"}
    output = {"type": "function_call_output", "call_id": "tail-call", "output": json.dumps(
        {"status": "different"} if changed == "prepared_output" else prepared)}
    failed = {"history": [*prefix, cause, output], "source_reads": [action]}
    failure_path = "editorial/research-failed.json"
    artifacts = {}

    def save(path, value, manifested=False):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(canonical_bytes(value))
        if manifested:
            artifacts[path] = sha256(target.read_bytes()).hexdigest()

    save(failure_path, failed, True)
    save("sources/results/" + action["operation_id"] + ".json", receipt)
    save(action["delivery_path"], {"helper_result_digest": digest(prepared),
        "delivered_result": prepared, "delivered_result_digest": digest(prepared)}, True)
    save("run-manifest.json", {"schema_version": "research_run.v1", "frozen": {},
        "frozen_digest": digest({}), "artifacts": artifacts})
    root = _Root("unit", tmp_path)
    effective = {"schema_version": "ordinary.v1" if changed == "ordinary_phase" else "repaired_guide_research.v2",
        "failed_artifact": failure_path, "failed_sha256": "0" * 64 if changed == "failed_lineage" else digest(failed),
        "source_reads": [action]}
    delivered = prefix
    if changed == "prefix_conflict":
        delivered = [*prefix, cause, {**output, "output": json.dumps({"status": "contradictory"})}]

    def native(_root, operation, history):
        assert operation == "research-8" and history == failed["history"]
        return ({"name": action["name"], "arguments": {"changed": True}
                 if changed == "native_arguments" else action["arguments"]}, prefix)

    # The isolated test varies tail admission after authentication; real native
    # request/response parsing and effective recipe checks have separate tests.
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.authenticated_native_action", native)
    phase = _Phase(root, "editorial/effective.json", effective, {}, frozenset(), tuple(delivered))
    if changed is not None:
        with pytest.raises(ParentInputProblem):
            _journal(root, phase, action)
    else:
        retained, result, provenance = _journal(root, phase, action)
        assert retained["after_view"] == "after" and retained["issued_records"] == {row["evidence_id"]: row}
        assert result == {"status": "not_delivered"} and not _offered(result)[0]
        assert provenance["prepared_unconsumed"] is True
