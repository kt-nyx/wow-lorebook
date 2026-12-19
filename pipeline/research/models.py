"""Editorial payloads and checks against the text the addon actually retains.

Models describe semantic judgments. Artifact versions, IDs, timestamps and input
hashes belong to host-written envelopes, never to a model's reply.
"""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Slot = Literal[
    "identity", "present", "history", "activity", "faction", "location",
    "character", "instance_link", "quest_account",
]
Disposition = Literal["pass", "revise", "blocked"]


class EditorialModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Scope(EditorialModel):
    factions: list[Text]
    representation_refs: list[Text] = Field(description="Exact representation_ref IDs supplied by the host; [] when no narrower representation scope applies.")
    qualification: Text | None


class Constraint(EditorialModel):
    key: Text
    subject: Text
    scope: Scope
    disposition: Literal["established", "ongoing", "protected", "context_only", "unresolved"]
    text: Text
    material: bool
    evidence_ids: list[Text]
    reason: Text

    @model_validator(mode="after")
    def disposition_has_basis(self) -> Self:
        if self.disposition != "unresolved" and not self.evidence_ids:
            raise ValueError("Established/protected/context constraints require source evidence")
        return self


class Question(EditorialModel):
    key: Text
    question: Text
    affected_keys: list[Text] = Field(description="Exact local keys declared in this payload or host-supplied IDs; use subject.id for a whole-page issue, not a type label such as 'depiction'.")
    material: bool
    next_discriminating_source_or_null: Text | None
    status: Literal["open", "resolved", "source_unavailable", "budget_limited"]
    evidence_ids: list[Text]
    resolution_or_null: Text | None

    @model_validator(mode="after")
    def resolved_has_basis(self) -> Self:
        if self.status == "resolved" and (not self.evidence_ids or not self.resolution_or_null):
            raise ValueError("Resolved questions require evidence and a resolution")
        return self


class FindingTarget(EditorialModel):
    kind: Literal[
        "page", "account", "draft_unit", "assertion", "projected_text", "constraint",
        "question", "depiction", "registry_field",
    ]
    key: Text = Field(description="Exact ID of the targeted object, declared locally or supplied by the host; never an invented alias for it.")
    field_or_null: Text | None


class Finding(EditorialModel):
    key: Text
    code: Text
    severity: Literal["material", "minor"] = Field(description="Severity of an actual defect or unresolved issue, not the importance of a successful check. Successful checks belong in entry-basis/constraint/assertion reasons; omit them from findings.")
    targets: list[FindingTarget] = Field(min_length=1)
    evidence_ids: list[Text]
    explanation: Text = Field(description="Explain the actual defect or unresolved issue requiring attention; do not record a successful check here.")
    requested_action: Literal["retrieve", "revise_brief", "rewrite", "omit", "none"]
    next_question_or_null: Text | None


class SafeMaterial(EditorialModel):
    key: Text
    statement: Text
    kind: Literal["public_history", "entry_condition", "early_role"]
    essential: bool
    evidence_ids: list[Text] = Field(min_length=1)
    reason: Text


def _unique(keys: Sequence[str], label: str) -> None:
    if len(set(keys)) != len(keys):
        raise ValueError(f"Duplicate {label} keys")


def _unresolved(constraints: Sequence[Constraint], questions: Sequence[Question]) -> list[str]:
    return [
        *(f"Unresolved material constraint: {item.key}" for item in constraints
          if item.material and item.disposition == "unresolved"),
        *(f"Unresolved material question: {item.key}" for item in questions
          if item.material and item.status != "resolved"),
    ]


