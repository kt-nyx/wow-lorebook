"""One author response, two linked internal artifacts, unchanged public pages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from hashlib import sha256
from typing import Any

from pipeline.research.models import (
    AuthoringPayload,
    BoundaryCheckPayload,
    PageBriefPayload,
    validate_brief_repair,
    validate_evidence_references,
)
from pipeline.research.runtime import canonical_bytes


def validate_authoring(payload: AuthoringPayload, prior_notes: PageBriefPayload,
                        boundary: BoundaryCheckPayload, offered_evidence_ids: set[str], *,
                        page_slots: Sequence[str], targets: Mapping[str, dict[str, Any]]) -> None:
    """Retain unknowns and bind draft references to the final, not provisional brief."""
    validate_brief_repair(payload, prior_notes)
    validate_evidence_references(payload, offered_evidence_ids)
    accounts = {account.key for account in payload.brief.accounts}
    kinds = {"faction": "faction", "location": "location", "character": "character",
             "instance_link": "instance", "quest_account": "quest"}
    for unit in payload.draft.units:
        if unit.slot not in page_slots:
            raise ValueError(f"Illegal page slot in combined authoring: {unit.slot}")
        if set(unit.account_keys) - accounts:
            raise ValueError(f"Draft unit references an account outside the final brief: {unit.key}")
        if unit.target_ref_or_null is not None:
            target = targets.get(unit.target_ref_or_null)
            if target is None or target.get("kind") != kinds.get(unit.slot):
                raise ValueError(f"Combined draft requires a compatible registered target: {unit.key}")
    if any(gap.account_key not in accounts for gap in payload.draft.writer_gaps):
        raise ValueError("Writer gap references an account outside the final brief")
    if payload.frame_relation == "compatible" and payload.brief.depiction.status == "supported":
        if boundary.disposition != "pass":
            raise ValueError("A compatible authored guide requires a passed independent boundary")
        for slot in ("identity", "present"):
            if sum(unit.slot == slot for unit in payload.draft.units) != 1:
                raise ValueError(f"Combined guide requires exactly one {slot} unit")


def derive_author_artifacts(parent: dict[str, Any], *, parent_path: str,
                             parent_sha256: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Derive deterministic children without inventing another model operation."""
    if sha256(canonical_bytes(parent) + b"\n").hexdigest() != parent_sha256:
        raise ValueError("Combined author parent bytes do not match their recorded hash")
    payload = AuthoringPayload.model_validate(parent["payload"])
    subject = parent["header"]["subject_id"]

    def child(name: str, schema: str, value: Any, subpayload: str) -> dict[str, Any]:
        header = deepcopy(parent["header"])
        header.update(schema_version=schema, artifact_id=f"{subject}:{name}")
        header["input_hashes"]["authoring_parent"] = parent_sha256
        return {"header": header, "payload": value.model_dump(mode="json"), "history": [], "source_reads": [],
                "offered_evidence_ids": list(parent["offered_evidence_ids"]),
                "derived_from": {"path": parent_path, "sha256": parent_sha256, "subpayload": subpayload}}

    brief = child("reconciled-brief", "PageBrief.v1", payload.brief, "brief")
    draft = child("authored-draft-0", "EditorialDraft.v1", payload.draft, "draft")
    draft["header"]["input_hashes"]["brief_artifact"] = sha256(canonical_bytes(brief) + b"\n").hexdigest()
    return brief, draft
