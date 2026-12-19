"""Actual child routing/persistence keeps unchanged accepted entry wire bytes."""
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter
from test_guide_correction_contracts import correction as correction
from test_guide_planning_inputs import fixture as planning_fixture
from test_guide_planning_inputs import token_for

from pipeline.research import guide_corrections as service
from pipeline.research.guide_correction_contracts import GuideCorrectionAdmission
from pipeline.research.guide_owner_inputs import (
    _current_root,
    _verified_owner_inputs,
    owner_bundle_from_state,
    owner_state,
    parse_owner_input_state,
    persist_current_owner_inputs,
)
from pipeline.research.results import read_research_result
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _Run


def fixture(tmp_path, monkeypatch):
    f = planning_fixture(tmp_path / "planning", monkeypatch)

    def run(name):
        result = _Run.__new__(_Run)
        result.directory = tmp_path / name
        result.directory.mkdir()
        result.run_id, result._library, result.sources = name, f.run.library, None
        result.config = ResearchConfiguration(publication_format="guide-v2")
        frozen = {"run_id": name, "campaign_id": "unit-no-execution", "configuration": asdict(result.config)}
        result.manifest = {"schema_version": "research_run.v1", "frozen": frozen,
            "frozen_digest": digest(frozen), "artifacts": {}}
        result.state = SimpleNamespace(transition=lambda *_args: None)
        result.save("source-view.json", result.library.manifest())
        result.phase = lambda *_args, **_kwargs: pytest.fail("No native phase belongs to this retained transition")
        return result

    old = run("research-codex-old-entry-origin")
    prefix = "editorial/zone-valley/"
    wire = owner_state(f.owner.entries)
    wire["offered_evidence_ids"].reverse()
    wire["offered_documents"].reverse()
    assert digest(wire) != digest(owner_state(f.owner.entries))
    old.save(prefix + "guide-entries.json", wire)
    old.save(prefix + "guide-selection.json", f.owner.selection.model_dump(mode="json"))
    native_path = prefix + "prior-selection.json"
    native = {"header": {"created_at": "2026-11-01T00:00:00+00:00"}, "history": [],
        "payload": f.owner.selection_proposal.model_dump(mode="json"), "source_reads": []}
    old.save(native_path, native)
    # Explicit upstream selection/native-authentication fixture seam. Source
    # originals, sealed owners/planner, file bindings and persistence stay real.
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase",
        lambda root, path, **_kw: SimpleNamespace(root=root, path=path, artifact=native)
            if path == native_path else f.phase)
    old_path = persist_current_owner_inputs(old, f.owner, depiction_key="standing")
    old_root = _current_root(old)
    prior = owner_bundle_from_state(parse_owner_input_state(old_root.read(old_path)[0]),
        old_root.read("run-manifest.json")[1])
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=f.owner.entries, library=f.run.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner, selection=f.owner.selection,
        selection_proposal=f.owner.selection_proposal, provenance=prior,
        artifact_roots={**f.owner.artifact_roots, old_root.root_id: old.directory})
    f.owner = owner
    planning = token_for(f)
    return SimpleNamespace(f=f, owner=planning.owner_inputs, planning=planning, prior=prior,
        wire=wire, run=run("research-codex-retained-writing-child"))


