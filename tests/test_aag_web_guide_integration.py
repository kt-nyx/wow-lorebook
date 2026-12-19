"""Fresh web provenance composes/cold-verifies without legacy caption proof."""
from __future__ import annotations

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest
from test_aag_web_core import candidate, factual, reader
from test_codex_web_client import WebRunner, make_client
from test_guide_composition_artifacts import fixture as body_fixture

from pipeline.aag.guide_adapter import (
    build_aag_task,
    ensure_web_component_for_basis,
    make_web_component,
    run_aag_for_basis,
    validate_web_component,
    web_component_hash,
    web_field_binding,
)
from pipeline.aag.service import generate_aag, result_snapshot_path
from pipeline.ai.codex_web_client import CodexWebClient
from pipeline.research.guide_authoring import finalize_bound_links
from pipeline.research.guide_authoring_artifacts import (
    GuideAuthoringArtifactsV2,
    HostCompositionProducerWeb,
    artifact_roots,
    make_composition_producer,
    read_model,
    validate_authoring_artifacts,
)
from pipeline.research.guide_body import assemble_guide
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_owner_inputs import owner_producer_binding
from pipeline.research.guide_workflow import save_guide_views
from pipeline.research.runtime import canonical_bytes


class RoleRunner(WebRunner):
    """Only external native process is mocked; receipts/parser/ledger are real."""

    def __call__(self, args, **kwargs):
        result = super().__call__(args, **kwargs)
        if "exec" not in args:
            return result
        self.dispatches[-1]["output_schema"] = json.loads(Path(args[args.index("--output-schema") + 1]).read_bytes())
        packet = json.loads(kwargs["input"])
        schema = self.dispatches[-1]["output_schema"]["properties"]["schema_version"].get("const")
        if "candidate" in packet:
            value = factual(packet["candidate"]["text"])
            if packet.get("compatibility_check") and getattr(self, "reject_compatibility", False):
                value["criteria"]["local_spoilers"].update(state="fail",
                    explanation="This changed local context makes the exact description unsafe.",
                    correction="Withhold this candidate under the changed local context.")
        elif "text" in packet:
            value = reader(packet["text"])
        else:
            value = candidate("Moss-hung boughs shelter a tranquil woodland." if packet.get("correction", {}).get("owner_feedback")
                else "Ancient trees shelter a quiet woodland.")
            if packet.get("task", {}).get("purpose_policy") in {"aag_web_author.v11", "aag_web_author.v12", "aag_web_author.v13"}:
                value["source_account"] = []
        if schema == "aag_web_reader_assessment.v2":
            value["schema_version"] = schema
            value["criteria"] = {name: {"grade": "below_standard" if item["state"] == "fail" else "meets_standard",
                "visible_quote": item["visible_quote"], "explanation": item["explanation"],
                "required_change": item["correction"]} for name, item in value["criteria"].items()}
        elif schema == "aag_web_fact_assessment.v2":
            value["schema_version"] = schema
            value["criteria"]["representative_scope"] = deepcopy(value["criteria"]["factual_support"])
            if packet.get("compatibility_check") and getattr(self, "reject_scope", False):
                value["criteria"]["representative_scope"].update(state="fail",
                    correction="Remove or broaden the incidental room claim to describe the actual region.")
            value["criteria"] = {name: {"state": item["state"], "explanation": item["explanation"],
                "visible_quote": item["visible_quote"], "checked_claim": item["visible_quote"],
                "evidence_basis": "visible_text" if name == "in_world" else "direct_source",
                "required_constraint": item["correction"]} for name, item in value["criteria"].items()}
        text = json.dumps(value, ensure_ascii=False)
        final = Path(args[args.index("--output-last-message") + 1])
        final.write_text(text, encoding="utf-8")
        events = [json.loads(line) for line in result.stdout.splitlines()]
        for event in events:
            if event.get("item", {}).get("id") == "final":
                event["item"]["text"] = text
        return subprocess.CompletedProcess(args, result.returncode,
            b"\n".join(canonical_bytes(event) for event in events) + b"\n", result.stderr)


