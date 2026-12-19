"""Provisional story/cast drafts and typed repairs within one owned phase.

No row is accepted until the assembled complete result passes the existing
source, partition, roster, opening and disclosure validators. Native commands
still need their own literal original delivery, including after a handoff.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from pydantic import Field

from pipeline.research.guide_cast import CastActorProposal, RosterRowProposal
from pipeline.research.guide_stories import StoryGroup, StoryOmission, StoryPairDecision
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.runtime import digest


class InitialOwnedStory(EditorialModel):
    decision_context_sha256: Text
    base_revision_sha256: Text
    groups: list[StoryGroup]
    omissions: list[StoryOmission]
    pair_decisions: list[StoryPairDecision]
    source_gaps: list[Question]
    research_notes: list[Text]


class OwnedStoryGroupChange(EditorialModel):
    index: int = Field(ge=0)
    expected_sha256: Text
    replacement: StoryGroup | None


class RepairOwnedStory(EditorialModel):
    decision_context_sha256: Text
    base_revision_sha256: Text
    group_changes: list[OwnedStoryGroupChange]
    group_additions: list[StoryGroup]
    omissions_or_null: list[StoryOmission] | None
    pair_decisions_or_null: list[StoryPairDecision] | None
    source_gaps_or_null: list[Question] | None
    research_notes_or_null: list[Text] | None


class InitialOwnedCast(EditorialModel):
    decision_context_sha256: Text
    base_revision_sha256: Text
    rows: list[RosterRowProposal]
    actors: list[CastActorProposal]
    source_coverage_evidence_ids: list[Text]
    source_gaps: list[Text]


class OwnedCastActorChange(EditorialModel):
    index: int = Field(ge=0)
    expected_sha256: Text
    replacement: CastActorProposal | None


class OwnedCastRowChange(EditorialModel):
    index: int = Field(ge=0)
    expected_sha256: Text
    replacement: RosterRowProposal | None


class RepairOwnedCast(EditorialModel):
    decision_context_sha256: Text
    base_revision_sha256: Text
    actor_changes: list[OwnedCastActorChange]
    actor_additions: list[CastActorProposal]
    row_changes: list[OwnedCastRowChange]
    row_additions: list[RosterRowProposal]
    source_coverage_evidence_ids: list[Text] | None
    source_gaps_or_null: list[Text] | None


class OwnedResultAdapter:
    """The initial result is provisional, so the owner may repair any of its rows.

    Index and hash together distinguish duplicate keys without inventing a new
    identity. All replacements commit as one candidate before full validation.
    """

    retain_invalid_structure = True

    def __init__(self, *, owner: str, context: dict[str, Any]) -> None:
        if owner not in {"story", "cast"}:
            raise ValueError("Unknown owned result domain")
        self.owner = owner
        self._focus: set[str] = set()
        self.context_sha256 = digest({"schema_version": "owned_result_context.v1", "owner": owner, "context": context})
        self.wire_model = InitialOwnedStory if owner == "story" else InitialOwnedCast

    def initial_state(self) -> dict[str, Any]:
        return {"initialized": False, "payload": None}

    def wire_model_for(self, state: dict[str, Any]):
        if not state["initialized"]:
            return self.wire_model
        return RepairOwnedStory if self.owner == "story" else RepairOwnedCast

    def assemble(self, state: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(state["payload"])

    def command_reference_keys(self, state: dict[str, Any]) -> set[str]:
        """Expose host-held provisional addresses, never their factual authority."""
        if not state["initialized"]:
            return set()
        payload = state["payload"]
        if self.owner == "story":
            return {key for group in payload["groups"]
                for key in [group["key"], *group["member_quest_keys"],
                    *(entry["route_key"] for entry in group["entries"])]}
        return {row["key"] for row in payload["rows"]} | {row["candidate"]["key"] for row in payload["actors"]}

    @staticmethod
    def _replace(rows, changes, additions):
        if len({change.index for change in changes}) != len(changes):
            raise ValueError("Owned repair repeats a provisional record")
        for change in changes:
            if change.index >= len(rows) or digest(rows[change.index]) != change.expected_sha256:
                raise ValueError("Owned repair has a stale provisional record")
        replacements = {change.index: change.replacement for change in changes}
        return [replacements[index].model_dump(mode="json") if index in replacements else deepcopy(row)
            for index, row in enumerate(rows) if index not in replacements or replacements[index] is not None
            ] + [row.model_dump(mode="json") for row in additions]

    def apply(self, state: dict[str, Any], proposal: Any) -> dict[str, Any]:
        value = proposal.model_dump(mode="json")
        if not state["initialized"]:
            return {"initialized": True, "payload": {key: item for key, item in value.items()
                if key not in {"decision_context_sha256", "base_revision_sha256"}}}
        payload = deepcopy(state["payload"])
        if self.owner == "story":
            payload["groups"] = self._replace(payload["groups"], proposal.group_changes, proposal.group_additions)
        else:
            payload["actors"] = self._replace(payload["actors"], proposal.actor_changes, proposal.actor_additions)
            payload["rows"] = self._replace(payload["rows"], proposal.row_changes, proposal.row_additions)
            if proposal.source_coverage_evidence_ids is not None:
                payload["source_coverage_evidence_ids"] = list(proposal.source_coverage_evidence_ids)
        for name, item in value.items():
            if name.endswith("_or_null") and item is not None:
                payload[name.removesuffix("_or_null")] = item
        return {"initialized": True, "payload": payload}

    def feedback(self, state: dict[str, Any]) -> dict[str, Any]:
        if not state["initialized"]:
            return {"draft_status": "not_started", "instruction": "Submit the complete initial owned result once."}
        payload = state["payload"]
        collections = ("groups",) if self.owner == "story" else ("actors", "rows")
        return {"draft_status": "provisional", "records": {name: [{"index": index,
            "expected_sha256": digest(row), "key": row.get("key", row.get("candidate", {}).get("key"))}
            for index, row in enumerate(payload[name])] for name in collections},
            "instruction": "Repair only affected records by exact index/hash. Every retained row remains provisional; the host revalidates the complete result. Read actual originals before citing them in a replacement."}

    def error_feedback(self, state, previous, error):
        # CandidateValidationError supplies exact keys; no question resolution
        # or source-owner answer is inferred from an error's prose.
        self._focus = set(getattr(error, "candidate_keys", ()))
        return self.feedback(state)

    def handoff_view(self, state):
        payload = state["payload"]
        outline, records = {}, []
        for collection in (("groups",) if self.owner == "story" else ("actors", "rows")):
            outline[collection] = []
            for index, row in enumerate(payload[collection]):
                summary = {"index": index, "expected_sha256": digest(row), "status": "provisional"}
                if collection == "groups":
                    summary.update({key: row[key] for key in ("key", "identity_anchor_quest_key", "member_quest_keys", "disposition")})
                    summary["entries"] = [{key: entry.get(key) for key in ("route_key", "quest_key", "kind", "faction")}
                        for entry in row["entries"]]
                elif collection == "actors":
                    summary.update(key=row["candidate"]["key"], observed_name=row["candidate"]["observed_name"],
                        presence_kind=row["presence_kind"], disclosure=deepcopy(row["disclosure"]),
                        roles=[{key: role[key] for key in ("audience", "relationship")} for role in row["roles"]])
                else:
                    summary.update({key: row[key] for key in ("key", "observed_name", "classification", "actor_keys")})
                outline[collection].append(summary)
                if summary["key"] in self._focus:
                    records.append({"collection": collection, "index": index, "expected_sha256": digest(row), "record": deepcopy(row)})
        outline["questions"] = deepcopy(payload.get("source_gaps", []))
        if self.owner == "story":
            outline["omitted_quest_keys"] = [row["quest_key"] for row in payload["omissions"]]
        return {"outline": outline, "records": records}

    def read_owned_record(self, state, collection, index, expected_sha256):
        allowed = {"groups"} if self.owner == "story" else {"actors", "rows"}
        if collection not in allowed or index < 0 or index >= len(state["payload"][collection]):
            raise ValueError("Owned record read is outside the current provisional result")
        row = state["payload"][collection][index]
        if digest(row) != expected_sha256:
            raise ValueError("Owned record read has a stale revision")
        return {"status": "provisional", "factual_authority": False, "collection": collection,
            "index": index, "expected_sha256": expected_sha256, "record": deepcopy(row)}

    def validate_assembled_references(self, payload, offered, refs):
        from pipeline.research.models import validate_evidence_references, validate_reference_keys

        validate_evidence_references(payload, offered)
        validate_reference_keys(payload, refs)
