"""Checked continuation uses actual delivery, never hidden issued originals."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from pipeline.research.runtime import digest
from pipeline.research.stage import _source_result

HERE = Path(__file__).parents[1] / "artifacts/guide-implementation/stage5/full-guide-inputs"


@pytest.fixture
def extension(monkeypatch):
    monkeypatch.syspath_prepend(str(HERE))
    spec = importlib.util.spec_from_file_location("saved_pilot27_extension_test", HERE / "saved_pilot27_checkpoint_v3.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def delivery_case():
    packet = {"subject": {"id": "zone-synthetic"}, "units": [
        {"evidence_id": "ev-delivered", "document_id": "doc-original", "text": "Delivered original."}]}
    helper = {"units": [{"evidence_id": "ev-issued-only", "document_id": "doc-other", "text": "Undelivered original."}]}
    result = {"status": "invalid_request", "original_text_offered": False}
    delivery = {"helper_result_digest": digest(_source_result(helper)), "delivered_result": result,
        "delivered_result_digest": digest(result), "original_evidence_offered": False}
    action = {"operation_id": "original-action", "delivery_path": "source-deliveries/original.json"}
    artifact = {"history": [{"role": "user", "content": json.dumps(packet)}],
        "header": {"input_hashes": {"packet": digest({"packet": packet, "prior_history": None,
            "authorized_registry_corrections": None})}}, "source_reads": [action],
        "offered_evidence_ids": ["ev-delivered"]}
    return packet, artifact, {"original-action": {"result": helper}}, {action["delivery_path"]: delivery}


def test_issued_but_undisplayed_source_does_not_enter_saved_phase_authority(extension):
    packet, artifact, receipts, deliveries = delivery_case()
    actual, offered, _docs, _refs = extension.phase_delivery(artifact, receipts, deliveries)
    assert actual == packet and offered == {"ev-delivered"}


@pytest.mark.parametrize("fault", ["forged-delivery", "unoffered-proof"])
def test_changed_delivery_or_claimed_hidden_evidence_rejects(extension, fault):
    _packet, artifact, receipts, deliveries = delivery_case()
    if fault == "forged-delivery":
        delivery = next(iter(deliveries.values()))
        delivery["delivered_result"] = receipts["original-action"]["result"]
        delivery["delivered_result_digest"] = digest(delivery["delivered_result"])
    else:
        artifact["offered_evidence_ids"].append("ev-issued-only")
    with pytest.raises(ValueError, match="undisplayed|actual delivered"):
        extension.phase_delivery(artifact, receipts, deliveries)


def test_absent_completed_data_blocks_without_dispatch_fallback(extension):
    with pytest.raises(ValueError, match="absent; do not redispatch"):
        extension.admitted_phase({"admissions": {}}, "zone-synthetic", "diagnostic-start-sources")
