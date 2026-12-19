"""Literal guide source delivery, separate from handles and owner authority.

This module describes what a role received, not whether a saved producer is
trusted or a claim is true. Callers authenticate history and validate the exact
records against their bound source reader before granting factual permission.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from pipeline.contracts.models import SourcePointer
from pipeline.research.runtime import digest
from pipeline.research.wire import expand_source_records

ORIGINAL_DELIVERY_POLICY = "guide_original_delivery.v1"


def _put_original(result: dict[str, dict[str, Any]], key: str, record: dict[str, Any]) -> None:
    previous = result.get(key)
    if previous is not None:
        if previous == record:
            # Python equates 1/1.0/True, but their JSON receipt bytes differ.
            # Preserve the old last-representative rule for those cases.
            try:
                same_representation = digest(previous) == digest(record)
            except (TypeError, ValueError):
                same_representation = False
            if same_representation:
                return  # The accumulator already owns its detached original.
            result[key] = deepcopy(record)
            return
        # The ordinary source tools omit the optional pointer; some retained
        # source packets include it. Both must still carry exactly the same
        # passage and scope. Keep only a pointer actually present in an input.
        if (("pointer" in previous) == ("pointer" in record)
                or {k: v for k, v in previous.items() if k != "pointer"}
                != {k: v for k, v in record.items() if k != "pointer"}):
            raise ValueError("Conflicting delivered original: " + key)
        record = previous if "pointer" in previous else record
        SourcePointer.model_validate(record["pointer"])
        if record is previous:
            return
    result[key] = deepcopy(record)


def merge_original_records(*collections: Mapping[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for records in collections:
        for key, record in records.items():
            if key != record.get("evidence_id"):
                raise ValueError("Original delivery record address changed")
            _put_original(result, key, record)
    return result


def _collect_container_records(result: dict[str, dict[str, Any]], value: Any) -> None:
    if isinstance(value, dict) and "documents" in value:
        rows = expand_source_records(value)
    elif isinstance(value, list):
        rows = value
    else:
        raise ValueError("Original delivery needs a declared source-record container")
    for row in rows:
        if (not isinstance(row, dict)
                or not all(isinstance(row.get(key), str) for key in ("evidence_id", "document_id", "text"))
                or not row["evidence_id"] or not row["document_id"]):
            raise ValueError("Original delivery contains a reference without its original record")
        key = row["evidence_id"]
        _put_original(result, key, row)


def _collect_packet_records(result: dict[str, dict[str, Any]], packet: Mapping[str, Any]) -> None:
    for key in ("source_records", "units", "registry_evidence"):
        if key in packet:
            _collect_container_records(result, packet[key])
    orientation = packet.get("orientation")
    if isinstance(orientation, Mapping) and "units" in orientation:
        _collect_container_records(result, orientation["units"])


def packet_original_records(packet: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Read only the source containers used by guide packets/tool outputs.

    Candidate/coverage metadata, snippets, model prose, provenance and arbitrary
    nested dictionaries are not original containers. Empty original fields are
    meaningful and remain records. Compact passages expand without losing scope.
    """
    result: dict[str, dict[str, Any]] = {}
    _collect_packet_records(result, packet)
    return result


def history_original_records(history: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Read actual host/tool envelopes, never model actions or model responses."""
    result: dict[str, dict[str, Any]] = {}
    for item in history:
        value = (item.get("content") if item.get("role") == "user" else
                 item.get("output") if item.get("type") == "function_call_output" else None)
        if value is None:
            continue
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, Mapping):
            raise ValueError("Original delivery envelope must be an object")
        _collect_packet_records(result, value)
    return result


def original_delivery_receipt(records: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    checked = merge_original_records(records)
    return {"schema_version": ORIGINAL_DELIVERY_POLICY, "evidence_ids": sorted(checked),
            "records_sha256": digest([checked[key] for key in sorted(checked)])}


def validate_original_records(library: Any, records: Mapping[str, dict[str, Any]]) -> None:
    """Verify delivered values against the consumer's exact source reader."""
    for key, row in merge_original_records(records).items():
        canonical = library.record(key)
        for field, value in row.items():
            if field not in canonical:
                raise ValueError("Delivered original has an unknown source field: " + key + ":" + field)
            expected = canonical.get(field)
            if hasattr(expected, "model_dump"):
                expected = expected.model_dump(mode="json")
            if value != expected:
                raise ValueError("Delivered original differs from its source reader: " + key + ":" + field)


def phase_original_records(phase: Any) -> dict[str, dict[str, Any]]:
    """Actual delivery of a live or authenticated historical phase; no ID fallback."""
    records = getattr(phase, "actual_originals", None)
    if records is not None:
        return merge_original_records(records)
    history = getattr(phase, "delivered_history", None)
    if history is None:
        history = phase.history
    return history_original_records(history)


def phase_original_ids(phase: Any) -> set[str]:
    return set(phase_original_records(phase))
