"""Authenticate accepted entry research; never revive a rejected owner decision.

The seal authorizes reuse of exact research and original-source predecessors.
A successor starts at its unfinished owner and passes ordinary downstream checks.
"""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from pipeline.evaluation.store import create_only
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary, reader_view_digest
from pipeline.research.captures import CaptureStore
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionSourceBindings,
)
from pipeline.research.guide_correction_inputs import (
    ParentInputProblem,
    _basis_source_limits,
    _completed_phase,
    _ConfinedCaptureStore,
    _journal,
    _Phase,
    _restore_records,
    _Root,
    _rows,
    _verify_ordered_source_history,
)
from pipeline.research.guide_delivery import (
    history_original_records,
    merge_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_entries import EntrySourcePayload
from pipeline.research.guide_inventory import finalize_inventory
from pipeline.research.guide_models import (
    GuideBoundaryCheckPayload,
    GuideResearchPayload,
    validate_question_continuity,
)
from pipeline.research.guide_owner_inputs import authoring_basis_frame, verify_native_producer
from pipeline.research.guide_provider_reuse import RetainedProviderIndex, RetainedSourceAction
from pipeline.research.guide_research import (
    GuideBasis,
    _basis_blockers,
    _validate_reconciliation,
    select_guide_sources,
    validate_guide_boundary_scope,
)
from pipeline.research.guide_workflow import guide_page_metadata
from pipeline.research.inputs import CaptureResearchInput, RequestedCapturePage, _copy_view
from pipeline.research.packets import referenced_evidence
from pipeline.research.registry import EntityRegistry
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _offered

_SEAL = object()


@dataclass(frozen=True)
class VerifiedGuideEntryPrefixInputs:
    parent_root: Path
    parent_run_id: str
    parent_manifest: GuideArtifactBinding
    page_id: str
    depiction_key: str
    representation_refs: tuple[str, ...]
    basis: GuideBasis
    entry_source_result: EntrySourcePayload
    entry_source_phase: Any
    offered_evidence_ids: frozenset[str]
    source_seed_path: Path
    library: Any
    registry_state: dict[str, Any]
    provider_index: Any
    provider_archives: tuple[Any, ...]
    source_bindings: GuideCorrectionSourceBindings
    campaign_id: str
    parent_phase_paths: tuple[str, ...]
    source_records: dict[str, dict[str, Any]]
    basis_original_ids: frozenset[str]
    entry_original_ids: frozenset[str]
    native_phases: tuple[GuideArtifactBinding, ...]
    failed_source_prefix: Any
    source_segment: Any
    initial_source_view: GuideArtifactBinding
    artifact_roots: dict[str, Path]
    snapshot_sha256: str
    _capability: object = field(repr=False)
    retry_predecessor_manifest: Any = None
    retry_failed_source_prefix: Any = None
    retry_source_segment: Any = None
    retry_deadline: float | None = None
    retry_source_leads: tuple[dict[str, Any], ...] = ()
    retry_claim: dict[str, Any] | None = None
    retry_ancestor_segments: tuple[Any, ...] = ()
    retry_ancestor_prefixes: tuple[Any, ...] = ()
    next_owner: Literal["roster", "cast", "story_followup", "story_initial", "roster_initial"] = "roster"
    accepted_predecessor_phases: tuple[Any, ...] = ()
    identity_requalification: dict[str, Any] | None = None
    child_guides: tuple[Any, ...] = ()
    initial_story_quests: tuple[Any, ...] = ()
    initial_story_projection: GuideArtifactBinding | None = None
    accepted_source_prefix: Any = None

    @property
    def source_segments(self) -> tuple[Any, ...]:
        return (self.source_segment, *self.retry_ancestor_segments) + ((self.retry_source_segment,) if self.retry_source_segment else ())

    @property
    def failed_source_prefixes(self) -> tuple[Any, ...]:
        return ((self.failed_source_prefix,) if self.failed_source_prefix is not None else ()) + self.retry_ancestor_prefixes + (
            (self.retry_failed_source_prefix,) if self.retry_failed_source_prefix else ())

    def _snapshot(self) -> dict[str, Any]:
        snapshot = {"parent_manifest": self.parent_manifest.model_dump(mode="json"),
            "parent_root": str(self.parent_root), "parent_run_id": self.parent_run_id,
            "page_id": self.page_id, "depiction_key": self.depiction_key,
            "representation_refs": self.representation_refs, "basis": authoring_basis_frame(self.basis),
            "entry_source_result": self.entry_source_result.model_dump(mode="json"),
            "entry_source_phase": {"path": self.entry_source_phase.path,
                "artifact": self.entry_source_phase.artifact, "packet": self.entry_source_phase.packet,
                "delivered": sorted(self.entry_source_phase.delivered)},
            "offered_evidence_ids": sorted(self.offered_evidence_ids),
            "source_seed_path": str(self.source_seed_path), "registry": self.registry_state,
            "source_bindings": self.source_bindings.model_dump(mode="json"),
            "campaign_id": self.campaign_id, "parent_phase_paths": self.parent_phase_paths,
            "source_records": self.source_records,
            "available_records_sha256": digest([{**row, **({"pointer": row["pointer"].model_dump(mode="json")}
                if hasattr(row.get("pointer"), "model_dump") else {})}
                for _, row in sorted(self.library._records.items())]),
            "provider_archives": [row.model_dump(mode="json") for row in self.provider_archives],
            "basis_original_ids": sorted(self.basis_original_ids),
            "entry_original_ids": sorted(self.entry_original_ids),
            "native_phases": [ref.model_dump(mode="json") for ref in self.native_phases],
            "failed_source_prefix": self.failed_source_prefix.model_dump(mode="json") if self.failed_source_prefix else None,
            "source_segment": self.source_segment.model_dump(mode="json"),
            "initial_source_view": self.initial_source_view.model_dump(mode="json"),
            "artifact_roots": {k: str(v) for k, v in self.artifact_roots.items()}}
        # Preserve the original v1 snapshot byte contract. Retry-only authority
        # is included only for the explicitly versioned successor boundary.
        if self.retry_predecessor_manifest is not None:
            snapshot["retry"] = {"predecessor_manifest": self.retry_predecessor_manifest.model_dump(mode="json"),
                "failed_source_prefix": self.retry_failed_source_prefix.model_dump(mode="json"),
                "source_segment": self.retry_source_segment.model_dump(mode="json"),
                "deadline": self.retry_deadline, "source_leads": self.retry_source_leads, "claim": self.retry_claim,
                "ancestor_segments": [row.model_dump(mode="json") for row in self.retry_ancestor_segments],
                "ancestor_prefixes": [row.model_dump(mode="json") for row in self.retry_ancestor_prefixes]}
        if self.next_owner != "roster":
            snapshot["accepted_entry_boundary"] = {"schema_version":
                "accepted_entry_boundary.v4" if self.next_owner in {"story_initial", "roster_initial"} else "accepted_entry_boundary.v3",
                "next_owner": self.next_owner, "predecessors": [
                    {"path": phase.path, "artifact": phase.artifact, "packet": phase.packet,
                     "delivered": sorted(phase.delivered)} for phase in self.accepted_predecessor_phases]}
            snapshot["accepted_entry_boundary"]["identity_requalification"] = self.identity_requalification
            snapshot["accepted_entry_boundary"]["child_guides"] = [asdict(child) for child in self.child_guides]
            snapshot["accepted_entry_boundary"]["initial_story_quests"] = [q.model_dump(mode="json") for q in self.initial_story_quests]
            if self.next_owner in {"story_initial", "roster_initial"}:
                snapshot.pop("failed_source_prefix")
                snapshot["accepted_entry_boundary"]["accepted_source_prefix"] = (
                    self.accepted_source_prefix.model_dump(mode="json") if self.accepted_source_prefix else None)
                snapshot["accepted_entry_boundary"]["initial_story_projection"] = (
                    self.initial_story_projection.model_dump(mode="json") if self.initial_story_projection else None)
        return snapshot

    def validate(self) -> None:
        if self._capability is not _SEAL or digest(self._snapshot()) != self.snapshot_sha256:
            raise ParentInputProblem("entry_prefix_changed_after_qualification")
        if (self.library.view_digest != self.source_bindings.reader_view_sha256
                or self.library.source_view_ref != self.source_bindings.capture_view_sha256):
            raise ParentInputProblem("entry_prefix_source_reader_changed")
        validate_original_records(self.library, self.source_records)


def _failed_source_phase(root: _Root, path: str, *, page_id: str, depiction: str,
                         terminal: str = "submit_roster_floor") -> _Phase:
    from pipeline.evaluation.importers import _request_delivery
    from pipeline.research.guide_delivery import original_delivery_receipt
    raw, _ = root.read(path, manifested=True)
    packet = raw["phase_packet"]
    if (raw.get("frozen_digest") != root.manifest["frozen_digest"]
            or raw.get("input_digest") != digest({"packet": packet, "prior_history": None,
                "authorized_registry_corrections": None})
            or packet.get("subject", {}).get("id") != page_id
            or packet.get("depiction_key") != depiction
            or raw.get("terminal") != terminal):
        raise ParentInputProblem("entry_prefix_failed_stage_context_mismatch")
    operation = raw["last_terminal"]["operation_id"]
    status, history = _request_delivery(root,
        {"header": {"model_operation_id": operation}, "history": raw["history"]})
    if status != "verified_request_prefix":
        raise ParentInputProblem("entry_prefix_failed_stage_native_unverified")
    records = history_original_records(history)
    if raw.get("original_delivery") != original_delivery_receipt(history_original_records(raw["history"])):
        raise ParentInputProblem("entry_prefix_failed_original_delivery_mismatch")
    return _Phase(root, path, raw, packet, frozenset(records), tuple(history))


def _prefix_source_state(root: Any, operations: list[str], *, initial_view: str,
                         source_store: CaptureStore) -> tuple[str, dict[str, Any]]:
    """Replay acquisition AND registry-only effects in verified native order."""
    final_view = (root.read("sources/results/" + operations[-1] + ".json")[0]["after_view"]
        if operations else initial_view)
    registry = _verify_ordered_source_history(root, prefix="sources/results/", operations=operations,
        start_view=initial_view, final_view=final_view,
        registry=EntityRegistry().export_state(), source_store=source_store)
    if registry is None:
        raise ParentInputProblem("entry_prefix_source_registry_unavailable")
    return final_view, registry


def inventory_identity_transition(historical: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Admit only changed host identity resolution, never changed lore decisions."""
    old, new = deepcopy(historical), deepcopy(current)
    before, after = old.pop("candidates"), new.pop("candidates")
    if len(before) != len(after):
        raise ParentInputProblem("entry_prefix_identity_transition_changed_membership")
    remapping = {}
    transitions = []
    for prior, latest in zip(before, after, strict=True):
        old_id, new_id = prior["id"], latest["id"]
        if old_id in remapping or new_id in remapping.values():
            raise ParentInputProblem("entry_prefix_identity_transition_merged_candidates")
        remapping[old_id] = new_id
        if {key: value for key, value in prior.items() if key not in {"id", "identity_key", "observed_wiki_url"}} != {
                key: value for key, value in latest.items() if key not in {"id", "identity_key", "observed_wiki_url"}}:
            raise ParentInputProblem("entry_prefix_identity_transition_changed_semantics")
        if prior != latest:
            transitions.append({"prior_id": old_id, "current_id": new_id})
    for row in old.get("coverage", []):
        row["candidate_ids"] = [remapping.get(key, key) for key in row["candidate_ids"]]
    if old != new:
        raise ParentInputProblem("entry_prefix_identity_transition_changed_coverage")
    return {"schema_version": "accepted_prefix_identity_requalification.v1",
        "historical_inventory": historical, "current_inventory": current,
        "candidate_id_transitions": transitions, "qualification": "current finalize_inventory passed; exact original proposals, proof and semantic coverage preserved"}


def _validate_story_supplement_projection(packet: dict[str, Any], *, decisions: Any,
                                          quests: Any, inventory: Any) -> None:
    """Authenticate full continuity plus the exact historical focused input.

    The acquisition packet historically called its affected-story subset
    provisional_story_decisions. That subset is not a replacement partition.
    """
    from pipeline.research.guide_entries import story_source_followup_context

    full = decisions.model_dump(mode="json")
    if packet.get("frozen_story_decisions_sha256") != digest(full):
        raise ParentInputProblem("entry_prefix_supplement_has_another_initial_partition")
    if "provisional_story_decisions" not in packet:
        return
    focused, focused_quests = story_source_followup_context(decisions=decisions, quests=quests, inventory=inventory)
    delivered = packet["provisional_story_decisions"]
    if delivered == full:
        expected_quests = quests
    elif delivered == focused:
        expected_quests = focused_quests
    else:
        raise ParentInputProblem("entry_prefix_supplement_has_another_initial_partition")
    if packet.get("quest_observations") != [quest.model_dump(mode="json") for quest in expected_quests]:
        raise ParentInputProblem("entry_prefix_supplement_has_another_quest_projection")


def _validate_initial_story_source_checkpoint(root: Any, failed: Any, *, library: Any,
        provider_index: Any, basis: GuideBasis, source_result: EntrySourcePayload,
        accepted_records: dict[str, dict[str, Any]], representation_refs: tuple[str, ...]) -> tuple[tuple[Any, ...], GuideArtifactBinding]:
    """Reproduce first-story source inputs without accepting its rejected answer."""
    from pipeline.research.guide_quest_fields import validate_quest_field_projection
    from pipeline.research.guide_stories import observe_quests

    packet = failed.packet
    if (packet.get("independent_boundary") != basis.boundary.model_dump(mode="json")
            or packet.get("representation_refs") != list(representation_refs)
            or packet.get("context_source_questions", []) != [q.model_dump(mode="json") for q in source_result.questions]
            or packet.get("prior_source_questions", [])
            or "provisional_story_decisions" in packet or "frozen_story_decisions_sha256" in packet):
        raise ParentInputProblem("entry_prefix_initial_story_context_changed")
    declaration = packet.get("quest_field_projection", {})
    if not declaration.get("artifact_path"):
        raise ParentInputProblem("entry_prefix_initial_story_projection_missing")
    projection, binding = root.read(declaration["artifact_path"], manifested=True)
    if (digest(projection) != declaration.get("artifact_digest")
            or projection.get("diagnostics") != declaration.get("diagnostics")
            or projection.get("source_view_digest") != failed.artifact.get("source_view_digest")
            or set(projection.get("offered_evidence_ids", [])) - accepted_records.keys()):
        raise ParentInputProblem("entry_prefix_initial_story_projection_changed")
    # Another page can append captures after this failed owner. Recheck the
    # recorded projection against its exact historical reader, not that later view.
    view = library._retained_reader_views.get(projection["source_view_digest"])
    if view is None:
        raise ParentInputProblem("entry_prefix_initial_story_reader_missing")
    bindings = library.manifest()["bindings"]
    reader = CaptureLibrary(library.store, view,
        bindings={key: CaptureBinding.model_validate(bindings[key]) for key in view.capture_digests})
    originals = {eid: row for eid, row in accepted_records.items() if row["document_id"] in reader.documents}
    _restore_records(reader, originals.values())
    validate_original_records(reader, originals)
    validate_quest_field_projection(projection, library=reader, subject_id=basis.metadata.id)
    available = originals.keys() | set(projection["additional_evidence_ids"])
    if set(failed.delivered) - available:
        raise ParentInputProblem("entry_prefix_initial_story_unreceived_originals")
    variants = provider_index.quest_offer_variants(failed.delivered, reader)
    quests = tuple(observe_quests(reader, failed.delivered, offer_variants=variants))
    if [q.model_dump(mode="json") for q in quests] != packet.get("quest_observations"):
        raise ParentInputProblem("entry_prefix_initial_story_quest_universe_changed")
    return quests, binding


def load_entry_prefix(parent_root: Path, page_id: str, *, seed_root: Path,
                      predecessor_root: Path | None = None,
                      accepted_boundary: Literal["cast", "story_followup", "story_initial", "roster_initial"] | None = None) -> VerifiedGuideEntryPrefixInputs:
    """Re-run ordinary prefix checks using authenticated native/source receipts.

    The legacy boundary starts before an instance roster. Explicit V3 boundaries
    retain an accepted roster before cast work, or an accepted zone partition and
    source supplement before story follow-up. The explicit V4 story_initial
    boundary retains accepted sources, never a failed initial partition.
    Final entries and writing stay fresh.
    """
    from pipeline.evaluation.source_headers import _headers
    from pipeline.research.archive_read_context import (
        archive_identity_path,
        require_archive_read_page,
        require_archive_read_scratch,
    )
    from pipeline.research.guide_owner_inputs import OwnerSourcePrefix, OwnerSourceSegment

    require_archive_read_page(page_id)
    require_archive_read_scratch(seed_root)
    parent_root, seed_root = archive_identity_path(parent_root), archive_identity_path(seed_root)
    if parent_root.is_relative_to(seed_root) or seed_root.is_relative_to(parent_root):
        raise ParentInputProblem("entry_prefix_seed_overlaps_parent")
    root = _Root("entry-prefix-parent", parent_root)
    frozen = root.manifest.get("frozen", {})
    if root.manifest.get("schema_version") != "research_run.v1" or frozen.get("guide_correction_lineage"):
        raise ParentInputProblem("entry_prefix_requires_ordinary_parent")
    report = root.read("guide-report.json")[0]
    if (report.get("route") != "research-guide-preview"
            or report.get("run_id") != frozen["run_id"] or page_id not in report.get("pages", {})):
        raise ParentInputProblem("entry_prefix_parent_report_mismatch")
    relative = f"editorial/{page_id}/"
    first_owner = accepted_boundary in {"story_initial", "roster_initial"}
    if accepted_boundary not in {None, "cast", "story_followup", "story_initial", "roster_initial"}:
        raise ParentInputProblem("entry_prefix_unknown_accepted_boundary")
    if accepted_boundary is not None and predecessor_root is not None:
        raise ParentInputProblem("entry_prefix_accepted_boundary_cannot_use_legacy_roster_retry")
    forbidden = ("guide-cast-research.json", "guide-entries.json", "guide-selection.json", "guide-plan-0.json")
    if accepted_boundary is None or accepted_boundary == "roster_initial":
        forbidden += ("guide-roster-floor.json",)
    if accepted_boundary == "story_followup":
        forbidden += ("guide-major-stories-followup.json",)
    if accepted_boundary == "story_initial":
        forbidden += ("guide-major-stories.json", "guide-story-sources.json", "guide-major-stories-followup.json")
    if any(relative + name in root.files for name in forbidden) or report["pages"][page_id].get("page"):
        raise ParentInputProblem("entry_prefix_has_later_accepted_work")
    summary = root.read(relative + "guide-basis-summary.json", manifested=True)[0]
    if summary.get("ready") is not True or summary.get("blockers"):
        raise ParentInputProblem("entry_prefix_basis_not_ready")
    basis_phases = [_completed_phase(root, path) for path in summary["phase_paths"]]
    for phase in basis_phases:
        verify_native_producer(root, phase)
        if phase.packet.get("subject", {}).get("id") != page_id:
            raise ParentInputProblem("entry_prefix_basis_subject_mismatch")
    reconciled = next(p for p in basis_phases if p.path == relative + "guide-reconciled-research.json")
    research = GuideResearchPayload.model_validate(reconciled.artifact["payload"])
    boundary = GuideBoundaryCheckPayload.model_validate(summary["boundary"])
    depiction = reconciled.packet["depiction_key"]
    refs = tuple(reconciled.packet["representation_refs"])
    if any(p.packet.get("depiction_key") != depiction or p.packet.get("representation_refs") != list(refs)
           for p in basis_phases):
        raise ParentInputProblem("entry_prefix_basis_opening_mismatch")
    if (not refs or not depiction or research.brief.model_dump(mode="json") != summary["brief"]
            or boundary.model_dump(mode="json") != reconciled.packet["independent_boundary"]):
        raise ParentInputProblem("entry_prefix_basis_context_mismatch")
    source_phase = _completed_phase(root, relative + "guide-entry-sources.json")
    verify_native_producer(root, source_phase)
    if (source_phase.packet.get("subject", {}).get("id") != page_id
            or source_phase.packet.get("depiction_key") != depiction
            or source_phase.packet.get("checked_entry") != boundary.model_dump(mode="json")
            or source_phase.packet.get("representation_candidates") != [{"representation_ref": ref} for ref in refs]
            or (accepted_boundary not in {"story_followup", "story_initial"}
                and source_phase.packet.get("required_child_guides") != [])):
        raise ParentInputProblem("entry_prefix_entry_source_context_mismatch")
    source_result = EntrySourcePayload.model_validate(source_phase.artifact["payload"])
    accepted = []
    if accepted_boundary == "cast":
        floor = _completed_phase(root, relative + "guide-roster-floor.json")
        verify_native_producer(root, floor)
        if (floor.packet.get("subject", {}).get("id") != page_id
                or floor.packet.get("depiction_key") != depiction
                or floor.packet.get("prior_source_questions") != [q.model_dump(mode="json") for q in source_result.questions]):
            raise ParentInputProblem("entry_prefix_accepted_roster_context_mismatch")
        accepted.append(floor)
    if accepted_boundary == "story_followup":
        initial_story = _completed_phase(root, relative + "guide-major-stories.json")
        supplement = _completed_phase(root, relative + "guide-story-sources.json")
        for predecessor in (initial_story, supplement):
            verify_native_producer(root, predecessor)
            if (predecessor.packet.get("subject", {}).get("id") != page_id
                    or predecessor.packet.get("depiction_key") != depiction
                    or predecessor.packet.get("independent_boundary") != boundary.model_dump(mode="json")):
                raise ParentInputProblem("entry_prefix_story_predecessor_frame_mismatch")
        if supplement.packet.get("frozen_story_decisions_sha256") != digest(initial_story.artifact["payload"]):
            raise ParentInputProblem("entry_prefix_supplement_has_another_initial_partition")
        accepted.extend((initial_story, supplement))
    failed_name, failed_terminal = {
        None: ("guide-roster-floor-failed.json", "submit_roster_floor"),
        "cast": ("guide-cast-research-failed.json", "submit_cast_research"),
        "story_initial": ("guide-major-stories-failed.json", "submit_story_decisions"),
        "roster_initial": ("guide-roster-floor-failed.json", "submit_roster_floor"),
        "story_followup": ("guide-major-stories-followup-failed.json", "submit_story_decisions")}[accepted_boundary]
    accepted_roster_only = accepted_boundary == "cast" and relative + failed_name not in root.files
    failed = (None if first_owner or accepted_roster_only else _failed_source_phase(root, relative + failed_name,
        page_id=page_id, depiction=depiction, terminal=failed_terminal))
    # Completed foreign-page actions establish only the shared capture/registry
    # chain. They never grant this page original-source authority.
    phases = []
    owned = set(summary["phase_paths"]) | {source_phase.path, *(phase.path for phase in accepted)}
    if failed is not None:
        owned.add(failed.path)
    from pipeline.research.guide_owner_inputs import producer_created_at

    source_endpoint = producer_created_at(accepted[-1] if accepted_roster_only else source_phase)
    for path in root.files:
        if path.startswith("editorial/") and path.endswith(".json"):
            value = root.read(path, manifested=True)[0]
            if isinstance(value, dict) and {"header", "history", "payload"} <= value.keys():
                if path not in owned and not value.get("source_reads"):
                    continue  # Foreign writing/review without source actions cannot change this source chain.
                phase = _completed_phase(root, path)
                if not (first_owner or accepted_roster_only) or producer_created_at(phase) <= source_endpoint:
                    phases.append(phase)
    if failed is not None:
        phases.append(failed)
    initial, initial_ref = root.read("source-view.json", manifested=True)
    source_store = _ConfinedCaptureStore(root.path / "sources/objects")
    receipts, actions = {}, []
    rows = []
    for phase in phases:
        if phase.path in owned:
            rows.extend(_rows(phase.packet))
        offered = _offered(phase.packet)[0]
        for action in phase.artifact.get("source_reads", []):
            receipt, result, provenance = _journal(root, phase, action)
            receipts[action["operation_id"]] = receipt
            if phase.path in owned:
                rows.extend(receipt["issued_records"].values())
                rows.extend(_rows(result))
                actions.append(RetainedSourceAction(action["operation_id"], action["name"], action["arguments"],
                    result, frozenset(offered), provenance))
                offered |= _offered(result)[0]
    failed_received_at = (root.read("model-operations/" + failed.artifact["last_terminal"]["operation_id"]
        + "/codex-response-receipt.json")[0]["received_at"] if failed is not None else None)
    ordered = sorted(phases, key=lambda phase: failed_received_at if phase is failed else producer_created_at(phase))
    operations = list(dict.fromkeys(action["operation_id"] for phase in ordered
        for action in phase.artifact.get("source_reads", [])))
    current, registry = _prefix_source_state(root, operations,
        initial_view=initial["source_view_ref"], source_store=source_store)
    view = source_store.get_view(current)
    bindings = deepcopy(initial["bindings"])
    _headers(root, view, initial["documents"], bindings=bindings, captures={})
    destination = CaptureStore(seed_root / "objects")
    with ExitStack() as stack:
        stack.enter_context(source_store.verification_batch())
        stack.enter_context(destination.verification_batch())
        _copy_view(source_store, destination, view)
        library = CaptureLibrary(destination, view,
            bindings={key: CaptureBinding.model_validate(value) for key, value in bindings.items()})
        retained_views = {}
        for key in {initial["source_view_ref"], current, *(r["before_view"] for r in receipts.values()),
                    *(r["after_view"] for r in receipts.values())}:
            old = source_store.get_view(key)
            if not set(old.capture_digests).issubset(view.capture_digests):
                raise ParentInputProblem("entry_prefix_source_view_outside_chain")
            destination.put_view(old)
            reader = reader_view_digest(key, {capture: bindings[capture] for capture in old.capture_digests})
            retained_views[reader] = old
        library._retained_reader_views = retained_views
        library._retained_readers = {}
        _restore_records(library, rows)
    basis_records = merge_original_records(*(phase_original_records(p) for p in basis_phases))
    entry_records = merge_original_records(phase_original_records(source_phase),
        *(phase_original_records(phase) for phase in accepted))
    records = merge_original_records(basis_records, entry_records)
    validate_original_records(library, records)
    basis_ids = set(basis_records)
    _validate_reconciliation(research, GuideResearchPayload.model_validate(reconciled.packet["provisional_research"]),
        boundary, offered_evidence_ids=reconciled.delivered)
    # Re-run every actual independent boundary transition, not the researcher's
    # declaration that the final timeline passed.
    prior_boundary = None
    provisional = None
    for phase in basis_phases:
        if "boundary" in phase.path.rsplit("/", 1)[-1]:
            if provisional is None:
                raise ParentInputProblem("entry_prefix_boundary_without_research")
            value = GuideBoundaryCheckPayload.model_validate(phase.artifact["payload"])
            validate_guide_boundary_scope(provisional, value, prior_boundary=prior_boundary,
                offered_evidence_ids=phase.delivered, library=library)
            prior_boundary = value
        else:
            provisional = GuideResearchPayload.model_validate(phase.artifact["payload"])
    if prior_boundary != boundary:
        raise ParentInputProblem("entry_prefix_independent_boundary_mismatch")
    inventory = finalize_inventory(research, library=library, subject_page_id=page_id,
        depiction_key=depiction, offered_evidence_ids=basis_ids,
        offered_documents={library.record(eid)["document_id"] for eid in basis_ids},
        applicable_representation_refs=refs)
    identity_requalification = None
    if inventory.model_dump(mode="json") != summary["inventory"]:
        if accepted_boundary is not None:
            create_only(seed_root / "entry-prefix-inventory-comparison.json", canonical_bytes({
                "schema_version": "accepted_prefix_inventory_comparison.v1",
                "accepted": False, "source_research_unchanged": True,
                "historical_inventory": summary["inventory"],
                "current_requalification": inventory.model_dump(mode="json")}))
            identity_requalification = inventory_identity_transition(summary["inventory"], inventory.model_dump(mode="json"))
        else:
            raise ParentInputProblem("entry_prefix_inventory_does_not_reproduce")
    blockers = _basis_blockers(research, boundary, reconciled=True, offered_evidence_ids=basis_ids)
    if blockers:
        raise ParentInputProblem("entry_prefix_basis_has_blockers")
    max_chars, max_records = _basis_source_limits(source_phase.packet)
    basis = GuideBasis(guide_page_metadata(library, page_id), research.brief, boundary, inventory, research,
        frozenset(basis_ids), frozenset(library.record(eid)["document_id"] for eid in basis_ids),
        select_guide_sources(library, offered_evidence_ids=basis_ids,
            required_evidence_ids=referenced_evidence(research, boundary), max_chars=max_chars, max_records=max_records),
        tuple(summary["phase_paths"]), (), True)
    if basis.metadata.kind != ("zone" if accepted_boundary in {"story_followup", "story_initial"} else "instance"):
        raise ParentInputProblem("entry_prefix_wrong_subject_kind")
    children = ()
    if accepted_boundary in {"story_followup", "story_initial"}:
        requested_children = source_phase.packet.get("required_child_guides")
        if not isinstance(requested_children, list):
            raise ParentInputProblem("entry_prefix_missing_child_guide_context")
        children = tuple(guide_page_metadata(library, row["id"]) for row in requested_children)
        if ([asdict(child) for child in children] != requested_children
                or any(child.kind != "instance" or child.parent_zone_id != page_id for child in children)):
            raise ParentInputProblem("entry_prefix_child_guide_context_changed")
    if source_phase.packet.get("candidate_inventory") != summary["inventory"]:
        raise ParentInputProblem("entry_prefix_entry_source_inventory_mismatch")
    prior_questions = basis.research.questions_for_phase("entries")
    if source_phase.packet.get("prior_source_questions") != [q.model_dump(mode="json") for q in prior_questions]:
        raise ParentInputProblem("entry_prefix_source_question_baseline_mismatch")
    validate_question_continuity(source_result.questions, prior_questions)
    offered = basis_ids | set(entry_records)
    coverage = {item.key: item for item in research.coverage}
    if len({item.key for item in source_result.coverage}) != len(source_result.coverage):
        raise ParentInputProblem("entry_prefix_duplicate_supplemental_coverage")
    for item in source_result.coverage:
        if item.key in coverage and coverage[item.key].required and not item.required:
            raise ParentInputProblem("entry_prefix_discarded_research_obligation")
        coverage[item.key] = item
    enriched = GuideResearchPayload(brief=basis.brief, candidates=[*research.candidates, *source_result.candidates],
        coverage=list(coverage.values()), question_routes=research.question_routes, omission_links=research.omission_links)
    initial_entry_inventory = finalize_inventory(enriched, library=library, subject_page_id=page_id, depiction_key=depiction,
        offered_evidence_ids=offered, offered_documents={library.record(eid)["document_id"] for eid in offered},
        applicable_representation_refs=refs)
    if set(source_result.roster_document_ids) - {library.record(eid)["document_id"] for eid in offered}:
        raise ParentInputProblem("entry_prefix_unread_roster_document")
    if accepted_boundary == "cast":
        from pipeline.research.guide_entries import finalize_roster_floor, roster_unit_ids
        from pipeline.research.guide_roster_proposals import RosterFloorPayload

        floor = accepted[0]
        payload = RosterFloorPayload.model_validate(floor.artifact["payload"])
        # The independent floor's initial inspection set is established before
        # that role reads additional originals. Reproduce that actual scope,
        # while every additional original remains available and source-checked.
        initial_floor_ids = basis_ids | set(phase_original_records(source_phase))
        structural = roster_unit_ids(library, initial_floor_ids, instance_id=page_id,
            roster_document_ids=source_result.roster_document_ids)
        if set(floor.packet.get("roster_unit_evidence_ids", [])) != structural:
            raise ParentInputProblem("entry_prefix_accepted_roster_scope_mismatch")
        finalize_roster_floor(payload, library=library, offered_evidence_ids=offered,
            roster_evidence_ids=structural)
        original_questions = {q.key: q for q in source_result.questions}
        if any(q.key in original_questions and q != original_questions[q.key] for q in payload.questions):
            raise ParentInputProblem("entry_prefix_accepted_roster_question_changed")
    # This boundary has no coordinate decisions; authenticated provider evidence
    # remains available only through its real source action index.
    from pipeline.research.archive_read_context import archive_glob, archive_is_file
    from pipeline.research.guide_owner_inputs import OwnerProviderArchive
    from pipeline.research.guide_provider_reuse import RetainedProviderArchive

    providers, provider_declarations = [], []
    provider_root = seed_root / "retained-providers" / root.root_id
    provider_prefix = "sources/coordinates/"
    if archive_is_file(root.path / provider_prefix / "policy.json"):
        provider_operations = {action.operation_id for action in actions}
        files = {provider_prefix + "policy.json"}
        for path in archive_glob(root.path / provider_prefix / "operations", "*.json"):
            if not any(path.stem == op or path.stem.startswith(op + "-") for op in provider_operations):
                continue
            relative = path.relative_to(root.path).as_posix()
            receipt = root.read(relative)[0]
            files.add(relative)
            files.update(provider_prefix + "raw/" + key + ".bin" for key in
                {receipt.get("raw_sha256"), *(row.get("raw_sha256") for row in receipt.get("requests", []))} - {None})
        hashes = {}
        for path in files:
            raw, raw_hash = root.bytes(path)
            relative = path.removeprefix(provider_prefix)
            create_only(provider_root / relative, raw)
            hashes[relative] = raw_hash
        providers.append(RetainedProviderArchive(provider_root, hashes))
        provider_declarations.append(OwnerProviderArchive(root_id="entry-prefix-seed",
            directory=provider_root.relative_to(seed_root).as_posix(), files=hashes))
    provider_index = RetainedProviderIndex(providers, actions, library)
    initial_story_quests = ()
    initial_story_projection = None
    if accepted_boundary == "story_initial":
        from pipeline.research.guide_quest_fields import project_quest_fields
        from pipeline.research.guide_stories import observe_quests

        projection = project_quest_fields(library, records.keys())
        source_ids = records.keys() | set(projection.additional_evidence_ids)
        variants = provider_index.quest_offer_variants(source_ids, library)
        initial_story_quests = tuple(observe_quests(library, source_ids, offer_variants=variants))
    if accepted_boundary == "story_initial" and relative + failed_name in root.files:
        # Optional failed input authenticates its historical quest universe only.
        # No post-prefix action, original or rejected decision joins authority.
        prior_attempt = _failed_source_phase(root, relative + failed_name,
            page_id=page_id, depiction=depiction, terminal=failed_terminal)
        failed_quests, initial_story_projection = _validate_initial_story_source_checkpoint(
            root, prior_attempt, library=library, provider_index=provider_index,
            basis=basis, source_result=source_result, accepted_records=records, representation_refs=refs)
        if failed_quests != initial_story_quests:
            raise ParentInputProblem("entry_prefix_initial_story_has_post_prefix_sources")
    if accepted_boundary == "story_followup":
        from pipeline.research.guide_entries import combine_entry_sources
        from pipeline.research.guide_stories import (
            QuestObservation,
            StoryDecisionPayload,
            validate_story_decisions,
        )
        from pipeline.research.models import Question

        story, supplement = accepted
        initial_payload = StoryDecisionPayload.model_validate(story.artifact["payload"])
        initial_story_quests = tuple(QuestObservation.model_validate(row) for row in story.packet["quest_observations"])
        _validate_story_supplement_projection(supplement.packet, decisions=initial_payload,
            quests=initial_story_quests, inventory=initial_entry_inventory)
        context = [Question.model_validate(row) for key in ("prior_source_questions", "context_source_questions")
            for row in story.packet.get(key, [])]
        validate_story_decisions(initial_payload, quests=list(initial_story_quests), library=library,
            offered_evidence_ids=story.delivered, subject_page_id=page_id,
            retained_questions=context, depiction_key=depiction)
        extra = EntrySourcePayload.model_validate(supplement.artifact["payload"])
        if referenced_evidence(extra) - supplement.delivered:
            raise ParentInputProblem("entry_prefix_supplement_borrowed_unreceived_originals")
        prior_questions = list({q.key: q for q in [*source_result.questions, *initial_payload.source_gaps]}.values())
        validate_question_continuity(extra.questions, prior_questions)
        combined = combine_entry_sources(source_result, extra)
        coverage = {row.key: row for row in research.coverage}
        for row in combined.coverage:
            if row.key in coverage and coverage[row.key].required and not row.required:
                raise ParentInputProblem("entry_prefix_supplement_removed_required_coverage")
            coverage[row.key] = row
        finalize_inventory(GuideResearchPayload(brief=basis.brief,
            candidates=[*research.candidates, *combined.candidates], coverage=list(coverage.values()),
            question_routes=research.question_routes, omission_links=research.omission_links), library=library,
            subject_page_id=page_id, depiction_key=depiction, offered_evidence_ids=offered,
            offered_documents={library.record(eid)["document_id"] for eid in offered}, applicable_representation_refs=refs)
        if (supplement.packet.get("prior_source_questions") != [q.model_dump(mode="json") for q in prior_questions]
                or supplement.packet.get("frozen_story_decisions_sha256") != digest(initial_payload.model_dump(mode="json"))):
            raise ParentInputProblem("entry_prefix_supplement_changed_accepted_story_baseline")
    requests = tuple(RequestedCapturePage(entity_id=b.project_page_id, entity_type=b.entity_type,
        parent_zone_id=b.parent_zone_id, primary_capture_digest=key)
        for key, b in ((k, CaptureBinding.model_validate(v)) for k, v in library.manifest()["bindings"].items())
        if b.source_role == "primary")
    capture = CaptureResearchInput(schema_version="capture_research_input.v1", store_path="objects",
        source_view_ref=view.digest, bindings={k: CaptureBinding.model_validate(v)
            for k, v in library.manifest()["bindings"].items()}, requested_pages=requests)
    source_seed_path = seed_root / "capture-input.json"
    create_only(source_seed_path, canonical_bytes(capture.model_dump(mode="json")))
    native = tuple(root.read(p.path, manifested=True)[1] for p in phases if p is not failed)
    source_bindings = GuideCorrectionSourceBindings(reader_view_sha256=library.view_digest,
        capture_view_sha256=current, registry_sha256=digest(registry),
        delivery_scope_sha256=digest({"basis": sorted(basis_ids), "entries": sorted(entry_records)}))
    result = VerifiedGuideEntryPrefixInputs(parent_root, frozen["run_id"], root.manifest_binding, page_id,
        depiction, refs, basis, source_result, source_phase, frozenset(offered), source_seed_path, library,
        registry, provider_index, tuple(provider_declarations), source_bindings, frozen["campaign_id"], tuple(p.path for p in [*basis_phases, source_phase, *accepted]),
        records, frozenset(basis_ids), frozenset(entry_records), native,
        (OwnerSourcePrefix(artifact=root.refs[failed.path], operation_id=failed.artifact["last_terminal"]["operation_id"])
            if failed is not None else None),
        OwnerSourceSegment(root_id=root.root_id, operations=operations, start_view=initial["source_view_ref"], final_view=current),
        initial_ref, {root.root_id: parent_root, "entry-prefix-seed": seed_root}, "", _SEAL,
        next_owner=accepted_boundary or "roster", accepted_predecessor_phases=tuple(accepted),
        identity_requalification=identity_requalification, child_guides=children,
        initial_story_quests=initial_story_quests, initial_story_projection=initial_story_projection,
        accepted_source_prefix=(OwnerSourcePrefix(artifact=root.refs[source_phase.path],
            operation_id=source_phase.artifact["header"]["model_operation_id"])
            if first_owner else None))
    object.__setattr__(result, "snapshot_sha256", digest(result._snapshot()))
    create_only(seed_root / "entry-prefix-import.json", canonical_bytes({"schema_version":
        "guide_entry_prefix_import.v4" if first_owner
        else "guide_entry_prefix_import.v3" if accepted_boundary else "guide_entry_prefix_import.v1",
        "prefix_sha256": result.snapshot_sha256, "parent_manifest": root.manifest_binding.model_dump(mode="json"),
        "page_id": page_id, "depiction_key": depiction, "source_bindings": source_bindings.model_dump(mode="json"),
        "new_model_calls": 0, "new_source_fetches": 0, "accepted_roster": accepted_boundary == "cast",
        **({"next_owner": accepted_boundary} if accepted_boundary else {})}))
    result.validate()
    return _retry_entry_prefix(result, predecessor_root) if predecessor_root is not None else result


def _retry_entry_prefix(prefix: VerifiedGuideEntryPrefixInputs, predecessor_root: Path, *,
                        _seen: frozenset[Path] = frozenset()) -> VerifiedGuideEntryPrefixInputs:
    """Retain known terminal prefix children as source history, never decisions.

    This first retry mode requires every source action to leave the capture
    view unchanged. Registry effects are replayed through the exact source chain.
    The accepted basis, entry-source payload and offered originals stay intact.
    """
    from pipeline.research.archive_read_context import (
        archive_glob,
        archive_identity_path,
        archive_is_file,
    )
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixContinuationRequest,
        EntryPrefixRetryRequest,
    )
    from pipeline.research.guide_owner_inputs import (
        OwnerProviderArchive,
        OwnerSourcePrefix,
        OwnerSourceSegment,
        authenticated_native_action,
    )
    from pipeline.research.guide_provider_reuse import RetainedProviderArchive

    prefix.validate()
    predecessor_root = archive_identity_path(predecessor_root)
    if predecessor_root in _seen or len(_seen) >= 16:
        raise ParentInputProblem("entry_prefix_retry_ancestry_cyclic_or_too_deep")
    seed_root = prefix.source_seed_path.parent
    if (predecessor_root == prefix.parent_root or predecessor_root.is_relative_to(seed_root)
            or seed_root.is_relative_to(predecessor_root)):
        raise ParentInputProblem("entry_prefix_retry_roots_overlap")
    root = _Root("entry-prefix-predecessor-" + digest(str(predecessor_root))[:12], predecessor_root)
    frozen = root.manifest.get("frozen", {})
    lineage = frozen.get("guide_entry_prefix_lineage", {})
    state = root.read("runtime-state.json")[0]
    report = root.read("guide-report.json")[0]
    relative = f"editorial/{prefix.page_id}/"
    if (root.manifest.get("schema_version") != "research_run.v1" or state.get("state") != "incomplete"
            or report.get("complete") is not False or report.get("status") != "incomplete"
            or report.get("run_id") != frozen.get("run_id") or prefix.page_id not in report.get("pages", {})
            or any(relative + name in root.files for name in ("guide-roster-floor.json", "guide-cast-research.json",
                "guide-entries.json", "guide-selection.json", "guide-plan-0.json"))
            or report["pages"][prefix.page_id].get("page")):
        raise ParentInputProblem("entry_prefix_retry_requires_failed_terminal_child")
    raw_request = root.read("entry-prefix/request.json", manifested=True)[0]
    request = (EntryPrefixRetryRequest if raw_request.get("schema_version") == "guide_entry_prefix_request.v2"
        else EntryPrefixContinuationRequest).model_validate(raw_request)
    claim = root.read("entry-prefix/claim.json", manifested=True)[0]
    prior_retry = isinstance(request, EntryPrefixRetryRequest)
    if prior_retry:
        if (claim.get("schema_version") != "guide_entry_prefix_claim.v2"
                or lineage.get("predecessor_manifest") != request.predecessor_manifest.model_dump(mode="json")
                or lineage.get("predecessor_failed_source") != request.predecessor_failed_source.model_dump(mode="json")
                or claim.get("predecessor_manifest") != lineage["predecessor_manifest"]
                or claim.get("predecessor_failed_source") != lineage["predecessor_failed_source"]):
            raise ParentInputProblem("entry_prefix_retry_predecessor_lineage_mismatch")
        prefix = _retry_entry_prefix(prefix, Path(claim["predecessor_path"]), _seen=_seen | {predecessor_root})
        if (request.predecessor_manifest != prefix.retry_predecessor_manifest
                or request.predecessor_failed_source != prefix.retry_failed_source_prefix
                or request.execution.absolute_deadline_unix != prefix.retry_deadline):
            raise ParentInputProblem("entry_prefix_retry_predecessor_lineage_mismatch")
    if (lineage.get("schema_version") != ("guide_entry_prefix_lineage.v2" if prior_retry else "guide_entry_prefix_lineage.v1")
            or lineage.get("parent_manifest_raw_sha256") != prefix.parent_manifest.raw_sha256
            or lineage.get("parent_run_id") != prefix.parent_run_id or lineage.get("page_id") != prefix.page_id
            or frozen.get("campaign_id") != prefix.campaign_id or request.parent_manifest != prefix.parent_manifest
            or request.page_id != prefix.page_id or request.execution.child_run_id != frozen.get("run_id")
            or Path(request.execution.output_path).resolve() != predecessor_root
            or request.execution.campaign_id != prefix.campaign_id
            or request.execution.configuration != frozen.get("configuration")
            or lineage.get("request_sha256") != digest(request.model_dump(mode="json"))
            or lineage.get("claim_sha256") != digest(claim)
            or claim.get("schema_version") != ("guide_entry_prefix_claim.v2" if prior_retry else "guide_entry_prefix_claim.v1")
            or claim.get("request_sha256") != lineage["request_sha256"]
            or claim.get("prefix_sha256") != request.prefix_sha256
            or lineage.get("prefix_sha256") != request.prefix_sha256
            or claim.get("parent_manifest_sha256") != prefix.parent_manifest.raw_sha256
            or claim.get("page_id") != prefix.page_id or claim.get("child_run_id") != frozen.get("run_id")
            or Path(claim.get("output_path", "")).resolve() != predecessor_root
            or claim.get("absolute_deadline_unix") != request.execution.absolute_deadline_unix
            or lineage.get("absolute_deadline_unix") != request.execution.absolute_deadline_unix
            or state.get("deadline") != request.execution.absolute_deadline_unix):
        raise ParentInputProblem("entry_prefix_retry_predecessor_lineage_mismatch")
    failed = _failed_source_phase(root, relative + "guide-roster-floor-failed.json",
        page_id=prefix.page_id, depiction=prefix.depiction_key)
    terminal = failed.artifact["last_terminal"]
    native, _ = authenticated_native_action(root, terminal["operation_id"], failed.artifact["history"])
    if (native["name"] != "submit_roster_floor" or native["arguments"] != terminal["arguments"]
            or failed.artifact.get("stop_kind") != "invalid_terminals"):
        raise ParentInputProblem("entry_prefix_retry_rejected_native_submission_mismatch")
    initial = root.read("source-view.json", manifested=True)[0]
    if (initial.get("source_view_ref") != prefix.source_bindings.capture_view_sha256
            or initial.get("view_digest") != prefix.source_bindings.reader_view_sha256):
        raise ParentInputProblem("entry_prefix_retry_source_view_changed")
    operations, actions, leads = [], [], []
    offered = _offered(failed.packet)[0]
    for action in failed.artifact.get("source_reads", []):
        receipt, result, provenance = _journal(root, failed, action)
        if (receipt["before_view"] != initial["source_view_ref"]
                or receipt["after_view"] != initial["source_view_ref"]):
            raise ParentInputProblem("entry_prefix_retry_source_view_changed")
        operations.append(action["operation_id"])
        actions.append(RetainedSourceAction(action["operation_id"], action["name"], action["arguments"],
            result, frozenset(offered), provenance))
        # Available handles are not added to the next editor's delivered set.
        rows = [*receipt["issued_records"].values(), *_rows(result)]
        _restore_records(prefix.library, rows)
        leads.append({"operation_id": action["operation_id"], "name": action["name"],
            "arguments": action["arguments"], "available_original_handles": sorted({row["evidence_id"] for row in rows})})
        offered |= _offered(result)[0]
    source_store = _ConfinedCaptureStore(root.path / "sources/objects")
    registry = _verify_ordered_source_history(root, prefix="sources/results/", operations=operations,
        start_view=initial["source_view_ref"], final_view=initial["source_view_ref"],
        registry=prefix.registry_state, source_store=source_store)
    if registry is None:
        raise ParentInputProblem("entry_prefix_retry_source_registry_unavailable")
    providers = list(prefix.provider_index.archives)
    declarations = list(prefix.provider_archives)
    provider_prefix = "sources/coordinates/"
    provider_root = seed_root / "retained-providers" / root.root_id
    if archive_is_file(root.path / provider_prefix / "policy.json"):
        files = {provider_prefix + "policy.json"}
        for path in archive_glob(root.path / provider_prefix / "operations", "*.json"):
            if not any(path.stem == op or path.stem.startswith(op + "-") for op in operations):
                continue
            relative = path.relative_to(root.path).as_posix()
            receipt = root.read(relative)[0]
            files.add(relative)
            files.update(provider_prefix + "raw/" + key + ".bin" for key in
                {receipt.get("raw_sha256"), *(row.get("raw_sha256") for row in receipt.get("requests", []))} - {None})
        hashes = {}
        for path in files:
            raw, raw_hash = root.bytes(path)
            relative = path.removeprefix(provider_prefix)
            create_only(provider_root / relative, raw)
            hashes[relative] = raw_hash
        providers.append(RetainedProviderArchive(provider_root, hashes))
        declarations.append(OwnerProviderArchive(root_id="entry-prefix-seed",
            directory=provider_root.relative_to(seed_root).as_posix(), files=hashes))
    result = replace(prefix, provider_archives=tuple(declarations), registry_state=registry,
        source_bindings=prefix.source_bindings.model_copy(update={"registry_sha256": digest(registry)}),
        provider_index=RetainedProviderIndex(providers, [*prefix.provider_index.actions, *actions], prefix.library),
        retry_predecessor_manifest=root.manifest_binding,
        retry_failed_source_prefix=OwnerSourcePrefix(artifact=root.read(failed.path, manifested=True)[1],
            operation_id=terminal["operation_id"]),
        retry_source_segment=OwnerSourceSegment(root_id=root.root_id, operations=operations,
            start_view=initial["source_view_ref"], final_view=initial["source_view_ref"]),
        retry_deadline=request.execution.absolute_deadline_unix,
        retry_source_leads=(*prefix.retry_source_leads, *leads), retry_claim=claim,
        retry_ancestor_segments=prefix.source_segments[1:], retry_ancestor_prefixes=prefix.failed_source_prefixes[1:],
        artifact_roots={**prefix.artifact_roots, root.root_id: predecessor_root})
    object.__setattr__(result, "snapshot_sha256", digest(result._snapshot()))
    result.validate()
    create_only(seed_root / ("entry-prefix-retry-import-" + root.manifest_binding.raw_sha256 + ".json"), canonical_bytes({
        "schema_version": "guide_entry_prefix_retry_import.v2", "prefix_sha256": result.snapshot_sha256,
        "parent_manifest": result.parent_manifest.model_dump(mode="json"),
        "predecessor_manifest": result.retry_predecessor_manifest.model_dump(mode="json"),
        "accepted_roster": False, "new_model_calls": 0, "new_source_fetches": 0}))
    return result


def restore_entry_prefix(session: Any, prefix: VerifiedGuideEntryPrefixInputs) -> None:
    prefix.validate()
    if (session.view.digest != prefix.source_bindings.capture_view_sha256
            or session.library.view_digest != prefix.source_bindings.reader_view_sha256):
        raise ParentInputProblem("entry_prefix_child_seed_mismatch")
    views = getattr(prefix.library, "_retained_reader_views", {})
    with session.store.verification_batch():
        for view in views.values():
            session.store.put_view(view)
    session.library._retained_reader_views = dict(views)
    session.library._retained_readers = {}
    _restore_records(session.library, list(prefix.library._records.values()))
    session.registry.restore_state(prefix.registry_state)
    session.retained_provider_index = prefix.provider_index
