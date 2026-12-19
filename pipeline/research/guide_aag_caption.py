"""The small description writer; private research never enters its request."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any, Literal

from pipeline.contracts.guide_v2 import SHA256
from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_aag_contracts import (
    AagPhaseOrigin,
    DescriptiveResearchPackageV2,
    DescriptiveResearchPackageV3,
    DescriptiveResearchPackageV4,
    DescriptiveWriterBriefV1,
    DescriptiveWriterBriefV2,
    DescriptiveWriterBriefV3,
    authenticate_aag_phase,
    phase_origin,
    validate_aag_brief,
)
from pipeline.research.guide_authoring import AuthorFieldEvidence, _evidence, _lore_label_key
from pipeline.research.guide_caption import CAPTION_FIELD, CaptionProducer, CaptionResult
from pipeline.research.guide_delivery import (
    original_delivery_receipt,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_prompts import AAG_DRAFT_BASE_POLICY
from pipeline.research.models import EditorialModel, validate_evidence_references
from pipeline.research.runtime import digest
from pipeline.research.visual_evidence import visual_evidence_pointers

AAG_DRAFT_POLICY_VERSION = "aag_description_writer.v2"
AAG_DRAFT_POLICY_VERSION_V3 = "aag_description_writer.v3"
AAG_DRAFT_INSTRUCTION = """Describe this place to someone who has never been
there. Give a vivid, coherent sense of what it looks and feels like in one or two
short, natural sentences, written from within the world. Choose details that
create that impression rather than listing features. Use clear, flowing language;
do not force a metaphor or make the place distinctive by inventing details.
Use lore or a name only when essential to what the place is. Do not explain its
history, current affairs, changes over time or plot.

Use the supplied descriptive notes and exact excerpts. You may express an
impression supported by their circumstances; literal sensory or physical claims
need excerpt support at the stated scope. Return the supplied page_id and
assignment_sha256. Cite delivered excerpt IDs. Optional links must use an
approved target and its exact label. Keep your short rationale private. If the
description cannot be supported, return text=null and a focused material
writer_gap for /at_a_glance/text. Revision feedback, when present, concerns only
this caption; previous wording is not evidence.
"""

AAG_DRAFT_CORE_V3 = """Write an interesting, vivid description of {place} for someone who has
never been there, in one or two brief, flowing sentences of in-world prose.

Choose details for the picture they make together, so the reader can
imagine the place's environment and particular character. Let that character
come through without explaining what the reader should feel. One sentence
is enough; a second should deepen the same picture.

Use the supplied descriptive material within its stated scope. Notes guide
you; they are not a checklist. Express supported impressions in your own
words without inventing physical details, sensations, actions or lore.
Include names only when they help identify or describe the place. Describe
the place itself, rather than recounting events, explaining changes over
time, or listing unrelated sights.
"""

AAG_DRAFT_EXAMPLES_V3 = """These fictional examples show how supported details can make a picture.
They are not wording or sentence patterns to copy. Use only the actual
source material supplied for your assignment.

Source: Plank paths connect villages raised on stilts across a marsh.
Dense reeds taller than an adult line both sides of the paths.
Caption: Reeds taller than a traveller hem in the plank paths linking
the marsh's stilt villages.

