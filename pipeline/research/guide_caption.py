"""A separate, source-bound writer for the guide's small introductory caption.

The initial assignment has no place for a chapter plan, manuscript, card
inventory or previous caption. A same-owner correction can retain its own text.
Source owners supply descriptive observations
and their exact original passages. The phase uses the existing runner and its
shared allowance; it cannot acquire sources or widen their accepted scope.

Bindings establish which inputs produced the text. They do not establish that
an impression is good, that an interpretation is true, or that a guide passed
its source and reader reviews.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.common.linguistics import sentence_spans
from pipeline.contracts.guide_v2 import ID, SHA256, PageID
from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    AuthorFieldEvidence,
    LoreLinkOccurrence,
    WriterGap,
    _evidence,
    _lore_label_key,
    _target_labels,
)
from pipeline.research.guide_delivery import (
    merge_original_records,
    original_delivery_receipt,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_prompts import CAPTION_BASE_POLICY
from pipeline.research.library import SourceLibrary
from pipeline.research.models import (
    BoundaryCheckPayload,
    Constraint,
    Depiction,
    EditorialModel,
    Text,
    validate_evidence_references,
)
from pipeline.research.runtime import digest

CAPTION_FIELD = "/at_a_glance/text"
CAPTION_POLICY_VERSION = "guide_caption.v1"
CAPTION_INSTRUCTION = """Write only At a Glance: one or two natural sentences
that tell someone who has never been here what this place is like to experience.
Convey a coherent overall character and impression. Choose the details that
create that impression; a list of scenery or landmarks is not enough. This is
not a miniature history, a faction briefing, a directory or a lore summary.
Necessary lore or a defining feature can contribute, including a progression
through an interior. There is no required feature, category, mood or proper name.
Do not append a landmark merely to ensure it appears. Similar places may feel
similar; never invent a distinction to make a caption unique.

The descriptive observations are source-owner decisions with spatial and
temporal limits. Original passages, including their headings, version labels
and qualifiers, are the factual authority. Boundary and opening evidence is
provided to enforce the checked frame, not as a list of things to mention.
Use only the approved descriptive meanings within that frame. A supported
descriptive judgment may express an impression without its exact adjective
appearing in a source; explain privately how the circumstances support it.
Concrete sights, sounds, smells, inhabitants, supernatural effects and physical
locations need original support at the asserted place and time. A circumstance
outside a building does not establish a sensory experience throughout its rooms.
Do not turn game visibility or availability conditions into fictional perception.
Write clear in-world prose for a newcomer, with no game or production language.

Return CaptionResult with the exact supplied assignment_sha256 and page_id.
Your text, evidence_ids and optional existing-format lore_links own only
/at_a_glance/text. Cite original IDs actually supplied here; an ID in metadata
or a source cache is not delivered evidence. Link intentions must use an
approved target and an exact observed label in the final text. Leave compilation
to the host. Keep private_rationale private: briefly explain the intended
impression and why your chosen details support it. Do not put that explanation
in the caption. If essential descriptive evidence is missing, report a focused
material writer_gap at /at_a_glance/text for the existing research owner. Use
text=null and evidence_ids=[] if no supported caption can be written; never
fill a gap by inventing atmosphere or requesting a regional research campaign.

