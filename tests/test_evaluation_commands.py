"""CLI offline boundaries, annotations and exact calibration scoring."""

import json
from hashlib import sha256
from pathlib import Path

from typer.testing import CliRunner

from pipeline.evaluation.commands import app
from pipeline.evaluation.models import AnnotationRecord, record_digest
from pipeline.evaluation.store import create_only
from pipeline.research.captures import canonical_bytes
from tests.test_evaluation_reporting import make_case, make_collection, make_result

runner = CliRunner()


def invoke(*args):
    return runner.invoke(app, list(args))


def test_offline_cli_import_report_inspect_compare_do_not_load_client(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Offline command constructed model client")

    monkeypatch.setattr("pipeline.ai.codex_research_client.CodexResearchClient.__init__", denied)
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "guide-report.json").write_text(
        json.dumps({"schema_version": "unknown", "pages": {"zone": {}}})
    )
    collection_dir = tmp_path / "collection"
    response = invoke("import", "--archive", str(archive), "--collection-dir", str(collection_dir))
    assert response.exit_code == 0, response.output
    assert json.loads(response.output)["planned_cases"] == 1
    response = invoke("inspect", "--collection-dir", str(collection_dir))
    assert response.exit_code == 0, response.output
    assert "unsupported_report_route" not in response.output
    assert "raw_payload" not in response.output
    response = invoke("report", "--collection-dir", str(collection_dir))
    assert response.exit_code == 0, response.output
    assert Path(json.loads(response.output)["paths"]["html"]).exists()
    cases = [make_case("a"), make_case("b", text="Another grove.")]
    make_collection(tmp_path / "synthetic", cases)
    response = invoke(
        "compare",
        "--collection-dir",
        str(tmp_path / "synthetic"),
        "--collection-id",
        "test",
        "--left-case",
        "a",
        "--right-case",
        "b",
        "--left-view",
        cases[0].views[0].key,
        "--right-view",
        cases[1].views[0].key,
    )
    assert response.exit_code == 0, response.output
    assert Path(json.loads(response.output)["paths"]["private_mapping"]).exists()


def test_annotation_roundtrip_preserves_machine_grade_and_conflicts(tmp_path):
    case = make_case()
    store, _ = make_collection(tmp_path, [case])
    result = make_result(case)
    original = store.put_result(result).read_bytes()
    args = (
        "adjudicate",
        "--collection-dir",
        str(tmp_path),
        "--collection-id",
        "test",
        "--case-id",
        case.case_id,
        "--result-id",
        result.result_id,
        "--annotation-id",
        "synthetic-agent-example",
        "--author",
        "test-agent",
        "--author-kind",
        "agent",
        "--decision",
        "unresolved",
        "--reason",
        "Synthetic offline roundtrip only.",
    )
    response = invoke(*args)
    assert response.exit_code == 0, response.output
    assert invoke(*args).exit_code == 0
    annotation = store.get_annotation("synthetic-agent-example")
    assert annotation.result_sha256 == record_digest(result) and annotation.author_kind == "agent"
    conflict = invoke(*args[:-1], "Changed reasoning.")
    assert conflict.exit_code == 1
    assert store.put_result(result).read_bytes() == original
    assert "Changed reasoning" not in conflict.output


def test_cli_errors_do_not_print_private_exception(tmp_path):
    response = invoke("report", "--collection-dir", str(tmp_path / "PRIVATE-PATH"))
    assert response.exit_code == 1
    assert json.loads(response.output) == {"status": "error", "error_code": "review_command_failed"}


