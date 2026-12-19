"""Saved section grades reopen through the existing native archive seam.

The shared fixture supplies already authenticated native calls. File manifests,
source originals, quotation checks, packet identity and saved grades stay real.
"""
import json
from types import SimpleNamespace

import pytest
from test_aag_evaluation import source_payload, style_payload
from test_guide_aag_composition import descriptive_composition

from pipeline.evaluation.aag import AagSourceAssessment, AagStyleAssessment
from pipeline.research.guide_aag_review import (
    PreparedAagReview,
    authenticate_prepared_aag_review,
    review_at_a_glance,
)
from pipeline.research.guide_delivery import original_delivery_receipt, packet_original_records
from pipeline.research.guide_owner_inputs import _current_root
from pipeline.research.runtime import canonical_bytes, digest


def test_stored_section_judgments_reopen_with_exact_native_requests_and_reject_forged_origin(tmp_path, monkeypatch):
    f, brief, caption, _, _ = descriptive_composition(tmp_path, monkeypatch)
    run = f.run
    fallback = run.phase
    terminals = {AagSourceAssessment: "submit_aag_source_review", AagStyleAssessment: "submit_aag_style_review"}

    def phase(page, name, role, model, instruction, packet, **kwargs):
        if model not in terminals:
            return fallback(page, name, role, model, instruction, packet, **kwargs)
        if model is AagSourceAssessment:
            eid, quote = next(iter(packet["writer_excerpt_texts"].items()))
            raw = source_payload(packet["public_caption"]["text"], eid=eid, quote=quote)
            raw["context_sha256"] = packet["context_sha256"]
        else:
            raw = style_payload(packet["caption"]["text"])
        payload = model.model_validate(raw)
        records = packet_original_records(packet)
        kwargs["semantic_validator"](payload, set(records))
        history = [{"role": "user", "content": canonical_bytes(packet).decode()}]
        path, operation = f"editorial/{page}/{name}.json", f"{page}-{name}-native"
        artifact = {"header": {"schema_version": model.__name__ + ".v1", "subject_id": page,
            "created_at": "2026-12-03T23:01:00+00:00", "model_operation_id": operation,
            "input_hashes": {"packet": digest({"packet": packet, "prior_history": None,
                "authorized_registry_corrections": None})}}, "payload": payload.model_dump(mode="json"),
            "history": history, "source_reads": [], "offered_evidence_ids": sorted(records),
            "original_delivery": original_delivery_receipt(records)}
        run.save(path, artifact)
        result = SimpleNamespace(payload=payload, actual_originals=records, history=history,
            delivered_history=tuple(history), artifact=artifact, packet=packet, path=path,
            artifact_path=path, operation_id=operation, root=_current_root(run))
        f.base.phases[path] = result
        return result

    run.phase = phase
    from pipeline.research import guide_owner_inputs
    original_action = guide_owner_inputs.authenticated_native_action

    def native_action(root, operation, history):
        for item in f.base.phases.values():
            if item.artifact["header"].get("model_operation_id") == operation:
                schema = item.artifact["header"]["schema_version"]
                terminal = next((terminal for model, terminal in terminals.items()
                    if schema == model.__name__ + ".v1"), None)
                if terminal:
                    assert item.artifact["history"] == list(history)
                    return {"name": terminal, "arguments": item.artifact["payload"]}, list(history)
        return original_action(root, operation, history)

    monkeypatch.setattr(guide_owner_inputs, "authenticated_native_action", native_action)
    review = review_at_a_glance(run, caption=caption, package=caption.package, brief=brief, max_turns=1)
    path = f"editorial/{brief.page_id}/aag-saved-section-review.json"
    run.save(path, review.model_dump(mode="json"))
    root = _current_root(run)
    raw = root.read(path, manifested=True)[0]
    loaded = PreparedAagReview.model_validate_json(canonical_bytes(raw))
    authenticate_prepared_aag_review(loaded, caption=caption, package=caption.package, brief=brief,
        root=root, library=run.library)
    assert loaded == review and loaded.passed
    changed = json.loads(loaded.model_dump_json())
    changed["source_review"]["producer"]["operation_id"] = "forged-native-operation"
    changed["review_sha256"] = digest({k: v for k, v in changed.items() if k != "review_sha256"})
    with pytest.raises(ValueError):
        authenticate_prepared_aag_review(PreparedAagReview.model_validate(changed), caption=caption,
            package=caption.package, brief=brief, root=root, library=run.library)