When revision_guidance is present, it belongs to this caption owner's previously
accepted component and names the feedback for this correction. Reconsider the
caption against the same supplied originals and checked frame. Previous wording
is not new evidence; keep useful supported meaning and fix the reported defect.
Initial caption generation has no previous-caption input.
"""


class CaptionObservation(EditorialModel):
    """One approved descriptive meaning, not a required ingredient in the text."""

    key: ID
    statement: Text
    spatial_scope: Text
    temporal_scope: Text
    eligibility_reason: Text
    evidence_ids: Annotated[list[Text], Field(min_length=1)]


class CaptionRevisionGuidance(EditorialModel):
    previous_result_sha256: SHA256
    previous_text: Text | None
    previous_evidence_ids: list[Text]
    previous_lore_links: list[LoreLinkOccurrence]
    feedback: Annotated[list[Text], Field(min_length=1)]


class CaptionAssignment(EditorialModel):
    schema_version: Literal["caption_assignment.v1"] = "caption_assignment.v1"
    page_id: PageID
    page_kind: Literal["zone", "instance"]
    page_name: Text
    depiction_key: ID
    checked_opening: Depiction
    checked_boundary_sha256: SHA256
    entry_situation: Text
    entry_basis_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    constraints: list[Constraint]
    observations: Annotated[list[CaptionObservation], Field(min_length=1)]
    source_records: Annotated[list[dict[str, Any]], Field(min_length=1)]
    approved_lore_targets: list[ApprovedLoreTarget]
    revision_guidance: CaptionRevisionGuidance | None = None

    @model_validator(mode="after")
    def checked_frame_and_unique_inputs(self) -> Self:
        if not self.page_id.startswith(self.page_kind + "-"):
            raise ValueError("Caption page kind differs from its page identity")
        if (self.checked_opening.status != "supported"
                or self.checked_opening.local_situation != self.entry_situation
                or not set(self.checked_opening.entry_basis.local_state_evidence_ids)
                .intersection(self.entry_basis_evidence_ids)):
            raise ValueError("Caption requires the reconciled independently checked opening")
        for name, values in (
            ("observation", [item.key for item in self.observations]),
            ("constraint", [item.key for item in self.constraints]),
            ("lore target", [item.id for item in self.approved_lore_targets]),
            ("lore destination", [item.wiki_url for item in self.approved_lore_targets]),
            ("original", [item.get("evidence_id") for item in self.source_records]),
        ):
            if len(values) != len(set(values)):
                raise ValueError("Duplicate caption " + name)
        if any(item.material and item.disposition == "unresolved" for item in self.constraints):
            raise ValueError("Caption retains an unresolved material source constraint")
        return self

    @property
    def descriptive_evidence_ids(self) -> set[str]:
        return {eid for item in self.observations for eid in item.evidence_ids}


class CaptionResult(EditorialModel):
    schema_version: Literal["caption_result.v1"] = "caption_result.v1"
    page_id: PageID
    assignment_sha256: SHA256
    text: Text | None
    evidence_ids: list[Text]
    lore_links: list[LoreLinkOccurrence]
    writer_gaps: list[WriterGap]
    private_rationale: Text

    @model_validator(mode="after")
    def exclusive_field_and_supported_text(self) -> Self:
        if any(item.field_path != CAPTION_FIELD for item in [*self.lore_links, *self.writer_gaps]):
            raise ValueError("Caption writer owns only " + CAPTION_FIELD)
        if self.text is None:
            if self.evidence_ids or self.lore_links or not any(gap.material for gap in self.writer_gaps):
                raise ValueError("Missing caption text requires a material research gap and no prose proof/links")
        else:
            if not self.evidence_ids:
                raise ValueError("Caption text needs original descriptive evidence")
            if "\n" in self.text or "\r" in self.text:
                raise ValueError("Caption must be one plain-text paragraph")
            if not 1 <= len(sentence_spans(self.text)) <= 2:
                raise ValueError("Caption must contain one or two sentences")
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("Duplicate caption evidence")
        if len({gap.key for gap in self.writer_gaps}) != len(self.writer_gaps):
            raise ValueError("Duplicate caption gap")
        return self


class CaptionProducer(EditorialModel):
    operation_id: Text
    artifact_path: Text
    output_sha256: SHA256
    phase_input_sha256: SHA256


class PreparedCaption(EditorialModel):
    """Retained caption component; source/reader approval is still outstanding."""

    schema_version: Literal["prepared_caption.v1"] = "prepared_caption.v1"
    assignment_sha256: SHA256
    policy_sha256: SHA256
    result: CaptionResult
    result_sha256: SHA256
    producer: CaptionProducer
    original_delivery: dict[str, Any]
    field_sources: dict[str, list[SourcePointer]]
    component_sha256: SHA256

    @property
    def ready(self) -> bool:
        return self.result.text is not None and not any(gap.material for gap in self.result.writer_gaps)

    @property
    def field_evidence(self) -> list[AuthorFieldEvidence]:
        return ([AuthorFieldEvidence(field_path=CAPTION_FIELD, evidence_ids=self.result.evidence_ids)]
                if self.result.text is not None else [])


def caption_policy_sha256() -> str:
    # Only this role's source/temporal/voice base applies. History-only policy
    # changes are not dependencies of an independently retained caption.
    return digest({"version": CAPTION_POLICY_VERSION, "instruction": CAPTION_INSTRUCTION, "shared": CAPTION_BASE_POLICY})


def _assignment_ids(assignment: CaptionAssignment) -> set[str]:
    return {
        *assignment.checked_opening.evidence_ids,
        *assignment.checked_opening.entry_basis.representation_evidence_ids,
        *assignment.checked_opening.entry_basis.local_state_evidence_ids,
        *assignment.entry_basis_evidence_ids,
        *assignment.descriptive_evidence_ids,
        *(eid for item in assignment.constraints for eid in item.evidence_ids),
        *(eid for item in assignment.approved_lore_targets for eid in item.evidence_ids),
    }


def validate_caption_assignment(assignment: CaptionAssignment, *, library: SourceLibrary) -> None:
    """Check exact originals; being in the reader's cache grants no permission."""
    assignment = CaptionAssignment.model_validate(assignment.model_dump(mode="json"))
    originals = packet_original_records(assignment.model_dump(mode="json"))
    if set(originals) != _assignment_ids(assignment):
        raise ValueError("Caption packet must deliver exactly its descriptive, opening, constraint and link originals")
    validate_original_records(library, originals)
    validate_evidence_references(assignment, set(originals))
    _evidence(library, set(originals), set(originals))
    for target in assignment.approved_lore_targets:
        observed = {_lore_label_key(label) for label in _target_labels(target, library, target.evidence_ids)}
        if not observed or any(_lore_label_key(label) not in observed for label in target.labels):
            raise ValueError("Caption lore target lacks its original label/destination witness")


