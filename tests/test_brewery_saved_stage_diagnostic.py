"""Artifact-only admission preserves original scope and starts a fresh floor."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.research.guide_entries import EntrySourcePayload
from pipeline.research.models import validate_evidence_references


@pytest.fixture
def diagnostic():
    path = Path(__file__).parents[1] / "artifacts/handoff-repair-20261124/brewery_saved_stage.py"
    spec = importlib.util.spec_from_file_location("brewery_saved_stage", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def original(eid="ev-old", text="An exact original."):
    return {"evidence_id": eid, "document_id": "doc-one", "text": text}


def test_only_actual_source_envelopes_supply_new_packet_records(diagnostic):
    real = original()
    history = [{"role": "user", "content": json.dumps({"source_records": [real]})},
        {"type": "function_call", "name": "submit_roster_floor", "arguments": json.dumps({
            "source_records": [original("ev-invented", "A provisional model assertion.")]})}]
    assert diagnostic.delivered_rows(history) == {"ev-old": real}
    history.append({"type": "function_call_output", "output": json.dumps({"units": [real]})})
    assert diagnostic.delivered_rows(history) == {"ev-old": real}


def test_conflicting_duplicate_original_is_rejected(diagnostic):
    history = [{"role": "user", "content": json.dumps({"source_records": [original()]})},
        {"type": "function_call_output", "output": json.dumps({"units": [original(text="Different text.")]})}]
    with pytest.raises(ValueError, match="Conflicting"):
        diagnostic.delivered_rows(history)


@pytest.mark.parametrize("fault", [None, "frame", "old_payload_uses_new_pool", "source_twice"])
def test_source_admission_uses_original_delivery_before_downstream_augmentation(tmp_path, diagnostic, fault):
    body = {"subject": {"id": diagnostic.PAGE}, "prior_source_questions": []}
    payload = EntrySourcePayload(coverage_evidence_ids=["ev-new" if fault == "old_payload_uses_new_pool" else "ev-old"],
        questions=[], research_notes=[])
    admission = {"input_frame": body, "payload": payload.model_dump(mode="json"), "offered_evidence_ids": ["ev-old"],
        "model_operation_imported": False, "model_dispatch_performed": False}
    (tmp_path / "entry-source-admission.json").write_text(json.dumps(admission))
    (tmp_path / "floor-records.json").write_text(json.dumps([original(), original("ev-new")]))
    seen, saved = [], {}

    def validate(model, value, ids, refs):
        result = model.model_validate(value)
        validate_evidence_references(result, ids)
        return result

    run = SimpleNamespace(validate=validate, save=lambda name, value: saved.update({name: value}))
    proxy = diagnostic.SavedEntrySourceRun(run, tmp_path)
    packet = {**body, "subject": {"id": "wrong"}} if fault == "frame" else body

    def phase():
        return proxy.phase(diagnostic.PAGE, "guide-entry-sources", diagnostic.PAGE + "-research", EntrySourcePayload,
            "source instructions", packet, terminal="submit_entry_sources", semantic_validator=lambda value, ids: seen.append(ids))

    if fault in {"frame", "old_payload_uses_new_pool"}:
        with pytest.raises(ValueError):
            phase()
        assert not saved and not seen
    else:
        result = phase()
        assert seen == [{"ev-old"}]
        assert result.offered == {"ev-old", "ev-new"}
        receipt = saved[result.artifact_path]
        assert receipt["pool_requires_fresh_model_delivery"] is True
        assert receipt["offered_evidence_ids"] == ["ev-old"]
        assert not receipt["model_operation_imported"] and not receipt["model_dispatch_performed"]
        if fault == "source_twice":
            with pytest.raises(ValueError, match="once"):
                phase()


def test_preparation_create_only_preserves_existing_bytes(tmp_path, diagnostic):
    path = tmp_path / "exact.json"
    first = diagnostic.create_only(path, {"retained": True})
    assert diagnostic.create_only(path, {"retained": True}) == first
    with pytest.raises(ValueError, match="Retain"):
        diagnostic.create_only(path, {"changed": True})
    assert json.loads(path.read_bytes()) == {"retained": True}
