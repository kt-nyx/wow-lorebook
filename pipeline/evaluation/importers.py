"""Read-only adapters for explicitly selected, saved guide archives.

The report, rather than directory order, selects a manuscript. Inventory is
published before any manuscript is opened so unavailable and broken rows remain
part of the collection. Historical grades stay bound to historical views.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable, Sequence
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pipeline.addon.guide_v2 import validate_guide
from pipeline.contracts.guide_v2 import ViewContext
from pipeline.evaluation.models import (
    ArchiveRoot,
    ArtifactRef,
    CaseRecord,
    CollectionRecord,
    CompletionAxes,
    LegacyResult,
    OriginalEvidence,
    ViewSnapshot,
    record_digest,
)
from pipeline.evaluation.source_headers import (
    SourceHeaderProblem,
    admit_originals,
    resolve_phase_documents,
)
from pipeline.evaluation.store import CaseStore, create_only, validate_roots
from pipeline.research.captures import CaptureStore
from pipeline.research.guide_authoring import PreparedDraft
from pipeline.research.guide_review import (
    GuideReaderReview,
    GuideSourceReview,
    _reader_fields,
    guide_review_views,
)
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.wire import expand_source_records

NORMAL_ROUTE = "research-guide-preview"
SAVED_ROUTE = "saved-research-continuation"
CORRECTION_ROUTE = "research-guide-correction"
IMPORT_PROFILE = {"schema_version": "guide_archive_import.v6", "source_headers": "phase_owned.v1",
                  "authoring_outputs": "explicit_saved_reviewed.v1",
                  "source_delivery": "journal_or_lossless_packed.v1",
                  "correction_lineage": "verified_research_result.v1",
                  "report_schemas": ["guide_preview_report.v2", "guide_preview_report.v3", "saved_pilot_diagnostic_report.v3", "guide_correction_report.v1", "guide_correction_report.v2"]}
CONTEXT_KEYS = tuple(f"{faction}-{disclosure}" for faction in ("alliance", "horde", "unknown")
                     for disclosure in ("concealed", "revealed"))


class ImportProblem(ValueError):
    """A stable safe code; the underlying exception is retained privately."""


class _Archive:
    def __init__(self, store: CaseStore, root: ArchiveRoot) -> None:
        self.store, self.root = store, root
        self.refs: dict[str, ArtifactRef] = {}
        self.manifest: dict[str, Any] | None = None

    def read(self, path: str, *, manifested: bool = False) -> tuple[Any, ArtifactRef]:
        reference = self.store.artifact_ref(self.root.root_id, path)
        if manifested:
            expected = (self.manifest or {}).get("artifacts", {}).get(path)
            if expected is None:
                raise ImportProblem("artifact_not_manifested")
            if expected != reference.sha256:
                raise ImportProblem("artifact_hash_mismatch")
        self.refs[path] = reference
        return json.loads(self.store.read_artifact(reference).decode("utf-8")), reference

    def text(self, path: str) -> tuple[str, ArtifactRef]:
        reference = self.store.artifact_ref(self.root.root_id, path)
        expected = (self.manifest or {}).get("artifacts", {}).get(path)
        if expected is None or expected != reference.sha256:
            raise ImportProblem("artifact_hash_mismatch")
        self.refs[path] = reference
        return self.store.read_artifact(reference).decode("utf-8"), reference


def _route(report: dict[str, Any]) -> tuple[str, Literal["known_saved_output", "saved_research_continuation"]]:
    if report.get("schema_version") in {"guide_preview_report.v2", "guide_preview_report.v3"} and report.get("route") == NORMAL_ROUTE:
        return NORMAL_ROUTE, "known_saved_output"
    if report.get("schema_version") == "saved_pilot_diagnostic_report.v3" and "route" not in report:
        return SAVED_ROUTE, "saved_research_continuation"
    if report.get("schema_version") in {"guide_correction_report.v1", "guide_correction_report.v2"} and report.get("route") == CORRECTION_ROUTE:
        return CORRECTION_ROUTE, "saved_research_continuation"
    raise ImportProblem("unsupported_report_route")


def import_archives(
    archives: Sequence[str | Path], output_root: str | Path, *,
    collection_id: str = "saved-guides", report_path: str = "guide-report.json",
    renderer: Callable[[Any], Any] = guide_review_views,
    predecessor_root: str | Path | None = None,
    predecessor_collection_id: str = "saved-guides",
) -> CollectionRecord:
    """Import an explicit archive list offline; repeat only identical inputs.

    Does not instantiate generation, source sessions, model clients or campaign
    accounting. All diagnostic text and original archive data remain restricted.
    """
    if not archives:
        raise ValueError("Select at least one archive")
    paths = [Path(path).resolve() for path in archives]
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate input archive")
    archive_paths: list[str | Path] = list(paths)
    validate_roots(output_root, archive_paths)
    roots = tuple(ArchiveRoot(root_id="archive-" + sha256(str(path).encode()).hexdigest()[:20],
                              path=str(path)) for path in paths)
    store = CaseStore(output_root, archives=roots)
    if predecessor_root is not None:
        previous_root, output = Path(predecessor_root).resolve(), Path(output_root).resolve()
        if output.is_relative_to(previous_root) or previous_root.is_relative_to(output):
            raise ValueError("Successor output and predecessor collection must not overlap")
    predecessor = CaseStore(predecessor_root) if predecessor_root is not None else None
    prior_collection = predecessor.get_collection(predecessor_collection_id) if predecessor is not None else None
    dependency_paths = (Path(__file__), Path(__file__).with_name("source_headers.py"),
                        Path(__file__).with_name("evidence.py"),
                        Path(__file__).parents[1] / "research/capture_library.py",
                        Path(__file__).parents[1] / "research/results.py")
    specification: dict[str, Any] = {"profile": IMPORT_PROFILE, "report_path": report_path,
                     "implementation_sha256": {path.name: sha256(path.read_bytes()).hexdigest()
                                                for path in dependency_paths}}
    profile_directory = "import-profiles/" + digest(specification)
    create_only(store.root / profile_directory / "profile.json", canonical_bytes(IMPORT_PROFILE))
    for dependency in dependency_paths:
        create_only(store.root / profile_directory / dependency.name, dependency.read_bytes())
    specification["retained_profile_artifacts"] = [store.artifact_ref("collection", profile_directory + "/" + name)
        .model_dump(mode="json") for name in ("profile.json", *(path.name for path in dependency_paths))]
    planned: list[tuple[_Archive, str | None, Any, dict[str, Any], str | None]] = []
    frozen: list[dict[str, Any]] = []
    # Only reports are read here. Detailed files cannot change membership.
    for root in roots:
        archive = _Archive(store, root)
        try:
            report, reference = archive.read(report_path)
            if not isinstance(report, dict) or not isinstance(report.get("pages"), dict):
                raise ImportProblem("invalid_report_inventory")
            if not report["pages"]:
                raise ImportProblem("empty_report_inventory")
            frozen.append({"root": root.model_dump(mode="json"), "report": reference.model_dump(mode="json")})
            for page_id, row in report["pages"].items():
                planned.append((archive, page_id, row, report, None))
        except (OSError, ValueError, TypeError) as exc:
            code = str(exc) if isinstance(exc, ImportProblem) else "archive_report_unreadable"
            planned.append((archive, None, None, {}, code))
            frozen.append({"root": root.model_dump(mode="json"), "report_error": code,
                           "retained_refs": [ref.model_dump(mode="json") for ref in archive.refs.values()]})
    predecessor_cases: dict[tuple[str, str | None], CaseRecord] = {}
    predecessor_bindings = {}
    if predecessor is not None and prior_collection is not None:
        registered_roots = {root.root_id: Path(root.path).resolve() for root in prior_collection.archives}
        prior_cases = [predecessor.get_case(identity) for identity in prior_collection.case_ids]
        for archive, page_id, *_ in planned:
            if registered_roots.get(archive.root.root_id) != Path(archive.root.path).resolve():
                raise ImportProblem("predecessor_archive_identity_mismatch")
            matches = [case for case in prior_cases if case.archive_id == archive.root.root_id
                       and case.private_metadata.get("declared_page_id", case.page_id) == page_id]
            if len(matches) != 1:
                raise ImportProblem("predecessor_case_missing" if not matches else "predecessor_case_ambiguous")
            prior = matches[0]
            predecessor_cases[(archive.root.root_id, page_id)] = prior
            predecessor_bindings[prior.case_id] = prior.digest
    specification = {**specification, "selected_archives": frozen, "predecessors": predecessor_bindings,
        "predecessor_collection": ({"collection_id": prior_collection.collection_id,
                                    "collection_sha256": record_digest(prior_collection)}
                                   if prior_collection is not None else None)}
    identities = tuple(_case_id(archive.root.root_id, page_id, digest(specification)) for archive, page_id, *_ in planned)
    frozen_hash = digest({"archives": frozen, "import_specification": specification,
                          "predecessors": predecessor_bindings})
    try:
        collection = store.get_collection(collection_id)
        if (collection.archives != roots or collection.case_ids != identities
                or collection.frozen_inputs_sha256 != frozen_hash):
            raise ValueError("Collection inputs changed; select a new output collection")
    except FileNotFoundError:
        collection = CollectionRecord(collection_id=collection_id, archives=roots, case_ids=identities,
                                      frozen_inputs_sha256=frozen_hash,
                                      created_at=datetime.now(UTC).isoformat())
    store.put_collection(collection)
    for archive, page_id, row, report, error in planned:
        # Archive refs accumulated by another page must not become this page's
        # accidental provenance. The report is the sole shared initial ref.
        archive.refs = {path: ref for path, ref in archive.refs.items() if path == report_path}
        try:
            if error:
                raise ImportProblem(error)
            if page_id is None:
                raise ImportProblem("invalid_report_page_id")
            case = _import_case(archive, page_id, row, report, report_path, renderer)
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            code = str(exc) if isinstance(exc, ImportProblem) else "invalid_case_artifact"
            case = _error_case(archive, page_id, row, report, report_path, code, exc)
        prior_case = predecessor_cases.get((archive.root.root_id, page_id))
        case = case.model_copy(update={"case_id": _case_id(archive.root.root_id, page_id, digest(specification)),
            "provenance": {**case.provenance, "import_specification": specification,
                "import_specification_sha256": digest(specification),
                "predecessor_case": {"case_id": prior_case.case_id if prior_case is not None else None,
                                     "case_sha256": prior_case.digest if prior_case is not None else None,
                                     "binding_status": "verified" if prior_case is not None else "not_supplied"}}})
        store.put_case(case)
    return collection


def _case_id(archive_id: str, page_id: str | None, specification_sha256: str | None = None) -> str:
    suffix = ":import-" + specification_sha256[:20] if specification_sha256 else ""
    if page_id is not None and not page_id.strip():
        return archive_id + ":invalid-page-" + sha256(page_id.encode()).hexdigest()[:20] + suffix
    return archive_id + ":" + (page_id or "archive-error") + suffix


def _error_case(archive: _Archive, page_id: str | None, row: Any, report: dict[str, Any],
                report_path: str, code: str, exc: Exception) -> CaseRecord:
    try:
        route, classification = _route(report)
    except ImportProblem:
        route, classification = "unsupported", "known_saved_output"
    valid_page = page_id if page_id is not None and page_id.strip() else None
    return CaseRecord(case_id=_case_id(archive.root.root_id, page_id), family_id=valid_page or "archive-error",
                      page_id=valid_page, classification=classification, archive_id=archive.root.root_id,
                      route=route, report_ref=archive.refs.get(report_path),
                      manifest_ref=archive.refs.get("run-manifest.json"), artifact_refs=tuple(archive.refs.values()),
                      completion=CompletionAxes(manuscript="invalid", legacy_review="error"),
                      error_codes=(code,), private_metadata={"import_diagnostic": str(exc), "declared_row": row,
                                                            "declared_page_id": page_id})


def _import_case(archive: _Archive, page_id: str, row: Any, report: dict[str, Any],
                 report_path: str, renderer: Callable[[Any], Any]) -> CaseRecord:
    route, classification = _route(report)
    if not page_id.strip():
        raise ImportProblem("invalid_report_page_id")
    if not isinstance(row, dict):
        raise ImportProblem("invalid_report_row")
    manifest, manifest_ref = archive.read("run-manifest.json")
    if (not isinstance(manifest, dict) or manifest.get("schema_version") != "research_run.v1"
            or digest(manifest["frozen"]) != manifest["frozen_digest"]):
        raise ImportProblem("invalid_run_manifest")
    archive.manifest = manifest
    authoring_metadata = {}
    if report.get("schema_version") in {"guide_preview_report.v3", "guide_correction_report.v2"}:
        from pipeline.research.guide_authoring_artifacts import (
            GuideAuthoringArtifactsV1,
            read_model,
            validate_authoring_artifacts,
        )
        from pipeline.research.guide_correction_contracts import GuideArtifactBinding
        from pipeline.research.guide_owner_inputs import parse_owner_input_state
        from pipeline.research.results import read_research_result

        current = read_research_result(Path(archive.root.path))
        row = current.pages[page_id]
        selected = row.get("selected_output", {})
        output_ref = selected.get("authoring")
        authoring_metadata = {"saved_candidate": row.get("saved_candidate"), "selected_output": selected,
                              "producer_qualification": "unavailable" if output_ref is None else "verified"}
        if output_ref is not None:
            roots = {"owner-" + manifest["frozen"]["run_id"]: Path(archive.root.path)}
            state_path = manifest.get("guide_owner_input_states", {}).get(page_id)
            native_origins = {}
            if state_path is not None:
                state_value, _ = archive.read(state_path, manifested=True)
                state = parse_owner_input_state(state_value)
                roots.update({key: Path(value) for key, value in state.artifact_roots.items()})
                roots[state.producer_root_id] = Path(archive.root.path)
                native_origins = state.native_origins
            authoring = read_model(GuideArtifactBinding.model_validate(output_ref), roots, GuideAuthoringArtifactsV1)
            validate_authoring_artifacts(authoring, roots, native_origins=native_origins)
            authoring_metadata["producer"] = authoring.producer.model_dump(mode="json")
    correction_lineage = _correction_lineage(archive, report) if route == CORRECTION_ROUTE else {}
    if report.get("frozen_digest") is not None and report["frozen_digest"] != manifest["frozen_digest"]:
        raise ImportProblem("report_manifest_binding_mismatch")
    lineage, lineage_errors = _checkpoint_lineage(archive, report) if route == SAVED_ROUTE else ({}, [])
    base: dict[str, Any] = dict(case_id=_case_id(archive.root.root_id, page_id), family_id=page_id, page_id=page_id,
                classification=classification, archive_id=archive.root.root_id, route=route,
                report_ref=archive.refs[report_path], manifest_ref=manifest_ref,
                provenance={"frozen": manifest["frozen"], "report_schema": report["schema_version"],
                            "report_run_status": report.get("status"), "report_complete": report.get("complete"),
                            "current_run_manifest": {"raw_sha256": manifest_ref.sha256,
                                "canonical_sha256": digest(manifest), "frozen_sha256": manifest["frozen_digest"]},
                            **lineage, **correction_lineage},
                private_metadata={"declared_row": row, "authoring_output": authoring_metadata})
    generation = ("complete" if row.get("complete") is True else
                  "incomplete" if row.get("complete") is False else "unknown")
    if not row.get("page"):
        return CaseRecord(**base, artifact_refs=tuple(archive.refs.values()),
                          completion=CompletionAxes.model_validate(dict(manuscript="missing", generation=generation,
                              source_review="missing", newcomer_review="missing", section_coverage="not_assessed",
                              linking="not_assessed", publication="pending")),
                          error_codes=("manuscript_unavailable", *lineage_errors))
    raw_page, page_ref = archive.read(row["page"], manifested=True)
    page = validate_guide(raw_page)
    page_json = page.model_dump(mode="json")
    page_hash = digest(page_json)
    if page_hash != row.get("page_sha256") or getattr(page, "zone_id", getattr(page, "instance_id", None)) != page_id:
        raise ImportProblem("page_binding_mismatch")
    prepared_json, prepared_ref = archive.read(row["prepared_draft"], manifested=True)
    prepared = PreparedDraft.model_validate(prepared_json)
    if prepared.page_sha256 != page_hash or prepared.page.model_dump(mode="json") != page_json:
        raise ImportProblem("prepared_page_binding_mismatch")
    review, review_ref = (archive.read(row["review"], manifested=True) if row.get("review") else (None, None))
    if review is not None and any(review.get(key) != expected for key, expected in {
        "page_sha256": page_hash, "selection_sha256": prepared.selection_sha256,
        "plan_sha256": prepared.plan_sha256,
    }.items()):
        raise ImportProblem("review_draft_binding_mismatch")
    views, representation = _views(archive, row, review, page, renderer)
    legacy: list[LegacyResult] = []
    metadata = base["private_metadata"]
    metadata["page_kind"] = "zone" if hasattr(page, "zone_id") else "instance"
    if review is not None:
        GuideSourceReview.model_validate(review["source_review"])
        for reader in review["reader_reviews"]:
            GuideReaderReview.model_validate(reader["review"])
        legacy.append(LegacyResult(result_id=base["case_id"] + ":legacy", kind="guide_review_result",
                                   raw_payload=review, artifact_ref=review_ref, page_sha256=page_hash,
                                   view_bindings={v.key: v.display_sha256 for v in views}, binding_status="verified",
                                   provenance={"origin": "imported_legacy", "positive_warrants": "not_retrospectively_added"}))
    evidence, crosswalk, evidence_errors = _evidence(archive, review, page_json, prepared)
    metadata["source_crosswalk"] = crosswalk
    if "opening_frame" in crosswalk:
        metadata["opening_frame"] = crosswalk.pop("opening_frame")
    # A later artifact is a separately identified variant, never a selector.
    selected = row["page"].split("/")
    revision = next((part.removeprefix("revision-") for part in selected if part.startswith("revision-")), None)
    metadata["unselected_manuscripts"] = [path for path in manifest["artifacts"]
        if path.startswith(f"guides/{page_id}/") and path.endswith("/page.json") and path != row["page"]]
    if not review:
        old_status = "missing"
    elif (review["source_review"].get("disposition") == "pass"
          and all(reader["review"].get("disposition") == "pass" for reader in review["reader_reviews"])):
        old_status = "pass"
    else:
        disposition = review["source_review"].get("disposition")
        old_status = "blocked" if disposition == "blocked" else "revise"
    source_status = review["source_review"]["disposition"] if review else "missing"
    reader_statuses = [reader["review"]["disposition"] for reader in review["reader_reviews"]] if review else []
    newcomer_status = ("missing" if not reader_statuses else "blocked" if "blocked" in reader_statuses
                        else "revise" if "revise" in reader_statuses else "pass")
    inventory_complete = crosswalk.get("frozen_selection", {}).get("inventory_complete")
    section_coverage = ("complete" if inventory_complete is True else
                        "incomplete" if inventory_complete is False else "unknown")
    linking = ("incomplete" if prepared.status == "links_pending" else
               "verified" if prepared.link_proposals_sha256 is not None else "unknown")
    metadata["linking_crosswalk"] = {"prepared_status": prepared.status,
        "link_proposals_sha256": prepared.link_proposals_sha256, "binding": "hash_verified_prepared_draft"}
    evidence_status = ("verified" if evidence and all(item.eligible_for_factual_pass for item in evidence)
                       else "partial" if any(item.eligible_for_factual_pass for item in evidence)
                       else "unverified" if evidence else "unavailable")
    return CaseRecord(**base, scope=prepared.mode, artifact_refs=tuple(archive.refs.values()),
                      selected_revision=revision, selected_variant="unlinked" if "unlinked" in selected else "linked",
                      page_sha256=page_hash, prepared_sha256=prepared_ref.sha256,
                      review_sha256=review_ref.sha256 if review_ref else None, views=tuple(views),
                      legacy_results=tuple(legacy), evidence=evidence, error_codes=tuple([*lineage_errors, *evidence_errors]),
                      completion=CompletionAxes.model_validate(dict(manuscript="present", generation=generation,
                          legacy_review=old_status, source_review=source_status, newcomer_review=newcomer_status,
                          section_coverage=section_coverage, linking=linking, maps="not_assessed",
                          navigation="not_assessed", execution="unknown", representation=representation, evidence=evidence_status,
                          publication="pending")))


def _correction_lineage(archive: _Archive, report: dict[str, Any]) -> dict[str, Any]:
    """Reuse the pure authenticated child reader; never reopen its parent run."""
    from pipeline.research.results import read_research_result

    try:
        result = read_research_result(Path(archive.root.path))
        if result.route != CORRECTION_ROUTE or result.report != report:
            raise ValueError("Selected correction report differs from its saved authenticated result")
        _, request_ref = archive.read("correction/request.json", manifested=True)
        successor, successor_ref = archive.read("correction/successor.json", manifested=True)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ImportProblem("correction_lineage_unverified") from exc
    return {"correction_lineage": {"binding_status": "verified", "declaration": report["lineage"],
        "request_ref": request_ref.model_dump(mode="json"), "successor_ref": successor_ref.model_dump(mode="json"),
        "owner_decision": successor["owner_decision"], "selected_result": successor["selected_result"],
        "external_parent_manifest": {"verification": "unavailable",
            "reason": "external_parent_manifest_not_explicitly_selected",
            "declared_sha256": report["lineage"]["parent_manifest_raw_sha256"]}}}


def _checkpoint_lineage(archive: _Archive, report: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Check the saved continuation's declaration without guessing an external root.

    A matching declared checkpoint hash is a lineage binding, not verification
    of the external checkpoint manifest and not a digest of this run manifest.
    """
    result: dict[str, Any] = {"external_checkpoint_manifest": {
        "verification": "unavailable", "reason": "external_checkpoint_manifest_not_explicitly_selected",
        "declared_sha256": report.get("checkpoint_manifest_sha256")}}
    try:
        lineage, reference = archive.read("checkpoint-lineage.json", manifested=True)
    except OSError as exc:
        result["checkpoint_lineage"] = {"binding_status": "unavailable", "restricted_diagnostic": str(exc)}
        return result, ["checkpoint_lineage_unavailable"]
    if (not isinstance(lineage, dict) or lineage.get("schema_version") != "saved_pilot_diagnostic_protocol.v3"
            or not isinstance(report.get("classification"), str) or not report["classification"].strip()
            or not isinstance(report.get("run_id"), str) or not report["run_id"].strip()
            or lineage.get("classification") != report.get("classification")
            or lineage.get("run_id") != report.get("run_id")
            or not re.fullmatch(r"[a-f0-9]{64}", str(report.get("checkpoint_manifest_sha256", "")))
            or lineage.get("checkpoint_manifest_sha256") != report["checkpoint_manifest_sha256"]
            or ("route" in lineage and lineage["route"] != SAVED_ROUTE)):
        raise ImportProblem("checkpoint_lineage_binding_mismatch")
    result["checkpoint_lineage"] = {"binding_status": "verified_declaration",
        "artifact_ref": reference.model_dump(mode="json"), "raw_payload": lineage}
    return result, []