def build_caption_assignment(
    *, page_id: str, page_kind: Literal["zone", "instance"], page_name: str,
    depiction_key: str, checked_opening: Depiction, boundary: BoundaryCheckPayload,
    observations: Sequence[CaptionObservation], accepted_originals: Mapping[str, dict[str, Any]],
    library: SourceLibrary, approved_lore_targets: Sequence[ApprovedLoreTarget] = (),
    additional_constraints: Sequence[Constraint] = (),
) -> CaptionAssignment:
    """Build only this role's input from accepted source-owner decisions.

    ``accepted_originals`` must come from authenticated source-owner delivery,
    not a collection of IDs in the library. Callers keep that owner's native
    receipts; this helper cannot authenticate an arbitrary caller's history.
    Observations may use any eligible description, independently of History's
    public selection. No outline, manuscript or landmark inventory is accepted.
    """
    # GuideBoundaryCheckPayload extends the historical boundary with explicit
    # question-scope decisions. Preserve that owner's exact subtype and hash;
    # a strict base-model reparse would reject ordinary current guide inputs.
    boundary = type(boundary).model_validate(boundary.model_dump(mode="json"))
    if boundary.disposition != "pass":
        raise ValueError("Caption requires a passing independent boundary check")
    constraints = {item.key: item for item in boundary.constraints}
    for item in additional_constraints:
        if item.key in constraints:
            existing = constraints[item.key]
            if existing.model_dump(exclude={"reason", "evidence_ids"}) != item.model_dump(exclude={"reason", "evidence_ids"}):
                raise ValueError("Caption cannot replace an independent boundary constraint")
            # Reconciliation may add proof or explain the same restriction in
            # a different private reason. Preserve its exact safety meaning and
            # original boundary explanation while retaining every proof ID.
            constraints[item.key] = existing.model_copy(deep=True, update={
                "evidence_ids": list(dict.fromkeys([*existing.evidence_ids, *item.evidence_ids]))})
            continue
        constraints[item.key] = item
    # Build the exact required-ID union before creating the assignment. The
    # accepted source-owner delivery, rather than the cache, must contain it.
    required = {
        *checked_opening.evidence_ids,
        *checked_opening.entry_basis.representation_evidence_ids,
        *checked_opening.entry_basis.local_state_evidence_ids,
        *boundary.entry_basis_evidence_ids,
        *(eid for item in observations for eid in item.evidence_ids),
        *(eid for item in constraints.values() for eid in item.evidence_ids),
        *(eid for item in approved_lore_targets for eid in item.evidence_ids),
    }
    originals = merge_original_records(accepted_originals)
    if required - set(originals):
        raise ValueError("Caption input refers to originals not delivered to its accepted source owner")
    assignment = CaptionAssignment(
        page_id=page_id, page_kind=page_kind, page_name=page_name, depiction_key=depiction_key,
        checked_opening=checked_opening, checked_boundary_sha256=digest(boundary.model_dump(mode="json")),
        entry_situation=boundary.entry_situation, entry_basis_evidence_ids=boundary.entry_basis_evidence_ids,
        constraints=list(constraints.values()), observations=list(observations),
        source_records=[originals[eid] for eid in sorted(required)],
        approved_lore_targets=list(approved_lore_targets),
    )
    validate_caption_assignment(assignment, library=library)
    return assignment


CAPTION_DESCRIPTION_VIEW = "caption_description_first.v1"


def caption_packet(assignment: CaptionAssignment, *, library: SourceLibrary,
                   packet_view: str | None = None) -> dict[str, Any]:
    """The actual role packet, with originals in the runner's declared container."""
    validate_caption_assignment(assignment, library=library)
    packet = {**assignment.model_dump(mode="json"),
            "assignment_sha256": digest(assignment.model_dump(mode="json")),
            "owned_field": CAPTION_FIELD, "caption_policy": CAPTION_POLICY_VERSION,
            "generation_policy": {"profile": "caption", "sha256": digest(CAPTION_BASE_POLICY)}}
    if packet_view is None:
        return packet
    if packet_view != CAPTION_DESCRIPTION_VIEW:
        raise ValueError("Unknown caption packet view")
    # This is a presentation view of the same assignment, not a new source
    # selection. Keep all originals in the ordinary declared delivery container.
    descriptive = assignment.descriptive_evidence_ids
    guards = {key: packet.pop(key) for key in ("checked_opening", "checked_boundary_sha256",
        "entry_situation", "entry_basis_evidence_ids", "constraints")}
    if guards["entry_situation"] == guards["checked_opening"]["local_situation"]:
        guards.pop("entry_situation")
    records = packet.pop("source_records")
    packet = {"page_id": packet.pop("page_id"), "observations": packet.pop("observations"),
        "descriptive_original_ids": sorted(descriptive), **packet,
        "guard_context": guards,
        "source_records": [row for row in records if row["evidence_id"] in descriptive]
            + [row for row in records if row["evidence_id"] not in descriptive]}
    packet["caption_packet_view"] = {"schema_version": packet_view,
        "assignment_sha256": packet["assignment_sha256"], "view_sha256": digest(packet)}
    return packet


def caption_packet_view(packet: Mapping[str, Any], *, assignment: CaptionAssignment,
                        library: SourceLibrary) -> str | None:
    """Reproduce an actual native packet; an advertised marker is not proof."""
    marker = packet.get("caption_packet_view")
    view = marker.get("schema_version") if isinstance(marker, dict) else None
    if packet != caption_packet(assignment, library=library, packet_view=view):
        raise ValueError("Caption native packet differs from its exact assignment view")
    return view


