"""Roster-owned drafts and small repairs; retained source questions stay in Python."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Annotated, Any, Literal, cast

from pydantic import Field, model_validator

from pipeline.research.guide_cast import RankOnlyCoverageProposal
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.runtime import digest

SHA256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class RosterFloorProposal(EditorialModel):
    observed_name: Text = Field(description=(
        "Use the literal label occurring in the cited original. Do not invent a parenthetical name "
        "to distinguish a form; put its parent identity and form context in reason."
    ))
    classification: Literal["boss", "mini_boss", "participant", "duplicate_form", "incidental_object", "historical", "unresolved"]
    evidence_ids: list[Text] = Field(min_length=1, description=(
        "Identity originals containing this literal observed_name. A source that only describes its role is insufficient; "
        "repeat a classification evidence ID here when that original also contains the name."))
    classification_evidence_ids: list[Text] = Field(min_length=1, description=(
        "Originals supporting the classification/form context. These do not automatically become identity proof; "
        "also put them in evidence_ids when they establish the literal label."))
    reason: Text = Field(description="Explain classification and any form or parent-identity context without changing the source label.")
    rank_only_coverage: RankOnlyCoverageProposal | None = None

    @model_validator(mode="after")
    def rank_only_is_unresolved(self) -> RosterFloorProposal:
        if self.rank_only_coverage is not None and self.classification != "unresolved":
            raise ValueError("Conservative rank-only coverage must preserve unresolved classification")
        return self


class RosterFloorPayload(EditorialModel):
    rows: list[RosterFloorProposal]
    inspected_evidence_ids: list[Text]
    source_coverage_evidence_ids: list[Text]
    questions: list[Question] = Field(description=(
        "New narrowly scoped roster questions, or exact unchanged copies of supplied prior_source_questions. "
        "Keep every field of a retained question identical, including proof, status and next source. "
        "Reference its existing key instead of editing it; source or cast owners handle later factual updates."
    ))

    @model_validator(mode="after")
    def unique_questions(self) -> RosterFloorPayload:
        if len({question.key for question in self.questions}) != len(self.questions):
            raise ValueError("Independent roster floor repeats a source question key")
        return self


class InitialFloor(EditorialModel):
    kind: Literal["initial_floor"]
    rows: list[RosterFloorProposal]
    inspected_evidence_ids: list[Text]
    source_coverage_evidence_ids: list[Text]
    new_questions: list[Question]


class ReplaceFloorRow(EditorialModel):
    kind: Literal["replace_row"]
    row_address: Text
    expected_row_sha256: SHA256
    row: RosterFloorProposal


class AddFloorRow(EditorialModel):
    kind: Literal["add_row"]
    row: RosterFloorProposal


class RemoveFloorRow(EditorialModel):
    kind: Literal["remove_row"]
    row_address: Text
    expected_row_sha256: SHA256


class FloorEvidenceChange(EditorialModel):
    kind: Literal["replace_inspection", "replace_coverage"]
    evidence_ids: list[Text]


class AddFloorQuestion(EditorialModel):
    kind: Literal["add_question"]
    question: Question


class ReplaceFloorQuestion(EditorialModel):
    kind: Literal["replace_question"]
    question_key: Text
    expected_question_sha256: SHA256
    question: Question


class RemoveFloorQuestion(EditorialModel):
    kind: Literal["remove_question"]
    question_key: Text
    expected_question_sha256: SHA256


FloorOperation = Annotated[ReplaceFloorRow | AddFloorRow | RemoveFloorRow | FloorEvidenceChange
    | AddFloorQuestion | ReplaceFloorQuestion | RemoveFloorQuestion, Field(discriminator="kind")]


class CorrectFloor(EditorialModel):
    kind: Literal["correct_floor"]
    operations: list[FloorOperation] = Field(min_length=1)


class RosterFloorSubmission(EditorialModel):
    """Historical union for inspection; live tools expose only the legal state."""
    decision_context_sha256: SHA256
    base_revision_sha256: SHA256
    proposal: Annotated[InitialFloor | CorrectFloor, Field(discriminator="kind")]


class InitialRosterFloorSubmission(EditorialModel):
    decision_context_sha256: SHA256
    base_revision_sha256: SHA256
    proposal: InitialFloor


class CorrectionRosterFloorSubmission(EditorialModel):
    decision_context_sha256: SHA256
    base_revision_sha256: SHA256
    proposal: CorrectFloor


ROSTER_ROW_REPAIR_POLICY = "roster_row_repair.v2"


class ReplaceIdentity(EditorialModel):
    kind: Literal["replace_identity"]
    row_address: Text
    observed_name: Text = Field(description="Literal name in the cited original; no invented form suffix.")
    evidence_ids: list[Text] = Field(min_length=1, description="Actually read originals containing the literal name.")


class RemoveOptional(EditorialModel):
    kind: Literal["remove_optional"]
    row_address: Text
    reason: Text = Field(description="Why this nonrequired draft record should be removed; required coverage remains checked.")


class RepairRows(EditorialModel):
    kind: Literal["repair_rows"]
    repairs: list[Annotated[ReplaceIdentity | RemoveOptional, Field(discriminator="kind")]] = Field(min_length=1)


class RepairRosterRowsSubmission(EditorialModel):
    proposal: RepairRows


class RosterFloorProblem(ValueError):
    """Bounded roster failures that identify the exact draft records to repair."""

    def __init__(self, identity: list[dict[str, Any]], duplicates: list[dict[str, Any]]) -> None:
        # Keep both kinds visible: a duplicate must not hide invalid originals,
        # nor should eight identity errors hide the first duplicate conflict.
        self.violations = [*identity[:7 if duplicates else 8], *duplicates][:8]
        self.total_violations = len(identity) + len(duplicates)
        shown_identity = [item for item in self.violations if item["code"] == "identity_name_missing"]
        shown_duplicates = [item for item in self.violations if item["code"] == "duplicate_source_actor"]
        messages = []
        if identity:
            messages.append("Independent roster name does not occur in its original evidence: " + " | ".join(
                f"row_index={item['row_indices'][0]}; observed_name={item['observed_name']!r}; field=evidence_ids"
                for item in shown_identity) + f"; total_identity_errors={len(identity)}")
        if duplicates:
            messages.append("Independent roster duplicates a source actor row: " + " | ".join(
                f"row_indices={item['row_indices']}; observed_name={item['observed_name']!r}" for item in shown_duplicates))
        super().__init__("; ".join(messages))


class RosterFloorAdapter:
    wire_model = RosterFloorSubmission

    def __init__(self, *, context: dict[str, Any], prior_questions: list[Question]) -> None:
        self.row_repair_policy = context.get("roster_row_repair_policy")
        if self.row_repair_policy not in {None, ROSTER_ROW_REPAIR_POLICY}:
            raise ValueError("Unknown roster row repair policy")
        self._repair_gate: dict[str, str] = {}
        self._repair_revision: str | None = None
        self.prior_questions = [q.model_copy(deep=True) for q in prior_questions]
        self.prior_keys = {q.key for q in self.prior_questions}
        if len(self.prior_keys) != len(self.prior_questions):
            raise ValueError("Roster floor needs unambiguous retained questions")
        self.context_sha256 = digest({"schema_version": "roster_floor_context.v1", "context": context,
                                      "prior_questions": [q.model_dump(mode="json") for q in self.prior_questions]})

    def initial_state(self) -> dict[str, Any]:
        return {"initialized": False, "next_row": 1, "rows": [], "inspected_evidence_ids": [],
                "source_coverage_evidence_ids": [], "new_questions": []}

    def wire_model_for(self, state: dict[str, Any]) -> type[EditorialModel]:
        if self.row_repair_policy and self._repair_gate and self._repair_revision == digest(state):
            return RepairRosterRowsSubmission
        return CorrectionRosterFloorSubmission if state["initialized"] else InitialRosterFloorSubmission

    def bind_host_command(self, state: dict[str, Any], proposal: Any) -> tuple[Any, dict[str, Any] | None]:
        if not isinstance(proposal, RepairRosterRowsSubmission):
            return proposal, None
        if not self.row_repair_policy or self._repair_revision != digest(state) or not self._repair_gate:
            raise ValueError("Roster repair has no current authenticated row failures")
        operations = []
        for repair in proposal.proposal.repairs:
            record = next((row for row in state["rows"] if row["address"] == repair.row_address), None)
            if record is None or self._repair_gate.get(repair.row_address) != digest(record["row"]):
                raise ValueError("Roster repair targets a row outside current identity failures")
            old = record["row"]
            if isinstance(repair, ReplaceIdentity):
                row = {**deepcopy(old), "observed_name": repair.observed_name, "evidence_ids": repair.evidence_ids}
                operations.append(ReplaceFloorRow(kind="replace_row", row_address=repair.row_address,
                    expected_row_sha256=digest(old), row=RosterFloorProposal.model_validate(row)))
            else:
                if old["classification"] not in {"participant", "historical", "incidental_object"} or old.get("rank_only_coverage"):
                    raise ValueError("Focused roster repair cannot remove required or unresolved coverage")
                operations.append(RemoveFloorRow(kind="remove_row", row_address=repair.row_address,
                    expected_row_sha256=digest(old)))
        effective = CorrectionRosterFloorSubmission(decision_context_sha256=self.context_sha256,
            base_revision_sha256=digest(state), proposal=CorrectFloor(kind="correct_floor", operations=operations))
        return effective, {"schema_version": "roster_row_repair_binding.v1",
            "decision_context_sha256": self.context_sha256, "base_revision_sha256": digest(state),
            "row_hashes": {repair.row_address: self._repair_gate[repair.row_address] for repair in proposal.proposal.repairs},
            "effective_arguments_sha256": digest(effective.model_dump(mode="json"))}

    def restore_control_feedback(self, state: dict[str, Any], history: list[dict[str, Any]], *, terminal: str) -> None:
        if not self.row_repair_policy:
            return
        self._repair_gate, self._repair_revision = {}, None
        calls = {item["call_id"] for item in history if item.get("type") == "function_call" and item.get("name") == terminal}
        for item in reversed(history):
            if item.get("type") != "function_call_output" or item.get("call_id") not in calls:
                continue
            output = json.loads(item["output"])
            protocol = output.get("proposal_protocol", {})
            if not protocol.get("identity_row_repair"):
                return
            if (protocol.get("decision_context_sha256") != self.context_sha256
                    or protocol.get("base_revision_sha256") != digest(state)):
                raise ValueError("Roster repair feedback is stale or belongs to a different context")
            marker = protocol["identity_row_repair"]
            if marker.get("policy") != ROSTER_ROW_REPAIR_POLICY:
                raise ValueError("Roster repair feedback policy changed")
            gate = marker["row_hashes"]
            actual = {row["address"]: digest(row["row"]) for row in state["rows"]}
            if not gate or any(actual.get(key) != value for key, value in gate.items()):
                raise ValueError("Roster repair feedback row binding changed")
            self._repair_gate, self._repair_revision = dict(gate), digest(state)
            return

    @staticmethod
    def _add_row(state: dict[str, Any], row: RosterFloorProposal) -> None:
        state["rows"].append({"address": f"draft-row-{state['next_row']:04d}", "row": row.model_dump(mode="json")})
        state["next_row"] += 1

    def apply(self, state: dict[str, Any], proposal: Any) -> dict[str, Any]:
        state = deepcopy(state)
        change = cast(RosterFloorSubmission, proposal).proposal
        if isinstance(change, InitialFloor):
            if state["initialized"]:
                raise ValueError("Roster draft already initialized; submit small corrections")
            state["initialized"] = True
            for row in change.rows:
                self._add_row(state, row)
            state["inspected_evidence_ids"] = list(change.inspected_evidence_ids)
            state["source_coverage_evidence_ids"] = list(change.source_coverage_evidence_ids)
            state["new_questions"] = [q.model_dump(mode="json") for q in change.new_questions]
        else:
            if not state["initialized"]:
                raise ValueError("Submit the initial owned floor before correcting it")
            touched: set[tuple[str, str]] = set()
            for operation in change.operations:
                target = ("row", operation.row_address) if isinstance(operation, (ReplaceFloorRow, RemoveFloorRow)) else (
                    ("question", operation.question.key) if isinstance(operation, AddFloorQuestion) else (
                        ("question", operation.question_key) if isinstance(operation, (ReplaceFloorQuestion, RemoveFloorQuestion))
                        else (operation.kind, "")))
                # Separate additions are lawful; repeated edits to the same address
                # or collection are ambiguous, even if their eventual result agrees.
                if not isinstance(operation, AddFloorRow):
                    if target in touched:
                        raise ValueError("Roster correction repeats or conflicts with an operation target")
                    touched.add(target)
                if isinstance(operation, (ReplaceFloorRow, RemoveFloorRow)):
                    draft_row = next((r for r in state["rows"] if r["address"] == operation.row_address), None)
                    if draft_row is None or digest(draft_row["row"]) != operation.expected_row_sha256:
                        raise ValueError("Roster correction row address or expected revision changed")
                    if isinstance(operation, ReplaceFloorRow):
                        draft_row["row"] = operation.row.model_dump(mode="json")
                    else:
                        state["rows"].remove(draft_row)
                elif isinstance(operation, AddFloorRow):
                    self._add_row(state, operation.row)
                elif isinstance(operation, FloorEvidenceChange):
                    field = "inspected_evidence_ids" if operation.kind == "replace_inspection" else "source_coverage_evidence_ids"
                    state[field] = list(operation.evidence_ids)
                else:
                    key = operation.question.key if isinstance(operation, AddFloorQuestion) else operation.question_key
                    if key in self.prior_keys:
                        raise ValueError("Roster floor cannot edit a prior source question: " + key)
                    current = next((q for q in state["new_questions"] if q["key"] == key), None)
                    if isinstance(operation, AddFloorQuestion):
                        if current is not None:
                            raise ValueError("Roster correction adds an existing question")
                        state["new_questions"].append(operation.question.model_dump(mode="json"))
                    else:
                        if current is None or digest(current) != operation.expected_question_sha256:
                            raise ValueError("Roster correction question address or revision changed")
                        if isinstance(operation, ReplaceFloorQuestion):
                            if operation.question.key != key:
                                raise ValueError("Roster question replacement changes its address")
                            state["new_questions"][state["new_questions"].index(current)] = operation.question.model_dump(mode="json")
                        else:
                            state["new_questions"].remove(current)
        keys = [q["key"] for q in state["new_questions"]]
        if len(set(keys)) != len(keys) or set(keys) & self.prior_keys:
            raise ValueError("New roster questions repeat a new or protected prior key")
        return state

    def assemble(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"rows": [deepcopy(r["row"]) for r in state["rows"]],
                "inspected_evidence_ids": state["inspected_evidence_ids"],
                "source_coverage_evidence_ids": state["source_coverage_evidence_ids"],
                "questions": [*[q.model_dump(mode="json") for q in self.prior_questions], *deepcopy(state["new_questions"])]}

    def feedback(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"initialized": state["initialized"],
            "draft_status": "stored_not_approved" if state["initialized"] else "not_initialized",
            "next_submission": "correct_floor" if state["initialized"] else "initial_floor",
            "instruction": ("The provisional draft is STORED, NOT APPROVED. Use correct_floor to edit these stored records. "
                "To repair an existing row use REPLACE_ROW at its address/hash, or REMOVE_ROW if it is an erroneous copy. "
                "ADD_ROW creates another record and leaves the rejected original in place. Adding a question does not fix a row error."
                if state["initialized"] else "No draft exists. Submit initial_floor once; correct_floor is not enabled."),
            "row_directory": [
            {"row_address": row["address"], "observed_name": row["row"]["observed_name"],
             "row_sha256": digest(row["row"])} for row in state["rows"]],
            "new_question_directory": [{"key": q["key"], "question_sha256": digest(q)} for q in state["new_questions"]]}

    def error_feedback(self, state: dict[str, Any], previous: dict[str, Any], error: Exception) -> dict[str, Any]:
        self._repair_gate, self._repair_revision = {}, None
        feedback = self.feedback(state)
        full = state["initialized"] and not previous["initialized"]
        old_rows = {row["address"]: row["row"] for row in previous["rows"]}
        rows = {row["address"]: row["row"] for row in state["rows"]}
        old_questions = {q["key"]: q for q in previous["new_questions"]}
        questions = {q["key"]: q for q in state["new_questions"]}
        changed = {key for key in rows if rows[key] != old_rows.get(key)}
        failed = set()
        violations = []
        if isinstance(error, RosterFloorProblem):
            for item in error.violations:
                addresses = [state["rows"][index]["address"] for index in item["row_indices"]]
                failed.update(addresses)
                violations.append({key: value for key, value in item.items() if key != "row_indices"}
                                  | {"row_addresses": addresses})
            feedback.update(violations=violations, total_violations=error.total_violations,
                            returned_violations=len(violations))
        if self.row_repair_policy:
            addresses = {address for violation in violations if violation["code"] == "identity_name_missing"
                         for address in violation["row_addresses"]}
            self._repair_gate = {address: digest(rows[address]) for address in addresses}
            if self._repair_gate:
                self._repair_revision = digest(state)
                feedback.update(next_submission="repair_rows", instruction=(
                    "Repair only the identified stored rows with replace_identity or remove_optional. "
                    "Python binds their current revisions. Classification and all other fields remain unchanged. "
                    "Source tools remain available; another row or question cannot repair these records."),
                    identity_row_repair={"policy": ROSTER_ROW_REPAIR_POLICY, "row_hashes": dict(self._repair_gate)})
        feedback["catalogue_scope"] = "full_once" if full else "changed_and_failing_only"
        if not full:
            feedback["row_directory"] = [row for row in feedback["row_directory"] if row["row_address"] in changed | failed]
            feedback["new_question_directory"] = [q for q in feedback["new_question_directory"]
                if questions[q["key"]] != old_questions.get(q["key"])]
        # Replacement takes a complete row, so return the exact failing record
        # beside its address/hash rather than requiring reconstruction from history.
        for row in feedback["row_directory"]:
            if row["row_address"] in failed:
                row["row"] = deepcopy(rows[row["row_address"]])
        feedback["removed_row_addresses"] = sorted(old_rows.keys() - rows.keys())
        feedback["removed_question_keys"] = sorted(old_questions.keys() - questions.keys())
        return feedback
