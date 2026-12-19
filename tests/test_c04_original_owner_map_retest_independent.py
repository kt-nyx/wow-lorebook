"""Admission uses a genuine native failure and genuine sealed original owner.

Only external Codex responses are simulated. A deliberately different reviewed
code hash is a contract-test value: this test does not dispatch the retest or
claim that an implementation changed while this test's runtime was frozen.
"""

from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256

import guide_catalog_fixture
import pytest
from test_c04_map_only_independent import MapOnlyRunner, exact_files, map_only_case
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideArtifactBinding,
)
from pipeline.research.guide_correction_runtime import (
    ImplementationRetestAuthority,
    ImplementationRetestDiagnosis,
    OriginalOwnerMapRetestPolicy,
    _claim_directory,
    implementation_retest_accounting,
    qualify_implementation_retest,
    shared_original_correction_allocation,
)
from pipeline.research.guide_corrections import execute_guide_correction
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.runtime import digest


class FailingMapRunner(MapOnlyRunner):
    def __init__(self):
        super().__init__()
        self.read_done = False

    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal == "submit_entry_maps" and not self.read_done:
            self.read_done = True
            packet = json.loads(prompt["conversation"][0]["content"])
            record = next(iter(packet_original_records(packet).values()))
            return {"name": "read_source", "arguments": {"document_id": record["document_id"],
                "selection": None, "start": 0, "max_chars": 6000}}
        # This deliberately uncooperative external response repeats its wrong
        # route after rejection. The ordinary successful fixture rejects any
        # error feedback itself, so give that response builder its initial data.
        response_prompt = {**prompt, "conversation": prompt["conversation"][:1]} if terminal == "submit_entry_maps" else prompt
        action = super().response(response_prompt)
        if terminal == "submit_entry_maps":
            action["arguments"]["entries"][0]["route_key"] = "unowned-route"
        return action