def revise_caption_assignment(
    prepared: PreparedCaption, *, assignment: CaptionAssignment, library: SourceLibrary,
    feedback: Sequence[str],
) -> CaptionAssignment:
    """Give this owner its retained text for a same-source caption correction."""
    validate_caption_reuse(prepared, assignment=assignment, library=library)
    guidance = CaptionRevisionGuidance(previous_result_sha256=prepared.result_sha256,
        previous_text=prepared.result.text, previous_evidence_ids=prepared.result.evidence_ids,
        previous_lore_links=prepared.result.lore_links, feedback=list(feedback))
    revised = CaptionAssignment.model_validate({**assignment.model_dump(mode="json"),
                                                "revision_guidance": guidance.model_dump(mode="json")})
    validate_caption_assignment(revised, library=library)
    return revised


def _phase_input_sha256(assignment: CaptionAssignment, library: SourceLibrary,
                        packet_view: str | None = None) -> str:
    # Caption phases have neither inherited model history nor registry edits.
    # Match the runner's full input hash domain, rather than a packet-only hash.
    return digest({"packet": caption_packet(assignment, library=library, packet_view=packet_view), "prior_history": None,
                   "authorized_registry_corrections": None})


def validate_caption_result(
    result: CaptionResult, *, assignment: CaptionAssignment, library: SourceLibrary,
    offered_evidence_ids: Collection[str],
) -> None:
    result = CaptionResult.model_validate(result.model_dump(mode="json"))
    validate_caption_assignment(assignment, library=library)
    if (result.page_id != assignment.page_id
            or result.assignment_sha256 != digest(assignment.model_dump(mode="json"))):
        raise ValueError("Caption result belongs to a different page or assignment")
    delivered = set(offered_evidence_ids) & set(packet_original_records(assignment.model_dump(mode="json")))
    validate_evidence_references(result, delivered)
    if set(result.evidence_ids) - assignment.descriptive_evidence_ids:
        raise ValueError("Caption prose proof must come from eligible descriptive observations")
    _evidence(library, result.evidence_ids, delivered)
    targets = {target.id: target for target in assignment.approved_lore_targets}
    for link in result.lore_links:
        target = targets.get(link.target_id)
        if (target is None or link.target_uri not in {None, target.wiki_url}
                or result.text is None or link.exact_phrase not in result.text):
            raise ValueError("Caption link must use an approved destination and an exact final phrase")
        if set(target.evidence_ids) - delivered:
            raise ValueError("Caption link proof was not delivered")
        labels = target.labels or _target_labels(target, library, target.evidence_ids)
        if _lore_label_key(link.exact_phrase) not in {_lore_label_key(label) for label in labels}:
            raise ValueError("Caption link phrase is not an observed approved label")


def caption_phase(
    run: Any, *, assignment: CaptionAssignment, max_turns: int,
    name: str = "guide-caption-0",
    packet_view: str | None = None,
) -> Any:
    """One bounded separate role; source acquisition stays with source owners."""
    if type(max_turns) is not int or max_turns <= 0:
        raise ValueError("Caption needs a positive bounded turn allowance")
    packet = caption_packet(assignment, library=run.library, packet_view=packet_view)
    return run.phase(
        assignment.page_id, name, f"{assignment.page_id}-writer", CaptionResult,
        CAPTION_INSTRUCTION, packet, terminal="submit_guide_caption", max_turns=max_turns,
        source_tools=False, policy_profile="caption",
        semantic_validator=lambda result, ids: validate_caption_result(
            result, assignment=assignment, library=run.library, offered_evidence_ids=ids),
    )


def finalize_caption(phase: Any, *, assignment: CaptionAssignment, library: SourceLibrary,
                     packet_view: str | None = None) -> PreparedCaption:
    """Seal a live or authenticated replay phase without fabricating a producer."""
    result = CaptionResult.model_validate(phase.payload.model_dump(mode="json"))
    originals = phase_original_records(phase)
    validate_original_records(library, originals)
    packet_records = packet_original_records(assignment.model_dump(mode="json"))
    if original_delivery_receipt(originals) != original_delivery_receipt(packet_records):
        raise ValueError("Caption phase did not receive its exact eligible original packet")
    validate_caption_result(result, assignment=assignment, library=library, offered_evidence_ids=set(originals))
    value = {
        "schema_version": "prepared_caption.v1",
        "assignment_sha256": digest(assignment.model_dump(mode="json")),
        "policy_sha256": caption_policy_sha256(),
        "result": result.model_dump(mode="json"), "result_sha256": digest(result.model_dump(mode="json")),
        "producer": CaptionProducer(operation_id=phase.operation_id, artifact_path=phase.artifact_path,
                                    output_sha256=digest(result.model_dump(mode="json")),
                                    phase_input_sha256=_phase_input_sha256(assignment, library, packet_view)).model_dump(mode="json"),
        "original_delivery": original_delivery_receipt(originals),
        "field_sources": ({CAPTION_FIELD: [pointer.model_dump(mode="json") for pointer in
                                          _evidence(library, result.evidence_ids, set(originals))]}
                          if result.text is not None else {}),
    }
    return PreparedCaption.model_validate({**value, "component_sha256": digest(value)})


