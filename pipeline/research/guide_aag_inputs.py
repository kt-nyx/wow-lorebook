"""The exact source-ready input to the shared At-a-Glance stage.

This is a section snapshot, not approval of a guide. Its frame is authenticated
against the real completed basis phases; literal records are checked against
the immutable capture store again when loaded. Host paths never enter prompts.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pipeline.research.runtime import canonical_bytes, digest

SEED_SCHEMA = "aag_source_seed.v1"


def _json_model(model: Any, value: Any) -> Any:
    return model.model_validate_json(canonical_bytes(value))


@dataclass(frozen=True)
class LoadedAagSeed:
    path: Path
    value: dict[str, Any]
    basis: Any
    library: Any
    root: Any

    @property
    def seed_sha256(self) -> str:
        return digest(self.value["content"])

    @property
    def accepted_originals(self) -> dict[str, dict[str, Any]]:
        return self.value["content"]["accepted_originals"]


@dataclass(frozen=True)
class AagPinnedInputs:
    """Authenticated fixed research for the ordinary full-stage writer path."""
    seed: LoadedAagSeed
    package: Any
    brief: Any


def _basis_value(basis: Any) -> dict[str, Any]:
    return {"metadata": asdict(basis.metadata), "brief": basis.brief.model_dump(mode="json"),
        "boundary": basis.boundary.model_dump(mode="json"),
        "inventory": basis.inventory.model_dump(mode="json"),
        "research": basis.research.model_dump(mode="json"),
        "offered_evidence_ids": sorted(basis.offered_evidence_ids),
        "offered_documents": sorted(basis.offered_documents), "source_packet": basis.source_packet,
        "phase_paths": list(basis.phase_paths), "blockers": list(basis.blockers), "reconciled": basis.reconciled}


def _parse_basis(value: dict[str, Any]) -> Any:
    from pipeline.research.guide_models import (
        GuideBoundaryCheckPayload,
        GuideCandidateInventory,
        GuideResearchPayload,
    )
    from pipeline.research.guide_research import GuideBasis
    from pipeline.research.models import PageBriefPayload
    from pipeline.research.projection import PageMetadata

    return GuideBasis(PageMetadata(**value["metadata"]), _json_model(PageBriefPayload, value["brief"]),
        _json_model(GuideBoundaryCheckPayload, value["boundary"]), _json_model(GuideCandidateInventory, value["inventory"]),
        _json_model(GuideResearchPayload, value["research"]), frozenset(value["offered_evidence_ids"]),
        frozenset(value["offered_documents"]), value["source_packet"], tuple(value["phase_paths"]),
        tuple(value["blockers"]), value["reconciled"])


def _authenticate_basis(root: Any, basis: Any) -> dict[str, dict[str, Any]]:
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_owner_inputs import verify_native_producer

    if not basis.ready or not basis.phase_paths:
        raise ValueError("AAG needs an accepted source-ready basis")
    phases = [_completed_phase(root, path) for path in basis.phase_paths]
    for phase in phases:
        verify_native_producer(root, phase)
        if phase.artifact.get("header", {}).get("subject_id") != basis.metadata.id:
            raise ValueError("AAG basis phase belongs to another subject")
    research = [phase for phase in phases if phase.artifact["payload"] == basis.research.model_dump(mode="json")]
    boundary = [phase for phase in phases if phase.artifact["payload"] == basis.boundary.model_dump(mode="json")]
    if not research or not boundary or basis.brief != basis.research.brief:
        raise ValueError("AAG frame does not match its authenticated research and boundary producers")
    if research[-1].packet.get("subject") != asdict(basis.metadata):
        raise ValueError("AAG subject differs from its actual reconciled research request")
    if "reconciled" not in research[-1].path:
        raise ValueError("AAG frame lacks a completed reconciliation producer")
    return merge_original_records(*(phase_original_records(phase) for phase in phases))


def source_snapshot(run: Any) -> dict[str, Any]:
    """Freeze actual source capabilities, preserving order and issued handles."""
    session = run.sources
    if session is None:
        raise ValueError("AAG source stage requires the ordinary source session")
    records = {key: session._json_record(row) for key, row in run.library._records.items()}
    historical = dict(getattr(run.library, "_retained_reader_views", {}))
    # A prior read can precede an ordinary append. Keep every selected prefix
    # view so its original evidence identity can be recreated, not renamed.
    for file in sorted((session.store.root / "views").glob("*/*.json")):
        view = session.store.get_view(file.stem)
        if (tuple(session.view.capture_digests[:len(view.capture_digests)]) == tuple(view.capture_digests)
                and view.legacy_resolvers == session.view.legacy_resolvers
                and view.parser_policy_version == session.view.parser_policy_version
                and view.interpretation_policy_version == session.view.interpretation_policy_version):
            from pipeline.research.capture_library import CaptureLibrary
            reader = CaptureLibrary(session.store, view, bindings={key: value for key, value in session.bindings.items()
                if key in view.capture_digests})
            historical[reader.view_digest] = view
    action = session.directory / "action-state.json"
    attempt = session.directory / "acquisitions" / "state.json"
    http_attempt = session.directory / "http-budget" / "state.json"
    return {"view": session.view.model_dump(mode="json"),
        "reader_view_digest": run.library.view_digest,
        "bindings": {key: value.model_dump(mode="json") for key, value in session.bindings.items()},
        "records": records,
        "retained_reader_views": {key: view.model_dump(mode="json") for key, view in historical.items()},
        "registry_state": session.registry.export_state(),
        "candidates": {key: asdict(value) for key, value in session.candidates.items()},
        "discovered_documents": deepcopy(list(session._discovered_documents.items())),
        "discovered_wiki_candidates": deepcopy(list(session._discovered_wiki_candidates.items())),
        "captured_candidate_handles": sorted(session._captured_candidate_handles),
        "action_state": json.loads(action.read_bytes()) if action.exists() else {"attempts": 0},
        "source_attempt_state": json.loads(attempt.read_bytes()) if attempt.exists() else None,
        "http_attempt_state": json.loads(http_attempt.read_bytes()) if http_attempt.exists() else None}


def export_aag_seed(run: Any, basis: Any) -> LoadedAagSeed:
    """Export at the real ready-basis hook, before public entry/planning work."""
    from pipeline.research.guide_owner_inputs import _current_root
    relative = f"editorial/{basis.metadata.id}/aag-source-seed.json"
    if relative in run.manifest["artifacts"]:
        saved = load_aag_seed(run.directory / relative)
        from pipeline.research.guide_descriptive import _frame
        if _frame(saved.basis) != _frame(basis):
            raise ValueError("Existing AAG source seed has a different checked frame")
        return saved
    root = _current_root(run)
    originals = _authenticate_basis(root, basis)
    page = basis.metadata.id
    roles = {key: int(limit - run.state.data.get("counters", {}).get(key, 0))
        for key, limit in run.state.data["limits"].items() if key.startswith(page + "-")}
    content = {"page_id": page, "basis": _basis_value(basis), "accepted_originals": originals,
        "sources": source_snapshot(run), "source_manifest": json.loads((run.directory / "source_manifest.json").read_bytes()),
        "configuration": run.manifest["frozen"]["configuration"],
        "client": run.manifest["frozen"]["client"], "remaining_role_limits": roles,
        "phase_bindings": {path: root.read(path, manifested=True)[1].model_dump(mode="json") for path in basis.phase_paths}}
    value = {"schema_version": SEED_SCHEMA, "producer_root": str(run.directory.resolve()),
        "producer_root_id": root.root_id, "store_path": str(run.sources.store.root.resolve()),
        "content_sha256": digest(content), "content": content}
    run.save(relative, value)
    return LoadedAagSeed(run.directory / relative, value, basis, run.library, root)


def load_aag_seed(path: Path) -> LoadedAagSeed:
    from pipeline.research.archive_read_context import archive_physical_path
    from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceView
    from pipeline.research.guide_correction_inputs import _restore_records, _Root

    path = Path(path)
    value = json.loads(path.read_bytes())
    if value.get("schema_version") == "aag_historical_source_seed.v1":
        from pipeline.research.guide_aag_archive import load_archived_aag_seed
        return load_archived_aag_seed(path)
    if value.get("schema_version") != SEED_SCHEMA or digest(value["content"]) != value["content_sha256"]:
        raise ValueError("AAG source seed version/content hash mismatch")
    root = _Root(value["producer_root_id"], Path(value["producer_root"]))
    relative = path.resolve().relative_to(root.physical_path.resolve()).as_posix()
    if root.read(relative, manifested=True)[0] != value:
        raise ValueError("AAG seed is not the recorded producer artifact")
    basis = _parse_basis(value["content"]["basis"])
    originals = _authenticate_basis(root, basis)
    if originals != value["content"]["accepted_originals"]:
        raise ValueError("AAG seed originals differ from actual producer delivery")
    for relative, binding in value["content"]["phase_bindings"].items():
        if root.read(relative, manifested=True)[1].model_dump(mode="json") != binding:
            raise ValueError("AAG basis artifact binding changed")
    snap = value["content"]["sources"]
    store = CaptureStore(archive_physical_path(Path(value["store_path"])))
    view = _json_model(SourceView, snap["view"])
    if store.get_view(view.digest) != view:
        raise ValueError("AAG source view changed")
    bindings = {key: _json_model(CaptureBinding, row) for key, row in snap["bindings"].items()}
    library = CaptureLibrary(store, view, bindings=bindings)
    if library.view_digest != snap["reader_view_digest"]:
        raise ValueError("AAG reader identity changed")
    setattr(library, "_retained_reader_views", {key: _json_model(SourceView, row)
        for key, row in snap["retained_reader_views"].items()})
    _restore_records(library, list(snap["records"].values()))
    return LoadedAagSeed(path, value, basis, library, root)


def prepare_seed_source(loaded: LoadedAagSeed, directory: Path) -> Path:
    """Create ordinary capture input, keeping the original full catalog."""
    from pipeline.research.capture_library import CaptureBinding
    from pipeline.research.captures import CaptureStore
    from pipeline.research.inputs import CaptureResearchInput, RequestedCapturePage, _copy_view
    from pipeline.research.runtime import atomic_json

    directory = Path(directory)
    destination = CaptureStore(directory / "objects")
    _copy_view(loaded.library.store, destination, loaded.library.source_view)
    snapshot = getattr(loaded.library, "_aag_package_snapshot", loaded.value["content"]["sources"])
    bindings = {key: _json_model(CaptureBinding, row)
        for key, row in snapshot["bindings"].items()}
    requests_by_id = {binding.project_page_id: RequestedCapturePage(entity_id=binding.project_page_id, entity_type=binding.entity_type,
        parent_zone_id=binding.parent_zone_id, primary_capture_digest=key)
        for key, binding in bindings.items() if binding.source_role == "primary"}
    order = list(dict.fromkeys(row["entity_id"] for row in loaded.value["content"]["source_manifest"]
        if row["entity_id"] in requests_by_id))
    if set(order) != set(requests_by_id):
        raise ValueError("AAG source catalog is incomplete")
    requests = [requests_by_id[key] for key in order]
    request = CaptureResearchInput(schema_version="capture_research_input.v1", store_path="objects",
        source_view_ref=loaded.library.source_view.digest, bindings=bindings, requested_pages=tuple(requests))
    atomic_json(directory / "capture-input.json", request.model_dump(mode="json"))
    return directory


def restore_seed_session(run: Any, loaded: LoadedAagSeed, *, snapshot: dict[str, Any] | None = None) -> None:
    """Restore the exact source-ready capabilities, without replaying paid calls."""
    from pipeline.research.captures import SourceView
    from pipeline.research.guide_correction_inputs import _restore_records
    from pipeline.research.runtime import atomic_json
    snap = snapshot or getattr(loaded.library, "_aag_package_snapshot", loaded.value["content"]["sources"])
    session = run.sources
    run.aag_import_correction_used = bool(getattr(loaded.library, "_aag_import_correction_used", False))
    run.aag_import_correction_owner = getattr(loaded.library, "_aag_import_correction_owner", None)
    run.aag_import_replacements_used = getattr(loaded.library, "_aag_import_replacements_used", 0)
    run.aag_import_replacement_owners = list(getattr(loaded.library, "_aag_import_replacement_owners", ()))
    run.aag_import_lineage_binding = getattr(loaded.library, "_aag_import_lineage_binding", None)
    if session.view.model_dump(mode="json") != snap["view"] or session.library.view_digest != snap["reader_view_digest"]:
        raise ValueError("AAG caller source view differs from its seed")
    setattr(session.library, "_retained_reader_views", {key: _json_model(SourceView, row)
        for key, row in snap["retained_reader_views"].items()})
    _restore_records(session.library, list(snap["records"].values()))
    session.registry.restore_state(snap["registry_state"])
    for key, row in snap["candidates"].items():
        candidate = session.wiki.register(row["title"], page_id=row["page_id"], snippet=row["snippet"])
        if candidate.handle != key:
            raise ValueError("AAG discovered candidate handle changed")
        session.candidates[key] = candidate
    session._discovered_documents = dict(snap["discovered_documents"])
    session._discovered_wiki_candidates = dict(snap["discovered_wiki_candidates"])
    session._captured_candidate_handles = set(snap["captured_candidate_handles"])
    atomic_json(session.directory / "action-state.json", snap["action_state"])
    # Deadlines belong to this separately accounted experiment. Preserve used
    # source allowance while adopting the caller's recorded finite deadline.
    for key, relative in (("source_attempt_state", "acquisitions/state.json"),
                          ("http_attempt_state", "http-budget/state.json")):
        previous = snap.get(key)
        if previous is not None:
            previous = json.loads(json.dumps(previous))
            previous["policy"]["deadline"] = session.deadline
            atomic_json(session.directory / relative, previous)


def _import_correction_lineage(value: dict[str, Any], root: Any, *, package: Any, brief: Any) -> tuple[bool | int, str | None]:
    """Read the manifested attempt record, never a transport's bare used flag."""
    ref = value.get("correction_lineage")
    if ref is None:
        if package.schema_version == "descriptive_research_package.v4":
            raise ValueError("Place research import requires its manifested replacement-count lineage")
        return False, None  # Older research-return ancestry is checked by the stage.
    if not isinstance(ref, dict) or set(ref) != {"attempt_record_path", "attempt_record_sha256"}:
        raise ValueError("AAG correction lineage requires its exact attempt-record binding")
    record = root.read(ref["attempt_record_path"], manifested=True)[0]
    if (package.schema_version == "descriptive_research_package.v4"
            and record.get("schema_version") != "aag_correction_lineage.v2"):
        raise ValueError("Place research import requires its versioned replacement-count lineage")
    if record.get("schema_version") == "aag_correction_lineage.v2":
        _validate_place_lineage(record, ref=ref, root=root, package=package, brief=brief)
        owners = record["replacement_owners"]
        return record["replacements_used"], owners[-1] if owners else None
    if (digest(record) != ref["attempt_record_sha256"]
            or record.get("schema_version") != "aag_correction_lineage.v1"
            or record.get("package_sha256") != package.package_sha256
            or record.get("brief_sha256") != (brief.brief_sha256 if brief is not None else None)
            or type(record.get("used")) is not int or record["used"] not in {0, 1}
            or record.get("owner") not in ({"research", "writer"} if record["used"] else {None})):
        raise ValueError("AAG correction lineage differs from its manifested component attempt")
    return bool(record["used"]), record["owner"]


