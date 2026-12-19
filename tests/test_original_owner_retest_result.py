"""Local result checks against real saved receipts, without changing that run.

These are reader tests, not admission/owner seals. The actual complete cold
owner qualification is recorded separately; legacy admission tests remain.
"""

from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.research.results import _verify_correction_result
from pipeline.research.runtime import canonical_bytes, digest


@pytest.fixture
def local_result(tmp_path):
    relative = "artifacts/runs/research-codex-story-guide-editorial-20261130-wpl-maps-original-owner-retest-02"
    original = next((parent / relative for parent in Path(__file__).resolve().parents
                     if (parent / relative).is_dir()), None)
    if original is None:
        pytest.skip("The preserved real original-owner retest is not present in this checkout")
    manifest = json.loads((original / "run-manifest.json").read_bytes())
    report = json.loads((original / "guide-report.json").read_bytes())
    successor = json.loads((original / "correction/successor.json").read_bytes())
    names = {"correction/request.json", "correction/decision-context.json", "correction/successor.json",
        "guide-report.json", "correction/implementation-retest-authority.json",
        "correction/implementation-retest-accounting.json"}
    bindings = [*successor["source_additions"], *successor["reuse_receipts"], *successor["output_artifacts"],
        *(check["artifact"] for check in successor["checks"] if check["artifact"] is not None)]
    names.update(binding["path"] for binding in bindings)
    audit = json.loads((original / "correction/map-source-audit.json").read_bytes())
    names.add(audit["phase"]["path"])
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((original / name).read_bytes())
    return SimpleNamespace(root=tmp_path, manifest=deepcopy(manifest), report=deepcopy(report))


def _rewrite(result, name, value):
    """Rehash the local reader fixture so semantic checks must catch the change."""
    raw = canonical_bytes(value)
    (result.root / name).write_bytes(raw)
    result.manifest["artifacts"][name] = sha256(raw).hexdigest()
    successor_path = result.root / "correction/successor.json"
    successor = json.loads(successor_path.read_bytes())
    for binding in successor["reuse_receipts"]:
        if binding["path"] == name:
            binding.update(raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=digest(value))
    raw = canonical_bytes(successor)
    successor_path.write_bytes(raw)
    result.manifest["artifacts"]["correction/successor.json"] = sha256(raw).hexdigest()


def test_actual_original_owner_route_keeps_the_saved_failed_grade(local_result):
    assert local_result.report["complete"] is False
    _verify_correction_result(local_result.root, local_result.manifest, local_result.report)
    assert local_result.report["complete"] is False
    assert local_result.report["status"] == "incomplete"


@pytest.mark.parametrize("change", ["reused", "source_binding", "policy_binding", "extra_marker", "legacy"])
def test_rehashed_source_policy_changes_are_rejected(local_result, change):
    retest = local_result.manifest["frozen"]["guide_implementation_retest"]
    mode = retest["original_accepted_owner_only"]
    if change == "reused":
        mode["failed_source_authority_reused"] = True
    elif change == "source_binding":
        mode["source_bindings_sha256"] = "0" * 64
    elif change == "policy_binding":
        retest["policy_raw_sha256"] = "0" * 64
    elif change == "extra_marker":
        mode["unscoped_research"] = True
    else:
        del retest["original_accepted_owner_only"]
    _rewrite(local_result, "correction/implementation-retest-accounting.json", retest)
    expected = "qualified source reuse receipt" if change == "legacy" else "source policy changed"
    with pytest.raises(ValueError, match=expected):
        _verify_correction_result(local_result.root, local_result.manifest, local_result.report)


def test_rehashed_fresh_audit_cannot_change_the_authorized_routes(local_result):
    path = "correction/map-source-audit.json"
    audit = json.loads((local_result.root / path).read_bytes())
    audit["authorized_routes"] = ["unrelated-route"]
    _rewrite(local_result, path, audit)
    with pytest.raises(ValueError, match="fresh map source audit changed"):
        _verify_correction_result(local_result.root, local_result.manifest, local_result.report)
