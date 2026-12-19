"""Versioned policy and local reader contracts; native/seal replay is tested independently."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    parse_correction_request_json,
)
from pipeline.research.guide_correction_runtime import (
    OriginalOwnerMapRetestPolicy,
    OriginalOwnerStoryRetestPolicy,
)
from pipeline.research.results import _verify_original_owner_story_retest
from pipeline.research.runtime import canonical_bytes, digest


def test_story_retry_requires_explicit_version_and_leaves_legacy_map_policy_shape():
    binding = GuideArtifactBinding(root_id="approval", path="owner.json", raw_sha256="1" * 64,
        canonical_payload_sha256="2" * 64)
    common = dict(owner_authorization=binding, accepted_owner_snapshot_sha256="3" * 64,
        source_bindings_sha256="4" * 64)
    old = OriginalOwnerMapRetestPolicy(**common,
        scope="original accepted complete owner; maps and derived gaps only; failed research is evidence/accounting only")
    assert set(old.model_dump()) == {"schema_version", "owner_authorization", "accepted_owner_snapshot_sha256",
        "source_bindings_sha256", "publication_approval", "scope"}
    assert old.schema_version == "original_owner_map_retest_policy.v1"
    new = OriginalOwnerStoryRetestPolicy(**common,
        scope="original accepted complete owner; source-free V3 story-group reconciliation only; failed work is evidence/accounting only")
    for change in ({"schema_version": old.schema_version}, {"scope": old.scope}, {"publication_approval": True},
                   {"source_discovery": True}):
        with pytest.raises(ValueError):
            OriginalOwnerStoryRetestPolicy.model_validate({**new.model_dump(), **change})


@pytest.fixture
def local_story_result(tmp_path):
    relative = Path("artifacts/story-guide-editorial-20261129/westfall-story-reconciliation-01/request.json")
    original = next((parent / relative for parent in Path(__file__).resolve().parents if (parent / relative).is_file()), None)
    if original is None:
        pytest.skip("Preserved real story request is absent")
    request = parse_correction_request_json(original.read_bytes())
    phase = f"editorial/{request.page_id}/correction-entry-decision.json"
    values = {"correction/source-return.json": {"schema_version": "guide_correction_source_return.v1",
        "prior_source_bindings": request.sources.model_dump(mode="json"),
        "result_reader_view_digest": request.sources.reader_view_sha256,
        "result_reader": {"view_digest": request.sources.reader_view_sha256}},
        "correction/story-group-reconciliation.json": {"schema_version": "story_group_reconciliation.v1",
            "request_sha256": digest(request.model_dump(mode="json")), "source_discovery": False,
            "parent_entries": next(role for role in request.inputs if role.role == "entries").artifacts[0].model_dump(mode="json"),
            "decision_phase": phase, "before_story_sha256": "2" * 64, "after_story_sha256": "3" * 64}, phase: {}}
    manifest = {"artifacts": {name: digest(value) for name, value in values.items()}}
    retest = {"policy_raw_sha256": "4" * 64, "original_accepted_owner_only": {
        "schema_version": "original_owner_story_retest.v2", "scope_kind": "source_free_story_group_reconciliation",
        "accepted_owner_snapshot_sha256": "5" * 64, "source_bindings_sha256": digest(request.sources.model_dump(mode="json")),
        "failed_source_authority_reused": False}}
    def save():
        for name, value in values.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(canonical_bytes(value))
    f = SimpleNamespace(root=tmp_path, request=request, values=values, manifest=manifest, retest=retest,
        report={"source_view_digest": request.sources.reader_view_sha256},
        successor=SimpleNamespace(checks=[SimpleNamespace(check="source_qualification", status="passed")],
            preserved_records=request.preserved_records), authority=SimpleNamespace(policy=SimpleNamespace(raw_sha256="4" * 64)))
    f.save = save
    f.verify = lambda: _verify_original_owner_story_retest(f.root, f.manifest, f.report, f.request,
        f.successor, f.retest, f.authority)
    save()
    return f


def test_story_retry_reader_uses_reconciliation_and_no_growth_not_a_fake_map_audit(local_story_result):
    local_story_result.verify()
    assert not any("map-source-audit" in name for name in local_story_result.manifest["artifacts"])


@pytest.mark.parametrize("defect", ["failed-source-reused", "unknown-scope", "source-binding", "source-growth",
    "missing-source-return", "missing-reconciliation", "acquired-source", "wrong-decision-phase", "changed-request",
    "preservation", "map-audit", "questions", "parent-entries"])
def test_story_retry_reader_rejects_changed_authority_or_missing_domain_proof(local_story_result, defect):
    f = local_story_result
    mode = f.retest["original_accepted_owner_only"]
    receipt = f.values["correction/story-group-reconciliation.json"]
    if defect == "failed-source-reused":
        mode["failed_source_authority_reused"] = True
    elif defect == "unknown-scope":
        mode["scope_kind"] = "all entries"
    elif defect == "source-binding":
        mode["source_bindings_sha256"] = "0" * 64
    elif defect == "source-growth":
        f.report["source_view_digest"] = "0" * 64
    elif defect == "missing-source-return":
        del f.manifest["artifacts"]["correction/source-return.json"]
    elif defect == "missing-reconciliation":
        del f.manifest["artifacts"]["correction/story-group-reconciliation.json"]
    elif defect == "acquired-source":
        receipt["source_discovery"] = True
    elif defect == "wrong-decision-phase":
        receipt["decision_phase"] = "editorial/other/decision.json"
    elif defect == "changed-request":
        receipt["request_sha256"] = "0" * 64
    elif defect == "parent-entries":
        receipt["parent_entries"] = {"unbound": "other owner"}
    elif defect == "preservation":
        f.successor.preserved_records = ()
    elif defect == "map-audit":
        f.manifest["artifacts"]["correction/map-source-audit.json"] = "0" * 64
    else:
        mutation = f.request.allowed_mutations[0].model_copy(update={"target_key": f.request.page_id, "field_name": "questions"})
        f.request = f.request.model_copy(update={"allowed_mutations": (*f.request.allowed_mutations, mutation)})
    f.save()
    with pytest.raises(ValueError):
        f.verify()