def _validate_place_lineage(record: dict[str, Any], *, ref: dict[str, Any], root: Any,
        package: Any, brief: Any) -> None:
    """Validate the current count and its immediate manifested predecessor."""
    count = record.get("replacements_used")
    owners = record.get("replacement_owners")
    owner = record.get("current_owner")
    if (digest(record) != ref["attempt_record_sha256"]
            or package.schema_version != "descriptive_research_package.v4"
            or record.get("package_sha256") != package.package_sha256
            or record.get("brief_sha256") != (brief.brief_sha256 if brief is not None else None)
            or type(count) is not int or not 0 <= count <= 2
            or not isinstance(owners, list) or len(owners) != count
            or any(item not in {"research", "writing"} for item in owners)
            or owner not in {None, "research", "writing"}):
        raise ValueError("AAG replacement count differs from its manifested component attempt")
    previous = record.get("previous_attempt")
    if previous is None:
        if count or owners or owner is not None:
            raise ValueError("AAG replacement count has no preceding attempt binding")
        return
    if (not isinstance(previous, dict) or set(previous) != {
            "producer_root", "attempt_record_path", "attempt_record_sha256"}):
        raise ValueError("AAG replacement predecessor binding is invalid")
    from pipeline.research.guide_correction_inputs import _Root

    parent_root = (root if Path(previous["producer_root"]).resolve() == root.physical_path.resolve()
        else _Root("aag-replacement-predecessor", Path(previous["producer_root"])))
    parent = parent_root.read(previous["attempt_record_path"], manifested=True)[0]
    increment = int(owner is not None)
    if (digest(parent) != previous["attempt_record_sha256"]
            or parent.get("schema_version") != "aag_correction_lineage.v2"
            or type(parent.get("replacements_used")) is not int
            or parent["replacements_used"] + increment != count
            or parent.get("replacement_owners") != (owners[:-1] if increment else owners)
            or increment and owners[-1] != owner):
        raise ValueError("AAG replacement count does not continue its preceding attempt")


