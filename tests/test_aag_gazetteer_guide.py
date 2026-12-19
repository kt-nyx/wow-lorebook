"""Full-guide adapters use exactly the same inputs as the standalone gazetteer."""
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from pipeline.aag import gazetteer, gazetteer_guide, guide_adapter
from pipeline.common.page_catalog import build_page_catalog
from pipeline.research import guide_workflow, stage
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import atomic_json

COAST = PageMetadata("zone-coast", "zone", "Test Coast", "https://example.org/coast")
VAULT = PageMetadata("instance-vault", "instance", "Test Vault", "https://example.org/vault", COAST.id)


def selection():
    members = [dict(id=p.id, name=p.name, slug=p.id.split("-")[1], parent_zone_id=p.parent_zone_id,
        kind="outdoor" if p.kind == "zone" else "dungeon") for p in (VAULT, COAST)]
    return dict(schema_version=gazetteer_guide.POLICY, members=members, evidence={
        member["id"]: dict(member=member.copy(), depiction_id="persistent-retail-opening",
            sources=[dict(url="https://example.org/source", support="Verified place and current scope")])
        for member in members})


def basis(page):
    def checked(**kwargs):
        return SimpleNamespace(model_dump=lambda **_: kwargs, constraints=[], **kwargs)
    return SimpleNamespace(metadata=page, reconciled=True, ready=True, phase_paths=["boundary.json"], blockers=[],
        inventory=checked(depiction_key="persistent-retail-opening"),
        brief=checked(depiction=checked(status="supported", local_situation="Private opening")),
        boundary=checked(disposition="pass", entry_situation="Private opening"))


def test_frozen_selection_is_explicit_and_cannot_be_mixed_or_reclassified():
    value = selection()
    config = stage.AagGazetteerResearchConfiguration(publication_format="guide-v2", aag_gazetteer_selection=value)
    assert stage.ResearchConfiguration.from_record(asdict(config)) == config
    for extra in ["aag_image_selection", "aag_trial_selection"]:
        with pytest.raises(ValueError, match="cannot be combined"):
            stage.ResearchConfiguration.from_record({**asdict(config), extra: {}})
    value["members"][0]["parent_zone_id"] = None
    with pytest.raises(ValueError, match="Scope evidence"):
        gazetteer_guide.validate_selection(value)
    value = selection()
    value["evidence"][COAST.id]["sources"][0]["url"] = "https://example.org/?token=abc"
    with pytest.raises(ValueError, match="credentials"):
        gazetteer_guide.validate_selection(value)


def test_catalog_preflight_and_late_conflict_hold_both_members(tmp_path, monkeypatch):
    value = selection()
    run = SimpleNamespace(directory=tmp_path, ledger=None,
        manifest={"frozen": {"aag_pipeline": "aag_web.v1", "aag_gazetteer_selection": value, "run_id": "test"}},
        save=lambda name, data: atomic_json(tmp_path / name, data),
        catalog=build_page_catalog(dict(entity_id=p.id, entity_type=p.kind, parent_zone_id=p.parent_zone_id)
            for p in [COAST, VAULT]))
    groups = []
    monkeypatch.setattr("pipeline.aag.gazetteer_clients.build_clients", lambda ledger: {})
    monkeypatch.setattr(gazetteer, "protect_groups", lambda ledger, run_id, selected: groups.extend(selected))
    with pytest.raises(ValueError):
        gazetteer_guide.preflight(run, {COAST.id: COAST})
    assert groups == []
    gazetteer_guide.preflight(run, {COAST.id: COAST, VAULT.id: VAULT})
    assert groups == [list(reversed(value["members"]))]
    gazetteer_guide.check_children(run, COAST.id, [replace(VAULT, instance_type="dungeon")])
    with pytest.raises(ValueError, match="instance type"):
        gazetteer_guide.check_children(run, COAST.id, [replace(VAULT, instance_type="raid")])
    pages = {key: {"complete": True} for key in [VAULT.id, COAST.id]}
    gazetteer_guide.mark_held_pages(run, pages)
    assert all(not row["complete"] for row in pages.values())
    with pytest.raises(ValueError, match="on hold"):
        guide_adapter.run_aag_for_basis(run, basis(VAULT))


