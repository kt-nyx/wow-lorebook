"""Focused rejection and accounting checks for an explicitly reviewed retry."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from hashlib import sha256

import pytest
from test_c05_prefix_retry_independent import _failed_prefix_case, _save_request
from test_guide_entry_prefix_accounting import add_prefix_child, fixture

from pipeline.research.guide_entry_prefix import load_entry_prefix, restore_entry_prefix
from pipeline.research.guide_entry_prefix_service import (
    EntryPrefixRetryRequest,
    _validate_request,
    entry_prefix_allocation,
)
from pipeline.research.runtime import atomic_json, canonical_bytes, digest


@contextmanager
def _changed(root, path, change):
    target = root / path
    before = target.read_bytes()
    manifest_path = root / "run-manifest.json"
    manifest_before = manifest_path.read_bytes()
    value = json.loads(before)
    change(value)
    raw = canonical_bytes(value)
    target.write_bytes(raw)
    if path == "run-manifest.json":
        value["frozen_digest"] = digest(value["frozen"])
        target.write_bytes(canonical_bytes(value))
    else:
        manifest = json.loads(manifest_before)
        if path in manifest["artifacts"]:
            manifest["artifacts"][path] = sha256(raw).hexdigest()
            manifest_path.write_bytes(canonical_bytes(manifest))
    try:
        yield
    finally:
        target.write_bytes(before)
        manifest_path.write_bytes(manifest_before)


def test_retry_rejects_changed_predecessor_and_requires_fresh_bound_review(tmp_path, monkeypatch):
    f = _failed_prefix_case(tmp_path, monkeypatch)
    failed_path = "editorial/instance-school/guide-roster-floor-failed.json"
    failed = json.loads((f.failed / failed_path).read_bytes())
    operation = failed["source_reads"][0]["operation_id"]

    def changed_view(receipt):
        receipt["after_view"] = "0" * 64
        receipt["effects_hash"] = digest({key: receipt[key] for key in
            ("after_view", "issued_records", "candidates", "registry_state")})

    faults = [
        ("runtime-state.json", lambda value: value.update(state="researching"), "failed_terminal"),
        ("runtime-state.json", lambda value: value.update(deadline=value["deadline"] + 1), "lineage_mismatch"),
        ("run-manifest.json", lambda value: value["frozen"]["guide_entry_prefix_lineage"].update(page_id="other"),
            "lineage_mismatch"),
        (failed_path, lambda value: value["last_terminal"].update(arguments={}), "native_submission_mismatch"),
        ("sources/results/" + operation + ".json", changed_view, "source_view_changed"),
        ("sources/results/" + operation + ".json", lambda value: value.update(before_registry="0" * 64),
            "registry_chain_mismatch"),
    ]
    for index, (path, change, message) in enumerate(faults):
        with _changed(f.failed, path, change), pytest.raises(ValueError, match=message):
            load_entry_prefix(f.parent.directory, "instance-school", seed_root=tmp_path / f"bad-seed-{index}",
                predecessor_root=f.failed)

    # Accepted floor output excludes this boundary even if all native failure
    # and original-prefix proof remains present beside it.
    manifest = f.failed / "run-manifest.json"
    manifest_before = manifest.read_bytes()
    floor = f.failed / "editorial/instance-school/guide-roster-floor.json"
    floor.write_bytes((f.failed / failed_path).read_bytes())
    value = json.loads(manifest_before)
    value["artifacts"][floor.relative_to(f.failed).as_posix()] = sha256(floor.read_bytes()).hexdigest()
    manifest.write_bytes(canonical_bytes(value))
    try:
        with pytest.raises(ValueError, match="failed_terminal"):
            load_entry_prefix(f.parent.directory, "instance-school", seed_root=tmp_path / "accepted-floor-seed",
                predecessor_root=f.failed)
    finally:
        manifest.write_bytes(manifest_before)
        floor.unlink()

    seed = tmp_path / "qualified-seed"
    prefix = load_entry_prefix(f.parent.directory, "instance-school", seed_root=seed, predecessor_root=f.failed)
    assert prefix.source_records == f.prefix.source_records
    assert prefix.offered_evidence_ids == f.prefix.offered_evidence_ids
    assert len(prefix.source_segments) == len(prefix.failed_source_prefixes) == 2
    assert prefix.retry_source_leads and not any("text" in lead for lead in prefix.retry_source_leads)

    from pipeline.research.guide_delivery import packet_original_records
    from pipeline.research.inputs import load_capture_input
    from pipeline.research.stage import _offered
    from pipeline.research.tools import SourceSession

    handle = prefix.retry_source_leads[0]["available_original_handles"][0]
    read_packet = {"omitted_evidence_ids": [handle]}
    offered, documents, references = _offered(read_packet)
    assert offered == set() and packet_original_records(read_packet) == {}
    source_dir = tmp_path / "reread-sources"
    captured = load_capture_input(prefix.source_seed_path, destination_store=source_dir / "objects")
    session = SourceSession(source_dir, base_view=captured.view, bindings=captured.request.bindings, guide_v2=True)
    try:
        restore_entry_prefix(session, prefix)
        result = session.execute("reread_evidence", {"evidence_id": handle}, operation_id="retry-actual-reread",
            role="instance-school-research", offered_evidence_ids=offered, documents=documents, references=references)
        assert set(packet_original_records(result)) == {handle}
        assert json.loads((source_dir / "action-state.json").read_bytes())["attempts"] == 1
    finally:
        session.close()
    retry_id = "research-codex-reviewed-retry"
    allocation = entry_prefix_allocation(prefix, f.parent.ledger.path, child_run_id=retry_id)
    execution = f.request.execution.model_copy(update={"child_run_id": retry_id,
        "output_path": str(tmp_path / retry_id),
        "configuration": {**f.request.execution.configuration, **allocation["remaining"]}})
    request = EntryPrefixRetryRequest(parent_manifest=prefix.parent_manifest, page_id=prefix.page_id,
        prefix_sha256=prefix.snapshot_sha256, owner_approval=f.request.owner_approval,
        independent_review=f.request.independent_review, execution=execution,
        predecessor_manifest=prefix.retry_predecessor_manifest,
        predecessor_failed_source=prefix.retry_failed_source_prefix)
    roots = {**prefix.artifact_roots, "authorization": f.authorization}
    with pytest.raises(ValueError, match="independent review"):
        _validate_request(request, prefix, roots, f.parent.ledger.path, now=time.time())
    request, request_path = _save_request(f.authorization, request, "bound-retry")
    assert _validate_request(request, prefix, roots, f.parent.ledger.path, now=time.time()) == allocation
    with pytest.raises(ValueError, match="original deadline"):
        _validate_request(request.model_copy(update={"execution": execution.model_copy(update={
            "absolute_deadline_unix": execution.absolute_deadline_unix + 1})}), prefix, roots,
            f.parent.ledger.path, now=time.time())

    # The existing command must parse the v2 request and forward its explicit
    # predecessor, without a second command or any native process dispatch.
    from pipeline.research import commands, guide_entry_prefix_service

    calls = []
    monkeypatch.setattr(guide_entry_prefix_service, "execute_entry_prefix_continuation",
        lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(commands, "load_ai_settings", object)
    monkeypatch.setattr(commands, "_announce", lambda *_args: None)
    commands.research_continue_entries(request=request_path, parent_root=f.parent.directory,
        seed_root=seed, campaign_root=f.parent.campaign_root, predecessor_root=f.failed)
    assert calls[0][1]["predecessor_root"] == f.failed


def test_retry_descendant_keeps_unknown_charges_and_source_role_usage(tmp_path):
    prefix, campaign, ledger = fixture(tmp_path)
    child, _ = add_prefix_child(prefix, campaign, ledger)
    state = json.loads(campaign.read_bytes())
    state["operations"][child.name + "/one"].update(input_tokens=None, output_tokens=None,
        reserved_tokens=25, status="abandoned_unknown_charged")
    atomic_json(campaign, state)
    allocation = entry_prefix_allocation(prefix, campaign, child_run_id="retry")
    assert allocation["used_calls"] == 3
    assert allocation["used_tokens"] == 29
    assert allocation["remaining"]["source_max_actions"] == 15
    assert allocation["remaining_role_limits"]["instance-school-research"] == 11
