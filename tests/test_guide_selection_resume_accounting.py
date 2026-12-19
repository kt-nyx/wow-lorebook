"""A saved-owner child and its correction retain the original two-page pool."""
import json
from hashlib import sha256

import pytest

from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
from pipeline.research.runtime import atomic_json, digest
from tests.test_guide_entry_prefix_accounting import fixture


def selection_and_correction(prefix, campaign_path, ledger, *, version="v1"):
    selected_id, corrected_id = "selection-child", "selection-correction"
    selected = prefix.parent_root.parent / selected_id
    claim = {"schema_version": "guide_selection_resume_claim.v1", "parent_manifest_sha256": prefix.parent_manifest.raw_sha256,
        "child_run_id": selected_id, "output_path": str(selected.resolve()), "request_sha256": digest("selection-request")}
    boundary = {}
    if version in {"v2", "v3", "v4"}:
        claim["schema_version"] = "guide_selection_resume_claim." + version
        boundary = {"schema_version": "guide_selection_resume_lineage." + version,
            "next_owner": "source_reconciliation" if version == "v4" else "source_coverage" if version == "v3" else "public_selection",
            "accepted_selection": {"raw_sha256": digest("accepted-selected-structure")},
            "failed_public_selection": {"raw_sha256": digest("rejected-public-decision")}}
        if version in {"v3", "v4"}:
            boundary.update(coverage_keys=["regional-invitations"], accepted_entries={"raw_sha256": digest("prior-entries")})
        if version == "v4":
            boundary.update(accepted_selection_proposal={"raw_sha256": digest("old-selector")},
                story_requiredness_keys=["retired-story"], question_relevance_keys=["obsolete-question"])
        claim.update({key: value for key, value in boundary.items() if key != "schema_version"})
    atomic_json(campaign_path.parent / "guide-selection-resume-admissions" / prefix.parent_manifest.raw_sha256 / selected_id / "claim.json", claim)
    atomic_json(selected / "run-manifest.json", {"frozen": {"run_id": selected_id, "guide_selection_resume_lineage": {
        "parent_manifest_raw_sha256": prefix.parent_manifest.raw_sha256,
        "request_sha256": claim["request_sha256"], "claim_sha256": digest(claim), **boundary}}})
    atomic_json(selected / "runtime-state.json", {"state": "incomplete", "counters": {"instance-school-research": 2}})
    atomic_json(selected / "sources/action-state.json", {"attempts": 2})
    atomic_json(selected / "sources/http-budget/state.json", {"attempts": 1})
    ledger.attach_run(selected_id, max_calls=8, max_tokens=96)
    ledger.reserve(selected_id, "selection", digest("selection"), "research", input_tokens=1, output_tokens=1, metadata={})
    ledger.settle(selected_id, "selection", input_tokens=1, output_tokens=1)
    ledger.close_run(selected_id)
    ledger.bind_shared_allocation(prefix.parent_manifest.raw_sha256, ancestor_run_id=prefix.parent_run_id,
        members=[selected_id], max_calls=10, max_tokens=100)
    selected_hash = sha256((selected / "run-manifest.json").read_bytes()).hexdigest()
    assert ledger.join_shared_allocation(corrected_id, selected_hash, authenticated_parent_run_id=selected_id)
    corrected = prefix.parent_root.parent / corrected_id
    binding = {"root_run_id": selected_id, "root_manifest_raw_sha256": selected_hash,
        "parent_run_id": selected_id, "parent_manifest_raw_sha256": selected_hash,
        "campaign_path": str(campaign_path.resolve()), "child_run_id": corrected_id,
        "output_path": str(corrected.resolve()), "request_sha256": digest("correction-request")}
    correction_claim = {"schema_version": "guide_correction_claim.v1", "binding": binding}
    claim_path = campaign_path.parent / "guide-correction-admissions/selected-correction/claim.json"
    atomic_json(claim_path, correction_claim)
    atomic_json(corrected / "run-manifest.json", {"frozen": {"run_id": corrected_id,
        "guide_correction_lineage": {**{key: binding[key] for key in (
            "root_run_id", "root_manifest_raw_sha256", "parent_run_id", "parent_manifest_raw_sha256", "request_sha256")},
            "claim_sha256": digest(correction_claim)}}})
    atomic_json(corrected / "runtime-state.json", {"state": "incomplete", "counters": {"instance-school-review": 1}})
    atomic_json(corrected / "sources/action-state.json", {"attempts": 1})
    atomic_json(corrected / "sources/http-budget/state.json", {"attempts": 2})
    ledger.attach_run(corrected_id, max_calls=7, max_tokens=94)
    # The unresolved reservation remains fully charged; no result is invented.
    ledger.reserve(corrected_id, "unknown", digest("unknown"), "review", input_tokens=10, output_tokens=10, metadata={})
    ledger.close_run(corrected_id)
    return selected, corrected, claim_path


