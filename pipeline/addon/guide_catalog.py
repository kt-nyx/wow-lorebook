"""Assemble explicitly selected saved guides without changing their archives.

The public bundle contains only runtime content. These separate records retain
the requested page denominator, exact manuscript selections and proof closure.
"""
from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipeline.addon.authoring_receipt import ArtifactRef, Kind, NavigationEdge, RelativePath, Sha256
from pipeline.contracts.guide_v2 import GuideAsset
from pipeline.research.guide_authoring_artifacts import GuideOutputReferenceV1
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.runtime import canonical_bytes, digest, safe_id


class CatalogModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class GuideCatalogInputRoot(CatalogModel):
    root_id: str
    original_root: str


class GuideCatalogPageSelection(CatalogModel):
    kind: Kind
    source_run: str
    roots: dict[str, str]
    additional_roots: list[GuideCatalogInputRoot] = Field(default_factory=list)
    run_manifest: GuideArtifactBinding
    report: GuideArtifactBinding
    owner_state: GuideArtifactBinding | None = None
    progress: GuideArtifactBinding | None = None
    selected_output: GuideOutputReferenceV1 | None = None
    completed_review: GuideArtifactBinding | None = None
    newer_candidate: GuideOutputReferenceV1 | None = None
    legacy_page: GuideArtifactBinding | None = None
    legacy_prepared: GuideArtifactBinding | None = None
    legacy_review: GuideArtifactBinding | None = None
    unavailable_reason: str | None = None


class GuideCatalogAssetV1(CatalogModel):
    asset: GuideAsset
    source_path: str


class GuideCatalogRequestV1(CatalogModel):
    schema_version: Literal["guide_catalog_request.v1"] = "guide_catalog_request.v1"
    catalog_id: str
    interface: int = Field(gt=0)
    expected_pages: dict[str, Kind] = Field(min_length=1)
    required_internal_links: list[NavigationEdge]
    pages: dict[str, GuideCatalogPageSelection | None]
    assets: list[GuideCatalogAssetV1] = Field(default_factory=list)

    @model_validator(mode="after")
    def exact_inventory(self) -> Self:
        for value in (self.catalog_id, *self.expected_pages):
            safe_id(value)
        if set(self.pages) != set(self.expected_pages):
            raise ValueError("Every expected page requires an explicit selected or missing row")
        for page_id, row in self.pages.items():
            if row is not None and row.kind != self.expected_pages[page_id]:
                raise ValueError("Selected page kind differs from its expected inventory")
        edges = [(edge.zone_id, edge.instance_id) for edge in self.required_internal_links]
        if len(set(edges)) != len(edges):
            raise ValueError("Duplicate required catalog navigation")
        parents: dict[str, str] = {}
        for zone, instance in edges:
            if self.expected_pages.get(zone) != "zone" or self.expected_pages.get(instance) != "instance":
                raise ValueError("Catalog navigation must connect expected zone and instance pages")
            if instance in parents and parents[instance] != zone:
                raise ValueError("A required child cannot have two catalog parents")
            parents[instance] = zone
        return self