class BoundaryCheckPayload(EditorialModel):
    entry_situation: Text
    entry_basis_evidence_ids: list[Text]
    constraints: list[Constraint]
    safe_material_to_retain: list[SafeMaterial]
    open_questions: list[Question]
    findings: list[Finding]
    disposition: Disposition

    @model_validator(mode="after")
    def coherent_pass(self) -> Self:
        _unique([x.key for x in self.constraints] + [x.key for x in self.safe_material_to_retain]
                + [x.key for x in self.open_questions] + [x.key for x in self.findings], "boundary")
        problems = ([] if self.entry_basis_evidence_ids else ["Missing entry_basis_evidence_ids"])
        problems.extend(_unresolved(self.constraints, self.open_questions))
        problems.extend(f"Material finding: {finding.key}" for finding in self.findings if finding.severity == "material")
        if self.disposition == "pass" and problems:
            raise ValueError("Boundary pass requires evidence and no unresolved material issues; " + "; ".join(problems))
        return self


class EntryBasis(EditorialModel):
    representation_evidence_ids: list[Text]
    local_state_evidence_ids: list[Text]
    reason: Text


class Depiction(EditorialModel):
    label: Text
    representation: Text
    local_situation: Text
    status: Literal["supported", "conflicted", "unresolved"]
    evidence_ids: list[Text]
    entry_basis: EntryBasis
    alternative_or_null: Text | None

    @model_validator(mode="after")
    def supported_has_basis(self) -> Self:
        if self.status == "supported" and (
            not self.evidence_ids
            or not self.entry_basis.representation_evidence_ids
            or not self.entry_basis.local_state_evidence_ids
        ):
            raise ValueError("Supported depiction requires representation and local-state evidence")
        return self


class Account(EditorialModel):
    key: Text
    purpose: Text
    premise: Text
    stakes: Text
    scope: Scope
    evidence_ids: list[Text] = Field(min_length=1)
    constraint_keys: list[Text] = Field(description="Exact constraints[].key values declared in this same PageBrief; [] if no specific constraint applies.")
    preferred_slots: list[Slot]
    essential: bool


class Omission(EditorialModel):
    subject: Text
    reason: Text
    essential: bool
    evidence_ids: list[Text]


class PageBriefPayload(EditorialModel):
    depiction: Depiction
    accounts: list[Account]
    constraints: list[Constraint]
    open_questions: list[Question]
    omissions: list[Omission]

    @model_validator(mode="after")
    def local_references(self) -> Self:
        _unique([x.key for x in self.accounts] + [x.key for x in self.constraints]
                + [x.key for x in self.open_questions], "brief")
        constraints = {item.key for item in self.constraints}
        for account in self.accounts:
            if set(account.constraint_keys) - constraints:
                unknown = sorted(set(account.constraint_keys) - constraints)
                raise ValueError(f"Unknown constraint reference in account {account.key}: {', '.join(unknown)}; use constraints[].key from this payload")
        return self


class BriefQuestionDisposition(EditorialModel):
    question_key: Text = Field(description="Exact key of a material open question in the prior brief.")
    action: Literal["supported", "narrowed", "omitted", "unresolved"]
    evidence_ids: list[Text]
    reason: Text = Field(description="Explain the cited answer or the specific precision removed; a narrower/omitted detail stays unknown.")

    @model_validator(mode="after")
    def correction_has_basis(self) -> Self:
        if self.action != "unresolved" and not self.evidence_ids:
            raise ValueError("A supported answer or narrowed/omitted precision requires a cited basis")
        return self


class BriefRepairPayload(EditorialModel):
    """One bounded correction, with an explicit decision about the checked frame."""

    brief: PageBriefPayload
    frame_relation: Literal["compatible", "conflicting", "unresolved"] = Field(
        description="Whether the corrected brief and relied-upon sources remain compatible with the supplied independent boundary. New material contradiction is conflicting/unresolved, never silently compatible."
    )
    reason: Text
    question_dispositions: list[BriefQuestionDisposition]

    @model_validator(mode="after")
    def question_keys_unique(self) -> Self:
        _unique([item.question_key for item in self.question_dispositions], "brief-repair question")
        return self


