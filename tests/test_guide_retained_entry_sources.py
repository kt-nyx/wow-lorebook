"""Completed source work is reusable data under a qualified host retest."""

from __future__ import annotations

import base64
import json
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_research_captures import capture

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionSourceBindings,
)
from pipeline.research.guide_correction_inputs import (
    ParentInputProblem,
    load_retained_entry_source,
    restore_retained_entry_source,
)
from pipeline.research.guide_correction_runtime import (
    ImplementationRetestAuthority,
    QualifiedImplementationRetest,
)
from pipeline.research.guide_entries import EntrySourcePayload
from pipeline.research.inputs import _copy_view
from pipeline.research.models import Question, schema_for_model
from pipeline.research.registry import EntityRegistry
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.tools import SourceSession
from pipeline.research.wire import compact_source_records


def retained_fixture(tmp_path, correction):
    """Source-only unit boundary: runtime qualifier has its own real tests."""
    original = correction[0]
    failed = tmp_path / original.execution.child_run_id
    roots = {"old-child": failed, "old-claim": tmp_path / "old-claim"}
    store = CaptureStore(failed / "sources/objects")
    cap = capture(store)
    store.put_capture(cap)
    view = SourceView(capture_digests=(cap.digest,))
    store.put_view(view)
    parent_library = CaptureLibrary(store, view)
    doc = next(iter(parent_library.documents))
    old_row = parent_library.read(doc, selection="b0", max_chars=9)["units"][0]
    source_reader = CaptureLibrary(store, view)
    extra = source_reader.read(doc, selection="b0", start=10, max_chars=9)["units"][0]
    registry = EntityRegistry().export_state()
    sources = GuideCorrectionSourceBindings(reader_view_sha256=parent_library.view_digest,
        capture_view_sha256=view.digest, registry_sha256=digest(registry), delivery_scope_sha256=digest("parent delivery"))
    old = original.model_copy(update={"sources": sources,
        "execution": original.execution.model_copy(update={"output_path": str(failed)})})
    old_hash = digest(old.model_dump(mode="json"))
    claim = {"schema_version": "guide_correction_claim.v1", "binding": {"request_sha256": old_hash}}
    lineage = {"request_sha256": old_hash, "claim_sha256": digest(claim), "parent_run_id": old.parent_run_id,
        "page_id": old.page_id, "parent_manifest_raw_sha256": old.parent_manifest.raw_sha256}
    frozen = {"run_id": old.execution.child_run_id, "guide_correction_lineage": lineage}
    question = Question(key="old-question", question="What remains unknown?", affected_keys=[old.page_id],
        material=True, status="open", evidence_ids=[old_row["evidence_id"]],
        next_discriminating_source_or_null="An original account", resolution_or_null=None)
    new_question = question.model_copy(update={"key": "new-question", "evidence_ids": [extra["evidence_id"]]})
    payload = EntrySourcePayload(coverage_evidence_ids=[extra["evidence_id"]], questions=[question, new_question], research_notes=[])
    stories, inventory = {"groups": ["preserved"]}, {"inventory": "preserved"}
    packet = {"subject": {"id": old.page_id}, "depiction_key": old.depiction_key,
        "correction_request": {"request_sha256": old_hash},
        "prior_source_questions": [question.model_dump(mode="json")],
        "frozen_story_decisions_sha256": digest(stories), "frozen_candidate_inventory_sha256": digest(inventory),
        "source_records": compact_source_records([old_row, extra])}
    action = {"name": "reread_evidence", "arguments": {"evidence_id": "not-offered"}, "operation_id": "read-1",
        "delivery_path": "source-deliveries/read-1.json", "offered": True}
    result = {"status": "invalid_request", "error": "Source handle was not offered to this role"}
    source_request = {"name": action["name"], "arguments": action["arguments"]}
    journal = {"schema_version": "source_tool_result.v1", "status": "completed", "request": source_request,
        "fingerprint": digest(source_request), "result": result, "result_hash": digest(result),
        "before_view": view.digest, "after_view": view.digest, "before_registry": digest(registry),
        "issued_records": {}, "candidates": {}, "registry_state": registry}
    journal["effects_hash"] = digest({key: journal[key] for key in ("after_view", "issued_records", "candidates", "registry_state")})
    history = [{"role": "user", "content": canonical_bytes(packet).decode()},
        {"type": "function_call", "call_id": "reread-call", "name": action["name"], "arguments": json.dumps(action["arguments"])},
        {"type": "function_call_output", "call_id": "reread-call", "output": json.dumps(result)}]
    native_request = {"operation_id": "entry-source-1", "host_request": {"input": history,
        "tool_choice": "required", "tools": [{"type": "function", "name": "submit_entry_sources", "strict": True,
                                              "parameters": schema_for_model(EntrySourcePayload)}]}}
    native_action = {"action": {"name": "submit_entry_sources", "arguments": payload.model_dump(mode="json")}}
    stdout = b"\n".join(canonical_bytes(value) for value in (
        {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(native_action)}},
        {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 10}}))
    receipt = {"request_fingerprint": digest(native_request), "returncode": 0, "redacted": False}
    for name, raw in (("stdout", stdout), ("stderr", b""), ("final", canonical_bytes(native_action))):
        receipt[name + "_base64"] = base64.b64encode(raw).decode()
        receipt[name + "_sha256"] = sha256(raw).hexdigest()
    phase_path = f"editorial/{old.page_id}/correction-entry-sources.json"
    phase = {"header": {"subject_id": old.page_id, "model_operation_id": "entry-source-1",
        "input_hashes": {"configuration": digest(frozen), "source_view": parent_library.view_digest,
            "packet": digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None})}},
        "history": history, "payload": payload.model_dump(mode="json"),
        "offered_evidence_ids": [old_row["evidence_id"], extra["evidence_id"]], "source_reads": [action]}

    def save(root_id, path, value):
        target = roots[root_id] / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(canonical_bytes(value))
        return GuideArtifactBinding(root_id=root_id, path=path, raw_sha256=sha256(target.read_bytes()).hexdigest(),
            canonical_payload_sha256=digest(value))

    claim_ref = save("old-claim", "claim.json", claim)
    request_ref = save("old-claim", "request.json", old.model_dump(mode="json"))
    save("old-child", phase_path, phase)
    journal_ref = save("old-child", "sources/results/read-1.json", journal)
    delivery_ref = save("old-child", action["delivery_path"], {"helper_result_digest": digest(result),
        "delivered_result": result, "delivered_result_digest": digest(result)})
    native_refs = tuple(save("old-child", f"model-operations/entry-source-1/{name}", value) for name, value in (
        ("codex-request.json", native_request), ("codex-dispatch.json", {"request_fingerprint": digest(native_request)}),
        ("codex-response-receipt.json", receipt)))
    snapshot = parent_library.manifest()
    snapshot_ref = save("old-child", "source-view.json", snapshot)
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen),
        "artifacts": {phase_path: sha256((failed / phase_path).read_bytes()).hexdigest(),
                      snapshot_ref.path: snapshot_ref.raw_sha256, delivery_ref.path: delivery_ref.raw_sha256}}
    manifest_ref = save("old-child", "run-manifest.json", manifest)
    authority = ImplementationRetestAuthority(policy=claim_ref, diagnosis=claim_ref, original_claim=claim_ref,
        original_request=request_ref, terminal_manifest=manifest_ref, terminal_runtime=claim_ref,
        terminal_successor=claim_ref, terminal_report=claim_ref, terminal_failure=claim_ref,
        source_artifacts=(journal_ref,), native_artifacts=native_refs,
        original_accounting_sha256=digest("runtime tested separately"), new_request_sha256=digest("new request"))
    token = QualifiedImplementationRetest(authority, roots, {"authority_sha256": digest(authority.model_dump(mode="json")),
        "original_request_sha256": old_hash, "original_child_run_id": old.execution.child_run_id}, {})
    inputs = SimpleNamespace(parent_run_id=old.parent_run_id, parent_manifest=old.parent_manifest, page_id=old.page_id,
        depiction_key=old.depiction_key, source_bindings=sources, library=parent_library, import_sha256=digest("parent import"),
        entries=SimpleNamespace(source_questions=(question,), story_decisions=SimpleNamespace(model_dump=lambda **_: stories),
                                candidate_inventory=SimpleNamespace(model_dump=lambda **_: inventory)))
    return SimpleNamespace(inputs=inputs, token=token, failed=failed, save=save, manifest=manifest,
        phase_path=phase_path, phase=phase, old_row=old_row, extra=extra, store=store, view=view)