def composed_web(tmp_path, monkeypatch, *, purpose_policy=None, trial_selection=None):
    f = body_fixture(tmp_path / "body", monkeypatch)
    native = tmp_path / "native"
    native.mkdir()
    web, ledger, _ = make_client(native, monkeypatch,
        RoleRunner(input_tokens=1000, output_tokens=200),
        **({"execution_profile": "aag_web_execution.v2", "trial_profile": trial_selection.schema_version}
            if trial_selection is not None else {}))
    public = CodexWebClient(ledger, executable=web._base.executable,
        runner=RoleRunner(tool=None, input_tokens=1000, output_tokens=200), allow_web=False,
        **({"timeout_seconds": 600} if trial_selection is not None else {}))
    task, safety = build_aag_task(f.base.f.basis, depiction_key="standing", purpose_policy=purpose_policy)
    child = f.run.directory / "editorial/zone-valley/aag-web"
    result = generate_aag(task, safety, web_client=web, reader_client=public,
        ledger=ledger, run_id="one", run_dir=child,
        **({"trial_selection": trial_selection} if trial_selection is not None else {}))
    assert result.ready
    snapshot = result_snapshot_path(result, child)
    component = make_web_component(basis=f.base.f.basis, result=result, depiction_key="standing",
        result_path=snapshot.relative_to(f.run.directory).as_posix(), result_raw=snapshot.read_bytes(),
        result_base_dir=child.relative_to(f.run.directory).as_posix())
    f.run.save(component.component_path, component.model_dump(mode="json"))
    bound, receipt = assemble_guide(f.body, component, assignment=component.assignment,
        selection=f.base.f.selection, plan=f.base.f.plan, library=f.run.library,
        lore_targets=[], source_packet=f.bound.source_packet)
    prepared = finalize_bound_links(bound, [], library=f.run.library)
    paths = {**f.paths, "caption_assignment_path": component.component_path,
        "prepared_caption_path": component.component_path,
        "composition_receipt_path": "editorial/zone-valley/guide-web-composition.json",
        "assembled_draft_path": "editorial/zone-valley/guide-web-draft.json"}
    f.run.save(paths["composition_receipt_path"], receipt.model_dump(mode="json"))
    f.run.save(paths["assembled_draft_path"], {"schema_version": "guide_host_composed_draft.v1",
        "payload": bound.draft.model_dump(mode="json")})
    bound_path = "editorial/zone-valley/guide-web-bound.json"
    f.run.save(bound_path, bound.model_dump(mode="json"))
    saved = save_guide_views(f.run, prepared, revision="web")
    producer = make_composition_producer(f.run, **paths)
    authored = GuideAuthoringArtifactsV2(page_id="zone-valley", depiction_key="standing", revision_key="web",
        producer=producer, selection=f.value.selection, plan_proposal=f.value.plan_proposal,
        prepared_plan=f.value.prepared_plan, draft=producer.assembled_draft,
        bound_prose=owner_producer_binding(f.run, bound_path),
        saved_output=GuideArtifactBinding.model_validate(saved["saved_output"]),
        link_state="compiled", effective_links=None)
    f.web_client, f.public_client, f.aag_ledger = web, public, ledger
    return f, component, bound, authored, prepared


def test_minimal_task_cannot_inherit_story_representation_or_old_notes(tmp_path, monkeypatch):
    f = body_fixture(tmp_path, monkeypatch)
    basis = f.base.f.basis
    changed = basis.brief.model_copy(deep=True)
    changed.depiction.representation = "PRIVATE PILOT STORY SENTINEL AND FACTION STATUS"
    from dataclasses import replace
    task, safety = build_aag_task(replace(basis, brief=changed))
    assert "SENTINEL" not in json.dumps(task.model_dump(mode="json"))
    assert "SENTINEL" in json.dumps(safety.model_dump(mode="json"))
    assert set(task.model_dump()) == {"schema_version", "subject", "depiction", "identity_urls",
        "locale", "purpose_policy", "source_policy"}


def test_saved_nontrial_component_cannot_silently_upgrade_or_reuse_under_a_trial(tmp_path, monkeypatch):
    from pipeline.aag.contracts import AagTrialSelection

    f, component, _, _, _ = composed_web(tmp_path, monkeypatch)
    f.run.manifest["frozen"]["aag_trial_selection"] = AagTrialSelection(
        purpose_policy="aag_web_author.v12").model_dump(mode="json")
    monkeypatch.setattr("pipeline.aag.execution.build_aag_clients", lambda *args, **kwargs: pytest.fail("Dispatched clients"))
    with pytest.raises(ValueError, match="new named work"):
        ensure_web_component_for_basis(f.run, f.base.f.basis, component)
    with pytest.raises(ValueError, match="new named work"):
        run_aag_for_basis(f.run, f.base.f.basis, correction_feedback=["Adjust the picture"], prior_component=component)