def validate_brief_repair(repair: BriefRepairPayload, prior: PageBriefPayload) -> None:
    """Require explicit handling of prior material unknowns without inventing answers.

    Semantic support/retention remains an original-source editorial judgment. The
    host checks references, cited bases and that dropped precision stays unknown.
    Account keys may change when an earlier premise was inaccurate.
    """
    required = {question.key for question in prior.open_questions if question.material and question.status != "resolved"}
    if required != {item.question_key for item in repair.question_dispositions}:
        raise ValueError("Brief repair must explicitly dispose of every prior material open question, using its exact key")
    questions = {question.key: question for question in repair.brief.open_questions}
    for item in repair.question_dispositions:
        question = questions.get(item.question_key)
        if item.action == "supported" and question is not None and question.status != "resolved":
            raise ValueError(f"Supported question still marked unanswered: {item.question_key}")
        if item.action in {"narrowed", "omitted"} and (
            question is None or question.material or question.status == "resolved"
            or question.resolution_or_null is not None
        ):
            raise ValueError(f"Narrowed/omitted precision must remain an explicit optional unanswered question: {item.question_key}")
        if item.action == "unresolved" and (
            question is None or not question.material or question.status == "resolved"
        ):
            raise ValueError(f"Unresolved material question must remain blocking: {item.question_key}")


class DraftUnit(EditorialModel):
    key: Text
    slot: Slot
    title_or_null: Text | None
    text: Text
    target_ref_or_null: Text | None = Field(description="null for identity, present, history and activity prose; an exact registered target ID for faction, location, character, instance_link or quest_account cards.")
    account_keys: list[Text] = Field(description="Exact account keys from the supplied reconciled brief; [] for a direct comparison with no brief.")
    evidence_ids: list[Text] = Field(min_length=1)

    @model_validator(mode="after")
    def slot_shape(self) -> Self:
        if self.slot in {"history", "quest_account"}:
            if self.title_or_null is None:
                raise ValueError(f"{self.slot} requires a visible title")
        elif self.slot != "activity" and self.title_or_null is not None:
            raise ValueError(f"{self.slot} requires a null title")
        card = self.slot in {"faction", "location", "character", "instance_link", "quest_account"}
        if card != (self.target_ref_or_null is not None):
            raise ValueError("Card slots require targets; prose slots require null targets")
        return self


class WriterGap(EditorialModel):
    account_key: Text
    reason: Text
    essential_meaning_missing: bool = Field(
        default=True,
        description="True only when the account's essential explanation is absent; false for an unwritten optional detail or finer precision. Unknown factual claims actually written still require source review.",
    )


class EditorialDraftPayload(EditorialModel):
    units: list[DraftUnit]
    writer_gaps: list[WriterGap]

    @model_validator(mode="after")
    def cardinality(self) -> Self:
        _unique([unit.key for unit in self.units], "draft unit")
        for slot in ("identity", "present"):
            if sum(unit.slot == slot for unit in self.units) > 1:
                raise ValueError(f"Duplicate scalar slot: {slot}")
        return self


class AuthoringPayload(BriefRepairPayload):
    """One author decision reconciles the checked frame and writes the guide."""

    draft: EditorialDraftPayload


class Assertion(EditorialModel):
    key: Text
    text_unit_id: Text
    quote: Text
    assertion: Text
    evidence_ids: list[Text]
    occurrence: Literal["before", "during", "after", "timeless", "unknown"]
    timing_immaterial: bool
    support: Literal["supported", "partial", "unsupported", "unresolved"]
    applicability: Literal["applicable", "conflicting", "unknown"]
    disclosure: Literal["safe", "protected", "unresolved"]
    reason: Text

    @model_validator(mode="after")
    def timing_exception_is_scoped(self) -> Self:
        if self.timing_immaterial and self.occurrence != "unknown":
            raise ValueError("timing_immaterial applies only to unknown occurrence")
        return self


