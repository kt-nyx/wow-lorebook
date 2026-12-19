"""Frozen review execution uses scripted native receipts, never live inference."""

from __future__ import annotations

import base64
import json
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import BaseModel
from test_codex_research_client import Runner, _client
from test_evaluation_native_wire import new_wire_fixture
from test_evaluation_rubric import assessor, finding, intent, reader

from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.evaluation import execution
from pipeline.evaluation.calibration import load_calibration_suite
from pipeline.evaluation.models import CaseRecord, CollectionRecord, CompletionAxes, record_digest
from pipeline.evaluation.quote_catalog import CitationRole, build_citation_catalog
from pipeline.evaluation.response_schema import build_response_schema
from pipeline.evaluation.rubric import ROLE_MODELS
from pipeline.evaluation.store import CaseStore
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, canonical_bytes


class ScriptedRunner(Runner):
    def __init__(self, responses: list[dict[str, Any]], *, timeout: bool = False) -> None:
        super().__init__(timeout=timeout)
        self.responses = responses

    def __call__(self, arguments: list[str], **kwargs: Any) -> Any:
        if "exec" in arguments:
            assert len(self.dispatches) < len(self.responses), "Unplanned native dispatch"
            self.action = {"name": "submit_json", "arguments": self.responses[len(self.dispatches)]}
        return super().__call__(arguments, **kwargs)


def _payload(role: str, case: CaseRecord) -> dict[str, Any]:
    value = {"source_intent": intent, "newcomer": reader, "source_assessor": assessor}[role](case)
    canonical = dict(cast(type[BaseModel], ROLE_MODELS[role]).model_validate(value).model_dump(mode="json"))
    return new_wire_fixture(role, canonical, case)


def setup_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                    responses: list[dict[str, Any]] | None = None,
                    *, timeout: bool = False, include_missing: bool = False) -> dict[str, Any]:
    case = next(item for item in load_calibration_suite()[0] if item.case_id == "cultural-meaning")
    cases = [case]
    if include_missing:
        cases.append(CaseRecord(case_id="missing", family_id="missing", archive_id="fixture",
            classification="fictional_calibration", route="fictional_calibration",
            completion=CompletionAxes(manuscript="missing")))
    runner = ScriptedRunner(responses if responses is not None else [
        _payload(role, case) for role in ("source_intent", "newcomer", "source_assessor")], timeout=timeout)
    fixture_client, ledger, _ = _client(tmp_path, monkeypatch, runner)

    def client(selected_ledger: Any, **kwargs: Any) -> CodexResearchClient:
        kwargs["executable"] = fixture_client.executable
        supplied_counter = kwargs.pop("input_counter")
        assert supplied_counter.record()["mode"] == "codex_fixed_encoding_estimate_plus_margin"
        assert supplied_counter.model == kwargs["model"]
        return CodexResearchClient(selected_ledger, runner=runner,
                                   input_counter=lambda body: 100, **kwargs)

    monkeypatch.setattr(execution, "CodexResearchClient", client)
    root = tmp_path / "collection"
    store = CaseStore(root)
    for item in cases:
        store.put_case(item)
    store.put_collection(CollectionRecord(collection_id="collection", archives=(),
        case_ids=tuple(item.case_id for item in cases), frozen_inputs_sha256=record_digest([item.digest for item in cases]),
        created_at="2026-11-22T12:00:00+00:00"))
    config = execution.ReviewExecutionConfig(evaluation_id="fixture", max_calls=12,
        max_tokens=90_000, max_output_tokens=3000, timeout_seconds=600)
    return {"collection_dir": root, "collection_id": "collection", "run_dir": root / "evaluations" / "fixture",
            "campaign_path": ledger.path, "config": config,
            "_case": case, "_store": store, "_runner": runner, "_ledger": ledger}


