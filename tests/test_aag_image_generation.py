"""Actual-image binding, private-context separation and bounded resume checks."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_aag_image_collection import admitted
from test_aag_web_core import FakeClient, alignment_factual, alignment_reader, candidate

from pipeline.aag.contracts import (
    AagImageExecutionConfig,
    AagImageSelection,
    AagSafetyContext,
    AagTask,
)
from pipeline.aag.image_generation import image_author_request, image_checker_request
from pipeline.aag.prompts import IMAGE_PURPOSE_POLICY
from pipeline.aag.service import generate_aag, load_aag_result, verify_aag_result
from pipeline.ai.codex_web_client import (
    IMAGE_EXECUTION_PROFILE,
    IMAGE_WEB_EXECUTION_PROFILE,
    READER_EXECUTION_PROFILE,
)
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import ResearchRuntimeError, atomic_json


class ImageClient(FakeClient):
    def __init__(self, *args, profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.profile = profile

    def execution_record(self):
        return {"profile": self.profile, "allow_web": self.allow_web,
                "max_input_tokens": 60_000, "max_output_tokens": 4_000}

    def run_json(self, **kwargs):
        native = super().run_json(**kwargs)
        attachments = [{**item["asset"]} for item in kwargs.get("input_images", [])]
        native.image_delivery = {"attachments": attachments} if attachments else None
        receipt = json.loads(native.receipt_path.read_bytes())
        atomic_json(native.receipt_path, {**receipt, "image_delivery": native.image_delivery})
        return native


@pytest.fixture(autouse=True)
def fake_producers(monkeypatch):
    # Collection has its own direct-receipt tests; this fixture preserves its
    # real bytes/association/judgment checks while stubbing only native proof.
    from pipeline.aag.image_collection import verify_frozen_pack
    monkeypatch.setattr("pipeline.aag.image_collection.verify_frozen_pack",
        lambda pack, **kw: verify_frozen_pack(pack, **{**kw, "verify_native": False}))

    def verify(path, *, expected_request_fingerprint):
        data = json.loads(path.read_bytes())
        assert data["fingerprint"] == expected_request_fingerprint
        return SimpleNamespace(value=data["value"], image_delivery=data.get("image_delivery"),
            usage={"input_tokens": 100, "output_tokens": 25, "cached_input_tokens": 0}, source_events=())
    monkeypatch.setattr("pipeline.ai.codex_web_client.verify_saved_web_session", verify)


def fixture(tmp_path, *, fail_reader=False, interrupt_checker=False):
    pack = admitted(tmp_path / "collection")
    task = AagTask(subject={"id": pack.subject_id, "name": "Example", "kind": "zone"},
        depiction={"id": pack.depiction_id, "label": "PRIVATE LOCAL STORY"}, purpose_policy=IMAGE_PURPOSE_POLICY)
    safety = AagSafetyContext(subject_id=task.subject.id, depiction_id=task.depiction.id,
        constraints=["PRIVATE STORY BOUNDARY"], origin={"private": "PRIVATE STORY"})
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "image-test", max_calls=30, max_tokens=18_000_000)
    ledger.attach_run("programme", max_calls=20, max_tokens=12_000_000)
    pending = [interrupt_checker]

    def checker(kw):
        if pending[0]:
            pending[0] = False
            raise ResearchRuntimeError("Known checker setup failure")
        return alignment_factual(kw["payload"]["candidate"]["text"])

    def author(kw):
        value = candidate()
        value["source_account"] = []
        return value

    web = ImageClient(ledger, allow_web=True, profile=IMAGE_WEB_EXECUTION_PROFILE, behavior=checker)
    writer = ImageClient(ledger, allow_web=False, profile=IMAGE_EXECUTION_PROFILE, behavior=author)
    reader = ImageClient(ledger, allow_web=False, profile=READER_EXECUTION_PROFILE,
        behavior=lambda kw: alignment_reader(kw["payload"]["text"], grade="below_standard" if fail_reader else "strong"))
    return task, safety, web, reader, writer, dict(web_client=web, reader_client=reader,
        image_writer_client=writer, image_pack=pack, image_selection=AagImageSelection(), ledger=ledger,
        run_id="programme", run_dir=tmp_path / "caption", task_execution_id="image-example",
        config=AagImageExecutionConfig())


def test_actual_images_writer_checker_and_words_only_reader(tmp_path):
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    result = generate_aag(task, safety, **kw)
    assert result.ready, result.failure
    assert len(web.calls) == len(reader.calls) == len(writer.calls) == 1
    public = writer.calls[0]
    assert "PRIVATE" not in json.dumps(public["payload"])
    assert set(public["payload"]) == {"identity", "references"}
    assert public["input_images"] == web.calls[0]["input_images"]
    assert reader.calls[0].get("input_images") is None
    assert set(reader.calls[0]["payload"]) == {"name", "kind", "text"}
    assert "PRIVATE STORY BOUNDARY" in json.dumps(web.calls[0]["payload"])
    assert "asset_url" not in json.dumps(web.calls[0]["payload"])
    associations = web.calls[0]["payload"]["image_pack_proof"]["source_associations"]
    assert len(associations) == len(result.image_pack.images)
    assert associations[0]["attachment_id"] == "image-01"
    assert associations[0]["original_id"] == result.image_pack.images[0].original_id
    verify_aag_result(result)
    assert load_aag_result(kw["run_dir"]) == result
    assert generate_aag(task, safety, **kw) == result
    assert len(writer.calls) == 1


def test_checker_provenance_only_projects_selected_images(tmp_path):
    from pipeline.aag.contracts import AagCandidate
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    pack = kw["image_pack"]
    unselected = pack.candidates[0].model_copy(update={"id": "unused-candidate", "caption": "UNSELECTED INVENTORY SENTINEL"})
    pack = pack.model_copy(update={"candidates": [*pack.candidates, unselected]})
    packet = image_checker_request(task, safety, pack, AagCandidate.model_validate({**candidate(), "source_account": []}))
    assert "UNSELECTED INVENTORY SENTINEL" not in json.dumps(packet["payload"])
    assert len(packet["payload"]["image_pack_proof"]["source_associations"]) == 1


def test_historical_cropped_checker_packet_matches_native_json_shape(tmp_path):
    from pipeline.aag.contracts import AagCandidate
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    pack = kw["image_pack"]
    # PreparedImage stores a crop as a tuple; the saved native request is JSON,
    # where the very same crop is an array. Exercise that authentic typed input
    # at the projection boundary without manufacturing a producer approval.
    cropped = pack.images[0].model_copy(update={"crop_box": (5, 5, 95, 65)})
    pack = pack.model_copy(update={"images": [cropped]})
    packet = image_checker_request(task, safety, pack,
        AagCandidate.model_validate({**candidate(), "source_account": []}))
    association = packet["payload"]["image_pack_proof"]["source_associations"][0]
    assert association["crop_box"] == [5, 5, 95, 65]
    assert "nearby_source_context" not in association
    assert json.loads(json.dumps(packet["payload"])) == packet["payload"]


@pytest.mark.parametrize("stored_context", ["", "Original inspected source wording, before parser changes"])
def test_checker_uses_selected_inspector_context_exactly_even_without_selector_stage(tmp_path, monkeypatch, stored_context):
    from pipeline.aag.contracts import AagCandidate
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    pack = kw["image_pack"]
    inspection = pack.inspections[0]
    operation = next(item for item in pack.stage_operations if item.operation_id == inspection.operation_id)
    request_path = Path(pack.root_dir) / Path(operation.receipt_path).parent / "codex-request.json"
    request = json.loads(request_path.read_bytes())
    request["payload"]["image_inputs"] = [
        {"inspection_id": "not-selected", "nearby_source_context": "Never use a different image's context"},
        {"inspection_id": inspection.inspected_image_id, "nearby_source_context": stored_context}]
    atomic_json(request_path, request)
    monkeypatch.setattr("pipeline.aag.image_collection.candidate_source_context",
        lambda *args, **kwargs: pytest.fail("Checker recomputed source context using a changed parser"))
    packet = image_checker_request(task, safety, pack,
        AagCandidate.model_validate({**candidate(), "source_account": []}))
    association = packet["payload"]["image_pack_proof"]["source_associations"][0]
    assert "nearby_source_context" in association
    assert association["nearby_source_context"] == stored_context
    assert not any(item.role == "candidate_selection" for item in pack.stage_operations)


def test_deferred_raw_preserves_one_correction_and_deadline(tmp_path):
    task, safety, web, reader, writer, kw = fixture(tmp_path, fail_reader=True)
    raw = generate_aag(task, safety, defer_corrections=True, **kw)
    assert raw.state == "needs_revision" and len(raw.rounds) == 1
    corrected = generate_aag(task, safety, **kw)
    assert len(corrected.rounds) == 2 and corrected.state == "needs_revision"
    assert corrected.deadline == raw.deadline and corrected.started_at == raw.started_at
    assert corrected.image_pack_sha256 == raw.image_pack_sha256
    correction = writer.calls[1]["payload"]["correction"]
    assert "source_account" not in json.dumps(correction)
    assert "PRIVATE" not in json.dumps(correction)
    assert len(writer.calls) == 2


def test_checker_resume_retains_author_and_private_evidence(tmp_path):
    task, safety, web, reader, writer, kw = fixture(tmp_path, interrupt_checker=True)
    failed = generate_aag(task, safety, **kw)
    assert failed.state == "execution_failed" and failed.latest_round.reader
    result = generate_aag(task, safety, **kw)
    assert result.ready and len(writer.calls) == 1 and len(reader.calls) == 1
    assert result.deadline == failed.deadline


def test_changed_accepted_pixels_cannot_resume(tmp_path):
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    result = generate_aag(task, safety, **kw)
    original = Path(result.image_pack.root_dir) / result.image_pack.images[0].path
    original.write_bytes(b"different image")
    with pytest.raises((ValueError, ResearchRuntimeError)):
        generate_aag(task, safety, **kw)
    assert len(writer.calls) == 1


def test_archive_remains_verifiable_without_original_collection(tmp_path):
    import shutil
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    result = generate_aag(task, safety, **kw)
    moved = tmp_path / "moved"
    shutil.copytree(kw["run_dir"], moved)
    # Moving the original demonstrates that verification actually uses the
    # retained pack and native operation paths below the declared archive.
    Path(result.image_pack.root_dir).rename(tmp_path / "collection-away")
    kw["run_dir"].rename(tmp_path / "caption-away")
    assert load_aag_result(moved) == result


def test_owner_return_uses_same_images_and_safe_projection_then_resumes(tmp_path):
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    parent = generate_aag(task, safety, **kw)
    owner = {**kw, "run_dir": tmp_path / "owner", "task_execution_id": "owner-example"}
    result = generate_aag(task, safety, initial_correction_from_result=kw["run_dir"],
        correction_feedback=["Keep the pictured woodland character."], **owner)
    assert result.ready, result.failure
    correction = writer.calls[1]["payload"]["correction"]
    assert "source_account" not in json.dumps(correction)
    assert "PRIVATE" not in json.dumps(correction)
    assert result.image_pack_sha256 == parent.image_pack_sha256
    assert result.initial_parent.result_sha256 == parent.result_sha256
    assert generate_aag(task, safety, **owner) == result
    assert len(writer.calls) == 2


def test_image_compatibility_reuses_checker_and_lifetime(tmp_path):
    from pipeline.aag.compatibility import check_aag_compatibility, verify_aag_compatibility
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    result = generate_aag(task, safety, **kw)
    changed = safety.model_copy(update={"constraints": ["PRIVATE DIFFERENT STORY BOUNDARY"]})
    check = check_aag_compatibility(result, changed, web_client=web, ledger=kw["ledger"], run_dir=kw["run_dir"])
    assert check.ready and check.deadline == result.deadline
    assert len(writer.calls) == len(reader.calls) == 1
    assert web.calls[-1]["input_images"] == writer.calls[0]["input_images"]
    verify_aag_compatibility(check, result)


def test_image_cli_inspection_is_offline_and_matches_shared_writer(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from pipeline.cli import app
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    task_file, pack_file = tmp_path / "task.json", tmp_path / "pack.json"
    atomic_json(task_file, task.model_dump(mode="json"))
    atomic_json(pack_file, kw["image_pack"].model_dump(mode="json"))
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", lambda: SimpleNamespace(
        enabled=True, codex_executable=tmp_path / "codex.exe", model="qualified-fixture", reasoning_effort="medium"))
    monkeypatch.setattr("pipeline.aag.execution.build_image_aag_clients",
        lambda *args, **kwargs: pytest.fail("inspection constructed native clients"))
    monkeypatch.setattr("pipeline.aag.commands._existing_ledger",
        lambda *args, **kwargs: pytest.fail("inspection opened ledger"))
    response = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance",
        "--subject-file", str(task_file), "--image-pack-file", str(pack_file), "--inspect-only"])
    assert response.exit_code == 0, response.output
    inspected = json.loads(response.output)
    assert inspected["model_dispatched"] is False
    assert inspected["author_request"] == image_author_request(task, kw["image_pack"])


def test_image_settings_copy_copies_roles_only(tmp_path):
    from pipeline.aag.execution import load_execution_settings
    profiles = {}
    for role, profile, web in (("author", IMAGE_EXECUTION_PROFILE, False),
            ("reader", READER_EXECUTION_PROFILE, False), ("web", IMAGE_WEB_EXECUTION_PROFILE, True)):
        profiles[role] = {"profile": profile, "allow_web": web, "executable": str(tmp_path / "codex.exe"),
            "requested_model": "qualified-fixture", "reasoning_effort": "medium", "max_input_tokens": 60_000,
            "max_output_tokens": 10_000, "request_policy": {"request_timeout_seconds": 300}}
    path = tmp_path / "settings.json"
    atomic_json(path, {"identity": {"schema_version": "aag_image_execution_state.v1",
        "client_profiles": profiles, "image_selection": AagImageSelection().model_dump(mode="json"),
        "task": {"hidden": "PRIVATE OLD TASK"}, "config": {"max_executions": 1}},
        "deadline": 1, "executions_started": ["old-operation"]})
    copied = load_execution_settings(path)
    assert copied["image_selection"] == AagImageSelection()
    assert set(copied) == {"executable", "model", "reasoning_effort", "max_input_tokens", "max_output_tokens", "session_timeout_seconds", "image_selection"}
    assert "PRIVATE" not in str(copied)


def test_one_explicit_private_adjudication_can_reject_exact_finding(tmp_path):
    task, safety, web, reader, writer, kw = fixture(tmp_path, fail_reader=True)
    raw = generate_aag(task, safety, defer_corrections=True, **kw)
    finding_id = f"{raw.latest_candidate_id}.reader.focus"
    web.behavior = lambda call: {"schema_version": "aag_web_adjudication.v1", "finding_id": finding_id,
        "decision": "reject", "explanation": "PRIVATE SOURCE REASON", "positive_requirement_reason":
        "The public words establish one coherent woodland impression.", "source_account": []}
    result = generate_aag(task, safety, defer_corrections=True,
        adjudication_feedback={finding_id: "PRIVATE PRODUCT REASON"}, **kw)
    assert result.ready and len(result.rounds) == 1, result.failure
    assert len(result.latest_round.adjudications) == 1
    assert web.calls[-1]["input_images"] == writer.calls[0]["input_images"]
    assert len(writer.calls) == 1
    verify_aag_result(result)
    assert generate_aag(task, safety, **kw) == result
    assert len(web.calls) == 2
    with pytest.raises(ValueError, match="already assigned"):
        generate_aag(task, safety, adjudication_feedback={"candidate-0.checker.factual_support": "Another issue"}, **kw)


def test_adjudicator_cannot_clear_a_different_finding(tmp_path):
    task, safety, web, reader, writer, kw = fixture(tmp_path, fail_reader=True)
    raw = generate_aag(task, safety, defer_corrections=True, **kw)
    finding_id = f"{raw.latest_candidate_id}.reader.focus"
    web.behavior = lambda call: {"schema_version": "aag_web_adjudication.v1", "finding_id": "wrong.finding",
        "decision": "reject", "explanation": "Unsupported assignment", "positive_requirement_reason":
        "A different public requirement was supported.", "source_account": []}
    result = generate_aag(task, safety, defer_corrections=True,
        adjudication_feedback={finding_id: "Check the actual public wording"}, **kw)
    assert result.state == "execution_failed" and not result.ready
    assert not result.latest_round.adjudications
    assert "different finding" in result.failure
    with pytest.raises(ValueError, match="already assigned"):
        generate_aag(task, safety, adjudication_feedback={"wrong.finding": "New opportunity"}, **kw)


def test_full_guide_uses_same_service_and_registers_actual_image_evidence(tmp_path, monkeypatch):
    from test_aag_web_cli_parity import FullRun

    from pipeline.aag.guide_adapter import run_aag_for_basis, validate_web_component
    task, safety, web, reader, writer, kw = fixture(tmp_path)
    run = FullRun(tmp_path / "guide", kw["ledger"], tmp_path / "codex.exe")
    run.manifest["frozen"].update(run_id="programme", aag_image_selection=AagImageSelection().model_dump(mode="json"))
    basis = SimpleNamespace(metadata=SimpleNamespace(id=task.subject.id),
        brief=SimpleNamespace(depiction=SimpleNamespace(model_dump=lambda **kw: {"checked": "opening"})),
        boundary=SimpleNamespace(model_dump=lambda **kw: {"checked": "boundary"}))
    monkeypatch.setattr("pipeline.aag.guide_adapter.build_aag_task", lambda *args, **kw: (task, safety))
    monkeypatch.setattr("pipeline.aag.execution.build_image_aag_clients", lambda *args, **kw: (web, reader, writer))
    component = run_aag_for_basis(run, basis, image_pack=kw["image_pack"])
    assert component.ready and component.result.text == candidate()["text"]
    validate_web_component(component, root=run.directory)
    registered = list(run.manifest["artifacts"])
    assert any("image-evidence/" in path for path in registered)
    assert any(path.endswith("image-pack.json") for path in registered)
    assert len(writer.calls) == len(web.calls) == len(reader.calls) == 1


def test_full_guide_cli_freezes_explicit_image_mode_without_changing_default(tmp_path, monkeypatch):
    from dataclasses import asdict

    from test_research_commands import _saved_report
    from typer.testing import CliRunner

    from pipeline.ai.config import AISettings
    from pipeline.cli import app
    from pipeline.research import commands, stage
    from pipeline.research.results import resolve_research_result
    source = tmp_path / "source"
    source.mkdir()
    atomic_json(source / "source_manifest.json", [{"entity_id": "zone-example", "entity_type": "zone",
        "name": "Example", "url": "https://example.org/Example"}])
    atomic_json(source / "source_snapshots.json", [])
    selector_file = tmp_path / "image-selection.json"
    selector = AagImageSelection().model_dump(mode="json")
    atomic_json(selector_file, selector)
    monkeypatch.setattr(commands, "_default_artifacts_runs_dir", lambda: tmp_path / "runs")
    monkeypatch.setattr("pipeline.ai.config._codex_ready", lambda _: True)
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings())
    captured = {}
    def execute(source, output, **kwargs):
        captured.update(kwargs)
        return resolve_research_result(output, _saved_report(output, kwargs["config"]), publication_format="guide-v2")
    monkeypatch.setattr(commands, "execute_research", execute)
    response = CliRunner().invoke(app, ["research-preview", "--source-run", str(source),
        "--aag-image-selection-file", str(selector_file)])
    assert response.exit_code == 0, response.output
    config = captured["config"]
    assert asdict(config)["aag_image_selection"] == selector
    assert "aag_image_selection" not in asdict(stage.ResearchConfiguration())
    assert stage.ResearchConfiguration.from_record(asdict(config)) == config
    monkeypatch.setattr(stage, "_settings", lambda _: {"backend": "fixture"})
    client, ledger = object(), SimpleNamespace(campaign_id="image-test")
    prepared = stage._preparation_inputs(source, tmp_path / "stage", client, ledger, "image-full", config)
    assert prepared.frozen["aag_image_selection"] == selector
    assert prepared.frozen["configuration"]["aag_image_selection"] == selector
    assert prepared.frozen["aag_pipeline"] == "aag_web.v1"
    default = stage._preparation_inputs(source, tmp_path / "ordinary", client, ledger, "ordinary",
        stage.ResearchConfiguration(publication_format="guide-v2"))
    assert "aag_image_selection" not in default.frozen
    with pytest.raises(ValueError, match="cannot change"):
        stage._preparation_inputs(source, tmp_path / "stage", client, ledger, "image-full", config,
            code_profile_record=default.frozen)
