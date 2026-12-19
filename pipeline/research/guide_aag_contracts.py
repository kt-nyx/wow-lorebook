"""Versioned descriptive evidence and the deliberately small AAG writer view.

The research package retains the full checked frame.  The writer brief contains
only approved description and exact source spans: a valid package is not itself
proof that its producing model operations are authentic.  Importers additionally
authenticate the native producers through ``authenticate_aag_package``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from pipeline.contracts.guide_v2 import ID, SHA256, PageID
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    WriterGap,
    _lore_label_key,
    _target_labels,
)
from pipeline.research.guide_caption import CAPTION_FIELD
from pipeline.research.guide_delivery import (
    merge_original_records,
    original_delivery_receipt,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.models import EditorialModel, Text
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest
from pipeline.research.visual_evidence import (
    AagVisualObservationV1,
    ImageApplicabilityV1,
    ImageAssetV1,
    ImageDeliveryReceiptV1,
    resolve_image_witnesses,
    validate_visual_bundle,
    validate_visual_observations,
)


class AagEvidenceSpan(EditorialModel):
    """Exact character offsets within an actually delivered original record."""

    evidence_id: Text
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    text: Text

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start or len(self.text) != self.end - self.start:
            raise ValueError("AAG excerpt bounds do not match its literal text")
        return self


class AagDescriptiveNote(EditorialModel):
    key: ID
    kind: Literal["identity", "description", "impression"]
    text: Text
    spatial_scope: Text
    evidence_spans: Annotated[list[AagEvidenceSpan], Field(min_length=1)]


class AagObservationProposalV2(EditorialModel):
    notes: list[AagDescriptiveNote]
    writer_gaps: list[WriterGap]


class AagObservationDecisionV2(EditorialModel):
    note_key: ID
    decision: Literal["approve", "reject"]
    evidence_ids: Annotated[list[Text], Field(min_length=1)]
    reason: Text


class AagObservationAssessmentV2(EditorialModel):
    proposal_sha256: SHA256
    frame_sha256: SHA256
    decisions: list[AagObservationDecisionV2]
    writer_gaps: list[WriterGap]


class AagPhaseOrigin(EditorialModel):
    role: Text
    run_id: Text
    operation_id: Text
    artifact_path: Text
    phase_input_sha256: SHA256
    output_sha256: SHA256
    original_delivery: dict[str, Any]


class DescriptiveResearchPackageV2(EditorialModel):
    schema_version: Literal["descriptive_research_package.v2"] = "descriptive_research_package.v2"
    page_id: PageID
    page_kind: Literal["zone", "instance"]
    page_name: Text
    depiction_key: Text
    seed_sha256: SHA256
    frame: dict[str, Any]
    frame_sha256: SHA256
    proposal: AagObservationProposalV2
    assessment: AagObservationAssessmentV2
    accepted_notes: list[AagDescriptiveNote]
    writer_gaps: list[WriterGap]
    source_records: list[dict[str, Any]]
    approved_lore_targets: list[ApprovedLoreTarget] = Field(default_factory=list)
    origins: list[AagPhaseOrigin]
    package_sha256: SHA256

    @property
    def ready(self) -> bool:
        return bool(self.accepted_notes) and not any(g.material for g in self.writer_gaps)


class AagWriterNote(EditorialModel):
    key: ID
    kind: Literal["identity", "description", "impression"]
    text: Text
    spatial_scope: Text
    evidence_ids: Annotated[list[Text], Field(min_length=1)]


class AagExcerptBinding(EditorialModel):
    parent_evidence_id: Text
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    text: Text
    evidence_id: Text


class DescriptiveWriterBriefV1(EditorialModel):
    schema_version: Literal["descriptive_writer_brief.v1"] = "descriptive_writer_brief.v1"
    page_id: PageID
    page_kind: Literal["zone", "instance"]
    page_name: Text
    package_sha256: SHA256
    notes: Annotated[list[AagWriterNote], Field(min_length=1)]
    source_records: Annotated[list[dict[str, Any]], Field(min_length=1)]
    excerpt_derivations: list[AagExcerptBinding]
    approved_lore_targets: list[ApprovedLoreTarget] = Field(default_factory=list)

    @property
    def brief_sha256(self) -> str:
        return digest(self.model_dump(mode="json"))


class AagDescriptiveNoteV3(EditorialModel):
    key: ID
    kind: Literal["identity", "description", "impression"]
    text: Text
    spatial_scope: Text
    evidence_spans: list[AagEvidenceSpan]
    visual_observation_ids: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def witnessed(self):
        if not self.evidence_spans and not self.visual_observation_ids:
            raise ValueError("AAG descriptive note requires text or visual evidence")
        if len(set(self.visual_observation_ids)) != len(self.visual_observation_ids):
            raise ValueError("Duplicate AAG visual observation reference")
        return self


class AagEditorialOrientationV1(EditorialModel):
    text: Text
    note_keys: Annotated[list[ID], Field(min_length=1)]


class AagObservationProposalV3(EditorialModel):
    notes: list[AagDescriptiveNoteV3]
    selected_note_keys: list[ID]
    orientation: AagEditorialOrientationV1 | None
    writer_gaps: list[WriterGap]
    visual_observations: list[AagVisualObservationV1] = Field(default_factory=list)


class AagObservationDecisionV3(EditorialModel):
    note_key: ID
    decision: Literal["approve", "reject"]
    evidence_ids: list[Text]
    reason: Text
    visual_observation_ids: list[Text] = Field(default_factory=list)


class AagObservationAssessmentV3(EditorialModel):
    proposal_sha256: SHA256
    frame_sha256: SHA256
    decisions: list[AagObservationDecisionV3]
    orientation_decision: Literal["approve", "reject"] | None
    writer_gaps: list[WriterGap]


class DescriptiveResearchPackageV3(DescriptiveResearchPackageV2):
    schema_version: Literal["descriptive_research_package.v3"] = "descriptive_research_package.v3"
    proposal: AagObservationProposalV3
    assessment: AagObservationAssessmentV3
    accepted_notes: list[AagDescriptiveNoteV3]
    selected_note_keys: list[ID]
    excluded_selected_keys: list[ID]
    accepted_orientation: AagEditorialOrientationV1 | None
    visual_observations: list[AagVisualObservationV1] = Field(default_factory=list)
    image_assets: list[ImageAssetV1] = Field(default_factory=list)
    image_applicabilities: list[ImageApplicabilityV1] = Field(default_factory=list)
    image_deliveries: list[ImageDeliveryReceiptV1] = Field(default_factory=list)

    @property
    def ready(self) -> bool:
        return bool(self.selected_note_keys) and not any(g.material for g in self.writer_gaps)


class AagWriterNoteV2(AagWriterNote):
    evidence_ids: list[Text]
    visual_observation_ids: list[Text] = Field(default_factory=list)


class DescriptiveWriterBriefV2(DescriptiveWriterBriefV1):
    schema_version: Literal["descriptive_writer_brief.v2"] = "descriptive_writer_brief.v2"
    notes: Annotated[list[AagWriterNoteV2], Field(min_length=1)]
    source_records: list[dict[str, Any]]
    orientation: AagEditorialOrientationV1 | None
    visual_observations: list[AagVisualObservationV1] = Field(default_factory=list)


class PlaceUnderstandingV1(EditorialModel):
    """A supported reading of the place, rather than proposed public wording."""

    text: Text
    support_note_keys: Annotated[list[ID], Field(min_length=1)]
    representative_basis: Text
    scope_limits: list[Text]


class PlaceResearchProposalV1(EditorialModel):
    notes: list[AagDescriptiveNoteV3]
    understanding: PlaceUnderstandingV1 | None
    limitations: list[Text]
    writer_gaps: list[WriterGap]
    visual_observations: list[AagVisualObservationV1] = Field(default_factory=list)


class PlaceResearchAssessmentV1(EditorialModel):
    proposal_sha256: SHA256
    frame_sha256: SHA256
    decisions: list[AagObservationDecisionV3]
    understanding_decision: Literal["approve", "reject"] | None
    descriptive_adequacy: Literal["sufficient", "limited", "unusable"]
    adequacy_reason: Text
    writer_gaps: list[WriterGap]


class DescriptiveResearchPackageV4(DescriptiveResearchPackageV2):
    schema_version: Literal["descriptive_research_package.v4"] = "descriptive_research_package.v4"
    proposal: PlaceResearchProposalV1
    assessment: PlaceResearchAssessmentV1
    accepted_notes: list[AagDescriptiveNoteV3]
    research_input: dict[str, Any]
    accepted_understanding: PlaceUnderstandingV1 | None
    limitations: list[Text]
    visual_observations: list[AagVisualObservationV1] = Field(default_factory=list)
    image_assets: list[ImageAssetV1] = Field(default_factory=list)
    image_applicabilities: list[ImageApplicabilityV1] = Field(default_factory=list)
    image_deliveries: list[ImageDeliveryReceiptV1] = Field(default_factory=list)

    @property
    def ready(self) -> bool:
        return (bool(self.accepted_notes) and self.accepted_understanding is not None
            and self.assessment.descriptive_adequacy != "unusable"
            and not any(g.material for g in self.writer_gaps))

    @property
    def adequate(self) -> bool:
        return self.ready and self.assessment.descriptive_adequacy == "sufficient"

    @property
    def selected_note_keys(self) -> list[str]:
        return [note.key for note in self.accepted_notes]

    @property
    def excluded_selected_keys(self) -> list[str]:
        return [row.note_key for row in self.assessment.decisions if row.decision == "reject"]


class DescriptiveWriterBriefV3(DescriptiveWriterBriefV1):
    schema_version: Literal["descriptive_writer_brief.v3"] = "descriptive_writer_brief.v3"
    notes: Annotated[list[AagWriterNoteV2], Field(min_length=1)]
    source_records: list[dict[str, Any]]
    understanding: PlaceUnderstandingV1
    limitations: list[Text]
    visual_observations: list[AagVisualObservationV1] = Field(default_factory=list)


def decode_aag_package(value: dict[str, Any]) -> DescriptiveResearchPackageV2 | DescriptiveResearchPackageV3:
    models = {"descriptive_research_package.v2": DescriptiveResearchPackageV2,
        "descriptive_research_package.v3": DescriptiveResearchPackageV3,
        "descriptive_research_package.v4": DescriptiveResearchPackageV4}
    if value.get("schema_version") not in models:
        raise ValueError("Unknown AAG research package version")
    return models[value["schema_version"]].model_validate_json(__import__("json").dumps(value))


def decode_aag_brief(value: dict[str, Any]) -> DescriptiveWriterBriefV1 | DescriptiveWriterBriefV2:
    models = {"descriptive_writer_brief.v1": DescriptiveWriterBriefV1,
        "descriptive_writer_brief.v2": DescriptiveWriterBriefV2,
        "descriptive_writer_brief.v3": DescriptiveWriterBriefV3}
    if value.get("schema_version") not in models:
        raise ValueError("Unknown AAG writer brief version")
    return models[value["schema_version"]].model_validate_json(__import__("json").dumps(value))


def aag_effective_selection(proposal: AagObservationProposalV3,
        assessment: AagObservationAssessmentV3) -> tuple[list[str], list[str]]:
    approved = {d.note_key for d in assessment.decisions if d.decision == "approve"}
    return ([key for key in proposal.selected_note_keys if key in approved],
        [key for key in proposal.selected_note_keys if key not in approved])


def aag_accepted_orientation(proposal: AagObservationProposalV3,
        assessment: AagObservationAssessmentV3) -> AagEditorialOrientationV1 | None:
    selected, _ = aag_effective_selection(proposal, assessment)
    return (proposal.orientation if proposal.orientation is not None
        and assessment.orientation_decision == "approve"
        and set(proposal.orientation.note_keys) <= set(selected) else None)


def _gaps(gaps: list[WriterGap]) -> None:
    if (len({g.key for g in gaps}) != len(gaps)
            or any(g.field_path != CAPTION_FIELD for g in gaps)):
        raise ValueError("AAG gaps require unique keys and the At-a-Glance field")


def validate_aag_proposal(proposal: AagObservationProposalV2, *, originals: Mapping[str, dict[str, Any]]) -> None:
    if isinstance(proposal, PlaceResearchProposalV1):
        from pipeline.research.place_research import validate_place_proposal

        validate_place_proposal(proposal, originals=originals)
        return
    _gaps(proposal.writer_gaps)
    if len({n.key for n in proposal.notes}) != len(proposal.notes):
        raise ValueError("Duplicate AAG descriptive note")
    if not proposal.notes and not any(g.material for g in proposal.writer_gaps):
        raise ValueError("Empty descriptive research requires an explicit source gap")
    if isinstance(proposal, AagObservationProposalV3):
        keys = {n.key for n in proposal.notes}
        if (len(set(proposal.selected_note_keys)) != len(proposal.selected_note_keys)
                or set(proposal.selected_note_keys) - keys):
            raise ValueError("AAG selection requires unique existing candidate keys")
        if not proposal.selected_note_keys and not any(g.material for g in proposal.writer_gaps):
            raise ValueError("Empty AAG selection requires a material source gap")
        if proposal.orientation is not None and (len(set(proposal.orientation.note_keys))
                != len(proposal.orientation.note_keys) or
                set(proposal.orientation.note_keys) - set(proposal.selected_note_keys)):
            raise ValueError("AAG orientation must reference unique selected notes")
        visual_ids = {v.id for v in proposal.visual_observations}
        if len(visual_ids) != len(proposal.visual_observations) or visual_ids & originals.keys():
            raise ValueError("AAG visual evidence identities collide or repeat")
        if any(set(n.visual_observation_ids) - visual_ids for n in proposal.notes):
            raise ValueError("AAG note cites unavailable visual observations")
    for note in proposal.notes:
        for span in note.evidence_spans:
            row = originals.get(span.evidence_id)
            if row is None or row["text"][span.start:span.end] != span.text:
                raise ValueError("AAG note cites an undelivered or changed original span")
    for gap in proposal.writer_gaps:
        if set(gap.evidence_ids) - originals.keys():
            raise ValueError("AAG source gap cites undelivered evidence")


def validate_aag_assessment(assessment: AagObservationAssessmentV2, *,
        proposal: AagObservationProposalV2, frame_sha256: str,
        originals: Mapping[str, dict[str, Any]]) -> None:
    if isinstance(proposal, PlaceResearchProposalV1):
        from pipeline.research.place_research import validate_place_assessment

        validate_place_assessment(assessment, proposal=proposal, frame_sha256=frame_sha256, originals=originals)
        return
    if (assessment.proposal_sha256 != digest(proposal.model_dump(mode="json"))
            or assessment.frame_sha256 != frame_sha256):
        raise ValueError("AAG descriptive check binds another proposal or frame")
    keys = [d.note_key for d in assessment.decisions]
    if len(keys) != len(set(keys)) or set(keys) != {n.key for n in proposal.notes}:
        raise ValueError("AAG checker must decide every exact note once")
    if isinstance(proposal, AagObservationProposalV3):
        if not isinstance(assessment, AagObservationAssessmentV3):
            raise ValueError("AAG proposal and checker versions differ")
        if (proposal.orientation is None) != (assessment.orientation_decision is None):
            raise ValueError("AAG checker must decide the exact supplied orientation")
        notes = {n.key: n for n in proposal.notes}
        for decision in assessment.decisions:
            note = notes[decision.note_key]
            if not decision.evidence_ids and not decision.visual_observation_ids:
                raise ValueError("AAG decision requires original or visual witnesses")
            if decision.decision == "approve" and not {s.evidence_id for s in note.evidence_spans} <= set(decision.evidence_ids):
                raise ValueError("AAG approval lacks every attached passage's original witness")
            if decision.decision == "approve" and not set(note.visual_observation_ids) <= set(decision.visual_observation_ids):
                raise ValueError("AAG approval lacks its visual observation witnesses")
            if set(decision.visual_observation_ids) - {v.id for v in proposal.visual_observations}:
                raise ValueError("AAG check cites unavailable visual observations")
    _gaps(assessment.writer_gaps)
    if any(set(d.evidence_ids) - originals.keys() for d in assessment.decisions):
        raise ValueError("AAG check cites undelivered original proof")
    if any(set(g.evidence_ids) - originals.keys() for g in assessment.writer_gaps):
        raise ValueError("AAG check gap cites undelivered original proof")
    # Validate the complete cross-payload return before the native terminal is
    # accepted, so a checker can correct a malformed gap within this phase.
    retained_aag_gaps(proposal, assessment)


def retained_aag_gaps(proposal: AagObservationProposalV2,
        assessment: AagObservationAssessmentV2) -> list[WriterGap]:
    """Keep exact owner gaps, and explain a wholly rejected descriptive basis."""
    if isinstance(proposal, PlaceResearchProposalV1):
        from pipeline.research.place_research import retained_place_gaps

        return retained_place_gaps(proposal, assessment)
    merged = {g.key: g for g in proposal.writer_gaps}
    for gap in assessment.writer_gaps:
        if gap.key in merged and merged[gap.key] != gap:
            raise ValueError("AAG independent check rewrote a source-owner gap: " + gap.key
                + ". Omit the already retained gap or repeat its exact complete object; "
                "use a distinct key for a separate independent finding.")
        merged[gap.key] = gap
    usable = (bool(aag_effective_selection(proposal, assessment)[0])
        if isinstance(proposal, AagObservationProposalV3) else
        any(d.decision == "approve" for d in assessment.decisions))
    if not usable and not any(g.material for g in merged.values()):
        gap = WriterGap(key="aag-no-approved-description", field_path=CAPTION_FIELD,
            explanation=("No explicitly selected descriptive note passed its independent source, scope and safety check."
                if isinstance(proposal, AagObservationProposalV3) else
                "No descriptive note passed its independent source, scope and safety check."),
            material=True, evidence_ids=sorted({eid for d in assessment.decisions for eid in d.evidence_ids}))
        if gap.key in merged:
            raise ValueError("AAG source gap uses a reserved empty-description key")
        merged[gap.key] = gap
    return list(merged.values())


def validate_aag_package(package: DescriptiveResearchPackageV2, *, library: Any) -> None:
    if isinstance(package, DescriptiveResearchPackageV4):
        from pipeline.research.place_research import validate_place_package

        validate_place_package(package, library=library)
        return
    value = package.model_dump(mode="json", exclude={"package_sha256"})
    if package.package_sha256 != digest(value) or package.frame_sha256 != digest(package.frame):
        raise ValueError("AAG research package or checked frame changed")
    if not package.page_id.startswith(package.page_kind + "-"):
        raise ValueError("AAG place identity and kind differ")
    subject = package.frame.get("subject", {})
    if (subject.get("id"), subject.get("kind"), subject.get("name")) != (
            package.page_id, package.page_kind, package.page_name):
        raise ValueError("AAG package identity differs from its checked source frame")
    records = packet_original_records(package.model_dump(mode="json"))
    validate_original_records(library, records)
    validate_aag_proposal(package.proposal, originals=records)
    validate_aag_assessment(package.assessment, proposal=package.proposal,
        frame_sha256=package.frame_sha256, originals=records)
    for target in package.approved_lore_targets:
        if set(target.evidence_ids) - records.keys():
            raise ValueError("AAG link target lacks accepted original proof")
        observed = {_lore_label_key(s) for s in _target_labels(target, library, target.evidence_ids)}
        if not target.labels or any(_lore_label_key(s) not in observed for s in target.labels):
            raise ValueError("AAG link target lacks its actual observed label/destination witness")
    approved = {d.note_key for d in package.assessment.decisions if d.decision == "approve"}
    if package.accepted_notes != [n for n in package.proposal.notes if n.key in approved]:
        raise ValueError("AAG package changed independently approved meanings")
    if isinstance(package, DescriptiveResearchPackageV3):
        selected, excluded = aag_effective_selection(package.proposal, package.assessment)
        if (package.selected_note_keys != selected or package.excluded_selected_keys != excluded
                or package.accepted_orientation != aag_accepted_orientation(package.proposal, package.assessment)
                or package.visual_observations != package.proposal.visual_observations):
            raise ValueError("AAG package changed explicit selection, exclusions or orientation")
        validate_visual_observations(package.visual_observations, package.image_assets,
            package.image_applicabilities, frame_sha256=package.frame_sha256)
        for app in package.image_applicabilities:
            if app.depiction_key != package.depiction_key:
                raise ValueError("AAG image applicability belongs to another depiction")
        if package.image_assets:
            resolve_image_witnesses(package.image_applicabilities, package.image_assets,
                originals=records, store=getattr(library, "store", None))
        if package.visual_observations:
            validate_visual_bundle(package.visual_observations, package.image_assets,
                package.image_applicabilities, package.image_deliveries,
                frame_sha256=package.frame_sha256,
                store=getattr(library, "store", None), originals=records,
                producer_operations={o.role: (o.run_id, o.operation_id) for o in package.origins})
    _gaps(package.writer_gaps)
    if package.writer_gaps != retained_aag_gaps(package.proposal, package.assessment):
        raise ValueError("AAG package changed retained source/check gaps")
    if [o.role for o in package.origins] != ["source", "independent_check"]:
        raise ValueError("AAG package requires both actual research producers")


def _crop_original(library: Any, parent: dict[str, Any], span: AagEvidenceSpan) -> dict[str, Any]:
    selection = parent.get("block_id")
    if selection is None:
        selection = parent.get("block_index")
    if selection is None or parent.get("pointer_status") != "resolved":
        raise ValueError("AAG descriptive excerpt needs a resolved literal source block")
    left = parent["start"] + span.start
    result = library.read(parent["document_id"], selection, start=left, max_chars=span.end - span.start)
    rows = result["units"]
    if (len(rows) != 1 or rows[0]["text"] != span.text or rows[0]["start"] != left
            or rows[0]["end"] != parent["start"] + span.end):
        raise ValueError("AAG cropped original does not reproduce its exact source span")
    # URLs, headings, context spans and neighboring plot prose are intentionally
    # private. These are genuine original fields, not a rewritten quotation.
    return {key: rows[0][key] for key in ("evidence_id", "document_id", "text", "start", "end")}


def build_aag_writer_brief(package: DescriptiveResearchPackageV2, *, library: Any) -> DescriptiveWriterBriefV1:
    validate_aag_package(package, library=library)
    if not package.ready:
        raise ValueError("AAG writer cannot consume incomplete descriptive research")
    originals = packet_original_records(package.model_dump(mode="json"))
    notes, derivations, records = [], [], {}
    selected_notes = package.accepted_notes
    if isinstance(package, DescriptiveResearchPackageV3):
        by_key = {n.key: n for n in package.accepted_notes}
        selected_notes = [by_key[key] for key in package.selected_note_keys]
    for note in selected_notes:
        ids = []
        for span in note.evidence_spans:
            crop = _crop_original(library, originals[span.evidence_id], span)
            records[crop["evidence_id"]] = crop
            ids.append(crop["evidence_id"])
            binding = AagExcerptBinding(parent_evidence_id=span.evidence_id, start=span.start,
                end=span.end, text=span.text, evidence_id=crop["evidence_id"])
            if binding not in derivations:
                derivations.append(binding)
        note_model = AagWriterNoteV2 if isinstance(package, (DescriptiveResearchPackageV3, DescriptiveResearchPackageV4)) else AagWriterNote
        extra = ({"visual_observation_ids": note.visual_observation_ids}
            if isinstance(package, (DescriptiveResearchPackageV3, DescriptiveResearchPackageV4)) else {})
        notes.append(note_model(key=note.key, kind=note.kind, text=note.text,
            spatial_scope=note.spatial_scope, evidence_ids=list(dict.fromkeys(ids)), **extra))
    # A caption need not link anything. A target is offered only if its actual
    # approved label occurs in a delivered descriptive original, with crop proof.
    targets = []
    for target in package.approved_lore_targets:
        from urllib.parse import unquote, urlparse

        title = unquote(urlparse(target.wiki_url).path.rsplit("/", 1)[-1]).replace("_", " ")
        descriptions = " ".join(row["text"] for row in records.values())
        # An innocuous alias must not expose an unrevealed identity through
        # either another label or the destination's human-readable page title.
        if not title or any(label not in descriptions for label in [title, *target.labels]):
            continue
        witnesses = [eid for eid, row in records.items() if any(label in row["text"] for label in target.labels)]
        if witnesses:
            targets.append(target.model_copy(update={"evidence_ids": witnesses}))
    brief_model = DescriptiveWriterBriefV2 if isinstance(package, DescriptiveResearchPackageV3) else DescriptiveWriterBriefV1
    extra = {}
    if isinstance(package, DescriptiveResearchPackageV3):
        visual_ids = {vid for n in selected_notes for vid in n.visual_observation_ids}
        extra = {"orientation": package.accepted_orientation,
            "visual_observations": [v for v in package.visual_observations if v.id in visual_ids]}
    elif isinstance(package, DescriptiveResearchPackageV4):
        brief_model = DescriptiveWriterBriefV3
        visual_ids = {vid for n in selected_notes for vid in n.visual_observation_ids}
        extra = {"understanding": package.accepted_understanding, "limitations": package.limitations,
            "visual_observations": [v for v in package.visual_observations if v.id in visual_ids]}
    return brief_model(page_id=package.page_id, page_kind=package.page_kind,
        page_name=package.page_name, package_sha256=package.package_sha256, notes=notes,
        source_records=list(records.values()), excerpt_derivations=derivations, approved_lore_targets=targets, **extra)


def validate_aag_brief(brief: DescriptiveWriterBriefV1, *, package: DescriptiveResearchPackageV2,
        library: Any) -> None:
    expected = build_aag_writer_brief(package, library=library)
    if brief != expected:
        raise ValueError("AAG writer brief differs from its approved descriptive package")
    validate_original_records(library, packet_original_records(brief.model_dump(mode="json")))


def aag_review_originals(package: DescriptiveResearchPackageV2, brief: DescriptiveWriterBriefV1,
        *, library: Any) -> dict[str, dict[str, Any]]:
    """Reviewers get full context, even when a whole-span crop kept its old ID."""
    validate_aag_brief(brief, package=package, library=library)
    # Retain the full package for audit, but do not redeliver unrelated historical
    # source-owner reads to this narrow review. All frame guards, accepted note
    # parents and writer excerpts remain present with their canonical qualifiers.
    notes = package.accepted_notes
    if isinstance(package, DescriptiveResearchPackageV3):
        notes = [n for n in notes if n.key in package.selected_note_keys]
    ids = referenced_evidence(package.frame, notes) | set(
        packet_original_records(brief.model_dump(mode="json")))
    return merge_original_records({eid: {k: v for k, v in library.record(eid).items() if k != "pointer"}
        for eid in sorted(ids)})


def phase_origin(phase: Any, *, role: str, packet: dict[str, Any], run_id: str) -> AagPhaseOrigin:
    import json

    artifact = getattr(phase, "artifact", {})
    history = (getattr(phase, "delivered_history", None)
        or getattr(phase, "history", None) or artifact.get("history"))
    artifact_path = getattr(phase, "artifact_path", None) or getattr(phase, "path", None)
    operation_id = getattr(phase, "operation_id", None) or artifact.get("header", {}).get("model_operation_id")
    model_payload = getattr(phase, "payload", None)
    payload = model_payload.model_dump(mode="json") if model_payload is not None else artifact.get("payload")
    if (not artifact_path or not operation_id or payload is None
            or not history or history[0].get("role") != "user"):
        raise ValueError("AAG producer lacks actual native input history")
    actual = history[0]["content"]
    actual = json.loads(actual) if isinstance(actual, str) else actual
    if {k: v for k, v in actual.items() if k != "source_discovery_leads"} != packet:
        raise ValueError("AAG actual native input differs from its declared packet")
    originals = phase_original_records(phase)
    return AagPhaseOrigin(role=role, run_id=run_id, operation_id=operation_id,
        artifact_path=artifact_path, phase_input_sha256=digest({"packet": actual,
            "prior_history": None, "authorized_registry_corrections": None}),
        output_sha256=digest(payload),
        original_delivery=original_delivery_receipt(originals))


def authenticate_aag_phase(origin: AagPhaseOrigin, *, root: Any, model: Any,
        terminal: str, expected_packet: dict[str, Any], expected_payload: Any) -> Any:
    """Check a saved judgment against its real manifested native operation."""
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        verify_native_producer,
    )

    if origin.run_id != root.manifest["frozen"]["run_id"]:
        raise ValueError("AAG producer belongs to another run")
    root.read(origin.artifact_path, manifested=True)
    phase = _completed_phase(root, origin.artifact_path)
    verify_native_producer(root, phase)
    action, _ = authenticated_native_action(root, origin.operation_id, phase.artifact["history"])
    payload = expected_payload.model_dump(mode="json")
    header = phase.artifact["header"]
    if (header["schema_version"] != model.__name__ + ".v1"
            or header["model_operation_id"] != origin.operation_id
            or action.get("name") != terminal or action.get("arguments") != payload
            or phase.artifact["payload"] != payload
            or header.get("input_hashes", {}).get("packet") != origin.phase_input_sha256
            or phase_origin(phase, role=origin.role, packet=expected_packet,
                run_id=origin.run_id) != origin):
        raise ValueError("AAG retained decision differs from its actual native operation")
    return phase