def run(arguments: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return execution.execute_evaluation(**{**{key: value for key, value in arguments.items()
                                             if not key.startswith("_")}, **overrides})


def test_sequential_roles_frozen_packets_public_summary_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    args = setup_execution(tmp_path, monkeypatch, include_missing=True)
    summary = run(args)
    assert summary["counts"] == {"completed": 3, "not_evaluated": 0, "failed": 0, "stopped": 0, "uncertain": 0}
    assert summary["planned_cases"] == 2 and summary["planned_roles"] == 3
    assert summary["cases"][1]["error_code"] == "manuscript_unavailable"
    assert capsys.readouterr().out == ""
    serialized = json.dumps(summary)
    assert "Shared local work" not in serialized and "expected_safe_meaning" not in serialized
    assert summary["publication"] == "not_assessed"
    packets = [json.loads(path.read_bytes())["packet"] for path in (args["run_dir"] / "packets").glob("*.json")]
    by_role = {packet["role"]: packet for packet in packets}
    assert "visible_view" not in by_role["source_intent"]
    assert "eligible_originals" not in by_role["newcomer"] and "source_intent" not in by_role["newcomer"]
    assert "source_intent" in by_role["source_assessor"] and "newcomer" in by_role["source_assessor"]
    before = args["_ledger"].summary()
    assert run(args, resume=True) == summary
    assert len(args["_runner"].dispatches) == 3 and args["_ledger"].summary() == before


def test_manifest_specialized_schema_hashes_match_every_actual_native_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = setup_execution(tmp_path, monkeypatch, include_missing=True)
    run(args)
    manifest = json.loads((args["run_dir"] / "evaluation-manifest.json").read_bytes())
    hashes = manifest["binding"]["planned_schema_hashes"]
    assert len(hashes) == len(manifest["binding"]["plan"]) == 3
    for item in manifest["binding"]["plan"]:
        case = args["_store"].get_case(item["case_id"])
        view = next((view for view in case.views if execution._selector(view) == item["view"]), None)
        expected = build_response_schema(item["role"], case, view)
        operation = execution._operation(manifest["run_id"], item, 0)
        packet = json.loads((args["run_dir"] / "packets" / f"{operation}.json").read_bytes())
        native = json.loads((args["run_dir"] / "model-operations" / operation / "codex-request.json").read_bytes())
        assert hashes[record_digest(item)] == record_digest(expected)
        assert packet["response_json_schema"] == native["host_request"]["tools"][0]["parameters"] == expected
        catalog = build_citation_catalog(cast(CitationRole, item["role"]), case, view)
        assert manifest["binding"]["planned_catalog_hashes"][record_digest(item)] == catalog.digest
        assert packet["citation_catalog_sha256"] == catalog.digest
        assert packet["packet"]["citation_catalog"] == catalog.packet()
        delivered = json.loads(native["host_request"]["input"][0]["content"])
        assert delivered["citation_catalog"] == catalog.packet()
        if item["role"] == "newcomer":
            assert all(entry["kind"] == "visible" for entry in delivered["citation_catalog"]["entries"])


def test_resume_refuses_tampered_planned_citation_digest_without_new_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    run(args)
    path = args["run_dir"] / "evaluation-manifest.json"
    manifest = json.loads(path.read_bytes())
    key = next(iter(manifest["binding"]["planned_catalog_hashes"]))
    manifest["binding"]["planned_catalog_hashes"][key] = "f" * 64
    atomic_json(path, manifest)
    before = args["_ledger"].summary()
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run(args, resume=True)
    assert len(args["_runner"].dispatches) == 3 and args["_ledger"].summary() == before


def test_raw_wire_attempts_and_receipts_stay_exact_while_results_are_canonical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    canonical_reader = ROLE_MODELS["newcomer"].model_validate(reader(args["_case"])).model_dump(mode="json")
    canonical_reader["findings"] = [finding(args["_case"])]
    next(item for item in canonical_reader["criteria"] if item["criterion"] == "causal_story")["state"] = "fail"
    args["_runner"].responses[1] = new_wire_fixture("newcomer", canonical_reader, args["_case"])
    raw_source = args["_runner"].responses[2]
    raw_source["fields"][0]["additional_warrants"] = []
    originals = deepcopy(args["_runner"].responses)
    summary = run(args)
    assert summary["counts"]["completed"] == 3
    for index, row in enumerate(summary["results"]):
        result = args["_store"].get_result(row["result_id"])
        operation = result.operation_id
        attempt = json.loads((args["run_dir"] / "attempts" / f"{operation}.json").read_bytes())
        receipt = json.loads((args["run_dir"] / "model-operations" / operation / "codex-response-receipt.json").read_bytes())
        assert attempt["response"] == originals[index]
        assert json.loads(base64.b64decode(receipt["final_base64"]))["action"]["arguments"] == originals[index]
        assert result.payload is not None
        if row["role"] == "newcomer":
            assert result.payload["schema_version"] == "newcomer_assessment.v1"
            criterion = next(item for item in result.payload["criteria"] if item["criterion"] == "causal_story")
            assert criterion["state"] == "fail" and criterion["finding_ids"] == ["finding-1"]
            assert all("finding_ids" not in item for item in attempt["response"]["criteria"])
        if row["role"] == "source_assessor":
            assert result.payload["schema_version"] == "source_assessment.v1"
            field = result.payload["fields"][0]
            assert "additional_warrants" not in field
            assert field["warrants"] == field["assertions"][0]["warrants"]
    before = args["_ledger"].summary()
    assert run(args, resume=True) == summary
    assert len(args["_runner"].dispatches) == 3 and args["_ledger"].summary() == before
    assert args["_runner"].responses == originals


def test_unknown_source_citation_is_not_repaired_by_wire_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    args["config"] = args["config"].model_copy(update={"max_corrections": 0})
    raw_source = args["_runner"].responses[2]
    assertion = raw_source["fields"][0]["assertions"][0]
    assertion["warrants"][0] = {"citation_id": "not-offered"}
    original = deepcopy(raw_source)
    summary = run(args)
    assert summary["counts"]["completed"] == 2 and summary["counts"]["failed"] == 1
    result = args["_store"].get_result(summary["results"][2]["result_id"])
    attempt = json.loads((args["run_dir"] / "attempts" / f"{result.operation_id}.json").read_bytes())
    receipt = json.loads((args["run_dir"] / "model-operations" / result.operation_id / "codex-response-receipt.json").read_bytes())
    assert result.payload is None and attempt["response"] is None
    assert json.loads(base64.b64decode(receipt["final_base64"]))["action"]["arguments"] == original
    assert len(args["_runner"].dispatches) == 3


def test_resume_refuses_changed_specialized_schema_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    run(args)

    def changed(role: str, case: CaseRecord, view: Any = None, **kwargs: Any) -> dict[str, Any]:
        schema = build_response_schema(role, case, view, **kwargs)
        schema["description"] = "Changed specialized contract"
        return schema

    monkeypatch.setattr(execution, "build_response_schema", changed)
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run(args, resume=True)
    assert len(args["_runner"].dispatches) == 3


def test_resume_refuses_changed_exact_view_and_its_target_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    run(args)
    case = args["_case"]
    view = case.views[0]
    display = {"overview": {"text": view.markdown}}
    changed_view = view.model_copy(update={"display": display, "display_sha256": record_digest(display),
                                           "authored_fields": {}})
    changed_case = case.model_copy(update={"views": (changed_view,)})
    assert build_response_schema("source_assessor", changed_case, changed_view) != build_response_schema("source_assessor", case, view)
    args["_store"]._record_path("cases", case.case_id).write_bytes(canonical_bytes(changed_case.model_dump(mode="json")))
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run(args, resume=True)
    assert len(args["_runner"].dispatches) == 3


def test_valid_negative_reader_judgment_does_not_trigger_correction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    negative = ROLE_MODELS["newcomer"].model_validate(reader(args["_case"])).model_dump(mode="json")
    negative["findings"] = [finding(args["_case"])]
    next(item for item in negative["criteria"] if item["criterion"] == "causal_story").update(
        state="fail")
    args["_runner"].responses[1] = new_wire_fixture("newcomer", negative, args["_case"])
    summary = run(args)
    assert summary["counts"]["completed"] == 3 and len(args["_runner"].dispatches) == 3
    result = args["_store"].get_result(summary["results"][1]["result_id"])
    assert result.payload is not None and result.payload["findings"][0]["id"] == "finding-1"


def test_one_logged_correction_keeps_first_failure_and_role_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    args["_runner"].responses.insert(1, {})
    summary = run(args)
    assert summary["counts"]["completed"] == 3 and len(args["_runner"].dispatches) == 4
    attempts = [json.loads(path.read_bytes()) for path in (args["run_dir"] / "attempts").glob("*.json")]
    assert [item["status"] for item in attempts].count("invalid") == 1
    corrected = [json.loads(path.read_bytes())["packet"] for path in (args["run_dir"] / "packets").glob("*.json")
                 if "corrects_attempt_sha256" in json.loads(path.read_bytes())["packet"]]
    assert len(corrected) == 1 and corrected[0]["original_packet"]["role"] == "newcomer"
    assert "eligible_originals" not in json.dumps(corrected) and "expected_safe_meaning" not in json.dumps(corrected)
    assert run(args, resume=True) == summary and len(args["_runner"].dispatches) == 4


def test_second_invalid_reader_stays_ungraded_and_assessor_does_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    args["_runner"].responses = [args["_runner"].responses[0], {}, {}]
    summary = run(args)
    assert summary["counts"] == {"completed": 1, "not_evaluated": 1, "failed": 1, "stopped": 0, "uncertain": 0}
    assert len(args["_runner"].dispatches) == 3
    assert summary["results"][2]["error_code"] == "dependency_unavailable"


def test_unknown_execution_stops_without_correction_or_new_id_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch, timeout=True)
    summary = run(args)
    assert summary["status"] == "stopped" and summary["counts"]["uncertain"] == 1
    assert len(args["_runner"].dispatches) == 1
    before = args["_ledger"].summary()
    assert before["runs"]["review-fixture"]["status"] == "active"
    assert run(args, resume=True) == summary
    assert len(args["_runner"].dispatches) == 1 and args["_ledger"].summary() == before


