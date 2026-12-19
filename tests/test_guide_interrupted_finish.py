"""Real native manuscript/review receipts finish without another writer call."""
from __future__ import annotations

import json
import time
from hashlib import sha256
from pathlib import Path

import pytest
from test_guide_correction_contracts import correction, save_binding  # noqa: F401
from test_guide_owner_prose_service import run_owner_return
from test_guide_prose_correction import prose_parent  # noqa: F401

from pipeline.research import guide_corrections as corrections
from pipeline.research import guide_workflow as workflow
from pipeline.research.guide_correction_contracts import (
    component_work_identity,
    parse_correction_request_json,
)
from pipeline.research.guide_correction_runtime import _claim_directory
from pipeline.research.guide_interrupted_finish import (
    GuideInterruptedFinishRequest,
    execute_interrupted_finish,
    inspect_finish_candidate,
    qualify_interrupted_finish,
)
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest


class HostStopped(BaseException):
    pass


def interrupted_case(parent, tmp_path, monkeypatch, correction_fixture, *, reviewed):
    captured = {}
    prepare = corrections._prepare
    qualify = workflow.qualify_output
    saved = corrections._saved_prepared

    def capture(*args, **kwargs):
        run = prepare(*args, **kwargs)
        captured["run"] = run
        return run

    def stop_after_body(run, *args, **kwargs):
        if not reviewed and run.run_id == "research-codex-owner-prose":
            raise HostStopped("Host interruption after durable compiled body")
        return qualify(run, *args, **kwargs)

    def stop_after_reviews(run, *args, **kwargs):
        if reviewed and run.run_id == "research-codex-owner-prose":
            raise HostStopped("Host interruption after durable complete reviews")
        return saved(run, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(corrections, "_prepare", capture)
        patch.setattr(workflow, "qualify_output", stop_after_body)
        patch.setattr(corrections, "_saved_prepared", stop_after_reviews)
        with pytest.raises(HostStopped):
            run_owner_return(parent, tmp_path, monkeypatch, correction_fixture)
    run = captured["run"]
    path = tmp_path / "current-work/request.json"
    original = parse_correction_request_json(path.read_bytes())
    claim = _claim_directory(run.ledger.path, original) / "component-work" / component_work_identity(original) / "claim.json"
    roots = {**parent.loaded.artifact_roots, "owner-prose-work": path.parent}
    draft = inspect_finish_candidate(run.directory, original_request_path=path, original_claim_path=claim,
        roots=roots, campaign_path=run.ledger.path)
    from pipeline.research.guide_correction_runtime import implementation_retest_accounting
    spent = implementation_retest_accounting(run.ledger.path, original.execution.child_run_id)
    authority = tmp_path / "finish-authority"

    def record(name, value):
        return save_binding(authority, name, value).model_copy(update={"root_id": "finish-authority"})

    request = GuideInterruptedFinishRequest.model_validate(dict(
        **draft, authorizer_id="owner", implementer_id="implementer", reviewer_id="independent",
        reason="Finish the exact interrupted native manuscript without another writer.",
        user_instruction=record("user.json", {"instruction": "Fix and finish the run"}),
        worker_audit=record("workers.json", {"live_workers": [], "run_ids": [original.execution.child_run_id]}),
        review_artifacts=(record("review.json", {"finding": "No original files or charges may change"}),),
        seed_root=str(tmp_path / "seed"), campaign_path=str(run.ledger.path),
        child_run_id="research-codex-finish-receiver", output_path=str(tmp_path / "research-codex-finish-receiver"),
        current_profile=corrections.execution_profile(run.client), absolute_deadline_unix=time.time() + 600,
        duration_seconds=600, max_review_calls=0 if reviewed else 14,
        max_tokens=original.execution.configuration["codex_run_max_tokens"] - spent["used_tokens"]))
    request = request.model_copy(update={"roots": {**request.roots, "finish-authority": str(authority)}})
    request_path = authority / "request.json"
    request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    return run, request, request_path


@pytest.mark.parametrize("prose_parent", ["pass"], indirect=True)
@pytest.mark.parametrize("reviewed", [True, False])
def test_interrupted_native_guide_finishes_with_exact_old_producers_and_no_writer(
        prose_parent, tmp_path, monkeypatch, correction, reviewed):  # noqa: F811
    run, request, path = interrupted_case(prose_parent, tmp_path, monkeypatch, correction, reviewed=reviewed)
    originals = {p.relative_to(run.directory).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in run.directory.rglob("*") if p.is_file() and p.name != ".research.lock"}
    campaign_before = json.loads(run.ledger.path.read_bytes())
    # Qualification is source/native-backed and read-only, including the ledger.
    ledger_bytes = run.ledger.path.read_bytes()
    accepted = qualify_interrupted_finish(request, client=run.client)
    assert run.ledger.path.read_bytes() == ledger_bytes
    # A distinct historical reader view is required in addition to the latest
    # capture selection. Real native producer/delivery checks below still run.
    from pipeline.research import guide_interrupted_finish as finish
    from pipeline.research.captures import SourceView
    original_qualifier = finish.qualify_interrupted_finish
    historical = SourceView(capture_digests=(accepted.inputs.library.source_view.capture_digests[0],))
    assert historical.digest != accepted.inputs.library.source_view.digest

    def with_historical_reader(*args, **kwargs):
        qualified = original_qualifier(*args, **kwargs)
        qualified.inputs.library.store.put_view(historical)
        qualified.inputs.library._retained_reader_views[historical.digest] = historical
        return qualified

    monkeypatch.setattr(finish, "qualify_interrupted_finish", with_historical_reader)
    if reviewed:
        # One native fixture supports the important rejection cases; no model
        # call or ledger mutation is permitted during admission.
        from pipeline.research.historical_verification import historical_verification_scope
        with historical_verification_scope():
            variants = [
                request.model_copy(update={"absolute_deadline_unix": time.time() - 1}),
                request.model_copy(update={"current_profile": request.current_profile.model_copy(update={"code_sha256": "0" * 64})}),
                request.model_copy(update={"original_request": request.original_request.model_copy(update={"raw_sha256": "0" * 64})}),
                request.model_copy(update={"original_claim": request.original_claim.model_copy(update={"raw_sha256": "0" * 64})}),
                request.model_copy(update={"attempt_runtime": request.attempt_runtime.model_copy(update={"raw_sha256": "0" * 64})}),
                request.model_copy(update={"max_review_calls": 1}),
                request.model_copy(update={"max_tokens": request.max_tokens + 1}),
            ]
            operation = next(iter(request.operations))
            proof = request.operations[operation]
            variants.append(request.model_copy(update={"operations": {**request.operations, operation:
                proof.model_copy(update={"response": proof.response.model_copy(update={"raw_sha256": "0" * 64})})}}))
            for variant in variants:
                with pytest.raises((ValueError, ResearchRuntimeError)):
                    qualify_interrupted_finish(variant, client=run.client)
                assert run.ledger.path.read_bytes() == ledger_bytes
        # A real unresolved ledger record is rejected before owner loading.
        campaign_value = json.loads(ledger_bytes)
        campaign_value["blocked"] = "unresolved local fixture operation"
        run.ledger.path.write_bytes(canonical_bytes(campaign_value))
        try:
            with pytest.raises(ValueError, match="idle, settled campaign"):
                qualify_interrupted_finish(request, client=run.client)
        finally:
            run.ledger.path.write_bytes(ledger_bytes)
        runtime_path = run.directory / "runtime-state.json"
        runtime_bytes = runtime_path.read_bytes()
        mutated = json.loads(runtime_bytes)
        mutated["limits"][request.candidate.page_id + "-review"] += 1
        runtime_path.write_bytes(canonical_bytes(mutated))
        variant = request.model_copy(update={"attempt_runtime": request.attempt_runtime.model_copy(update={
            "raw_sha256": sha256(runtime_path.read_bytes()).hexdigest(), "canonical_payload_sha256": digest(mutated)})})
        try:
            with pytest.raises(ValueError, match="runtime configuration or claimed role allowances"):
                qualify_interrupted_finish(variant, client=run.client)
        finally:
            runtime_path.write_bytes(runtime_bytes)
    if not reviewed:
        # A completed source receipt survives another host interruption. The
        # receiver must retain its first allowance and replay that source check.
        from pipeline.research import guide_interrupted_finish as finish
        receiving = finish._receiving_run

        def interrupted_receiver(*args, **kwargs):
            current = receiving(*args, **kwargs)
            phase = current.phase

            def stop_after_source(page_id, name, *args, **kwargs):
                value = phase(page_id, name, *args, **kwargs)
                if name == "guide-review-0-source":
                    raise HostStopped("Receiver interrupted after one saved source review")
                return value

            current.phase = stop_after_source
            return current

        with monkeypatch.context() as patch:
            patch.setattr(finish, "_receiving_run", interrupted_receiver)
            with pytest.raises(HostStopped):
                execute_interrupted_finish(path, client=run.client)
        receiver = Path(request.output_path)
        first_frozen = json.loads((receiver / "run-manifest.json").read_bytes())["frozen"]
        first_source = (receiver / f"editorial/{request.candidate.page_id}/guide-review-0-source.json").read_bytes()
    result = execute_interrupted_finish(path, client=run.client)
    from pipeline.research.captures import CaptureStore
    assert CaptureStore(Path(request.output_path) / "sources/objects").get_view(historical.digest) == historical
    assert result.complete and result.route == "interrupted-guide-finish", result.report
    assert not result.report["normal_discovery_run"] and not result.report["native_writer_replayed"]
    after = json.loads(run.ledger.path.read_bytes())
    added = [row for key, row in after["operations"].items() if key not in campaign_before["operations"]]
    assert len(added) == (0 if reviewed else 7)
    assert all(row["role"] == request.candidate.page_id + "-review" for row in added)
    assert all(after["operations"][key] == row for key, row in campaign_before["operations"].items())
    assert all(sha256((run.directory / name).read_bytes()).hexdigest() == value for name, value in originals.items())
    if not reviewed:
        assert json.loads((Path(request.output_path) / "run-manifest.json").read_bytes())["frozen"] == first_frozen
        assert (Path(request.output_path) / f"editorial/{request.candidate.page_id}/guide-review-0-source.json").read_bytes() == first_source
    from pipeline.research.results import read_research_result
    cold = read_research_result(Path(request.output_path))
    assert cold.complete
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation
    from pipeline.research.guide_interrupted_finish import finish_claim_directory
    sibling = accepted.original.model_copy(update={"execution": accepted.original.execution.model_copy(update={
        "child_run_id": "research-codex-later-sibling", "output_path": str(tmp_path / "research-codex-later-sibling")})})
    later = shared_original_correction_allocation(accepted.inputs.owner_inputs, sibling, run.ledger.path)
    assert request.child_run_id in later["linked_roots"] and run.run_id in later["linked_roots"]
    claim_path = finish_claim_directory(request, accepted.original, accepted.allocation) / "claim.json"
    claim_bytes = claim_path.read_bytes()
    altered_claim = json.loads(claim_bytes)
    altered_claim["max_review_calls"] += 1
    claim_path.write_bytes(canonical_bytes(altered_claim))
    try:
        with pytest.raises(ValueError, match="Finish accounting"):
            shared_original_correction_allocation(accepted.inputs.owner_inputs, sibling, run.ledger.path)
    finally:
        claim_path.write_bytes(claim_bytes)
    receiver_manifest = Path(request.output_path) / "run-manifest.json"
    receiver_bytes = receiver_manifest.read_bytes()
    altered_manifest = json.loads(receiver_bytes)
    altered_manifest["frozen"]["client"]["model"] = "unreviewed-model"
    altered_manifest["frozen_digest"] = digest(altered_manifest["frozen"])
    receiver_manifest.write_bytes(canonical_bytes(altered_manifest))
    try:
        with pytest.raises(ValueError, match="Finish accounting execution"):
            shared_original_correction_allocation(accepted.inputs.owner_inputs, sibling, run.ledger.path)
    finally:
        receiver_manifest.write_bytes(receiver_bytes)
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    with pytest.raises((ValueError, OSError)):
        load_parent_inputs(Path(request.output_path), request.candidate.page_id,
            seed_root=tmp_path / "foreign-root-rejected", lineage_roots={request.candidate.producer.body_phase.root_id: tmp_path / "foreign"})
    # Terminal exact restart only reads the completed result, even past its window.
    assert execute_interrupted_finish(path, client=run.client).complete


def test_review_only_transport_rejects_writer_and_zero_call_dispatch(tmp_path):
    from types import SimpleNamespace

    from pipeline.research.guide_interrupted_finish import _ReviewOnlyTransport
    client = SimpleNamespace(ledger=SimpleNamespace(summary=lambda: {"operations": []}, operation=lambda *args: None),
        perform_model_turn=lambda *args, **kwargs: pytest.fail("Forbidden native dispatch"))
    guard = _ReviewOnlyTransport(client, page_id="zone-grove", run_id="finish", max_calls=0)
    kwargs = dict(operation_id="zone-grove-guide-review-0-source-1", run_id="finish", run_dir=tmp_path, role="zone-grove-review")
    with pytest.raises(ResearchRuntimeError, match="only the missing ordinary reviews"):
        guard.perform_model_turn({"tools": [{"name": "submit_guide_body"}]}, **kwargs)
    with pytest.raises(ResearchRuntimeError, match="call ceiling reached"):
        guard.perform_model_turn({"tools": [{"name": "submit_guide_source_review"}]}, **kwargs)


def test_finish_reader_views_preserve_distinct_identity_and_reject_expansion(tmp_path):
    from types import SimpleNamespace

    from test_research_captures import capture

    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceView
    from pipeline.research.guide_interrupted_finish import retain_finish_reader_views
    from pipeline.research.inputs import _copy_view

    source = CaptureStore(tmp_path / "source")
    first = capture(source)
    second = capture(source, parser_version="later")
    source.put_capture(first)
    source.put_capture(second)
    old = SourceView(capture_digests=(first.digest,))
    current = SourceView(capture_digests=(first.digest, second.digest))
    source.put_view(old)
    source.put_view(current)
    library = CaptureLibrary(source, current)
    library._retained_reader_views = {"old-reader": old, "current-reader": current}
    destination = CaptureStore(tmp_path / "receiver")
    _copy_view(source, destination, current)
    with pytest.raises(FileNotFoundError):
        destination.get_view(old.digest)
    assert retain_finish_reader_views(library, destination) == tuple(sorted((old.digest, current.digest)))
    assert destination.get_view(old.digest) == old
    # Reuse is exact and immutable, while an unrelated capture cannot be added
    # by presenting it as an earlier reader view.
    assert retain_finish_reader_views(library, destination)
    unrelated = SourceView(capture_digests=("0" * 64,))
    unsafe = SimpleNamespace(source_view=current, _retained_reader_views={"other": unrelated})
    with pytest.raises(ValueError, match="exceeds the qualified capture selection"):
        retain_finish_reader_views(unsafe, destination)
