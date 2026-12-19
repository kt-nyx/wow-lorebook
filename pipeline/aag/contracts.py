"""Public task and private records for the fresh At-a-Glance workflow.

The task intentionally cannot contain story dossiers or approved note packages.
Source-reading judgments are retained as model judgments, never page captures.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from pipeline.aag.prompts import DEFAULT_PURPOSE_POLICY
from pipeline.research.runtime import digest

SHA = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Verdict = Literal["pass", "fail", "not_evaluable", "not_applicable"]
Role = Literal["author", "reader", "checker", "adjudicator"]
AagState = Literal["ready", "needs_revision", "blocked", "execution_failed", "interrupted_unknown"]


class AagModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AagTrialSelection(AagModel):
    """Explicit frozen opt-in shared by the guide and isolated AAG routes."""
    schema_version: Literal["aag_editorial_alignment_trial.v1"] = "aag_editorial_alignment_trial.v1"
    purpose_policy: Literal["aag_web_author.v11", "aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14"]
    web_execution_profile: Literal["aag_web_execution.v2"] = "aag_web_execution.v2"


class AagSubject(AagModel):
    id: Annotated[str, Field(pattern=r"^(?:zone|instance)-[a-z0-9]+(?:-[a-z0-9]+)*$")]
    name: Text
    kind: Literal["zone", "instance"]

    @model_validator(mode="after")
    def matching_kind(self) -> Self:
        if not self.id.startswith(self.kind + "-"):
            raise ValueError("AAG subject ID and kind disagree")
        return self


class AagDepiction(AagModel):
    id: Text
    label: Text
    status: Literal["confirmed", "unresolved"] = "confirmed"


class AagTask(AagModel):
    schema_version: Literal["aag_web_task.v1"] = "aag_web_task.v1"
    subject: AagSubject
    depiction: AagDepiction
    identity_urls: list[str] = Field(default_factory=list)
    locale: Literal["enUS"] = "enUS"
    purpose_policy: Text = DEFAULT_PURPOSE_POLICY
    source_policy: Literal["general_web.v1"] = "general_web.v1"

    @field_validator("identity_urls")
    @classmethod
    def valid_urls(cls, values: list[str]) -> list[str]:
        for value in values:
            if urlsplit(value).scheme not in {"http", "https"} or not urlsplit(value).netloc:
                raise ValueError("Identity aids must be public web URLs")
        return values

    @field_validator("purpose_policy")
    @classmethod
    def known_policy(cls, value: str) -> str:
        from pipeline.aag.prompts import policy_record
        policy_record(value)
        return value

    @property
    def task_sha256(self) -> str:
        return digest(self.model_dump(mode="json"))


class AagSafetyContext(AagModel):
    schema_version: Literal["aag_web_safety_context.v1"] = "aag_web_safety_context.v1"
    subject_id: Text
    depiction_id: Text
    status: Literal["minimal", "resolved"] = "minimal"
    local_opening: str | None = None
    constraints: list[str] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    origin: dict[str, Any] = Field(default_factory=dict)
    previous_context_sha256: SHA | None = None

    @classmethod
    def minimal_for(cls, task: AagTask) -> AagSafetyContext:
        return cls(subject_id=task.subject.id, depiction_id=task.depiction.id,
                   origin={"kind": "minimal_task", "task_sha256": task.task_sha256})

    @property
    def context_sha256(self) -> str:
        return digest(self.model_dump(mode="json"))

    def check_task(self, task: AagTask) -> None:
        if (self.subject_id, self.depiction_id) != (task.subject.id, task.depiction.id):
            raise ValueError("AAG safety context belongs to a different subject or depiction")


class AagReportedSource(AagModel):
    url: Text
    title: str = ""
    support: Text
    limitations: str = ""

    @field_validator("url")
    @classmethod
    def web_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or any(c.isspace() for c in value):
            raise ValueError("Source references must be public web URLs")
        return value


class AagDispute(AagModel):
    finding_id: Text
    reason: Text
    support_urls: list[str] = Field(default_factory=list)


class AagCandidate(AagModel):
    schema_version: Literal["aag_web_candidate.v1"] = "aag_web_candidate.v1"
    text: Text | None
    source_account: list[AagReportedSource] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    disputed_findings: list[AagDispute] = Field(default_factory=list)

    @model_validator(mode="after")
    def null_has_gap(self) -> Self:
        if self.text is None and not any(item.strip() for item in self.uncertainties):
            raise ValueError("A null AAG candidate requires an explicit blocking gap")
        return self

    @property
    def candidate_sha256(self) -> str:
        return digest(self.model_dump(mode="json"))


class AagCriterion(AagModel):
    state: Verdict
    explanation: Text
    visible_quote: str
    correction: str | None = None


class AagReaderCriteria(AagModel):
    picture: AagCriterion
    focus: AagCriterion
    flow_brevity: AagCriterion


class AagReaderAssessment(AagModel):
    schema_version: Literal["aag_web_reader_assessment.v1"] = "aag_web_reader_assessment.v1"
    visible_impression: Text
    criteria: AagReaderCriteria
    optional_polish: list[str] = Field(default_factory=list)


class AagFactCriteria(AagModel):
    factual_support: AagCriterion
    depiction_scope: AagCriterion
    local_spoilers: AagCriterion
    in_world: AagCriterion


class AagFactAssessment(AagModel):
    schema_version: Literal["aag_web_fact_assessment.v1"] = "aag_web_fact_assessment.v1"
    criteria: AagFactCriteria
    source_account: list[AagReportedSource] = Field(default_factory=list)
    applicability_reason: Text
    uncertainties: list[str] = Field(default_factory=list)


class AagReaderGrade(AagModel):
    grade: Literal["below_standard", "meets_standard", "strong", "not_evaluable"]
    visible_quote: Text
    explanation: Text
    required_change: str | None = None

    @model_validator(mode="after")
    def necessary_change(self) -> Self:
        blocking = self.grade in {"below_standard", "not_evaluable"}
        if blocking != bool((self.required_change or "").strip()):
            raise ValueError("Only below-standard or unevaluable grades require a nonempty change")
        return self

    @property
    def state(self) -> Verdict:
        if self.grade == "below_standard":
            return "fail"
        return "not_evaluable" if self.grade == "not_evaluable" else "pass"


class AagReaderCriteriaV2(AagModel):
    picture: AagReaderGrade
    focus: AagReaderGrade
    flow_brevity: AagReaderGrade


class AagReaderAssessmentV2(AagModel):
    schema_version: Literal["aag_web_reader_assessment.v2"] = "aag_web_reader_assessment.v2"
    visible_impression: Text
    criteria: AagReaderCriteriaV2
    optional_polish: list[str] = Field(default_factory=list)


class AagSourceCriterionV2(AagModel):
    state: Verdict
    explanation: Text
    visible_quote: str
    checked_claim: Text
    evidence_basis: Literal["direct_source", "grounded_inference", "visible_text", "insufficient", "conflicting"]
    required_constraint: str | None = None

    @model_validator(mode="after")
    def necessary_constraint(self) -> Self:
        blocking = self.state in {"fail", "not_evaluable"}
        if blocking != bool((self.required_constraint or "").strip()):
            raise ValueError("Only blocking source findings require a nonempty factual constraint")
        return self


class AagFactCriteriaV2(AagModel):
    factual_support: AagSourceCriterionV2
    depiction_scope: AagSourceCriterionV2
    local_spoilers: AagSourceCriterionV2
    in_world: AagSourceCriterionV2
    representative_scope: AagSourceCriterionV2


class AagFactAssessmentV2(AagModel):
    schema_version: Literal["aag_web_fact_assessment.v2"] = "aag_web_fact_assessment.v2"
    criteria: AagFactCriteriaV2
    source_account: list[AagReportedSource] = Field(default_factory=list)
    applicability_reason: Text
    uncertainties: list[str] = Field(default_factory=list)


ReaderAssessment = Annotated[AagReaderAssessment | AagReaderAssessmentV2, Field(discriminator="schema_version")]
FactAssessment = Annotated[AagFactAssessment | AagFactAssessmentV2, Field(discriminator="schema_version")]
Assessment = ReaderAssessment | FactAssessment


def reader_assessment_type(policy: str) -> type[AagReaderAssessment] | type[AagReaderAssessmentV2]:
    from pipeline.aag.prompts import policy_record
    policy_record(policy)
    return AagReaderAssessmentV2 if policy in {"aag_gazetteer.v1", "aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14", "aag_image_author.v1"} else AagReaderAssessment


def fact_assessment_type(policy: str) -> type[AagFactAssessment] | type[AagFactAssessmentV2]:
    if policy == "aag_gazetteer.v1":
        from pipeline.aag.gazetteer_review import Facts
        return Facts
    from pipeline.aag.prompts import policy_record
    policy_record(policy)
    return AagFactAssessmentV2 if policy in {"aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14", "aag_image_author.v1"} else AagFactAssessment


class AagAdjudication(AagModel):
    schema_version: Literal["aag_web_adjudication.v1"] = "aag_web_adjudication.v1"
    finding_id: Text
    decision: Literal["uphold", "reject", "unresolved"]
    explanation: Text
    positive_requirement_reason: str | None = None
    source_account: list[AagReportedSource] = Field(default_factory=list)

    @model_validator(mode="after")
    def rejection_establishes_requirement(self) -> Self:
        if self.decision == "reject" and not (self.positive_requirement_reason or "").strip():
            raise ValueError("Rejecting a finding requires positive support for the criterion")
        return self


class AagOperation(AagModel):
    operation_id: Text
    role: Role
    request_fingerprint: SHA
    receipt_path: Text
    receipt_sha256: SHA
    payload_sha256: SHA
    instructions_sha256: SHA
    output_schema_sha256: SHA
    value_sha256: SHA
    usage: dict[str, int]
    source_events: list[dict[str, Any]] = Field(default_factory=list)
    protocol_feedback: str | None = None


class AagRound(AagModel):
    candidate_id: Text
    number: int = Field(ge=0, le=2)
    candidate: AagCandidate
    author_operation: AagOperation
    reader: ReaderAssessment | None = None
    reader_operation: AagOperation | None = None
    factual: FactAssessment | None = None
    checker_operation: AagOperation | None = None
    checker_input_sha256: SHA | None = None
    safety_context_sha256: SHA
    adjudications: list[AagAdjudication] = Field(default_factory=list)
    adjudication_operations: list[AagOperation] = Field(default_factory=list)
    owner_feedback: list[str] = Field(default_factory=list)


class AagExecutionConfig(AagModel):
    schema_version: Literal["aag_web_limits.v1"] = "aag_web_limits.v1"
    deadline_seconds: int = Field(default=5400, ge=1)
    session_timeout_seconds: int = Field(default=1800, ge=1)
    web_reservation_tokens: int = Field(default=500_000, ge=1)
    reader_reservation_tokens: int = Field(default=60_000, ge=1)
    max_reported_or_reserved_tokens: int = Field(default=6_000_000, ge=1)
    max_executions: int = Field(default=13, ge=1, le=13)
    max_corrections: int = Field(default=2, ge=0, le=2)


class AagImageSelection(AagModel):
    """Explicit image-only execution opt-in, separate from editorial trials."""
    schema_version: Literal["aag_image_selection.v1"] = "aag_image_selection.v1"
    purpose_policy: Literal["aag_image_author.v1"] = "aag_image_author.v1"


class AagImageExecutionConfig(AagExecutionConfig):
    """Caption lifetime only; collection has separately bound stage limits."""
    schema_version: Literal["aag_image_limits.v1"] = "aag_image_limits.v1"
    deadline_seconds: int = Field(default=2700, ge=1)
    session_timeout_seconds: int = Field(default=300, ge=1)
    web_reservation_tokens: int = Field(default=2_500_000, ge=1)
    max_executions: int = Field(default=9, ge=3, le=13)
    max_corrections: int = Field(default=1, ge=0, le=1)


class AagOwnerReturn(AagModel):
    id: SHA
    result_sha256: SHA
    feedback: list[Text]
    round: int = Field(ge=1, le=3)


class AagParentBinding(AagModel):
    origin: Literal["saved_aag_owner_return"] = "saved_aag_owner_return"
    result_path: Text
    result_sha256: SHA
    task_execution_id: Text
    run_id: Text
    campaign_id: Text
    feedback: list[Text]


class AagWebResult(AagModel):
    schema_version: Literal["aag_web_result.v1"] = "aag_web_result.v1"
    task: AagTask
    safety_context: AagSafetyContext
    task_sha256: SHA
    safety_context_sha256: SHA
    task_execution_id: Text
    run_id: Text
    campaign_id: Text
    run_dir: Text
    execution_config: AagExecutionConfig
    client_profiles: dict[str, dict[str, Any]]
    policy_sha256: SHA
    implementation_sha256: SHA
    started_at: float
    deadline: float
    state: AagState
    rounds: list[AagRound]
    latest_candidate_id: str | None
    last_verified_candidate_id: str | None
    executions_started: list[str]
    protocol_repairs: dict[str, int]
    adjudications_used: int = Field(default=0, ge=0, le=1)
    owner_returns: list[AagOwnerReturn] = Field(default_factory=list)
    failure: str | None = None
    result_sha256: SHA
    initial_parent: AagParentBinding | None = None

    @model_serializer(mode="wrap")
    def stable_recorded_v1(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        value: dict[str, Any] = handler(self)
        if self.initial_parent is None:
            # Initial v1 runs predate this explicit correction-only extension.
            # Their serialized bytes/digest retain the exact original shape.
            value.pop("initial_parent", None)
        return value

    @property
    def latest_round(self) -> AagRound | None:
        return next((item for item in reversed(self.rounds) if item.candidate_id == self.latest_candidate_id), None)

    @property
    def text(self) -> str | None:
        row = self.latest_round
        return row.candidate.text if row is not None else None

    @property
    def page_id(self) -> str:
        return self.task.subject.id

    @property
    def ready(self) -> bool:
        return self.state == "ready"


def native_schema(model: type[AagModel]) -> dict[str, Any]:
    """Require nullable/defaulted fields explicitly in the native final JSON."""
    value: dict[str, Any] = json.loads(json.dumps(model.model_json_schema()))

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            item.pop("default", None)
            if item.get("type") == "object" and "properties" in item:
                item["required"] = list(item["properties"])
                item["additionalProperties"] = False
            for nested in item.values():
                visit(nested)
        elif isinstance(item, list):
            for nested in item:
                visit(nested)

    visit(value)
    return value


def checked_result_digest(value: AagWebResult | dict[str, Any]) -> str:
    content = value.model_dump(mode="json") if isinstance(value, AagWebResult) else dict(value)
    content.pop("result_sha256", None)
    return digest(content)
