"""Qualify delivered originals using the existing immutable capture resolver.

Source labels and metadata are context only. A retained passage becomes factual
evidence only when its exact delivered text resolves through its source pointer.
"""

from __future__ import annotations

import re
from hashlib import sha256
from pathlib import Path
from typing import Any

from pipeline.contracts.models import SourcePointer
from pipeline.evaluation.models import ArtifactRef, OriginalEvidence
from pipeline.research.captures import CaptureStore, SourceCaptureV1, SourceView
from pipeline.research.wire import expand_source_records


def _confined(root: Path, path: Path) -> None:
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Capture object resolves outside its declared store root")


def _safe_membership(store: CaptureStore, view: SourceView, checked: set[str]) -> None:
    """Check filesystem boundaries before invoking the owning source verifier."""
    for capture_digest in view.capture_digests:
        if capture_digest in checked:
            continue
        path = store._path("captures", capture_digest, ".json")
        _confined(store.root, path)
        capture = SourceCaptureV1.model_validate_json(path.read_bytes())
        for raw in capture.raw_object_refs:
            _confined(store.root, store._path("raw", raw, ".bin"))
        checked.add(capture_digest)
    for resolver in view.legacy_resolvers:
        _confined(store.root, store._path("raw", resolver.original_file_sha256, ".bin"))


def pointer_membership(pointer: SourcePointer, source_view: SourceView | None = None) -> SourceView:
    """Select only this pointer's immutable capture, preserving legacy wrappers.

    An unrelated later source-handle view is not a valid membership authority.
    Native capture locators identify their own exact capture; legacy locators
    additionally require their archived original-wrapper resolver.
    """
    match = re.match(r"^capture:([a-f0-9]{64})/", pointer.locator)
    if match is None:
        raise ValueError("Original evidence requires a capture-owned pointer")
    capture_digest = match.group(1)
    resolvers = tuple(
        entry for entry in source_view.legacy_resolvers
        if entry.key == (pointer.source_id, pointer.revision_id, capture_digest)
    ) if source_view is not None else ()
    membership = tuple(dict.fromkeys(entry.capture_digest for entry in resolvers)) or (capture_digest,)
    return SourceView(capture_digests=membership, legacy_resolvers=resolvers)


def verify_original_records(
    records: list[dict[str, Any]] | dict[str, Any], *, capture_store: CaptureStore,
    source_view: SourceView | None = None,
    delivery_status: str = "unknown", artifact_ref: ArtifactRef | None = None,
    strict: bool = False,
) -> tuple[OriginalEvidence, ...]:
    """Expand existing wire format and retain unavailable/unverified rows honestly.

    ``strict`` raises on a supplied pointer failing validation; normal archive
    import retains that row with a restricted failure code instead. Availability
    and verified delivery are separate properties on every returned record.
    """
    expanded = expand_source_records(records) if isinstance(records, dict) else records
    result: list[OriginalEvidence] = []
    checked_captures: set[str] = set()
    with capture_store.verification_batch():
        for record in expanded:
            if not isinstance(record, dict):
                raise ValueError("Source record must be an object")
            identity = record.get("evidence_id", record.get("id"))
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError("Source record requires its original evidence identity")
            text = record.get("text", "")
            if not isinstance(text, str):
                raise ValueError("Source record text must be a string")
            raw_pointer = record.get("source_pointer", record.get("pointer"))
            qualifiers = {key: value for key, value in record.items()
                          if key not in {"evidence_id", "id", "text", "source_pointer", "pointer"}}
            pointer = None
            verification = "unverified"
            kind = "context"
            if record.get("kind") == "unavailable":
                kind, verification = "unavailable", "unavailable"
            elif (record.get("source_provenance") == "legacy_derived_parser_observation"
                  or ("pointer_status" in record and record["pointer_status"] != "resolved")
                  or record.get("kind") == "context"):
                # Explicit original-context exclusions survive even a resolvable
                # supplied pointer. Do not convert parser interpretation to fact.
                if raw_pointer is not None:
                    qualifiers["excluded_pointer"] = raw_pointer
            elif raw_pointer is not None:
                kind = "original"
                try:
                    if isinstance(raw_pointer, dict) and raw_pointer.keys() != {
                        "source_id", "revision_id", "locator", "excerpt_hash",
                    }:
                        raise ValueError("Original pointer must retain exactly four source fields")
                    pointer = (SourcePointer.model_validate(raw_pointer.model_dump())
                               if isinstance(raw_pointer, SourcePointer)
                               else SourcePointer.model_validate(raw_pointer))
                    membership = pointer_membership(pointer, source_view)
                    _safe_membership(capture_store, membership, checked_captures)
                    original = capture_store.resolve(pointer, membership)
                    if original != text:
                        raise ValueError("Delivered source text differs from its immutable original")
                    verification = "verified"
                except (ValueError, OSError, KeyError, TypeError):
                    if strict:
                        raise
                    qualifiers["verification_error_code"] = "capture_resolution_failed"
            result.append(OriginalEvidence.model_validate({
                "id": identity, "kind": kind, "text": text,
                "text_sha256": sha256(text.encode("utf-8")).hexdigest(),
                "pointer": pointer, "verification": verification,
                "delivery_status": delivery_status, "qualifiers": qualifiers,
                "artifact_ref": artifact_ref,
            }))
    if len({item.id for item in result}) != len(result):
        raise ValueError("Repeated original evidence identity")
    return tuple(result)
