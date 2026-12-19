"""Map acquisition audits consume verified source capability, not retry labels."""
import json
import os
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_correction_entries import basic
from test_guide_quest_offers import retained_session
from test_guide_stories import payload_for

from pipeline.research.captures import SourceIdentity
from pipeline.research.guide_correction_contracts import GuideCorrectionMutation
from pipeline.research.guide_correction_inputs import (
    _RETAINED_SOURCE_SEAL,
    ParentInputProblem,
    RetainedEntrySourceResult,
    _Phase,
    audit_correction_map_sources,
    audit_saved_correction_maps,
    validate_retained_map_audit_context,
)
from pipeline.research.guide_entries import EntrySourcePayload
from pipeline.research.guide_stories import StoryDecisionPayload, observe_quests
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.runtime import digest


def capability_fixture(tmp_path, correction):
    request, _, _ = correction
    library, _, _, _ = basic(tmp_path)
    sources = request.sources.model_copy(update={"reader_view_sha256": library.view_digest,
        "capture_view_sha256": library.source_view.digest})
    request = request.model_copy(update={"sources": sources})
    payload = EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[])
    proof = {"page_id": request.page_id, "parent_manifest": request.parent_manifest.model_dump(mode="json"),
        "parent_import_sha256": digest("import"), "payload_sha256": digest(payload.model_dump(mode="json")),
        "reader_view_sha256": sources.reader_view_sha256, "capture_view_sha256": sources.capture_view_sha256,
        "original_records_sha256": digest(()), "offered_evidence_ids": []}
    result = RetainedEntrySourceResult(payload, frozenset(), (), request.parent_manifest, "source-phase", {},
        digest("import"), sources.reader_view_sha256, sources.capture_view_sha256, proof, digest(proof), _RETAINED_SOURCE_SEAL)
    return request, result, library.source_view


def test_preclaim_source_capability_has_no_retry_kind_requirement(tmp_path, correction):
    request, result, view = capability_fixture(tmp_path, correction)
    # No guide_implementation_retest/development_cycle metadata or run exists.
    validate_retained_map_audit_context(request, result, before_view=view,
        registry_sha256=request.sources.registry_sha256)


@pytest.mark.parametrize("fault", ["seal", "payload", "proof", "parent", "reader", "capture", "registry"])
def test_retained_map_audit_capability_cannot_retarget_sources(tmp_path, correction, fault):
    from dataclasses import replace

    request, result, view = capability_fixture(tmp_path, correction)
    if fault == "seal":
        result = replace(result, _seal=object())
    elif fault == "payload":
        result.payload.research_notes.append("Changed after proof")
    elif fault == "proof":
        result.proof_receipt["parent_import_sha256"] = digest("altered")
    elif fault == "parent":
        request = request.model_copy(update={"parent_manifest": request.parent_manifest.model_copy(update={"raw_sha256": digest("different")})})
    elif fault == "reader":
        request = request.model_copy(update={"sources": request.sources.model_copy(update={"reader_view_sha256": digest("different")})})
    elif fault == "capture":
        view = view.model_copy(update={"interpretation_policy_version": "different"})
    registry = digest("different") if fault == "registry" else request.sources.registry_sha256
    with pytest.raises(ParentInputProblem):
        validate_retained_map_audit_context(request, result, before_view=view, registry_sha256=registry)


@pytest.mark.skipif(not os.environ.get("LOREBOOK_MAP_AUDIT_RUN"), reason="explicit immutable run archive required")
def test_actual_saved_map_audit_forbids_calls_and_preserves_archive():
    root = Path(os.environ["LOREBOOK_MAP_AUDIT_RUN"]).resolve()
    watched = {path: sha256(path.read_bytes()).hexdigest() for path in (
        root / "run-manifest.json", root / "runtime-state.json", root / "correction/request.json")}

    def forbidden(*args, **kwargs):
        pytest.fail("saved map audit attempted dispatch, fetch, claim or ledger construction")

    with patch("httpx.Client.send", forbidden), patch("httpx.AsyncClient.send", forbidden), \
            patch("pipeline.research.codex_runtime.CodexCampaignLedger.__init__", forbidden), \
            patch("pipeline.ai.codex_research_client.CodexResearchClient.__init__", forbidden), \
            patch("pipeline.research.guide_correction_runtime.claim_correction", forbidden):
        result = audit_saved_correction_maps(root)
    assert result["schema_version"] == "guide_correction_map_sources.v2"
    assert result["child_manifest_raw_sha256"] == watched[root / "run-manifest.json"]
    assert result["new_native_calls_by_audit"] == result["new_source_operations_by_audit"] == 0
    assert all(sha256(path.read_bytes()).hexdigest() == value for path, value in watched.items())