def _views(archive: _Archive, row: dict[str, Any], review: Any, page: Any,
           renderer: Callable[[Any], Any]) -> tuple[list[ViewSnapshot], str]:
    if set(row.get("views", {})) != set(CONTEXT_KEYS):
        raise ImportProblem("historical_view_membership_mismatch")
    saved_reviews = {v["key"]: v for v in review["views"]} if review else {}
    if review and set(saved_reviews) != {"view-" + key for key in CONTEXT_KEYS}:
        raise ImportProblem("review_view_membership_mismatch")
    try:
        current = {v.key: v for v in renderer(page)}
        render_status = "matched"
    except Exception:
        # Renderer changes cannot erase hash-valid historical grades.
        current, render_status = {}, "unchecked"
    result = []
    for key in CONTEXT_KEYS:
        declared = row["views"][key]
        display, _ = archive.read(declared["json"], manifested=True)
        markdown, markdown_ref = archive.text(declared["formatted"])
        display_hash = digest(display)
        if display_hash != declared["sha256"]:
            raise ImportProblem("historical_display_hash_mismatch")
        context = ViewContext.model_validate(dict(faction={"alliance": "Alliance", "horde": "Horde", "unknown": "unknown"}[key.split("-")[0]],
                              disclosure=key.split("-")[1]))
        view_key = "view-" + key
        if review:
            prior = saved_reviews[view_key]
            if (prior["display_sha256"] != display_hash or prior["display"] != display
                    or prior["markdown"] != markdown or prior["context"] != context.model_dump(mode="json")):
                raise ImportProblem("review_historical_view_binding_mismatch")
        status = "unchecked"
        if view_key in current:
            new = current[view_key]
            status = "matched" if (new.display == display and new.markdown == markdown) else "mismatch"
            if status == "mismatch":
                render_status = "mismatch"
        result.append(ViewSnapshot.model_validate(dict(key=view_key, context=context, display_sha256=display_hash, display=display,
                                   markdown=markdown, markdown_sha256=markdown_ref.sha256,
                                   variant_id="historical-" + digest({"display": display_hash, "markdown": markdown_ref.sha256})[:20],
                                   representation_status=status,
                                   authored_fields={field["key"]: field["text"] for field in _reader_fields(display)})))
    if review:
        bindings = {view.key: view.display_sha256 for view in result}
        for reader in review["reader_reviews"]:
            if not reader["view_keys"] or any(bindings.get(key) != reader["display_sha256"] for key in reader["view_keys"]):
                raise ImportProblem("reader_view_binding_mismatch")
        covered = [key for reader in review["reader_reviews"] for key in reader["view_keys"]]
        if sorted(covered) != sorted(bindings):
            raise ImportProblem("reader_context_membership_mismatch")
    return result, render_status


