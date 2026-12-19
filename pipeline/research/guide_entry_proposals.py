"""Small, owned changes to an already retained story partition.

This only assembles a provisional full payload. Existing entry authorization,
source, partition, beginning, faction and map validators still decide acceptance.
"""
from __future__ import annotations

from collections.abc import Collection
from copy import deepcopy
from typing import Any, cast

from pydantic import Field

from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionContractProblem,
    GuideCorrectionRequest,
    supports_decision_context,
)
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    StoryEntry,
    StoryJoin,
    StoryOmission,
)
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.runtime import canonical_bytes, digest


class EntryReplacement(EditorialModel):
    group_key: Text
    route_key: Text
    expected_entry_sha256: SHA256
    entry: StoryEntry


class EntryAddition(EditorialModel):
    group_key: Text
    expected_entries_sha256: SHA256
    entry: StoryEntry


class EntryGroupUpdate(EditorialModel):
    group_key: Text
    expected_group_sha256: SHA256
    member_quest_keys: list[Text] | None
    evidence_ids: list[Text] | None
    gaps: list[Text] | None
    joins: list[StoryJoin] | None


class EntryQuestionUpdate(EditorialModel):
    expected_question_sha256: SHA256 | None = Field(description="Null only for a new, scoped question.")
    question: Question


class EntryCorrectionProposal(EditorialModel):
    decision_context_sha256: SHA256
    base_revision_sha256: SHA256
    entry_replacements: list[EntryReplacement]
    entry_additions: list[EntryAddition]
    group_updates: list[EntryGroupUpdate]
    omissions_or_null: list[StoryOmission] | None = Field(description="Null preserves the host-held omissions unchanged.")
    question_updates: list[EntryQuestionUpdate]


def entry_question_update_scope(request: GuideCorrectionRequest) -> frozenset[str] | None:
    """Explicit existing question keys narrow page-level question permission.

    Older requests named only routes/quests. Their serialized contract and
    interpretation remain unchanged; no new default field enters old hashes.
    """
    named = frozenset(request.affected_keys) & request.question_revisions.keys()
    return named or None


def validate_entry_question_updates(questions: Collection[Question], *, request: GuideCorrectionRequest) -> None:
    """Keep every out-of-scope assessment at its current qualified revision.

    The story payload can predate an already accepted source-owner assessment.
    Compare with the request's current owner hashes, never that older story.
    Existing continuity checks still protect identities and missing questions.
    """
    scope = entry_question_update_scope(request)
    if scope is None:
        return
    for question in questions:
        if question.key not in scope and request.question_revisions.get(question.key) != digest(question.model_dump(mode="json")):
            raise CorrectionContractProblem("correction_question_update_outside_scope:" + question.key)


def is_retained_source_assessment(question: Question, *, request: GuideCorrectionRequest) -> bool:
    """Recognize an exact already accepted source revision, never a new answer.

    The outer owner preparation authenticates this decision context against the
    sealed imported owner. Both its source collection and effective owner role
    must identify the same complete question object as the request revision.
    """
    if request.kind != "story_group_reconciliation" or not supports_decision_context(request):
        return False
    context = request.decision_context
    if (context.owner != request.owner or context.page_id != request.page_id
            or context.parent_manifest != request.parent_manifest or context.sources != request.sources):
        return False
    revision = digest(question.model_dump(mode="json"))
    if request.question_revisions.get(question.key) != revision:
        return False
    def matches(version: Any) -> bool:
        return (version.key == question.key and version.assessment_role == "entry_source_questions"
                and version.question_sha256 == revision)
    return (any(matches(version) for version in context.owner_question_versions)
            and any(matches(version) for group in context.assessment_sets
                    if group.role == "entry_source_questions" for version in group.questions))


