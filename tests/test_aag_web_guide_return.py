"""Supported saved-guide correction retains old body proof and shared usage.

Only the external native process is mocked for fresh AAG; the existing body
archive fixture retains its explicit native-producer seam. File manifests,
source finalization, native web receipts, ledger, output projection and cold
return verification all use production code.
"""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_aag_web_guide_integration as integration
from test_aag_web_core import candidate, reader
from typer.testing import CliRunner

from pipeline.aag.guide_return import (
    SavedWebGuide,
    _updated_page,
    load_saved_web_guide,
    verify_guide_return,
)
from pipeline.ai.codex_web_client import CodexWebClient
from pipeline.cli import app
from pipeline.contracts.guide_v2 import LoreReference, RichText
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_authoring import LoreLinkOccurrence
from pipeline.research.runtime import digest


def case(tmp_path, monkeypatch, *, trial=False):
    from pipeline.aag.contracts import AagTrialSelection

    selection = AagTrialSelection(purpose_policy="aag_web_author.v12") if trial else None
    original = tmp_path / "original"
    f, component, _, authored, prepared = integration.composed_web(original, monkeypatch,
        purpose_policy=selection.purpose_policy if selection else None, trial_selection=selection)
    relative = "editorial/zone-valley/fresh-return-parent.json"
    f.run.save(relative, authored.model_dump(mode="json"))
    parent_bytes = {path: (f.run.directory / path).read_bytes() for path in f.run.manifest["artifacts"]}
    ledger = CodexCampaignLedger(original / "native/ledger.json", "web-tests", max_calls=30, max_tokens=8_000_000)
    old_operations = deepcopy(ledger.summary()["operations"])
    executable = original / "native/codex.exe"
    web_runner = integration.RoleRunner(input_tokens=1000, output_tokens=200)
    reader_runner = integration.RoleRunner(tool=None, input_tokens=1000, output_tokens=200)
    web = CodexWebClient(ledger, executable=executable, runner=web_runner,
        **({"execution_profile": selection.web_execution_profile, "trial_profile": selection.schema_version} if selection else {}))
    reader = CodexWebClient(ledger, executable=executable, runner=reader_runner, allow_web=False,
        **({"timeout_seconds": 600} if trial else {}))
    monkeypatch.setattr(integration, "candidate", lambda *_args: candidate("Ancient trees arch over a secluded green valley."))
    monkeypatch.setattr("pipeline.aag.commands._existing_ledger", lambda campaign: ledger)
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", lambda: SimpleNamespace(enabled=True, codex_executable=executable))
    monkeypatch.setattr("pipeline.aag.execution.build_direct_aag_clients", lambda *_args, **_kwargs: (web, reader))
    output = tmp_path / "returned"
    arguments = ["aag-correct-guide", "--guide-run", str(f.run.directory), "--authoring-file", relative,
        "--feedback", "Make the woodland picture more spatially coherent.", "--output", str(output),
        "--budget-id", "web-tests", "--run-id", "saved-guide-return"]
    return SimpleNamespace(f=f, component=component, authored=authored, prepared=prepared, relative=relative,
        parent_bytes=parent_bytes, ledger=ledger, old_operations=old_operations, web_runner=web_runner,
        reader_runner=reader_runner, web=web, output=output, arguments=arguments)


@pytest.mark.parametrize("trial", [False, True])
def test_supported_cli_corrects_saved_guide_and_cold_verifies_exact_body_and_usage(tmp_path, monkeypatch, trial):
    f = case(tmp_path, monkeypatch, trial=trial)
    result = CliRunner().invoke(app, f.arguments)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["preview_available"] and report["aag_checks_complete"]
    assert report["whole_guide_review_pending"] and not report["whole_guide_approval"]
    assert not report["human_approval"] and not report["publication_approval"]
    receipt = verify_guide_return(f.output)
    page = json.loads((f.output / "page.json").read_bytes())
    assert page["at_a_glance"] == {"text": "Ancient trees arch over a secluded green valley.", "segments": []}
    assert {key: value for key, value in page.items() if key != "at_a_glance"} == {
        key: value for key, value in f.prepared.page.model_dump(mode="json").items() if key != "at_a_glance"}
    assert receipt["retained_body"] == f.authored.producer.prepared_body.model_dump(mode="json")
    replacement = json.loads((f.output / "aag/aag-result.json").read_bytes())
    if trial:
        assert replacement["client_profiles"] == f.component.web_result["client_profiles"]
        assert replacement["task"]["purpose_policy"] == "aag_web_author.v12"
        assert json.loads((f.output / "aag/aag-execution.json").read_bytes())["identity"]["trial_selection"]["purpose_policy"] == "aag_web_author.v12"
    assert replacement["initial_parent"]["result_sha256"] == f.component.web_result["result_sha256"]
    assert replacement["safety_context"] == f.component.assignment.safety_context
    assert replacement["task_execution_id"] != f.component.web_result["task_execution_id"]
    assert {path: (f.f.run.directory / path).read_bytes() for path in f.parent_bytes} == f.parent_bytes
    operations = f.ledger.summary()["operations"]
    assert operations[:len(f.old_operations)] == f.old_operations
    assert len(operations) == len(f.old_operations) + 3
    assert len(list((f.output / "views").glob("*.md"))) == 6
    calls = len(f.web_runner.dispatches) + len(f.reader_runner.dispatches)
    resumed = CliRunner().invoke(app, f.arguments)
    assert resumed.exit_code == 0, resumed.output
    assert len(f.web_runner.dispatches) + len(f.reader_runner.dispatches) == calls