def test_acknowledged_native_tool_stop_never_becomes_content_correction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    args["_runner"].stderr = b"unknown tool: disabled native action"
    summary = run(args)
    assert summary["status"] == "stopped" and summary["counts"]["stopped"] == 1
    assert args["_ledger"].summary()["blocked"] == "Codex attempted a disabled native tool"
    assert len(args["_runner"].dispatches) == 1


def test_saved_completed_attempt_requires_original_ledger_operation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    summary = run(args)
    value = json.loads(args["campaign_path"].read_bytes())
    operation = args["_store"].get_result(summary["results"][0]["result_id"]).operation_id
    value["operations"].pop("review-fixture/" + operation)
    atomic_json(args["campaign_path"], value)
    with pytest.raises(ResearchRuntimeError, match="lost its original acknowledged operation"):
        run(args, resume=True)
    assert len(args["_runner"].dispatches) == 3


def test_calibration_labels_and_hashes_are_frozen_before_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    directory = args["collection_dir"] / "restricted" / "calibration"
    directory.mkdir(parents=True)
    atomic_json(directory / "hashes.json", {"labels": "version1"})
    atomic_json(directory / "labels.json", {"private_label": "test"})
    run(args)
    manifest = json.loads((args["run_dir"] / "evaluation-manifest.json").read_bytes())
    assert set(manifest["binding"]["calibration_fingerprints"]) == {"labels.json", "hashes.json"}
    atomic_json(directory / "labels.json", {"private_label": "changed"})
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run(args, resume=True)
    assert len(args["_runner"].dispatches) == 3