def validate_caption_reuse(
    prepared: PreparedCaption, *, assignment: CaptionAssignment, library: SourceLibrary,
) -> None:
    """Reject stale opening, disclosure, description, policy or original proof."""
    prepared = PreparedCaption.model_validate(prepared.model_dump(mode="json"))
    value = prepared.model_dump(mode="json", exclude={"component_sha256"})
    if (prepared.component_sha256 != digest(value)
            or prepared.policy_sha256 != caption_policy_sha256()
            or prepared.assignment_sha256 != digest(assignment.model_dump(mode="json"))
            or prepared.result_sha256 != digest(prepared.result.model_dump(mode="json"))
            or prepared.producer.output_sha256 != prepared.result_sha256
            or prepared.producer.phase_input_sha256 not in {
                _phase_input_sha256(assignment, library),
                _phase_input_sha256(assignment, library, CAPTION_DESCRIPTION_VIEW)}):
        raise ValueError("Caption component or its dependencies changed; generate or requalify it explicitly")
    records = packet_original_records(assignment.model_dump(mode="json"))
    if prepared.original_delivery != original_delivery_receipt(records):
        raise ValueError("Caption component original delivery changed")
    validate_caption_result(prepared.result, assignment=assignment, library=library, offered_evidence_ids=set(records))
    expected = ({CAPTION_FIELD: _evidence(library, prepared.result.evidence_ids, set(records))}
                if prepared.result.text is not None else {})
    if prepared.field_sources != expected:
        raise ValueError("Caption field proof differs from its exact original evidence")


def validate_caption_producer(prepared: PreparedCaption, artifact: Mapping[str, Any]) -> None:
    """Check an authenticated saved native artifact before host composition.

    The caller authenticates its path, manifest hash and transport operation.
    This comparison does not promote arbitrary JSON to a native producer.
    """
    header = artifact.get("header", {})
    if (header.get("schema_version") != "CaptionResult.v1"
            or header.get("subject_id") != prepared.result.page_id
            or header.get("model_operation_id") != prepared.producer.operation_id
            or header.get("input_hashes", {}).get("packet") != prepared.producer.phase_input_sha256
            or digest(artifact.get("payload")) != prepared.producer.output_sha256
            or artifact.get("original_delivery") != prepared.original_delivery):
        raise ValueError("Caption native producer does not match its retained component")



class CaptionReturnReceipt(EditorialModel):
    schema_version: Literal["caption_return_receipt.v1"] = "caption_return_receipt.v1"
    authority: dict[str, Any]
    scope_sha256: SHA256
    caption_phase: dict[str, Any]
    revised_assignment: dict[str, Any]
    prepared_caption: dict[str, Any]
    retained_body_sha256: SHA256
    retained_effective_body_links_sha256: SHA256


@dataclass(frozen=True)
class CaptionReturnInputs:
    scope: Any
    authority: Any
    library: Any
    roots: Mapping[str, Any]
    authoring: Any
    prepared_draft: Any
    assignment: CaptionAssignment
    caption: PreparedCaption
    body: Any
    feedback: tuple[str, ...]
    effective_body_links: tuple[Any, ...]


_CAPTION_RETURN_CAPABILITY = object()


@dataclass(frozen=True)
class QualifiedCaptionReturn:
    context: CaptionReturnInputs
    revised_assignment: CaptionAssignment
    prepared_caption: PreparedCaption
    retained_body: Any
    prior_effective_body_links: tuple[Any, ...]
    receipt: CaptionReturnReceipt
    ready: bool
    _capability: object
    _digest: str

    def _snapshot(self) -> str:
        return digest({"scope": self.context.scope.model_dump(mode="json"),
            "authority": self.context.authority.model_dump(mode="json"),
            "old_authoring": self.context.authoring.model_dump(mode="json"),
            "old_page": self.context.prepared_draft.model_dump(mode="json"),
            "old_assignment": self.context.assignment.model_dump(mode="json"),
            "old_caption": self.context.caption.model_dump(mode="json"), "feedback": self.context.feedback,
            "assignment": self.revised_assignment.model_dump(mode="json"),
            "caption": self.prepared_caption.model_dump(mode="json"),
            "body": self.retained_body.model_dump(mode="json"),
            "links": [row.model_dump(mode="json") for row in self.prior_effective_body_links],
            "receipt": self.receipt.model_dump(mode="json"), "ready": self.ready})

    def validate(self) -> None:
        if self._capability is not _CAPTION_RETURN_CAPABILITY or self._snapshot() != self._digest:
            raise ValueError("Caption return requires its authenticated immutable domain result")


