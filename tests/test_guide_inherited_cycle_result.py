"""A code-only successor binds its own request and the inherited declaration."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_decision_context import context_fixture

from pipeline.research import guide_corrections as coordinator
from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    validate_correction_request,
)
from pipeline.research.guide_correction_cycle import CYCLE_ID, DevelopmentCycleAuthority
from pipeline.research.guide_correction_runtime import ImplementationRetestAuthority
from pipeline.research.results import read_research_result
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _Run


@pytest.mark.parametrize("tamper", [None, "parent_request", "cycle_context", "current_request"])
def test_actual_successor_cold_read_binds_both_request_generations(tmp_path, correction, monkeypatch, tamper):
    inputs, request, snapshot, roots = context_fixture(tmp_path, correction)
    request = request.model_copy(update={"execution": request.execution.model_copy(update={"configuration": {
        **request.execution.configuration, "publication_format": "guide-v2"}})})
    parent_request = request.model_copy(update={"execution": request.execution.model_copy(update={
        "child_run_id": "research-codex-cycle-parent", "output_path": str(tmp_path / "cycle-parent"),
        "profile": request.execution.profile.model_copy(update={"code_sha256": digest("prior reviewed code")})})})
    parent_hash = digest(parent_request.model_dump(mode="json"))
    admitted = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000)
    binding = request.parent_manifest
    # These schema-valid external bindings are not qualified here. The runtime
    # tests cover that boundary; this exercises real emitted local cold records.
    cycle_authority = DevelopmentCycleAuthority(predecessor="original", policy=binding,
        authorization=binding, review=binding, original_claim=binding, original_request=binding,
        predecessor_claim=binding, predecessor_request=binding, terminal_manifest=binding,
        terminal_runtime=binding, terminal_report=binding, terminal_successor=binding,
        accounting_sha256=digest("retained historical charges"), new_request_sha256=parent_hash)
    cycle = {"schema_version": "qualified_development_cycle.v1", "cycle_id": CYCLE_ID,
        "authority_sha256": digest(cycle_authority.model_dump(mode="json")), "new_request_sha256": parent_hash,
        "original_child_run_id": "research-codex-earlier", "predecessor_child_run_id": "research-codex-prior",
        "absolute_deadline_unix": request.execution.absolute_deadline_unix}
    retest_authority = ImplementationRetestAuthority(policy=binding, diagnosis=binding, original_claim=binding,
        original_request=binding, terminal_manifest=binding, terminal_runtime=binding, terminal_successor=binding,
        terminal_report=binding, terminal_failure=binding, source_artifacts=(), native_artifacts=(),
        original_accounting_sha256=digest("retained cycle charges"), new_request_sha256=admitted.request_sha256)
    retest = {"schema_version": "qualified_implementation_retest.v1",
        "authority_sha256": digest(retest_authority.model_dump(mode="json")),
        "original_request_sha256": parent_hash, "original_child_run_id": parent_request.execution.child_run_id,
        "absolute_deadline_unix": request.execution.absolute_deadline_unix, "inherited_development_cycle": cycle}
    lineage = dict(schema_version="guide_correction_lineage.v1", root_run_id=request.correction_root_run_id,
        root_manifest_raw_sha256=request.root_manifest.raw_sha256, parent_run_id=request.parent_run_id,
        parent_manifest_raw_sha256=request.parent_manifest.raw_sha256, page_id=request.page_id,
        request_sha256=admitted.request_sha256, import_specification_sha256=admitted.import_specification_sha256,
        claim_sha256=digest("local successor claim"), absolute_deadline_unix=request.execution.absolute_deadline_unix,
        development_cycle_id=CYCLE_ID, development_cycle_authority_sha256=cycle["authority_sha256"])
    frozen = dict(run_id=request.execution.child_run_id, campaign_id=request.execution.campaign_id,
        configuration=request.execution.configuration, guide_correction_lineage=lineage,
        guide_development_cycle=cycle, guide_implementation_retest=retest)
    run = SimpleNamespace(directory=admitted.canonical_output_path, run_id=request.execution.child_run_id,
        manifest=dict(schema_version="research_run.v1", frozen=frozen, frozen_digest=digest(frozen), artifacts={}),
        config=ResearchConfiguration.from_record(request.execution.configuration),
        state=SimpleNamespace(transition=lambda *_: None), library=inputs.library)
    run.save = lambda path, value: _Run.save(run, path, value)
    for name, value in (("development-cycle-authority", cycle_authority.model_dump(mode="json")),
            ("development-cycle-accounting", cycle), ("implementation-retest-authority", retest_authority.model_dump(mode="json")),
            ("implementation-retest-accounting", retest), ("implementation-retest-parent-request", parent_request.model_dump(mode="json"))):
        run.save("correction/" + name + ".json", value)
    inputs.artifact_roots, inputs.import_sha256 = roots, digest("verified imported inputs")
    monkeypatch.setattr(coordinator, "run_entry_correction", lambda *args, **kwargs: (_ for _ in ()).throw(
        CorrectionContractProblem("offline owning stage deliberately stopped")))
    report = coordinator._execute_child(run, inputs, request, admitted)
    assert read_research_result(run.directory).report == report
    if tamper is None:
        return
    name = {"parent_request": "implementation-retest-parent-request", "cycle_context": "development-cycle-accounting",
        "current_request": "request"}[tamper]
    path = "correction/" + name + ".json"
    value = json.loads((run.directory / path).read_bytes())
    if tamper in {"parent_request", "current_request"}:
        value["execution"]["child_run_id"] = "research-codex-other"
    else:
        value["new_request_sha256"] = digest("another declaration")
    raw = canonical_bytes(value)
    (run.directory / path).write_bytes(raw)
    run.manifest["artifacts"][path] = sha256(raw).hexdigest()
    (run.directory / "run-manifest.json").write_bytes(canonical_bytes(run.manifest))
    with pytest.raises(ValueError):
        read_research_result(run.directory)