def test_basis_only_exports_exact_context_without_writing(tmp_path, monkeypatch):
    saved = {}
    run = SimpleNamespace(state=SimpleNamespace(transition=lambda status: None),
        sources=SimpleNamespace(close=lambda: None), library=SimpleNamespace(registry_targets=lambda key: {}),
        catalog=SimpleNamespace(required_internal_links=[]), save=lambda name, value: saved.update({name: value}))
    def prepare(*args, **kwargs):
        assert kwargs == dict(section_scope="aag-basis", section_page_id=VAULT.id)
        return run
    monkeypatch.setattr(stage, "_prepare", prepare)
    monkeypatch.setattr(stage, "_fit_initial_primer", lambda run, key, packet: packet)
    monkeypatch.setattr(guide_workflow, "guide_page_metadata", lambda lib, key: VAULT)
    monkeypatch.setattr("pipeline.research.guide_research.research_guide_basis", lambda *args, **kw: basis(VAULT))
    for function in ["run_source_ready_at_a_glance", "compose_guide"]:
        monkeypatch.setattr(guide_workflow, function, lambda *a, **kw: pytest.fail("Unexpected authoring"))
    monkeypatch.setattr("pipeline.research.guide_entries.research_guide_entries",
        lambda *a, **kw: pytest.fail("Unexpected entry research"))
    contexts = guide_workflow.run_aag_basis_only(tmp_path / "seed", tmp_path / "run", page_id=VAULT.id,
        run_id="test", client=None, ledger=None, config=stage.ResearchConfiguration(publication_format="guide-v2"))
    value = selection()
    task = gazetteer_guide.build_task(value["members"][0], value["evidence"][VAULT.id])
    assert task.model_dump(mode="json") == saved["basis-task.json"]
    assert contexts == saved["safety-contexts.json"]
    assert contexts[VAULT.id]["local_opening"] == "Private opening"
    assert "Private" not in task.model_dump_json()


def _mock_clients(tmp_path, monkeypatch):
    import json

    from test_aag_gazetteer_editor import _client
    from test_aag_web_core import alignment_factual, alignment_reader

    from pipeline.aag import editor, gazetteer_checks, gazetteer_clients
    from pipeline.research.runtime import digest

    creative = _client(tmp_path, monkeypatch)
    creative.interrupt = False
    creative.ledger.protect = lambda *args, **kwargs: None
    checks = []
    first_receipts = {}
    verify_original = editor.verify_saved_web_session

    def verify(path, *, expected_request_fingerprint):
        req = json.loads((path.parent / "codex-request.json").read_bytes())
        assert digest(req) == expected_request_fingerprint
        value = json.loads(path.read_bytes())
        if req["role"] == "author":
            original = first_receipts.setdefault(req["operation_id"], path)
            value = verify_original(original, expected_request_fingerprint=digest(req)).value
        events = ({"type": "web_search"},) if req["role"].endswith("-checker") else ()
        return editor.WebSessionResult(value, {}, path, digest(req), events, False)

    def assessment(profile):
        def dispatch(*, run_dir, deadline, reservation_tokens, **req):
            key = req["operation_id"]
            text = req["payload"]["text"]
            value = alignment_reader(text)
            if key.endswith("-checker"):
                value = alignment_factual(text)
                value["claims"] = [dict(quote=text, meaning="Character", basis="direct_source",
                    urls=["https://example.org/region"])]
            req.update(execution={"profile": profile}, absolute_deadline=deadline,
                ledger_path=str(creative.ledger.path.resolve()))
            path = run_dir / "model-operations" / key / "codex-response-receipt.json"
            if not path.exists():
                checks.append(key)
                atomic_json(path.parent / "codex-request.json", req)
                atomic_json(path, value)
            return verify(path, expected_request_fingerprint=digest(req))
        return SimpleNamespace(run_json=dispatch, execution_record=lambda: {"profile": profile})

    monkeypatch.setattr(editor, "verify_saved_web_session", verify)
    monkeypatch.setattr(gazetteer_checks, "verify_saved_web_session", verify)
    monkeypatch.setattr(gazetteer_clients, "build_clients", lambda ledger: dict(creative=creative,
        checker=assessment(gazetteer.GAZETTEER_CHECKER_PROFILE),
        reader=assessment(gazetteer.GAZETTEER_READER_PROFILE)))
    return creative, checks