def _caption_return_context(scope: Any, *, authority_binding: Any, roots: Mapping[str, Any],
        library: Any, authoring: Any, prepared_draft: Any) -> CaptionReturnInputs:
    from pipeline.research.guide_authoring import BoundAuthorProse
    from pipeline.research.guide_authoring_artifacts import HostCompositionProducerV1, read_model
    from pipeline.research.guide_body import PreparedBody
    from pipeline.research.guide_correction_contracts import (
        CaptionReturnFinding,
        verify_artifact_binding,
    )

    producer = authoring.producer
    if (not isinstance(producer, HostCompositionProducerV1)
            or producer.caption_assignment != scope.caption_assignment
            or producer.prepared_caption != scope.prepared_caption
            or producer.prepared_body != scope.prepared_body
            or authoring.prepared_plan != scope.prepared_plan
            or verify_artifact_binding(authoring.selection, roots).value != verify_artifact_binding(scope.selection, roots).value
            or verify_artifact_binding(scope.prepared_draft, roots).value != prepared_draft.model_dump(mode="json")):
        raise ValueError("Caption scope changed the exact protected composition or plan")
    assignment = read_model(scope.caption_assignment, roots, CaptionAssignment)
    caption = read_model(scope.prepared_caption, roots, PreparedCaption)
    body = read_model(scope.prepared_body, roots, PreparedBody)
    validate_caption_reuse(caption, assignment=assignment, library=library)
    raw = read_model(authoring.bound_prose, roots, BoundAuthorProse).draft
    if (prepared_draft.page.at_a_glance.text != caption.result.text or prepared_draft.link_assembly is None
            or {key: value for key, value in raw.page.model_dump(mode="json").items()
                if key != "at_a_glance"} != body.result.page.model_dump(mode="json")
            or raw.writer_gaps[:len(body.result.writer_gaps)] != body.result.writer_gaps):
        raise ValueError("Caption return lacks its exact current body, warnings or compiled page")
    findings = [CaptionReturnFinding.model_validate(verify_artifact_binding(ref, roots).value) for ref in scope.findings]
    if (len({row.key for row in findings}) != len(findings)
            or {row.key: digest(row.model_dump(mode="json")) for row in findings} != dict(scope.finding_revisions)
            or any(row.caption_result_sha256 != caption.result_sha256 for row in findings)):
        raise ValueError("Caption return findings do not bind the exact old caption")
    for finding in findings:
        verify_artifact_binding(finding.original_artifact, roots)
    links = tuple(row.model_copy(deep=True) for row in prepared_draft.link_assembly.assembled_proposals
        if row.field_path != CAPTION_FIELD)
    return CaptionReturnInputs(scope, authority_binding, library, roots, authoring, prepared_draft,
        assignment, caption, body, tuple(row.explanation for row in findings), links)


def validate_caption_return_scope(inputs: Any, scope: Any, *, authority_binding: Any) -> CaptionReturnInputs:
    from pipeline.research.guide_authoring_artifacts import GuideAuthoringArtifactsV2, read_model
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_owner_inputs import (
        VerifiedGuideOwnerInputs,
        VerifiedProtectedAuthoringInputs,
    )

    owner, protected = inputs.owner_inputs, inputs.protected_authoring
    if not isinstance(owner, VerifiedGuideOwnerInputs) or not isinstance(protected, VerifiedProtectedAuthoringInputs):
        raise ValueError("Caption return requires qualified current owner and protected composition")
    owner.validate()
    protected.validate(library=inputs.library)
    if protected.rank_requirement_effects is not None:
        raise ValueError("Caption return cannot rebind a rank-derived manuscript; revise the caption before rank reconciliation")
    if inputs.selection != owner.selection or inputs.prepared_draft != protected.prepared_draft:
        raise ValueError("Caption return changed its current protected page")
    for name in ("entries", "selection_proposal", "selection"):
        ref = getattr(scope, name)
        verify_artifact_binding(ref, inputs.artifact_roots)
        if owner.provenance is None or getattr(owner.provenance.producers, name) != ref:
            raise ValueError("Caption return changed its exact " + name + " producer")
    authored = read_model(scope.authoring, inputs.artifact_roots, GuideAuthoringArtifactsV2)
    if authored != inputs.authoring_artifacts or read_model(scope.prepared_plan, inputs.artifact_roots,
            type(protected.prepared_plan)) != protected.prepared_plan:
        raise ValueError("Caption return changed its exact authoring record or plan")
    return _caption_return_context(scope, authority_binding=authority_binding, roots=inputs.artifact_roots,
        library=inputs.library, authoring=authored, prepared_draft=protected.prepared_draft)


