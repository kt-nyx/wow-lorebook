"""Active interpretation changes invalidate execution without rewriting old evidence."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

import pytest
from test_research_execution_profile import edit_frozen, make_result, make_resume
from test_research_stage import _client, _sources

from pipeline import cli
from pipeline.research import guide_corrections, service, stage
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.results import read_manifest, read_research_result
from pipeline.research.runtime import ResearchRuntimeError, atomic_bytes, atomic_json, digest


def copied_code(tmp_path):
    root = Path(stage.__file__).resolve().parents[2]
    copied = tmp_path / "code"
    for name in stage._code_fingerprints():
        destination = copied / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile(root / name, destination)
    return copied


def test_current_profile_covers_active_dependencies_and_preserves_historical_membership():
    current = stage._code_fingerprints()
    historical_v2 = stage._code_fingerprints(stage.HISTORICAL_V2_CODE_PROFILE)
    historical_v3 = stage._code_fingerprints(stage.HISTORICAL_V3_CODE_PROFILE)
    historical_v4 = stage._code_fingerprints(stage.HISTORICAL_V4_CODE_PROFILE)
    legacy = stage._code_fingerprints(stage.LEGACY_CODE_PROFILE)
    assert len(legacy) == 87  # The frozen pre-C8 recipe; contents can change, membership cannot.
    assert set(historical_v2) - set(legacy) == set(stage.ACTIVE_CODE_V2_ADDITIONS)
    assert set(historical_v3) - set(historical_v2) == set(stage.ACTIVE_CODE_V3_ADDITIONS)
    assert set(historical_v4) - set(historical_v3) == set(stage.ACTIVE_CODE_V4_ADDITIONS)
    historical_v5 = stage._code_fingerprints(stage.HISTORICAL_V5_CODE_PROFILE)
    historical_v6 = stage._code_fingerprints(stage.HISTORICAL_V6_CODE_PROFILE)
    assert set(historical_v5) - set(historical_v4) == set(stage.ACTIVE_CODE_V5_ADDITIONS)
    assert set(historical_v6) - set(historical_v5) == set(stage.ACTIVE_CODE_V6_ADDITIONS)
    assert set(current) - set(historical_v6) == set(stage.ACTIVE_CODE_V7_ADDITIONS)
    assert current.items() >= legacy.items()
    assert {
        "pipeline/discovery/quest_record.py", "pipeline/evaluation/importers.py",
        "pipeline/evaluation/source_headers.py", "pipeline/evaluation/evidence.py",
        "pipeline/evaluation/store.py", "pipeline/evaluation/models.py",
        "pipeline/addon/approval.py", "pipeline/addon/authoring_receipt.py",
        "pipeline/addon/guide_catalog.py", "pipeline/research/archive_read_context.py",
        "tests/lua/wow_stubs.lua",
        "pipeline/common/io.py", "pipeline/common/run_context.py",
    } <= current.keys()


@pytest.mark.parametrize("marker", [None, "research_active_code.v99", True, []])
def test_unknown_or_null_profile_rejects_archive_and_resume_read_only(tmp_path, monkeypatch, marker):
    output, campaigns, _ = make_resume(tmp_path, monkeypatch)
    edit_frozen(output, lambda frozen: frozen.update(code_profile=marker))
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    with pytest.raises(ValueError, match="Unknown research code profile"):
        read_manifest(output)
    with pytest.raises(ValueError, match="Unknown research code profile"):
        service.load_research_resume(output, campaigns)
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("legacy", [False, True])
def test_preparation_resume_dispatch_and_correction_use_one_recipe(tmp_path, monkeypatch, legacy):
    output, campaigns, config = make_resume(tmp_path, monkeypatch,
        config=stage.ResearchConfiguration(author_variant="separate"))
    client, _ = _client(tmp_path / "client", lambda _: pytest.fail("No model request"))
    ledger = CodexCampaignLedger(campaigns / "shared.json", "shared", max_calls=100, max_tokens=5000000)
    client.timeout_seconds = 1800
    if legacy:
        def legacy_record(frozen):
            frozen.pop("code_profile")
            frozen["code"] = stage._code_fingerprints(stage.LEGACY_CODE_PROFILE)
        edit_frozen(output, legacy_record)
    manifest = read_manifest(output)
    frozen = manifest["frozen"]
    before = (output / "run-manifest.json").read_bytes()
    runtime_before = (output / "runtime-state.json").read_bytes()
    monkeypatch.setattr(stage, "_settings", lambda _: frozen["client"])
    prepared = stage._preparation_inputs(Path(frozen["source_run"]), output, client, ledger,
        output.name, config, code_profile_record=frozen)
    assert prepared.frozen == frozen
    service.load_research_resume(output, campaigns)
    atomic_bytes(output / "inputs" / frozen["source_snapshots_name"], b"[]\n")
    # Use the actual dispatch guard with only its unrelated state/library inputs absent.
    run = stage._Run(output, client, ledger, output.name, config, None, None, manifest, None)
    assert run.integrity_current()
    assert (output / "run-manifest.json").read_bytes() == before
    assert (output / "runtime-state.json").read_bytes() == runtime_before
    if not legacy:
        assert guide_corrections.execution_profile(client).code_sha256 == digest(frozen["code"])


def test_new_preparation_freezes_v2_marker_and_dictionary(tmp_path):
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, lambda _: pytest.fail("No model request"))
    prepared = stage._preparation_inputs(source, tmp_path / "output", client, ledger,
        "research-codex-current", stage.ResearchConfiguration())
    assert prepared.frozen["code_profile"] == stage.CURRENT_CODE_PROFILE
    assert prepared.frozen["code"] == stage._code_fingerprints()


def test_legacy_prepare_resume_preserves_frozen_bytes_and_original_runtime(tmp_path):
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, lambda _: pytest.fail("No model request"))
    output = tmp_path / "output"
    config = stage.ResearchConfiguration(author_variant="separate")
    stage._prepare(source, output, client, ledger, "legacy-unit", config, False)
    def legacy_record(frozen):
        frozen.pop("code_profile")
        frozen["code"] = stage._code_fingerprints(stage.LEGACY_CODE_PROFILE)
    edit_frozen(output, legacy_record)
    before = (output / "run-manifest.json").read_bytes()
    state_before = (output / "runtime-state.json").read_bytes()
    resumed = stage._prepare(source, output, client, ledger, "legacy-unit", config, True)
    assert "code_profile" not in resumed.manifest["frozen"]
    assert resumed.integrity_current()
    assert (output / "run-manifest.json").read_bytes() == before
    assert (output / "runtime-state.json").read_bytes() == state_before


@pytest.mark.parametrize("dependency", ["pipeline/discovery/quest_record.py", "pipeline/evaluation/source_headers.py"])
def test_copied_dependency_change_invalidates_v2_resume_and_dispatch(tmp_path, monkeypatch, dependency):
    output, campaigns, config = make_resume(tmp_path, monkeypatch)
    copied = copied_code(tmp_path)
    monkeypatch.setattr(stage, "__file__", str(copied / "pipeline/research/stage.py"))
    frozen = read_manifest(output)["frozen"]
    before_current = stage._code_fingerprints()
    before_legacy = stage._code_fingerprints(stage.LEGACY_CODE_PROFILE)
    with (copied / dependency).open("ab") as stream:
        stream.write(b"\n# Isolated dependency mutation for exact-version regression.\n")
    assert stage._code_fingerprints() != before_current
    assert stage._code_fingerprints(stage.LEGACY_CODE_PROFILE) == before_legacy
    before = {path: path.read_bytes() for path in output.rglob("*") if path.is_file()}
    with pytest.raises(ResearchRuntimeError, match="changed"):
        service.load_research_resume(output, campaigns)
    run = stage._Run(output, None, None, output.name, config, None, None, {"frozen": frozen}, None)
    assert not run.integrity_current()
    assert {path: path.read_bytes() for path in output.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("legacy", [False, True])
def test_archive_status_exposes_recorded_identity_without_current_code_equality(tmp_path, monkeypatch, legacy):
    output = make_result(tmp_path)
    recorded = {"old-generator.py": sha256(b"old retained code").hexdigest()}
    def archived(frozen):
        frozen["code"] = recorded
        if not legacy:
            frozen["code_profile"] = stage.CURRENT_CODE_PROFILE
    manifest = read_manifest(output)
    archived(manifest["frozen"])
    manifest["frozen_digest"] = digest(manifest["frozen"])
    atomic_json(output / "run-manifest.json", manifest)
    # This fixture's report binds the frozen object independently.
    report_path = output / "guide-report.json"
    report = json.loads(report_path.read_bytes())
    report["frozen_digest"] = read_manifest(output)["frozen_digest"]
    atomic_bytes(report_path, json.dumps(report).encode())
    monkeypatch.setattr(stage, "_code_fingerprints", lambda *a, **k: pytest.fail("Archive is not current execution"))
    before = {path: path.read_bytes() for path in output.rglob("*") if path.is_file()}
    assert read_research_result(output).complete is False
    status = cli._research_status(output)
    assert status["code_profile"] == (stage.LEGACY_CODE_PROFILE if legacy else stage.CURRENT_CODE_PROFILE)
    assert status["code_sha256"] == digest(recorded)
    assert {path: path.read_bytes() for path in output.rglob("*") if path.is_file()} == before


def test_new_aag_preparation_freezes_writer_profile_without_upgrading_old_records(tmp_path):
    source = _sources(tmp_path / "aag-source")
    client, ledger = _client(tmp_path, lambda _: pytest.fail("No model request"))
    config = stage.ResearchConfiguration(publication_format="guide-v2")
    args = (source, tmp_path / "aag-output", client, ledger, "research-codex-aag-profiles", config)
    kwargs = {"section_scope": "at-a-glance", "section_page_id": "zone-example"}
    prepared = stage._preparation_inputs(*args, **kwargs)
    assert prepared.frozen["aag_stage_profile"] == "descriptive_aag_stage.v3"
    assert prepared.frozen["place_research_profile"] == "place_character_research.v2"
    assert prepared.frozen["aag_writer_profile"] == "aag_place_writer.v2"
    repeated = stage._preparation_inputs(*args, code_profile_record=prepared.frozen, **kwargs)
    assert repeated.frozen == prepared.frozen
    older = dict(prepared.frozen)
    older.pop("aag_writer_profile")
    preserved = stage._preparation_inputs(*args, code_profile_record=older, **kwargs)
    assert preserved.frozen == older
    bad = {**older, "aag_writer_profile": "unknown-writer-profile"}
    with pytest.raises(ValueError, match="Unknown frozen AAG writer profile"):
        stage._preparation_inputs(*args, code_profile_record=bad, **kwargs)
