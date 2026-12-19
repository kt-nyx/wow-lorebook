"""Read-only export of a real historical source-ready boundary for AAG tests.

The original run is never edited. A separate seed records its exact native
research producers and the source actions already completed at that boundary.
This is saved-research testing, not a new discovery run or guide approval.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from pipeline.research.guide_aag_inputs import (
    LoadedAagSeed,
    _authenticate_basis,
    _basis_value,
    _parse_basis,
    source_snapshot,
)
from pipeline.research.runtime import atomic_json, canonical_bytes, digest

HISTORICAL_SEED_SCHEMA = "aag_historical_source_seed.v1"


def export_archived_aag_seed(parent_root: Path, page_id: str, directory: Path) -> LoadedAagSeed:
    """Reconstruct only the source state before entries at the saved basis hook."""
    from pipeline.common.page_catalog import load_page_catalog
    from pipeline.research.capture_library import CaptureBinding
    from pipeline.research.captures import CaptureStore
    from pipeline.research.guide_correction_inputs import (
        _completed_phase,
        _journal,
        _restore_records,
        _Root,
    )
    from pipeline.research.guide_delivery import packet_original_records, phase_original_records
    from pipeline.research.guide_models import GuideBoundaryCheckPayload, GuideResearchPayload
    from pipeline.research.guide_owner_inputs import verify_native_producer
    from pipeline.research.guide_research import (
        GuideBasis,
        _basis_blockers,
        _validate_reconciliation,
        finalize_inventory,
        select_guide_sources,
    )
    from pipeline.research.guide_workflow import guide_page_metadata
    from pipeline.research.inputs import _copy_view
    from pipeline.research.packets import referenced_evidence
    from pipeline.research.stage import ResearchConfiguration, _run_limits
    from pipeline.research.tools import SourceSession

    directory, parent_root = Path(directory), Path(parent_root)
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError("Historical AAG seed export needs a new directory")
    if directory.resolve().is_relative_to(parent_root.resolve()):
        raise ValueError("Historical AAG export cannot modify its source run")
    directory.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((parent_root / "run-manifest.json").read_bytes())
    parent = _Root(manifest["frozen"]["run_id"], parent_root)
    prefix = f"editorial/{page_id}/"
    summary, summary_ref = parent.read(prefix + "guide-basis-summary.json", manifested=True)
    paths = summary["phase_paths"]
    basis_phases = [_completed_phase(parent, path) for path in paths]
    for phase in basis_phases:
        verify_native_producer(parent, phase)
    reconciled = next(p for p in basis_phases if p.path.endswith("guide-reconciled-research.json"))
    research = GuideResearchPayload.model_validate(reconciled.artifact["payload"])
    boundary = GuideBoundaryCheckPayload.model_validate(summary["boundary"])
    _validate_reconciliation(research,
        GuideResearchPayload.model_validate(reconciled.packet["provisional_research"]), boundary,
        offered_evidence_ids=reconciled.delivered)
    if research.brief.model_dump(mode="json") != summary["brief"]:
        raise ValueError("Archived source brief differs from its native producer")
    store = CaptureStore(parent.physical_path / "sources/objects")
    policy = parent.read("sources/policy.json")[0]
    actions = [action for phase in basis_phases for action in phase.artifact.get("source_reads", [])]
    final_view = store.get_view(parent.read("sources/results/" + actions[-1]["operation_id"] + ".json")[0]["after_view"]
        if actions else policy["base_view"])
    destination = CaptureStore(directory / "sources/objects")
    _copy_view(store, destination, final_view)
    base = store.get_view(policy["base_view"])
    destination.put_view(base)
    session = SourceSession(directory / "sources", base_view=base,
        bindings={k: CaptureBinding.model_validate(v) for k, v in policy["bindings"].items()},
        live=policy["live"], acquisition_mode=policy["acquisition_mode"],
        read_cap=policy["read_cap"], max_actions=policy["max_actions"],
        max_source_attempts=policy["max_source_attempts"], guide_v2=True)
    phases = []
    cutoff = reconciled.artifact["header"]["created_at"]
    for relative in parent.files:
        if not relative.startswith("editorial/") or not relative.endswith(".json"):
            continue
        value = parent.read(relative, manifested=True)[0]
        header = value.get("header", {}) if isinstance(value, dict) else {}
        if (not header or "payload" not in value or "history" not in value
                or header.get("created_at", "~") > cutoff):
            continue
        # Repaired research incorporates the actual failed tail and authenticates
        # it through the existing native-origin recipe; do not replay it twice.
        phases.append((header["created_at"], relative))
    journal_refs, applied = [], set()
    try:
        for _, relative in sorted(phases):
            phase = _completed_phase(parent, relative)
            verify_native_producer(parent, phase)
            _restore_records(session.library, list(packet_original_records(phase.packet).values()))
            for action in phase.artifact.get("source_reads", []):
                operation = action["operation_id"]
                if operation in applied:
                    continue
                receipt, _, provenance = _journal(parent, phase, action)
                if receipt["before_view"] != session.view.digest or receipt["before_registry"] != digest(session.registry.export_state()):
                    raise ValueError("Archived source actions do not form the exact source-ready prefix")
                after = store.get_view(receipt["after_view"])
                if not set(after.capture_digests).issubset(final_view.capture_digests):
                    raise ValueError("Archived source action extends beyond the selected boundary")
                destination.put_view(after)
                session._extend(after)
                session._restore_receipt(receipt)
                session._remember_discovery(action["name"], receipt["result"], action["arguments"])
                applied.add(operation)
                journal_refs.append(provenance)
            _restore_records(session.library, list(phase_original_records(phase).values()))
        if session.view != final_view:
            raise ValueError("Archived source-ready source view did not reproduce")
        offered = frozenset(eid for p in basis_phases for eid in p.delivered)
        documents = frozenset(session.library.record(eid)["document_id"] for eid in offered)
        inventory = finalize_inventory(research, library=session.library, subject_page_id=page_id,
            depiction_key=reconciled.packet["depiction_key"], offered_evidence_ids=offered,
            offered_documents=documents, applicable_representation_refs=reconciled.packet["representation_refs"])
        blockers = _basis_blockers(research, boundary, reconciled=True, offered_evidence_ids=offered)
        if inventory.model_dump(mode="json") != summary["inventory"] or blockers != summary["blockers"] or blockers:
            raise ValueError("Archived source-ready inventory/readiness did not reproduce")
        basis = GuideBasis(guide_page_metadata(session.library, page_id), research.brief, boundary,
            inventory, research, offered, documents, select_guide_sources(session.library,
                offered_evidence_ids=offered, required_evidence_ids=referenced_evidence(research, boundary)),
            tuple(paths), tuple(blockers), True)
        run = SimpleNamespace(sources=session, library=session.library)
        snap = source_snapshot(run)
        snap["action_state"] = {"attempts": len(applied)}
        # Source HTTP usage cannot be inferred from the final mutable counter.
        # Preserve the native prefix actions; the new experiment has its own
        # separately reported finite acquisition budget, not a resumed run.
        frozen_config = manifest["frozen"]["configuration"]
        config = ResearchConfiguration(**frozen_config)
        limits = _run_limits(load_page_catalog(parent.physical_path / "source_manifest.json"), config, (page_id,))
        content = {"page_id": page_id, "basis": _basis_value(basis),
            "accepted_originals": _authenticate_basis(parent, basis), "sources": snap,
            "source_manifest": parent.read("source_manifest.json", manifested=True)[0],
            "configuration": frozen_config, "client": manifest["frozen"]["client"],
            "remaining_role_limits": limits,
            "allowance_basis": "New bounded section experiment with shared configured limits; not continuation of old run budgets",
            "phase_bindings": {
                p: parent.read(p, manifested=True)[1].model_dump(mode="json") for p in paths}}
        value = {"schema_version": HISTORICAL_SEED_SCHEMA,
            "classification": "saved source-ready research diagnostic; new AAG research, no guide promotion",
            "producer_root": str(parent.identity_path), "producer_root_id": parent.root_id,
            "producer_manifest": parent.manifest_binding.model_dump(mode="json"),
            "summary": summary_ref.model_dump(mode="json"), "source_actions": journal_refs,
            "store_path": str(destination.root.resolve()), "content_sha256": digest(content), "content": content}
        path = directory / "aag-source-seed.json"
        atomic_json(path, value)
        return load_archived_aag_seed(path)
    finally:
        session.close()


def load_archived_aag_seed(path: Path) -> LoadedAagSeed:
    """Authenticate saved source producers without requiring a guide/body."""
    from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceView
    from pipeline.research.guide_correction_inputs import _restore_records, _Root

    path = Path(path)
    value = json.loads(path.read_bytes())
    if value.get("schema_version") != HISTORICAL_SEED_SCHEMA or digest(value["content"]) != value["content_sha256"]:
        raise ValueError("Historical AAG seed changed")
    parent = _Root(value["producer_root_id"], Path(value["producer_root"]))
    if parent.manifest_binding.model_dump(mode="json") != value["producer_manifest"]:
        raise ValueError("Historical AAG producer manifest changed")
    basis = _parse_basis(value["content"]["basis"])
    if _authenticate_basis(parent, basis) != value["content"]["accepted_originals"]:
        raise ValueError("Historical AAG originals differ from their actual native delivery")
    for relative, reference in value["content"]["phase_bindings"].items():
        if parent.read(relative, manifested=True)[1].model_dump(mode="json") != reference:
            raise ValueError("Historical AAG source phase binding changed")
    snap = value["content"]["sources"]
    store = CaptureStore(Path(value["store_path"]))
    view = SourceView.model_validate_json(canonical_bytes(snap["view"]))
    if store.get_view(view.digest) != view:
        raise ValueError("Historical AAG source view changed")
    library = CaptureLibrary(store, view, bindings={k: CaptureBinding.model_validate(v) for k, v in snap["bindings"].items()})
    if library.view_digest != snap["reader_view_digest"]:
        raise ValueError("Historical AAG reader changed")
    library._retained_reader_views = {k: SourceView.model_validate_json(canonical_bytes(v))
        for k, v in snap["retained_reader_views"].items()}
    _restore_records(library, list(snap["records"].values()))
    return LoadedAagSeed(path, value, basis, library, parent)