def test_calibration_import_and_missing_scores_stay_in_denominator(tmp_path):
    response = invoke("calibration-import", "--collection-dir", str(tmp_path))
    assert response.exit_code == 0, response.output
    imported_count = json.loads(response.output)["planned_cases"]
    fingerprints = {
        name: sha256((tmp_path / "restricted/calibration" / name).read_bytes()).hexdigest()
        for name in ("hashes.json", "labels.json")
    }
    create_only(
        tmp_path / "evaluations/chosen/evaluation-manifest.json",
        canonical_bytes(
            {
                "run_id": "review-chosen",
                "binding": {
                    "config": {"evaluation_id": "chosen"},
                    "plan": [],
                    "calibration_fingerprints": fingerprints,
                },
            }
        ),
    )
    response = invoke(
        "calibrate-score",
        "--collection-dir",
        str(tmp_path),
        "--evaluation-id",
        "chosen",
        "--view",
        "view-unknown-concealed",
    )
    assert response.exit_code == 0, response.output
    score = json.loads(response.output)
    assert score["counts"]["distinct_cases"] == imported_count
    assert score["counts"]["expected_judgments"] == score["counts"]["missing_or_invalid"]
    assert score["counts"]["missed_defects"] == 0
    assert Path(score["private_path"]).parent.name == "restricted"


def test_evaluate_requires_explicit_cases_and_views():
    response = invoke(
        "evaluate", "--collection-dir", "unused", "--evaluation-id", "id", "--campaign", "campaign"
    )
    assert response.exit_code != 0
    assert "--case" in response.output


def test_calibration_annotations_follow_their_criterion_findings_only(tmp_path):
    case = make_case()
    store, _ = make_collection(tmp_path, [case])
    item = {
        "case_id": case.case_id,
        "view": "historical/historical-v1/" + case.views[0].key,
        "role": "newcomer",
    }
    result = make_result(case, "review-notes-" + record_digest(item)[:40]).model_copy(
        update={
            "finding_ids": ("first-finding", "second-finding"),
            "payload": {
                "criteria": [
                    {
                        "criterion": "causal_story",
                        "state": "fail",
                        "finding_ids": ["first-finding"],
                    },
                    {
                        "criterion": "introductions",
                        "state": "fail",
                        "finding_ids": ["second-finding"],
                    },
                ],
                "findings": [
                    {"id": "first-finding", "materiality": "material"},
                    {"id": "second-finding", "materiality": "material"},
                ],
            },
        }
    )
    result_path = store.put_result(result)
    original = result_path.read_bytes()
    labels = {
        "schema_version": "review_calibration_labels.v1",
        "version": "annotation-test-v1",
        "author_kind": "agent",
        "labels": [
            {
                "case_id": case.case_id,
                "criterion": criterion,
                "expected_state": "pass",
                "expected_materiality": None,
                "rule": "Synthetic test rule",
                "rationale": "Synthetic test label",
            }
            for criterion in ("causal_story", "introductions")
        ],
    }
    for name, value in (("labels.json", labels), ("hashes.json", {"test": "synthetic"})):
        create_only(tmp_path / "restricted/calibration" / name, canonical_bytes(value))
    fingerprints = {
        name: sha256((tmp_path / "restricted/calibration" / name).read_bytes()).hexdigest()
        for name in ("hashes.json", "labels.json")
    }
    create_only(
        tmp_path / "evaluations/notes/evaluation-manifest.json",
        canonical_bytes(
            {
                "run_id": "review-notes",
                "binding": {
                    "config": {"evaluation_id": "notes"},
                    "plan": [item],
                    "calibration_fingerprints": fingerprints,
                },
            }
        ),
    )

    def score():
        response = invoke(
            "calibrate-score",
            "--collection-dir",
            str(tmp_path),
            "--collection-id",
            "test",
            "--evaluation-id",
            "notes",
            "--view",
            case.views[0].key,
        )
        assert response.exit_code == 0, response.output
        output = json.loads(response.output)
        return json.loads(Path(output["private_path"]).read_bytes())

    before = score()
    for identity, finding_id, decision in (
        ("finding-note", "first-finding", "rejected"),
        ("result-note", None, "unresolved"),
    ):
        store.put_annotation(
            AnnotationRecord(
                annotation_id=identity,
                case_id=case.case_id,
                case_sha256=case.digest,
                result_id=result.result_id,
                result_sha256=record_digest(result),
                finding_id=finding_id,
                author="test-agent",
                author_kind="agent",
                created_at=result.created_at,
                decision=decision,
                reason="Synthetic annotation targeting test.",
            )
        )
    after = score()
    examples = {example["criterion"]: example for example in after["examples"]}
    assert sorted(examples["causal_story"]["annotation_dispositions"]) == ["rejected", "unresolved"]
    assert examples["introductions"]["annotation_dispositions"] == ["unresolved"]
    assert after["counts"] == before["counts"]
    assert all(example["reported"] == "fail" for example in after["examples"])
    assert result_path.read_bytes() == original
    assert before["evaluation_binding"]["annotations"] == []
    assert after["evaluation_binding"]["annotations"] == [
        {"annotation_id": identity, "sha256": record_digest(store.get_annotation(identity))}
        for identity in ("finding-note", "result-note")
    ]


