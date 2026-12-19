"""Pure accounting over one synthetic two-page ancestor and real ledger totals."""
import json
from types import SimpleNamespace

import pytest

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
from pipeline.research.runtime import atomic_json, digest


def fixture(tmp_path):
    campaign_path = tmp_path / "campaigns/shared.json"
    ledger = CodexCampaignLedger(campaign_path, "shared", max_calls=100, max_tokens=10000)
    parent = tmp_path / "ordinary-pair"
    config = {"codex_run_max_calls": 10, "codex_run_max_tokens": 100,
        "source_max_actions": 20, "source_max_attempts": 10}
    atomic_json(parent / "run-manifest.json", {"frozen": {"campaign_id": "shared", "configuration": config}})
    atomic_json(parent / "runtime-state.json", {"state": "incomplete", "limits": {
        "instance-school-research": 20, "instance-school-review": 10, "zone-grove-research": 20},
        "counters": {"instance-school-research": 7, "zone-grove-research": 3}})
    atomic_json(parent / "sources/action-state.json", {"attempts": 4})
    atomic_json(parent / "sources/http-budget/state.json", {"attempts": 2})
    atomic_json(parent / "sources/acquisitions/state.json", {"attempts": 1})
    ledger.attach_run("ordinary-pair", max_calls=10, max_tokens=100)
    for key in ("one", "two"):
        ledger.reserve("ordinary-pair", key, digest(key), "research", input_tokens=1, output_tokens=1, metadata={})
        ledger.settle("ordinary-pair", key, input_tokens=1, output_tokens=1)
    ledger.close_run("ordinary-pair")
    manifest = GuideArtifactBinding(root_id="ancestor", path="run-manifest.json",
        raw_sha256=digest("exact-parent-manifest"), canonical_payload_sha256=None)
    prefix = SimpleNamespace(parent_root=parent, parent_run_id="ordinary-pair", parent_manifest=manifest,
        page_id="instance-school", campaign_id="shared")
    return prefix, campaign_path, ledger


def add_zone_child(prefix, campaign_path, ledger, *, run_id="zone-correction"):
    child = prefix.parent_root.parent / run_id
    binding = {"root_manifest_raw_sha256": prefix.parent_manifest.raw_sha256,
        "campaign_path": str(campaign_path.resolve()), "child_run_id": run_id,
        "output_path": str(child.resolve()), "request_sha256": digest("real-child-request")}
    claim = {"schema_version": "guide_correction_claim.v1", "binding": binding}
    atomic_json(campaign_path.parent / "guide-correction-admissions/first/claim.json", claim)
    atomic_json(child / "run-manifest.json", {"frozen": {"guide_correction_lineage": {
        "root_manifest_raw_sha256": prefix.parent_manifest.raw_sha256,
        "request_sha256": binding["request_sha256"], "claim_sha256": digest(claim)}}})
    atomic_json(child / "runtime-state.json", {"state": "incomplete", "counters": {"zone-grove-research": 2}})
    atomic_json(child / "sources/action-state.json", {"attempts": 3})
    atomic_json(child / "sources/http-budget/state.json", {"attempts": 1})
    ledger.attach_run(run_id, max_calls=5, max_tokens=50)
    ledger.reserve(run_id, "one", digest("zone-one"), "research", input_tokens=1, output_tokens=1, metadata={})
    ledger.settle(run_id, "one", input_tokens=1, output_tokens=1)
    ledger.close_run(run_id)
    return child


def test_original_shared_pool_subtracts_both_pages_but_keeps_role_scope(tmp_path):
    prefix, campaign, ledger = fixture(tmp_path)
    add_zone_child(prefix, campaign, ledger)
    result = entry_prefix_allocation(prefix, campaign, child_run_id="new-instance-child")
    assert result["used_calls"] == 3 and result["used_tokens"] == 6
    assert result["remaining"] == {"codex_run_max_calls": 7, "codex_run_max_tokens": 94,
        "source_max_actions": 13, "source_max_attempts": 7}
    assert result["remaining_role_limits"] == {"instance-school-research": 13, "instance-school-review": 10}
    assert set(result["linked_roots"]) == {"ordinary-pair", "zone-correction"}


def test_unknown_old_reservation_is_not_freed_by_prefix_recovery(tmp_path):
    prefix, campaign, _ = fixture(tmp_path)
    data = json.loads(campaign.read_bytes())
    data["operations"]["ordinary-pair/one"].update(input_tokens=None, output_tokens=None, reserved_tokens=40,
        status="abandoned_unknown_charged")
    atomic_json(campaign, data)
    result = entry_prefix_allocation(prefix, campaign, child_run_id="new-instance-child")
    assert result["used_tokens"] == 42 and result["remaining"]["codex_run_max_tokens"] == 58


