"""Immutable native episodes for a bounded owned-result repair.

Prior evidence qualifies only the unchanged provisional decisions made by its
actual producer. A new native command receives only its new episode originals.
The completed host assembly is checked in full and records every old episode.
"""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from pipeline.research.guide_delivery import (
    history_original_records,
    merge_original_records,
    original_delivery_receipt,
)
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest


def owned_handoff_packet(*, original_packet, session, error, originals, checkpoint):
    """A fresh conversation; old provider messages are retained only in archive."""
    feedback = session.feedback()
    view = provisional_view(session.adapter, session.state)
    needed = referenced_evidence(feedback, view["records"])
    return {"subject": deepcopy(original_packet.get("subject", {})),
        "depiction_key": original_packet.get("depiction_key"),
        "independent_boundary": deepcopy(original_packet.get("independent_boundary", {})),
        "owned_result_domain": deepcopy(original_packet.get("owned_result_domain")),
        "owned_provisional_predecessor": checkpoint,
        "provisional_outline": view["outline"], "provisional_records": view["records"],
        "proposal_protocol": feedback,
        "last_validation_error": error,
        "source_records": [deepcopy(originals[key]) for key in sorted(needed & originals.keys())],
        "retained_original_read_leads": [{"evidence_id": key, "document_id": row["document_id"]}
            for key, row in sorted(originals.items())],
        "authority": "The saved candidate is unapproved context, including every unchanged row. Read original passages before citing them in a replacement. The host preserves producer-specific authority and revalidates the full assembled result."}


def provisional_view(adapter, state):
    method = getattr(adapter, "handoff_view", None)
    if callable(method):
        return method(deepcopy(state))
    # Existing roster adapters already return their precise failing rows in
    # feedback. Keep only the global identity outline here, never a second copy
    # of the entire roster payload.
    rows = state.get("rows", [])
    return {"outline": {"rows": [{"index": index, "row_address": row["address"],
        "expected_sha256": digest(row["row"]), "observed_name": row["row"]["observed_name"],
        "classification": row["row"]["classification"], "status": "provisional"}
        for index, row in enumerate(rows)], "questions": deepcopy(state.get("new_questions", []))}, "records": []}