def test_calibration_report_binds_exact_evaluation_and_repeats_create_only(tmp_path):
    case = make_case()
    store, _ = make_collection(tmp_path, [case])
    labels = {
        "schema_version": "review_calibration_labels.v1",
        "version": "provenance-test-v1",
        "author_kind": "agent",
        "labels": [
            {
                "case_id": case.case_id,
                "criterion": "causal_story",
                "expected_state": "pass",
                "expected_materiality": None,
                "rule": "Synthetic test rule",
                "rationale": "Synthetic test label",
            }
        ],
    }
    for name, value in (("labels.json", labels), ("hashes.json", {"test": "synthetic"})):
        create_only(tmp_path / "restricted/calibration" / name, canonical_bytes(value))
    fingerprints = {
        name: sha256((tmp_path / "restricted/calibration" / name).read_bytes()).hexdigest()
        for name in ("hashes.json", "labels.json")
    }
    plan_item = {
        "case_id": case.case_id,
        "view": "historical/historical-v1/" + case.views[0].key,
        "role": "newcomer",
    }
    legacy_path = tmp_path / "reports/restricted/calibration-legacy.json"
    legacy_bytes = canonical_bytes(
        {"schema_version": "calibration_diagnostics.v1", "counts": {"historical": 1}}
    )
    create_only(legacy_path, legacy_bytes)
    outputs = []
    for evaluation_id in ("alpha", "beta"):
        result = make_result(
            case,
            "review-" + evaluation_id + "-" + record_digest(plan_item)[:40],
            criteria=[{"criterion": "causal_story", "state": "pass", "finding_ids": []}],
        )
        store.put_result(result)
        manifest_bytes = canonical_bytes(
            {
                "run_id": "review-" + evaluation_id,
                "binding": {
                    "config": {"evaluation_id": evaluation_id},
                    "plan": [plan_item],
                    "calibration_fingerprints": fingerprints,
                },
            }
        )
        create_only(
            tmp_path / "evaluations" / evaluation_id / "evaluation-manifest.json", manifest_bytes
        )
        args = (
            "calibrate-score",
            "--collection-dir",
            str(tmp_path),
            "--collection-id",
            "test",
            "--evaluation-id",
            evaluation_id,
            "--view",
            case.views[0].key,
        )
        response = invoke(*args)
        assert response.exit_code == 0, response.output
        output = json.loads(response.output)
        report_path = Path(output["private_path"])
        original = report_path.read_bytes()
        report = json.loads(original)
        assert report["schema_version"] == "scoped_calibration_diagnostics.v1"
        assert report["evaluation_binding"] == {
            "evaluation_id": evaluation_id,
            "run_id": "review-" + evaluation_id,
            "manifest_sha256": sha256(manifest_bytes).hexdigest(),
            "view_selector": case.views[0].key,
            "results": [{"result_id": result.result_id, "sha256": record_digest(result)}],
            "annotations": [],
        }
        repeated = invoke(*args)
        assert repeated.exit_code == 0 and json.loads(repeated.output)["private_path"] == str(
            report_path
        )
        assert report_path.read_bytes() == original
        outputs.append((report_path, report))
    assert outputs[0][0] != outputs[1][0]
    assert outputs[0][1]["counts"] == outputs[1][1]["counts"]
    assert outputs[0][1]["examples"] == outputs[1][1]["examples"]
    assert legacy_path.read_bytes() == legacy_bytes
