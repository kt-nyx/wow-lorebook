"""Explicit correction CLI/reader boundaries, without a native coordinator call."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from types import ModuleType

import pytest
from test_guide_correction_contracts import correction as correction
from typer.testing import CliRunner

from pipeline import cli
from pipeline.ai.config import AISettings
from pipeline.research import commands, service
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionCheckResult,
    GuideDecisionSuccessor,
)
from pipeline.research.results import read_research_result, resolve_research_result
from pipeline.research.runtime import atomic_json, digest
from pipeline.research.stage import ResearchConfiguration


def correction_result(tmp_path, correction, *, complete=False):
    original, _, _ = correction
    output = tmp_path / original.execution.child_run_id
    config = asdict(ResearchConfiguration(publication_format="guide-v2"))
    request = original.model_copy(update={"execution": original.execution.model_copy(update={
        "configuration": config, "output_path": str(output)})})
    lineage = dict(schema_version="guide_correction_lineage.v1", root_run_id=request.correction_root_run_id,
        root_manifest_raw_sha256=request.root_manifest.raw_sha256, parent_run_id=request.parent_run_id,
        parent_manifest_raw_sha256=request.parent_manifest.raw_sha256, page_id=request.page_id,
        request_sha256=digest(request.model_dump(mode="json")), import_specification_sha256=digest("import"),
        claim_sha256=digest("claim"), absolute_deadline_unix=request.execution.absolute_deadline_unix)
    frozen = {"run_id": request.execution.child_run_id, "configuration": config, "guide_correction_lineage": lineage}
    atomic_json(output / "checks/owner.json", {"fixture": "synthetic owning check"})
    owner = GuideArtifactBinding(root_id="child", path="checks/owner.json",
        raw_sha256=sha256((output / "checks/owner.json").read_bytes()).hexdigest(),
        canonical_payload_sha256=digest({"fixture": "synthetic owning check"}))
    checks = tuple(GuideCorrectionCheckResult(check=check, status="passed" if complete or check == "owner_validation" else "missing",
        artifact=owner if complete or check == "owner_validation" else None) for check in request.required_checks)
    successor = GuideDecisionSuccessor(request_sha256=lineage["request_sha256"],
        import_specification_sha256=lineage["import_specification_sha256"], parent_run_id=request.parent_run_id,
        correction_root_run_id=request.correction_root_run_id, child_run_id=request.execution.child_run_id,
        page_id=request.page_id, owner=request.owner, kind=request.kind, owner_decision="accepted", selected_result="successor",
        changes=(), preserved_records=request.preserved_records, source_additions=(), reuse_receipts=(), output_artifacts=(),
        checks=checks, prose_changed=False, binding_only_revalidation=True)
    atomic_json(output / "correction/request.json", request.model_dump(mode="json"))
    atomic_json(output / "correction/successor.json", successor.model_dump(mode="json"))
    atomic_json(output / "guides/page.json", {"private_fixture": "PRIVATE_ACTOR_SENTINEL"})
    report = dict(schema_version="guide_correction_report.v1", route="research-guide-correction",
        run_id=request.execution.child_run_id, frozen_digest=digest(frozen), lineage=lineage,
        complete=complete, status="preview_ready" if complete else "incomplete", human_approval=False,
        correction_receipt="correction/successor.json", pages={request.page_id: {"page": "guides/page.json"}})
    atomic_json(output / "guide-report.json", report)
    artifacts = {path.relative_to(output).as_posix(): sha256(path.read_bytes()).hexdigest()
                 for path in output.rglob("*.json")}
    atomic_json(output / "run-manifest.json", dict(schema_version="research_run.v1", frozen=frozen,
        frozen_digest=digest(frozen), artifacts=artifacts))
    return output, request, read_research_result(output)


def edit_result(output, relative, change, *, rehash=True):
    path = output / relative
    value = json.loads(path.read_bytes())
    change(value)
    atomic_json(path, value)
    if rehash:
        manifest = json.loads((output / "run-manifest.json").read_bytes())
        manifest["artifacts"][relative] = sha256(path.read_bytes()).hexdigest()
        atomic_json(output / "run-manifest.json", manifest)


def test_cold_reader_does_not_treat_unbound_retest_metadata_as_authority(tmp_path, correction):
    output, _, _ = correction_result(tmp_path, correction)
    manifest = json.loads((output/'run-manifest.json').read_bytes())
    manifest['frozen']['guide_implementation_retest'] = {'schema_version': 'qualified_implementation_retest.v1'}
    manifest['frozen_digest'] = digest(manifest['frozen'])
    report = json.loads((output/'guide-report.json').read_bytes())
    report['frozen_digest'] = manifest['frozen_digest']
    atomic_json(output/'guide-report.json', report)
    manifest['artifacts']['guide-report.json'] = sha256((output/'guide-report.json').read_bytes()).hexdigest()
    atomic_json(output/'run-manifest.json', manifest)
    with pytest.raises(ValueError, match='Saved implementation retest authority or reuse evidence is missing'):
        read_research_result(output)


@pytest.mark.parametrize("retest", [False, True])
@pytest.mark.parametrize("owner_bundle", [False, True])
def test_service_forwards_explicit_roots_without_constructing_normal_client(tmp_path, correction, monkeypatch, retest, owner_bundle):
    output, request, expected = correction_result(tmp_path, correction)
    module = ModuleType("pipeline.research.guide_corrections")
    captured = {}
    def coordinate(request_path, parent_root, seed_root, **kwargs):
        captured.update(request_path=request_path, parent_root=parent_root, seed_root=seed_root, **kwargs)
        return expected
    module.execute_guide_correction = coordinate
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(service, "CodexResearchClient", lambda *a, **k: pytest.fail("Service wrapper must not create a client"))
    settings = AISettings(request_timeout_seconds=17)
    roots = {"base": tmp_path / "explicit-base"}
    extra = {"implementation_retest": tmp_path / "explicit-retest.json"} if retest else {}
    if owner_bundle:
        extra["owner_input_bundle"] = tmp_path / "verified-owner-inputs.json"
    result = service.execute_guide_correction(output / "correction/request.json", tmp_path / "parent",
        tmp_path / "seed", campaign_root=tmp_path / "campaign", settings=settings, lineage_roots=roots, **extra)
    assert result is expected
    assert captured == dict(request_path=output / "correction/request.json", parent_root=tmp_path / "parent",
        seed_root=tmp_path / "seed", campaign_root=tmp_path / "campaign", settings=settings, lineage_roots=roots, **extra)


@pytest.mark.parametrize("complete", [False, True])
@pytest.mark.parametrize("retest", [False, True])
@pytest.mark.parametrize("owner_bundle", [False, True])
def test_cli_uses_original_request_and_explicit_named_lineage_roots(tmp_path, correction, monkeypatch, complete, retest, owner_bundle):
    output, request, result = correction_result(tmp_path, correction, complete=complete)
    roots_file = tmp_path / "lineage-roots.json"
    roots = {"base22": str(tmp_path / "explicit-base"), "extension27": str(tmp_path / "explicit-extension")}
    atomic_json(roots_file, roots)
    captured = {}
    def coordinate(request_path, parent_root, seed_root, **kwargs):
        captured.update(request_path=request_path, parent_root=parent_root, seed_root=seed_root, **kwargs)
        return result
    monkeypatch.setattr(commands, "execute_guide_correction", coordinate)
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings(request_timeout_seconds=17))
    args = ["research-correct", "--request", str(output / "correction/request.json"),
        "--parent-root", str(tmp_path / "parent"), "--seed-root", str(tmp_path / "seed"),
        "--campaign-root", str(tmp_path / "campaign"), "--lineage-roots", str(roots_file)]
    if retest:
        args.extend(["--implementation-retest", str(tmp_path / "explicit-retest.json")])
    if owner_bundle:
        args.extend(["--owner-input-bundle", str(tmp_path / "verified-owner-inputs.json")])
    response = CliRunner().invoke(cli.app, args)
    assert response.exit_code == (0 if complete else 1), response.output
    summary = json.loads(response.output)
    assert summary["route"] == "research-guide-correction" and summary["report"] == str(output / "guide-report.json")
    assert summary["run_id"] == request.execution.child_run_id
    assert "PRIVATE_ACTOR_SENTINEL" not in response.output
    assert captured["lineage_roots"] == {key: Path(value) for key, value in roots.items()}
    assert captured["settings"].request_timeout_seconds == 17  # Coordinator restores/checks the request profile.
    assert captured.get("implementation_retest") == (tmp_path / "explicit-retest.json" if retest else None)
    assert captured.get("owner_input_bundle") == (tmp_path / "verified-owner-inputs.json" if owner_bundle else None)
    assert CliRunner().invoke(cli.app, args).exit_code == (0 if complete else 1)


@pytest.mark.parametrize("bad", ["request", "roots-shape", "roots-relative", "roots-duplicate"])
def test_invalid_cli_input_precedes_coordinator(tmp_path, correction, monkeypatch, bad):
    output, _, _ = correction_result(tmp_path, correction)
    roots = tmp_path / "roots.json"
    atomic_json(roots, {})
    if bad == "request":
        edit_result(output, "correction/request.json", lambda value: value.update(unrecognized="PRIVATE_ACTOR_SENTINEL"))
    elif bad == "roots-shape":
        atomic_json(roots, ["not a named mapping"])
    elif bad == "roots-relative":
        atomic_json(roots, {"base": "relative/not-selected"})
    else:
        roots.write_text('{"base":"C:/one","base":"C:/two"}', encoding="utf-8")
    monkeypatch.setattr(commands, "execute_guide_correction", lambda *a, **k: pytest.fail("Invalid input reached coordinator"))
    response = CliRunner().invoke(cli.app, ["research-correct", "--request", str(output / "correction/request.json"),
        "--parent-root", str(tmp_path / "parent"), "--seed-root", str(tmp_path / "seed"),
        "--campaign-root", str(tmp_path / "campaign"), "--lineage-roots", str(roots)])
    assert response.exit_code != 0
    assert "PRIVATE_ACTOR_SENTINEL" not in response.output


def test_normal_resume_and_preview_reject_correction_before_native_or_ledger(tmp_path, correction, monkeypatch):
    output, request, _ = correction_result(tmp_path, correction)
    before = {path: path.read_bytes() for path in output.rglob("*") if path.is_file()}
    monkeypatch.setattr(service, "CodexResearchClient", lambda *a, **k: pytest.fail("No client for correction resume"))
    monkeypatch.setattr(service, "CodexCampaignLedger", lambda *a, **k: pytest.fail("No ledger for correction resume"))
    with pytest.raises(ValueError, match="research-correct"):
        service.load_research_resume(output, tmp_path / "campaign")
    with pytest.raises(ValueError, match="research-correct"):
        service.execute_research(tmp_path / "parent", output, run_id=output.name, settings=AISettings(),
            campaign_id="shared", campaign_root=tmp_path / "campaign", config=ResearchConfiguration(), resume=False)
    monkeypatch.setattr(commands, "_default_artifacts_runs_dir", lambda: output.parent)
    response = CliRunner().invoke(cli.app, ["research-resume", output.name])
    assert response.exit_code != 0 and "research-correct" in response.output
    assert {path: path.read_bytes() for path in output.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("bad", ["report-lineage", "request-hash", "successor-child", "successor-import", "unmanifested-request",
    "unmanifested-receipt", "wrong-page", "ordinary-route", "false-complete", "approval", "deadline", "config",
    "local-unmanifested", "local-hash", "local-canonical", "external-check"])
def test_correction_reader_rejects_conflicting_lineage_without_external_lookups(tmp_path, correction, bad):
    output, _, _ = correction_result(tmp_path, correction)
    if bad == "report-lineage":
        edit_result(output, "guide-report.json", lambda r: r["lineage"].update(parent_run_id="another-parent"))
    elif bad == "request-hash":
        edit_result(output, "correction/request.json", lambda r: r.update(depiction_key="another-opening"))
    elif bad == "successor-child":
        edit_result(output, "correction/successor.json", lambda r: r.update(child_run_id="research-codex-other"))
    elif bad == "successor-import":
        edit_result(output, "correction/successor.json", lambda r: r.update(import_specification_sha256="0" * 64))
    elif bad in {"unmanifested-request", "unmanifested-receipt"}:
        name = "correction/request.json" if bad == "unmanifested-request" else "correction/successor.json"
        edit_result(output, "run-manifest.json", lambda r: r["artifacts"].pop(name), rehash=False)
    elif bad == "wrong-page":
        edit_result(output, "guide-report.json", lambda r: r.update(pages={"another-page": {}}))
    elif bad == "ordinary-route":
        edit_result(output, "guide-report.json", lambda r: r.update(schema_version="guide_preview_report.v2", route="research-guide-preview"))
    elif bad == "false-complete":
        edit_result(output, "guide-report.json", lambda r: r.update(complete=True))
    elif bad == "approval":
        edit_result(output, "guide-report.json", lambda r: r.update(human_approval=True))
    elif bad == "deadline":
        edit_result(output, "correction/request.json", lambda r: r["execution"].update(absolute_deadline_unix=9999.0))
    elif bad == "config":
        edit_result(output, "correction/request.json", lambda r: r["execution"]["configuration"].update(guide_revision_limit=0))
    elif bad == "local-unmanifested":
        edit_result(output, "run-manifest.json", lambda r: r["artifacts"].pop("checks/owner.json"), rehash=False)
    elif bad == "local-hash":
        edit_result(output, "correction/successor.json", lambda r: r["checks"][0]["artifact"].update(raw_sha256="0" * 64))
    elif bad == "local-canonical":
        edit_result(output, "correction/successor.json", lambda r: r["checks"][0]["artifact"].update(canonical_payload_sha256="0" * 64))
    else:
        edit_result(output, "correction/successor.json", lambda r: r["checks"][0]["artifact"].update(root_id="unselected-parent"))
    with pytest.raises(ValueError):
        read_research_result(output)


def test_correction_result_never_routes_to_a_legacy_bundle(tmp_path, correction):
    output, _, result = correction_result(tmp_path, correction)
    assert result.bundle_path is None and result.pages["zone-fixture"]["manuscript_available"]
    with pytest.raises(ValueError, match="route/schema"):
        resolve_research_result(output, result.report, publication_format="legacy-v1")


def test_correction_status_is_read_only_and_never_release_approval(tmp_path, correction, monkeypatch):
    output, _, _ = correction_result(tmp_path, correction)
    before = {p: p.read_bytes() for p in output.rglob("*") if p.is_file()}
    monkeypatch.setattr(service, "CodexResearchClient", lambda *a, **k: pytest.fail("Status cannot create client"))
    status = cli._research_status(output)
    assert status["route"] == "research-guide-correction" and not status["release_certified"]
    assert not status["human_approval"] and status["publication"] == "pending"
    assert {p: p.read_bytes() for p in output.rglob("*") if p.is_file()} == before