def verify_owned_phase_result(root: Any, artifact: dict[str, Any], *, library=None):
    """Authenticate every native episode and replay complete host assembly."""
    from pipeline.research.guide_cast import CastResearchPayload
    from pipeline.research.guide_owned_results import OwnedResultAdapter
    from pipeline.research.guide_owner_inputs import authenticated_native_action
    from pipeline.research.guide_roster_proposals import RosterFloorAdapter, RosterFloorPayload
    from pipeline.research.guide_stories import StoryDecisionPayload
    from pipeline.research.models import Question
    from pipeline.research.proposals import ProposalSession
    from pipeline.research.stage import _history_reference_keys, _host_question_target_keys

    if artifact.get("schema_version") != "owned_phase_result.v1":
        raise ValueError("Unknown owned handoff assembly version")
    packet = artifact["phase_packet"]
    if artifact["header"]["input_hashes"]["packet"] != digest({"packet": packet,
            "prior_history": None, "authorized_registry_corrections": None}):
        raise ValueError("Owned handoff changed its original input packet")
    histories, checkpoints, checkpoint_values = [], artifact["owned_checkpoints"], []
    for index, reference in enumerate(checkpoints):
        value, binding = root.read(reference["path"], manifested=True)
        if (binding.raw_sha256 != reference["raw_sha256"] or digest(value) != reference["payload_sha256"]
                or value.get("schema_version") != "owned_proposal_checkpoint.v1"
                or value.get("episode") != index or value.get("frozen_digest") != root.manifest["frozen_digest"]
                or value.get("decision_status") != "provisional"
                or value.get("original_packet_sha256") != digest(packet)
                or value.get("predecessor_checkpoints") != checkpoints[:index]
                or value.get("logical_work_budget") != artifact.get("logical_work_budget")
                or value.get("original_delivery") != original_delivery_receipt(history_original_records(value["history"]))):
            raise ValueError("Owned provisional checkpoint changed")
        histories.append(value["history"])
        checkpoint_values.append(value)
    histories.append(artifact["history"])
    budget = artifact["logical_work_budget"]
    calls = sum(item.get("type") == "function_call" for history in histories for item in history)
    if (not checkpoints or budget["max_turns"] < 1 or budget["extra_turns"] < 0
            or calls > budget["max_turns"] + budget["extra_turns"]):
        raise ValueError("Owned handoff has no bounded native decision chain")
    context = {key: value for key, value in packet.items() if key not in {"proposal_protocol", "source_discovery_leads"}}
    marker = packet.get("owned_result_domain")
    if marker is not None:
        if marker not in ({"schema_version": "owned_result.v1", "owner": "story"},
                          {"schema_version": "owned_result.v1", "owner": "cast"}):
            raise ValueError("Unknown owned result domain")
        adapter = OwnedResultAdapter(owner=marker["owner"], context=context)
        model = StoryDecisionPayload if marker["owner"] == "story" else CastResearchPayload
    elif "roster_unit_evidence_ids" in packet:
        adapter = RosterFloorAdapter(context=context,
            prior_questions=[Question.model_validate(row) for row in context["prior_source_questions"]])
        model = RosterFloorPayload
    else:
        raise ValueError("Owned handoff requires its existing domain adapter")
    terminal = artifact["owned_terminal"]
    commands = artifact["proposal_audit"]["commands"]
    for index, value in enumerate(checkpoint_values):
        prefix = value["proposal_audit"]
        count = len(prefix["commands"])
        next_packet = json.loads(histories[index + 1][0]["content"])
        if (not count or prefix["commands"] != commands[:count]
                or prefix["decision_context_sha256"] != artifact["proposal_audit"]["decision_context_sha256"]
                or prefix["initial_revision_sha256"] != artifact["proposal_audit"]["initial_revision_sha256"]
                or prefix["final_revision_sha256"] != commands[count - 1]["after_revision_sha256"]
                or digest(prefix["state"]) != prefix["final_revision_sha256"]
                or next_packet.get("owned_provisional_predecessor") != checkpoints[index]
                or next_packet.get("proposal_protocol", {}).get("base_revision_sha256") != prefix["final_revision_sha256"]
                or next_packet.get("provisional_outline") != provisional_view(adapter, prefix["state"])["outline"]):
            raise ValueError("Owned handoff provisional baseline differs from its actual command ancestry")
        for record in next_packet.get("provisional_records", []):
            read = getattr(adapter, "read_owned_record", None)
            if not callable(read) or read(prefix["state"], record["collection"], record["index"],
                    record["expected_sha256"])["record"] != record["record"]:
                raise ValueError("Owned handoff changed a supplied provisional record")
    all_history = [item for history in histories for item in history]
    for command in commands:
        matching = [history for history in histories if any(item.get("type") == "function_call"
            and item.get("call_id") == command["call_id"] and item.get("name") == terminal for item in history)]
        if len(matching) != 1:
            raise ValueError("Owned command has no unique native episode")
        action, delivered = authenticated_native_action(root, command["operation_id"], matching[0])
        if (action["name"] != terminal or action["arguments"] != command["arguments"]
                or referenced_evidence(action["arguments"]) - history_original_records(delivered).keys()):
            raise ValueError("Owned command borrowed originals absent from its actual native input")
    # The literal evidence check above uses each actual native request, not this
    # cumulative audit history. Cumulative history is only for deterministic
    # adapter controls and replay of retained provisional records.
    session = ProposalSession(adapter, model)
    session.verify_completed(artifact["proposal_audit"], all_history, terminal=terminal, payload=artifact["payload"])
    originals = merge_original_records(*(history_original_records(history) for history in histories))
    if artifact.get("original_delivery") != original_delivery_receipt(originals):
        raise ValueError("Owned host assembly changed its aggregate original provenance")
    if library is not None:
        from pipeline.research.guide_delivery import validate_original_records
        from pipeline.research.models import validate_evidence_references, validate_reference_keys

        validate_original_records(library, originals)
        payload = model.model_validate(artifact["payload"])
        validate_evidence_references(payload, set(originals))
        validate_reference_keys(payload, _history_reference_keys(all_history) | _host_question_target_keys(packet))
    return originals, all_history