def test_checked_group_survives_guide_restart_context_recheck_and_owner_return(tmp_path, monkeypatch):
    import time
    from hashlib import sha256

    from test_aag_gazetteer_editor import CARD

    from pipeline.aag import service

    creative, checks = _mock_clients(tmp_path, monkeypatch)

    def new_run(name):
        return SimpleNamespace(directory=tmp_path / name, ledger=creative.ledger,
            manifest={"frozen": {"aag_pipeline": "aag_web.v1", "aag_gazetteer_selection": selection(),
                "run_id": name}, "artifacts": {}}, state=SimpleNamespace(data={"deadline": deadline}),
            save=None, save_exact=None)
    def bind(run):
        run.save = stage._Run.save.__get__(run)
        run.save_exact = stage._Run.save_exact.__get__(run)
        return run

    deadline = time.time() + 1000
    run = bind(new_run("guide"))
    component = guide_workflow.run_source_ready_at_a_glance(run, basis(COAST))
    assert component.ready and component.result.text == CARD["description"] + " "
    assert guide_adapter.web_review_context(component)["public_text"] == component.result.text
    run.prepared_aag_stages = {}
    assert guide_workflow.run_source_ready_at_a_glance(run, basis(COAST)) == component
    other = guide_workflow.run_source_ready_at_a_glance(run, basis(VAULT))
    assert other.ready and other.result.text == CARD["description"]
    assert len(creative.calls) == 3 and len(checks) == 4
    parent = SimpleNamespace(page_id=COAST.id, parent_root=run.directory,
        parent_manifest=SimpleNamespace(raw_sha256=sha256((run.directory / "run-manifest.json").read_bytes()).hexdigest()))
    child = bind(new_run("continuation"))
    assert gazetteer_guide.import_component(child, parent) == component
    changed = basis(COAST)
    changed.phase_paths = ["later-boundary.json"]
    updated = guide_adapter.ensure_web_component_for_basis(child, changed, component)
    assert len(checks) == 6 and updated.result.text == component.result.text
    prior = service.parse_aag_result(updated.web_result)
    result = gazetteer_guide.correct_saved_member(prior, prior.safety_context,
        prior_path=child.directory / updated.result_path, parent_base=child.directory / updated.result_base_dir,
        run_dir=tmp_path / "owner-return", ledger=child.ledger, run_id="return", deadline=deadline,
        feedback="Check whether this detail is supported.")
    assert result.ready and result.initial_parent.result_sha256 == prior.result_sha256
    assert len(creative.calls) == 3 and len(checks) == 8
    assert result.text == component.result.text


