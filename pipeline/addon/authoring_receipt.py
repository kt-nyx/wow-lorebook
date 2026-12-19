"""Prepare an offline review copy and bind its guides to retained originals.

An imported run stays byte-for-byte intact. This module checks saved evidence and
review relationships; it neither regenerates prose nor approves its release.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from hashlib import file_digest
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from pipeline.addon.package_runtime import project_page, runtime_review_fingerprint
from pipeline.common.page_catalog import load_page_catalog
from pipeline.contracts.models import InstancePage, SourcePointer, ZonePage
from pipeline.research.authoring import derive_author_artifacts
from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.corrections import BoundaryDependencyReceipt
from pipeline.research.models import (
    BoundaryCheckPayload,
    EditorialDraftPayload,
    PageBriefPayload,
    ProjectedTextUnit,
    SourceReviewPayload,
    compute_completeness,
    validate_review_submission,
)
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import atomic_json, digest

if TYPE_CHECKING:
    from pipeline.addon.guide_catalog import AuthoringReceiptV2


def _relative(value: str) -> str:
    if (not value or "\\" in value or ":" in value or PurePosixPath(value).is_absolute()
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError("Artifact paths must be ordinary relative POSIX paths")
    return value


RelativePath = Annotated[str, AfterValidator(_relative)]
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Kind = Literal["zone", "instance"]


class ReceiptModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ArtifactRef(ReceiptModel):
    path: RelativePath
    sha256: Sha256


class NavigationEdge(ReceiptModel):
    zone_id: str
    instance_id: str


class ResearchPageArtifacts(ReceiptModel):
    kind: Kind
    page: ArtifactRef | None = None
    projection: ArtifactRef | None = None
    brief: ArtifactRef | None = None
    draft: ArtifactRef | None = None
    boundary: ArtifactRef | None = None
    boundary_basis: ArtifactRef | None = None
    review: ArtifactRef | None = None
    source_inventory: ArtifactRef | None = None
    authoring_parent: ArtifactRef | None = None


class ResearchArtifactMap(ReceiptModel):
    schema_version: Literal["ResearchArtifactMap.v1"] = "ResearchArtifactMap.v1"
    run_manifest: ArtifactRef
    research_report: ArtifactRef
    runtime_state: ArtifactRef
    source_store_path: RelativePath = "sources/objects"
    pages: dict[str, ResearchPageArtifacts]


class AuthoringReceipt(ReceiptModel):
    schema_version: Literal["AuthoringReceipt.v1"] = "AuthoringReceipt.v1"
    route: Literal["research-preview", "outline-preview"]
    run_id: str
    complete: bool
    expected_pages: dict[str, Kind]
    required_internal_links: list[NavigationEdge]
    archive_path: RelativePath
    artifact_map: ArtifactRef
    bundle_path: RelativePath
    bundle_sha256: Sha256
    runtime_sha256: Sha256
    formatted_pages: dict[str, ArtifactRef]
    issues: list[str]

    @model_validator(mode="after")
    def complete_has_no_issues(self) -> AuthoringReceipt:
        if self.complete and self.issues:
            raise ValueError("A complete authoring receipt cannot contain unresolved issues")
        return self


@dataclass(frozen=True)
class VerifiedResearchRun:
    run_id: str
    expected_pages: dict[str, Kind]
    required_internal_links: tuple[NavigationEdge, ...]
    complete: bool
    issues: tuple[str, ...]


def _path(root: Path, relative: str) -> Path:
    _relative(relative)
    root = root.resolve()
    path = root.joinpath(*PurePosixPath(relative).parts)
    if not path.resolve().is_relative_to(root):
        raise ValueError("Artifact escapes its retained archive")
    current = root
    for part in PurePosixPath(relative).parts:
        current /= part
        if current.is_symlink() or current.is_junction():
            raise ValueError("Retained artifacts cannot be symbolic links or junctions")
    return path


def _sha(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _ref(root: Path, relative: str) -> ArtifactRef:
    return ArtifactRef(path=relative, sha256=_sha(_path(root, relative)))


def _read(root: Path, reference: ArtifactRef) -> Any:
    path = _path(root, reference.path)
    if _sha(path) != reference.sha256:
        raise ValueError(f"Retained artifact changed: {reference.path}")
    return _json(path)


def _archive(root: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    manifest, report, state = (_json(_path(root, name)) for name in
                               ("run-manifest.json", "research-report.json", "runtime-state.json"))
    if (manifest.get("schema_version") != "research_run.v1"
            or manifest.get("frozen_digest") != digest(manifest["frozen"])
            or report.get("schema_version") != "research_report.v1" or report.get("route") != "research-preview"
            or report.get("frozen_digest") != manifest["frozen_digest"]
            or report.get("run_id") != manifest["frozen"].get("run_id")
            or state.get("configuration_hash") != manifest["frozen_digest"]):
        raise ValueError("Expected a consistent explicit research run/report version")
    for relative, expected in manifest["artifacts"].items():
        if _sha(_path(root, relative)) != expected:
            raise ValueError(f"Original research manifest artifact changed: {relative}")
    frozen = manifest["frozen"]
    if (_sha(_path(root, "source_manifest.json")) != frozen["source_manifest_sha256"]
            or _sha(_path(root, f"inputs/{frozen['source_snapshots_name']}")) != frozen["source_snapshots_sha256"]):
        raise ValueError("Retained inputs differ from the frozen generation inputs")
    return manifest, report, state


def _packet(envelope: dict[str, Any]) -> dict[str, Any]:
    for item in envelope.get("history", []):
        if item.get("role") == "user" and isinstance(item.get("content"), str):
            packet = json.loads(item["content"])
            # These are saved host envelopes, never a scan of model/source prose.
            bound = digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None})
            if bound != envelope["header"]["input_hashes"]["packet"]:
                raise ValueError("Saved phase input is not bound to its host packet")
            return cast(dict[str, Any], packet)
    raise ValueError("Missing retained host packet for phase linkage")


def _pick(candidates: list[tuple[str, dict[str, Any]]], label: str) -> str:
    if len(candidates) != 1:
        raise ValueError(f"Explicit artifact map needed: {label} has {len(candidates)} candidates")
    return candidates[0][0]


def _brief(envelope: dict[str, Any]) -> dict[str, Any]:
    schema = envelope["header"]["schema_version"]
    if schema == "PageBrief.v1":
        return cast(dict[str, Any], envelope["payload"])
    if schema in {"BriefRepair.v1", "ResearchCorrection.v1"}:
        if envelope["payload"].get("frame_relation") != "compatible":
            raise ValueError("Final repaired brief is not reconciled with the independent boundary")
        return cast(dict[str, Any], envelope["payload"]["brief"])
    raise ValueError("Unsupported final brief artifact version")


def _boundary_policy(manifest: dict[str, Any], page_id: str, interpretation: str) -> dict[str, Any]:
    return {"subject_id": page_id, "requested_depiction": "initial persistent Retail local situation",
            "policy": manifest["frozen"]["prompts"]["policy"], "boundary_prompt": manifest["frozen"]["prompts"]["boundary"],
            "interpretation_policy": interpretation}


def propose_research_artifact_map(run_root: Path) -> ResearchArtifactMap:
    """Find unique content-linked artifacts; never guess a final revision suffix."""
    run_root = Path(run_root)
    manifest, report, state = _archive(run_root)
    index = [(relative, _json(_path(run_root, relative))) for relative in manifest["artifacts"]
             if relative.startswith("editorial/") and relative.endswith(".json")]
    catalog = load_page_catalog(run_root / "source_manifest.json")
    pages: dict[str, ResearchPageArtifacts] = {}
    for page_id, kind in catalog.page_types.items():
        outcome = report["pages"].get(page_id, {})
        if "final_artifacts" in outcome:
            # New generations record their actual selected paths. Their hashes
            # and semantic relationships receive the same checks as migrations.
            pages[page_id] = ResearchPageArtifacts.model_validate(outcome["final_artifacts"])
            continue
        refs: dict[str, Any] = {"kind": kind}
        for field in ("page", "projection"):
            if outcome.get(field):
                refs[field] = _ref(run_root, outcome[field])
        if outcome.get("complete") is not True:
            pages[page_id] = ResearchPageArtifacts(**refs)
            continue
        brief_receipt = outcome["brief_receipt"]
        refs["brief"] = ArtifactRef(path=brief_receipt["path"], sha256=brief_receipt["artifact_sha256"])
        brief = _read(run_root, refs["brief"])
        projection = _read(run_root, refs["projection"])
        writer_ids = state["counted_operations"].get(f"{page_id}-writer", [])
        drafts = [(path, value) for path, value in index
                  if value.get("header", {}).get("schema_version") == "EditorialDraft.v1"
                  and value["header"].get("subject_id") == page_id
                  and value["header"].get("model_operation_id") in writer_ids
                  and digest(value["payload"]) == projection["draft_payload_digest"]]
        # The final brief distinguishes a stale combined child after brief repair.
        drafts = [(path, value) for path, value in drafts if (
            value.get("derived_from") and value["header"]["input_hashes"].get("brief_artifact") == refs["brief"].sha256
        ) or (not value.get("derived_from") and _packet(value).get("brief_receipt") == brief_receipt)]
        refs["draft"] = _ref(run_root, _pick(drafts, f"{page_id} final draft"))
        draft = _read(run_root, refs["draft"])
        review_ids = state["counted_operations"].get(f"{page_id}-review", [])
        reviews = []
        for path, value in index:
            if (value.get("header", {}).get("schema_version") != "SourceReview.v1"
                    or value["header"].get("subject_id") != page_id
                    or value["header"].get("model_operation_id") not in review_ids):
                continue
            packet = _packet(value)
            originals = packet.get("editor_view", {}).get("original_payload_digests", {})
            if (packet.get("projected_text_units") == projection["text_units"]
                    and originals.get("brief") == digest(_brief(brief))
                    and originals.get("draft") == digest(draft["payload"])):
                reviews.append((path, value))
        refs["review"] = _ref(run_root, _pick(reviews, f"{page_id} final review"))
        boundary_hash = _packet(_read(run_root, refs["review"]))["editor_view"]["original_payload_digests"]["boundary"]
        boundary_ids = state["counted_operations"].get(f"{page_id}-boundary", [])
        refs["boundary"] = _ref(run_root, _pick([(path, value) for path, value in index
            if value.get("header", {}).get("schema_version") == "BoundaryCheck.v1"
            and value["header"].get("subject_id") == page_id
            and value["header"].get("model_operation_id") in boundary_ids
            and digest(value["payload"]) == boundary_hash], f"{page_id} boundary"))
        # This is the fixed research_run.v1 inventory location, not a revision guess.
        refs["source_inventory"] = _ref(run_root, f"editorial/{page_id}/source-view.json")
        inventory = _read(run_root, refs["source_inventory"])
        view = CaptureStore(run_root / "sources/objects").get_view(inventory["view"]["source_view_ref"])
        policy_hash = digest(_boundary_policy(manifest, page_id, view.interpretation_policy_version))
        refs["boundary_basis"] = _ref(run_root, _pick([(path, value) for path, value in index
            if value.get("schema_version") == "boundary_dependency_receipt.v1" and value.get("boundary_digest") == boundary_hash
            and value.get("policy_digest") == policy_hash], f"{page_id} boundary dependency receipt"))
        derived = [value["derived_from"] for value in (brief, draft) if value.get("derived_from")]
        if derived:
            parents = {(item["path"], item["sha256"]) for item in derived}
            if len(parents) != 1:
                raise ValueError("Combined author children name different parents")
            parent_path, parent_hash = parents.pop()
            refs["authoring_parent"] = ArtifactRef(path=parent_path, sha256=parent_hash)
        pages[page_id] = ResearchPageArtifacts(**refs)
    return ResearchArtifactMap(run_manifest=_ref(run_root, "run-manifest.json"), research_report=_ref(run_root, "research-report.json"),
                               runtime_state=_ref(run_root, "runtime-state.json"), pages=pages)


class _ReadOnlyStore(CaptureStore):
    def put_view(self, view: SourceView) -> str:
        if self.get_view(view.digest) != view:
            raise ValueError("Retained source view changed")
        return view.digest


def _source_inventory(root: Path, mapping: ResearchArtifactMap, inventory: dict[str, Any]) -> tuple[dict[str, Any], CaptureLibrary]:
    manifest = inventory["view"]
    if manifest.get("schema_version") != "capture_reader_view.v1":
        raise ValueError("Unsupported retained source inventory version")
    store = _ReadOnlyStore(_path(root, mapping.source_store_path))
    view = store.get_view(manifest["source_view_ref"])
    reader = CaptureLibrary(store, view, bindings=manifest["bindings"])
    if reader.view_digest != manifest["view_digest"]:
        raise ValueError("Retained reader view/bindings changed")
    headers = manifest["documents"]
    current_headers = reader.documents
    records = {}
    with store.verification_batch():
        for record in inventory["actually_offered_evidence"]:
            eid, doc = record["evidence_id"], record["document_id"]
            if eid in records or doc not in headers or doc not in current_headers:
                raise ValueError("Duplicate or foreign retained evidence/document")
            header = headers[doc]
            cap = reader._captures[doc]
            if (header["capture_digest"] not in view.capture_digests or header["capture_digest"] != reader._capture_digests[doc]
                    or header["source_id"] != cap.identity.source_id or header["revision_id"] != cap.identity.revision_key
                    or record["url"] != header["url"] or header["url"] != cap.identity.canonical_url):
                raise ValueError("Retained evidence identity is outside the selected source view")
            pointer = record.get("pointer")
            if pointer is not None or record.get("field_id"):
                if pointer is not None and store.resolve(SourcePointer.model_validate(pointer), view) != record["text"]:
                    raise ValueError("Retained evidence differs from its original source")
                coordinate = (f"field:{record['field_id']}" if record.get("field_id") else record.get("block_id"))
                fresh = reader.read(doc, selection=coordinate, start=record["start"], max_chars=record["end"] - record["start"])["units"]
                if len(fresh) != 1 or any(record.get(key) != fresh[0].get(key) for key in
                    ("text", "start", "end", "context_spans", "context_handles", "phase", "headings", "heading_ids", "kind", "table",
                     "content_status", "pointer_status", "raw_match_status", "source_provenance", "provenance_warning")):
                    raise ValueError("Retained source scope/qualifiers changed")
            else:
                context = reader._contexts.get(record.get("context_handle"))
                if context is None:
                    raise ValueError("Context-only evidence lacks its retained original context")
                start, end = record.get("start", 0), record.get("end", len(context["text"]))
                if not 0 <= start <= end <= len(context["text"]) or context["text"][start:end] != record["text"]:
                    raise ValueError("Retained context excerpt changed")
            records[eid] = record
    return records, reader


def _pointers(value: Any) -> list[SourcePointer]:
    result = []
    if isinstance(value, dict):
        if {"source_id", "revision_id", "locator", "excerpt_hash"}.issubset(value):
            result.append(SourcePointer.model_validate(value))
        else:
            for child in value.values():
                result.extend(_pointers(child))
    elif isinstance(value, list):
        for child in value:
            result.extend(_pointers(child))
    return result


def _verify_page(root: Path, page_id: str, refs: ResearchPageArtifacts, mapping: ResearchArtifactMap,
                 manifest: dict[str, Any], outcome: dict[str, Any], state: dict[str, Any]) -> None:
    fields = ("page", "projection", "brief", "draft", "boundary", "boundary_basis", "review", "source_inventory")
    if any(getattr(refs, name) is None for name in fields):
        raise ValueError("Completed page lacks an explicit final artifact map")
    values = {name: _read(root, getattr(refs, name)) for name in fields}
    page, projection, brief, draft, boundary, review = (values[name] for name in ("page", "projection", "brief", "draft", "boundary", "review"))
    for name, envelope, schema, role in (("draft", draft, "EditorialDraft.v1", "writer"),
                                        ("boundary", boundary, "BoundaryCheck.v1", "boundary"),
                                        ("review", review, "SourceReview.v1", "review")):
        header = envelope["header"]
        if (header["schema_version"] != schema or header["subject_id"] != page_id
                or header["input_hashes"]["configuration"] != manifest["frozen_digest"]
                or header["model_operation_id"] not in state["counted_operations"].get(f"{page_id}-{role}", [])):
            raise ValueError(f"Final {name} is not this page's main authoring artifact")
    expected_brief = outcome["brief_receipt"]
    assert refs.brief is not None
    if (refs.brief.path != expected_brief["path"] or refs.brief.sha256 != expected_brief["artifact_sha256"]
            or digest(_brief(brief)) != expected_brief["payload_digest"]
            or brief["header"]["input_hashes"]["boundary_check"] != digest(boundary["payload"])
            or expected_brief["boundary_digest"] != digest(boundary["payload"])):
        raise ValueError("Final brief/boundary receipt changed")
    if brief.get("derived_from") or draft.get("derived_from"):
        if refs.authoring_parent is None:
            raise ValueError("Combined author children lack their exact parent")
        parent = _read(root, refs.authoring_parent)
        header = parent["header"]
        if (header["schema_version"] != "Authoring.v1" or header["subject_id"] != page_id
                or header["input_hashes"]["configuration"] != manifest["frozen_digest"]
                or header["model_operation_id"] not in state["counted_operations"].get(f"{page_id}-writer", [])
                or parent["payload"].get("frame_relation") != "compatible"):
            raise ValueError("Combined author parent is not this page's main authoring artifact")
        children = derive_author_artifacts(parent, parent_path=refs.authoring_parent.path, parent_sha256=refs.authoring_parent.sha256)
        if ((brief.get("derived_from") and children[0] != brief)
                or (draft.get("derived_from") and children[1] != draft)):
            raise ValueError("Combined author parent/subpayload/brief binding changed")
    elif refs.authoring_parent is not None:
        raise ValueError("Unrelated combined author parent in final artifact map")
    if not draft.get("derived_from"):
        writer_packet = _packet(draft)
        if writer_packet.get("brief_receipt") != expected_brief or writer_packet.get("brief") != _brief(brief):
            raise ValueError("Final writer did not receive this exact brief")
    editor = _packet(review)
    originals = {"brief": digest(_brief(brief)), "draft": digest(draft["payload"]), "boundary": digest(boundary["payload"])}
    if (editor.get("editor_view", {}).get("policy") != "focused_editor_view.v1"
            or editor["editor_view"].get("original_payload_digests") != originals
            or editor.get("projected_text_units") != projection["text_units"]
            or digest(draft["payload"]) != projection["draft_payload_digest"]):
        raise ValueError("Final source review does not describe the exact final artifacts/text")
    if (page != projection["page"] or digest(page) != outcome["public_page_digest"]
            or projection.get("complete") is not True or projection.get("blockers")
            or digest(projection["display"]) != projection["display_digest"]
            or projection["display_digest"] != outcome["display_digest"]):
        raise ValueError("Public page differs from its completed projection")
    records, reader = _source_inventory(root, mapping, values["source_inventory"])
    if review["header"]["input_hashes"]["source_view"] != values["source_inventory"]["view"]["view_digest"]:
        raise ValueError("Final review source view differs from its retained inventory")
    basis = BoundaryDependencyReceipt.model_validate(values["boundary_basis"])
    view = reader.source_view
    policy = _boundary_policy(manifest, page_id, view.interpretation_policy_version)
    if basis.boundary_digest != digest(boundary["payload"]) or basis.policy_digest != digest(policy):
        raise ValueError("Independent boundary basis/policy changed")
    if {dependency.evidence_id for dependency in basis.dependencies} != referenced_evidence(boundary["payload"]):
        raise ValueError("Independent boundary dependency inventory is incomplete")
    headers = values["source_inventory"]["view"]["documents"]
    for dependency in basis.dependencies:
        record = records.get(dependency.evidence_id)
        if (record is None or record["document_id"] != dependency.document_id
                or dependency.capture_digest != headers[dependency.document_id]["wrapper_digest"]
                or dependency.document_digest != digest(headers[dependency.document_id])
                or dependency.record_digest != digest({key: value for key, value in record.items() if key != "wrapper_digest"})
                or dependency.excerpt_digest != digest(record["text"]) or dependency.pointer != (
                    SourcePointer.model_validate(record["pointer"]) if record.get("pointer") else None)):
            raise ValueError("Retained boundary dependency changed")
        if dependency.context_handle is not None and digest(reader._contexts.get(dependency.context_handle)) != dependency.context_digest:
            raise ValueError("Retained boundary context changed")
    offered = set(review["offered_evidence_ids"])
    if not offered.issubset(records):
        raise ValueError("Source review refers to evidence outside its retained inventory")
    texts = [ProjectedTextUnit(**row) for row in projection["text_units"]]
    typed_brief, typed_draft = PageBriefPayload.model_validate(_brief(brief)), EditorialDraftPayload.model_validate(draft["payload"])
    typed_boundary, typed_review = BoundaryCheckPayload.model_validate(boundary["payload"]), SourceReviewPayload.model_validate(review["payload"])
    validate_review_submission(typed_review, text_units=texts, brief=typed_brief, boundary=typed_boundary, evidence_ids=offered)
    completeness = compute_completeness(brief=typed_brief, boundary=typed_boundary, draft=typed_draft, review=typed_review,
        text_units=texts, evidence_ids=offered, boundary_current=True, boundary_reconciled=True, host_checks_passed=True, prior_evidence_ids=set(records))
    if not completeness.complete:
        raise ValueError("Final semantic review is incomplete: " + "; ".join(completeness.blockers))
    accepted = {json.dumps(records[eid]["pointer"], sort_keys=True) for assertion in typed_review.assertions
                for eid in assertion.evidence_ids if records[eid].get("pointer") is not None}
    for pointer in _pointers(page):
        if json.dumps(pointer.model_dump(mode="json"), sort_keys=True) not in accepted:
            raise ValueError("Public citation was not accepted by the final source review")
        reader.store.resolve(pointer, view)
    accepted_sources = {(pointer["source_id"], pointer["revision_id"], records[eid]["url"])
                        for assertion in typed_review.assertions for eid in assertion.evidence_ids
                        if (pointer := records[eid].get("pointer")) is not None}
    if {(row["source_id"], row["revision_id"], row["url"]) for row in page["sources"]} != accepted_sources:
        raise ValueError("Public source identities/URLs differ from accepted original evidence")


def verify_research_artifact_map(run_root: Path, artifact_map: ResearchArtifactMap | Path) -> VerifiedResearchRun:
    """Verify a retained run offline; the current generator need not match it."""
    root = Path(run_root)
    mapping = ResearchArtifactMap.model_validate(_json(artifact_map)) if isinstance(artifact_map, Path) else artifact_map
    manifest, report, state = _archive(root)
    if (_read(root, mapping.run_manifest) != manifest or _read(root, mapping.research_report) != report
            or _read(root, mapping.runtime_state) != state):
        raise ValueError("Artifact map is not bound to this retained research run")
    catalog = load_page_catalog(root / "source_manifest.json")
    expected = cast(dict[str, Kind], catalog.page_types)
    if set(mapping.pages) != set(expected):
        raise ValueError("Artifact map page set differs from the declared catalog")
    bundle = _json(_path(root, "bundle/manifest.json"))
    if (bundle.get("schema_version") != "research_preview_bundle.v1" or bundle.get("route") != "research-preview"
            or bundle.get("expected_pages") != expected or bundle.get("run_id") != report["run_id"]):
        raise ValueError("Bundle route/catalog differs from the retained research run")
    issues = list(report.get("catalog_blockers", []))
    for page_id, kind in expected.items():
        refs, outcome = mapping.pages[page_id], report["pages"].get(page_id, {})
        if refs.kind != kind:
            raise ValueError("Mapped page type differs from its catalog")
        for field in ResearchPageArtifacts.model_fields:
            value = getattr(refs, field)
            if isinstance(value, ArtifactRef):
                if manifest["artifacts"].get(value.path) != value.sha256:
                    raise ValueError("Mapped artifact is outside the original run manifest")
                _read(root, value)
        if refs.page is not None:
            page = _read(root, refs.page)
            (ZonePage if kind == "zone" else InstancePage).model_validate(page)
            if page[f"{kind}_id"] != page_id:
                raise ValueError("Mapped public page has a different identity")
        if outcome.get("complete") is True:
            _verify_page(root, page_id, refs, mapping, manifest, outcome, state)
        else:
            issues.append(f"Incomplete page: {page_id}")
    links = tuple(NavigationEdge(**asdict(link)) for link in catalog.required_internal_links)
    navigation = _json(_path(root, "bundle/nav/index.json"))
    expected_navigation = [edge.model_dump(mode="json") for edge in links]
    if (len({(edge["zone_id"], edge["instance_id"]) for edge in navigation}) != len(navigation)
            or any(edge not in expected_navigation for edge in navigation)
            or (report.get("complete") is True and navigation != expected_navigation)):
        raise ValueError("Retained navigation differs from the explicit catalog")
    if navigation != expected_navigation:
        issues.append("Incomplete navigation")
    visible_edges = []
    for page_id, refs in mapping.pages.items():
        if refs.kind != "zone" or refs.page is None:
            continue
        for link in _read(root, refs.page).get("instance_links", []):
            if expected.get(link["id"]) == "instance":
                visible_edges.append((page_id, link["id"]))
            elif not link.get("wiki_url"):
                raise ValueError("Public zone has an unresolved instance link")
    declared_edges = {(edge.zone_id, edge.instance_id) for edge in links}
    if (len(set(visible_edges)) != len(visible_edges) or set(visible_edges) - declared_edges
            or (report.get("complete") is True and set(visible_edges) != declared_edges)):
        raise ValueError("Public instance links differ from the explicit catalog navigation")
    actual_pages = {path.relative_to(root / "bundle").as_posix() for directory in ("zones", "instances")
                    for path in (root / "bundle" / directory).glob("*.json")}
    mapped_pages = {refs.page.path.removeprefix("bundle/") for refs in mapping.pages.values() if refs.page is not None}
    if actual_pages != mapped_pages:
        raise ValueError("Retained bundle contains unmapped or missing public pages")
    if report.get("complete") is not True or bundle.get("complete") is not True:
        issues.append("Research run is an incomplete preview")
    return VerifiedResearchRun(report["run_id"], expected, links, not issues, tuple(dict.fromkeys(issues)))


def _bundle_digest(bundle: Path) -> str:
    from pipeline.addon.approval import bundle_fingerprint
    return bundle_fingerprint(bundle)


def _format(display: dict[str, Any]) -> bytes:
    lines = [f"# {display['name']}", ""]
    for key, title in (("at_a_glance", "At a glance"), ("currently", "Currently"), ("overview", "Overview")):
        if display.get(key):
            lines.extend([f"## {title}", "", display[key], ""])
    for text in display.get("story_activities", []):
        lines.extend([text, ""])
    for chapter in display.get("history_sections", []):
        lines.extend([f"## {chapter.get('heading', 'History')}", "", chapter.get("body", ""), ""])
    for key in ("major_questlines", "major_factions", "location_cards", "key_characters", "instance_links"):
        for card in display.get(key, []):
            lines.extend([f"## {card.get('name') or card.get('title')}", ""])
            if card.get("faction") in {"alliance", "horde"}:
                lines.extend([card["faction"].title(), ""])
            lines.extend([card.get("summary") or card.get("cta_hook") or "", ""])
            if card.get("wiki_url"):
                lines.extend([f"[Wiki Link]({card['wiki_url']})", ""])
    if display.get("references"):
        lines.extend(["## References", ""])
        for reference in display["references"]:
            lines.extend([f"[{reference['label']}]({reference['wiki_url']})", ""])
    return "\n".join(lines).encode("utf-8")


def _safe_tree(root: Path) -> None:
    if root.is_symlink() or root.is_junction():
        raise ValueError("Archive roots cannot be links")
    for path in root.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Archive trees cannot contain links")


def prepare_research_review(source_run: Path, review_dir: Path, *,
                            artifact_map: ResearchArtifactMap | Path | None = None) -> Path:
    source_run, review_dir = Path(source_run).resolve(), Path(review_dir).resolve()
    manifest = _json(source_run / "run-manifest.json")
    if manifest.get("frozen", {}).get("configuration", {}).get("publication_format") == "guide-v2":
        raise ValueError("Use the guide catalog preparer for guide-v2 review packages")
    if review_dir.exists() or review_dir.is_relative_to(source_run):
        raise ValueError("Choose a new review directory outside the original run")
    _safe_tree(source_run)
    mapping = propose_research_artifact_map(source_run) if artifact_map is None else (
        ResearchArtifactMap.model_validate(_json(artifact_map)) if isinstance(artifact_map, Path) else artifact_map)
    verified = verify_research_artifact_map(source_run, mapping)
    review_dir.mkdir(parents=True)
    shutil.copytree(source_run, review_dir / "retained-run")
    verify_research_artifact_map(review_dir / "retained-run", mapping)
    shutil.copytree(review_dir / "retained-run/bundle", review_dir / "bundle")
    atomic_json(review_dir / "artifact-map.json", mapping.model_dump(mode="json"))
    formatted = {}
    instances = {key for key, kind in verified.expected_pages.items() if kind == "instance"}
    for page_id, refs in mapping.pages.items():
        if refs.page is None:
            continue
        page = _read(review_dir / "retained-run", refs.page)
        display = project_page(page, page_id, instance_targets=instances)
        if refs.projection is not None:
            saved = _read(review_dir / "retained-run", refs.projection)
            if saved.get("display") != display:
                raise ValueError("Current renderer changes the archived reviewed display")
        relative = f"formatted/{page_id}.md"
        path = review_dir / relative
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(_format(display))
        formatted[page_id] = _ref(review_dir, relative)
    receipt = AuthoringReceipt(route="research-preview", run_id=verified.run_id, complete=verified.complete,
        expected_pages=verified.expected_pages, required_internal_links=list(verified.required_internal_links), archive_path="retained-run",
        artifact_map=_ref(review_dir, "artifact-map.json"), bundle_path="bundle", bundle_sha256=_bundle_digest(review_dir / "bundle"),
        runtime_sha256=runtime_review_fingerprint(review_dir / "bundle"), formatted_pages=formatted, issues=list(verified.issues))
    atomic_json(review_dir / "authoring-receipt.json", receipt.model_dump(mode="json"))
    return review_dir / "authoring-receipt.json"


def verify_authoring_receipt(receipt_path: Path) -> AuthoringReceipt | AuthoringReceiptV2:
    receipt_path = Path(receipt_path)
    value = _json(receipt_path)
    if value.get("schema_version") == "AuthoringReceipt.v2":
        from pipeline.addon.guide_catalog import verify_guide_authoring_receipt

        return verify_guide_authoring_receipt(receipt_path)
    receipt = AuthoringReceipt.model_validate(value)
    if receipt.route != "research-preview":
        raise ValueError("Unsupported route for research authoring verification")
    root = receipt_path.parent
    mapping = ResearchArtifactMap.model_validate(_read(root, receipt.artifact_map))
    archive = _path(root, receipt.archive_path)
    verified = verify_research_artifact_map(archive, mapping)
    if (receipt.run_id != verified.run_id or receipt.complete != verified.complete
            or receipt.expected_pages != verified.expected_pages or receipt.required_internal_links != list(verified.required_internal_links)
            or receipt.issues != list(verified.issues)):
        raise ValueError("Authoring receipt differs from retained verification")
    bundle = _path(root, receipt.bundle_path)
    if (_bundle_digest(bundle) != receipt.bundle_sha256 or _bundle_digest(archive / "bundle") != receipt.bundle_sha256
            or runtime_review_fingerprint(bundle) != receipt.runtime_sha256):
        raise ValueError("Review bundle or current renderer differs from its receipt")
    expected_formatted = {page_id for page_id, refs in mapping.pages.items() if refs.page is not None}
    if set(receipt.formatted_pages) != expected_formatted:
        raise ValueError("Formatted review page set differs from the retained catalog")
    instances = {key for key, kind in receipt.expected_pages.items() if kind == "instance"}
    for page_id, reference in receipt.formatted_pages.items():
        refs = mapping.pages[page_id]
        assert refs.page is not None
        display = project_page(_read(archive, refs.page), page_id, instance_targets=instances)
        path = _path(root, reference.path)
        if _sha(path) != reference.sha256 or path.read_bytes() != _format(display):
            raise ValueError("Formatted review text differs from the current guide display")
        if refs.projection is not None and _read(archive, refs.projection).get("display") != display:
            raise ValueError("Current renderer changes the archived reviewed display")
    return receipt