def test_accepted_writing_uses_real_wire_save_persist_and_honest_stop(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    original, _, _ = correction
    request = original.model_copy(update={"page_id": "zone-valley", "depiction_key": "standing",
        "parent_manifest": f.prior.parent_manifest,
        "parent_run_id": "research-codex-old-entry-origin", "sources": original.sources,
        "execution": original.execution.model_copy(update={"child_run_id": f.run.run_id,
            "output_path": str(f.run.directory), "configuration": asdict(f.run.config)})})
    admission = GuideCorrectionAdmission(digest(request.model_dump(mode="json")), digest("unit-import"),
        f.run.config, f.run.directory, request.correction_root_run_id, request.page_id,
        request.execution.absolute_deadline_unix, request.preserved_records)
    lineage = {"schema_version": "guide_correction_lineage.v1", "root_run_id": request.correction_root_run_id,
        "root_manifest_raw_sha256": request.root_manifest.raw_sha256, "parent_run_id": request.parent_run_id,
        "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256, "page_id": request.page_id,
        "request_sha256": admission.request_sha256, "import_specification_sha256": admission.import_specification_sha256,
        "claim_sha256": digest("unit-upstream-claim-seam"), "absolute_deadline_unix": request.execution.absolute_deadline_unix}
    f.run.manifest["frozen"]["guide_correction_lineage"] = lineage
    f.run.manifest["frozen_digest"] = digest(f.run.manifest["frozen"])
    inputs = SimpleNamespace(entries=f.owner.entries, basis=f.owner.basis, owner_inputs=f.owner,
        bound_prose=None, parent_manifest=request.parent_manifest, artifact_roots=f.owner.artifact_roots,
        artifact_roles=request.inputs, source_bindings=request.sources, import_sha256=digest("unit-import"), depiction_key="standing")
    # Real checkpoint/admission seals are tested in the sibling state tests
    # and actual saved-run probe; this seam isolates child stage dispatch.
    checkpoint = SimpleNamespace(next_stage="writing", owner_inputs=f.owner, planning_inputs=f.planning, selection_reconciliation=None,
        state=f.prior.producers.entries, successor=f.prior.producers.entries, owner_check=f.prior.producers.entries,
        checks={"owner_validation": "passed", "source_qualification": "passed", "map_qualification": "failed"},
        validate=f.owner.validate)
    calls = []

    def authored(run, _inputs, **kwargs):
        calls.append(kwargs)
        assert kwargs["planning_inputs"] is f.planning
        assert kwargs["selection"] == f.owner.selection and kwargs["owner_inputs"] is f.owner
        run.guide_output_stage = "failed_candidate_extraction"
        raise ValueError("Exact selected extraction was rejected; no writer fallback")

    monkeypatch.setattr(service, "_authored_return", authored)
    monkeypatch.setattr(service, "run_entry_correction", lambda *_a, **_k: pytest.fail("No entry rediscovery"))
    monkeypatch.setattr(service, "selection_phase", lambda *_a, **_k: pytest.fail("No new selection"))
    report = service._execute_child(f.run, inputs, request, admission, accepted_checkpoint=checkpoint)
    assert len(calls) == 1, report["pages"][request.page_id]
    path = "editorial/zone-valley/guide-entries.json"
    assert _current_root(f.run).read(path)[0] == f.wire
    selected_state = f.run.manifest["guide_owner_input_states"][request.page_id]
    state = parse_owner_input_state(_current_root(f.run).read(selected_state)[0])
    assert state.producers.entries == f.prior.producers.entries
    assert not report["complete"] and not report["human_approval"]
    assert read_research_result(f.run.directory).report == report


def test_retained_wire_copy_never_hides_new_entry_work_or_tampered_original(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    changed = replace(f.owner.entries, gaps=(*f.owner.entries.gaps, "new current entry gap"))
    assert owner_state(TypeAdapter(type(changed)).validate_json(canonical_bytes(
        service._entry_return_payload(changed)))) == owner_state(changed)
    with pytest.raises(ValueError, match="differs from its accepted owner"):
        service._entry_return_payload(changed, retained_owner=f.owner)
    reference = f.prior.producers.entries
    (f.owner.artifact_roots[reference.root_id] / reference.path).write_bytes(b"tampered prior entry artifact")
    with pytest.raises(ValueError, match="raw_hash_mismatch"):
        service._entry_return_payload(f.owner.entries, retained_owner=f.owner)


@pytest.mark.parametrize("incomplete", [False, True])
def test_scoped_selector_unchanged_or_incomplete_stops_before_public(tmp_path, correction, monkeypatch, incomplete):
    f = fixture(tmp_path, monkeypatch)
    original, _, _ = correction
    request = original.model_copy(update={"page_id": "zone-valley", "depiction_key": "standing",
        "parent_manifest": f.prior.parent_manifest, "parent_run_id": "research-codex-old-entry-origin",
        "execution": original.execution.model_copy(update={"child_run_id": f.run.run_id,
            "output_path": str(f.run.directory), "configuration": asdict(f.run.config)})})
    admission = GuideCorrectionAdmission(digest(request.model_dump(mode="json")), digest("unit-import"),
        f.run.config, f.run.directory, request.correction_root_run_id, request.page_id,
        request.execution.absolute_deadline_unix, request.preserved_records)
    f.run.manifest["frozen"]["guide_correction_lineage"] = {"schema_version":"guide_correction_lineage.v1",
        "root_run_id":request.correction_root_run_id,"root_manifest_raw_sha256":request.root_manifest.raw_sha256,
        "parent_run_id":request.parent_run_id,"parent_manifest_raw_sha256":request.parent_manifest.raw_sha256,
        "page_id":request.page_id,"request_sha256":admission.request_sha256,
        "import_specification_sha256":admission.import_specification_sha256,"claim_sha256":digest("unit-claim"),
        "absolute_deadline_unix":request.execution.absolute_deadline_unix}
    f.run.manifest["frozen_digest"] = digest(f.run.manifest["frozen"])
    inputs = SimpleNamespace(entries=f.owner.entries, basis=f.owner.basis, owner_inputs=f.owner,
        bound_prose=None, parent_manifest=request.parent_manifest, artifact_roots=f.owner.artifact_roots,
        artifact_roles=request.inputs, source_bindings=request.sources, import_sha256=digest("unit-import"),
        depiction_key="standing", child_guides=(), selection_proposal=f.owner.selection_proposal, selection=f.owner.selection)
    checkpoint = SimpleNamespace(next_stage="selection", owner_inputs=f.owner, selection_reconciliation=object(),
        state=f.prior.producers.entries, successor=f.prior.producers.entries, owner_check=f.prior.producers.entries,
        selection_predecessor_bindings={"entries":f.prior.producers.entries,
            "selection_proposal":f.prior.producers.selection_proposal,"selection":f.prior.producers.selection},
        checks={"owner_validation":"passed","source_qualification":"passed","map_qualification":"passed"},
        validate=f.owner.validate)
    selected = f.owner.selection.model_copy(update={"inventory_complete":False,"inventory_gaps":["Still unknown"]}) if incomplete else f.owner.selection
    monkeypatch.setattr(service,"selection_phase",lambda *_a,**_kw:SimpleNamespace(
        proposal=f.owner.selection_proposal,selection=selected,owner_inputs=f.owner))
    monkeypatch.setattr(service,"run_entry_correction",lambda *_a,**_kw:pytest.fail("No repeated entry work"))
    monkeypatch.setattr(service,"_authored_return",lambda *_a,**_kw:pytest.fail("No public/planning dispatch"))
    report=service._execute_child(f.run,inputs,request,admission,accepted_checkpoint=checkpoint)
    assert not report["complete"]
    assert any("accepted_selection_reconciliation_unresolved_or_unchanged" in str(row)
        for row in report["pages"].values())