def _caption_return_authority(context: CaptionReturnInputs, roots: Mapping[str, Any]) -> Any:
    from pipeline.research.guide_correction_contracts import (
        CaptionReturnFinding,
        ComponentWorkAuthorization,
        GuideCorrectionRequestV8,
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.runtime import canonical_bytes

    ref = context.authority
    root = _Root(ref.root_id, roots[ref.root_id])
    raw, actual = root.read(ref.path, manifested=True)
    request = parse_correction_request_json(canonical_bytes(raw))
    if (actual != ref or ref.path != "correction/request.json" or not isinstance(request, GuideCorrectionRequestV8)
            or request.work_scope != context.scope or request.page_id != context.assignment.page_id
            or root.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256") != digest(raw)):
        raise ValueError("Caption return lacks its exact admitted current work")
    archived = root.read("correction/component-work-authority.json", manifested=True)[0]
    auth = ComponentWorkAuthorization.model_validate_json(canonical_bytes(archived))
    findings = [CaptionReturnFinding.model_validate(verify_artifact_binding(ref, roots).value)
        for ref in context.scope.findings]
    if (digest(archived) != request.work_authorization.canonical_payload_sha256
            or any(row.reviewer_id == auth.implementer_id for row in findings)):
        raise ValueError("Caption finding must be independently authored for this exact work")
    return root


def _qualify_caption_native(context: CaptionReturnInputs, source_phase: Any, *, roots: Mapping[str, Any]) -> tuple[Any, Any]:
    from types import SimpleNamespace

    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        verify_native_producer,
    )

    transaction = _caption_return_authority(context, roots)
    reference = source_phase
    root = _Root(reference.root_id, roots[reference.root_id])
    if root.path != transaction.path or root.read(reference.path, manifested=True)[1] != reference:
        raise ValueError("Caption return producer is not the exact current work phase")
    phase = _completed_phase(root, reference.path)
    verify_native_producer(root, phase)
    header = phase.artifact["header"]
    action, _ = authenticated_native_action(root, header["model_operation_id"], phase.artifact["history"])
    request = root.read("model-operations/" + header["model_operation_id"] + "/codex-request.json")[0]
    if (header["schema_version"] != "CaptionResult.v1" or header["subject_id"] != context.assignment.page_id
            or request.get("role") != context.assignment.page_id + "-writer"
            or action.get("name") != "submit_guide_caption" or action.get("arguments") != phase.artifact["payload"]):
        raise ValueError("Caption return changed its actual native role, action or page")
    revised = revise_caption_assignment(context.caption, assignment=context.assignment,
        library=context.library, feedback=context.feedback)
    view = caption_packet_view(phase.packet, assignment=revised, library=context.library)
    if view != CAPTION_DESCRIPTION_VIEW:
        raise ValueError("New caption return requires its explicit description-first packet")
    prepared = finalize_caption(SimpleNamespace(payload=CaptionResult.model_validate(phase.artifact["payload"]),
        actual_originals=phase_original_records(phase), operation_id=header["model_operation_id"],
        artifact_path=reference.path), assignment=revised, library=context.library, packet_view=view)
    validate_caption_producer(prepared, phase.artifact)
    verify_artifact_binding(context.authority, roots)
    return revised, prepared


def _caption_return_result(context: CaptionReturnInputs, receipt: CaptionReturnReceipt,
        *, roots: Mapping[str, Any]) -> QualifiedCaptionReturn:
    from dataclasses import replace

    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        verify_artifact_binding,
    )

    if (receipt.authority != context.authority.model_dump(mode="json")
            or receipt.scope_sha256 != digest(context.scope.model_dump(mode="json"))
            or receipt.retained_body_sha256 != context.body.component_sha256
            or receipt.retained_effective_body_links_sha256 != digest(
                [row.model_dump(mode="json") for row in context.effective_body_links])):
        raise ValueError("Caption return receipt changed its admitted scope or retained body")
    revised, prepared = _qualify_caption_native(context,
        GuideArtifactBinding.model_validate(receipt.caption_phase), roots=roots)
    if (verify_artifact_binding(GuideArtifactBinding.model_validate(receipt.revised_assignment), roots).value
                != revised.model_dump(mode="json")
            or verify_artifact_binding(GuideArtifactBinding.model_validate(receipt.prepared_caption), roots).value
                != prepared.model_dump(mode="json")):
        raise ValueError("Caption return saved component differs from actual native result")
    result = QualifiedCaptionReturn(context, revised, prepared, context.body, context.effective_body_links,
        receipt, prepared.ready, _CAPTION_RETURN_CAPABILITY, "")
    return replace(result, _digest=result._snapshot())


def qualify_caption_native(inputs: Any, scope: Any, *, source_phase: Any,
        authority_binding: Any, roots: Mapping[str, Any], library: Any) -> tuple[Any, Any]:
    """Authenticate a settled caption, including a valid material-gap result."""
    if library is not inputs.library:
        raise ValueError("Caption return changed its qualified source reader")
    context = validate_caption_return_scope(inputs, scope, authority_binding=authority_binding)
    return _qualify_caption_native(context, source_phase, roots=roots)


def qualify_caption_return(inputs: Any, scope: Any, *, receipt: Any,
        roots: Mapping[str, Any], library: Any, authority_binding: Any) -> QualifiedCaptionReturn:
    if library is not inputs.library:
        raise ValueError("Caption return changed its qualified source reader")
    context = validate_caption_return_scope(inputs, scope, authority_binding=authority_binding)
    return _caption_return_result(context, CaptionReturnReceipt.model_validate(receipt), roots=roots)