def test_c_component_flows_through_body_and_all_guide_reviews(tmp_path, monkeypatch):
    import test_guide_descriptive as descriptive
    import test_guide_quality_workflow as workflow
    from test_guide_entries import basis_for

    from pipeline.research.codex_runtime import CodexCampaignLedger

    creative, checks = _mock_clients(tmp_path, monkeypatch)
    member = dict(id="zone-grove", name="The Grove", slug="grove", kind="outdoor", parent_zone_id=None)
    evidence = selection()["evidence"][COAST.id]
    value = dict(schema_version=gazetteer_guide.POLICY, members=[member],
        evidence={member["id"]: {**evidence, "member": member}})

    def prepare(source, directory, client, ledger, run_id, config, *args, **kwargs):
        config = stage.AagGazetteerResearchConfiguration(**asdict(replace(config, codex_run_max_tokens=20_000_000)),
            aag_gazetteer_selection=value)
        creative.ledger.campaign_id, creative.ledger.path = ledger.campaign_id, ledger.path
        return stage._prepare(source, directory, client, ledger, run_id, config, *args, **kwargs)

    monkeypatch.setattr(workflow, "_prepare", prepare)
    monkeypatch.setattr(workflow, "CodexCampaignLedger", lambda path, name, **kw:
        CodexCampaignLedger(path, name, max_calls=100, max_tokens=20_000_000))
    monkeypatch.setattr(descriptive, "basis_for", lambda lib, meta:
        basis_for(lib, meta, depiction="persistent-retail-opening"))
    monkeypatch.setattr("pipeline.aag.execution.build_aag_clients", lambda *a, **kw: pytest.fail("V4 path"))
    run, runner, _, result, _ = workflow.quality_case(tmp_path, monkeypatch)
    try:
        assert result["complete"] and not result["human_approval"]
        assert runner.caption_calls == 0 and runner.body_calls == runner.source_reviews == 1
        assert runner.terminals.count("submit_guide_reader_review") == 6
        assert len(creative.calls) == len(checks) == 2
    finally:
        run.sources.close()


def test_full_preview_uses_only_the_explicit_existing_campaign(tmp_path, monkeypatch):
    from test_research_commands import _saved_report
    from typer.testing import CliRunner

    from pipeline.ai.config import AISettings
    from pipeline.cli import app
    from pipeline.research import commands, service
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.runtime import ResearchRuntimeError, run_lock

    monkeypatch.setattr(commands, "_default_artifacts_runs_dir", lambda: tmp_path / "runs")
    monkeypatch.setattr(commands, "load_ai_settings", lambda: AISettings(enabled=True))
    monkeypatch.setattr("pipeline.ai.config._codex_ready", lambda _: True)
    monkeypatch.setattr(service, "CodexResearchClient", lambda *args, **kwargs: object())
    source = tmp_path / "source"
    source.mkdir()
    path = tmp_path / "existing.json"
    selector = tmp_path / "selection.json"
    atomic_json(selector, selection())
    CodexCampaignLedger(path, "fixture", max_calls=100, max_tokens=40_000_000)

    def preview(source, directory, *, ledger, run_id, config, **kwargs):
        assert ledger.path == path and config.aag_gazetteer_selection == selection()
        with pytest.raises(ResearchRuntimeError), run_lock(path.with_name(path.name + ".aag-comparison-owner")):
            pytest.fail("Shared campaign lock missing")
        ledger.attach_run(run_id, max_calls=config.codex_run_max_calls, max_tokens=config.codex_run_max_tokens)
        return _saved_report(directory, config)

    monkeypatch.setattr(service, "run_research_preview", preview)
    base = ["research-preview", "--source-run", str(source), "--run-id", "research-codex-shared",
        "--run-max-tokens", "20000000"]
    option = ["--aag-gazetteer-selection-file", str(selector)]
    ledger = ["--campaign-ledger", str(path)]
    runner = CliRunner()
    for flags in (ledger, option, option + ledger + ["--budget-id", "other"]):
        assert runner.invoke(app, base + flags).exit_code != 0
    result = runner.invoke(app, base + option + ledger)
    assert result.exit_code == 0, (result.output, result.exception)
    assert not (tmp_path / "codex").exists()