@pytest.mark.parametrize("changed_baseline", [False, True])
def test_normal_map_chain_preserves_wiki_acquisition_rights(tmp_path, correction, monkeypatch, changed_baseline):
    from pipeline.research import guide_correction_inputs as module

    request, _, _ = correction
    root = Path(request.execution.output_path)
    active, _, offered, _ = retained_session(root, [])
    before = active.view
    registry = active.registry.export_state()
    quests = observe_quests(active.library, offered)
    decisions = StoryDecisionPayload.model_validate(payload_for(quests))
    group = decisions.groups[0]
    entry = group.entries[0]
    route = "selected-map-route"
    request = request.model_copy(update={"affected_keys": (route,), "allowed_mutations": (
        GuideCorrectionMutation(target_key=route, field_name="map_resolutions"),)})
    text = "{{Infobox character|name=Local Warden|id=123}}\nThe warden waits at the village."
    capture = normalize_wikitext(text, identity=SourceIdentity(wiki_id="warcraft-en", page_id=3, revision_id=4,
        canonical_title="Local Warden", canonical_url="https://warcraft.wiki.gg/wiki/Local_Warden"),
        raw_object_hash=active.store.put_raw(text.encode()))
    active.store.put_capture(capture)
    after = before.model_copy(update={"capture_digests": (*before.capture_digests, capture.digest)})
    active.store.put_view(after)
    active._extend(after)
    args = {"candidate_handle": "observed-local-warden"}
    result = {"status": "captured", "capture_digest": capture.digest, "source_view_ref": after.digest}
    source_request = {"name": "capture_wiki_page", "arguments": args}
    journal = {"status": "completed", "request": source_request, "fingerprint": digest(source_request),
        "result": result, "result_hash": digest(result), "before_view": before.digest, "after_view": after.digest,
        "before_registry": digest(registry), "registry_state": registry, "issued_records": {}, "candidates": {}}
    journal["effects_hash"] = digest({key: journal[key] for key in ("after_view", "issued_records", "candidates", "registry_state")})
    save_binding(root, "sources/results/map-wiki.json", journal)
    save_binding(root, "correction/request.json", request.model_dump(mode="json"))
    phase_path = f"editorial/{request.page_id}/maps.json"
    artifact = {"header": {"subject_id": request.page_id}, "source_reads": [
        {"name": "capture_wiki_page", "arguments": args, "operation_id": "map-wiki", "offered": True}]}
    phase_binding = save_binding(root, phase_path, artifact)
    frozen = {"run_id": request.execution.child_run_id, "guide_correction_lineage": {
        "request_sha256": digest(request.model_dump(mode="json")), "page_id": request.page_id,
        "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256}}
    save_binding(root, "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {phase_path: phase_binding.raw_sha256,
            "correction/request.json": sha256((root / "correction/request.json").read_bytes()).hexdigest()}})
    packet = {"depiction_key": request.depiction_key, "quest_observations": [q.model_dump(mode="json") for q in quests],
        "principal_routes": [{"key": route, "entry": entry.model_dump(mode="json")}], "source_records": []}
    history = ({"type": "function_call", "call_id": "wiki", "name": "capture_wiki_page", "arguments": args},
        {"type": "function_call_output", "call_id": "wiki", "output": json.dumps(result)})

    def phase(archive, path):
        archive.read(path, manifested=True)
        return _Phase(archive, path, artifact, packet, frozenset(), history)

    monkeypatch.setattr(module, "_completed_phase", phase)
    if changed_baseline:
        quests[0].giver_text = "A different owning decision"
        with pytest.raises(ParentInputProblem, match="map_owner_baseline_changed"):
            audit_correction_map_sources(active, phase_path=phase_path, before_view=before,
                before_registry_sha256=digest(registry), pending={route: (group, entry)}, quests=quests)
    else:
        audit = audit_correction_map_sources(active, phase_path=phase_path, before_view=before,
            before_registry_sha256=digest(registry), pending={route: (group, entry)}, quests=quests)
        assert audit["new_capture_digests"] == [capture.digest]
        assert audit["actions"][0]["name"] == "capture_wiki_page"
    active.close()