def test_real_web_receipts_cold_compose_without_legacy_caption_phase(tmp_path, monkeypatch):
    f, component, bound, authored, prepared = composed_web(tmp_path, monkeypatch)
    assert isinstance(authored.producer, HostCompositionProducerWeb)
    assert "caption_phase" not in authored.producer.model_dump()
    assert "caption_assignment" not in authored.producer.model_dump()
    assert all(row.field_path != "/at_a_glance/text" for row in bound.draft.field_evidence)
    assert bound.field_sources["/at_a_glance/text"] == []
    assert bound.source_packet["aag_web_component"] == web_field_binding(component)
    assert validate_authoring_artifacts(authored, artifact_roots(f.run, f.owner)) == prepared
    assert prepared.page.at_a_glance.segments == []


@pytest.mark.parametrize("purpose_policy", ["aag_web_author.v1", "aag_web_author.v2", "aag_web_author.v3", "aag_web_author.v5", "aag_web_author.v6", "aag_web_author.v7", "aag_web_author.v8", "aag_web_author.v9", "aag_web_author.v10"])
def test_recorded_component_remains_valid_when_new_tasks_default_to_selected_v4(tmp_path, monkeypatch, purpose_policy):
    f, component, _, _, _ = composed_web(tmp_path, monkeypatch, purpose_policy=purpose_policy)
    assert build_aag_task(f.base.f.basis)[0].purpose_policy == "aag_web_author.v4"
    assert component.assignment.task["purpose_policy"] == purpose_policy
    validate_web_component(component, basis=f.base.f.basis, root=f.run.directory)
    monkeypatch.setattr("pipeline.aag.execution.build_aag_clients",
                        lambda _: pytest.fail("Unchanged recorded policy must not cause a new model operation"))
    assert ensure_web_component_for_basis(f.run, f.base.f.basis, component) == component


@pytest.mark.parametrize("fault", ["text", "safety", "snapshot"])
def test_web_component_rejects_changed_text_context_or_result_bytes(tmp_path, monkeypatch, fault):
    f, component, _, _, _ = composed_web(tmp_path, monkeypatch)
    value = component.model_copy(deep=True)
    if fault == "text":
        value.web_result["rounds"][-1]["candidate"]["text"] = "A false new description."
    elif fault == "safety":
        value.assignment.safety_context["local_opening"] = "Different initial story situation"
        value.component_sha256 = web_component_hash(value)
    else:
        path = f.run.directory / value.result_path
        raw = json.loads(path.read_bytes())
        raw["state"] = "needs_revision"
        path.write_bytes(canonical_bytes(raw))
    with pytest.raises(ValueError):
        validate_web_component(value, root=f.run.directory)


def test_new_component_decode_keeps_assignment_distinct_from_legacy_contract(tmp_path, monkeypatch):
    f, component, _, authored, _ = composed_web(tmp_path, monkeypatch)
    from pipeline.research.guide_caption import CaptionAssignment, PreparedCaption
    roots = artifact_roots(f.run, f.owner)
    assert read_model(authored.producer.prepared_caption, roots, PreparedCaption) == component
    assignment = read_model(authored.producer.caption_assignment, roots, CaptionAssignment)
    assert assignment.schema_version == "aag_web_assignment.v1"
    assert assignment.source_records == [] and assignment.approved_lore_targets == []


