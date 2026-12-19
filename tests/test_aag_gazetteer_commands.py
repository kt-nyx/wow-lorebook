"""Standalone Writer C and Editor C share guide inputs and never spend on inspection."""
import json
from types import SimpleNamespace

from typer.testing import CliRunner

from pipeline.aag import editor, gazetteer_clients
from pipeline.cli import app
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import atomic_json, digest

BASE = ["research-section", "--section", "at-a-glance"]


def inputs(tmp_path):
    members = [
        dict(id="instance-test-vault", name="Test Vault", kind="dungeon", slug="vault", parent_zone_id="zone-test-coast"),
        dict(id="zone-test-coast", name="Test Coast", kind="outdoor", slug="coast", parent_zone_id=None),
    ]
    evidence = {m["id"]: dict(member=m, depiction_id="persistent-retail-opening",
        sources=[dict(url="https://example.org/test", support="Private scope evidence")]) for m in members}
    contexts = {m["id"]: dict(subject_id=m["id"], depiction_id="persistent-retail-opening",
        status="resolved", local_opening="Private opening " + m["id"],
        origin={"kind": "checked_guide_basis"}) for m in members}
    for ctx in contexts.values():
        depiction = dict(status="supported", local_situation=ctx["local_opening"])
        ctx["origin"].update(checked_depiction=depiction, checked_opening_sha256=digest(depiction),
                             checked_boundary_sha256=digest("private boundary"))
    selection, safety = tmp_path / "selection.json", tmp_path / "contexts.json"
    atomic_json(selection, dict(schema_version="aag_gazetteer.v1", members=members, evidence=evidence))
    atomic_json(safety, contexts)
    return ["--gazetteer-selection-file", str(selection)], ["--safety-context-file", str(safety)]


def test_gazetteer_group_inspection_excludes_private_inputs_and_native_setup(tmp_path, monkeypatch):
    selection, safety = inputs(tmp_path)
    def forbidden(*args, **kwargs):
        raise AssertionError("Native setup during inspection")
    monkeypatch.setattr(gazetteer_clients, "build_clients", forbidden)
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", forbidden)
    output = tmp_path / "absent"
    args = BASE + selection + ["--inspect-only", "--campaign-ledger", str(tmp_path / "missing.json"),
                               "--output", str(output)]
    response = CliRunner().invoke(app, args + safety)
    assert response.exit_code == 0, (response.output, response.exception)
    value = json.loads(response.output)
    assert not output.exists() and not value["model_dispatched"]
    assert not value["diagnostic_only"] and "Private" not in response.output
    assert len(value["groups"]) == 1
    assert list(value["groups"][0]["writers"]) == ["zone-test-coast", "instance-test-vault"]
    assert value["groups"][0]["writers"]["zone-test-coast"] == editor.writer_message("Test Coast", "outdoor")
    assert set(json.loads(CliRunner().invoke(app, args).output)["diagnostic_only"]) == {
        "zone-test-coast", "instance-test-vault"}
    for option in ["--subject-file", "--trial-selection-file", "--image-selection-file"]:
        assert CliRunner().invoke(app, args + [option, "unused.json"]).exit_code != 0
    atomic_json(tmp_path / "contexts.json", {})
    assert CliRunner().invoke(app, args + safety).exit_code != 0


def test_gazetteer_standalone_preserves_context_group_and_ledger_on_resume(tmp_path, monkeypatch):
    from pipeline.aag import gazetteer

    selection, safety = inputs(tmp_path)
    output = tmp_path / "output"
    ledger = CodexCampaignLedger(tmp_path / "fixture.json", "fictional", max_calls=80, max_tokens=80_000_000)
    fake = SimpleNamespace(execution_record=lambda: {"fixture": True})
    monkeypatch.setattr("pipeline.ai.config.load_ai_settings", lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(gazetteer_clients, "build_clients", lambda ledger: dict(creative=fake, checker=fake, reader=fake))
    calls = []

    def prepare(members, **kwargs):
        cards = {m["id"]: {"description": m["name"]} for m in members}
        return dict(drafts=cards, edits=cards, root=kwargs["run_dir"])

    def check(task, context, **kwargs):
        assert kwargs["run_dir"] == kwargs["group"]["root"]
        assert context.local_opening == "Private opening " + task.subject.id
        assert kwargs["ledger"].path == ledger.path
        calls.append((task.subject.id, kwargs["run_id"], kwargs["deadline"], kwargs["run_dir"]))
        ready = not kwargs["defer_corrections"]
        return SimpleNamespace(ready=ready, text=task.subject.name, state="ready" if ready else "needs_revision",
            failure=None, result_sha256="a" * 64)

    monkeypatch.setattr(editor, "prepare_group", prepare)
    monkeypatch.setattr(gazetteer, "check_member", check)
    command = BASE + selection + safety + ["--output", str(output), "--run-id", "test", "--defer-corrections"]
    assert "campaign-ledger" in CliRunner().invoke(app, command).output
    first = CliRunner().invoke(app, command + ["--campaign-ledger", str(ledger.path)])
    assert first.exit_code == 1 and len(calls) == 2, (first.output, first.exception)
    frozen = (output / "aag-execution.json").read_bytes()
    resume = BASE + ["--from-aag-run", str(output)]
    for override in (["--run-id", "other"], ["--campaign-ledger", str(tmp_path / "unknown.json")], safety):
        assert CliRunner().invoke(app, resume + override).exit_code != 0
    second = CliRunner().invoke(app, resume)
    assert second.exit_code == 0, (second.output, second.exception)
    assert len(calls) == 4 and calls[:2] == calls[2:]
    assert json.loads(second.output)["complete"] and ledger.summary()["runs"]["test"]["status"] == "complete"
    assert (output / "aag-execution.json").read_bytes() == frozen
