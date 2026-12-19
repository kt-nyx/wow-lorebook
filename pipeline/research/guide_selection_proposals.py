"""Small selection-owned updates over an authenticated, protected predecessor.

The model may reassess changed questions and affected section coverage. Existing
choices remain host-held; this does not grant their source handles to new claims.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict
from typing import Any, Literal

from pydantic import BaseModel, Field

from pipeline.research.guide_correction_contracts import SHA256, GuideArtifactBinding
from pipeline.research.guide_entries import SelectionCoverage, SelectionProposal
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.models import (
    EditorialModel,
    Question,
    validate_evidence_references,
    validate_reference_keys,
)
from pipeline.research.runtime import digest


def validate_selection_command_references(command: BaseModel, history: list[dict[str, Any]]) -> None:
    """Each native command may cite only its own actual earlier input prefix."""
    import json

    from pipeline.research.guide_delivery import history_original_records
    from pipeline.research.stage import _offered

    refs: set[str] = set()
    for item in history:
        value = (item.get("content") if item.get("role") == "user" else
                 item.get("output") if item.get("type") == "function_call_output" else None)
        if value is not None:
            refs.update(_offered(json.loads(value) if isinstance(value, str) else value)[2])
    validate_evidence_references(command, set(history_original_records(history)))
    validate_reference_keys(command, refs)


class SelectionPredecessor(EditorialModel):
    proposal: GuideArtifactBinding
    entries: GuideArtifactBinding
    selection: GuideArtifactBinding


class SelectionQuestionUpdate(EditorialModel):
    expected_selection_question_sha256: SHA256 | None
    expected_entry_question_sha256: SHA256
    question: Question


class SelectionCoverageUpdate(EditorialModel):
    expected_coverage_sha256: SHA256
    coverage: SelectionCoverage


class SelectorQuestionUpdate(EditorialModel):
    expected_question_sha256: SHA256
    question: Question


class SelectorQuestionScope(EditorialModel):
    question_revisions: dict[str, SHA256] = Field(min_length=1)
    coverage_revisions: dict[str, SHA256] = Field(min_length=1)


def selector_question_scope(baseline: SelectionProposal, entries: Any) -> SelectorQuestionScope | None:
    """Only existing selector-owned map-proof questions can reopen here."""
    source_keys = {question.key for question in entries.source_questions}
    resolved = {key for key, value in entries.map_resolutions.items() if value.status == "resolved"}
    questions = {question.key: digest(question.model_dump(mode="json")) for question in baseline.questions
        if question.key not in source_keys and question.status == "open" and question.material
        and question.affected_keys and set(question.affected_keys) <= resolved}
    coverage = {row.section: digest(row.model_dump(mode="json")) for row in baseline.coverage
        if row.section == "story_invitations" and not row.complete}
    return SelectorQuestionScope(question_revisions=questions, coverage_revisions=coverage) if questions and coverage else None


class SelectionReconsideration(EditorialModel):
    target_kind: Literal["landmark", "character", "section"]
    target_key: str
    reason: str
    evidence_ids: list[str] = Field(min_length=1)


class SelectionContinuationProposal(EditorialModel):
    decision_context_sha256: SHA256
    base_revision_sha256: SHA256
    question_updates: list[SelectionQuestionUpdate]
    coverage_updates: list[SelectionCoverageUpdate]
    reconsideration_requests: list[SelectionReconsideration] = Field(default_factory=list)


class SelectorQuestionContinuationProposal(SelectionContinuationProposal):
    selector_question_updates: list[SelectorQuestionUpdate]


def selection_choice_inputs(basis: Any, entries: Any, children: Sequence[Any]) -> dict[str, Any]:
    """Only the typed inputs on which selection choices actually depend."""
    return {
        "subject": asdict(basis.metadata),
        "candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
        "opening": basis.boundary.model_dump(mode="json"),
        "depiction": basis.brief.depiction.model_dump(mode="json"),
        "cast": entries.cast.model_dump(mode="json") if entries.cast else None,
        "children": [asdict(child) for child in children],
        "story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
        "maps": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()},
        "story_groups": ([group.model_dump(mode="json") for group in entries.story_decisions.groups]
                         if entries.story_decisions else None),
    }


def selection_reuse_sections(before: Mapping[str, Any], after: Mapping[str, Any]) -> frozenset[str] | None:
    """Return affected coverage, or require a genuinely fresh selection owner."""
    fixed = set(before) - {"story_cards", "maps", "story_groups"}
    if set(before) != set(after) or any(before[key] != after[key] for key in fixed):
        return None
    if before["story_groups"] != after["story_groups"]:
        old_groups, new_groups = before["story_groups"], after["story_groups"]
        if not isinstance(old_groups, list) or not isinstance(new_groups, list) or len(old_groups) != len(new_groups):
            return None
        for old, new in zip(old_groups, new_groups, strict=True):
            if not isinstance(old, dict) or not isinstance(new, dict):
                return None
            # Only the entry owner fields may change without potentially
            # changing which landmarks carry the region's significant stories.
            ignored = {"entries", "evidence_ids", "gaps"}
            if {key: value for key, value in old.items() if key not in ignored} != {
                    key: value for key, value in new.items() if key not in ignored}:
                return None
    return (frozenset({"story_invitations"}) if any(before[key] != after[key]
        for key in ("story_cards", "maps", "story_groups")) else frozenset())


def selection_source_question_updates(prior_entry_questions: Collection[Question],
        current_entry_questions: Collection[Question], prior_selection_questions: Collection[Question]) -> dict[str, Question]:
    """Prefer an actually advanced source owner, not whichever question is resolved."""
    previous = {question.key: question for question in prior_entry_questions}
    selected = {question.key for question in prior_selection_questions}
    return {question.key: question for question in current_entry_questions
        if question.key in selected and previous.get(question.key) != question}


def validate_selection_source_precedence(questions: Collection[Question], updates: Mapping[str, Question]) -> None:
    """Selection can explain an updated assessment, but cannot undo its disposition."""
    current = {question.key: question for question in questions}
    for key, source in updates.items():
        if key not in current or current[key].status != source.status:
            raise ValueError(f"Selection question {key} must retain the latest accepted source-owner status "
                f"{source.status!r}; the earlier selection assessment is historical. "
                "Contrary evidence requires source-owner reconsideration, not copying an older disposition.")


class SelectionContinuationAdapter:
    wire_model = SelectionContinuationProposal

    def __init__(self, *, baseline: SelectionProposal, prior_entry_questions: Collection[Question],
                 current_entry_questions: Collection[Question], editable_sections: Collection[str],
                 authority_context: Mapping[str, Any],
                 reconciliation_scope: SelectorQuestionScope | None = None) -> None:
        self._baseline = baseline.model_dump(mode="json")
        self._prior_entries = {question.key: question for question in prior_entry_questions}
        self._current = {question.key: question for question in current_entry_questions}
        self._selected = {question.key: question for question in baseline.questions}
        self.source_question_updates = selection_source_question_updates(prior_entry_questions,
            current_entry_questions, baseline.questions)
        if len(self._current) != len(tuple(current_entry_questions)):
            raise ValueError("Duplicate current selection question")
        self.editable_questions = frozenset(key for key, question in self._current.items()
            if self._prior_entries.get(key) != question or key not in self._selected)
        self.selector_questions = frozenset(reconciliation_scope.question_revisions if reconciliation_scope else ())
        if reconciliation_scope is not None:
            if any(key not in self._selected or key in self._current
                    or digest(self._selected[key].model_dump(mode="json")) != expected
                    for key, expected in reconciliation_scope.question_revisions.items()):
                raise ValueError("Selector question reconciliation predecessor changed")
            coverage = {row.section: row for row in baseline.coverage}
            if any(key not in coverage or digest(coverage[key].model_dump(mode="json")) != expected
                    for key, expected in reconciliation_scope.coverage_revisions.items()):
                raise ValueError("Selector coverage reconciliation predecessor changed")
            self._current.update({key: self._selected[key] for key in self.selector_questions})
            self.editable_questions |= self.selector_questions
            self.wire_model = SelectorQuestionContinuationProposal
        self.editable_sections = frozenset(editable_sections)
        if self.editable_sections - {row.section for row in baseline.coverage}:
            raise ValueError("Selection continuation invented an applicable section")
        self.context_sha256 = digest({"schema_version": "selection_continuation_context.v1",
            "authority": dict(authority_context), "baseline": self._baseline,
            "entry_questions": [question.model_dump(mode="json") for question in self._current.values()],
            "editable_sections": sorted(self.editable_sections)})

    def initial_state(self) -> dict[str, Any]:
        state = {"proposal": deepcopy(self._baseline), "reviewed_questions": [], "reviewed_sections": [],
                 "reconsideration_requests": []}
        self._last_state = deepcopy(state)
        return state

    def assemble(self, state: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(state["proposal"])

    def apply(self, state: dict[str, Any], command: SelectionContinuationProposal) -> dict[str, Any]:
        payload = state["proposal"]
        known = {"landmark": {row["candidate_id"] for row in self._baseline["landmarks"]},
                 "character": {row["actor_id"] for row in self._baseline["characters"]},
                 "section": {row["section"] for row in self._baseline["coverage"]}}
        for request in command.reconsideration_requests:
            if request.target_key not in known[request.target_kind]:
                raise ValueError("Reconsideration does not name an existing protected selection")
            state["reconsideration_requests"].append(request.model_dump(mode="json"))
        questions = {question["key"]: question for question in payload["questions"]}
        seen: set[str] = set()
        selector_updates = getattr(command, "selector_question_updates", ())
        if any(update.question.key in self.selector_questions for update in command.question_updates):
            raise ValueError("Selector-owned assessment requires its exact selector update")
        if any(update.question.key not in self.selector_questions for update in selector_updates):
            raise ValueError("Selector question update is outside its owned scope")
        updates = [*command.question_updates, *(SelectionQuestionUpdate(
            expected_selection_question_sha256=update.expected_question_sha256,
            expected_entry_question_sha256=update.expected_question_sha256, question=update.question)
            for update in selector_updates)]
        for update in updates:
            key = update.question.key
            if key in seen or key not in self.editable_questions:
                raise ValueError("Selection question update is duplicate or outside its owned scope")
            seen.add(key)
            old = questions.get(key)
            if ((digest(old) if old is not None else None) != update.expected_selection_question_sha256
                    or digest(self._current[key].model_dump(mode="json")) != update.expected_entry_question_sha256):
                raise ValueError("Selection question predecessor changed")
            predecessors = [self._current[key]]
            if old is not None:
                predecessors.append(Question.model_validate(old))
            validate_question_continuity([update.question], predecessors)
            validate_selection_source_precedence([update.question],
                {key: self.source_question_updates[key]} if key in self.source_question_updates else {})
            questions[key] = update.question.model_dump(mode="json")
        payload["questions"] = list(questions.values())
        state["reviewed_questions"] = sorted(set(state["reviewed_questions"]) | seen)
        coverage = {row["section"]: row for row in payload["coverage"]}
        seen_sections: set[str] = set()
        for coverage_update in command.coverage_updates:
            section = coverage_update.coverage.section
            if section in seen_sections or section not in self.editable_sections:
                raise ValueError("Selection coverage update is duplicate or outside its owned scope")
            seen_sections.add(section)
            if digest(coverage[section]) != coverage_update.expected_coverage_sha256:
                raise ValueError("Selection coverage predecessor changed")
            coverage[section] = coverage_update.coverage.model_dump(mode="json")
        payload["coverage"] = list(coverage.values())
        state["reviewed_sections"] = sorted(set(state["reviewed_sections"]) | seen_sections)
        self._last_state = deepcopy(state)
        return state

    def feedback(self, state: dict[str, Any]) -> dict[str, Any]:
        current = {row["key"]: row for row in state["proposal"]["questions"]}
        coverage = {row["section"]: row for row in state["proposal"]["coverage"]}
        return {"selection_questions": [{"selection": current.get(key),
            **({"current_selector_question": self._current[key].model_dump(mode="json")}
               if key in self.selector_questions else {"current_entry": self._current[key].model_dump(mode="json")}),
            "expected_selection_question_sha256": digest(current[key]) if key in current else None,
            "expected_entry_question_sha256": digest(self._current[key].model_dump(mode="json"))}
            for key in sorted(self.editable_questions)],
            "affected_coverage": [{"coverage": coverage[key], "expected_coverage_sha256": digest(coverage[key])}
                for key in sorted(self.editable_sections)],
            "remaining_question_keys": sorted(self.editable_questions - set(state["reviewed_questions"])),
            "remaining_sections": sorted(self.editable_sections - set(state["reviewed_sections"])),
            "reconsideration_requests": deepcopy(state["reconsideration_requests"]),
            "latest_source_question_assessments": [question.model_dump(mode="json")
                for question in self.source_question_updates.values()],
            "instruction": "Reconcile only these records against both saved assessments. Preserve original proof; explain an actual assessment rather than mechanically unioning IDs. All other selection choices and assessments are protected."}

    def validate_assembled_references(self, payload: SelectionProposal, offered: set[str], refs: set[str]) -> None:
        """Retain exact sealed fields; new owned records need current delivery."""
        blocked = bool(self._last_state["reconsideration_requests"])
        value = payload.model_dump(mode="json")
        for key in ("landmarks", "characters"):
            if value[key] != self._baseline[key]:
                raise ValueError("Selection continuation changed a protected choice")
        questions = {row.key: row for row in payload.questions}
        expected_keys = self._selected.keys() | self._current.keys()
        if (questions.keys() - expected_keys or self._selected.keys() - questions.keys()
                or not blocked and questions.keys() != expected_keys):
            raise ValueError("Selection continuation dropped or invented a question")
        for key, previous in self._selected.items():
            if key not in self.editable_questions and questions[key] != previous:
                raise ValueError("Selection continuation changed a protected assessment")
        checked_questions = set(self._last_state["reviewed_questions"]) if blocked else self.editable_questions
        for key in checked_questions:
            predecessors = [self._current[key]] + ([self._selected[key]] if key in self._selected else [])
            validate_question_continuity([questions[key]], predecessors)
            validate_selection_source_precedence([questions[key]],
                {key: self.source_question_updates[key]} if key in self.source_question_updates else {})
            validate_evidence_references(questions[key], offered)
            validate_reference_keys(questions[key], refs)
        coverage = {row.section: row for row in payload.coverage}
        previous_coverage = {row.section: row for row in SelectionProposal.model_validate(self._baseline).coverage}
        if coverage.keys() != previous_coverage.keys():
            raise ValueError("Selection continuation changed the applicable sections")
        for key, prior_coverage in previous_coverage.items():
            if key not in self.editable_sections and coverage[key] != prior_coverage:
                raise ValueError("Selection continuation changed protected coverage")
            if key in self.editable_sections and (not blocked or key in self._last_state["reviewed_sections"]):
                validate_evidence_references(coverage[key], offered)
                validate_reference_keys(coverage[key], refs)
        if blocked:
            from pipeline.research.proposals import ProposalReconsiderationRequired

            for raw in self._last_state["reconsideration_requests"]:
                request = SelectionReconsideration.model_validate(raw)
                validate_evidence_references(request, offered)
                validate_reference_keys(request, refs)
            raise ProposalReconsiderationRequired("Protected choices need a separately scoped selection decision")
        self.validate_review_complete(self._last_state)

    def validate_review_complete(self, state: Mapping[str, Any]) -> None:
        if (self.editable_questions - set(state["reviewed_questions"])
                or self.editable_sections - set(state["reviewed_sections"])):
            raise ValueError("Selection continuation has not assessed every owned change")
