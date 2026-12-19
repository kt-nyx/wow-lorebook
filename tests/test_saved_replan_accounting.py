"""Known saved-replan diagnostics retain charges without becoming source owners."""

from __future__ import annotations

import json
from hashlib import sha256

import pytest
from test_guide_entry_prefix_accounting import fixture

from pipeline.research.guide_entry_prefix_service import (
    _saved_replan_claim,
    entry_prefix_allocation,
)
from pipeline.research.runtime import atomic_json, digest


def diagnostic_child(tmp_path):
    prefix, campaign, ledger = fixture(tmp_path)
    manifest_path = prefix.parent_root / "run-manifest.json"
    parent = json.loads(manifest_path.read_bytes())
    parent["frozen"]["run_id"] = prefix.parent_run_id
    atomic_json(manifest_path, parent)
    prefix.parent_manifest = prefix.parent_manifest.model_copy(update={
        "raw_sha256": sha256(manifest_path.read_bytes()).hexdigest(), "canonical_payload_sha256": digest(parent)})
    run_id = "saved-replan-child"
    output = tmp_path / run_id
    active_code = {"pipeline/research/stage.py": digest("frozen-test-code")}
    preflight = {"schema_version": "saved_source_replan_preflight.v1", "parent": str(prefix.parent_root.resolve()),
        "parent_manifest": prefix.parent_manifest.model_dump(mode="json"),
        "allocation_root": str(prefix.parent_root.resolve()), "allocation_manifest": prefix.parent_manifest.model_dump(mode="json"),
        "campaign_path": str(campaign.resolve()), "page_id": prefix.page_id, "run_id": run_id, "output": str(output.resolve()),
        "configuration": {"publication_format": "guide-v2", "compare_direct": False, "author_variant": "combined",
            "codex_run_max_calls": 8, "codex_run_max_tokens": 96},
        "owner_snapshot_sha256": digest("qualified-owner"), "helper_hashes": {"helper.py": digest("reviewed-helper")},
        "active_code": active_code, "normal_discovery_run": False, "initial_research_rerun": False,
        "normal_outer_continuation_claimed": False, "publication_approval": False, "retained_basis_entries_selection": True}
    execution = {"preflight_sha256": digest(preflight), "helper_hashes": preflight["helper_hashes"],
        "absolute_deadline_unix": 12345.0, "profile": {"code_sha256": digest(active_code)}}
    review = {"approved": True, "preflight_sha256": digest(preflight)}
    claim = _saved_replan_claim(preflight, execution, review, campaign)
    directory = campaign.parent / "guide-saved-replan-admissions" / prefix.parent_manifest.raw_sha256 / prefix.page_id / run_id
    for name, value in (("preflight.json", preflight), ("execution.json", execution), ("independent-review.json", review), ("claim.json", claim)):
        atomic_json(directory / name, value)
    lineage = {"schema_version": "saved_source_replan_lineage.v1", "page_id": prefix.page_id,
        "parent_run_id": prefix.parent_run_id, "parent_manifest_raw_sha256": prefix.parent_manifest.raw_sha256,
        "allocation_root_run_id": prefix.parent_run_id, "allocation_root_manifest_raw_sha256": prefix.parent_manifest.raw_sha256,
        "preflight_sha256": digest(preflight), "execution_sha256": digest(execution),
        "accounting_claim_sha256": digest(claim), "owner_snapshot_sha256": preflight["owner_snapshot_sha256"],
        "absolute_deadline_unix": execution["absolute_deadline_unix"]}
    artifacts = {}
    for name, value in (("saved-replan-protocol.json", preflight), ("saved-replan-execution.json", execution),
                        ("saved-replan-independent-preflight.json", review)):
        atomic_json(output / name, value)
        artifacts[name] = sha256((output / name).read_bytes()).hexdigest()
    atomic_json(output / "run-manifest.json", {"frozen": {"run_id": run_id, "guide_correction_lineage": lineage,
        "configuration": preflight["configuration"], "code": active_code}, "artifacts": artifacts})
    atomic_json(output / "runtime-state.json", {"state": "incomplete", "counters": {prefix.page_id + "-research": 3}})
    atomic_json(output / "sources/action-state.json", {"attempts": 2})
    atomic_json(output / "sources/http-budget/state.json", {"attempts": 1})
    ledger.bind_shared_allocation(prefix.parent_manifest.raw_sha256, ancestor_run_id=prefix.parent_run_id,
        members=[], max_calls=10, max_tokens=100)
    assert ledger.join_shared_allocation(run_id, prefix.parent_manifest.raw_sha256)
    ledger.attach_run(run_id, max_calls=8, max_tokens=96)
    ledger.reserve(run_id, "reserved", digest("unresolved-but-charged"), "research", input_tokens=10, output_tokens=10, metadata={})
    ledger.close_run(run_id)
    return prefix, campaign, ledger, directory, output


def test_later_sibling_counts_saved_replan_unknown_reservation_roles_and_sources(tmp_path):
    prefix, campaign, _, _, _ = diagnostic_child(tmp_path)
    before = campaign.read_bytes()
    result = entry_prefix_allocation(prefix, campaign, child_run_id="next-sibling")
    assert result["used_calls"] == 3 and result["used_tokens"] == 24
    assert result["remaining"] == {"codex_run_max_calls": 7, "codex_run_max_tokens": 76,
        "source_max_actions": 14, "source_max_attempts": 7}
    assert result["remaining_role_limits"] == {"instance-school-research": 10, "instance-school-review": 10}
    assert set(result["linked_roots"]) == {"ordinary-pair", "saved-replan-child"}
    assert campaign.read_bytes() == before


@pytest.mark.parametrize("defect", ["claim", "preflight", "review", "code", "lineage", "child-preflight", "missing-claim"])
def test_arbitrary_or_changed_diagnostic_metadata_does_not_bind_ledger_members(tmp_path, defect):
    prefix, campaign, _, directory, output = diagnostic_child(tmp_path)
    if defect == "missing-claim":
        (directory / "claim.json").rename(directory / "retained-claim.json")
    else:
        path = {"claim": directory / "claim.json", "preflight": directory / "preflight.json",
            "review": directory / "independent-review.json", "code": output / "run-manifest.json",
            "lineage": output / "run-manifest.json", "child-preflight": output / "saved-replan-protocol.json"}[defect]
        value = json.loads(path.read_bytes())
        if defect == "claim":
            value["parent_manifest_sha256"] = "0" * 64
        elif defect == "preflight":
            value["owner_snapshot_sha256"] = "0" * 64
        elif defect == "review":
            value["approved"] = False
        elif defect == "code":
            value["frozen"]["code"] = {"changed": "0" * 64}
        elif defect == "lineage":
            value["frozen"]["guide_correction_lineage"]["schema_version"] = "arbitrary"
        else:
            value["normal_discovery_run"] = True
        atomic_json(path, value)
    with pytest.raises(ValueError):
        entry_prefix_allocation(prefix, campaign, child_run_id="next-sibling")


def test_changed_execution_cannot_satisfy_the_same_preflight(tmp_path):
    _, campaign, _, directory, _ = diagnostic_child(tmp_path)
    preflight = json.loads((directory / "preflight.json").read_bytes())
    execution = json.loads((directory / "execution.json").read_bytes())
    review = json.loads((directory / "independent-review.json").read_bytes())
    review_before = (directory / "independent-review.json").read_bytes()
    execution["helper_hashes"] = {"changed": "0" * 64}
    with pytest.raises(ValueError, match="exact reviewed"):
        _saved_replan_claim(preflight, execution, review, campaign)
    assert review_before == (directory / "independent-review.json").read_bytes()