class Coverage(EditorialModel):
    obligation_kind: Literal["account", "safe_material"]
    obligation_key: Text
    status: Literal["adequate", "missing", "unresolved"]
    projected_text_unit_ids: list[Text]
    assertion_keys: list[Text]
    reason: Text


def _assertion_resolves(assertion: Assertion) -> bool:
    return (
        assertion.support == "supported" and assertion.applicability == "applicable"
        and assertion.disclosure == "safe" and bool(assertion.evidence_ids)
        and assertion.occurrence != "after"
        and (assertion.occurrence != "unknown" or assertion.timing_immaterial)
    )


class SourceReviewPayload(EditorialModel):
    assertions: list[Assertion]
    findings: list[Finding]
    coverage: list[Coverage]
    coherence: Literal["coherent", "issues"]
    voice: Literal["in_world", "issues"]
    disposition: Disposition

    @model_validator(mode="after")
    def coherent_pass(self) -> Self:
        _unique([x.key for x in self.assertions] + [x.key for x in self.findings], "review")
        _unique([f"{x.obligation_kind}:{x.obligation_key}" for x in self.coverage], "coverage")
        if self.disposition == "pass" and (
            not self.assertions or any(not _assertion_resolves(x) for x in self.assertions)
            or any(f.severity == "material" for f in self.findings)
            or self.coherence != "coherent" or self.voice != "in_world"
        ):
            raise ValueError("Review pass contradicts its factual, coverage or editorial judgments")
        return self


# Short names are semantic payloads too, never host-stamped artifact envelopes.
BoundaryCheck = BoundaryCheckPayload
PageBrief = PageBriefPayload
EditorialDraft = EditorialDraftPayload
SourceReview = SourceReviewPayload