def test_reuses_completed_payload_and_new_question_without_old_operations_or_parent_mutation(tmp_path, correction, monkeypatch):
    import httpx

    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.research.codex_runtime import CodexCampaignLedger

    f = retained_fixture(tmp_path, correction)
    before = deepcopy(f.inputs.library._records)
    archive_hashes = {path: sha256(path.read_bytes()).hexdigest() for path in f.failed.rglob("*") if path.is_file()}
    def forbidden(*args, **kwargs):
        pytest.fail("Retained source must not acquire HTTP, models or accounting")
    monkeypatch.setattr(httpx.Client, "request", forbidden)
    monkeypatch.setattr(CodexResearchClient, "__init__", forbidden)
    monkeypatch.setattr(CodexCampaignLedger, "__init__", forbidden)
    result = load_retained_entry_source(f.inputs, f.failed, f.token)
    assert len(result.payload.questions) == 2 and result.payload.questions[0] == f.inputs.entries.source_questions[0]
    assert len(result.offered_evidence_ids) == len(result.original_records) == 2
    assert f.inputs.library._records == before and len(f.inputs.entries.source_questions) == 1
    assert result.proof_receipt["source_actions"][0]["result_status"] == "invalid_request"
    child_root = tmp_path / "new-child/sources"
    _copy_view(f.store, CaptureStore(child_root / "objects"), f.view)
    child = SourceSession(child_root, base_view=f.view, guide_v2=True)
    monkeypatch.setattr(child, "execute", lambda *a, **k: pytest.fail("Retained source must not execute helpers"))
    restore_retained_entry_source(child, result, inputs=f.inputs)
    assert result.offered_evidence_ids.issubset(child.library._records)
    assert child._applied == set() and child._provider_operations == {}
    assert not (child.directory / "results").exists() and not (child.directory / "http-budget").exists()
    assert archive_hashes == {path: sha256(path.read_bytes()).hexdigest() for path in archive_hashes}