def load_aag_package_transport(path: Path, *, allow_source_gap: bool = False) -> tuple[LoadedAagSeed, Any, Any]:
    """Authenticate a checked package plus its post-research source capabilities."""
    from pipeline.research.archive_read_context import archive_physical_path
    from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceView
    from pipeline.research.guide_aag_contracts import (
        decode_aag_brief,
        decode_aag_package,
        validate_aag_brief,
    )
    from pipeline.research.guide_aag_research import authenticate_aag_package
    from pipeline.research.guide_correction_inputs import _restore_records, _Root
    path = Path(path)
    value = json.loads(path.read_bytes())
    if value.get("schema_version") != "aag_checked_package_transport.v1":
        raise ValueError("Unsupported AAG checked package transport")
    root = _Root("aag-package-producer", Path(value["producer_root"]))
    relative = path.resolve().relative_to(root.physical_path.resolve()).as_posix()
    if root.read(relative, manifested=True)[0] != value:
        raise ValueError("AAG checked package is not a manifested producer artifact")
    seed = load_aag_seed(Path(value["seed_path"]))
    snapshot = root.read(value["source_snapshot_path"], manifested=True)[0]
    store = CaptureStore(archive_physical_path(Path(value["store_path"])))
    view = _json_model(SourceView, snapshot["view"])
    if store.get_view(view.digest) != view:
        raise ValueError("AAG checked package source snapshot changed")
    bindings = {key: _json_model(CaptureBinding, row) for key, row in snapshot["bindings"].items()}
    library = CaptureLibrary(store, view, bindings=bindings)
    if library.view_digest != snapshot["reader_view_digest"]:
        raise ValueError("AAG checked package reader changed")
    setattr(library, "_retained_reader_views", {key: _json_model(SourceView, row)
        for key, row in snapshot["retained_reader_views"].items()})
    _restore_records(library, list(snapshot["records"].values()))
    package = decode_aag_package(value["package"])
    brief = decode_aag_brief(value["brief"]) if value.get("brief") is not None else None
    research_root = _Root("aag-research-producer", Path(value.get("research_producer_root", value["producer_root"])))
    authenticate_aag_package(package, library=library, root=research_root)
    if brief is None:
        if not allow_source_gap:
            raise ValueError("AAG package has no checked writer brief; use explicit research reconsideration")
    else:
        validate_aag_brief(brief, package=package, library=library)
    if package.seed_sha256 != seed.seed_sha256:
        raise ValueError("AAG package and original source seed differ")
    used, owner = _import_correction_lineage(value, root, package=package, brief=brief)
    setattr(library, "_aag_import_correction_used", used)
    setattr(library, "_aag_import_correction_owner", owner)
    if package.schema_version == "descriptive_research_package.v4":
        ref = value["correction_lineage"]
        lineage = root.read(ref["attempt_record_path"], manifested=True)[0]
        setattr(library, "_aag_import_replacements_used", int(used))
        setattr(library, "_aag_import_replacement_owners", list(lineage["replacement_owners"]))
        setattr(library, "_aag_import_lineage_binding", {"producer_root": str(root.identity_path), **ref})
    # The base seed remains byte-identical and retains its canonical identity.
    # Post-research capabilities are separate operational state, not new prompt
    # context or authority to alter the accepted frame.
    setattr(library, "_aag_package_snapshot", snapshot)
    selected = LoadedAagSeed(seed.path, seed.value, seed.basis, library, research_root)
    return selected, package, brief


