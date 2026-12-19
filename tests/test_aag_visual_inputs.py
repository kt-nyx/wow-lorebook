"""Explicit source-image admission never turns unknown views into observations."""
import json
from types import SimpleNamespace

import pytest
from test_visual_evidence import _acquisition

from pipeline.research.captures import CaptureStore
from pipeline.research.guide_aag_visual_inputs import (
    apply_aag_visual_inputs,
    load_aag_visual_inputs,
)
from pipeline.research.runtime import digest
from pipeline.research.visual_evidence import ImageApplicabilityV1, validate_asset_provenance


def visual_source(tmp_path, monkeypatch, *, qualified):
    acquisition, store, _ = _acquisition(tmp_path)
    asset = acquisition.acquire("File:Test.png", operation_id="input-source-test")
    frame = {"subject": {"id": "zone-test", "kind": "zone", "name": "Test Place"}}
    monkeypatch.setattr("pipeline.research.guide_aag_visual_inputs._frame", lambda basis: frame)
    seed = SimpleNamespace(basis=SimpleNamespace(metadata=SimpleNamespace(id="zone-test"),
        inventory=SimpleNamespace(depiction_key="standing")), accepted_originals={
            "ev-place": {"evidence_id": "ev-place", "text": "The fixture's identified place and opening."}})
    metadata = "metadata:" + asset.metadata_sha256 + "#/query/pages/0/revisions/0/slots/main/content"
    app = ImageApplicabilityV1(image_id=asset.id, frame_sha256=digest(frame), depiction_key="standing",
        subject="Test Place", spatial_scope="This local view only.", location_evidence_ids=["ev-place"],
        depiction_evidence_ids=[metadata], opening_evidence_ids=["ev-place"],
        status="qualified" if qualified else "unknown", reason="Scoped acquisition fixture, not a real source judgment.")
    manifest = {"schema_version": "aag_visual_input.v1", "store_path": str(store.root),
        "image_assets": [asset.model_dump(mode="json")], "image_applicabilities": [app.model_dump(mode="json")]}
    file = tmp_path / "visual-input.json"
    file.write_text(json.dumps(manifest), encoding="utf-8")
    return seed, asset, file, manifest


def test_unknown_view_remains_a_recorded_lead_without_native_capability(tmp_path, monkeypatch):
    seed, asset, file, _ = visual_source(tmp_path, monkeypatch, qualified=False)
    inputs = load_aag_visual_inputs(file, seed=seed)
    saved = {}
    run = SimpleNamespace(client=SimpleNamespace(image_input_profile=None),
        library=SimpleNamespace(store=CaptureStore(tmp_path / "destination")),
        save=lambda key, value: saved.update({key: value}))
    apply_aag_visual_inputs(run, seed, inputs)
    assert run.aag_image_assets == [] and run.aag_image_applicabilities == []
    report = saved["editorial/zone-test/aag-visual-input.json"]
    assert report["status"] == "no_qualified_source_image"
    assert report["qualified_asset_ids"] == [] and not report["observation_approval"]
    validate_asset_provenance(asset, run.library.store)


def test_qualified_view_requires_pixel_capability_and_copies_all_bound_objects(tmp_path, monkeypatch):
    seed, asset, file, _ = visual_source(tmp_path, monkeypatch, qualified=True)
    inputs = load_aag_visual_inputs(file, seed=seed)
    run = SimpleNamespace(client=SimpleNamespace(image_input_profile=None),
        library=SimpleNamespace(store=CaptureStore(tmp_path / "destination")), save=lambda *a: None)
    with pytest.raises(ValueError, match="explicit native image-input"):
        apply_aag_visual_inputs(run, seed, inputs)
    run.client.image_input_profile = "codex_image_input.v1"
    apply_aag_visual_inputs(run, seed, inputs)
    assert run.aag_image_assets == [asset]
    validate_asset_provenance(asset, run.library.store)


@pytest.mark.parametrize("fault", ["frame", "witness", "synthetic"])
def test_visual_admission_does_not_accept_labels_without_actual_proof(tmp_path, monkeypatch, fault):
    seed, _, file, value = visual_source(tmp_path, monkeypatch, qualified=True)
    if fault == "frame":
        value["image_applicabilities"][0]["frame_sha256"] = "b" * 64
    elif fault == "witness":
        value["image_applicabilities"][0]["depiction_evidence_ids"] = ["unread-unbound-source"]
    else:
        value["image_assets"][0].update(representation="synthetic", source_id="synthetic:qualification")
    file.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError):
        load_aag_visual_inputs(file, seed=seed)