@pytest.mark.parametrize("missing", ["evaluation-manifest.json", "runtime-state.json", "ledger-run"])
def test_resume_refuses_missing_original_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    run(args)
    if missing == "ledger-run":
        value = json.loads(args["campaign_path"].read_bytes())
        value["runs"].pop("review-fixture")
        atomic_json(args["campaign_path"], value)
    else:
        (args["run_dir"] / missing).unlink()
    with pytest.raises(ResearchRuntimeError, match="requires original|missing on resume"):
        run(args, resume=True)
    assert len(args["_runner"].dispatches) == 3


@pytest.mark.parametrize("change", ["config", "deadline", "case", "rubric", "code", "campaign"])
def test_resume_refuses_changed_bindings_before_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    run(args)
    if change == "config":
        args["config"] = args["config"].model_copy(update={"timeout_seconds": 601})
    elif change == "deadline":
        path = args["run_dir"] / "runtime-state.json"
        value = json.loads(path.read_bytes())
        value["deadline"] += 60
        atomic_json(path, value)
    elif change == "case":
        item = args["_case"].model_copy(update={"provenance": {"changed": True}})
        path = args["_store"]._record_path("cases", item.case_id)
        path.write_bytes(canonical_bytes(item.model_dump(mode="json")))
    elif change == "rubric":
        monkeypatch.setattr(execution.rubric, "RUBRIC_SHA256", "f" * 64)
    elif change == "code":
        monkeypatch.setattr(execution, "_code_fingerprint", lambda: "f" * 64)
    else:
        value = json.loads(args["campaign_path"].read_bytes())
        value["max_calls"] += 1
        atomic_json(args["campaign_path"], value)
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run(args, resume=True)
    assert len(args["_runner"].dispatches) == 3


