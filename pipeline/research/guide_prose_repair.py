"""Focused, revision-bound source acquisition for existing prose connections."""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import model_validator

from pipeline.addon.guide_v2 import project_guide
from pipeline.contracts.guide_v2 import DISCLOSURE_POLICY, InstanceGuideV2
from pipeline.research.guide_authoring import (
    AuthorDraftPayload,
    GuideSelection,
    PreparedDraft,
    PreparedGuidePlan,
    _evidence,
    authored_fields,
)
from pipeline.research.guide_research import GuideBasis, select_guide_sources
from pipeline.research.models import EditorialModel, Finding, Text
from pipeline.research.packets import _with_context, referenced_evidence
from pipeline.research.runtime import ResearchRuntimeError, digest

if TYPE_CHECKING:
    from pipeline.research.guide_review import GuideReviewView, ReaderDecision

INSTRUCTION = """Research only the supplied material retrieve findings about existing authored prose.
Obtain the missing essential connection from exact original sources, using the normal discovery/read tools.
The cited passages and existing paragraph are proposals to check, not sufficient proof merely because they were supplied.
Read focused original context needed for the cause, role or institution already discussed; do not repeat the regional survey.
Keep the supplied opening, disclosure, selection and chapter identities frozen. Do not select new entries, change an initial
relationship, supply a later ending or expose protected identity/presence to explain a safe prior connection.
Return one disposition for every supplied request_key, with a short acquisition note and actually delivered original evidence.
resolved means the originals establish the opening-safe missing connection, not that you wrote a replacement paragraph.
Every positive factual note needs original resolved evidence. Context-only notes remain qualifications, not citable facts.
Use unresolved when the needed proof remains unread, ambiguous or unsafe. source_unavailable requires an actual failed acquisition;
it does not mean a source was merely not read. Do not return replacement manuscript, plan, selection, frame or publication approval.
This is one bounded acquisition before the next whole-page rewrite, within the existing shared allowances.
Do not invent facts to close a request.
"""


class ProseSourceDisposition(EditorialModel):
    request_key: Text
    status: Literal["resolved", "unresolved", "source_unavailable"]
    evidence_ids: list[Text]
    note: Text

    @model_validator(mode="after")
    def resolved_needs_originals(self) -> ProseSourceDisposition:
        if self.status == "resolved" and not self.evidence_ids:
            raise ValueError("Resolved prose-source repair needs original evidence")
        return self


class ProseSourceRepairPayload(EditorialModel):
    dispositions: list[ProseSourceDisposition]


@dataclass(frozen=True)
class ProseSourceRepairResult:
    payload: ProseSourceRepairPayload | None
    offered_evidence_ids: frozenset[str]
    gaps: tuple[str, ...]
    phase_path: str | None = None
    blocked: bool = False


def editable_prose_fields(draft: AuthorDraftPayload) -> dict[str, str]:
    """Prose-only edits exclude names and labels owned by the frozen selection.

    authored_fields is the broader original-proof inventory. A field needing
    proof does not grant the writer permission to change its structural value.
    """
    return {path: text for path, text in authored_fields(draft.page).items()
            if path.endswith("/text")
            or path.startswith("/history_sections/") and path.endswith("/heading")
            or path.startswith("/story_invitations/") and path.endswith("/title")}


def _finding_fields(finding: Finding, draft: AuthorDraftPayload, plan: PreparedGuidePlan) -> set[str]:
    fields = editable_prose_fields(draft)
    selected: set[str] = set()
    for target in finding.targets:
        if target.kind not in {"page", "projected_text", "draft_unit", "account"}:
            return set()
        path = target.field_or_null or (target.key if target.key.startswith("/") else None)
        matches = {path} if path in fields else set()
        if path and path + "/text" in fields:
            matches.add(path + "/text")
        # A concrete existing chapter/card may be targeted as a whole. A section
        # collection such as /landmarks cannot authorize selecting new entries.
        if path and any(path.startswith(prefix) and path[len(prefix):].split("/")[0].isdigit()
                        for prefix in ("/history_sections/", "/landmarks/", "/story_invitations/", "/characters/")):
            matches.update(field for field in fields if field.startswith(path.rstrip("/") + "/"))
        if path is None and target.kind == "draft_unit":
            indices = [index for index, chapter in enumerate(plan.plan.chapters)
                       if target.key == chapter.id]
            matches.update(field for index in indices for field in fields if field.startswith(f"/history_sections/{index}/"))
        if not matches:
            return set()
        selected.update(matches)
    return selected


