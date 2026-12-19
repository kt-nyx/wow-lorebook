"""A malformed current envelope must fail before reconstructing old research."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_guide_component_work_v8 import request_v8
from test_guide_correction_contracts import correction, save_binding  # noqa: F401

from pipeline.research import guide_corrections as service
from pipeline.research.guide_correction_contracts import (
    ComponentWorkAuthorization,
    component_work_identity,
)
from pipeline.research.runtime import canonical_bytes, digest


def envelope(tmp_path, template, *, transition=False):
    request = request_v8(template)
    current = tmp_path / "current"
    reference = request.work_scope.entries
    authority = ComponentWorkAuthorization(
        approval_id="exact-current-envelope", authorizer_id="owner", implementer_id="implementer",
        page_id=request.page_id, parent_manifest=request.parent_manifest,
        work_identity_sha256=component_work_identity(request),
        work_scope_sha256=digest(request.work_scope.model_dump(mode="json")),
        execution_sha256=digest(request.execution.model_dump(mode="json")),
        allocation_manifest=request.root_manifest, predecessor_execution_authority=reference,
        inherited_public_pairs_remaining=0, max_public_pairs=0,
        deadline=dict(kind="inherited", prior_deadline_unix=request.execution.absolute_deadline_unix),
        reason="A synthetic packaging fixture grants no execution.",
        transition=dict(kind="retry_unaccepted", prior_claim_raw_sha256=digest("claim"),
            prior_attempt_manifest=request.parent_manifest,
            prior_request_sha256=digest("request"), prior_runtime_sha256=digest("runtime"),
            diagnosis=reference) if transition else None)
    auth = save_binding(current, "authorization.json", authority.model_dump(mode="json")).model_copy(
        update={"root_id": "current"})
    justification = save_binding(current, "justification.json", request.justification.model_dump(mode="json")).model_copy(
        update={"root_id": "current"})
    adjudication = save_binding(current, "adjudication.json", request.adjudication.model_dump(mode="json")).model_copy(
        update={"root_id": "current"})
    review = save_binding(current, "review.json", {"fixture": True}).model_copy(update={"root_id": "current"})
    request = request.model_copy(update={"justification_artifact": justification,
        "adjudication_artifact": adjudication, "work_authorization": auth, "work_review": review})
    return request, current


def test_current_sidecar_rebinding_preserves_semantics_and_historical_roots(tmp_path, correction):  # noqa: F811
    old = request_v8(correction[0])
    request, current = envelope(tmp_path, correction[0])
    original = dict(correction[2])
    roots, permission = service.component_work_artifact_roots(request, current / "request.json", roots=original)
    assert roots["current"] == current.resolve()
    assert all(roots[key] == value for key, value in original.items())
    assert original == correction[2]
    assert request.justification == old.justification and request.adjudication == old.adjudication
    assert request.work_scope == old.work_scope and request.inputs == old.inputs
    assert component_work_identity(request) == component_work_identity(old)
    assert permission.execution_sha256 == digest(request.execution.model_dump(mode="json"))


@pytest.mark.parametrize("field", ["justification_artifact", "adjudication_artifact", "work_authorization", "work_review"])
def test_mixed_envelope_rejected_by_same_prepare_and_cli_helper(tmp_path, correction, field):  # noqa: F811
    request, current = envelope(tmp_path, correction[0])
    request = request.model_copy(update={field: getattr(request, field).model_copy(update={"root_id": "historical"})})
    with pytest.raises(ValueError, match="current_namespace_ambiguous"):
        service.component_work_artifact_roots(request, current / "request.json", roots={})


@pytest.mark.parametrize("location", ["roots", "lineage_roots"])
def test_current_namespace_cannot_replace_historical_directory(tmp_path, correction, location):  # noqa: F811
    request, current = envelope(tmp_path, correction[0])
    kwargs = {"roots": {}, "lineage_roots": {}}
    kwargs[location] = {"current": tmp_path / "historical"}
    with pytest.raises(ValueError, match="historical_namespace_collision"):
        service.component_work_artifact_roots(request, current / "request.json", **kwargs)


def test_early_envelope_check_defers_implicit_transition_roots_until_source_load(tmp_path, correction):  # noqa: F811
    request, current = envelope(tmp_path, correction[0], transition=True)
    service.component_work_artifact_roots(request, current / "request.json", roots={}, resolve_transitions=False)
    with pytest.raises(ValueError, match="transition_root_unselected"):
        service.component_work_artifact_roots(request, current / "request.json", roots={})
    service.component_work_artifact_roots(request, current / "request.json", roots=correction[2])


def test_transition_root_cannot_override_loaded_directory(tmp_path, correction):  # noqa: F811
    request, current = envelope(tmp_path, correction[0], transition=True)
    reference = request.work_scope.entries
    with pytest.raises(ValueError, match="transition_namespace_changed"):
        service.component_work_artifact_roots(request, current / "request.json", roots=correction[2],
            lineage_roots={reference.root_id: tmp_path / "other-history"})


def test_cli_rejects_mixed_envelope_before_loading_research_claiming_or_calling_model(tmp_path, correction, monkeypatch):  # noqa: F811
    request, current = envelope(tmp_path, correction[0])
    request = request.model_copy(update={"justification_artifact": request.justification_artifact.model_copy(
        update={"root_id": "old-current"}), "execution": request.execution.model_copy(update={
            "configuration": {**request.execution.configuration, "publication_format": "guide-v2"}})})
    path = current / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    campaign = tmp_path / "campaigns" / (request.execution.campaign_id + ".json")
    campaign.parent.mkdir()
    campaign.write_bytes(canonical_bytes(dict(schema_version="codex_subscription_ledger.v1",
        campaign_id=request.execution.campaign_id, max_calls=request.execution.campaign_max_calls,
        max_tokens=request.execution.campaign_max_tokens, blocked=False, operations={}, runs={})))
    before = campaign.read_bytes()

    def forbidden(*args, **kwargs):
        pytest.fail("Malformed launcher reached expensive research, claim or model boundary")

    from pipeline.research import guide_correction_inputs
    monkeypatch.setattr(guide_correction_inputs, "load_accepted_component_inputs", forbidden)
    monkeypatch.setattr(service, "claim_correction", forbidden)
    monkeypatch.setattr(service, "CodexResearchClient", forbidden)
    monkeypatch.setattr(service, "CodexCampaignLedger", forbidden)
    with pytest.raises(ValueError, match="current_namespace_ambiguous"):
        service.execute_guide_correction(path, tmp_path / "parent", tmp_path / "seed",
            settings=SimpleNamespace(provider_ready=True), campaign_root=campaign.parent)
    assert campaign.read_bytes() == before
    assert not Path(request.execution.output_path).exists()
