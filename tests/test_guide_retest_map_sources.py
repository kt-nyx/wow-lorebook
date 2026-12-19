"""Retest map acquisition stays on exact authorized provider tasks."""

import base64
import json
from hashlib import sha256

import httpx
import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_inputs import retained_proof_fixture

from pipeline.research.guide_correction_contracts import GuideCorrectionMutation
from pipeline.research.guide_correction_inputs import audit_retest_map_sources
from pipeline.research.guide_stories import StoryEntry
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _source_result


def map_phase(tmp_path, correction, *, action_name=None):
    old, _, _, _, action, _, quest, variant, _, _ = retained_proof_fixture(tmp_path)
    root = old.directory.parent
    journal = json.loads((old.directory / "results/offer-discovery.json").read_bytes())
    before = old.store.get_view(journal["before_view"])
    request = correction[0].model_copy(update={"affected_keys": ("route-1",), "allowed_mutations": (
        GuideCorrectionMutation(target_key="route-1", field_name="map_resolutions"),),
        "execution": correction[0].execution.model_copy(update={"output_path": str(root)})})
    frozen = {"run_id": request.execution.child_run_id, "guide_implementation_retest": {
        "schema_version": "qualified_implementation_retest.v1"}, "guide_correction_lineage": {
            "request_sha256": digest(request.model_dump(mode="json")), "page_id": request.page_id,
            "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256}}
    entry = StoryEntry(route_key="route-1", quest_key=quest.key, kind="principal", faction=variant.faction,
        giver_name=variant.giver_name, offer_variant_id=variant.id, principal_evidence_ids=variant.evidence_ids,
        reason="Selected fixture offer.", title=quest.title, call_to_action="Meet the giver.",
        safe_surface_evidence_ids=variant.evidence_ids)
    fields = {eid: {key: value for key, value in old.library.record(eid).items() if key != "pointer"}
              for eid in action.offered_evidence_ids}
    packet = {"source_records": list(fields.values()), "subject": {"id": request.page_id},
        "depiction_key": request.depiction_key, "quest_observations": [quest.model_dump(mode="json")],
        "principal_routes": [{"key": "route-1", "entry": entry.model_dump(mode="json")}]}
    source_action = {"name": action_name or action.name, "arguments": action.arguments,
        "operation_id": action.operation_id, "delivery_path": "source-deliveries/offer-discovery.json", "offered": True}
    if action_name:
        journal["request"]["name"] = action_name
        if action_name == "reread_evidence":
            source_action["arguments"] = {"evidence_id": "not-offered"}
            journal["request"]["arguments"] = source_action["arguments"]
            journal["result"] = {"status": "invalid_request", "error": "Source handle was not offered"}
            journal["result_hash"] = digest(journal["result"])
            journal["before_view"] = journal["after_view"] = old.view.digest
            journal["issued_records"] = {}
            journal["effects_hash"] = digest({key: journal[key] for key in (
                "after_view", "issued_records", "candidates", "registry_state")})
            before = old.view
        journal["fingerprint"] = digest(journal["request"])
    delivered = _source_result(journal["result"]) if "units" in journal["result"] else journal["result"]
    history = [{"role": "user", "content": canonical_bytes(packet).decode()},
        {"type": "function_call", "name": source_action["name"], "arguments": json.dumps(source_action["arguments"]), "call_id": "lookup"},
        {"type": "function_call_output", "call_id": "lookup", "output": canonical_bytes(delivered).decode()}]
    native = {"operation_id": "map-1", "host_request": {"input": history}}
    receipt = {"request_fingerprint": digest(native), "returncode": 0, "redacted": False}
    for name in ("stdout", "stderr", "final"):
        receipt[name + "_base64"] = base64.b64encode(b"synthetic completed map action").decode()
        receipt[name + "_sha256"] = sha256(b"synthetic completed map action").hexdigest()
    phase_path = f"editorial/{request.page_id}/correction-entry-maps.json"
    phase = {"header": {"subject_id": request.page_id, "model_operation_id": "map-1", "input_hashes": {
        "packet": digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None})}},
        "history": history, "payload": {}, "source_reads": [source_action],
        "offered_evidence_ids": sorted(set(fields) | {row["evidence_id"] for row in journal["result"].get("units", [])})}

    def save(path, value):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = canonical_bytes(value)
        target.write_bytes(raw)
        return sha256(raw).hexdigest()

    hashes = {"correction/request.json": save("correction/request.json", request.model_dump(mode="json")),
        phase_path: save(phase_path, phase), "source-deliveries/offer-discovery.json": save(
            "source-deliveries/offer-discovery.json", {"helper_result_digest": digest(delivered),
                "delivered_result": delivered, "delivered_result_digest": digest(delivered)})}
    save("sources/results/offer-discovery.json", journal)
    for name, value in (("codex-request.json", native), ("codex-dispatch.json", {"request_fingerprint": digest(native)}),
                        ("codex-response-receipt.json", receipt)):
        save("model-operations/map-1/" + name, value)
    save("run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": hashes})
    return old, before, {"route-1": (None, entry)}, [quest], phase_path, save


def test_map_provider_delta_uses_real_anchors_and_replay_without_network(tmp_path, correction, monkeypatch):
    session, before, pending, quests, path, _ = map_phase(tmp_path, correction)
    monkeypatch.setattr(httpx.Client, "request", lambda *a, **k: pytest.fail("Audit must never fetch"))
    audit = audit_retest_map_sources(session, phase_path=path, before_view=before, pending=pending, quests=quests)
    assert audit["authorized_routes"] == ["route-1"]
    assert len(audit["new_capture_digests"]) == 1
    assert audit["actions"][0]["matching_routes"] == ["route-1"]
    assert audit["new_source_operations_by_audit"] == 0 and not audit["owner_approval"]


def test_readonly_old_capture_action_does_not_need_new_provider_proof(tmp_path, correction):
    session, before, pending, quests, path, _ = map_phase(tmp_path, correction, action_name="reread_evidence")
    audit = audit_retest_map_sources(session, phase_path=path, before_view=before, pending=pending, quests=quests)
    assert not audit["new_capture_digests"] and audit["actions"][0]["name"] == "reread_evidence"


@pytest.mark.parametrize("defect", ["giver", "quest", "route", "wiki", "unexplained-growth"])
def test_map_audit_stops_unrelated_or_unanchored_acquisition(tmp_path, correction, defect):
    session, before, pending, quests, path, _ = map_phase(tmp_path, correction,
        action_name="capture_wiki_page" if defect == "wiki" else None)
    if defect == "giver":
        pending["route-1"][1].giver_name = "Unrelated giver"
    elif defect == "quest":
        quests[0] = quests[0].model_copy(update={"offer_variants": [], "quest_id": 999})
        pending["route-1"][1].offer_variant_id = None
    elif defect == "route":
        pending = {"unlisted": next(iter(pending.values()))}
    elif defect == "unexplained-growth":
        # A source view changed outside the selected phase's verified journals.
        session.view = session.view.model_copy(update={"interpretation_policy_version": "unlisted-policy"})
    reason = {"giver": "map_owner_baseline_changed", "quest": "map_owner_baseline_changed",
        "route": "unlisted_route", "wiki": "unrelated_acquisition",
        "unexplained-growth": "unexplained_source_growth"}[defect]
    with pytest.raises(ValueError, match="retest_map_sources_" + reason):
        audit_retest_map_sources(session, phase_path=path, before_view=before, pending=pending, quests=quests)