def _restore_packet(packet: dict[str, Any], audit: dict[str, Any]) -> dict[str, Any]:
    """Undo only the documented metadata encoding, in its own hash domain."""
    restored = deepcopy(packet)
    definitions = restored.pop("source_pointer_definitions", [])
    reference = restored.pop("source_review_metadata_audit")
    if reference["artifact_digest"] != digest(audit):
        raise ImportProblem("source_audit_digest_mismatch")
    # Added by phase execution after the pre-compaction packet was bound.
    restored.pop("source_discovery_leads", None)
    for occurrence in audit["source_pointer_occurrences"]:
        owner = restored
        for key in occurrence["path"][:-1]:
            owner = owner[key]
        encoded = owner[occurrence["path"][-1]]
        if set(encoded) != {"source_pointer_ref"} or definitions[encoded["source_pointer_ref"]] != occurrence["value"]:
            raise ImportProblem("source_audit_pointer_mismatch")
        owner[occurrence["path"][-1]] = deepcopy(occurrence["value"])
    if "source_selection" in audit:
        restored["source_selection"] = deepcopy(audit["source_selection"])
    if "owner_input_handoff" in audit:
        # Reconstruct the host pre-projection hash domain. Literal delivery
        # still comes from the unchanged model packet and native request.
        restored["owner_input_handoff"] = deepcopy(audit["owner_input_handoff"])
    if digest(restored) != audit["original_packet_digest"]:
        raise ImportProblem("source_original_packet_digest_mismatch")
    return restored