@pytest.mark.parametrize("purpose_policy", ["aag_web_author.v1", "aag_web_author.v2", "aag_web_author.v3", "aag_web_author.v4", "aag_web_author.v5", "aag_web_author.v6", "aag_web_author.v7", "aag_web_author.v8", "aag_web_author.v9", "aag_web_author.v10", "aag_web_author.v11"])
def test_full_and_isolated_paths_make_identical_actual_role_requests(tmp_path, monkeypatch, purpose_policy):
    import time
    from types import SimpleNamespace

    from pipeline.aag.contracts import AagSafetyContext, AagTask

    f = body_fixture(tmp_path / "body", monkeypatch)
    native = tmp_path / "native"
    native.mkdir()
    web, ledger, web_runner = make_client(native, monkeypatch,
        RoleRunner(input_tokens=1000, output_tokens=200))
    public_runner = RoleRunner(tool=None, input_tokens=1000, output_tokens=200)
    public = CodexWebClient(ledger, executable=web._base.executable, runner=public_runner, allow_web=False)
    monkeypatch.setattr("pipeline.aag.execution.build_aag_clients", lambda run: (web, public))

    class FullRun:
        directory = tmp_path / "full"
        manifest = {"frozen": {"run_id": "one"}, "artifacts": {}}
        state = SimpleNamespace(data={"deadline": time.time() + 5000})

        def save_exact(self, relative, data):
            path = self.directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                assert path.read_bytes() == data
            else:
                path.write_bytes(data)

        def save(self, relative, value):
            self.save_exact(relative, canonical_bytes(value) + b"\n")

    full = FullRun()
    full.ledger = ledger
    component = run_aag_for_basis(full, f.base.f.basis, purpose_policy=purpose_policy)
    full_web = deepcopy(web_runner.dispatches)
    full_reader = deepcopy(public_runner.dispatches)
    task = AagTask.model_validate(component.assignment.task)
    safety = AagSafetyContext.model_validate(component.assignment.safety_context)
    ledger.attach_run("two", max_calls=13, max_tokens=6_000_000)
    standalone = generate_aag(task, safety, web_client=web, reader_client=public,
        ledger=ledger, run_id="two", run_dir=tmp_path / "isolated")
    assert standalone.ready
    for previous, current in zip(full_web, web_runner.dispatches[len(full_web):], strict=True):
        assert {key: previous[key] for key in ("payload", "instructions", "output_schema")} == {
            key: current[key] for key in ("payload", "instructions", "output_schema")}
    for previous, current in zip(full_reader, public_runner.dispatches[len(full_reader):], strict=True):
        assert {key: previous[key] for key in ("payload", "instructions", "output_schema")} == {
            key: current[key] for key in ("payload", "instructions", "output_schema")}


@pytest.mark.parametrize("optional_quality", [True, False])
def test_fresh_full_workflow_reaches_readiness_without_legacy_review_attribute(tmp_path, monkeypatch, optional_quality):
    from hashlib import sha256

    from test_guide_quality_workflow import quality_case

    from pipeline.ai import codex_research_client

    captured = []
    if not optional_quality:
        monkeypatch.setattr("pipeline.research.guide_quality_policy.guide_quality_enabled", lambda run: False)

    def clients(run):
        # Existing body/owner fixture uses the legacy qualified executable;
        # the separate web-native seam explicitly qualifies its exact bytes.
        monkeypatch.setattr(codex_research_client, "QUALIFIED_DESKTOP_CLI_SHA256",
            sha256(run.client.executable.read_bytes()).hexdigest())
        web = CodexWebClient(run.ledger, executable=run.client.executable,
            runner=RoleRunner(input_tokens=1000, output_tokens=200))
        public = CodexWebClient(run.ledger, executable=run.client.executable,
            runner=RoleRunner(tool=None, input_tokens=1000, output_tokens=200), allow_web=False)
        captured.append((web, public))
        return web, public

    monkeypatch.setattr("pipeline.aag.execution.build_aag_clients", clients)
    run, body_runner, _, result, _ = quality_case(tmp_path, monkeypatch)
    try:
        assert result["status"] == "preview_ready", result
        assert result["complete"] and not result["human_approval"]
        assert captured and body_runner.body_calls == 1
        assert body_runner.caption_calls == 0
        assert "submit_caption_observations" not in body_runner.terminals
        assert "submit_guide_caption" not in body_runner.terminals
        assert body_runner.source_reviews == 1
        assert body_runner.terminals.count("submit_guide_reader_review") == 6
    finally:
        run.sources.close()


def test_aag_only_correction_reuses_body_and_its_exact_effective_page(tmp_path, monkeypatch):
    from pipeline.aag.contracts import AagWebResult

    f, component, bound, _, before = composed_web(tmp_path, monkeypatch)
    prior = AagWebResult.model_validate(component.web_result)
    revised = generate_aag(prior.task, prior.safety_context, web_client=f.web_client,
        reader_client=f.public_client, ledger=f.aag_ledger, run_id=prior.run_id,
        run_dir=Path(prior.run_dir), correction_feedback=["Clarify the already supported whole-place picture."],
        correction_from_result_sha256=prior.result_sha256)
    snapshot = result_snapshot_path(revised)
    current = make_web_component(basis=f.base.f.basis, result=revised, depiction_key="standing",
        result_path=snapshot.relative_to(f.run.directory).as_posix(), result_raw=snapshot.read_bytes(),
        result_base_dir=component.result_base_dir)
    changed, receipt = assemble_guide(f.body, current, assignment=current.assignment,
        selection=f.base.f.selection, plan=f.base.f.plan, library=f.run.library,
        lore_targets=[], source_packet=bound.source_packet)
    after = finalize_bound_links(changed, [], library=f.run.library)
    assert after.page.at_a_glance.text != before.page.at_a_glance.text
    a, b = after.page.model_dump(mode="json"), before.page.model_dump(mode="json")
    a.pop("at_a_glance")
    b.pop("at_a_glance")
    assert a == b
    assert receipt.body_producer == f.body.producer
    assert revised.task_execution_id == prior.task_execution_id and revised.deadline == prior.deadline
    assert len(revised.rounds) == 2