@pytest.mark.parametrize("defect", ["parent", "page", "child", "reader", "question", "delivery"])
def test_reuse_rejects_wrong_authority_reader_questions_or_native_delivery(tmp_path, correction, defect):
    f = retained_fixture(tmp_path, correction)
    if defect == "parent":
        f.inputs.parent_run_id = "wrong-parent"
    elif defect == "page":
        f.inputs.page_id = "zone-another"
    elif defect == "child":
        f.failed = tmp_path / "wrong-child"
    elif defect in {"reader", "question"}:
        if defect == "reader":
            f.phase["header"]["input_hashes"]["source_view"] = "f" * 64
        else:
            f.phase["payload"]["questions"][0]["question"] = "Changed original question"
        binding = f.save("old-child", f.phase_path, f.phase)
        f.manifest["artifacts"][f.phase_path] = binding.raw_sha256
        authority = f.token.authority.model_copy(update={"terminal_manifest": f.save("old-child", "run-manifest.json", f.manifest)})
        f.token = replace(f.token, authority=authority,
            metadata={**f.token.metadata, "authority_sha256": digest(authority.model_dump(mode="json"))})
    else:
        name = "model-operations/entry-source-1/codex-response-receipt.json"
        value = json.loads((f.failed / name).read_bytes())
        value["request_fingerprint"] = "f" * 64
        changed = f.save("old-child", name, value)
        authority = f.token.authority.model_copy(update={"native_artifacts": tuple(
            changed if ref.path == name else ref for ref in f.token.authority.native_artifacts)})
        f.token = replace(f.token, authority=authority,
            metadata={**f.token.metadata, "authority_sha256": digest(authority.model_dump(mode="json"))})
    expected = {"parent": "parent_page_or_sources_changed", "page": "parent_page_or_sources_changed",
        "child": "child_root_mismatch", "reader": "source_phase_view_chain_incomplete",
        "question": "old_question_changed", "delivery": "parent_native_delivery_unverified"}[defect]
    with pytest.raises(ValueError, match=expected):
        load_retained_entry_source(f.inputs, f.failed, f.token)


def test_mutated_retained_payload_is_rejected_before_restoration(tmp_path, correction):
    f = retained_fixture(tmp_path, correction)
    result = load_retained_entry_source(f.inputs, f.failed, f.token)
    result.payload.questions.clear()
    with pytest.raises(ParentInputProblem, match="host_result_changed"):
        restore_retained_entry_source(SimpleNamespace(), result, inputs=f.inputs)
