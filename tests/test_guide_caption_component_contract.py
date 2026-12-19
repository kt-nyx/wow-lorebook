"""Caption permission changes one accepted component, never its source or body."""

import pytest
from pydantic import ValidationError
from test_guide_component_work_v8 import request_v8
from test_guide_correction_contracts import correction as correction

from pipeline.research.guide_correction_contracts import (
    CaptionReturnScope,
    GuideCorrectionRequestV8,
    component_work_identity,
    parse_correction_request_json,
)
from pipeline.research.runtime import canonical_bytes, digest


def caption_request(template):
    raw = request_v8(template).model_dump(mode="json")
    ref = raw["work_scope"]["entries"]
    raw.update(owner="caption", kind="caption_return", parent_page_sha256=digest("old page"),
        allowed_mutations=[dict(target_key=template.page_id, field_name="caption")])
    raw["justification"]["required_owner"] = "caption"
    raw["adjudication"]["required_owner"] = "caption"
    raw["work_scope"] = dict(kind="caption_return", entries=ref, selection_proposal=ref,
        selection=ref, authoring=ref, prepared_draft=ref, prepared_plan=ref,
        caption_assignment=ref, prepared_caption=ref, prepared_body=ref,
        findings=[ref], finding_revisions={"caption-purpose": digest("independent finding")})
    return GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))


def test_caption_scope_is_a_strict_current_owned_component(correction):
    original = correction[0]
    request = caption_request(original)
    assert isinstance(request.work_scope, CaptionReturnScope)
    assert parse_correction_request_json(request.model_dump_json()) == request
    assert parse_correction_request_json(original.model_dump_json()) == original
    assert original.correction_ordinal == 1


@pytest.mark.parametrize("fault", ["body", "source", "owner", "page", "turns", "unhashed"])
def test_caption_permission_cannot_expand_to_other_work(correction, fault):
    raw = caption_request(correction[0]).model_dump(mode="json")
    if fault == "body":
        raw["allowed_mutations"][0]["field_name"] = "prose"
    elif fault == "source":
        raw["allowed_mutations"][0]["field_name"] = "coverage"
    elif fault == "owner":
        raw["owner"] = "selection"
    elif fault == "page":
        raw["parent_page_sha256"] = None
    elif fault == "turns":
        raw["work_scope"]["max_caption_turns"] = 3
    else:
        raw["work_scope"]["prepared_body"]["canonical_payload_sha256"] = None
    with pytest.raises(ValidationError):
        GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))


def test_caption_claim_identity_ignores_feedback_and_aliases(correction):
    request = caption_request(correction[0])
    raw = request.model_dump(mode="json")
    for name in ("prepared_caption", "prepared_body", "authoring"):
        raw["work_scope"][name] = {**raw["work_scope"][name], "root_id": "other-alias", "path": "same.json"}
    raw["work_scope"]["finding_revisions"] = {"other-review": digest("other feedback")}
    raw["work_scope"]["selection"] = {**raw["work_scope"]["selection"],
        "canonical_payload_sha256": digest("unrelated selection change")}
    changed = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    assert component_work_identity(changed) == component_work_identity(request)
    raw["work_scope"]["prepared_caption"]["canonical_payload_sha256"] = digest("new caption")
    changed = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    assert component_work_identity(changed) != component_work_identity(request)


@pytest.mark.parametrize("fault", [None, "older", "unbound_latest", "wrong_page"])
def test_explicit_caption_intake_uses_the_declared_latest_saved_pair(tmp_path, fault):
    """Metadata selector only; native/current/cold authority has separate integration proof."""
    from hashlib import sha256

    from test_guide_correction_contracts import save_binding

    from pipeline.research.guide_authoring_artifacts import (
        GuideOutputReferenceV1,
        GuidePageProgressV1,
        GuideSavedViewV1,
        SavedGuideOutputV1,
    )
    from pipeline.research.guide_correction_inputs import _require_current_caption_pair, _Root

    root = tmp_path / "declared"
    artifacts = {}

    def record(name, value):
        ref = save_binding(root, name, value).model_copy(update={"root_id": "declared"})
        artifacts[name] = ref.raw_sha256
        return ref

    marker = record("marker.json", {"metadata_only": True})
    views = {f"{faction}-{mode}": GuideSavedViewV1(json_artifact=marker, formatted=marker,
        display_sha256=digest("view")) for faction in ("alliance", "horde", "unknown")
        for mode in ("concealed", "revealed")}
    saved = []
    authoring = []
    for index in range(2):
        item = SavedGuideOutputV1(page_id="zone-other" if fault == "wrong_page" and index == 1 else "zone-grove",
            revision_key=str(index), prepared_draft=marker, page=marker,
            page_sha256=digest(index), views=views)
        saved.append(record(f"saved-{index}.json", item.model_dump(mode="json")))
        authoring.append(record(f"authoring-{index}.json", {"metadata_revision": index}))
    pairs = [GuideOutputReferenceV1(saved=s, authoring=a) for s, a in zip(saved, authoring, strict=True)]
    if fault == "unbound_latest":
        pairs[-1] = pairs[-1].model_copy(update={"authoring": None})
    progress = GuidePageProgressV1(page_id="zone-grove", saved_outputs=pairs, selected_output=pairs[0],
        latest_stage="review")
    record("progress.json", progress.model_dump(mode="json"))
    frozen = {"run_id": "metadata-selector-only"}
    (root / "run-manifest.json").write_bytes(canonical_bytes({"schema_version": "research_run.v1",
        "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": artifacts,
        "guide_page_progress": {"zone-grove": "progress.json"}}))
    before = {path: sha256(path.read_bytes()).hexdigest() for path in root.iterdir()}
    parent = _Root("declared", root)
    index = 0 if fault == "older" else 1
    if fault is None:
        assert _require_current_caption_pair(parent, "zone-grove", authoring[index], saved[index], {"declared": root})
    else:
        with pytest.raises(ValueError, match="latest_declared_output|saved_output_page_changed"):
            _require_current_caption_pair(parent, "zone-grove", authoring[index], saved[index], {"declared": root})
    assert {path: sha256(path.read_bytes()).hexdigest() for path in root.iterdir()} == before