@pytest.mark.parametrize("version", ["v1", "v2", "v3", "v4"])
def test_selection_child_descendant_and_unknown_usage_all_share_original_pool(tmp_path, version):
    prefix, campaign, ledger = fixture(tmp_path)
    _, _, _ = selection_and_correction(prefix, campaign, ledger, version=version)
    before = campaign.read_bytes()
    result = entry_prefix_allocation(prefix, campaign, child_run_id="next-child")
    assert campaign.read_bytes() == before
    assert result["used_calls"] == 4 and result["used_tokens"] == 26
    assert result["remaining"] == {"codex_run_max_calls": 6, "codex_run_max_tokens": 74,
        "source_max_actions": 13, "source_max_attempts": 5}
    assert result["remaining_role_limits"] == {"instance-school-research": 11, "instance-school-review": 9}
    assert set(result["linked_roots"]) == {"ordinary-pair", "selection-child", "selection-correction"}


def test_public_selection_child_cannot_change_its_declared_boundary(tmp_path):
    prefix, campaign, ledger = fixture(tmp_path)
    selected, _, _ = selection_and_correction(prefix, campaign, ledger, version="v2")
    value = json.loads((selected / "run-manifest.json").read_bytes())
    value["frozen"]["guide_selection_resume_lineage"]["next_owner"] = "selection"
    atomic_json(selected / "run-manifest.json", value)
    with pytest.raises(ValueError, match="public-selection continuation boundary changed"):
        entry_prefix_allocation(prefix, campaign, child_run_id="next-child")


@pytest.mark.parametrize("field", ["parent_manifest_raw_sha256", "root_manifest_raw_sha256", "request_sha256"])
def test_descendant_claim_cannot_replace_exact_parent_or_request_proof(tmp_path, field):
    prefix, campaign, ledger = fixture(tmp_path)
    _, _, path = selection_and_correction(prefix, campaign, ledger)
    value = json.loads(path.read_bytes())
    value["binding"][field] = digest("wrong")
    atomic_json(path, value)
    with pytest.raises(ValueError, match="Descendant correction allocation"):
        entry_prefix_allocation(prefix, campaign, child_run_id="next-child")


def test_unrelated_parent_does_not_opt_into_another_runs_shared_pool(tmp_path):
    prefix, _, ledger = fixture(tmp_path)
    ledger.bind_shared_allocation(prefix.parent_manifest.raw_sha256, ancestor_run_id=prefix.parent_run_id,
        members=[], max_calls=10, max_tokens=100)
    before = ledger.path.read_bytes()
    assert not ledger.join_shared_allocation("unrelated-child", digest("different-manifest"),
        authenticated_parent_run_id="unrelated-parent")
    assert ledger.path.read_bytes() == before


@pytest.mark.parametrize("field", ["next_owner", "accepted_entries", "coverage_keys"])
def test_source_coverage_child_cannot_change_its_scoped_boundary(tmp_path, field):
    prefix, campaign, ledger = fixture(tmp_path)
    selected, _, _ = selection_and_correction(prefix, campaign, ledger, version="v3")
    value = json.loads((selected / "run-manifest.json").read_bytes())
    value["frozen"]["guide_selection_resume_lineage"][field] = "changed"
    atomic_json(selected / "run-manifest.json", value)
    with pytest.raises(ValueError, match="public-selection continuation boundary changed"):
        entry_prefix_allocation(prefix, campaign, child_run_id="next-child")


@pytest.mark.parametrize("field", ["accepted_selection_proposal", "story_requiredness_keys", "question_relevance_keys"])
def test_source_editorial_child_cannot_change_its_exact_authority(tmp_path, field):
    prefix, campaign, ledger = fixture(tmp_path)
    selected, _, _ = selection_and_correction(prefix, campaign, ledger, version="v4")
    value = json.loads((selected / "run-manifest.json").read_bytes())
    value["frozen"]["guide_selection_resume_lineage"][field] = "changed"
    atomic_json(selected / "run-manifest.json", value)
    with pytest.raises(ValueError, match="public-selection continuation boundary changed"):
        entry_prefix_allocation(prefix, campaign, child_run_id="next-child")
