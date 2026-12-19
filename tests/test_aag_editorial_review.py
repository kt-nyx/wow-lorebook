"""New review proof stays selected; old authenticated packet recipes stay frozen."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_aag_evaluation import CONTEXT, TEXT, source_payload, visible
from test_guide_aag_editorial_text import editorial_inputs

from pipeline.evaluation.aag import (
    AAG_EDITORIAL_REVIEW_SHA256,
    AagSourceAssessmentV2,
    validate_source_assessment,
)
from pipeline.research.guide_aag_caption import draft_aag_caption
from pipeline.research.guide_aag_review import source_review_packet, style_review_packet


def visual_assessment():
    value = source_payload()
    value.update(schema_version="aag_source_assessment.v2", profile_sha256=AAG_EDITORIAL_REVIEW_SHA256)
    warrant = {"kind": "visual", "ref_id": "view-one", "image_ids": ["image-one"]}
    for gate in value["gates"]:
        gate.update(correction_owner=None, warrants=[visible(), warrant])
    value["assertions"][0]["warrants"] = [visible(), warrant]
    return AagSourceAssessmentV2.model_validate(value)


def test_visual_support_requires_the_exact_selected_observation_and_image_ids():
    row = {"id": "view-one", "image_ids": ["image-one"], "text": "A visible woodland."}
    value = visual_assessment()
    kwargs = {"text": TEXT, "context_sha256": CONTEXT, "sources": {}, "writer_sources": {},
        "visual_observations": {row["id"]: row}, "writer_visual_observations": {row["id"]: row}}
    validate_source_assessment(value, **kwargs)
    with pytest.raises(ValueError, match="writer-delivered"):
        validate_source_assessment(value, **{**kwargs, "writer_visual_observations": {}})
    changed = deepcopy(row)
    changed["image_ids"] = ["different-image"]
    with pytest.raises(ValueError, match="exact checked image"):
        validate_source_assessment(value, **{**kwargs, "visual_observations": {row["id"]: changed}})


def test_nonpassing_source_gate_requires_root_cause_owner():
    value = visual_assessment().model_dump(mode="json")
    value["gates"][0].update(state="not_evaluable", correction_owner=None)
    with pytest.raises(ValueError, match="explicit correction owner"):
        AagSourceAssessmentV2.model_validate(value)


def test_new_source_packet_selects_approved_material_and_style_stays_text_only():
    runner, package, brief = editorial_inputs()
    caption = draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
    source = source_review_packet(caption=caption, package=package, brief=brief, library=runner.library)
    assert source["profile_sha256"] == AAG_EDITORIAL_REVIEW_SHA256
    assert [n["key"] for n in source["accepted_notes"]] == ["woodland"]
    assert all("bronze bell" not in text and "red banner" not in text for text in source["writer_excerpt_texts"].values())
    style = style_review_packet(text=caption.result.text, page_name=package.page_name, page_kind=package.page_kind,
        profile_sha256=AAG_EDITORIAL_REVIEW_SHA256)
    assert not {"source_records", "accepted_notes", "orientation", "checked_frame", "writer_brief"} & style.keys()


def test_relocated_review_reopens_pixels_at_physical_root_without_changing_identity(tmp_path, monkeypatch):
    from pipeline.research import guide_aag_review as module

    physical, identity = tmp_path / "moved", tmp_path / "old-location"
    calls = []
    root = SimpleNamespace(identity_path=identity, physical_path=physical)
    record = SimpleNamespace(payload=None, producer=SimpleNamespace(operation_id="source-operation"))
    review = SimpleNamespace(source_review=record, style_review=record, profile_sha256=AAG_EDITORIAL_REVIEW_SHA256)
    package = SimpleNamespace(page_id="zone-fiction", page_name="Fiction", page_kind="zone")
    monkeypatch.setattr(module, "validate_prepared_aag_review", lambda *a, **kw: None)
    monkeypatch.setattr(module, "source_review_packet", lambda **kw: {"image_assets": [{"id": "image", "bytes_sha256": "a" * 64}]})
    monkeypatch.setattr(module, "authenticate_aag_phase", lambda *a, **kw:
        SimpleNamespace(artifact={"header": {"subject_id": package.page_id}}))

    def delivery(directory, operation):
        calls.append((directory, operation))
        return SimpleNamespace(attachments=[SimpleNamespace(asset_id="image", bytes_sha256="a" * 64)])

    monkeypatch.setattr("pipeline.research.visual_evidence.image_delivery_from_operation", delivery)
    module.authenticate_prepared_aag_review(review, caption=SimpleNamespace(result=SimpleNamespace(text="A caption.")),
        package=package, brief=None, root=root, library=None)
    assert calls == [(physical, "source-operation")]
    assert root.identity_path == identity