Source: An archive has reading rooms cut into the walls of a mountain
shaft on six levels. Scribes lower baskets of manuscripts between those
levels on ropes.
Caption: In the mountain archive, six levels of reading rooms surround an
open shaft. Manuscripts ride between them in baskets on ropes.
"""

AAG_DRAFT_MECHANICS_V3 = """Return the supplied page_id and assignment_sha256 in the existing
structured response. Cite only delivered excerpt IDs or selected typed visual
observation IDs. The full checked passages authorize supported descriptive
meaning within their stated scope even when a note omits a word or detail.
Private verification material is not available writing evidence. Visual
observations are separately checked descriptions, not textual quotations.
Optional links must use a supplied approved target and its exact label.
Keep the short rationale private. If no honest relevant caption can be
supported, return text=null and a focused material writer_gap at
/at_a_glance/text. Safe but limited material can support a preview; missing a
preferred mood or a second feature is not a source gap. Revision feedback,
when present, concerns only this caption; previous wording is not evidence.
"""

AAG_DRAFT_INSTRUCTION_V3 = "\n".join((AAG_DRAFT_CORE_V3,
    AAG_DRAFT_EXAMPLES_V3, AAG_DRAFT_MECHANICS_V3))

AAG_DRAFT_POLICY_VERSION_V4 = "aag_place_writer.v1"
AAG_DRAFT_INSTRUCTION_V4 = """Describe {place} to someone who has never been there, in one or two short,
flowing sentences of in-world prose. Make it interesting to picture what the
place looks and feels like. Use the supplied understanding and evidence to
create one overall impression, in your own words. Names and lore should help
describe or identify the place. Describe the place itself; do not summarize
events, explain changes over time, or tour separate sights. Keep physical
details and supported impressions within the evidence's scope.

Return the supplied page_id and assignment_sha256. Cite delivered excerpt or
visual observation IDs; optional links use approved targets and labels. Keep
your short rationale private. If no honest description is supportable, return
text=null with a focused material writer_gap at /at_a_glance/text. Previous
wording and correction feedback are not evidence.
"""


AAG_DRAFT_POLICY_VERSION_V5 = "aag_place_writer.v2"
AAG_DRAFT_INSTRUCTION_V5 = """Give a newcomer an evocative, atmospheric portrait of {place} in one or two
short, flowing sentences of in-world prose. Let supported concrete details
create one picture of what the place looks and feels like.

One sentence is enough; add a second only if it deepens that image. Inhabitants
and activity can shape the setting, but do not turn aside into a profile of
someone's services, situation or affairs. Prefer familiar descriptive phrasing
to unexplained minor names; keep names and lore that give the place its identity.
Use the supplied understanding and evidence within their scope.
Do not recap events or explain changes over time.

