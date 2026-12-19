"""Bounded research corrections and exact dependencies of an independent frame.

A saved boundary depends on the original sources it used, not every unrelated
article later added to the library. These receipts check those dependencies;
new contradictory evidence still requires a fresh independent semantic check.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.contracts.models import SourcePointer
from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.library import SourceLibrary
from pipeline.research.models import (
    BoundaryCheckPayload,
    BriefRepairPayload,
    EditorialModel,
    Finding,
    PageBriefPayload,
    Text,
    validate_brief_repair,
    validate_evidence_references,
)
from pipeline.research.runtime import digest


class FindingDisposition(EditorialModel):
    finding_key: Text
    action: Literal["supported", "narrowed", "omitted", "unresolved"]
    evidence_ids: list[Text]
    reason: Text
    residual_question_key_or_null: Text | None = Field(
        description="Exact corrected-brief open-question key preserving unresolved precision. Required for narrowed/omitted/unresolved; null for supported. Omitting optional precision or an unsupported assertion must not remove an essential useful account merely to pass review."
    )

    @model_validator(mode="after")
    def corrected_has_basis(self) -> Self:
        if self.action != "unresolved" and not self.evidence_ids:
            raise ValueError("A supported, narrowed or omitted finding needs its cited source basis")
        if self.action == "supported" and self.residual_question_key_or_null is not None:
            raise ValueError("A supported finding has no unresolved residual question")
        if self.action != "supported" and self.residual_question_key_or_null is None:
            raise ValueError("Narrowed, omitted and unresolved findings must retain an explicit residual question")
        return self


class ResearchCorrectionPayload(BriefRepairPayload):
    finding_dispositions: list[FindingDisposition] = Field(
        description="Exactly one explicit disposition for every supplied material actionable finding. Unanswered defects remain unresolved; removing precision does not establish its answer."
    )

    @model_validator(mode="after")
    def finding_keys_unique(self) -> Self:
        keys = [item.finding_key for item in self.finding_dispositions]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate research-correction finding key")
        return self


def validate_research_correction(correction: ResearchCorrectionPayload, prior: PageBriefPayload,
                                 findings: Sequence[Finding], offered_evidence_ids: set[str]) -> None:
    """Check exact issue coverage and preserve unanswered prior questions honestly."""
    validate_brief_repair(correction, prior)
    required = {item.key for item in findings if item.severity == "material" and item.requested_action != "none"}
    if {item.finding_key for item in correction.finding_dispositions} != required:
        raise ValueError("Research correction must explicitly dispose of every supplied material actionable finding, using its exact key")
    validate_evidence_references(correction, offered_evidence_ids)
    questions = {item.key: item for item in correction.brief.open_questions}
    for item in correction.finding_dispositions:
        if item.action == "supported":
            continue
        question = questions.get(item.residual_question_key_or_null or "")
        if question is None or question.status == "resolved" or question.resolution_or_null is not None:
            raise ValueError("A corrected finding's residual question must remain explicitly unanswered")
        if item.action in {"narrowed", "omitted"} and question.material:
            raise ValueError("Narrowed or omitted precision must remain an optional unanswered question")
        if item.action == "unresolved" and not question.material:
            raise ValueError("An unresolved material finding must retain a blocking material question")


class BoundaryDependency(EditorialModel):
    evidence_id: Text
    document_id: Text
    capture_digest: Text
    document_digest: Text
    record_digest: Text
    excerpt_digest: Text
    pointer: SourcePointer | None
    context_handle: Text | None
    context_digest: Text | None


class BoundaryDependencyReceipt(EditorialModel):
    schema_version: Literal["boundary_dependency_receipt.v1"] = "boundary_dependency_receipt.v1"
    boundary_digest: Text
    policy_digest: Text
    dependencies: list[BoundaryDependency]

    @model_validator(mode="after")
    def dependency_ids_unique(self) -> Self:
        ids = [item.evidence_id for item in self.dependencies]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate boundary dependency")
        return self


def _boundary_ids(boundary: BoundaryCheckPayload) -> set[str]:
    ids = set(boundary.entry_basis_evidence_ids)
    for group in (boundary.constraints, boundary.safe_material_to_retain, boundary.open_questions, boundary.findings):
        for item in group:
            ids.update(item.evidence_ids)
    return ids


def _record_digest(record: dict[str, Any]) -> str:
    row = dict(record)
    if isinstance(row.get("pointer"), SourcePointer):
        row["pointer"] = row["pointer"].model_dump(mode="json")
    return digest(row)


def make_boundary_receipt(boundary: BoundaryCheckPayload, library: SourceLibrary,
                          policy: Any) -> BoundaryDependencyReceipt:
    with library.store.verification_batch() if isinstance(library, CaptureLibrary) else nullcontext():
        return _make_boundary_receipt(boundary, library, policy)


def _make_boundary_receipt(boundary: BoundaryCheckPayload, library: SourceLibrary,
                           policy: Any) -> BoundaryDependencyReceipt:
    dependencies = []
    headers = library.documents
    for eid in sorted(_boundary_ids(boundary)):
        record = library.record(eid)
        header = headers[record["document_id"]]
        pointer = library.pointer_for(eid)
        context_handle, context_digest = None, None
        if pointer is not None:
            if library.resolve(pointer, document_id=record["document_id"])["text"] != record["text"]:
                raise ValueError("Boundary evidence no longer resolves to the original passage")
        else:
            context_handle = record.get("context_handle")
            if context_handle is None or context_handle not in library._contexts:
                raise ValueError("Boundary context dependency needs its exact original context handle")
            context_digest = digest(library._contexts[context_handle])
        dependencies.append(BoundaryDependency(evidence_id=eid, document_id=record["document_id"],
                                                capture_digest=header["wrapper_digest"], document_digest=digest(header),
                                                record_digest=_record_digest(record), excerpt_digest=digest(record["text"]), pointer=pointer,
                                                context_handle=context_handle, context_digest=context_digest))
    return BoundaryDependencyReceipt(boundary_digest=digest(boundary.model_dump(mode="json")),
                                     policy_digest=digest(policy), dependencies=dependencies)


def boundary_receipt_current(receipt: BoundaryDependencyReceipt | dict[str, Any], boundary: BoundaryCheckPayload,
                             library: SourceLibrary, policy: Any) -> bool:
    """Unrelated appended sources do not invalidate unchanged original material.

    This is an integrity/currentness check, not a claim that newly found material
    cannot contradict a passed boundary. The orchestrator handles that recheck.
    Context-only original labels bind to their entire immutable contextual
    capture plus reader policy, even when a reopened view gives them a new ID.
    """
    with library.store.verification_batch() if isinstance(library, CaptureLibrary) else nullcontext():
        return _boundary_receipt_current(receipt, boundary, library, policy)


def _boundary_receipt_current(receipt: BoundaryDependencyReceipt | dict[str, Any], boundary: BoundaryCheckPayload,
                              library: SourceLibrary, policy: Any) -> bool:
    try:
        saved = receipt if isinstance(receipt, BoundaryDependencyReceipt) else BoundaryDependencyReceipt.model_validate(receipt)
        if (boundary.disposition != "pass" or saved.boundary_digest != digest(boundary.model_dump(mode="json"))
                or saved.policy_digest != digest(policy) or {d.evidence_id for d in saved.dependencies} != _boundary_ids(boundary)):
            return False
        headers = library.documents
        for dep in saved.dependencies:
            header = headers.get(dep.document_id)
            if header is None or header["wrapper_digest"] != dep.capture_digest or digest(header) != dep.document_digest:
                return False
            if isinstance(library, CaptureLibrary):
                library.store.get_capture(dep.capture_digest)  # Verify retained bytes, not just an in-memory header.
            if dep.pointer is not None:
                if digest(library.resolve(dep.pointer, document_id=dep.document_id)["text"]) != dep.excerpt_digest:
                    return False
            elif (dep.context_handle is None or dep.context_digest is None
                  or dep.context_handle not in library._contexts
                  or digest(library._contexts[dep.context_handle]) != dep.context_digest):
                return False
            try:
                record = library.record(dep.evidence_id)
            except ValueError:
                # Immutable capture membership, scope and the unchanged reader
                # policy retain the original meaning; global view handles may
                # change after reopening an extended view.
                continue
            if _record_digest(record) != dep.record_digest:
                return False
        return True
    except (ValueError, KeyError, OSError):
        return False
