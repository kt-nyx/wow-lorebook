"""Small frozen fictional diagnostics, with labels separate from model inputs.

Counts describe these examples only. They are not measured population accuracy
and agent-derived product-rule labels do not represent owner acceptance.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field

from pipeline.contracts.guide_v2 import ViewContext
from pipeline.evaluation.models import (
    CaseRecord,
    CompletionAxes,
    OriginalEvidence,
    ReviewModel,
    Text,
    ViewSnapshot,
    record_digest,
)
from pipeline.evaluation.rubric import Criterion, State, visible_fields

DEFAULT_SUITE = Path(__file__).resolve().parents[2] / "evaluation" / "guide-review"


class FictionalExcerpt(ReviewModel):
    id: Text
    family_id: Text | None = None
    source: Text
    visible: Text
    opening: Text


class FictionalCases(ReviewModel):
    schema_version: Literal["fictional_review_cases.v1"]
    version: Text
    cases: list[FictionalExcerpt] = Field(min_length=1)


class CalibrationLabel(ReviewModel):
    case_id: Text
    family_id: Text | None = None
    criterion: Criterion
    expected_state: Literal["pass", "fail", "not_evaluable"]
    expected_materiality: Literal["material", "minor", "optional", "unverified"] | None
    rule: Text
    rationale: Text


class CalibrationLabels(ReviewModel):
    schema_version: Literal["review_calibration_labels.v1"]
    version: Text
    author_kind: Literal["agent", "editor"]
    labels: list[CalibrationLabel] = Field(min_length=1)


class CalibrationObservation(ReviewModel):
    case_id: Text
    criterion: Criterion
    # Missing/invalid responses are absent grades, never semantic missed defects.
    machine_state: State | None
    machine_materiality: Literal["material", "minor", "optional", "unverified"] | None = None
    supported_state: State | None = None
    assessment_reason: str | None = None
    annotation_dispositions: list[str] = Field(default_factory=list)


def load_calibration_suite(directory: str | Path = DEFAULT_SUITE) -> tuple[tuple[CaseRecord, ...], CalibrationLabels, dict[str, str]]:
    root = Path(directory)
    case_bytes = (root / "fictional-cases.v1.json").read_bytes()
    label_bytes = (root / "fictional-labels.v1.json").read_bytes()
    fixture = FictionalCases.model_validate_json(case_bytes)
    labels = CalibrationLabels.model_validate_json(label_bytes)
    ids = [case.id for case in fixture.cases]
    label_ids = [(label.case_id, label.criterion) for label in labels.labels]
    if len(set(ids)) != len(ids) or len(set(label_ids)) != len(label_ids):
        raise ValueError("Calibration case/label membership must be unique")
    if set(ids) != {label.case_id for label in labels.labels}:
        raise ValueError("Every frozen fictional case needs a label and vice versa")
    cases = []
    for excerpt in fixture.cases:
        display = {"history_sections": [{"body": {"text": excerpt.visible}}]}
        view = ViewSnapshot(
            key="view-unknown-concealed", context=ViewContext(), display=display,
            display_sha256=record_digest(display), markdown=excerpt.visible,
            markdown_sha256=sha256(excerpt.visible.encode()).hexdigest(),
            variant_id="fictional-excerpt-v1", representation_status="matched",
        )
        view = view.model_copy(update={"authored_fields": visible_fields(view)})
        cases.append(CaseRecord(
            case_id=excerpt.id, family_id=excerpt.family_id or excerpt.id,
            page_id="fictional-" + (excerpt.family_id or excerpt.id), classification="fictional_calibration",
            archive_id="fictional-v1", route="fictional_calibration", scope="focused_excerpt",
            views=(view,), evidence=(OriginalEvidence(
                id="original-1", kind="synthetic", text=excerpt.source,
                text_sha256=sha256(excerpt.source.encode()).hexdigest(), verification="synthetic_fixture",
            ),), completion=CompletionAxes(manuscript="present", representation="matched"),
            private_metadata={"opening_frame": {"text": excerpt.opening, "qualification": "synthetic_fixture"}},
            provenance={"fixture_version": fixture.version},
        ))
    hashes = {"cases_sha256": sha256(case_bytes).hexdigest(), "labels_sha256": sha256(label_bytes).hexdigest(),
              "membership_sha256": record_digest([case.digest for case in cases])}
    return tuple(cases), labels, hashes


def score_calibration(labels: CalibrationLabels, observations: list[CalibrationObservation]) -> dict:
    """Keep reported grades, supported disagreements and annotations separate."""
    expected = {(item.case_id, item.criterion): item for item in labels.labels}
    actual = {(item.case_id, item.criterion): item for item in observations}
    if len(actual) != len(observations) or actual.keys() - expected.keys():
        raise ValueError("Select one observation per frozen case/criterion; no unknown labels")
    counts = {
        "expected_judgments": len(expected),
        "distinct_cases": len({key[0] for key in expected}),
        "distinct_case_families": len({label.family_id or label.case_id for label in expected.values()}),
        "expected_defects": sum(item.expected_state == "fail" for item in expected.values()),
        "expected_acceptable": sum(item.expected_state == "pass" for item in expected.values()),
        "missing_or_invalid": 0, "evaluable_applicable": 0, "false_blocks": 0, "missed_defects": 0,
        "severity_disagreements": 0, "state_disagreements": 0, "supported_assessment_disagreements": 0,
    }
    examples = []
    for key, label in expected.items():
        observation = actual.get(key)
        state = observation.machine_state if observation else None
        issues = []
        if state is None:
            counts["missing_or_invalid"] += 1
            issues.append("missing_or_invalid")
        else:
            if state in {"pass", "fail"}:
                counts["evaluable_applicable"] += 1
            if state != label.expected_state:
                counts["state_disagreements"] += 1
                issues.append("state_disagreement")
            if label.expected_state == "pass" and state == "fail":
                counts["false_blocks"] += 1
                issues.append("false_block")
            if label.expected_state == "fail" and state == "pass":
                counts["missed_defects"] += 1
                issues.append("missed_defect")
            if (state == "fail" and label.expected_state == "fail" and observation is not None
                    and observation.machine_materiality != label.expected_materiality):
                counts["severity_disagreements"] += 1
                issues.append("severity_disagreement")
            if observation is not None and observation.supported_state is not None and observation.supported_state != state:
                counts["supported_assessment_disagreements"] += 1
                issues.append("supported_assessment_disagreement")
        if issues:
            examples.append({"case_id": label.case_id, "criterion": label.criterion,
                             "expected": label.expected_state, "reported": state, "issues": issues,
                             "supported": observation.supported_state if observation else None,
                             "assessment_reason": observation.assessment_reason if observation else None,
                             "annotation_dispositions": observation.annotation_dispositions if observation else [],
                             "recommended_action": "inspect assessment against frozen evidence" if state is not None else "complete or diagnose missing assessment"})
    return {"schema_version": "calibration_diagnostics.v1", "label_version": labels.version,
            "label_author_kind": labels.author_kind, "labels_sha256": record_digest(labels),
            "counts": counts, "examples": examples,
            "limitation": "Small fictional diagnostic set; agent/editor labels, not owner acceptance or statistical generalization."}


def write_calibration_summary(path: str | Path, labels: CalibrationLabels,
                              observations: list[CalibrationObservation]) -> Path:
    from pipeline.evaluation.store import create_only

    destination = Path(path)
    create_only(destination, (json.dumps(score_calibration(labels, observations), ensure_ascii=False,
                                         sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return destination