@pytest.mark.parametrize("fault", ["active-parent", "active-linked-child", "wrong-campaign", "changed-child-proof", "unbound-group-member"])
def test_invalid_allocation_ancestry_or_activity_rejects(tmp_path, fault):
    prefix, campaign, ledger = fixture(tmp_path)
    child = add_zone_child(prefix, campaign, ledger)
    if fault in {"active-parent", "active-linked-child"}:
        path = (prefix.parent_root if fault == "active-parent" else child) / "runtime-state.json"
        value = json.loads(path.read_bytes())
        value["state"] = "researching"
        atomic_json(path, value)
    elif fault == "wrong-campaign":
        prefix.campaign_id = "another-campaign"
    elif fault == "changed-child-proof":
        path = child / "run-manifest.json"
        value = json.loads(path.read_bytes())
        value["frozen"]["guide_correction_lineage"]["claim_sha256"] = digest("changed-claim")
        atomic_json(path, value)
    else:
        ledger.bind_shared_allocation(prefix.parent_manifest.raw_sha256, ancestor_run_id="ordinary-pair",
            members=["unbound-child"], max_calls=10, max_tokens=100)
    with pytest.raises(ValueError):
        entry_prefix_allocation(prefix, campaign, child_run_id="new-instance-child")


def add_prefix_child(prefix, campaign_path, ledger):
    run_id = "earlier-instance-prefix"
    child = prefix.parent_root.parent / run_id
    claim = {"schema_version": "guide_entry_prefix_claim.v1",
        "parent_manifest_sha256": prefix.parent_manifest.raw_sha256,
        "child_run_id": run_id, "output_path": str(child.resolve()), "request_sha256": digest("prefix-request")}
    path = campaign_path.parent / "guide-entry-prefix-admissions" / prefix.parent_manifest.raw_sha256 / "instance-other/claim.json"
    atomic_json(path, claim)
    atomic_json(child / "run-manifest.json", {"frozen": {"run_id": run_id, "guide_entry_prefix_lineage": {
        "parent_manifest_raw_sha256": prefix.parent_manifest.raw_sha256,
        "request_sha256": claim["request_sha256"], "claim_sha256": digest(claim)}}})
    atomic_json(child / "runtime-state.json", {"state": "incomplete", "counters": {"instance-school-research": 2}})
    atomic_json(child / "sources/action-state.json", {"attempts": 1})
    ledger.attach_run(run_id, max_calls=5, max_tokens=50)
    ledger.reserve(run_id, "one", digest("prefix-one"), "research", input_tokens=1, output_tokens=1, metadata={})
    ledger.settle(run_id, "one", input_tokens=1, output_tokens=1)
    ledger.close_run(run_id)
    return child, path


def test_authenticated_prefix_descendant_reduces_shared_sources_and_page_roles(tmp_path):
    prefix, campaign, ledger = fixture(tmp_path)
    add_prefix_child(prefix, campaign, ledger)
    result = entry_prefix_allocation(prefix, campaign, child_run_id="new-instance-child")
    assert result["used_calls"] == 3
    assert result["remaining_role_limits"]["instance-school-research"] == 11
    assert result["remaining"]["source_max_actions"] == 15


@pytest.mark.parametrize("fault", ["wrong-basename", "redirected-runtime", "changed-claim"])
def test_prefix_descendant_cannot_redirect_or_replace_its_accounting_proof(tmp_path, fault):
    prefix, campaign, ledger = fixture(tmp_path)
    child, path = add_prefix_child(prefix, campaign, ledger)
    claim = json.loads(path.read_bytes())
    if fault == "wrong-basename":
        claim["output_path"] = str(tmp_path / "another-run")
    elif fault == "redirected-runtime":
        other = tmp_path / "other-location" / child.name
        atomic_json(other / "run-manifest.json", {"frozen": {"run_id": child.name,
            "guide_entry_prefix_lineage": {"parent_manifest_raw_sha256": prefix.parent_manifest.raw_sha256,
                "request_sha256": digest("another-request"), "claim_sha256": digest("another-claim")}}})
        atomic_json(other / "runtime-state.json", {"state": "incomplete", "counters": {}})
        claim["output_path"] = str(other)
    else:
        claim["request_sha256"] = digest("changed-request")
    atomic_json(path, claim)
    with pytest.raises(ValueError, match="Linked prefix"):
        entry_prefix_allocation(prefix, campaign, child_run_id="new-instance-child")