def test_exact_section_import_skips_creatives_and_rechecks_only_changed_basis(tmp_path, monkeypatch):
    import json
    import time

    from typer.testing import CliRunner

    from pipeline.cli import app
    from pipeline.research.codex_runtime import CodexCampaignLedger

    creative, checks = _mock_clients(tmp_path, monkeypatch)
    creative.ledger.path = tmp_path / "fixture.json"
    ledger = CodexCampaignLedger(creative.ledger.path, "offline", max_calls=100, max_tokens=40_000_000)
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", lambda: SimpleNamespace(enabled=True))
    directory = tmp_path / "section"
    value = selection()
    selector, contexts = tmp_path / "selector.json", tmp_path / "contexts.json"
    larger_set = selection()
    extra = replace(COAST, id="zone-glen", name="Test Glen")
    extra_member = dict(id=extra.id, slug="glen", name=extra.name, kind="outdoor", parent_zone_id=None)
    larger_set["members"].append(extra_member)
    larger_set["evidence"][extra.id] = {**larger_set["evidence"][COAST.id], "member": extra_member}
    atomic_json(selector, larger_set)
    metadata = {page.id: page for page in [COAST, VAULT]}
    atomic_json(contexts, {page.id: guide_adapter.build_aag_task(basis(page),
        purpose_policy=gazetteer_guide.POLICY)[1].model_dump(mode="json") for page in [*metadata.values(), extra]})
    result = CliRunner().invoke(app, ["research-section", "--section", "at-a-glance",
        "--gazetteer-selection-file", str(selector), "--safety-context-file", str(contexts),
        "--output", str(directory), "--run-id", "solo", "--campaign-ledger", str(ledger.path)])
    assert result.exit_code == 0, (result.output, result.exception)
    ref = gazetteer_guide.section_reference(directory)
    config = stage.ImportedGazetteerResearchConfiguration(publication_format="guide-v2",
        aag_gazetteer_selection=value, aag_gazetteer_section=ref)
    assert stage.ResearchConfiguration.from_record(asdict(config)) == config
    bad = selection()
    bad["evidence"][VAULT.id]["sources"][0]["support"] = "Different evidence"
    with pytest.raises(ValueError, match="scope evidence"):
        gazetteer_guide.section_results(ref, bad, ledger, "guide")
    split = selection()
    split["members"].pop(0)
    split["evidence"].pop(VAULT.id)
    with pytest.raises(ValueError, match="complete original"):
        gazetteer_guide.section_results(ref, split, ledger, "guide")
    with pytest.raises(ValueError, match="Incompatible"):
        gazetteer_guide.section_results(ref, value, SimpleNamespace(campaign_id="other"), "guide")
    run = SimpleNamespace(directory=tmp_path / "guide", ledger=creative.ledger,
        manifest={"frozen": {"aag_pipeline": "aag_web.v1", "aag_gazetteer_selection": value,
            "aag_gazetteer_section": ref, "run_id": "guide"}, "artifacts": {}},
        state=SimpleNamespace(data={"deadline": time.time() + 100}),
        catalog=build_page_catalog(dict(entity_id=p.id, entity_type=p.kind, parent_zone_id=p.parent_zone_id)
            for p in metadata.values()))
    run.save = stage._Run.save.__get__(run)
    run.save_exact = stage._Run.save_exact.__get__(run)
    monkeypatch.setattr(gazetteer, "protect_groups", lambda *a: pytest.fail("Unexpected creative reservation"))
    monkeypatch.setattr("pipeline.aag.editor.prepare_group", lambda *a, **kw: pytest.fail("Repeated creative call"))
    gazetteer_guide.preflight(run, metadata)
    same = guide_workflow.run_source_ready_at_a_glance(run, basis(COAST))
    assert same.web_result["run_id"] == "solo" and len(checks) == 6
    assert set(run.gazetteer_results) == set(metadata)
    changed = basis(VAULT)
    changed.phase_paths = ["new.json"]
    revised = guide_workflow.run_source_ready_at_a_glance(run, changed)
    assert revised.web_result["run_id"] == "guide" and revised.web_result["previous_result"]
    assert len(creative.calls) == 5 and len(checks) == 8
    assert same.web_result["group"] == revised.web_result["group"]
    path = directory / same.result_base_dir / "group.json"
    altered = json.loads(path.read_bytes())
    altered["members"][0]["slug"] = "changed"
    atomic_json(path, altered)
    with pytest.raises(ValueError, match="group does not match"):
        gazetteer_guide.section_results(ref, value, ledger, "guide")
