"""Read-only, phase-bounded recovery of immutable source identities.

This module restores metadata, never the journal's issued passage population.
The selected request remains the authority for what a reviewer actually read.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from pipeline.evaluation.models import ArtifactRef, OriginalEvidence
from pipeline.research.capture_library import CaptureBinding, reader_view_digest
from pipeline.research.captures import SourceView
from pipeline.research.runtime import canonical_bytes, digest


class SourceHeaderProblem(ValueError):
    """Stable provenance failure code, safe to retain without source text."""


@dataclass(frozen=True)
class PhaseDocuments:
    documents: dict[str, Any]
    source_view: SourceView
    reader_view_digest: str
    artifact_refs: tuple[ArtifactRef, ...]
    header_origins: dict[str, Any]
    diagnostic_codes: tuple[str, ...] = ()
    delivered_result_digests: frozenset[str] = frozenset()


def _view(archive: Any, key: str) -> SourceView:
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
        raise SourceHeaderProblem("source_view_reference_invalid")
    value, _ = archive.read(f"sources/objects/views/{key[:2]}/{key}.json")
    view = SourceView.model_validate_json(canonical_bytes(value))
    if view.digest != key:
        raise SourceHeaderProblem("source_view_binding_mismatch")
    return view


def _headers(archive: Any, view: SourceView, supplied: dict[str, Any], *,
             bindings: dict[str, Any], captures: dict[str, Any]) -> dict[str, Any]:
    """Check full identities, including conflicting shortened document handles."""
    headers = deepcopy(supplied)
    for key in view.capture_digests:
        if key not in captures:
            value, _ = archive.read(f"sources/objects/captures/{key[:2]}/{key}.json")
            # The final original resolver checks retained raw object integrity.
            from pipeline.research.captures import SourceCaptureV1

            captures[key] = SourceCaptureV1.model_validate_json(canonical_bytes(value))
        cap = captures[key]
        if cap.digest != key:
            raise SourceHeaderProblem("source_capture_binding_mismatch")
        document = "doc-" + key[:12]
        expected = {"capture_digest": key, "source_id": cap.identity.source_id,
                    "revision_id": cap.identity.revision_key}
        owners = [name for name, header in headers.items() if header.get("capture_digest") == key]
        # Saved wrappers retain their own exact document handle. Newly acquired
        # native captures use the generation library's deterministic handle.
        name = owners[0] if len(owners) == 1 else document
        if len(owners) > 1:
            raise SourceHeaderProblem("source_document_owner_conflict")
        existing = headers.get(name)
        if existing is not None and any(existing.get(k) != v for k, v in expected.items()):
            raise SourceHeaderProblem("source_document_owner_conflict")
        headers[name] = {**(existing or {}), **expected}
        if key not in bindings:
            if cap.acquisition_format == "legacy_snapshot":
                wrapper = json.loads(next(field.text for field in cap.fields
                                          if field.id == "legacy:original_wrapper"))
                binding = CaptureBinding(project_page_id=wrapper.get("entity_id"),
                    source_role=wrapper.get("auxiliary_role") or "primary",
                    entity_type=wrapper.get("entity_type"), parent_zone_id=wrapper.get("parent_zone_id") or None)
            else:
                binding = CaptureBinding()
            bindings[key] = binding.model_dump(mode="json")
    if any(header.get("capture_digest") not in view.capture_digests for header in headers.values()):
        raise SourceHeaderProblem("source_header_outside_phase_view")
    if set(bindings) != set(view.capture_digests):
        raise SourceHeaderProblem("source_binding_outside_phase_view")
    return headers


def _receipt(archive: Any, action: dict[str, Any]) -> tuple[dict[str, Any], ArtifactRef]:
    operation = action["operation_id"]
    if not isinstance(operation, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", operation):
        raise SourceHeaderProblem("source_operation_invalid")
    receipt, ref = archive.read(f"sources/results/{operation}.json")
    request = receipt["request"]
    if (receipt.get("schema_version") != "source_tool_result.v1" or receipt.get("status") != "completed"
            or request.get("name") != action["name"] or request.get("arguments") != action["arguments"]
            or receipt.get("fingerprint") != digest(request)
            or receipt.get("result_hash") != digest(receipt["result"])
            or receipt.get("effects_hash") != digest({key: receipt[key] for key in
                ("after_view", "issued_records", "candidates", "registry_state")})):
        raise SourceHeaderProblem("source_action_binding_mismatch")
    return receipt, ref


def _delivery(archive: Any, action: dict[str, Any], receipt: dict[str, Any]) -> str:
    if action.get("delivery_path"):
        from pipeline.research.stage import _source_result

        # The source journal retains pointer-bearing rows. The current phase
        # dispatcher losslessly packs those rows before it records its helper
        # digest. Older deliveries used the journal layout directly. Both
        # layouts must derive exactly from this already authenticated journal;
        # neither can supply additional facts or replace the actual delivery.
        helper_digests = {receipt["result_hash"]}
        if "units" in receipt["result"]:
            helper_digests.add(digest(_source_result(receipt["result"])))
        delivery, _ = archive.read(action["delivery_path"], manifested=True)
        if (action["delivery_path"] != f"source-deliveries/{action['operation_id']}.json"
                or delivery.get("helper_result_digest") not in helper_digests
                or delivery.get("delivered_result_digest") != digest(delivery["delivered_result"])):
            raise SourceHeaderProblem("source_delivery_binding_mismatch")
        return digest(delivery["delivered_result"])
    return digest(receipt["result"])


def resolve_phase_documents(archive: Any, phase: dict[str, Any]) -> PhaseDocuments:
    """Prefer an exact saved reader snapshot; otherwise replay admitted actions.

    Every action comes from a hash-verified completed phase in this archive.
    Mutation order comes from the immutable before/after view chain. We stop
    at the required reader view, even if later receipts exist on disk.
    """
    hashes = phase["header"]["input_hashes"]
    required = hashes.get("source_view")
    if hashes.get("configuration") != archive.manifest["frozen_digest"]:
        raise SourceHeaderProblem("source_phase_configuration_mismatch")
    base = None
    captures: dict[str, Any] = {}
    for path in ("checkpoint-source-view.json", "source-view.json"):
        if path not in archive.manifest["artifacts"]:
            continue
        snapshot, ref = archive.read(path, manifested=True)
        view = _view(archive, snapshot["source_view_ref"])
        bindings = deepcopy(snapshot.get("bindings", {}))
        headers = _headers(archive, view, snapshot["documents"], bindings=bindings, captures=captures)
        computed = reader_view_digest(view.digest, bindings)
        if snapshot.get("view_digest") != computed:
            raise SourceHeaderProblem("source_reader_snapshot_digest_mismatch")
        if path == "source-view.json":
            base = (view, bindings, headers, ref)
        if computed == required:
            origins = {name: {"artifact_ref": ref.model_dump(mode="json"), "source_view": view.digest}
                       for name in headers}
            delivered = set()
            for action in phase.get("source_reads", []):
                receipt, _ = _receipt(archive, action)
                if not set(_view(archive, receipt["after_view"]).capture_digests).issubset(view.capture_digests):
                    raise SourceHeaderProblem("source_action_outside_phase_view")
                delivered.add(_delivery(archive, action, receipt))
            return PhaseDocuments(headers, view, computed, tuple(archive.refs.values()), origins,
                                  delivered_result_digests=frozenset(delivered))
    if base is None:
        raise SourceHeaderProblem("source_reader_snapshot_unavailable")
    view, bindings, headers, base_ref = base
    origins = {name: {"artifact_ref": base_ref.model_dump(mode="json"), "source_view": view.digest}
               for name in headers}
    actions: dict[str, tuple[dict[str, Any], dict[str, Any], ArtifactRef]] = {}
    # The manifest is a hash-bound inventory, not a directory/timestamp scan.
    for path in archive.manifest["artifacts"]:
        if not path.endswith(".json") or not path.startswith(("research/", "editorial/", "guides/")):
            continue
        value, _ = archive.read(path, manifested=True)
        if not isinstance(value, dict) or "header" not in value or "payload" not in value:
            continue
        if value["header"].get("input_hashes", {}).get("configuration") != archive.manifest["frozen_digest"]:
            continue
        for action in value.get("source_reads", []):
            receipt, ref = _receipt(archive, action)
            prior = actions.get(action["operation_id"])
            if prior and prior[0] != action:
                raise SourceHeaderProblem("source_operation_owner_conflict")
            actions[action["operation_id"]] = (action, receipt, ref)
    visited = set()
    while reader_view_digest(view.digest, bindings) != required:
        if view.digest in visited:
            raise SourceHeaderProblem("source_phase_view_chain_conflict")
        visited.add(view.digest)
        candidates = [entry for entry in actions.values()
                      if entry[1]["before_view"] == view.digest and entry[1]["after_view"] != view.digest]
        after = {entry[1]["after_view"] for entry in candidates}
        if not after:
            raise SourceHeaderProblem("source_phase_view_chain_incomplete")
        if len(after) != 1:
            raise SourceHeaderProblem("source_phase_view_chain_conflict")
        action, receipt, ref = candidates[0]
        next_view = _view(archive, receipt["after_view"])
        if not set(view.capture_digests).issubset(next_view.capture_digests):
            raise SourceHeaderProblem("source_phase_view_chain_regressed")
        headers = _headers(archive, next_view, headers, bindings=bindings, captures=captures)
        for name in headers:
            origins.setdefault(name, {"artifact_ref": ref.model_dump(mode="json"), "source_view": next_view.digest})
        view = next_view
    delivered = set()
    for action in phase.get("source_reads", []):
        receipt, _ = _receipt(archive, action)
        if not set(_view(archive, receipt["after_view"]).capture_digests).issubset(view.capture_digests):
            raise SourceHeaderProblem("source_action_outside_phase_view")
        delivered.add(_delivery(archive, action, receipt))
    return PhaseDocuments(headers, view, reader_view_digest(view.digest, bindings),
                          tuple(archive.refs.values()), origins,
                          delivered_result_digests=frozenset(delivered))


def admit_originals(records: tuple[OriginalEvidence, ...], view: SourceView, *,
                    documents: dict[str, Any] | None = None) -> tuple[OriginalEvidence, ...]:
    """Apply phase membership to supplied and hydrated pointers alike."""
    result = []
    for item in records:
        if item.kind != "original" or item.pointer is None:
            result.append(item)
            continue
        match = re.match(r"^capture:([a-f0-9]{64})/", item.pointer.locator)
        key = match.group(1) if match else None
        document_id = item.qualifiers.get("document_id")
        header = (documents or {}).get(document_id) if isinstance(document_id, str) else None
        if header is not None:
            native = (key == header["capture_digest"]
                      and item.pointer.source_id == header["source_id"]
                      and item.pointer.revision_id == header["revision_id"])
            legacy = any(entry.key == (item.pointer.source_id, item.pointer.revision_id, key)
                         and entry.capture_digest == header["capture_digest"] for entry in view.legacy_resolvers)
            if not native and not legacy:
                raise SourceHeaderProblem("source_pointer_header_mismatch")
        admitted = key in view.capture_digests or any(
            entry.key == (item.pointer.source_id, item.pointer.revision_id, key)
            and entry.capture_digest in view.capture_digests for entry in view.legacy_resolvers)
        if not admitted:
            item = item.model_copy(update={"verification": "unverified", "qualifiers": {
                **item.qualifiers, "verification_error_code": "capture_outside_phase_view"}})
        result.append(item)
    return tuple(result)