def _json(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _hash(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _path(root: Path, relative: str) -> Path:
    # Validate spelling before resolution, including paths in incomplete records.
    ArtifactRef(path=relative, sha256="0" * 64)
    selected = root / relative
    if not selected.resolve().is_relative_to(root.resolve()):
        raise ValueError("Catalog artifact escapes its confined root")
    for parent in (selected, *selected.parents):
        if parent == root.parent:
            break
        if parent.is_symlink() or parent.is_junction():
            raise ValueError("Catalog artifacts cannot use filesystem links")
    return selected


def _binding(root: Path, root_id: str, relative: str) -> GuideArtifactBinding:
    path = _path(root, relative)
    return GuideArtifactBinding(root_id=root_id, path=relative, raw_sha256=_hash(path),
        canonical_payload_sha256=digest(_json(path)))


def _ref(root: Path, relative: str) -> ArtifactRef:
    return ArtifactRef(path=relative, sha256=_hash(_path(root, relative)))


def _write(root: Path, relative: str, value: Any) -> ArtifactRef:
    path = _path(root, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(value if isinstance(value, bytes) else canonical_bytes(value))
    return _ref(root, relative)


def _read_ref(root: Path, reference: ArtifactRef) -> Any:
    path = _path(root, reference.path)
    if _hash(path) != reference.sha256:
        raise ValueError("Catalog artifact differs from its receipt")
    return _json(path)


def _terminal_snapshot(source_run: Path, manifest: dict[str, Any], *, root_id: str | None = None) -> None:
    from pipeline.research.archive_read_context import (
        archive_read_bytes,
        validate_archive_root_alias,
    )

    if root_id is not None:
        validate_archive_root_alias(root_id, source_run)
    state = json.loads(archive_read_bytes(source_run / "runtime-state.json"))
    if (not isinstance(state, dict) or state.get("schema_version") != "research_runtime.v1"
            or state.get("configuration_hash") != manifest.get("frozen_digest")
            or manifest.get("frozen_digest") != digest(manifest["frozen"])):
        raise ValueError("Catalog runtime does not bind its exact frozen generation")
    if state.get("state") not in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise ValueError("Catalog preparation requires a terminal generation snapshot")


def guide_catalog_request_from_run(source_run: Path) -> GuideCatalogRequestV1:
    """Freeze the declared catalog and its exact saved progress selections."""
    from pipeline.common.page_catalog import build_page_catalog
    from pipeline.research.guide_authoring_artifacts import GuidePageProgressV1
    from pipeline.research.guide_owner_inputs import parse_owner_input_state
    from pipeline.research.results import read_manifest

    source_run = Path(source_run).resolve()
    manifest = read_manifest(source_run)
    _terminal_snapshot(source_run, manifest)
    catalog = build_page_catalog(_json(source_run / "source_manifest.json"))
    report = _json(source_run / "guide-report.json")
    if report.get("run_id") != manifest["frozen"]["run_id"]:
        raise ValueError("Selected report belongs to another generation")
    pages: dict[str, GuideCatalogPageSelection | None] = {}
    for page_id, kind in catalog.page_types.items():
        owner_path = manifest.get("guide_owner_input_states", {}).get(page_id)
        owner = parse_owner_input_state(_json(_path(source_run, owner_path))) if owner_path else None
        root_id = owner.producer_root_id if owner is not None else "selected-run"
        roots = {**(owner.artifact_roots if owner is not None else {}), root_id: str(source_run)}
        progress_path = manifest.get("guide_page_progress", {}).get(page_id)
        progress = GuidePageProgressV1.model_validate_json(_path(source_run, progress_path).read_bytes()) if progress_path else None
        selected = (progress.selected_output or (progress.saved_outputs[-1] if progress.saved_outputs else None)) if progress else None
        newest = progress.saved_outputs[-1] if progress and progress.saved_outputs else None
        row = report.get("pages", {}).get(page_id, {})
        def legacy(name: str) -> GuideArtifactBinding | None:
            return (_binding(source_run, root_id, row[name])
                if selected is None and isinstance(row.get(name), str) else None)
        pages[page_id] = GuideCatalogPageSelection(kind=cast(Kind, kind), source_run=str(source_run), roots=roots,
            run_manifest=_binding(source_run, root_id, "run-manifest.json"),
            report=_binding(source_run, root_id, "guide-report.json"),
            owner_state=_binding(source_run, root_id, owner_path) if owner_path else None,
            progress=_binding(source_run, root_id, progress_path) if progress_path else None,
            selected_output=selected, completed_review=progress.completed_review if progress else None,
            newer_candidate=newest if newest != selected else None,
            legacy_page=legacy("page"), legacy_prepared=legacy("prepared_draft"), legacy_review=legacy("review"),
            unavailable_reason="Expected page has no saved manuscript" if selected is None and not row.get("page") else None)
    toc = (Path(__file__).resolve().parents[2] / "addon/Lorebook.toc").read_text(encoding="utf-8")
    interface = re.search(r"^## Interface:\s*(\d+)\s*$", toc, re.M)
    if interface is None:
        raise ValueError("The addon must declare its target interface")
    return GuideCatalogRequestV1(catalog_id=manifest["frozen"]["run_id"], interface=int(interface[1]),
        expected_pages=cast(dict[str, Kind], catalog.page_types),
        required_internal_links=[NavigationEdge(zone_id=edge.zone_id, instance_id=edge.instance_id)
                                 for edge in catalog.required_internal_links], pages=pages)


def _selected_page(page_id: str, selection: GuideCatalogPageSelection) -> tuple[Any, dict[str, Any], Any]:
    """Check explicit selection against its immutable progress/report pointers."""
    from pipeline.research.guide_authoring_artifacts import GuidePageProgressV1, SavedGuideOutputV1
    from pipeline.research.guide_correction_contracts import verify_artifact_binding

    roots = {key: Path(value) for key, value in selection.roots.items()}
    def read(reference: GuideArtifactBinding) -> Any:
        return verify_artifact_binding(reference, roots).value
    manifest, report = read(selection.run_manifest), read(selection.report)
    if (selection.run_manifest.path != "run-manifest.json"
            or roots[selection.run_manifest.root_id] != Path(selection.source_run)
            or selection.run_manifest.json_member is not None
            or selection.report.path != "guide-report.json" or selection.report.json_member is not None
            or roots[selection.report.root_id] != Path(selection.source_run)
            or report.get("run_id") != manifest["frozen"]["run_id"]):
        raise ValueError("Catalog selection changed its producing archive")
    _terminal_snapshot(Path(selection.source_run), manifest, root_id=selection.run_manifest.root_id)
    owner_path = manifest.get("guide_owner_input_states", {}).get(page_id)
    if owner_path:
        reference = selection.owner_state
        if (reference is None or reference.path != owner_path or reference.json_member is not None
                or roots[reference.root_id] != Path(selection.source_run)
                or manifest["artifacts"].get(owner_path) != reference.raw_sha256):
            raise ValueError("Catalog selection changed its frozen owner state")
        owner = read(reference)
        if owner.get("frozen_digest") != manifest["frozen_digest"] or any(
                key not in roots or roots[key] != Path(value) for key, value in owner["artifact_roots"].items()):
            raise ValueError("Catalog roots changed their recorded owner identities")
    elif selection.owner_state is not None:
        raise ValueError("Catalog cannot invent a frozen owner state")
    row = report.get("pages", {}).get(page_id, {})
    progress_path = manifest.get("guide_page_progress", {}).get(page_id)
    if progress_path:
        if (selection.progress is None or selection.progress.path != progress_path
                or selection.progress.json_member is not None
                or roots[selection.progress.root_id] != Path(selection.source_run)
                or manifest["artifacts"].get(progress_path) != selection.progress.raw_sha256):
            raise ValueError("Catalog selection omits or changes frozen page progress")
        progress = GuidePageProgressV1.model_validate_json(canonical_bytes(read(selection.progress)))
        selected = progress.selected_output or (progress.saved_outputs[-1] if progress.saved_outputs else None)
        latest = progress.saved_outputs[-1] if progress.saved_outputs else None
        if (selected != selection.selected_output or progress.completed_review != selection.completed_review
                or (latest if latest != selected else None) != selection.newer_candidate
                or row.get("selected_output") != (selected.model_dump(mode="json") if selected else None)):
            raise ValueError("Catalog must use the exact frozen selected output and its own review")
    elif selection.progress is not None or selection.selected_output is not None:
        raise ValueError("Catalog cannot invent page progress or a saved selection")
    if selection.selected_output is not None:
        saved = SavedGuideOutputV1.model_validate_json(canonical_bytes(read(selection.selected_output.saved)))
        if saved.page_id != page_id or any(saved.row()[key] != row.get(key)
                for key in ("page", "prepared_draft", "page_sha256", "views")):
            raise ValueError("Selected saved manuscript differs from its frozen report")
        page = read(saved.page)
    else:
        for name, reference in (("page", selection.legacy_page), ("prepared_draft", selection.legacy_prepared),
                                ("review", selection.legacy_review)):
            if (reference.path if reference else None) != row.get(name):
                raise ValueError("Legacy selection must use only its exact frozen report paths")
        page = read(selection.legacy_page) if selection.legacy_page else None
    return page, report, row


def _checked_reviews(loaded: Any, selection: GuideCatalogPageSelection, prepared: Any) -> list[str]:
    """Replay actual source and six separate reader judgments with current checks."""
    from pipeline.research.guide_authoring import authored_fields, cast_field_proofs
    from pipeline.research.guide_authoring_artifacts import GuideReviewArtifactsV1, read_model
    from pipeline.research.guide_cast import (
        CastSemanticReview,
        validate_cast_publication,
        validate_rank_coverage_decisions,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import phase_original_records, validate_original_records
    from pipeline.research.guide_entries import character_metadata_proofs
    from pipeline.research.guide_owner_inputs import verify_native_producer
    from pipeline.research.guide_review import (
        DIMENSIONS,
        GuideReaderReview,
        GuideSourceReview,
        _coverage_gaps,
        _reader_fields,
        _validate_supported_originals,
        _visible_links,
        guide_review_views,
        validate_aag_whole_source_delivery,
        validate_reader_review,
        validate_source_review,
    )

    review = loaded.raw_review
    if review is None:
        return ["The selected manuscript has no completed independent review"]
    roots = loaded.artifact_roots
    if selection.completed_review is not None:
        recorded = read_model(selection.completed_review, roots, GuideReviewArtifactsV1)
        if (selection.selected_output is None or recorded.authoring != selection.selected_output.authoring
                or recorded.saved_output != selection.selected_output.saved):
            raise ValueError("Selected review belongs to a different saved manuscript")
        references = [recorded.source_review, *recorded.reader_reviews]
        from pipeline.research.guide_correction_contracts import verify_artifact_binding
        if verify_artifact_binding(recorded.review_result, roots).value != review:
            raise ValueError("Selected review result changed")
    else:
        # Historical reports are themselves frozen exact selections.
        from pipeline.research.guide_correction_contracts import verify_artifact_binding
        if selection.legacy_review is None or verify_artifact_binding(selection.legacy_review, roots).value != review:
            raise ValueError("Selected legacy review is not its frozen report record")
        references = [GuideArtifactBinding(root_id=selection.report.root_id, path=path,
            raw_sha256=_Root(selection.report.root_id, roots[selection.report.root_id]).files[path],
            canonical_payload_sha256=None) for path in review["phase_paths"]]
    if len(references) != 7 or len(review["reader_reviews"]) != 6:
        raise ValueError("Completed catalog review requires source and six independent readers")
    views = guide_review_views(prepared.page)
    expected_views = {view.key: view for view in views}
    if {view["key"]: view["display_sha256"] for view in review["views"]} != {
            view.key: view.display_sha256 for view in views}:
        raise ValueError("Selected review has stale faction/disclosure displays")
    if any(review[key] != expected for key, expected in {
            "page_sha256": prepared.page_sha256, "selection_sha256": prepared.selection_sha256,
            "plan_sha256": prepared.plan_sha256, "disclosure_policy": "character_presence.v1"}.items()):
        raise ValueError("Selected review changed its exact draft, plan or disclosure policy")
    origins = loaded.owner_inputs.provenance.native_origins if loaded.owner_inputs.provenance else {}
    phases = []
    operations = set()
    for reference in references:
        root = _Root(reference.root_id, roots[reference.root_id])
        origin_id = origins.get(reference.root_id, reference.root_id)
        native = _Root(origin_id, roots[origin_id])
        phase = _completed_phase(root, reference.path, origin=native if origin_id != reference.root_id else None)
        verify_native_producer(native, phase)
        operation = (str(native.path), phase.artifact["header"]["model_operation_id"])
        if operation in operations:
            raise ValueError("A source/reader judgment cannot be reused for another context")
        operations.add(operation)
        if phase.artifact["header"].get("subject_id") != loaded.page_id:
            raise ValueError("Independent review belongs to another page")
        validate_original_records(loaded.library, phase_original_records(phase))
        phases.append(phase)
    source = GuideSourceReview.model_validate(review["source_review"])
    if phases[0].artifact["payload"] != source.model_dump(mode="json"):
        raise ValueError("Source review differs from its actual native submission")
    validate_source_review(source, field_paths=set(authored_fields(prepared.page)), view_keys=set(expected_views))
    offered = set(phase_original_records(phases[0]))
    visual_context = _checked_source_context(loaded, prepared, views)
    if visual_context:
        source_root = _Root(references[0].root_id, roots[references[0].root_id])
        native_id = origins.get(source_root.root_id, source_root.root_id)
        validate_aag_whole_source_delivery(visual_context, roots[native_id],
            phases[0].artifact["header"]["model_operation_id"])
    _validate_supported_originals(source, loaded.library, offered,
        **({"aag_visual_review": visual_context} if visual_context else {}))
    cast = loaded.entries.cast
    issues = list(review["gaps"])
    if source.disposition != "pass":
        issues.append("Independent source review requests revision")
    observed = set()
    for phase, decision in zip(phases[1:], review["reader_reviews"], strict=True):
        if len(decision["view_keys"]) != 1:
            raise ValueError("Each reader must own exactly one faction/disclosure context")
        key = decision["view_keys"][0]
        if key not in expected_views or key in observed:
            raise ValueError("Reader contexts are missing, duplicated or unknown")
        observed.add(key)
        view = expected_views[key]
        expected = {"key": key, "context": view.context.model_dump(mode="json"),
            "visible_fields": _reader_fields(view.display), "visible_links": _visible_links(view.display),
            "markdown": view.markdown}
        if (phase.packet.get("view") != expected or decision["display_sha256"] != view.display_sha256
                or phase.artifact["payload"] != decision["review"]):
            raise ValueError("Actual reader delivery differs from the exact selected display")
        parsed = GuideReaderReview.model_validate(decision["review"])
        validate_reader_review(parsed, applicable_dimensions=DIMENSIONS)
        targets = {loaded.page_id, key, *(item["key"] for item in expected["visible_fields"] + expected["visible_links"])}
        if any(target.key not in targets for finding in parsed.findings for target in finding.targets):
            raise ValueError("Reader finding claims an unoffered or concealed field")
        if parsed.disposition != "pass":
            issues.append("Independent reader requests revision: " + key)
    if observed != set(expected_views):
        raise ValueError("Selected manuscript does not have all six actual reader contexts")
    if cast is not None:
        from pipeline.contracts.guide_v2 import InstanceGuideV2
        if not isinstance(prepared.page, InstanceGuideV2):
            raise ValueError("Cast proof belongs to an instance guide")
        validate_rank_coverage_decisions(cast, prepared.page, source.rank_coverage_decisions,
            library=loaded.library, offered_evidence_ids=offered,
            offered_documents={loaded.library.record(eid)["document_id"] for eid in offered})
        semantic = CastSemanticReview.model_validate(review["cast_semantic_review"]) if review["cast_semantic_review"] else None
        available = offered | set(loaded.owner_inputs.authorized_original_ids) | set(loaded.protected_authoring.bound_prose.offered_evidence_ids)
        checked = validate_cast_publication(prepared.page, cast,
            field_proofs=cast_field_proofs(loaded.protected_authoring.raw_draft,
                metadata_proofs=character_metadata_proofs(loaded.selection, loaded.entries)),
            library=loaded.library, offered_evidence_ids=available,
            offered_documents={loaded.library.record(eid)["document_id"] for eid in available}, semantic_review=semantic)
        issues.extend(checked.gaps)
    elif selection.kind == "instance":
        raise ValueError("Instance guide lacks its qualified cast inventory")
    issues.extend(_coverage_gaps(prepared.page, loaded.selection, cast))
    return list(dict.fromkeys(issues))


def _checked_source_context(loaded: Any, prepared: Any, views: Any) -> dict[str, Any] | None:
    """Reproduce the existing source-editor assignment, not a new review stage."""
    from pipeline.research.guide_authoring import authored_fields
    from pipeline.research.guide_research import guide_publication_scope_packet
    from pipeline.research.guide_review import _references_only, _source_projections
    from pipeline.research.guide_source_review_context import build_source_review_assignment
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    packet = loaded.review_packet
    owner = loaded.owner_inputs
    basis = authoring_basis_with_entry_dispositions(loaded.basis, loaded.selection_proposal.questions,
        library=loaded.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=loaded.entries, selection=loaded.selection)
    if packet["checked_basis"] != {"brief": basis.brief.model_dump(mode="json"),
            "boundary": basis.boundary.model_dump(mode="json")}:
        raise ValueError("Source editor received a stale opening or boundary")
    for key, value in _source_projections(views).items():
        if packet.get(key) != value:
            raise ValueError("Source editor did not receive all six exact display projections")
    visual_context = None
    visual_ids = set()
    if loaded.protected_authoring.bound_prose.source_packet.get("aag_visual_component"):
        from pipeline.research.guide_authoring_artifacts import read_model
        from pipeline.research.guide_caption import PreparedCaption
        from pipeline.research.guide_review import build_aag_visual_source_context

        caption = read_model(loaded.authoring_artifacts.producer.prepared_caption,
            loaded.artifact_roots, PreparedCaption)
        visual_context, _ = build_aag_visual_source_context(caption=caption,
            bound=loaded.protected_authoring.bound_prose, prepared=prepared, basis=basis, library=loaded.library)
        source = visual_context["source_context"]
        if (packet.get("aag_visual_review") != visual_context or packet.get("image_assets") != source["image_assets"]
                or packet.get("visual_observations") != source["visual_observations"]):
            raise ValueError("Whole-guide visual source review changed its exact caption proof")
        visual_ids = {row["id"] for row in source["visual_observations"]}
    elif "aag_visual_review" in packet:
        raise ValueError("Whole-guide visual source proof lacks its composed caption")
    if any("writer_evidence_ids" in row for row in packet["authored_fields"]):
        publication = {**basis.source_packet.get("publication_scope", {}),
            **guide_publication_scope_packet(basis, offered_evidence_ids=basis.offered_evidence_ids)}
        protected = loaded.protected_authoring
        assignment = build_source_review_assignment(basis=basis, selection=loaded.selection,
            prepared_plan=protected.prepared_plan, bound_prose=protected.bound_prose,
            prepared_draft=prepared, plan_proposal=protected.plan_proposal, entries=loaded.entries,
            selection_proposal=loaded.selection_proposal, publication_scope=publication,
            **({"aag_visual_ids": visual_ids} if visual_context else {}))
        context = _references_only(assignment.context.model_dump(mode="json"))
        independent_cast = context.pop("independent_cast")
        fields = [{"key": path, "field_path": path, "text": text,
                   "writer_evidence_ids": list(assignment.field_original_ids[path])}
                  for path, text in authored_fields(prepared.page).items()]
        if (packet["authored_fields"] != fields or packet["chapter_plan"] != assignment.chapter_plan
                or packet["independent_cast"] != independent_cast or packet["story_context"] != context
                or packet.get("publication_scope", {}) != publication):
            raise ValueError("Source editor received different field, cast, story or publication-scope inputs")
    elif loaded.entries.cast is not None:
        if packet["independent_cast"] != _references_only(loaded.entries.cast.model_dump(mode="json")):
            raise ValueError("Historical source review lacks its exact independent cast")
    return visual_context


def _emit(root: Path, relative: str, value: Any, *, write: bool) -> ArtifactRef:
    raw = value if isinstance(value, bytes) else canonical_bytes(value)
    if write:
        return _write(root, relative, raw)
    path = _path(root, relative)
    if path.read_bytes() != raw:
        raise ValueError("Catalog projection differs from its exact retained source")
    return _ref(root, relative)


def _page_artifacts(package: Path, page_id: str, page: Any, *, write: bool) -> dict[str, Any]:
    from pipeline.research.guide_review import guide_review_views

    return {"page": _emit(package, f"pages/{page_id}.json", page.model_dump(mode="json"), write=write),
        "views": {view.key.removeprefix("view-"): GuideCatalogViewV1(
            json_artifact=_emit(package, f"formatted/{page_id}/{view.key}.json", view.display, write=write),
            formatted=_emit(package, f"formatted/{page_id}/{view.key}.md", view.markdown.encode("utf-8"), write=write),
            display_sha256=view.display_sha256) for view in guide_review_views(page)}}


def _public_page(page_id: str, kind: Kind, value: Any) -> Any:
    from pipeline.addon.guide_v2 import validate_guide
    from pipeline.contracts.guide_v2 import ZoneGuideV2

    page = validate_guide(value)
    data = page.model_dump(mode="json")
    if data.get("zone_id", data.get("instance_id")) != page_id or isinstance(page, ZoneGuideV2) != (kind == "zone"):
        raise ValueError("Selected public page has a different identity or kind")
    return page


def _evaluate_page(page_id: str, kind: Kind, selection: GuideCatalogPageSelection | None, *,
                   scratch: Path, context: Any = None, output: Path | None = None,
                   write: bool = False) -> tuple[GuideCatalogPageReceiptV1, Any]:
    from pipeline.research.guide_correction_inputs import load_parent_inputs

    values: dict[str, Any] = dict(kind=kind, generation="missing", source_qualification="unverified",
        content_review="unreviewed", link_state="missing", issues=[])
    if selection is None:
        values["issues"].append("Expected page has no explicit selected archive")
        return GuideCatalogPageReceiptV1(**values), None
    values.update(selected_output=selection.selected_output, newer_candidate=selection.newer_candidate)
    page = None
    try:
        raw_page, report, _ = _selected_page(page_id, selection)
        values.update(source_run_id=report["run_id"], source_run_status=report.get("status", "incomplete"))
        if raw_page is None:
            values["issues"].append(selection.unavailable_reason or "Selected page has no saved manuscript")
            return GuideCatalogPageReceiptV1(**values), None
        page = _public_page(page_id, kind, raw_page)
        options = {"_read_context": context} if context is not None else {}
        loaded = load_parent_inputs(Path(selection.source_run), page_id, seed_root=scratch / "seed",
            lineage_roots={key: Path(value) for key, value in selection.roots.items()}, **options)
        if loaded.owner_inputs is None or loaded.protected_authoring is None:
            raise ValueError("Selected manuscript lacks its qualified owner/producer closure")
        loaded.owner_inputs.validate()
        protected = loaded.protected_authoring
        protected.validate(library=loaded.library)
        prepared = protected.prepared_draft
        if prepared.page.model_dump(mode="json") != raw_page:
            raise ValueError("Qualified manuscript differs from the frozen selected output")
        values.update(source_qualification="verified", generation="incomplete",
            link_state="pending" if prepared.status == "links_pending" else "compiled")
        issues = _checked_reviews(loaded, selection, prepared)
        issues.extend(prepared.gaps)
        issues.extend(protected.prepared_plan.gaps)
        from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
        if loaded.selection_proposal is None:
            raise ValueError("Selected manuscript lacks its owning selection proposal")
        frame = authoring_basis_with_entry_dispositions(loaded.basis, loaded.selection_proposal.questions,
            library=loaded.library, offered_evidence_ids=set(loaded.owner_inputs.authorized_original_ids),
            entries=loaded.entries, selection=loaded.selection)
        if not frame.ready:
            issues.extend(frame.blockers or ["The selected opening/source basis is not ready"])
        if prepared.mode != "complete_guide" or not prepared.structurally_complete:
            issues.append("Selected manuscript is diagnostic or structurally incomplete")
        if prepared.status == "links_pending":
            issues.append("Selected manuscript still has unlinked intentions")
        values["issues"].extend(dict.fromkeys(issues))
        if loaded.raw_review is None:
            values["content_review"] = "unreviewed"
        else:
            values["content_review"] = "revise" if issues else "pass"
        if not issues and values["content_review"] == "pass":
            values["generation"] = "complete"
    except (ValueError, OSError, KeyError, TypeError) as error:
        message = str(error).replace(str(scratch), "<qualification-work>")
        if output is not None:
            message = message.replace(str(output), "<catalog>")
        values["issues"].append(type(error).__name__ + ": " + message)
        values["source_qualification"], values["content_review"] = "unverified", "invalid"
    if page is not None and output is not None:
        values.update(_page_artifacts(output, page_id, page, write=write))
    return GuideCatalogPageReceiptV1(**values), page


class GuideCatalogRootV1(CatalogModel):
    page_id: str
    root_id: str
    original_root: str
    copied_root: RelativePath
    files: dict[RelativePath, Sha256]
    manifest_path: RelativePath | None = None
    manifest_raw_sha256: Sha256 | None = None
    run_id: str | None = None
    frozen_digest: Sha256 | None = None


class GuideCatalogViewV1(CatalogModel):
    json_artifact: ArtifactRef
    formatted: ArtifactRef
    display_sha256: Sha256


class GuideCatalogPageReceiptV1(CatalogModel):
    kind: Kind
    source_run_id: str | None = None
    source_run_status: str | None = None
    generation: Literal["complete", "incomplete", "missing"]
    source_qualification: Literal["verified", "unverified"]
    content_review: Literal["pass", "revise", "unreviewed", "invalid"]
    link_state: Literal["compiled", "pending", "missing"]
    selected_output: GuideOutputReferenceV1 | None = None
    newer_candidate: GuideOutputReferenceV1 | None = None
    page: ArtifactRef | None = None
    views: dict[str, GuideCatalogViewV1] = Field(default_factory=dict)
    issues: list[str] = Field(default_factory=list)


class GuideArtifactMapV1(CatalogModel):
    schema_version: Literal["guide_artifact_map.v1"] = "guide_artifact_map.v1"
    catalog_request: ArtifactRef
    pages: dict[str, list[GuideCatalogRootV1]]
    copy_issues: dict[str, list[str]] = Field(default_factory=dict)
    verifier_code_sha256: Sha256


class AuthoringReceiptV2(CatalogModel):
    schema_version: Literal["AuthoringReceipt.v2"] = "AuthoringReceipt.v2"
    route: Literal["research-guide-v2"] = "research-guide-v2"
    operation: Literal["guide_catalog"] = "guide_catalog"
    catalog_id: str
    complete: bool
    expected_pages: dict[str, Kind]
    required_internal_links: list[NavigationEdge]
    catalog_request: ArtifactRef
    artifact_map: ArtifactRef
    pages: dict[str, GuideCatalogPageReceiptV1]
    bundle_path: RelativePath | None
    bundle_sha256: Sha256 | None
    runtime_sha256: Sha256 | None
    runtime_profile: ArtifactRef | None
    runtime_interactions: ArtifactRef | None
    human_approval: Literal["pending"] = "pending"
    actual_client: Literal["not_run"] = "not_run"
    issues: list[str]

    @model_validator(mode="after")
    def receipt_inventory(self) -> Self:
        if set(self.pages) != set(self.expected_pages):
            raise ValueError("Receipt must retain its entire expected page inventory")
        bundle = (self.bundle_path, self.bundle_sha256, self.runtime_sha256,
                  self.runtime_profile, self.runtime_interactions)
        if any(value is None for value in bundle) and any(value is not None for value in bundle):
            raise ValueError("Bundle and runtime evidence must be supplied together")
        if self.complete and (self.issues or self.bundle_path is None or any(
                row.issues or row.source_qualification != "verified" or row.content_review != "pass"
                or row.generation != "complete" or row.link_state != "compiled" for row in self.pages.values())):
            raise ValueError("Qualified catalog requires every page and runtime check")
        return self


def _input_roots(selection: GuideCatalogPageSelection) -> list[Any]:
    from pipeline.research.archive_read_context import ArchiveInputRoot

    pairs = {(root_id, Path(path)) for root_id, path in selection.roots.items()}
    pairs.update((row.root_id, Path(row.original_root)) for row in selection.additional_roots)
    if not pairs or any(not original.is_absolute() for _, original in pairs):
        raise ValueError("Catalog roots must explicitly name absolute original identities")
    return [ArchiveInputRoot(root_id, original) for root_id, original in sorted(pairs, key=lambda item: (str(item[1]), item[0]))]


def _copy_roots(page_id: str, selection: GuideCatalogPageSelection, package: Path) -> list[GuideCatalogRootV1]:
    """Retain validated reader IO, with whole immutable manifests unmodified."""
    from tempfile import TemporaryDirectory

    from pipeline.research.archive_read_context import collect_archive_reads

    inputs = _input_roots(selection)
    with TemporaryDirectory(prefix="lorebook-catalog-original-") as work:
        scratch = Path(work)
        with collect_archive_reads(page_id, inputs, scratch_root=scratch) as inventory:
            _evaluate_page(page_id, selection.kind, selection, scratch=scratch)
        files_by_root = {original: dict(files) for original, files in inventory.files.items()}
        aliases = {(row.root_id, row.original_root) for row in inputs} | set(inventory.aliases)
    result = []
    for original in sorted({path for _, path in aliases}, key=str):
        files = files_by_root.get(original, {})
        manifest_path, manifest_hash, run_id, frozen_digest = None, None, None, None
        # Empty unused aliases carry no archive authority. Every actually read
        # manifest root retains its entire original member list, not a subset.
        if files:
            for name in ("run-manifest.json", "checkpoint-manifest.json"):
                candidate = _path(original, name)
                if not candidate.is_file():
                    continue
                manifest = _json(candidate)
                manifest_path, manifest_hash = name, _hash(candidate)
                files[name] = manifest_hash
                if manifest.get("schema_version") == "research_run.v1":
                    run_id, frozen_digest = manifest["frozen"]["run_id"], manifest["frozen_digest"]
                for relative in manifest.get("artifacts", manifest.get("files", {})):
                    try:
                        member = _path(original, relative)
                        if member.is_file():
                            files.setdefault(relative, _hash(member))
                    except ValueError:
                        # Preserve the bad manifest for an explicit incomplete
                        # inspection; never follow its escaping member path.
                        continue
                break
        copied = "retained/" + digest({"original_root": str(original), "files": files})
        for relative, expected in files.items():
            source = _path(original, relative)
            content = source.read_bytes()
            if sha256(content).hexdigest() != expected:
                raise ValueError("Selected archive changed while copying its proof closure")
            destination = _path(package, copied + "/" + relative)
            if destination.exists():
                if destination.read_bytes() != content:
                    raise ValueError("Conflicting copied archive identity")
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("xb") as stream:
                    stream.write(content)
        _path(package, copied).mkdir(parents=True, exist_ok=True)
        for root_id, path in sorted(aliases, key=lambda item: (str(item[1]), item[0])):
            if path == original:
                result.append(GuideCatalogRootV1(page_id=page_id, root_id=root_id,
                    original_root=str(original), copied_root=copied, files=files,
                    manifest_path=manifest_path, manifest_raw_sha256=manifest_hash,
                    run_id=run_id, frozen_digest=frozen_digest))
    return result


def _archive_context(package: Path, mappings: list[GuideCatalogRootV1]) -> Any:
    from pipeline.research.archive_read_context import (
        ArchiveRootMapping,
        verify_archive_read_context,
    )

    return verify_archive_read_context(package, tuple(ArchiveRootMapping(
        row.page_id, row.root_id, Path(row.original_root), row.copied_root, row.files,
        row.manifest_path, row.manifest_raw_sha256, row.run_id, row.frozen_digest) for row in mappings))


def _verify_inventory_bytes(package: Path, mappings: list[GuideCatalogRootV1]) -> None:
    # Integrity failures must not become the same generic incomplete status as
    # a genuinely missing source dependency at preparation time.
    for row in mappings:
        for relative, expected in row.files.items():
            if _hash(_path(package, row.copied_root + "/" + relative)) != expected:
                raise ValueError("Retained catalog proof artifact changed")


def _diagnostic_page(package: Path, page_id: str, selection: GuideCatalogPageSelection,
                     mappings: list[GuideCatalogRootV1]) -> Any:
    """Expose a bound public page without claiming its missing proof qualified."""
    from pipeline.research.guide_authoring_artifacts import SavedGuideOutputV1
    from pipeline.research.guide_correction_contracts import verify_artifact_binding

    def read(reference: GuideArtifactBinding) -> Any:
        original = selection.roots[reference.root_id]
        choices = [row for row in mappings if row.root_id == reference.root_id
                   and Path(row.original_root) == Path(original)]
        if len(choices) != 1 or choices[0].files.get(reference.path) != reference.raw_sha256:
            raise ValueError("Diagnostic page lacks one exact copied artifact")
        # This resolver is only a byte-bound diagnostic read. It never calls a
        # qualifier with physical paths substituted for recorded identities.
        return verify_artifact_binding(reference,
            {reference.root_id: _path(package, choices[0].copied_root)}).value

    try:
        if selection.selected_output is not None:
            saved = SavedGuideOutputV1.model_validate_json(canonical_bytes(read(selection.selected_output.saved)))
            value = read(saved.page)
        elif selection.legacy_page is not None:
            value = read(selection.legacy_page)
        else:
            return None
        return _public_page(page_id, selection.kind, value)
    except (ValueError, OSError, KeyError, TypeError):
        return None


def _copied_page(package: Path, page_id: str, kind: Kind, selection: GuideCatalogPageSelection | None,
                 mappings: list[GuideCatalogRootV1], *, write: bool,
                 copy_issues: list[str] | None = None) -> tuple[GuideCatalogPageReceiptV1, Any]:
    from tempfile import TemporaryDirectory

    if selection is None:
        return _evaluate_page(page_id, kind, None, scratch=package, output=package, write=write)
    try:
        context = _archive_context(package, mappings)
    except (ValueError, OSError) as error:
        page = _diagnostic_page(package, page_id, selection, mappings)
        artifacts = _page_artifacts(package, page_id, page, write=write) if page is not None else {}
        return GuideCatalogPageReceiptV1(kind=kind, generation="incomplete" if page is not None else "missing", source_qualification="unverified",
            content_review="invalid", link_state="missing", selected_output=selection.selected_output,
            newer_candidate=selection.newer_candidate,
            issues=[*(copy_issues or []), "Copied source closure does not qualify: " + type(error).__name__ + ": " + str(error)],
            **artifacts), page
    with TemporaryDirectory(prefix="lorebook-catalog-verify-") as work:
        scratch = Path(work)
        with context.reading(page_id, scratch_root=scratch):
            return _evaluate_page(page_id, kind, selection, scratch=scratch,
                context=context, output=package, write=write)


def _bundle_candidate(request: GuideCatalogRequestV1, pages: dict[str, Any], destination: Path,
                      *, retained_assets: Path | None = None) -> None:
    from pipeline.addon.package_runtime import _bundle_bytes, _runtime_data_v2
    from pipeline.contracts.guide_v2 import GuideBundleManifestV2

    manifest = GuideBundleManifestV2(schema_version="guide_bundle.v2", disclosure_policy="character_presence.v1",
        zone_ids=sorted(key for key, kind in request.expected_pages.items() if kind == "zone"),
        instance_ids=sorted(key for key, kind in request.expected_pages.items() if kind == "instance"),
        assets=[item.asset for item in request.assets])
    destination.mkdir()
    _write(destination, "manifest.json", manifest.model_dump(mode="json"))
    _write(destination, "nav/index.json", [edge.model_dump(mode="json") for edge in request.required_internal_links])
    for page_id, page in pages.items():
        directory = "zones" if request.expected_pages[page_id] == "zone" else "instances"
        _write(destination, f"{directory}/{page_id}.json", page.model_dump(mode="json"))
    for item in request.assets:
        source = _path(retained_assets, item.asset.path) if retained_assets is not None else Path(item.source_path)
        if source.is_symlink() or source.is_junction() or _hash(source) != item.asset.sha256:
            raise ValueError("Selected runtime asset is missing or changed")
        _write(destination, item.asset.path, source.read_bytes())
    _runtime_data_v2(_bundle_bytes(destination), manifest.model_dump(mode="json"), preview=True)


def _runtime_bundle(request: GuideCatalogRequestV1, pages: dict[str, Any], package: Path, *,
                    write: bool) -> tuple[dict[str, Any], list[str]]:
    import shutil
    from tempfile import TemporaryDirectory

    from pipeline.addon.approval import bundle_fingerprint
    from pipeline.addon.package_runtime import (
        guide_runtime_interaction_evidence,
        guide_runtime_profile,
    )

    values: dict[str, Any] = dict(bundle_path=None, bundle_sha256=None, runtime_sha256=None,
        runtime_profile=None, runtime_interactions=None)
    try:
        with TemporaryDirectory(prefix="lorebook-catalog-runtime-") as work:
            candidate = Path(work) / "bundle"
            _bundle_candidate(request, pages, candidate, retained_assets=None if write else package / "bundle")
            profile = guide_runtime_profile(candidate, interface=request.interface)
            interactions = guide_runtime_interaction_evidence(candidate, interface=request.interface)
            if write:
                shutil.copytree(candidate, package / "bundle")
            else:
                retained = _path(package, "bundle")
                for path in retained.rglob("*"):
                    _path(retained, path.relative_to(retained).as_posix())
                if bundle_fingerprint(retained) != bundle_fingerprint(candidate):
                    raise ValueError("Catalog bundle differs from its selected pages/navigation/assets")
            values.update(bundle_path="bundle", bundle_sha256=bundle_fingerprint(candidate),
                runtime_sha256=profile["runtime_sha256"],
                runtime_profile=_emit(package, "runtime-profile.json", profile, write=write),
                runtime_interactions=_emit(package, "runtime-interactions.json", interactions, write=write))
    except (ValueError, OSError) as error:
        if not write:
            raise
        return values, ["Runtime/catalog structure did not qualify: " + str(error)]
    return values, []


def prepare_guide_catalog(request: GuideCatalogRequestV1 | Path, review_dir: Path) -> Path:
    """Create an honest inspection package; never regenerate or approve guides."""
    from pipeline.addon.approval import guide_editorial_review_template
    from pipeline.research.stage import _code_fingerprints

    request = (GuideCatalogRequestV1.model_validate_json(request.read_bytes()) if isinstance(request, Path)
               else GuideCatalogRequestV1.model_validate_json(canonical_bytes(request.model_dump(mode="json"))))
    review_dir = Path(review_dir).resolve()
    if review_dir.exists() or any(review_dir.is_relative_to(Path(row.source_run).resolve())
            or Path(row.source_run).resolve().is_relative_to(review_dir) for row in request.pages.values() if row is not None):
        raise ValueError("Choose a new catalog directory outside the selected frozen runs")
    review_dir.mkdir(parents=True)
    request_ref = _write(review_dir, "catalog-request.json", request.model_dump(mode="json"))
    code = _code_fingerprints()
    roots: dict[str, list[GuideCatalogRootV1]] = {}
    copy_issues: dict[str, list[str]] = {}
    for page_id, selection in request.pages.items():
        if selection is None:
            roots[page_id] = []
            continue
        try:
            roots[page_id] = _copy_roots(page_id, selection, review_dir)
        except (ValueError, OSError, KeyError, TypeError) as error:
            # Failed selected proof is an expected row, never a smaller catalog.
            # The copied reader will report its unqualified closure explicitly.
            roots[page_id] = []
            copy_issues[page_id] = ["Source copying did not qualify: " + type(error).__name__ + ": "
                + str(error).replace(str(review_dir), "<catalog>")]
    mapping = GuideArtifactMapV1(catalog_request=request_ref, pages=roots,
        copy_issues=copy_issues, verifier_code_sha256=digest(code))
    map_ref = _write(review_dir, "artifact-map.json", mapping.model_dump(mode="json"))
    rows, pages = {}, {}
    for page_id, kind in request.expected_pages.items():
        rows[page_id], page = _copied_page(review_dir, page_id, kind, request.pages[page_id], roots[page_id],
            write=True, copy_issues=copy_issues.get(page_id))
        if page is not None:
            pages[page_id] = page
    issues = [f"{page_id}: {issue}" for page_id, row in rows.items() for issue in row.issues]
    runtime: dict[str, Any] = dict(bundle_path=None, bundle_sha256=None, runtime_sha256=None,
        runtime_profile=None, runtime_interactions=None)
    if set(pages) == set(request.expected_pages) and all(
            row.source_qualification == "verified" and row.link_state == "compiled" for row in rows.values()):
        runtime, runtime_issues = _runtime_bundle(request, pages, review_dir, write=True)
        issues.extend(runtime_issues)
    else:
        issues.append("Catalog is missing a page, linked source closure or required proof")
    if code != _code_fingerprints():
        raise ValueError("Catalog verifier code changed during preparation")
    receipt = AuthoringReceiptV2(catalog_id=request.catalog_id, complete=not issues and runtime["bundle_path"] is not None,
        expected_pages=request.expected_pages, required_internal_links=request.required_internal_links,
        catalog_request=request_ref, artifact_map=map_ref, pages=rows, issues=issues, **runtime)
    _write(review_dir, "authoring-receipt.json", receipt.model_dump(mode="json"))
    _write(review_dir, "human-review.json", guide_editorial_review_template(review_dir / "authoring-receipt.json"))
    return review_dir / "authoring-receipt.json"


def verify_guide_authoring_receipt(receipt_path: Path) -> AuthoringReceiptV2:
    """Requalify copied proof only, without modifying the frozen package."""
    from pipeline.research.stage import _code_fingerprints

    receipt_path = Path(receipt_path)
    package = receipt_path.parent.resolve()
    receipt = AuthoringReceiptV2.model_validate_json(receipt_path.read_bytes())
    request = GuideCatalogRequestV1.model_validate_json(canonical_bytes(_read_ref(package, receipt.catalog_request)))
    mapping = GuideArtifactMapV1.model_validate_json(canonical_bytes(_read_ref(package, receipt.artifact_map)))
    if (mapping.catalog_request != receipt.catalog_request or set(mapping.pages) != set(request.expected_pages)
            or mapping.verifier_code_sha256 != digest(_code_fingerprints())):
        raise ValueError("Catalog request/map or current verifier profile changed")
    for page_id, records in mapping.pages.items():
        if any(row.page_id != page_id for row in records):
            raise ValueError("Copied proof roots belong to another page scope")
        _verify_inventory_bytes(package, records)
    rows, pages = {}, {}
    for page_id, kind in request.expected_pages.items():
        rows[page_id], page = _copied_page(package, page_id, kind, request.pages[page_id], mapping.pages[page_id],
            write=False, copy_issues=mapping.copy_issues.get(page_id))
        if page is not None:
            pages[page_id] = page
    if (receipt.catalog_id != request.catalog_id or receipt.expected_pages != request.expected_pages
            or receipt.required_internal_links != request.required_internal_links or receipt.pages != rows):
        raise ValueError("Catalog receipt differs from current selected-source verification")
    expected_issues = [f"{page_id}: {issue}" for page_id, row in rows.items() for issue in row.issues]
    if receipt.bundle_path is not None:
        if set(pages) != set(request.expected_pages) or any(row.source_qualification != "verified"
                or row.link_state != "compiled" for row in rows.values()):
            raise ValueError("Catalog preview lacks its full linked source closure")
        runtime, issues = _runtime_bundle(request, pages, package, write=False)
        expected_issues.extend(issues)
        if any(getattr(receipt, field) != value for field, value in runtime.items()):
            raise ValueError("Catalog runtime or offline interaction evidence changed")
    else:
        # A valid structural bundle must not be silently omitted from an alleged
        # complete receipt. Incomplete diagnostics retain their recorded reason.
        extra = [issue for issue in receipt.issues if issue not in expected_issues]
        if not extra or any(not issue.startswith(("Catalog is missing", "Runtime/catalog structure")) for issue in extra):
            raise ValueError("Incomplete catalog diagnostics changed")
        expected_issues.extend(extra)
    if receipt.issues != expected_issues or receipt.complete != (not expected_issues and receipt.bundle_path is not None):
        raise ValueError("Catalog completion/issues differ from its qualified inventory")
    return receipt
