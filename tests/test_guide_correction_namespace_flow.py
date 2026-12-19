"""The real service carries the qualified namespace into admission and execution.

Owner/native qualification and runtime work are explicit seams; artifact binding
and ordinary admission are real. No model or durable claim is made.
"""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction, save_binding  # noqa: F401

from pipeline.research import guide_correction_contracts as contracts
from pipeline.research import guide_correction_cycle as cycle
from pipeline.research import guide_corrections as service
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes


@pytest.mark.parametrize("mode", ["modern", "legacy", "ordinary", "missing", "foreign", "changed_current", "mixed"])
def test_service_uses_one_complete_authorization_namespace(tmp_path, correction, monkeypatch, mode):  # noqa: F811
    request, snapshot, original_roots = correction
    current = tmp_path / "current-authorization"
    historical = tmp_path / "historical-authorization"
    history = tmp_path / "prior-admission"
    current.mkdir()
    old_ref = save_binding(historical, "original-proof.json", {"historical": True}).model_copy(
        update={"root_id": "authorization"})
    history_ref = save_binding(history, "claim.json", {"prior": "unchanged"}).model_copy(
        update={"root_id": "continuation-history-0-admission"})
    sidecar_alias = "authorization" if mode in {"legacy", "ordinary"} else "authorized-continuation"
    just_ref = save_binding(current, "justification.json", request.justification.model_dump(mode="json")).model_copy(
        update={"root_id": sidecar_alias})
    adj_ref = save_binding(current, "adjudication.json", request.adjudication.model_dump(mode="json")).model_copy(
        update={"root_id": "authorization" if mode == "mixed" else sidecar_alias})
    config = {**request.execution.configuration, "publication_format": "guide-v2"}
    request = request.model_copy(update={"justification_artifact": just_ref, "adjudication_artifact": adj_ref,
        "execution": request.execution.model_copy(update={"configuration": config})})
    request_path = current / "request.json"
    request_path.write_text(request.model_dump_json(), encoding="utf-8")
    authority_path = current / "authority.json"
    authority_path.write_bytes(b"{}")
    if mode == "changed_current":
        (current / "justification.json").write_bytes(b"{}")
    roots = {**original_roots, "authorization": historical, "prior-authorization": historical}
    if mode != "missing":
        roots[history_ref.root_id] = history if mode != "foreign" else current
    campaign_root = tmp_path / "campaigns"
    campaign_root.mkdir()
    campaign = {"schema_version": "codex_subscription_ledger.v1", "campaign_id": request.execution.campaign_id,
        "max_calls": request.execution.campaign_max_calls, "max_tokens": request.execution.campaign_max_tokens,
        "operations": {}, "runs": {}, "blocked": False}
    campaign_path = campaign_root / (request.execution.campaign_id + ".json")
    campaign_path.write_bytes(canonical_bytes(campaign))
    before = campaign_path.read_bytes()
    inputs = SimpleNamespace(artifact_roots=roots, correction_snapshot=lambda *a, **k: snapshot,
        raw_review=None, prepared_draft=None, protected_authoring=None, owner_inputs=None,
        source_seed_path=tmp_path / "seed/capture-input.json", parent_run_id=request.parent_run_id)
    monkeypatch.setattr(service, "load_parent_inputs", lambda *a, **k: inputs)
    monkeypatch.setattr(service.time, "time", lambda: 1000)
    monkeypatch.setattr(service, "parse_authorized_continuation_authority_json",
        lambda raw: SimpleNamespace(predecessor="original", owner_input_bundle=SimpleNamespace(
            root_id="authorized-continuation", path="owner-input-bundle.json")))
    monkeypatch.setattr(service, "authorized_continuation_roots", lambda *a, **k: {
        "authorized-continuation": current, "continuation-original-admission": history,
        "continuation-predecessor-admission": history, "continuation-predecessor-attempt": original_roots["parent"]})
    events = []
    qualified = None

    def qualify(authority, *, roots, **kwargs):
        nonlocal qualified
        assert roots["authorization"] == (current if mode == "legacy" else historical)
        assert roots["prior-authorization"] == historical
        if mode != "legacy":
            assert contracts.verify_artifact_binding(old_ref, roots).value == {"historical": True}
        contracts.verify_artifact_binding(history_ref, roots)
        events.append("qualified")
        qualified = SimpleNamespace(artifact_roots=dict(roots), authority=SimpleNamespace(
            model_dump=lambda **k: {"qualified": True}), metadata={"scope": "unchanged"})
        return qualified

    monkeypatch.setattr(service, "qualify_authorized_continuation", qualify)
    monkeypatch.setattr(cycle, "bind_authorized_continuation_snapshot", lambda value, *a, **k: value)
    actual_admit = contracts.validate_correction_request

    def admit(selected, *, roots, **kwargs):
        if mode != "ordinary":
            assert roots == qualified.artifact_roots
        result = actual_admit(selected, roots=roots, **kwargs)
        events.append("admitted")
        return result

    monkeypatch.setattr(service, "validate_correction_request", admit)
    monkeypatch.setattr(service, "prepare_entry_correction", lambda *a, **k: None)
    monkeypatch.setattr(service, "CodexCampaignLedger", lambda *a, **k: SimpleNamespace(
        join_shared_allocation=lambda *a, **k: None, summary=lambda: {"blocked": False}, close_run=lambda *a: None))
    monkeypatch.setattr(service, "CodexResearchClient", lambda *a, **k: object())
    monkeypatch.setattr(service, "CodexTokenEstimate", lambda *a: object())
    monkeypatch.setattr(service, "execution_profile", lambda client: request.execution.profile)
    monkeypatch.setattr(service, "_settings", lambda client: {})

    def claim(*args, **kwargs):
        assert kwargs["authorized_continuation"] is qualified
        assert qualified.artifact_roots["authorization"] == historical
        events.append("claim_boundary")
        return SimpleNamespace(bootstrap=lambda: object())

    monkeypatch.setattr(service, "claim_correction", claim)
    monkeypatch.setattr(service, "verify_correction_output_paths", lambda *a: None)
    monkeypatch.setattr(service, "run_lock", lambda *a: nullcontext())
    snapshots = tmp_path / "snapshot.json"
    snapshots.write_bytes(b"{}")
    monkeypatch.setattr(service, "_preparation_inputs", lambda *a, **k: SimpleNamespace(
        frozen={}, manifest_bytes=b"{}", snapshots=snapshots))
    monkeypatch.setattr(service, "finish_correction_bootstrap", lambda *a, **k: None)
    saved = {}
    monkeypatch.setattr(service, "_prepare", lambda *a, **k: SimpleNamespace(
        sources=SimpleNamespace(close=lambda: None), save=lambda name, value: saved.update({name: value})))
    monkeypatch.setattr(service, "restore_parent_inputs", lambda *a: None)
    actual_verify = contracts.verify_artifact_binding

    def verify(reference, roots):
        if "claim_boundary" in events:
            assert roots == qualified.artifact_roots
            events.append("late_archive_read")
        return actual_verify(reference, roots)

    monkeypatch.setattr(contracts, "verify_artifact_binding", verify)
    monkeypatch.setattr(service, "_execute_child", lambda *a, **k: {"complete": False})
    monkeypatch.setattr(service, "read_research_result", lambda *a: "completed service spine")
    options = {} if mode == "ordinary" else {"authorized_continuation": authority_path,
        "owner_input_bundle": current / "owner-input-bundle.json"}
    if mode == "modern":
        assert service.execute_guide_correction(request_path, tmp_path / "parent", tmp_path / "seed",
            settings=SimpleNamespace(provider_ready=True, codex_executable="unused"),
            campaign_root=campaign_root, lineage_roots=roots, **options) == "completed service spine"
        assert events == ["qualified", "admitted", "claim_boundary", "late_archive_read"]
        assert saved["correction/authorized-continuation-accounting.json"] == {"scope": "unchanged"}
    else:
        error = {"legacy": "Qualified Codex", "ordinary": "Qualified Codex", "missing": "root_unselected",
            "foreign": "artifact_missing", "changed_current": "raw_hash_mismatch",
            "mixed": "mixed_authorization_namespace"}[mode]
        with pytest.raises((ValueError, ResearchRuntimeError), match=error):
            service.execute_guide_correction(request_path, tmp_path / "parent", tmp_path / "seed",
                settings=SimpleNamespace(provider_ready=False), campaign_root=campaign_root,
                lineage_roots=roots, **options)
        assert "claim_boundary" not in events
        if mode in {"legacy", "ordinary"}:
            assert events[-1] == "admitted"
    assert campaign_path.read_bytes() == before
    assert not Path(request.execution.output_path).exists()