def run_caption_return(run: Any, inputs: Any, scope: Any, *, authority_binding: Any) -> QualifiedCaptionReturn:
    from pipeline.research.guide_owner_inputs import _current_root, owner_producer_binding

    context = validate_caption_return_scope(inputs, scope, authority_binding=authority_binding)
    root = _current_root(run)
    roots = {**inputs.artifact_roots, root.root_id: root.path}
    _caption_return_authority(context, roots)
    revised = revise_caption_assignment(context.caption, assignment=context.assignment,
        library=inputs.library, feedback=context.feedback)
    page = inputs.selection.page_id
    assignment_path = "editorial/" + page + "/component-caption-assignment.json"
    prepared_path = "editorial/" + page + "/component-prepared-caption.json"
    run.save(assignment_path, revised.model_dump(mode="json"))
    phase = caption_phase(run, assignment=revised, max_turns=scope.max_caption_turns,
        name="component-caption-return", packet_view=CAPTION_DESCRIPTION_VIEW)
    prepared = finalize_caption(phase, assignment=revised, library=run.library,
        packet_view=CAPTION_DESCRIPTION_VIEW)
    run.save(prepared_path, prepared.model_dump(mode="json"))
    receipt = CaptionReturnReceipt(authority=authority_binding.model_dump(mode="json"),
        scope_sha256=digest(scope.model_dump(mode="json")),
        caption_phase=owner_producer_binding(run, phase.artifact_path).model_dump(mode="json"),
        revised_assignment=owner_producer_binding(run, assignment_path).model_dump(mode="json"),
        prepared_caption=owner_producer_binding(run, prepared_path).model_dump(mode="json"),
        retained_body_sha256=context.body.component_sha256,
        retained_effective_body_links_sha256=digest([row.model_dump(mode="json") for row in context.effective_body_links]))
    run.save("correction/caption-return.json", receipt.model_dump(mode="json"))
    return qualify_caption_return(inputs, scope, receipt=receipt.model_dump(mode="json"), roots=roots,
        library=inputs.library, authority_binding=authority_binding)



def qualify_caption_return_composition(reference: Any, *, current_authoring: Any,
        roots: Mapping[str, Any], library: Any, native_origins: Mapping[str, str] | None = None) -> QualifiedCaptionReturn:
    """Rebuild the explicit caption return from its actual request and old composition."""
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV2,
        read_model,
        validate_authoring_artifacts,
    )
    from pipeline.research.guide_correction_contracts import (
        CaptionReturnScope,
        GuideArtifactBinding,
        GuideCorrectionRequestV8,
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.runtime import canonical_bytes

    receipt = CaptionReturnReceipt.model_validate(verify_artifact_binding(reference, roots).value)
    authority = GuideArtifactBinding.model_validate(receipt.authority)
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(authority, roots).value))
    if not isinstance(request, GuideCorrectionRequestV8) or not isinstance(request.work_scope, CaptionReturnScope):
        raise ValueError("Caption composition lacks its exact typed current work request")
    scope = request.work_scope
    prior = read_model(scope.authoring, roots, GuideAuthoringArtifactsV2)
    if scope.authoring == reference or prior == current_authoring:
        raise ValueError("Caption return cannot retain itself as its prior composition")
    prepared = validate_authoring_artifacts(prior, roots, native_origins=native_origins)
    if (current_authoring.prepared_plan != prior.prepared_plan
            or current_authoring.plan_proposal != prior.plan_proposal
            or verify_artifact_binding(current_authoring.selection, roots).value
                != verify_artifact_binding(prior.selection, roots).value
            or current_authoring.producer.prepared_body != prior.producer.prepared_body
            or current_authoring.producer.body_phase != prior.producer.body_phase
            or current_authoring.producer.caption_assignment.model_dump(mode="json") != receipt.revised_assignment
            or current_authoring.producer.prepared_caption.model_dump(mode="json") != receipt.prepared_caption
            or current_authoring.producer.caption_phase.model_dump(mode="json") != receipt.caption_phase):
        raise ValueError("Caption return changed retained plan, selection, body or actual caption bindings")
    context = _caption_return_context(scope, authority_binding=authority, roots=roots,
        library=library, authoring=prior, prepared_draft=prepared)
    return _caption_return_result(context, receipt, roots=roots)


def validate_caption_return_links(rows: Sequence[Any], result: QualifiedCaptionReturn) -> None:
    result.validate()
    if [row.model_dump(mode="json") for row in rows if row.field_path != CAPTION_FIELD] != [
            row.model_dump(mode="json") for row in result.prior_effective_body_links]:
        raise ValueError("Caption return changed an effective body link")


def caption_body_display_view(page: Any) -> dict[str, Any]:
    """The unchanged displayed body, with only references that body nodes use."""
    value = page.model_dump(mode="json")
    value.pop("at_a_glance")
    references = value.pop("references")

    def used(node: Any) -> set[str]:
        if isinstance(node, dict):
            found = {node["reference_id"]} if isinstance(node.get("reference_id"), str) else set()
            return found | set().union(*(used(child) for child in node.values()))
        if isinstance(node, list):
            return set().union(*(used(child) for child in node)) if node else set()
        return set()
    ids = used(value)
    return {**value, "references": {row["id"]: row for row in references if row["id"] in ids}}


def validate_caption_return_display(prepared: Any, result: QualifiedCaptionReturn) -> None:
    """Preserve exactly what readers saw outside the owned caption."""
    result.validate()
    if caption_body_display_view(prepared.page) != caption_body_display_view(result.context.prepared_draft.page):
        raise ValueError("Caption return changed a displayed body field or reference")