def _request_delivery(archive: _Archive, phase: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Corroborate only the saved operation's exact offered request prefix."""
    operation = phase["header"].get("model_operation_id")
    if not isinstance(operation, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", operation):
        return "unavailable", []
    prefix = f"model-operations/{operation}/"
    try:
        request, _ = archive.read(prefix + "codex-request.json")
        receipt, _ = archive.read(prefix + "codex-response-receipt.json")
        dispatch, _ = archive.read(prefix + "codex-dispatch.json")
    except FileNotFoundError:
        return "unavailable", []
    fingerprint = digest(request)
    history = request.get("host_request", {}).get("input")
    if (request.get("operation_id") != operation or not isinstance(history, list) or not history
            or phase["history"][:len(history)] != history
            or receipt.get("request_fingerprint") != fingerprint
            or dispatch.get("request_fingerprint") != fingerprint
            or receipt.get("returncode") != 0 or receipt.get("redacted") is not False):
        return "unverified", []
    for name in ("stdout", "stderr", "final"):
        encoded = receipt.get(name + "_base64")
        if encoded is None or sha256(base64.b64decode(encoded, validate=True)).hexdigest() != receipt.get(name + "_sha256"):
            return "unverified", []
    return "verified_request_prefix", history


def _hydrate(records: Any, documents: dict[str, Any]) -> list[dict[str, Any]]:
    rows = expand_source_records(records) if isinstance(records, dict) else deepcopy(records)
    for row in rows:
        if row.get("pointer") or row.get("source_pointer") or row.get("pointer_status") != "resolved":
            continue
        document_id = row.get("document_id")
        doc = documents.get(document_id, {}) if isinstance(document_id, str) else {}
        coordinate = ("field:" + row["field_id"] if row.get("field_id") is not None else
                      "block:" + str(row["block_index"]) if row.get("block_index") is not None else None)
        if not coordinate or not all(key in doc for key in ("capture_digest", "source_id", "revision_id")):
            row["header_resolution_error_code"] = "phase_document_header_unavailable"
            continue
        if type(row.get("start")) is not int or type(row.get("end")) is not int:
            continue
        row["pointer"] = {"source_id": doc["source_id"], "revision_id": doc["revision_id"],
            "locator": f"capture:{doc['capture_digest']}/{coordinate}:{row['start']}:{row['end']}",
            "excerpt_hash": "sha256:" + sha256(row["text"].encode("utf-8")).hexdigest()}
    return rows


def _restore_assignment_plan(compact: dict[str, Any], audit: dict[str, Any], prepared: PreparedDraft,
                             originals: Sequence[OriginalEvidence]) -> dict[str, Any]:
    """Invert only guide_source_review_assignment.v1, never the packet hash domain.

    The audit is comparison metadata, not a source grant. Reference IDs must
    resolve through already admitted delivered originals before their exact
    pointers can reconstruct the canonical plan. All other fields must survive.
    """
    try:
        assignment = audit["assignment"]
        if assignment["schema_version"] != "guide_source_review_assignment.v1":
            raise ValueError("Unknown source assignment")
        canonical = assignment["original_chapter_plan"]
        from pipeline.research.guide_authoring import decode_prepared_guide_plan

        checked = decode_prepared_guide_plan(canonical)
        if (checked.model_dump(mode="json") != canonical or checked.mode != prepared.mode
                or checked.selection_sha256 != prepared.selection_sha256
                or checked.plan_sha256 != prepared.plan_sha256
                or digest(canonical["plan"]) != prepared.plan_sha256):
            raise ValueError("Canonical plan differs from selected manuscript")
        core = prepared.mode == "core_prose_diagnostic"
        fields = (set(canonical) - {"single_chapter_sources", "gaps"} if core
                  else set(canonical) - {"single_chapter_sources"}) | {"single_chapter_evidence_ids"}
        if set(compact) != fields or set(compact["plan"]) != set(canonical["plan"]):
            raise ValueError("Unknown compact plan fields")
        by_id: dict[str, OriginalEvidence] = {}
        for original in originals:
            if original.id in by_id and by_id[original.id].pointer != original.pointer:
                raise ValueError("Ambiguous original identity")
            by_id.setdefault(original.id, original)

        def pointers(ids: Any) -> list[dict[str, Any]]:
            if not isinstance(ids, list) or any(not isinstance(eid, str) or not eid.strip() for eid in ids):
                raise ValueError("Invalid compact evidence IDs")
            result = []
            for eid in dict.fromkeys(ids):
                original = by_id[eid]
                if not original.eligible_for_factual_pass or original.pointer is None:
                    raise ValueError("Plan reference lacks a verified delivered original")
                result.append(original.pointer.model_dump(mode="json"))
            return result

        chapters, expected = compact["plan"]["chapters"], canonical["plan"]["chapters"]
        if not isinstance(chapters, list) or len(chapters) != len(expected):
            raise ValueError("Compact chapter membership differs")
        references = []
        for chapter, full in zip(chapters, expected, strict=True):
            if (set(chapter) != (set(full) - {"source_refs"}) | {"source_evidence_ids"}
                    or chapter["id"] != full["id"]):
                raise ValueError("Compact chapter fields or order differ")
            refs = pointers(chapter["source_evidence_ids"])
            if refs != full["source_refs"]:
                raise ValueError("Compact chapter originals differ")
            references.append(refs)
        single = pointers(compact["single_chapter_evidence_ids"])
        if single != canonical["single_chapter_sources"]:
            raise ValueError("Compact single-chapter originals differ")
        restored = deepcopy(compact)
        for chapter, refs in zip(restored["plan"]["chapters"], references, strict=True):
            del chapter["source_evidence_ids"]
            chapter["source_refs"] = refs
        del restored["single_chapter_evidence_ids"]
        restored["single_chapter_sources"] = single
        if core:
            restored["gaps"] = deepcopy(canonical["gaps"])
        if restored != canonical or digest(restored["plan"]) != prepared.plan_sha256:
            raise ValueError("Compact plan changed canonical content")
        return restored
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise ImportProblem("source_compact_plan_binding_mismatch") from exc


def _evidence(archive: _Archive, review: Any, page: dict[str, Any], prepared: PreparedDraft
              ) -> tuple[tuple[OriginalEvidence, ...], dict[str, Any], list[str]]:
    if review is None:
        return (), {"starting_packet": "unavailable", "actual_delivery": "unavailable"}, []
    crosswalk: dict[str, Any] = {"starting_packet": "unverified", "actual_delivery": "unavailable"}
    try:
        from pipeline.evaluation.evidence import verify_original_records

        # The combined result explicitly selects its source phase; never choose
        # a largest revision directory or invoke the generation phase runner.
        paths = review["phase_paths"]
        if not paths:
            raise ImportProblem("source_phase_unavailable")
        phase, phase_ref = archive.read(paths[0], manifested=True)
        if phase["payload"] != review["source_review"]:
            raise ImportProblem("source_phase_result_mismatch")
        packet = json.loads(phase["history"][0]["content"])
        if phase["history"][0].get("role") != "user":
            raise ImportProblem("source_phase_packet_unavailable")
        envelope = {"packet": packet, "prior_history": None, "authorized_registry_corrections": None}
        if digest(envelope) != phase["header"]["input_hashes"]["packet"]:
            raise ImportProblem("source_phase_envelope_mismatch")
        audit, _ = archive.read(packet["source_review_metadata_audit"]["artifact_path"], manifested=True)
        restored = _restore_packet(packet, audit)
        if digest(restored) != review["source_packet_sha256"]:
            raise ImportProblem("source_review_packet_binding_mismatch")
        chapter_plan = restored["chapter_plan"]
        compact_plan = ("single_chapter_evidence_ids" in chapter_plan or any(
            "source_evidence_ids" in chapter for chapter in chapter_plan["plan"]["chapters"]))
        if (restored["public_page"] != page or restored["subject"]["id"] != getattr(prepared.page, "zone_id", getattr(prepared.page, "instance_id", None))
                or digest(restored["frozen_selection"]) != prepared.selection_sha256
                or (not compact_plan and (chapter_plan["plan_sha256"] != prepared.plan_sha256
                    or digest(chapter_plan["plan"]) != prepared.plan_sha256))):
            raise ImportProblem("source_packet_manuscript_binding_mismatch")
        # Compact-plan success is committed only after the delivered-ID inverse
        # binds the whole canonical plan; a failed inverse returns no evidence.
        pending = deepcopy(crosswalk) if compact_plan else crosswalk
        pending.update(starting_packet="verified", phase_envelope_sha256=digest(envelope),
                         precompaction_packet_sha256=digest(restored),
                         delivery_scope="saved_operation_request_prefix_only")
        pending["frozen_selection"] = {"binding_status": "verified",
            "selection_sha256": prepared.selection_sha256,
            "inventory_complete": restored["frozen_selection"].get("inventory_complete")}
        boundary = restored.get("checked_basis", {}).get("boundary", {})
        pending["opening_frame"] = {key: boundary[key] for key in (
            "entry_situation", "constraints", "entry_basis_evidence_ids") if key in boundary}
        resolution = resolve_phase_documents(archive, phase)
        pending["phase_documents"] = {"reader_view_digest": resolution.reader_view_digest,
            "source_view_ref": resolution.source_view.digest, "header_origins": resolution.header_origins,
            "diagnostic_codes": resolution.diagnostic_codes}
        store = CaptureStore(Path(archive.root.path) / "sources" / "objects")
        if not store.root.resolve().is_relative_to(Path(archive.root.path).resolve()):
            raise ImportProblem("capture_store_root_escape")
        source_view = resolution.source_view
        try:
            request_status, history = _request_delivery(archive, phase)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            request_status, history = "unverified", []
            pending["request_restricted_diagnostic"] = str(exc)
        pending["actual_delivery"] = request_status
        initial = _hydrate(packet.get("source_records", []), resolution.documents)
        with store.verification_batch():
            originals = list(admit_originals(verify_original_records(initial, capture_store=store, source_view=source_view,
                delivery_status="starting_packet_verified", artifact_ref=phase_ref), source_view,
                documents=resolution.documents))
            # Later tool output can be qualified only when present in the
            # corroborated actual request. The offered-ID list alone is no proof.
            for message in history:
                if message.get("type") != "function_call_output":
                    continue
                try:
                    output = json.loads(message["output"])
                except (ValueError, TypeError):
                    continue
                units = output.get("units", []) if isinstance(output, dict) else []
                if units and digest(output) in resolution.delivered_result_digests:
                    originals.extend(admit_originals(verify_original_records(_hydrate(units, resolution.documents),
                        capture_store=store, source_view=source_view, delivery_status="full_delivery_verified",
                        artifact_ref=phase_ref), source_view, documents=resolution.documents))
        unique: dict[str, OriginalEvidence] = {}
        for original in originals:
            if original.id in unique and unique[original.id].text != original.text:
                raise ImportProblem("source_evidence_identity_mismatch")
            unique.setdefault(original.id, original)
        if compact_plan:
            _restore_assignment_plan(chapter_plan, audit, prepared, originals)
        return tuple(unique.values()), pending, []
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        code = str(exc) if isinstance(exc, (ImportProblem, SourceHeaderProblem)) else "source_evidence_unavailable"
        crosswalk["restricted_diagnostic"] = str(exc)
        return (), crosswalk, [code]