Return the supplied page_id and assignment_sha256. Cite delivered excerpt or
visual observation IDs; optional links use approved targets and labels. Keep
your short rationale private. If no honest description is supportable, return
text=null with a focused material writer_gap at /at_a_glance/text. Previous
wording and correction feedback are not evidence.
"""


class PreparedAagCaptionV2(EditorialModel):
    schema_version: Literal["prepared_aag_caption.v2"] = "prepared_aag_caption.v2"
    package: DescriptiveResearchPackageV2
    brief: DescriptiveWriterBriefV1
    assignment_sha256: SHA256
    policy_sha256: SHA256
    result: CaptionResult
    result_sha256: SHA256
    producer: CaptionProducer
    original_delivery: dict[str, Any]
    field_sources: dict[str, list[SourcePointer]]
    revision_guidance: dict[str, Any] | None = None
    component_sha256: SHA256

    @property
    def ready(self) -> bool:
        return self.result.text is not None and not any(g.material for g in self.result.writer_gaps)

    @property
    def field_evidence(self) -> list[AuthorFieldEvidence]:
        return ([AuthorFieldEvidence(field_path=CAPTION_FIELD, evidence_ids=self.result.evidence_ids)]
            if self.result.text is not None else [])


class PreparedAagCaptionV3(PreparedAagCaptionV2):
    schema_version: Literal["prepared_aag_caption.v3"] = "prepared_aag_caption.v3"
    package: DescriptiveResearchPackageV3
    brief: DescriptiveWriterBriefV2


class PreparedAagCaptionV4(PreparedAagCaptionV2):
    schema_version: Literal["prepared_aag_caption.v4"] = "prepared_aag_caption.v4"
    package: DescriptiveResearchPackageV4
    brief: DescriptiveWriterBriefV3


def decode_aag_caption(value: dict[str, Any]) -> PreparedAagCaptionV2 | PreparedAagCaptionV3 | PreparedAagCaptionV4:
    models = {"prepared_aag_caption.v2": PreparedAagCaptionV2,
        "prepared_aag_caption.v3": PreparedAagCaptionV3, "prepared_aag_caption.v4": PreparedAagCaptionV4}
    if value.get("schema_version") not in models:
        raise ValueError("Unknown prepared AAG caption version")
    return models[value["schema_version"]].model_validate_json(__import__("json").dumps(value))


def aag_caption_policy_sha256(semantic_version: int = 2) -> str:
    if semantic_version not in {2, 3, 4, 5}:
        raise ValueError("Unknown AAG writer semantic version")
    versions = {2: (AAG_DRAFT_POLICY_VERSION, AAG_DRAFT_INSTRUCTION),
        3: (AAG_DRAFT_POLICY_VERSION_V3, AAG_DRAFT_INSTRUCTION_V3),
        4: (AAG_DRAFT_POLICY_VERSION_V4, AAG_DRAFT_INSTRUCTION_V4),
        5: (AAG_DRAFT_POLICY_VERSION_V5, AAG_DRAFT_INSTRUCTION_V5)}
    return digest({"version": versions[semantic_version][0], "instruction": versions[semantic_version][1],
        "shared": AAG_DRAFT_BASE_POLICY})


def _caption_semantic_version(brief: DescriptiveWriterBriefV1, *, policy_sha256: str | None = None) -> int:
    allowed = ((4, 5) if isinstance(brief, DescriptiveWriterBriefV3)
        else (3,) if isinstance(brief, DescriptiveWriterBriefV2) else (2,))
    if policy_sha256 is None:
        return allowed[0]
    for version in allowed:
        if policy_sha256 == aag_caption_policy_sha256(version):
            return version
    raise ValueError("AAG caption has an unknown or incompatible writer policy")


def _run_writer_semantic_version(run: Any, brief: DescriptiveWriterBriefV1) -> int:
    if not isinstance(brief, DescriptiveWriterBriefV3):
        return _caption_semantic_version(brief)
    profile = getattr(run, "manifest", {}).get("frozen", {}).get("aag_writer_profile", AAG_DRAFT_POLICY_VERSION_V4)
    versions = {AAG_DRAFT_POLICY_VERSION_V4: 4, AAG_DRAFT_POLICY_VERSION_V5: 5}
    if profile not in versions:
        raise ValueError("Unknown frozen AAG writer profile")
    return versions[profile]


def _guidance(previous: PreparedAagCaptionV2 | None, feedback: Sequence[str]) -> dict[str, Any] | None:
    if previous is None:
        if feedback:
            raise ValueError("Initial AAG drafting cannot inherit correction feedback")
        return None
    if not feedback or any(not isinstance(v, str) or not v.strip() for v in feedback):
        raise ValueError("AAG revision requires explicit focused feedback")
    return {"previous_result_sha256": previous.result_sha256, "previous_text": previous.result.text,
        "previous_evidence_ids": previous.result.evidence_ids, "feedback": list(feedback)}


def aag_caption_packet(brief: DescriptiveWriterBriefV1, *,
        revision_guidance: dict[str, Any] | None = None, semantic_version: int | None = None) -> dict[str, Any]:
    semantic_version = _caption_semantic_version(brief) if semantic_version is None else semantic_version
    _caption_semantic_version(brief, policy_sha256=aag_caption_policy_sha256(semantic_version))
    # Deliberate allowlist: no frame, headings, excerpt ancestry, checker reasons,
    # timelines, source URLs or package proposal can drift into the writer view.
    packet = {key: value for key, value in brief.model_dump(mode="json").items()
        if key in {"page_id", "page_kind", "page_name", "package_sha256", "notes",
            "source_records", "approved_lore_targets"}}
    v3 = isinstance(brief, DescriptiveWriterBriefV2)
    v4 = isinstance(brief, DescriptiveWriterBriefV3)
    if v4:
        packet.update(understanding=brief.understanding.model_dump(mode="json"),
            limitations=brief.limitations,
            visual_observations=[v.model_dump(mode="json") for v in brief.visual_observations])
    elif v3:
        packet.update(orientation=brief.orientation.model_dump(mode="json") if brief.orientation else None,
            visual_observations=[v.model_dump(mode="json") for v in brief.visual_observations])
    packet.update(assignment_sha256=brief.brief_sha256, owned_field=CAPTION_FIELD,
        caption_policy=({2: AAG_DRAFT_POLICY_VERSION, 3: AAG_DRAFT_POLICY_VERSION_V3,
            4: AAG_DRAFT_POLICY_VERSION_V4, 5: AAG_DRAFT_POLICY_VERSION_V5}[semantic_version]),
        generation_policy={"profile": "aag_draft", "sha256": digest(AAG_DRAFT_BASE_POLICY)})
    if revision_guidance is not None:
        packet["revision_guidance"] = revision_guidance
    return packet


def aag_caption_evidence_ids(brief: DescriptiveWriterBriefV1) -> set[str]:
    return set(packet_original_records(brief.model_dump(mode="json"))) | (
        {v.id for v in brief.visual_observations} if isinstance(brief, (DescriptiveWriterBriefV2, DescriptiveWriterBriefV3)) else set())


def aag_caption_evidence_pointers(ids: Collection[str], *, package: DescriptiveResearchPackageV2,
        brief: DescriptiveWriterBriefV1, library: Any) -> list[SourcePointer]:
    """Resolve text and checked visual proof without pretending pixels are originals."""
    validate_aag_brief(brief, package=package, library=library)
    text_ids = set(packet_original_records(brief.model_dump(mode="json")))
    if set(ids) - aag_caption_evidence_ids(brief):
        raise ValueError("AAG evidence was not delivered in its exact selected brief")
    visual_ids = [eid for eid in ids if eid not in text_ids]
    pointers = _evidence(library, [eid for eid in ids if eid in text_ids], text_ids)
    if visual_ids:
        if not isinstance(package, (DescriptiveResearchPackageV3, DescriptiveResearchPackageV4)) or not isinstance(brief, (DescriptiveWriterBriefV2, DescriptiveWriterBriefV3)):
            raise ValueError("Historical AAG captions cannot assert visual observations")
        visual = visual_evidence_pointers(visual_ids, brief.visual_observations,
            package.image_assets, package.image_applicabilities, frame_sha256=package.frame_sha256)
        by_id = dict(zip(visual_ids, visual, strict=True))
        text = dict(zip([eid for eid in ids if eid in text_ids], pointers, strict=True))
        return [text[eid] if eid in text else by_id[eid] for eid in ids]
    return pointers


def validate_aag_caption_result(result: CaptionResult, *, brief: DescriptiveWriterBriefV1,
        library: Any, offered_evidence_ids: Collection[str],
        package: DescriptiveResearchPackageV2 | None = None) -> None:
    if result.page_id != brief.page_id or result.assignment_sha256 != brief.brief_sha256:
        raise ValueError("AAG result belongs to another descriptive brief")
    delivered = set(offered_evidence_ids) & aag_caption_evidence_ids(brief)
    validate_evidence_references(result, delivered)
    if isinstance(brief, (DescriptiveWriterBriefV2, DescriptiveWriterBriefV3)):
        if package is None:
            raise ValueError("New AAG result validation requires its checked package")
        aag_caption_evidence_pointers(result.evidence_ids, package=package, brief=brief, library=library)
    else:
        _evidence(library, result.evidence_ids, delivered)
    targets = {t.id: t for t in brief.approved_lore_targets}
    for link in result.lore_links:
        target = targets.get(link.target_id)
        if (target is None or result.text is None or link.exact_phrase not in result.text
                or link.target_uri not in {None, target.wiki_url}
                or _lore_label_key(link.exact_phrase) not in {_lore_label_key(s) for s in target.labels}
                or set(target.evidence_ids) - delivered):
            raise ValueError("AAG link lacks its delivered approved label and destination")


def draft_aag_caption(run: Any, *, package: DescriptiveResearchPackageV2,
        brief: DescriptiveWriterBriefV1, max_turns: int, phase_prefix: str = "guide-aag-caption",
        previous: PreparedAagCaptionV2 | None = None, feedback: Sequence[str] = ()) -> PreparedAagCaptionV2:
    if type(max_turns) is not int or max_turns < 1:
        raise ValueError("AAG draft requires a positive bounded allowance")
    validate_aag_brief(brief, package=package, library=run.library)
    if previous is not None:
        validate_aag_caption(previous, package=package, brief=brief, library=run.library)
    semantic_version = _run_writer_semantic_version(run, brief)
    packet = aag_caption_packet(brief, revision_guidance=_guidance(previous, feedback),
        semantic_version=semantic_version)
    v3 = isinstance(brief, DescriptiveWriterBriefV2)
    v4 = isinstance(brief, DescriptiveWriterBriefV3)
    visual = ({"visual_evidence_ids": [v.id for v in brief.visual_observations]}
        if (v3 or v4) and brief.visual_observations else {})
    phase = run.phase(brief.page_id, phase_prefix, brief.page_id + "-writer", CaptionResult,
        {2: AAG_DRAFT_INSTRUCTION, 3: AAG_DRAFT_INSTRUCTION_V3,
            4: AAG_DRAFT_INSTRUCTION_V4, 5: AAG_DRAFT_INSTRUCTION_V5}[semantic_version].replace("{place}", brief.page_name),
        packet, terminal="submit_guide_caption", max_turns=max_turns,
        source_tools=False, policy_profile="aag_draft",
        semantic_validator=lambda p, ids: validate_aag_caption_result(p, brief=brief,
            library=run.library, offered_evidence_ids=ids, package=package), **visual)
    return finalize_aag_caption(phase, package=package, brief=brief, library=run.library,
        previous=previous, feedback=feedback, policy_sha256=aag_caption_policy_sha256(semantic_version))


def finalize_aag_caption(phase: Any, *, package: DescriptiveResearchPackageV2,
        brief: DescriptiveWriterBriefV1, library: Any,
        previous: PreparedAagCaptionV2 | None = None, feedback: Sequence[str] = (),
        policy_sha256: str | None = None) -> PreparedAagCaptionV2:
    semantic_version = _caption_semantic_version(brief, policy_sha256=policy_sha256)
    validate_aag_brief(brief, package=package, library=library)
    if previous is not None:
        validate_aag_caption(previous, package=package, brief=brief, library=library)
    guidance = _guidance(previous, feedback)
    packet = aag_caption_packet(brief, revision_guidance=guidance, semantic_version=semantic_version)
    result = CaptionResult.model_validate_json(phase.payload.model_dump_json())
    originals = phase_original_records(phase)
    validate_original_records(library, originals)
    if originals != packet_original_records(packet):
        raise ValueError("AAG writer received other than its exact descriptive excerpts")
    validate_aag_caption_result(result, brief=brief, library=library,
        offered_evidence_ids=aag_caption_evidence_ids(brief), package=package)
    origin = phase_origin(phase, role="writer", packet=packet, run_id="writer-origin")
    v3 = isinstance(brief, DescriptiveWriterBriefV2)
    v4 = isinstance(brief, DescriptiveWriterBriefV3)
    value = dict(schema_version="prepared_aag_caption.v4" if v4 else "prepared_aag_caption.v3" if v3 else "prepared_aag_caption.v2", package=package.model_dump(mode="json"),
        brief=brief.model_dump(mode="json"), assignment_sha256=brief.brief_sha256,
        policy_sha256=aag_caption_policy_sha256(semantic_version), result=result.model_dump(mode="json"),
        result_sha256=origin.output_sha256,
        producer=CaptionProducer(operation_id=origin.operation_id, artifact_path=origin.artifact_path,
            output_sha256=origin.output_sha256, phase_input_sha256=origin.phase_input_sha256).model_dump(mode="json"),
        original_delivery=origin.original_delivery, revision_guidance=guidance,
        field_sources=({CAPTION_FIELD: [p.model_dump(mode="json") for p in
            aag_caption_evidence_pointers(result.evidence_ids, package=package, brief=brief,
                library=library)]} if result.text is not None else {}))
    import json
    model = PreparedAagCaptionV4 if v4 else PreparedAagCaptionV3 if v3 else PreparedAagCaptionV2
    prepared = model.model_validate_json(json.dumps({**value, "component_sha256": digest(value)}))
    validate_aag_caption(prepared, library=library)
    return prepared


def validate_aag_caption(prepared: PreparedAagCaptionV2, *, library: Any,
        package: DescriptiveResearchPackageV2 | None = None,
        brief: DescriptiveWriterBriefV1 | None = None) -> None:
    validate_aag_brief(prepared.brief, package=prepared.package, library=library)
    if ((package is not None and package != prepared.package)
            or (brief is not None and brief != prepared.brief)):
        raise ValueError("AAG component has another package or brief")
    semantic_version = _caption_semantic_version(prepared.brief, policy_sha256=prepared.policy_sha256)
    packet = aag_caption_packet(prepared.brief, revision_guidance=prepared.revision_guidance,
        semantic_version=semantic_version)
    originals = packet_original_records(packet)
    if (prepared.component_sha256 != digest(prepared.model_dump(mode="json", exclude={"component_sha256"}))
            or prepared.assignment_sha256 != prepared.brief.brief_sha256
            or prepared.result_sha256 != digest(prepared.result.model_dump(mode="json"))
            or prepared.producer.output_sha256 != prepared.result_sha256
            or prepared.original_delivery != original_delivery_receipt(originals)
            or prepared.producer.phase_input_sha256 != digest({"packet": packet,
                "prior_history": None, "authorized_registry_corrections": None})):
        raise ValueError("AAG caption or its exact dependencies changed")
    validate_aag_caption_result(prepared.result, brief=prepared.brief,
        library=library, offered_evidence_ids=aag_caption_evidence_ids(prepared.brief), package=prepared.package)
    expected = ({CAPTION_FIELD: aag_caption_evidence_pointers(prepared.result.evidence_ids,
        package=prepared.package, brief=prepared.brief, library=library)}
        if prepared.result.text is not None else {})
    if prepared.field_sources != expected:
        raise ValueError("AAG caption field sources changed")


def authenticate_aag_caption(prepared: PreparedAagCaptionV2, *, root: Any, library: Any,
        research_root: Any = None) -> None:
    from pipeline.research.guide_aag_research import authenticate_aag_package

    validate_aag_caption(prepared, library=library)
    authenticate_aag_package(prepared.package, library=library,
        root=root if research_root is None else research_root)
    producer = prepared.producer
    origin = AagPhaseOrigin(role="writer", run_id=root.manifest["frozen"]["run_id"],
        operation_id=producer.operation_id, artifact_path=producer.artifact_path,
        phase_input_sha256=producer.phase_input_sha256, output_sha256=producer.output_sha256,
        original_delivery=prepared.original_delivery)
    phase = authenticate_aag_phase(origin, root=root, model=CaptionResult, terminal="submit_guide_caption",
        expected_packet=aag_caption_packet(prepared.brief, revision_guidance=prepared.revision_guidance,
            semantic_version=_caption_semantic_version(prepared.brief, policy_sha256=prepared.policy_sha256)),
        expected_payload=prepared.result)
    if phase.artifact["header"]["subject_id"] != prepared.result.page_id:
        raise ValueError("AAG caption native producer belongs to another page")