def test_saved_return_inspection_needs_no_configuration_ledger_or_output(tmp_path, monkeypatch):
    f = case(tmp_path, monkeypatch)
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", lambda: pytest.fail("inspect reached native configuration"))
    monkeypatch.setattr("pipeline.aag.commands._existing_ledger", lambda *_: pytest.fail("inspect touched campaign"))
    result = CliRunner().invoke(app, [*f.arguments, "--inspect-only"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["model_dispatched"] is False
    assert not f.output.exists()
    assert not f.web_runner.dispatches and not f.reader_runner.dispatches


@pytest.mark.parametrize("fault", ["body", "view", "missing"])
def test_cold_return_rejects_changed_or_missing_output_without_writing(tmp_path, monkeypatch, fault):
    f = case(tmp_path, monkeypatch)
    result = CliRunner().invoke(app, f.arguments)
    assert result.exit_code == 0, result.output
    if fault == "body":
        path = f.output / "page.json"
        value = json.loads(path.read_bytes())
        value["name"] = "A changed unrelated name"
        path.write_text(json.dumps(value), encoding="utf-8")
    else:
        path = f.output / "views/alliance-concealed.md"
        if fault == "view":
            path.write_text("Changed reader view", encoding="utf-8")
        else:
            path.unlink()
    before = {p.relative_to(f.output): p.read_bytes() for p in f.output.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        verify_guide_return(f.output)
    assert {p.relative_to(f.output): p.read_bytes() for p in f.output.rglob("*") if p.is_file()} == before


def test_return_preserves_compiled_body_links_instead_of_rebuilding_original_intentions(tmp_path, monkeypatch):
    f = case(tmp_path, monkeypatch)
    saved = load_saved_web_guide(f.f.run.directory, f.relative)
    # Exercise the narrow replacement against a compiled body whose effective
    # link differs from its native intention. The full cold native/source chain
    # is exercised by the CLI test above; this checks the actual regression risk.
    prepared = saved.prepared.model_copy(deep=True)
    prepared.page.currently = RichText.model_validate({"text": "Sunspire stands over the valley.",
        "segments": [{"text": "Sunspire", "reference_id": "lore-sunspire"},
            {"text": " stands over the valley.", "reference_id": None}]})
    prepared.page.references = [LoreReference(id="lore-sunspire", wiki_url="https://warcraft.wiki.gg/wiki/Sunspire")]
    effective = LoreLinkOccurrence(field_path="/currently/text", exact_phrase="Sunspire", target_id="observed-city")
    prepared.link_assembly.assembled_proposals = [effective]
    prepared.link_assembly.assembled_proposals_sha256 = digest([effective.model_dump(mode="json")])
    selected = SavedWebGuide(saved.roots, saved.authoring, saved.record, prepared, saved.component)
    replacement = saved.component.model_copy(deep=True)
    replacement.web_result["rounds"][-1]["candidate"]["text"] = "A new short woodland picture."
    page = _updated_page(selected, replacement)
    assert page.currently == prepared.page.currently
    assert page.references == prepared.page.references
    assert prepared.link_assembly.original_proposals != prepared.link_assembly.assembled_proposals


def test_changed_resume_feedback_refuses_before_native_setup(tmp_path, monkeypatch):
    f = case(tmp_path, monkeypatch)
    first = CliRunner().invoke(app, f.arguments)
    assert first.exit_code == 0, first.output
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", lambda: pytest.fail("changed resume reached native setup"))
    changed = list(f.arguments)
    changed[changed.index("--feedback") + 1] = "Different correction is a new task."
    result = CliRunner().invoke(app, changed)
    assert result.exit_code != 0
    assert "original" in result.output and "feedback" in result.output and "limits" in result.output


def test_failed_caption_checks_keep_actual_draft_without_installing_a_preview(tmp_path, monkeypatch):
    f = case(tmp_path, monkeypatch)
    monkeypatch.setattr(integration, "reader", lambda text: reader(text, failure=True))
    result = CliRunner().invoke(app, f.arguments)
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["aag_state"] == "needs_revision" and not report["preview_available"]
    assert not (f.output / "page.json").exists() and not (f.output / "guide-return.json").exists()
    assert json.loads((f.output / "aag/aag-result.json").read_bytes())["rounds"][-1]["candidate"]["text"]
    assert {path: (f.f.run.directory / path).read_bytes() for path in f.parent_bytes} == f.parent_bytes


def test_cli_return_checks_current_compatible_safety_revision_instead_of_old_result_context(tmp_path, monkeypatch):
    from pipeline.aag.compatibility import check_aag_compatibility
    from pipeline.aag.contracts import AagSafetyContext, AagWebResult
    from pipeline.aag.guide_adapter import web_component_hash
    from pipeline.research.guide_authoring import finalize_bound_links
    from pipeline.research.guide_authoring_artifacts import make_composition_producer
    from pipeline.research.guide_body import assemble_guide
    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_owner_inputs import owner_producer_binding
    from pipeline.research.guide_workflow import save_guide_views

    f = case(tmp_path, monkeypatch)
    parent = AagWebResult.model_validate(f.component.web_result)
    context = AagSafetyContext.model_validate({**parent.safety_context.model_dump(mode="json"),
        "constraints": [*parent.safety_context.constraints, "Do not disclose the later identity revelation."],
        "previous_context_sha256": parent.safety_context_sha256})
    checked = check_aag_compatibility(parent, context, web_client=f.web, ledger=f.ledger)
    current = f.component.model_copy(deep=True)
    current.assignment.safety_context = context.model_dump(mode="json")
    current.compatibility = checked.model_dump(mode="json")
    current.component_sha256 = web_component_hash(current)
    f.f.run.save(current.component_path, current.model_dump(mode="json"))
    bound, receipt = assemble_guide(f.f.body, current, assignment=current.assignment,
        selection=f.f.base.f.selection, plan=f.f.base.f.plan, library=f.f.run.library,
        lore_targets=[], source_packet=f.f.bound.source_packet)
    prepared = finalize_bound_links(bound, [], library=f.f.run.library)
    paths = {**f.f.paths, "caption_assignment_path": current.component_path,
        "prepared_caption_path": current.component_path,
        "composition_receipt_path": "editorial/zone-valley/compat-return-composition.json",
        "assembled_draft_path": "editorial/zone-valley/compat-return-draft.json"}
    f.f.run.save(paths["composition_receipt_path"], receipt.model_dump(mode="json"))
    f.f.run.save(paths["assembled_draft_path"], {"schema_version": "guide_host_composed_draft.v1",
        "payload": bound.draft.model_dump(mode="json")})
    bound_path = "editorial/zone-valley/compat-return-bound.json"
    f.f.run.save(bound_path, bound.model_dump(mode="json"))
    saved = save_guide_views(f.f.run, prepared, revision="compat-return")
    producer = make_composition_producer(f.f.run, **paths)
    authored = f.authored.model_copy(update={"revision_key": "compat-return", "producer": producer, "draft": producer.assembled_draft,
        "bound_prose": owner_producer_binding(f.f.run, bound_path),
        "saved_output": GuideArtifactBinding.model_validate(saved["saved_output"])})
    relative = "editorial/zone-valley/compat-return-authoring.json"
    f.f.run.save(relative, authored.model_dump(mode="json"))
    arguments = list(f.arguments)
    arguments[arguments.index("--authoring-file") + 1] = relative
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 0, result.output
    replacement = json.loads((f.output / "aag/aag-result.json").read_bytes())
    assert replacement["safety_context"] == context.model_dump(mode="json")
    assert replacement["safety_context"] != parent.safety_context.model_dump(mode="json")
    assert verify_guide_return(f.output)["parent_component_sha256"] == current.component_sha256