def test_acknowledged_crash_replays_receipt_after_deadline_without_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    publish = execution._publish

    def interrupt(path: Path, value: Any) -> None:
        if path.parent.name == "attempts":
            raise KeyboardInterrupt
        publish(path, value)

    monkeypatch.setattr(execution, "_publish", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(args)
    assert len(args["_runner"].dispatches) == 1
    monkeypatch.setattr(execution, "_publish", publish)
    manifest_path, state_path = (args["run_dir"] / file for file in ("evaluation-manifest.json", "runtime-state.json"))
    # Model an original deadline that has elapsed, without altering its bound
    # absolute value: only the test clock moves forward.
    deadline = json.loads(state_path.read_bytes())["deadline"]
    monkeypatch.setattr(execution.time, "time", lambda: deadline + 1)
    summary = run(args, resume=True)
    assert summary["counts"]["completed"] == 1 and summary["counts"]["stopped"] == 1
    assert len(args["_runner"].dispatches) == 1
    assert json.loads(manifest_path.read_bytes())["deadline"] == deadline


def test_existing_campaign_required_and_new_evaluation_identity_cannot_collide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    with pytest.raises(FileNotFoundError):
        run(args, campaign_path=tmp_path / "absent.json")
    assert not (tmp_path / "absent.json").exists()
    run(args)
    with pytest.raises(ResearchRuntimeError, match="already exists"):
        run(args, run_dir=args["collection_dir"] / "other-run")
    assert len(args["_runner"].dispatches) == 3


def test_missing_originals_skip_source_roles_but_reader_still_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    case = args["_case"].model_copy(update={"evidence": ()})
    args["_store"]._record_path("cases", case.case_id).write_bytes(canonical_bytes(case.model_dump(mode="json")))
    args["_runner"].responses = [_payload("newcomer", case)]
    summary = run(args)
    assert summary["counts"]["completed"] == 1 and summary["counts"]["not_evaluated"] == 2
    assert len(args["_runner"].dispatches) == 1


def test_explicit_pair_only_seeded_mapping_and_swapped_consistency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = setup_execution(tmp_path, monkeypatch)
    other = next(item for item in load_calibration_suite()[0] if item.case_id == "cultural-omission")
    args["_store"].put_case(other)
    collection = args["_store"].get_collection("collection").model_copy(update={
        "case_ids": (args["_case"].case_id, other.case_id)})
    args["_store"]._record_path("collections", "collection").write_bytes(canonical_bytes(collection.model_dump(mode="json")))
    quote_a, quote_b = args["_case"].views[0].markdown, other.views[0].markdown

    def response(preference: str, swapped: bool) -> dict[str, Any]:
        quotes = (quote_b, quote_a) if swapped else (quote_a, quote_b)
        return {"schema_version": "blind_pair_assessment.v1", "decisions": [
            {"criterion": key, "preference": preference, "explanation": "Compared visible words.",
             "warrants": [{"kind": "visible", "ref_id": label + ":/markdown", "quote": quote}
                          for label, quote in zip(("A", "B"), quotes, strict=True)]}
            for key in ("clarity", "focus", "voice", "apparent_understanding")]}

    # seed=0 preserves this two-item ordering; the repeat inverts it.
    args["_runner"].responses = [response("A", False), response("A", True)]
    summary = run(args, pair=(args["_case"].case_id, other.case_id),
                  views=["view-unknown-concealed"], swap_order=True)
    assert summary["planned_roles"] == 2 and summary["counts"]["completed"] == 2
    assert set(summary["pairwise"]["preferences"].values()) == {"uncertain"}
    assert all(result["role"] == "pairwise" for result in summary["results"])
    result = args["_store"].get_result(summary["results"][0]["result_id"])
    assert result.related_case_sha256 == {other.case_id: other.digest}
    packet_text = " ".join(path.read_text() for path in (args["run_dir"] / "packets").glob("*.json"))
    assert "cultural-meaning" not in packet_text and "cultural-omission" not in packet_text
    assert len(args["_runner"].dispatches) == 2
