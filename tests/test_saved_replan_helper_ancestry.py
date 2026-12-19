"""Pure ancestry checks grant no source or owner capability."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.runtime import atomic_json, digest


@pytest.fixture
def helper(tmp_path):
    checkout = Path(__file__).resolve().parents[1]
    path = checkout / "artifacts/story-guide-editorial-20261129/wpl-replan-execution-01/replan.py"
    if not path.is_file():
        path = checkout.parent / "wpl-replan-execution-01/replan.py"
    if not path.is_file():
        pytest.skip("Task-local saved-replan helper is an optional diagnostic artifact")
    spec = importlib.util.spec_from_file_location("saved_replan_helper_ancestry_test", path)
    module = importlib.util.module_from_spec(spec)
    previous_path = list(sys.path)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = previous_path
    module.ROOT = tmp_path
    return module


def root(tmp_path, name, **lineage):
    path = tmp_path / "artifacts/runs" / name
    frozen = {"run_id": name, "campaign_id": "accounting-only-test", **lineage}
    atomic_json(path / "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {}})
    return _Root(name, path)


def ancestry(tmp_path):
    ancestor = root(tmp_path, "original-pair")
    selected = root(tmp_path, "selection-child", guide_selection_resume_lineage={
        "schema_version": "guide_selection_resume_lineage.v1", "parent_run_id": "original-pair",
        "parent_manifest_raw_sha256": ancestor.manifest_binding.raw_sha256})
    corrected = root(tmp_path, "correction-child", guide_correction_lineage={
        "schema_version": "guide_correction_lineage.v1", "root_run_id": "selection-child",
        "root_manifest_raw_sha256": selected.manifest_binding.raw_sha256})
    paths = {item.root_id: item.path for item in (ancestor, selected, corrected)}
    return ancestor, selected, corrected, paths


@pytest.mark.parametrize("current_kind", ["ordinary", "selected", "corrected"])
def test_known_actual_manifests_reach_original_allocation(helper, tmp_path, current_kind):
    ancestor, selected, corrected, paths = ancestry(tmp_path)
    current = {"ordinary": ancestor, "selected": selected, "corrected": corrected}[current_kind]
    helper.verify_allocation_ancestry(current=current, ancestor=ancestor, qualified_roots=paths,
        campaign_id="accounting-only-test")


@pytest.mark.parametrize("defect", ["unqualified-path", "unknown-lineage", "wrong-hash", "campaign"])
def test_unrecognized_or_changed_ancestry_is_not_a_budget_route(helper, tmp_path, defect):
    ancestor, _, current, paths = ancestry(tmp_path)
    if defect == "unqualified-path":
        paths.pop("selection-child")
    elif defect == "unknown-lineage":
        current = root(tmp_path, "unknown-child", guide_correction_lineage={
            "schema_version": "arbitrary", "root_run_id": "original-pair",
            "root_manifest_raw_sha256": ancestor.manifest_binding.raw_sha256})
        paths[current.root_id] = current.path
    elif defect == "wrong-hash":
        current = root(tmp_path, "changed-child", guide_selection_resume_lineage={
            "schema_version": "guide_selection_resume_lineage.v1", "parent_run_id": "original-pair",
            "parent_manifest_raw_sha256": "0" * 64})
        paths[current.root_id] = current.path
    with pytest.raises(ValueError):
        helper.verify_allocation_ancestry(current=current, ancestor=ancestor, qualified_roots=paths,
            campaign_id="other" if defect == "campaign" else "accounting-only-test")