def validate_prose_source_repair(payload: ProseSourceRepairPayload, *, request_keys: Collection[str],
                                 library: Any, offered_evidence_ids: Collection[str]) -> None:
    keys = [item.request_key for item in payload.dispositions]
    if len(set(keys)) != len(keys) or set(keys) != set(request_keys):
        raise ValueError("Prose-source repair must account for every supplied request exactly once")
    for item in payload.dispositions:
        _evidence(library, item.evidence_ids, offered_evidence_ids)


def _at_pointer(value: Any, path: str) -> Any:
    if not path.startswith("/"):
        raise ValueError("Reader target is not a visible field path")
    for part in path[1:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ValueError("Reader target is absent from the reviewed projection")
    return value


def _checked_reader_views(decision: ReaderDecision, views: Sequence[GuideReviewView], prepared: PreparedDraft | None,
                          draft: AuthorDraftPayload, plan: PreparedGuidePlan) -> list[GuideReviewView]:
    if (prepared is None or prepared.page_sha256 != digest(prepared.page.model_dump(mode="json"))
            or prepared.draft_sha256 != digest(draft.model_dump(mode="json"))
            or prepared.plan_sha256 != plan.plan_sha256 or prepared.selection_sha256 != plan.selection_sha256
            or authored_fields(prepared.page) != authored_fields(draft.page)):
        raise ValueError("Reviewed prepared-page identity does not match the frozen manuscript")
    by_key = {view.key: view for view in views}
    if len(by_key) != len(views) or not decision.view_keys or len(set(decision.view_keys)) != len(decision.view_keys):
        raise ValueError("Reader review does not identify unique original views")
    result = []
    for key in decision.view_keys:
        view = by_key.get(key)
        if (view is None or key != f"view-{view.context.faction.lower()}-{view.context.disclosure}"
                or view.display_sha256 != decision.display_sha256 or digest(view.display) != decision.display_sha256
                or digest(project_guide(prepared.page, view.context)) != decision.display_sha256):
            raise ValueError("Reader projection identity differs from the actual reviewed page")
        result.append(view)
    return result


def _reader_finding_fields(finding: Finding, draft: AuthorDraftPayload, plan: PreparedGuidePlan,
                           views: Sequence[GuideReviewView]) -> set[str]:
    """Translate visible indices by stable IDs, including the shown portrait."""
    fields = editable_prose_fields(draft)
    full = draft.page.model_dump(mode="json")
    affected: set[str] = set()
    for view in views:
        for target in finding.targets:
            path = target.field_or_null or (target.key if target.key.startswith("/") else None)
            if path is None:
                raise ValueError("Reader finding has no exact visible prose target")
            _at_pointer(view.display, path)
            parts = path.split("/")
            source_prefix = target_prefix = ""
            if len(parts) > 2 and parts[1] in {"characters", "story_invitations", "landmarks", "history_sections"}:
                if not parts[2].isdigit():
                    raise ValueError("Reader target requires a concrete existing card or chapter")
                source_prefix = "/".join(parts[:3])
                visible = _at_pointer(view.display, source_prefix)
                if not isinstance(visible, dict) or not isinstance(visible.get("id"), str):
                    raise ValueError("Visible entry has no stable identity")
                matches = [index for index, entry in enumerate(full.get(parts[1], [])) if entry.get("id") == visible["id"]]
                if len(matches) != 1:
                    raise ValueError("Visible entry does not identify one frozen authored entry")
                target_prefix = f"/{parts[1]}/{matches[0]}"
                if parts[1] == "characters":
                    variant = "revealed" if view.context.disclosure == "revealed" else "default"
                    if full["characters"][matches[0]].get(variant) is None:
                        raise ValueError("Visible portrait has no matching authored disclosure state")
                    target_prefix += "/" + variant
                canonical = target_prefix + path[len(source_prefix):]
            else:
                canonical = path
            translated = finding.model_copy(update={"targets": [target.model_copy(update={"field_or_null": canonical})]})
            mapped = _finding_fields(translated, draft, plan)
            if not mapped:
                raise ValueError("Reader finding does not identify existing authored prose")
            for field in mapped:
                visible_path = source_prefix + field[len(target_prefix):] if target_prefix else field
                if _at_pointer(view.display, visible_path) != fields[field]:
                    raise ValueError("Reviewed text differs from the mapped authored prose")
            affected.update(mapped)
    return affected


def _concrete_prose_target(finding: Finding, draft: AuthorDraftPayload, plan: PreparedGuidePlan, *, leaf_only: bool = False) -> bool:
    """Distinguish a proposed existing paragraph/card from structural collections."""
    fields = editable_prose_fields(draft)
    for target in finding.targets:
        if target.kind not in {"page", "projected_text", "draft_unit", "account"}:
            continue
        path = target.field_or_null or (target.key if target.key.startswith("/") else None)
        if path in fields or not leaf_only and path and path + "/text" in fields:
            return True
        if path:
            parts = path.split("/")
            if len(parts) > 2 and parts[1] in {"history_sections", "landmarks", "story_invitations", "characters"} and parts[2].isdigit():
                requested = "/".join(parts[3:])
                for field in fields:
                    field_parts = field.split("/")
                    if len(field_parts) < 4 or field_parts[1] != parts[1]:
                        continue
                    suffix = field_parts[3:]
                    if parts[1] == "characters" and suffix[0] in {"default", "revealed"}:
                        suffix = suffix[1:]
                    authored = "/".join(suffix)
                    if authored == requested or not leaf_only and (not requested or authored.startswith(requested + "/")):
                        return True
        if not leaf_only and path is None and target.kind == "draft_unit" and any(target.key == chapter.id for chapter in plan.plan.chapters):
            return True
    return False


def prose_revision_findings(*, draft: AuthorDraftPayload, plan: PreparedGuidePlan, prepared_draft: PreparedDraft,
                            findings: Sequence[Finding], reader_reviews: Sequence[ReaderDecision],
                            review_views: Sequence[GuideReviewView]) -> tuple[tuple[Finding, ...], tuple[ReaderDecision, ...], tuple[str, ...]]:
    """Keep actionable prose findings without turning selection gaps into rewrites.

    Reader indices must still match their exact reviewed display, even for a
    source-free rewrite. Structural findings remain in the independent review;
    they are not source-repair obligations that prose could silently resolve.
    """
    source_findings: list[Finding] = []
    readers: list[ReaderDecision] = []
    gaps: list[str] = []
    fields = editable_prose_fields(draft)
    leaf_actions = {"omit", "revise_brief"}

    def actionable(finding: Finding) -> bool:
        return (finding.requested_action == "rewrite" or finding.requested_action in leaf_actions
                or finding.severity == "material" and finding.requested_action == "retrieve")

    for finding in findings:
        if not actionable(finding) or not _concrete_prose_target(finding, draft, plan):
            continue
        if finding.requested_action in leaf_actions and not all(
            (target.field_or_null or (target.key if target.key.startswith("/") else None)) in fields
            for target in finding.targets
        ):
            continue  # Leaf edits cannot authorize omission/revision of a chapter, card or brief.
        if not _finding_fields(finding, draft, plan):
            gaps.append("Prose revision cannot map its authored target: " + finding.key)
        else:
            source_findings.append(finding)
    for reader in reader_reviews:
        proposed = [finding for finding in reader.review.findings
                    if actionable(finding) and _concrete_prose_target(finding, draft, plan)
                    and (finding.requested_action not in leaf_actions or all(
                        _concrete_prose_target(finding.model_copy(update={"targets": [target]}), draft, plan, leaf_only=True)
                        for target in finding.targets))]
        if not proposed:
            continue
        try:
            views = _checked_reader_views(reader, review_views, prepared_draft, draft, plan)
        except ValueError as exc:
            gaps.append("Prose revision cannot map the reviewed projection: " + str(exc))
            continue
        eligible = []
        for finding in proposed:
            try:
                _reader_finding_fields(finding, draft, plan, views)
            except ValueError as exc:
                gaps.append("Prose revision cannot map the reviewed field: " + finding.key + ": " + str(exc))
            else:
                eligible.append(finding)
        if eligible:
            readers.append(replace(reader, review=reader.review.model_copy(update={"findings": eligible})))
    return tuple(source_findings), tuple(readers), tuple(gaps)


def prose_revision_fields(*, draft: AuthorDraftPayload, plan: PreparedGuidePlan, prepared_draft: PreparedDraft,
                          findings: Sequence[Finding], reader_reviews: Sequence[ReaderDecision],
                          review_views: Sequence[GuideReviewView]) -> frozenset[str]:
    """Union already eligible corrections using their exact reviewed field bindings."""
    affected: set[str] = set()
    for finding in findings:
        mapped = _finding_fields(finding, draft, plan)
        if not mapped:
            raise ValueError("Prose revision cannot map its authored target: " + finding.key)
        affected.update(mapped)
    for reader in reader_reviews:
        views = _checked_reader_views(reader, review_views, prepared_draft, draft, plan)
        for finding in reader.review.findings:
            affected.update(_reader_finding_fields(finding, draft, plan, views))
    if isinstance(draft.page, InstanceGuideV2):
        for index, character in enumerate(draft.page.characters):
            if character.disclosure.identity_is_spoiler or character.disclosure.presence_is_spoiler:
                continue
            # Known portraits must remain identical under the public contract.
            # Their two stored leaves represent the same displayed prose.
            for suffix in ("name", "description/text"):
                pair = {f"/characters/{index}/{variant}/{suffix}" for variant in ("default", "revealed")}
                if affected & pair:
                    affected.update(pair)
    return frozenset(affected)


def repair_prose_sources(run: Any, *, basis: GuideBasis, selection: GuideSelection, plan: PreparedGuidePlan,
                         draft: AuthorDraftPayload, findings: Sequence[Finding],
                         offered_evidence_ids: Collection[str], prepared_draft: PreparedDraft | None = None,
                         reader_reviews: Sequence[ReaderDecision] = (), review_views: Sequence[GuideReviewView] = (),
                         phase_name: str = "guide-prose-sources-0") -> ProseSourceRepairResult:
    """Use existing research turns; return evidence/dispositions, never new prose."""
    requests: list[dict[str, Any]] = []
    gaps: list[str] = []
    paths: set[str] = set()
    def append_request(finding: Finding, origin: dict[str, Any], affected: set[str]) -> None:
        if finding.severity != "material" or finding.requested_action != "retrieve":
            return
        if not affected:
            gaps.append("Source retrieval requires changes outside frozen authored prose: " + finding.key)
            return
        request = {"request_key": "prose-" + origin["kind"] + "-" + digest({"origin": origin, "finding": finding.model_dump(mode="json")})[:20],
                   "origin": origin, "finding": finding.model_dump(mode="json"), "field_paths": sorted(affected)}
        if request not in requests:
            requests.append(request)
        paths.update(affected)
    for finding in findings:
        append_request(finding, {"kind": "source"}, _finding_fields(finding, draft, plan))
    for reader in reader_reviews:
        retrievals = [finding for finding in reader.review.findings if finding.severity == "material" and finding.requested_action == "retrieve"]
        if not retrievals:
            continue
        try:
            views = _checked_reader_views(reader, review_views, prepared_draft, draft, plan)
        except ValueError as exc:
            gaps.extend("Reader source retrieval cannot map the reviewed projection: " + finding.key + ": " + str(exc) for finding in retrievals)
            continue
        origin = {"kind": "reader", "view_keys": list(reader.view_keys), "display_sha256": reader.display_sha256,
                  "phase_path": reader.phase_path}
        for finding in retrievals:
            try:
                affected = _reader_finding_fields(finding, draft, plan, views)
            except ValueError as exc:
                gaps.append("Reader source retrieval cannot map the reviewed projection: " + finding.key + ": " + str(exc))
                continue
            append_request(finding, origin, affected)
    if not requests or gaps:
        return ProseSourceRepairResult(None, frozenset(), tuple(gaps), blocked=bool(gaps))
    page = selection.page_id
    name = phase_name
    relative = f"editorial/{page}/{name}.json"
    remaining = int(run.remaining_before_phase(f"{page}-research", f"{page}-{name}"))
    completed = (run.directory / relative).exists()
    if remaining < 1 and not completed:
        return ProseSourceRepairResult(None, frozenset(), tuple([*gaps,
            "Research allowance exhausted before requested prose-source repair"]), blocked=True)
    field_values = authored_fields(draft.page)
    field_proofs = {item.field_path: item.evidence_ids for item in draft.field_evidence}
    chapters = [chapter.model_dump(mode="json") for index, chapter in enumerate(plan.plan.chapters)
                if any(path.startswith(f"/history_sections/{index}/") for path in paths)]
    entries = []
    raw_page = draft.page.model_dump(mode="json")
    for collection in ("landmarks", "story_invitations", "characters"):
        for index, entry in enumerate(raw_page.get(collection, [])):
            if any(path.startswith(f"/{collection}/{index}/") for path in paths):
                entries.append({"collection": collection, "id": entry["id"],
                    "disclosure": entry.get("disclosure"), "audience": entry.get("audience"),
                    "initial_roles": entry.get("initial_roles")})
    paragraphs = [{"field_path": path, "text": field_values[path], "evidence_ids": field_proofs.get(path, [])}
                  for path in sorted(paths)]
    required = referenced_evidence(requests, paragraphs, chapters, basis.boundary)
    offered = set(offered_evidence_ids)
    plan_pointers = {digest(pointer.model_dump(mode="json")) for index, chapter in enumerate(plan.plan.chapters)
                     if any(path.startswith(f"/history_sections/{index}/") for path in paths) for pointer in chapter.source_refs}
    required.update(eid for eid in offered if (pointer := run.library.pointer_for(eid)) is not None
                    and digest(pointer.model_dump(mode="json")) in plan_pointers)
    if required - offered:
        raise ValueError("Prose-source repair cannot promote undelivered original proof")
    required = _with_context({eid: run.library.record(eid) for eid in offered}, required)
    packet = {"subject": {"id": page, "name": selection.name}, "retrieve_requests": requests,
        "affected_prose": paragraphs, "frozen_plan": {"plan_sha256": plan.plan_sha256,
            "selection_sha256": plan.selection_sha256, "depiction_key": plan.plan.depiction_key,
            "chapter_ids": [chapter.id for chapter in plan.plan.chapters],
            "relevant_chapters": chapters},
        "selected_entry_ids": {"landmarks": [item.id for item in selection.landmarks],
            "story_invitations": [item.id for item in selection.story_invitations],
            "characters": [item.id for item in selection.characters]},
        "affected_entry_disclosure": entries, "independent_boundary": basis.boundary.model_dump(mode="json"),
        "disclosure_policy": DISCLOSURE_POLICY,
        **select_guide_sources(run.library, offered_evidence_ids=required, required_evidence_ids=required,
                              max_chars=run.config.editorial_input_target, max_records=1024)}

    def validate(value: Any, ids: set[str]) -> None:
        validate_prose_source_repair(ProseSourceRepairPayload.model_validate(value.model_dump(mode="json")),
            request_keys=[item["request_key"] for item in requests], library=run.library, offered_evidence_ids=ids)

    replay = {}
    if completed:
        retained = json.loads((run.directory / relative).read_text(encoding="utf-8"))
        replay = {"completed_artifact": relative, "frozen_packet": json.loads(retained["history"][0]["content"])}
    try:
        phase = run.phase(page, name, f"{page}-research", ProseSourceRepairPayload, INSTRUCTION, packet,
            terminal="submit_guide_prose_sources", max_turns=min(run.config.targeted_research_turns, max(1, remaining)),
            source_tools=True, semantic_validator=validate, **replay)
    except ResearchRuntimeError as exc:
        return ProseSourceRepairResult(None, frozenset(), tuple([*gaps, "Prose-source repair stopped: " + str(exc)]), blocked=True)
    payload = ProseSourceRepairPayload.model_validate(phase.payload.model_dump(mode="json"))
    validate_prose_source_repair(payload, request_keys=[item["request_key"] for item in requests],
        library=run.library, offered_evidence_ids=phase.offered)
    gaps.extend("Unresolved prose-source repair: " + item.request_key + ": " + item.note
                for item in payload.dispositions if item.status != "resolved")
    return ProseSourceRepairResult(payload, frozenset(phase.offered), tuple(gaps), phase.artifact_path, blocked=bool(gaps))