def current_story_baseline(prior: StoryDecisionPayload, questions: Collection[Question], *,
                           request: GuideCorrectionRequest) -> StoryDecisionPayload:
    """Continue lawful source-owner assessments without reviving stale gaps.

    No assessment is inferred or merged here. Use the exact returned question
    object after checking its continuity. A source-free reconciliation may also
    project the exact source revision already bound by its accepted owner context.
    """
    current = {question.key: question for question in questions}
    if len(current) != len(questions):
        raise ValueError("Duplicate current entry question key")
    validate_entry_question_updates(questions, request=request)
    value = prior.model_dump(mode="json")
    permitted = (request.page_id, "questions") in {
        (change.target_key, change.field_name) for change in request.allowed_mutations}
    for index, old in enumerate(prior.source_gaps):
        successor = current.get(old.key)
        if successor is None or successor == old:
            continue
        validate_question_continuity([successor], [old])
        if not permitted and not is_retained_source_assessment(successor, request=request):
            raise ValueError("Updated source assessment requires page questions correction authority")
        value["source_gaps"][index] = successor.model_dump(mode="json")
    result = StoryDecisionPayload.model_validate_json(canonical_bytes(value))
    validate_entry_question_updates(result.source_gaps, request=request)
    return result


class EntryCorrectionAdapter:
    """Typed partition edits; immutable or unauthorized domains have no command."""

    wire_model = EntryCorrectionProposal

    def __init__(self, *, baseline: StoryDecisionPayload, request: GuideCorrectionRequest) -> None:
        self._baseline = baseline.model_dump(mode="json")
        self._request = request
        self._allowed = {(row.target_key, row.field_name) for row in request.allowed_mutations}
        self.context_sha256 = digest({"schema_version": "entry_proposal_context.v1",
            "request_sha256": digest(request.model_dump(mode="json")), "baseline": self._baseline})

    def initial_state(self) -> dict[str, Any]:
        return {"story_decisions": deepcopy(self._baseline)}

    def assemble(self, state: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(state["story_decisions"])

    def apply(self, state: dict[str, Any], proposal: EntryCorrectionProposal) -> dict[str, Any]:
        # Validate every expected revision against the same input snapshot. The
        # caller commits the returned state atomically after structural checks.
        payload = self.assemble(state)
        groups = {group["key"]: group for group in payload["groups"]}
        touched: set[tuple[str, ...]] = set()

        def once(*key: str) -> None:
            if key in touched:
                raise ValueError("Conflicting entry proposal operations: " + "/".join(key))
            touched.add(key)

        def group(key: str, field: str) -> dict[str, Any]:
            if key not in groups or (key, field) not in self._allowed:
                raise ValueError("Entry proposal changes an unauthorized group field: " + key + "/" + field)
            return cast(dict[str, Any], groups[key])

        # All operation guards run before assembling any new payload.
        for replacement in proposal.entry_replacements:
            once("entry", replacement.group_key, replacement.route_key)
            parent = group(replacement.group_key, "entries")
            old = [entry for entry in parent["entries"] if entry["route_key"] == replacement.route_key]
            if len(old) != 1 or digest(old[0]) != replacement.expected_entry_sha256:
                raise ValueError("Entry proposal has a stale or missing route")
            if replacement.entry.route_key != replacement.route_key:
                raise ValueError("Entry replacement cannot rename a retained route")
            if not {replacement.route_key, replacement.entry.quest_key} & set(self._request.affected_keys):
                raise ValueError("Entry proposal changes an unlisted route")
        for addition in proposal.entry_additions:
            once("entry", addition.group_key, addition.entry.route_key)
            parent = group(addition.group_key, "entries")
            if digest(parent["entries"]) != addition.expected_entries_sha256:
                raise ValueError("Entry addition has stale group entries")
            if any(entry["route_key"] == addition.entry.route_key for entry in parent["entries"]):
                raise ValueError("Entry addition duplicates an existing route")
            if not {addition.entry.route_key, addition.entry.quest_key} & set(self._request.affected_keys):
                raise ValueError("Entry addition is outside the listed correction scope")
        for update in proposal.group_updates:
            once("group", update.group_key)
            if update.group_key not in groups or digest(groups[update.group_key]) != update.expected_group_sha256:
                raise ValueError("Entry group update has a stale or missing group")
            fields = {key: value for key, value in update.model_dump(mode="json").items()
                      if key not in {"group_key", "expected_group_sha256"} and value is not None}
            if not fields:
                raise ValueError("Entry group update contains no changes")
            for field in fields:
                group(update.group_key, field)
        if proposal.omissions_or_null is not None and (self._request.page_id, "omissions") not in self._allowed:
            raise ValueError("Entry proposal changes unauthorized omissions")
        questions = {question["key"]: question for question in payload["source_gaps"]}
        if proposal.question_updates and (self._request.page_id, "questions") not in self._allowed:
            raise ValueError("Entry proposal changes unauthorized questions")
        for assessment in proposal.question_updates:
            key = assessment.question.key
            once("question", key)
            scope = entry_question_update_scope(self._request)
            if scope is not None and key not in scope:
                raise CorrectionContractProblem("correction_question_update_outside_scope:" + key)
            prior = questions.get(key)
            if prior is None:
                if assessment.expected_question_sha256 is not None:
                    raise ValueError("New entry question has an unexpected prior revision")
                if not set(assessment.question.affected_keys) & {*self._request.affected_keys, self._request.page_id}:
                    raise ValueError("New entry question is outside the correction scope")
            else:
                if assessment.expected_question_sha256 != digest(prior):
                    raise ValueError("Entry question update has a stale revision")
                validate_question_continuity([assessment.question], [Question.model_validate_json(canonical_bytes(prior))])

        for replacement in proposal.entry_replacements:
            parent = groups[replacement.group_key]
            parent["entries"] = [replacement.entry.model_dump(mode="json") if entry["route_key"] == replacement.route_key else entry
                                 for entry in parent["entries"]]
        for addition in proposal.entry_additions:
            groups[addition.group_key]["entries"].append(addition.entry.model_dump(mode="json"))
        for update in proposal.group_updates:
            for field, value in update.model_dump(mode="json").items():
                if field not in {"group_key", "expected_group_sha256"} and value is not None:
                    groups[update.group_key][field] = value
        if proposal.omissions_or_null is not None:
            payload["omissions"] = [row.model_dump(mode="json") for row in proposal.omissions_or_null]
        for assessment in proposal.question_updates:
            questions[assessment.question.key] = assessment.question.model_dump(mode="json")
        payload["source_gaps"] = list(questions.values())
        validate_entry_question_updates([Question.model_validate_json(canonical_bytes(row)) for row in payload["source_gaps"]],
            request=self._request)
        # Full structural checks now; whole-domain/source guards remain in the
        # owning phase and are run on the assembled complete result each time.
        StoryDecisionPayload.model_validate_json(canonical_bytes(payload))
        return {"story_decisions": payload}

    def feedback(self, state: dict[str, Any]) -> dict[str, Any]:
        payload = state["story_decisions"]
        return {"proposal_schema": "entry_correction_proposal.v1", "groups": [
            {"group_key": group["key"], "group_sha256": digest(group), "entries_sha256": digest(group["entries"]),
             "routes": [{"route_key": entry["route_key"], "entry_sha256": digest(entry)}
                        for entry in group["entries"]]}
            for group in payload["groups"]], "questions": [
            {"key": question["key"], "question_sha256": digest(question)} for question in payload["source_gaps"]]}


def entry_correction_adapter(*, baseline: StoryDecisionPayload, request: GuideCorrectionRequest) -> Any:
    """Select the explicit owned protocol without changing historical commands."""
    if request.kind == "story_group_reconciliation":
        from pipeline.research.guide_story_reconciliation import StoryGroupReconciliationAdapter

        return StoryGroupReconciliationAdapter(baseline=baseline, request=request)
    return EntryCorrectionAdapter(baseline=baseline, request=request)