def load_aag_pinned_inputs(path: Path, *, reconsider_research: bool = False) -> AagPinnedInputs:
    return AagPinnedInputs(*load_aag_package_transport(path, allow_source_gap=reconsider_research))


def admit_full_aag_pin(run: Any, basis: Any, pinned: AagPinnedInputs, *, reconsider_research: bool = False) -> None:
    """Import only compatible research proof; retain all existing full-run work."""
    from pipeline.common.page_catalog import build_page_catalog
    from pipeline.research.capture_library import CaptureBinding
    from pipeline.research.captures import SourceView
    from pipeline.research.guide_aag_contracts import validate_aag_brief
    from pipeline.research.guide_aag_research import authenticate_aag_package
    from pipeline.research.guide_correction_inputs import _restore_records
    from pipeline.research.guide_descriptive import _frame
    from pipeline.research.inputs import _copy_view

    seed = pinned.seed
    if _frame(basis) != _frame(seed.basis):
        raise ValueError("Pinned AAG is not comparable: full caller has a different source frame")
    expected_catalog = build_page_catalog(seed.value["content"]["source_manifest"])
    def identity(catalog: Any) -> list[tuple[Any, Any, Any]]:
        return [(page.entity_id, page.entity_type, page.parent_zone_id) for page in catalog.pages]
    if identity(run.catalog) != identity(expected_catalog):
        raise ValueError("Pinned AAG is not comparable: requested catalog differs")
    recorded = seed.value["content"]["client"]
    recorded_config = seed.value["content"]["configuration"]
    profile = {"model": run.client.model, "reasoning_effort": run.client.reasoning_effort,
        "service_tier": run.client.service_tier, "max_input_tokens": run.client.max_input_tokens,
        "max_output_tokens": min(run.client.max_output_tokens, run.config.max_output_tokens)}
    expected_profile = {**recorded, "max_output_tokens": min(recorded["max_output_tokens"], recorded_config["max_output_tokens"])}
    if any(profile[key] != expected_profile.get(key) for key in profile):
        raise ValueError("Pinned AAG is not comparable: effective model/request settings differ")
    page = basis.metadata.id
    remaining = seed.value["content"]["remaining_role_limits"]
    roles = [("writer", "guide-aag-caption", 2, 2),
        ("review", "aag-review-source", recorded_config["review_check_turns"], run.config.review_check_turns)]
    if reconsider_research:
        roles.extend((("research", "guide-aag-research-reconsider-1", recorded_config["targeted_research_turns"], run.config.targeted_research_turns),
            ("boundary", "guide-aag-research-reconsider-1-check", recorded_config["boundary_check_turns"], run.config.boundary_check_turns)))
    for role, name, expected_wanted, actual_wanted in roles:
        expected = min(expected_wanted, remaining.get(f"{page}-{role}", 0))
        actual = min(actual_wanted, run.remaining_before_phase(f"{page}-{role}", f"{page}-{name}"))
        if expected <= 0 or actual != expected:
            raise ValueError("Pinned AAG is not comparable: effective role allowance differs")
    base = _json_model(SourceView, seed.value["content"]["sources"]["view"])
    target = seed.library.source_view
    if run.sources.view not in (base, target):
        raise ValueError("Pinned AAG is not comparable: full caller source view has changed")
    current_bindings = run.library.manifest()["bindings"]
    target_bindings = seed.library.manifest()["bindings"]
    if any(target_bindings.get(key) != row for key, row in current_bindings.items()):
        raise ValueError("Pinned AAG is not comparable: project source bindings differ")
    authenticate_aag_package(pinned.package, root=seed.root, library=seed.library)
    if pinned.brief is not None:
        validate_aag_brief(pinned.brief, package=pinned.package, library=seed.library)
    elif not reconsider_research:
        raise ValueError("Pinned AAG has no checked writer brief; explicit research reconsideration is required")
    _copy_view(seed.library.store, run.sources.store, target)
    run.sources.bindings.update({key: _json_model(CaptureBinding, row)
        for key, row in target_bindings.items()})
    run.sources._extend(target)
    views = dict(getattr(run.library, "_retained_reader_views", {}))
    views.update(getattr(seed.library, "_retained_reader_views", {}))
    setattr(run.library, "_retained_reader_views", views)
    _restore_records(run.library, [run.sources._json_record(row) for row in seed.library._records.values()])
    run.aag_import_correction_used = bool(getattr(seed.library, "_aag_import_correction_used", False))
    run.aag_import_correction_owner = getattr(seed.library, "_aag_import_correction_owner", None)
    run.aag_import_replacements_used = getattr(seed.library, "_aag_import_replacements_used", 0)
    run.aag_import_replacement_owners = list(getattr(seed.library, "_aag_import_replacement_owners", ()))
    run.aag_import_lineage_binding = getattr(seed.library, "_aag_import_lineage_binding", None)