def test_original_owner_retest_requires_real_seal_and_preserves_failed_native_usage(tmp_path, monkeypatch, correction):
    from pipeline.ai import codex_research_client

    original_config = guide_catalog_fixture.ResearchConfiguration

    def finite_config(**kwargs):
        return original_config(**kwargs, targeted_research_turns=4)

    monkeypatch.setattr(guide_catalog_fixture, "ResearchConfiguration", finite_config)
    f = map_only_case(tmp_path, monkeypatch, correction[0])
    runner = FailingMapRunner()
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    result = execute_guide_correction(f.path, f.parent.directory, tmp_path / "failed-seed", settings=f.settings,
        campaign_root=f.campaign)
    assert result.report["complete"] is False
    assert runner.read_done and runner.dispatches
    assert not list(f.child.glob("guides/**/page.json"))
    stop = json.loads((f.child / "correction/stop.json").read_bytes())
    assert stop["owner_accepted"] is False
    assert (f.child / "correction/source-return.json").is_file()
    assert json.loads((f.child / "runtime-state.json").read_bytes())["limits"] == f.initial_allocation["remaining_role_limits"]

    campaign_path = f.campaign / (f.request.execution.campaign_id + ".json")
    accounting = implementation_retest_accounting(campaign_path, f.child.name)
    assert accounting["used_calls"] == len(runner.dispatches)
    assert accounting["used_calls"] > 1
    assert all(row["status"] == "completed" for row in accounting["operations"].values())
    original_bytes = exact_files(f.child)
    campaign_before = campaign_path.read_bytes()
    config = deepcopy(f.request.execution.configuration)
    config["codex_run_max_calls"] -= accounting["used_calls"]
    config["codex_run_max_tokens"] -= accounting["used_tokens"]
    source_actions = json.loads((f.child / "sources/action-state.json").read_bytes())["attempts"]
    assert source_actions >= 1
    config["source_max_actions"] -= source_actions
    source_attempts = max([json.loads(path.read_bytes())["attempts"] for path in (
        f.child / "sources/http-budget/state.json", f.child / "sources/acquisitions/state.json") if path.exists()] or [0])
    config["source_max_attempts"] -= source_attempts
    reviewed_hash = digest("independent-contract-test-reviewed-code-only-never-dispatched")
    new = f.request.model_copy(update={"execution": f.request.execution.model_copy(update={
        "child_run_id": "research-codex-original-map-retest", "output_path": str(tmp_path / "research-codex-original-map-retest"),
        "configuration": config, "profile": f.request.execution.profile.model_copy(update={"code_sha256": reviewed_hash})})})
    roots = {**f.loaded.artifact_roots, "original-attempt": f.child,
        "original-admission": _claim_directory(campaign_path, f.request), "policy": tmp_path / "policy"}

    def bind(root_id, relative):
        data = (roots[root_id] / relative).read_bytes()
        return GuideArtifactBinding(root_id=root_id, path=relative, raw_sha256=sha256(data).hexdigest(),
            canonical_payload_sha256=digest(json.loads(data)))

    def save(name, value):
        return save_binding(roots["policy"], name, value).model_copy(update={"root_id": "policy"})

    owner_approval = save("owner-cycle.json", {"schema_version": "owner_cycle_design_authorization.v1",
        "scope": "current editorial/completeness/recovery cycle only", "publication_approval": False,
        "retained_restrictions": ["preserve evidence and accounting"]})
    policy_value = OriginalOwnerMapRetestPolicy(owner_authorization=owner_approval,
        accepted_owner_snapshot_sha256=f.loaded.owner_inputs.snapshot_sha256,
        source_bindings_sha256=digest(f.request.sources.model_dump(mode="json")),
        scope="original accepted complete owner; maps and derived gaps only; failed research is evidence/accounting only")
    policy = save("policy.json", policy_value.model_dump(mode="json"))
    failure = bind("original-attempt", "correction/stop.json")
    claim = bind("original-admission", "claim.json")
    review = save("review.json", {"classification": "independent-admission-test-only", "reviewed": True,
        "code_hash_is_test_value_not_dispatch_permission": reviewed_hash})
    diagnosis_value = ImplementationRetestDiagnosis(implementer_id="fictional-implementation-author",
        reviewer_id="independent-reviewer", disposition="accepted", original_claim_sha256=claim.raw_sha256,
        terminal_failure_sha256=failure.raw_sha256, previous_code_sha256=f.request.execution.profile.code_sha256,
        reviewed_code_sha256=reviewed_hash, policy_raw_sha256=policy.raw_sha256, review_artifacts=(review,),
        reason="Pure admission check: original owner only; failed native work retained as evidence and spent allocation.")
    source_files = list((f.child / "sources/results").glob("*.json"))
    source_files.extend(path for path in (f.child / "sources/action-state.json", f.child / "sources/http-budget/state.json",
        f.child / "sources/acquisitions/state.json") if path.exists())
    authority = ImplementationRetestAuthority(policy=policy, diagnosis=save("diagnosis.json", diagnosis_value.model_dump(mode="json")),
        original_claim=claim, original_request=bind("original-admission", "request.json"),
        terminal_manifest=bind("original-attempt", "run-manifest.json"), terminal_runtime=bind("original-attempt", "runtime-state.json"),
        terminal_successor=bind("original-attempt", "correction/successor.json"), terminal_report=bind("original-attempt", "guide-report.json"),
        terminal_failure=failure, source_artifacts=tuple(bind("original-attempt", p.relative_to(f.child).as_posix()) for p in source_files),
        native_artifacts=tuple(bind("original-attempt", p.relative_to(f.child).as_posix())
            for p in (f.child / "model-operations").glob("*/*.json")), original_accounting_sha256=digest(accounting),
        new_request_sha256=digest(new.model_dump(mode="json")))

    def qualify(candidate=authority, request=new, original_owner=f.loaded.owner_inputs):
        return qualify_implementation_retest(candidate, request=request, campaign_path=campaign_path, roots=roots,
            original_owner=original_owner)

    token = qualify()
    total_remaining = shared_original_correction_allocation(f.loaded.owner_inputs, new, campaign_path)
    assert token.remaining_role_limits == total_remaining["remaining_role_limits"]
    assert token.metadata["original_shared_allocation"] == total_remaining
    assert token.remaining_role_limits[f.loaded.page_id + "-research"] < f.request.execution.configuration["research_turns"] - accounting["used_calls"]
    assert token.original_owner is f.loaded.owner_inputs
    assert token.metadata["original_accepted_owner_only"]["failed_source_authority_reused"] is False
    assert token.metadata["used_calls"] == accounting["used_calls"]
    assert token.metadata["used_tokens"] == accounting["used_tokens"]
    assert token.metadata["used_source_actions"] == source_actions
    assert token.metadata["remaining_caps"]["codex_run_max_calls"] == config["codex_run_max_calls"]
    assert token.metadata["absolute_deadline_unix"] == f.request.execution.absolute_deadline_unix
    assert token.original_owner.authorized_original_ids == f.loaded.owner_inputs.authorized_original_ids
    for missing in (None, object()):
        with pytest.raises(CorrectionContractProblem, match="original_owner_capability_required"):
            qualify(original_owner=missing)
    for changes in ({"accepted_owner_snapshot_sha256": "0" * 64}, {"source_bindings_sha256": "0" * 64}):
        wrong_policy = save("wrong-policy.json", policy_value.model_copy(update=changes).model_dump(mode="json"))
        wrong = authority.model_copy(update={"policy": wrong_policy})
        with pytest.raises(CorrectionContractProblem, match="original_owner_or_map_scope_changed"):
            qualify(wrong)
    wider = new.model_copy(update={"kind": "source_universe_growth"})
    with pytest.raises(CorrectionContractProblem, match="original_owner_or_map_scope_changed"):
        qualify(authority.model_copy(update={"new_request_sha256": digest(wider.model_dump(mode="json"))}), wider)
    assert exact_files(f.child) == original_bytes
    assert campaign_path.read_bytes() == campaign_before
    assert len(runner.dispatches) == accounting["used_calls"]