def schema_for_model(model: type[BaseModel]) -> dict[str, Any]:
    """Return a strict function/output schema with required nullable properties."""
    schema = model.model_json_schema()
    draft_schema = schema if model is DraftUnit else schema.get("$defs", {}).get("DraftUnit")
    if draft_schema is not None:
        base = deepcopy(draft_schema)
        props = base["properties"]
        text_title = next(node for node in props["title_or_null"]["anyOf"] if node.get("type") != "null")
        text_target = next(node for node in props["target_ref_or_null"]["anyOf"] if node.get("type") != "null")
        families = [
            (["identity", "present"], {"type": "null"}, {"type": "null"}),
            (["history"], text_title, {"type": "null"}),
            (["activity"], props["title_or_null"], {"type": "null"}),
            (["faction", "location", "character", "instance_link"], {"type": "null"}, text_target),
            (["quest_account"], text_title, text_target),
        ]
        branches = []
        for slots, title, target in families:
            branch = deepcopy(base)
            branch["properties"]["slot"] = {"type": "string", "enum": slots}
            branch["properties"]["title_or_null"] = deepcopy(title)
            branch["properties"]["target_ref_or_null"] = deepcopy(target)
            branches.append(branch)
        draft_schema.clear()
        draft_schema.update(title="DraftUnit", anyOf=branches)

    def strict(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("default", None)
            if "discriminator" in node:
                # Pydantic emits oneOf for tagged unions. The native structured
                # output subset accepts nested anyOf; branch literal tags stay
                # disjoint, and model_validate still enforces the discriminator.
                if "oneOf" not in node or "anyOf" in node:
                    raise ValueError("Unsupported discriminated output schema")
                node["anyOf"] = node.pop("oneOf")
                node.pop("discriminator")
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            for key, value in node.items():
                # These dictionaries contain user-defined names, not schema
                # keywords. A real field/definition may itself be named default.
                if key in {"properties", "$defs", "patternProperties", "dependentSchemas"} and isinstance(value, dict):
                    for child in value.values():
                        strict(child)
                else:
                    strict(value)
        elif isinstance(node, list):
            for value in node:
                strict(value)

    strict(schema)
    return schema


@dataclass(frozen=True)
class ProjectedTextUnit:
    id: str
    field_path: str
    text: str
    draft_unit_key_or_null: str | None
    target_ref_or_null: str | None
    visible: bool


@dataclass(frozen=True)
class AssertionSpan:
    assertion_key: str
    text_unit_id: str
    start: int
    stop: int


@dataclass(frozen=True)
class ReviewAssessment:
    blockers: tuple[str, ...]
    assertion_spans: tuple[AssertionSpan, ...]


def validate_evidence_references(artifact: BaseModel, evidence_ids: set[str]) -> None:
    """Check all nested evidence lists against the host's offered evidence IDs."""
    errors: list[str] = []

    def check(value: Any, path: str = "") -> None:
        if isinstance(value, BaseModel):
            for name in type(value).model_fields:
                child = getattr(value, name)
                child_path = path + "/" + name
                if name.endswith("evidence_ids"):
                    # A validated partial repair may use null to retain its
                    # previous list. It introduces no new references here;
                    # the assembled result is still checked in full.
                    if child is None:
                        continue
                    errors.extend(f"{child_path}/{index}: {eid}" for index, eid in enumerate(child)
                                  if eid not in evidence_ids)
                else:
                    check(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                check(child, path + "/" + str(index))
    check(artifact)
    if errors:
        raise ValueError("Unknown evidence IDs: " + "; ".join(errors))


def validate_reference_keys(artifact: BaseModel, registered_keys: set[str]) -> None:
    """Resolve semantic links against local keys and the host's offered handles.

    Include page, representation, registry target, source/evidence and projected
    text handles in ``registered_keys`` as appropriate for this model operation.
    The host remains responsible for which handles this operation may access.
    """
    local: set[str] = set()

    def models(value: Any) -> list[BaseModel]:
        if isinstance(value, BaseModel):
            return [value, *(child for name in type(value).model_fields
                             for child in models(getattr(value, name)))]
        if isinstance(value, list):
            return [child for item in value for child in models(item)]
        return []

    nodes = models(artifact)
    for node in nodes:
        if not isinstance(node, FindingTarget) and hasattr(node, "key"):
            local.add(node.key)
    known = registered_keys | local
    many = {"constraint_keys", "account_keys", "affected_keys", "representation_refs",
            "projected_text_unit_ids", "assertion_keys"}
    single = {"target_ref_or_null", "text_unit_id", "account_key", "obligation_key"}
    for node in nodes:
        for name in type(node).model_fields:
            value = getattr(node, name)
            refs = value if name in many else ([value] if name in single and value is not None else [])
            if isinstance(node, FindingTarget) and name == "key":
                refs = [value]
            if unknown := set(refs) - known:
                raise ValueError(f"Unknown {name} references: {', '.join(sorted(unknown))}")


def assess_source_review(
    review: SourceReviewPayload, *, text_units: Sequence[ProjectedTextUnit],
    brief: PageBriefPayload, boundary: BoundaryCheckPayload, evidence_ids: set[str],
) -> ReviewAssessment:
    """Validate references/spans and compute failures, even for a revise result.

    Quote offsets count Unicode code points in the exact retained field. Coverage
    counts visible fields only; metadata retained for possible future display is
    still audited. Semantic truth remains the source-reading reviewer's task.
    """
    validate_evidence_references(review, evidence_ids)
    _unique([unit.id for unit in text_units], "projected text unit")
    texts = {unit.id: unit for unit in text_units}
    assertions = {item.key: item for item in review.assertions}
    spans: list[AssertionSpan] = []
    audited: set[str] = set()
    accepted_spans: dict[str, list[tuple[int, int]]] = {}
    blockers: list[str] = []
    for assertion in review.assertions:
        if assertion.text_unit_id not in texts:
            raise ValueError(f"Unknown projected text unit: {assertion.text_unit_id}")
        text = texts[assertion.text_unit_id].text
        start = text.find(assertion.quote)
        if start < 0 or text.find(assertion.quote, start + 1) >= 0:
            raise ValueError(f"Assertion quote must match exactly once: {assertion.key}")
        spans.append(AssertionSpan(assertion.key, assertion.text_unit_id, start, start + len(assertion.quote)))
        if _assertion_resolves(assertion):
            audited.add(assertion.text_unit_id)
            accepted_spans.setdefault(assertion.text_unit_id, []).append((start, start + len(assertion.quote)))
        else:
            blockers.append(f"Unresolved factual assertion: {assertion.key}")
    blockers.extend(f"Unaudited projected text: {key}" for key in texts if key not in audited)
    for text_id in texts:
        if text_id not in audited:
            continue
        text = texts[text_id].text
        cursor = 0
        uncovered = False
        for start, stop in sorted(accepted_spans[text_id]):
            if any(not char.isspace() for char in text[cursor:start]):
                uncovered = True
            cursor = max(cursor, stop)
        if uncovered or any(not char.isspace() for char in text[cursor:]):
            blockers.append(f"Unaudited projected text span: {text_id}")
    obligations = {
        **{("account", x.key): x.essential for x in brief.accounts},
        **{("safe_material", x.key): x.essential for x in boundary.safe_material_to_retain},
    }
    covered: set[tuple[str, str]] = set()
    for coverage in review.coverage:
        key = (coverage.obligation_kind, coverage.obligation_key)
        if key not in obligations:
            raise ValueError(f"Unknown coverage obligation: {key}")
        if set(coverage.projected_text_unit_ids) - texts.keys():
            raise ValueError(f"Unknown coverage text units: {coverage.obligation_key}")
        if set(coverage.assertion_keys) - assertions.keys():
            raise ValueError(f"Unknown coverage assertions: {coverage.obligation_key}")
        visible = {key for key in coverage.projected_text_unit_ids if texts[key].visible}
        cited = [assertions[key] for key in coverage.assertion_keys]
        if coverage.status == "adequate" and visible and cited and all(
            _assertion_resolves(item) and item.text_unit_id in visible for item in cited
        ):
            covered.add(key)
        elif coverage.status == "adequate":
            blockers.append(f"Coverage lacks resolving visible assertions: {coverage.obligation_key}")
    blockers.extend(f"Missing essential coverage: {kind}:{key}" for (kind, key), essential
                    in obligations.items() if essential and (kind, key) not in covered)
    blockers.extend(f"Material review finding: {item.key}" for item in review.findings
                    if item.severity == "material")
    if review.coherence != "coherent" or review.voice != "in_world":
        blockers.append("Review coherence or voice failed")
    if review.disposition != "pass":
        blockers.append(f"Review disposition: {review.disposition}")
    return ReviewAssessment(tuple(blockers), tuple(spans))


def validate_source_review(
    review: SourceReviewPayload, *, text_units: Sequence[ProjectedTextUnit],
    brief: PageBriefPayload, boundary: BoundaryCheckPayload, evidence_ids: set[str],
) -> ReviewAssessment:
    result = assess_source_review(review, text_units=text_units, brief=brief,
                                  boundary=boundary, evidence_ids=evidence_ids)
    if review.disposition == "pass" and result.blockers:
        raise ValueError("Invalid review pass: " + "; ".join(result.blockers))
    return result


def validate_review_submission(
    review: SourceReviewPayload, *, text_units: Sequence[ProjectedTextUnit],
    brief: PageBriefPayload, boundary: BoundaryCheckPayload, evidence_ids: set[str],
) -> None:
    """Return incomplete audit records to their editor, not the prose writer.

    Negative judgments count as having examined a span, never as accepting it.
    The existing resolving-only acceptance predicate remains unchanged. A blocked
    editor may stop with an explicitly partial audit rather than invent judgments.
    """
    assessment = validate_source_review(review, text_units=text_units, brief=brief,
                                        boundary=boundary, evidence_ids=evidence_ids)
    if review.disposition == "blocked":
        return
    missing: list[str] = []
    for unit in text_units:
        cursor = 0
        for span in sorted((span for span in assessment.assertion_spans if span.text_unit_id == unit.id),
                           key=lambda span: (span.start, span.stop)):
            if any(not char.isspace() for char in unit.text[cursor:span.start]):
                missing.append(unit.id)
                break
            cursor = max(cursor, span.stop)
        else:
            if any(not char.isspace() for char in unit.text[cursor:]):
                missing.append(unit.id)
    obligations = {("account", item.key) for item in brief.accounts if item.essential}
    obligations |= {("safe_material", item.key) for item in boundary.safe_material_to_retain if item.essential}
    judged = {(item.obligation_kind, item.obligation_key) for item in review.coverage}
    if missing or obligations - judged:
        raise ValueError("Incomplete review record; editor must judge all retained text and essential coverage: "
                         + ", ".join(missing + [f"{kind}:{key}" for kind, key in sorted(obligations - judged)]))


@dataclass(frozen=True)
class Completeness:
    complete: bool
    blockers: tuple[str, ...]


def compute_completeness(
    *, brief: PageBriefPayload, boundary: BoundaryCheckPayload,
    draft: EditorialDraftPayload, review: SourceReviewPayload,
    text_units: Sequence[ProjectedTextUnit], evidence_ids: set[str],
    boundary_current: bool, boundary_reconciled: bool, host_checks_passed: bool,
    prior_evidence_ids: set[str] | None = None,
) -> Completeness:
    """Derive readiness from content plus explicit host-owned integrity checks.

    ``host_checks_passed`` means evidence resolution, registry metadata, public
    schema, navigation, slot survival and receipt hashes were actually checked by
    the caller. This content helper cannot establish those external facts.
    """
    # Earlier artifacts were validated in their own conversations. An editor
    # need not receive unused optional research merely to keep that history
    # valid. Its assertions and every displayed draft reference still require
    # original evidence actually supplied to this editor.
    for artifact in (brief, boundary):
        validate_evidence_references(artifact, evidence_ids if prior_evidence_ids is None else prior_evidence_ids)
    validate_evidence_references(draft, evidence_ids)
    accounts = {account.key: account for account in brief.accounts}
    for unit in draft.units:
        if set(unit.account_keys) - accounts.keys():
            raise ValueError(f"Unknown account reference in draft unit: {unit.key}")
    for gap in draft.writer_gaps:
        if gap.account_key not in accounts:
            raise ValueError(f"Unknown writer-gap account: {gap.account_key}")
    assessment = assess_source_review(review, text_units=text_units, brief=brief,
                                      boundary=boundary, evidence_ids=evidence_ids)
    blockers = list(assessment.blockers)
    if brief.depiction.status != "supported":
        blockers.append("Depiction is not supported")
    if boundary.disposition != "pass" or not boundary_current or not boundary_reconciled:
        blockers.append("Independent boundary is not current, passed and reconciled")
    blockers.extend(_unresolved(brief.constraints, brief.open_questions))
    blockers.extend(_unresolved(boundary.constraints, boundary.open_questions))
    blockers.extend(f"Essential omission: {item.subject}" for item in brief.omissions if item.essential)
    blockers.extend(f"Essential writer gap: {gap.account_key}" for gap in draft.writer_gaps
                    if accounts[gap.account_key].essential and gap.essential_meaning_missing)
    for slot in ("identity", "present"):
        units = [unit for unit in draft.units if unit.slot == slot]
        if len(units) != 1 or not any(
            text.visible and text.text.strip() and text.draft_unit_key_or_null == units[0].key
            for text in text_units
        ):
            blockers.append(f"Missing visible core prose: {slot}")
    if not host_checks_passed:
        blockers.append("Host evidence/registry/schema/navigation/projection/hash checks failed")
    return Completeness(not blockers, tuple(dict.fromkeys(blockers)))
