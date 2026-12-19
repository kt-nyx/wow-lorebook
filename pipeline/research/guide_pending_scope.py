"""Reproduce the existing withheld-principal host operation from actual producers.

A declined scope judgment does not approve a claim. This recipe authenticates
why a native principal candidate became an unresolved entry; it grants no source
delivery, scope permission or new editorial decision.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pipeline.evaluation.source_headers import resolve_phase_documents
from pipeline.research.guide_entry_scope import (
    ENTRY_SCOPE_OWNERS,
    EntryClaimScopeReview,
    EntryScopeInputs,
    _originals,
)
from pipeline.research.guide_stories import QuestObservation, StoryDecisionPayload
from pipeline.research.models import Question
from pipeline.research.runtime import canonical_bytes, digest


def pending_scope_story(draft: StoryDecisionPayload, inputs: EntryScopeInputs | None) -> StoryDecisionPayload:
    """The same principal-to-unresolved transform used by the live entry owner."""
    if inputs is None:
        return draft
    value = draft.model_copy(deep=True)
    packet = inputs.packet()
    for group in value.groups:
        if group.key == packet["group"]["key"]:
            next(entry for entry in group.entries if entry.route_key == packet["route_key"]).kind = "unresolved"
    return value


@dataclass(frozen=True)
class PendingScopeStoryDerivation:
    """Authenticated derivation data, not an owner or source-authority capability."""
    candidate_phase: Any
    scope_phase: Any
    inputs: EntryScopeInputs
    candidate: StoryDecisionPayload
    pending: StoryDecisionPayload


def _retained_context(loaded: Any, candidate_phase: Any, scope_phase: Any,
                      scope_root: Any, native_origins: Mapping[str, str]) -> dict[str, Any] | None:
    """Verify the explicit old-candidate receipt emitted by a targeted revisit."""
    from pydantic import TypeAdapter

    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        parse_correction_request_json,
        supports_decision_context,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_decision_context import entry_question_state
    from pipeline.research.guide_entries import GuideEntries
    from pipeline.research.guide_entry_proposals import current_story_baseline
    from pipeline.research.guide_owner_inputs import verify_artifact_binding

    path = "correction/retained-entry-candidate.json"
    if path not in loaded.entries.phase_paths or path not in scope_root.files:
        return None
    receipt = scope_root.read(path, manifested=True)[0]
    request = parse_correction_request_json(canonical_bytes(scope_root.read("correction/request.json", manifested=True)[0]))
    if (receipt.get("schema_version") != "retained_entry_candidate.v1"
            or receipt.get("fresh_native_partition") is not False or receipt.get("fresh_source_followup") is not False
            or receipt.get("request_sha256") != digest(request.model_dump(mode="json"))
            or receipt.get("parent_manifest") != request.parent_manifest.model_dump(mode="json")
            or receipt.get("source_bindings") != request.sources.model_dump(mode="json")
            or request.page_id != loaded.page_id or request.depiction_key != loaded.depiction_key
            or request.execution.child_run_id != scope_root.manifest.get("frozen", {}).get("run_id")):
        raise ValueError("Pending revisit changed its exact saved correction receipt")
    roots = loaded.artifact_roots
    verify_artifact_binding(request.parent_manifest, roots)
    candidate_ref = GuideArtifactBinding.model_validate(receipt["candidate"])
    candidate_value = verify_artifact_binding(candidate_ref, roots).value
    if (candidate_ref.path != candidate_phase.path
            or candidate_value != candidate_phase.artifact
            or Path(roots[candidate_ref.root_id]).resolve() != candidate_phase.root.path.resolve()
            or receipt.get("candidate_payload_sha256") != digest(candidate_phase.artifact["payload"])):
        raise ValueError("Pending revisit changed its exact native candidate binding")
    accepted_ref = GuideArtifactBinding.model_validate(receipt["accepted_entries"])
    accepted = TypeAdapter(GuideEntries).validate_json(canonical_bytes(verify_artifact_binding(accepted_ref, roots).value))
    entry_refs = [ref for role in request.inputs if role.role == "entries" for ref in role.artifacts
                  if ref.json_member is None]
    if not any(TypeAdapter(GuideEntries).validate_json(canonical_bytes(verify_artifact_binding(ref, roots).value)) == accepted
               for ref in entry_refs):
        raise ValueError("Pending revisit lacks its request-bound previous entries")
    prior_ref = GuideArtifactBinding.model_validate(receipt["prior_scope"])
    verify_artifact_binding(prior_ref, roots)
    prior_root = _Root(prior_ref.root_id, roots[prior_ref.root_id])
    origin_id = native_origins.get(prior_ref.root_id, prior_ref.root_id)
    origin = _Root(origin_id, roots[origin_id]) if origin_id != prior_ref.root_id else prior_root
    prior = _completed_phase(prior_root, prior_ref.path, origin=origin if origin is not prior_root else None)
    previous = SimpleNamespace(**{**vars(loaded), "entries": accepted})
    _verify(previous, candidate_phase, prior, native_origins)
    body = receipt["owner_packet"]
    state = entry_question_state(accepted)
    questions = state.effective_questions
    if accepted.story_decisions is None:
        raise ValueError("Pending revisit has no accepted story baseline")
    baseline = (current_story_baseline(accepted.story_decisions, questions, request=request)
                if supports_decision_context(request) else accepted.story_decisions)
    if (request.question_revisions != {row.key: digest(row.model_dump(mode="json")) for row in questions}
            or body.get("prior_source_questions") != [row.model_dump(mode="json") for row in questions]
            or body.get("retained_story_decisions") != baseline.model_dump(mode="json")):
        raise ValueError("Pending revisit changed its exact current question or story baseline")
    if (receipt.get("owner_packet_sha256") != digest(body)
            or body.get("subject", {}).get("id") != loaded.page_id
            or body.get("quest_observations") != [row.model_dump(mode="json") for row in accepted.quests]):
        raise ValueError("Pending revisit changed its exact current owner packet")
    return dict(body)


def _verify(loaded: Any, candidate_phase: Any, scope_phase: Any,
            native_origins: Mapping[str, str], *, application: Any = None) -> PendingScopeStoryDerivation:
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_owner_inputs import verify_native_producer

    def origin(phase: Any) -> Any:
        key = native_origins.get(phase.root.root_id, phase.root.root_id)
        return phase.root if key == phase.root.root_id else _Root(key, loaded.artifact_roots[key])

    candidate_root, scope_root = origin(candidate_phase), origin(scope_phase)
    verify_native_producer(candidate_root, candidate_phase)
    verify_native_producer(scope_root, scope_phase)
    retained = _retained_context(loaded, candidate_phase, scope_phase, scope_root, native_origins)
    if ((candidate_root.path.resolve() != scope_root.path.resolve() and retained is None)
            or any(phase.artifact["header"]["subject_id"] != loaded.page_id for phase in (candidate_phase, scope_phase))
            or datetime.fromisoformat(scope_phase.artifact["header"]["created_at"])
                <= datetime.fromisoformat(candidate_phase.artifact["header"]["created_at"])):
        raise ValueError("Pending scope changed its native page, producer or chronology")
    review = EntryClaimScopeReview.model_validate(scope_phase.artifact["payload"])
    supported = application is not None
    if supported:
        if review.disposition != "supported" or review.decision is None:
            raise ValueError("Scope application lacks its actual successful native decision")
    elif review.disposition not in {"uncertain", "rejected"} or review.decision is not None:
        raise ValueError("Pending scope requires an actual accepted no-decision judgment")
    wire = scope_phase.packet
    inputs = EntryScopeInputs(canonical_bytes(wire["scope_review_inputs"]).decode())
    packet = inputs.packet()
    candidate = StoryDecisionPayload.model_validate(candidate_phase.artifact["payload"])
    source = packet["source_binding"]
    body = retained if retained is not None else {key: value for key, value in candidate_phase.packet.items()
            if key not in {"proposal_protocol", "source_discovery_leads"}}
    if (wire.get("input_sha256") != inputs.revision_sha256
            or wire.get("preserved_omissions_sha256") != digest(packet["preserved_omissions"])
            or source["phase_packet_sha256"] != digest(body)
            or packet["page_id"] != loaded.page_id
            or packet["boundary"] != loaded.basis.boundary.model_dump(mode="json")
            or packet["preserved_omissions"] != [row.model_dump(mode="json") for row in candidate.omissions]):
        raise ValueError("Pending scope differs from its exact native owner inputs")
    groups = [group for group in candidate.groups if group.key == packet["group"]["key"]]
    if len(groups) != 1 or groups[0].model_dump(mode="json") != packet["group"]:
        raise ValueError("Pending scope changed its native candidate group")
    group = groups[0]
    entries = [entry for entry in group.entries if entry.route_key == packet["route_key"]]
    if len(entries) != 1 or entries[0].kind != "principal":
        raise ValueError("Pending scope needs one native principal candidate")
    entry = entries[0]
    quests = [QuestObservation.model_validate(row) for row in candidate_phase.packet["quest_observations"]]
    quest = next((row for row in quests if row.key == entry.quest_key), None)
    question = Question.model_validate(packet["question"])
    question_context = [Question.model_validate(row) for row in body.get("prior_source_questions", [])]
    if retained is None:
        question_context.extend(candidate.source_gaps)
    if (quest is None or quest.model_dump(mode="json") != packet["quest"] or question not in question_context
            or not question.material or question.status == "resolved"
            or packet["question_revision_sha256"] != digest(question.model_dump(mode="json"))):
        raise ValueError("Pending scope changed its original quest or material question")
    expected_claim = {"title": entry.title, "call_to_action": entry.call_to_action,
        "contact_name": entry.giver_name, "location_label": loaded.basis.metadata.name,
        "faction": entry.faction, "depiction_key": loaded.depiction_key}
    requirement = packet["requirement_evidence_id"]
    relations = [row for row in quest.relations if row.direction == "previous" and requirement in row.evidence_ids]
    dispositions = [row for row in entry.variant_requirement_dispositions if row.source_evidence_id == requirement]
    if (packet["claim"] != expected_claim or requirement not in question.evidence_ids
            or len(relations) != 1 or relations[0].mode != "unknown" or len(set(relations[0].targets)) < 2
            or packet["requirement_targets"] != list(relations[0].targets)
            or len(dispositions) != 1 or dispositions[0].applicability != "unresolved"
            or {row["owner"] for row in packet["owner_bindings"]} != set(ENTRY_SCOPE_OWNERS)
            or len(packet["owner_bindings"]) != len(ENTRY_SCOPE_OWNERS)):
        raise ValueError("Pending scope changed its exact unresolved requirement or public claim")
    known_owners = {"prerequisite_applicability": [row.model_dump(mode="json") for row in entry.variant_requirement_dispositions],
        "access": [row.model_dump(mode="json") for row in entry.prerequisite_dispositions],
        "story_source_gap": {"question": question.model_dump(mode="json"), "group": group.model_dump(mode="json")}}
    hashes = {row["owner"]: row["record_sha256"] for row in packet["owner_bindings"]}
    if any(hashes[key] != digest(value) for key, value in known_owners.items()):
        raise ValueError("Pending scope changed its original owner record bindings")
    rows = packet["originals"]
    ids = {row["evidence_id"] for row in rows}
    if (len(ids) != len(rows) or source["delivered_evidence_sha256"] != digest(sorted(ids))
            or ids - phase_original_records(scope_phase if retained is not None or supported else candidate_phase).keys()
            or _originals(loaded.library, ids, ids) != rows):
        raise ValueError("Pending scope quotations lack their native candidate original delivery")
    resolution = resolve_phase_documents(scope_root, scope_phase.artifact)
    if (source["reader_view_digest"] != resolution.reader_view_digest
            or source["source_view_ref"] != resolution.source_view.digest
            or (retained is None and source["reader_view_digest"] != candidate_phase.artifact["header"]["input_hashes"]["source_view"])):
        raise ValueError("Pending scope changed its historical source frame")
    if supported:
        import json

        from pipeline.research.guide_entry_scope import bind_entry_scope_application

        delivered = phase_original_records(scope_phase)
        assert review.decision is not None
        bound = bind_entry_scope_application(review.decision, inputs=inputs,
            owner_records=json.loads(application.owner_records_json), library=loaded.library,
            offered_evidence_ids=delivered)
        if bound != application:
            raise ValueError("Saved scope application differs from its actual native decision, inputs or delivery")
    pending = candidate if supported else pending_scope_story(candidate, inputs)
    if pending != loaded.entries.story_decisions:
        raise ValueError("Pending scope does not reproduce the complete accepted host story")
    return PendingScopeStoryDerivation(candidate_phase, scope_phase, inputs, candidate, pending)


def find_pending_scope_story(loaded: Any, phases: Sequence[Any], *,
                             native_origins: Mapping[str, str] | None = None) -> PendingScopeStoryDerivation | None:
    """Find one exact saved no-decision transform, never infer it from a reason."""
    paths = set(loaded.entries.phase_paths)
    retained_candidate = "correction/retained-entry-candidate.json" in paths
    candidates = [phase for phase in phases if (phase.path in paths or retained_candidate)
        and "retained_story_decisions" in phase.packet and "groups" in phase.artifact.get("payload", {})]
    scopes = [phase for phase in phases if phase.path in paths and "scope_review_inputs" in phase.packet]
    matches = []
    for candidate in candidates:
        original = StoryDecisionPayload.model_validate(candidate.artifact["payload"])
        for scope in scopes:
            inputs = EntryScopeInputs(canonical_bytes(scope.packet["scope_review_inputs"]).decode())
            body = {key: value for key, value in candidate.packet.items()
                    if key not in {"proposal_protocol", "source_discovery_leads"}}
            if inputs.packet()["source_binding"]["phase_packet_sha256"] != digest(body):
                from pipeline.research.guide_correction_inputs import _Root

                origin_id = (native_origins or {}).get(scope.root.root_id, scope.root.root_id)
                root = scope.root if origin_id == scope.root.root_id else _Root(origin_id, loaded.artifact_roots[origin_id])
                path = "correction/retained-entry-candidate.json"
                if path not in paths or path not in getattr(root, "files", {}):
                    continue
                receipt = root.read(path, manifested=True)[0]
                if inputs.packet()["source_binding"]["phase_packet_sha256"] != digest(receipt.get("owner_packet")):
                    continue
            if pending_scope_story(original, inputs) == loaded.entries.story_decisions:
                matches.append((candidate, scope))
    if len(matches) > 1:
        raise ValueError("Pending scope has ambiguous native producer pairs")
    if not matches:
        return None
    return _verify(loaded, *matches[0], native_origins or {})


def verify_entry_scope_applications(loaded: Any, phases: Sequence[Any], *,
                                    native_origins: Mapping[str, str] | None = None) -> None:
    """Each positive application must reproduce its actual independent producer."""
    import json

    for application in loaded.entries.entry_scope_applications:
        candidates = [phase for phase in phases if phase.artifact.get("payload") == loaded.entries.story_decisions.model_dump(mode="json")
            and "retained_story_decisions" in phase.packet]
        scopes = [phase for phase in phases if phase.packet.get("scope_review_inputs") == application.inputs.packet()
            and phase.artifact.get("payload", {}).get("disposition") == "supported"
            and phase.artifact["payload"].get("decision") == json.loads(application.decision_json)]
        if len(scopes) != 1 or len(candidates) != 1:
            raise ValueError("Scope application lacks one exact native candidate and independent scope producer")
        _verify(loaded, candidates[0], scopes[0], native_origins or {}, application=application)