def test_web_field_proof_cannot_authorize_other_fields_or_be_required_as_wiki_ids(tmp_path, monkeypatch):
    from pipeline.aag.guide_adapter import web_review_context
    from pipeline.research.guide_review import GuideSourceReview, validate_source_review

    _, component, _, _, _ = composed_web(tmp_path, monkeypatch)
    assessment = GuideSourceReview(fields=[
        {"field_paths": ["/at_a_glance/text"], "verdict": "supported", "evidence_ids": [],
            "reason": "The exact separate web component supports this public description."},
        {"field_paths": ["/currently/text"], "verdict": "supported", "evidence_ids": ["body-original"],
            "reason": "The body retains its original source proof."}],
        projections=[{"view_keys": ["view"], "verdict": "supported", "evidence_ids": ["body-original"],
            "reason": "The body projection retains its original sources."}], findings=[], open_questions=[],
        rank_coverage_decisions=[], required_entries_reviewed=True, disposition="pass", notes=[])
    options = {"field_paths": {"/at_a_glance/text", "/currently/text"}, "view_keys": {"view"}}
    with pytest.raises(ValueError, match="original evidence"):
        validate_source_review(assessment, **options)
    validate_source_review(assessment, aag_web_review=web_review_context(component), **options)
    assessment.fields[1].evidence_ids = []
    with pytest.raises(ValueError, match="original evidence"):
        validate_source_review(assessment, aag_web_review=web_review_context(component), **options)


@pytest.mark.parametrize("safe,trial", [(True, False), (False, False), (True, True), (False, True)])
def test_changed_material_context_gets_one_checker_only_and_cannot_reuse_old_clearance(tmp_path, monkeypatch, safe, trial):
    from dataclasses import replace

    from pipeline.aag.contracts import AagTrialSelection
    from pipeline.research.stage import _Run

    selection = AagTrialSelection(purpose_policy="aag_web_author.v12") if trial else None
    f, component, _, _, _ = composed_web(tmp_path, monkeypatch,
        purpose_policy=selection.purpose_policy if selection else None, trial_selection=selection)
    if selection is not None:
        f.run.manifest["frozen"]["aag_trial_selection"] = selection.model_dump(mode="json")
    original = deepcopy(component.web_result)
    author_before = len(f.web_client.runner.dispatches)
    reader_before = len(f.public_client.runner.dispatches)
    if trial:
        f.web_client.runner.reject_scope = not safe
    else:
        f.web_client.runner.reject_compatibility = not safe
    f.run.ledger = f.aag_ledger
    f.run.save_exact = lambda relative, raw: _Run.save_exact(f.run, relative, raw)
    monkeypatch.setattr("pipeline.aag.execution.build_aag_clients", lambda run, **kwargs: (f.web_client, f.public_client))
    basis = f.base.f.basis
    brief, boundary = basis.brief.model_copy(deep=True), basis.boundary.model_copy(deep=True)
    brief.depiction.local_situation = boundary.entry_situation = "A different checked initial local situation."
    changed = replace(basis, brief=brief, boundary=boundary)
    revised = ensure_web_component_for_basis(f.run, changed, component)
    assert revised.web_result == original
    assert revised.result.text == component.result.text
    assert len(f.web_client.runner.dispatches) == author_before + 1
    assert len(f.public_client.runner.dispatches) == reader_before
    assert revised.compatibility["task_execution_id"] == original["task_execution_id"]
    assert revised.compatibility["deadline"] == original["deadline"]
    assert revised.ready == safe
    if trial:
        assert revised.compatibility["assessment"]["schema_version"] == "aag_web_fact_assessment.v2"
        assert revised.compatibility["assessment"]["criteria"]["representative_scope"]["state"] == ("pass" if safe else "fail")
    if safe:
        validate_web_component(revised, basis=changed, root=f.run.directory)
        assert ensure_web_component_for_basis(f.run, changed, revised) == revised
        assert len(f.web_client.runner.dispatches) == author_before + 1
    else:
        assert revised.report["status"] == "needs_revision"
        with pytest.raises(ValueError, match="checked task or safety"):
            validate_web_component(revised, basis=changed, root=f.run.directory)
