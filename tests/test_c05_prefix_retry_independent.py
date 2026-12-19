"""Independent real-receipt retry proof; only the external model is simulated."""

from __future__ import annotations

import json
import time
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import PairRunner, complete_pair
from test_guide_correction_contracts import save_binding

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.runtime import canonical_bytes


class IdentityRepairRunner(PairRunner):
    """Submit an actual bad identity, then use the error-specific native action."""

    def __init__(self, *, repair: bool, read_first: bool = False, reread_previous: bool = False):
        super().__init__()
        self.repair = repair
        self.read_first = read_first
        self.read_done = False
        self.initial_sent = False
        self.reread_previous = reread_previous
        self.reread_done = False

    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal != "submit_roster_floor":
            return super().response(prompt)
        conversation = prompt["conversation"]
        packet = json.loads(conversation[0]["content"])
        if self.read_first and not self.read_done:
            self.read_done = True
            record = next(iter(packet_original_records(packet).values()))
            return {"name": "read_source", "arguments": {"document_id": record["document_id"],
                "selection": None, "start": 0, "max_chars": 6000}}
        if self.reread_previous and not self.reread_done:
            self.reread_done = True
            delivered = set(packet_original_records(packet))
            handles = {key for lead in packet["retained_source_reread_leads"]
                       for key in lead["available_original_handles"]}
            evidence_id = next(iter(sorted(handles - delivered)))
            return {"name": "reread_evidence", "arguments": {"evidence_id": evidence_id}}
        if not self.initial_sent:
            self.initial_sent = True
            result = super().response({**prompt, "conversation": conversation[:1]})
            result["arguments"]["proposal"]["rows"][0]["observed_name"] = "Unattested Guardian"
            return result
        self.calls.append(terminal)
        feedback = json.loads(conversation[-1]["output"])["proposal_protocol"]
        row = next(row for row in feedback["row_directory"] if row.get("row"))
        proof = next(record["evidence_id"] for record in packet_original_records(packet).values()
                     if "Captain Rook is a current guardian" in record["text"])
        return {"name": terminal, "arguments": {"proposal": {"kind": "repair_rows", "repairs": [{
            "kind": "replace_identity", "row_address": row["row_address"],
            "observed_name": "Captain Rook" if self.repair else "Unattested Guardian",
            "evidence_ids": [proof]}]}}}


def _files(root):
    return {path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def _ordinary_parent(tmp_path, monkeypatch):
    campaign_root = tmp_path / "campaigns"
    configuration_type = guide_catalog_fixture.ResearchConfiguration

    def original_with_three_attempts(**kwargs):
        # One original allocation covers every deliberately failed attempt and
        # the final complete guide, including the ordinary downstream reserve.
        return configuration_type(**{**kwargs, "research_turns": 40})

    def ledger_at_campaign_path(_path, campaign_id, **kwargs):
        return CodexCampaignLedger(campaign_root / f"{campaign_id}.json", campaign_id, **kwargs)

    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", lambda: IdentityRepairRunner(repair=False))
    monkeypatch.setattr(guide_catalog_fixture, "CodexCampaignLedger", ledger_at_campaign_path)
    monkeypatch.setattr(guide_catalog_fixture, "ResearchConfiguration", original_with_three_attempts)
    parent = complete_pair(tmp_path / "ordinary", monkeypatch)
    parent.ledger.close_run(parent.directory.name, status="incomplete")
    parent.campaign_root = campaign_root
    assert not (parent.directory / "editorial/instance-school/guide-roster-floor.json").exists()
    assert (parent.directory / "editorial/instance-school/guide-entry-sources.json").is_file()
    return parent


def _native_settings(parent, tmp_path, monkeypatch, runner, configuration):
    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_corrections import execution_profile

    executable = tmp_path / "ordinary/codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds, input_counter=CodexTokenEstimate(settings.model),
        max_input_tokens=configuration["max_input_tokens"], max_output_tokens=configuration["max_output_tokens"])
    return settings, execution_profile(client)


def _authorize(directory, name, value):
    return save_binding(directory, name, value).model_copy(update={"root_id": "authorization"})


def _save_request(directory, request, name):
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixContinuationReview,
        entry_prefix_request_scope,
    )

    review = EntryPrefixContinuationReview(request_scope_sha256=entry_prefix_request_scope(request),
        reviewer_id="independent-native-retry-reviewer", approved=True,
        reason="Exact fictional native predecessor, original accepted prefix and finite allocation only.")
    request = request.model_copy(update={"independent_review": _authorize(directory, name + "-review.json",
        review.model_dump(mode="json"))})
    path = directory / (name + ".json")
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    return request, path


def _failed_prefix_case(tmp_path, monkeypatch):
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_entry_prefix import load_entry_prefix
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixContinuationRequest,
        entry_prefix_allocation,
        execute_entry_prefix_continuation,
    )

    parent = _ordinary_parent(tmp_path, monkeypatch)
    prefix = load_entry_prefix(parent.directory, "instance-school", seed_root=tmp_path / "first-prefix-seed")
    child_id = "research-codex-prefix-failed"
    allocation = entry_prefix_allocation(prefix, parent.ledger.path, child_run_id=child_id)
    config = deepcopy(json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"])
    config.update(allocation["remaining"])
    runner = IdentityRepairRunner(repair=False, read_first=True)
    settings, profile = _native_settings(parent, tmp_path, monkeypatch, runner, config)
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=json.loads(parent.ledger.path.read_bytes())["campaign_id"],
        campaign_max_calls=json.loads(parent.ledger.path.read_bytes())["max_calls"],
        campaign_max_tokens=json.loads(parent.ledger.path.read_bytes())["max_tokens"], configuration=config,
        profile=profile, absolute_deadline_unix=time.time() + 1800)
    authorization = tmp_path / "authorization"
    approval = _authorize(authorization, "owner-approval.json", {"answer": "Approve and implement (Recommended)",
        "publication_approval": False, "scope": "verified completed research through entry-sources; fresh roster; "
        "full downstream checks; original shared accounting retained"})
    request = EntryPrefixContinuationRequest(parent_manifest=prefix.parent_manifest, page_id=prefix.page_id,
        prefix_sha256=prefix.snapshot_sha256, owner_approval=approval, independent_review=approval, execution=execution)
    request, path = _save_request(authorization, request, "first-request")
    result = execute_entry_prefix_continuation(path, parent.directory, tmp_path / "first-prefix-seed",
        settings=settings, campaign_root=parent.campaign_root)
    child = tmp_path / child_id
    assert not result.report["complete"]
    assert runner.read_done
    assert (child / "editorial/instance-school/guide-roster-floor-failed.json").is_file()
    assert not (child / "editorial/instance-school/guide-roster-floor.json").exists()
    assert not list((child / "guides").glob("**/page.json"))
    return SimpleNamespace(parent=parent, prefix=prefix, failed=child, request=request,
        request_path=path, settings=settings, runner=runner, authorization=authorization)


def test_native_prefix_retry_repairs_only_identity_then_cold_loads_full_guide(tmp_path, monkeypatch):
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_entry_prefix import load_entry_prefix
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixRetryRequest,
        entry_prefix_allocation,
        execute_entry_prefix_continuation,
    )
    from pipeline.research.runtime import ResearchRuntimeError
    from pipeline.research.stage import _offered

    f = _failed_prefix_case(tmp_path, monkeypatch)
    parent_files, failed_files = _files(f.parent.directory), _files(f.failed)
    # A second genuine native failure demonstrates that v2 is a known retry
    # protocol, not a fresh schema/allowance for each unsuccessful attempt.
    intermediate_seed = tmp_path / "intermediate-prefix-seed"
    intermediate_prefix = load_entry_prefix(f.parent.directory, "instance-school", seed_root=intermediate_seed,
        predecessor_root=f.failed)
    intermediate_id = "research-codex-prefix-retry-failed"
    intermediate_allocation = entry_prefix_allocation(intermediate_prefix, f.parent.ledger.path,
        child_run_id=intermediate_id)
    intermediate_config = {**f.request.execution.configuration, **intermediate_allocation["remaining"]}
    intermediate_runner = IdentityRepairRunner(repair=False, read_first=True)
    intermediate_settings, intermediate_profile = _native_settings(f.parent, tmp_path, monkeypatch,
        intermediate_runner, intermediate_config)
    intermediate_execution = GuideCorrectionExecution(child_run_id=intermediate_id,
        output_path=str(tmp_path / intermediate_id), campaign_id=f.request.execution.campaign_id,
        campaign_max_calls=f.request.execution.campaign_max_calls,
        campaign_max_tokens=f.request.execution.campaign_max_tokens, configuration=intermediate_config,
        profile=intermediate_profile, absolute_deadline_unix=f.request.execution.absolute_deadline_unix)
    intermediate_request = EntryPrefixRetryRequest(parent_manifest=intermediate_prefix.parent_manifest,
        page_id=intermediate_prefix.page_id, prefix_sha256=intermediate_prefix.snapshot_sha256,
        owner_approval=f.request.owner_approval, independent_review=f.request.independent_review,
        execution=intermediate_execution, predecessor_manifest=intermediate_prefix.retry_predecessor_manifest,
        predecessor_failed_source=intermediate_prefix.retry_failed_source_prefix)
    _, intermediate_path = _save_request(f.authorization, intermediate_request, "intermediate-request")
    intermediate_result = execute_entry_prefix_continuation(intermediate_path, f.parent.directory,
        intermediate_seed, predecessor_root=f.failed, settings=intermediate_settings,
        campaign_root=f.parent.campaign_root)
    assert not intermediate_result.report["complete"]
    intermediate = tmp_path / intermediate_id
    assert not (intermediate / "editorial/instance-school/guide-roster-floor.json").exists()
    assert not list((intermediate / "guides").glob("**/page.json"))
    intermediate_files = _files(intermediate)
    old_ledger = json.loads(f.parent.ledger.path.read_bytes())
    retry_seed = tmp_path / "retry-prefix-seed"
    prefix = load_entry_prefix(f.parent.directory, "instance-school", seed_root=retry_seed,
        predecessor_root=intermediate)
    prefix.validate()
    assert prefix.parent_root == f.parent.directory.resolve()
    assert prefix.entry_source_phase.root.manifest_binding == f.prefix.entry_source_phase.root.manifest_binding
    assert prefix.entry_source_phase.path == f.prefix.entry_source_phase.path
    assert prefix.entry_source_phase.artifact == f.prefix.entry_source_phase.artifact
    assert prefix.entry_source_phase.packet == f.prefix.entry_source_phase.packet
    assert prefix.entry_source_phase.delivered == f.prefix.entry_source_phase.delivered
    child_id = "research-codex-prefix-retry"
    allocation = entry_prefix_allocation(prefix, f.parent.ledger.path, child_run_id=child_id)
    failed_runtime = json.loads((f.failed / "runtime-state.json").read_bytes())
    intermediate_runtime = json.loads((intermediate / "runtime-state.json").read_bytes())
    assert allocation["remaining_role_limits"]["instance-school-research"] == (
        f.request.execution.configuration["research_turns"]
        - json.loads((f.parent.directory / "runtime-state.json").read_bytes())["counters"]["instance-school-research"]
        - failed_runtime["counters"]["instance-school-research"]
        - intermediate_runtime["counters"]["instance-school-research"])
    config = {**f.request.execution.configuration, **allocation["remaining"]}
    runner = IdentityRepairRunner(repair=True, reread_previous=True)
    settings, profile = _native_settings(f.parent, tmp_path, monkeypatch, runner, config)
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=f.request.execution.campaign_id, campaign_max_calls=f.request.execution.campaign_max_calls,
        campaign_max_tokens=f.request.execution.campaign_max_tokens, configuration=config, profile=profile,
        absolute_deadline_unix=f.request.execution.absolute_deadline_unix)
    request = EntryPrefixRetryRequest(parent_manifest=prefix.parent_manifest, page_id=prefix.page_id,
        prefix_sha256=prefix.snapshot_sha256, owner_approval=f.request.owner_approval,
        independent_review=f.request.independent_review, execution=execution,
        predecessor_manifest=prefix.retry_predecessor_manifest,
        predecessor_failed_source=prefix.retry_failed_source_prefix)
    request, path = _save_request(f.authorization, request, "retry-request")
    result = execute_entry_prefix_continuation(path, f.parent.directory, retry_seed, predecessor_root=intermediate,
        settings=settings, campaign_root=f.parent.campaign_root)
    assert result.report["complete"], result.report
    child = tmp_path / child_id
    runtime = json.loads((child / "runtime-state.json").read_bytes())
    assert runtime["limits"] == allocation["remaining_role_limits"]
    assert runtime["deadline"] == f.request.execution.absolute_deadline_unix
    assert not {"submit_guide_research", "submit_boundary_check", "submit_reconciled_research",
                "submit_entry_sources"} & set(runner.calls)
    assert runner.calls.count("submit_roster_floor") == 2
    assert runner.calls.count("submit_guide_source_review") == 1
    assert runner.calls.count("submit_guide_reader_review") == 6
    assert runner.reread_done
    terminal_schemas = [json.loads(path.read_bytes())["host_request"]["tools"][-1]["parameters"]
        for path in (child / "model-operations").glob("*roster-floor*/codex-request.json")]
    repair_schemas = [schema for schema in terminal_schemas if "replace_identity" in json.dumps(schema)]
    assert repair_schemas
    for schema in repair_schemas:
        encoded = json.dumps(schema)
        assert "replace_identity" in encoded
        assert not any(name in encoded for name in ("add_question", "add_row", "expected_row_sha256",
            "decision_context_sha256", "base_revision_sha256"))
    first_packet = json.loads(runner.dispatches[0]["prompt"]["conversation"][0]["content"])
    assert first_packet["roster_row_repair_policy"] == "roster_row_repair.v2"
    assert not first_packet["proposal_protocol"]["initialized"]
    assert first_packet["proposal_protocol"]["row_directory"] == []
    assert "Unattested Guardian" not in json.dumps(first_packet)
    assert first_packet["retained_source_reread_leads"]
    assert all(row["name"] == "read_source" and row["operation_id"]
        for row in first_packet["retained_source_reread_leads"])
    handles = {key for lead in first_packet["retained_source_reread_leads"]
               for key in lead["available_original_handles"]}
    assert handles <= set(first_packet["omitted_evidence_ids"])
    assert handles <= _offered(first_packet)[2]
    assert handles - set(packet_original_records(first_packet))
    assert json.loads((child / "sources/action-state.json").read_bytes())["attempts"] == 1
    floor = json.loads((child / "editorial/instance-school/guide-roster-floor.json").read_bytes())
    assert [row["observed_name"] for row in floor["payload"]["rows"]] == ["Captain Rook"]
    assert floor["proposal_audit"]["commands"][-1]["host_binding"]["schema_version"] == "roster_row_repair_binding.v1"
    loaded = load_parent_inputs(child, "instance-school", seed_root=tmp_path / "cold-retry-seed")
    loaded.owner_inputs.validate()
    producers = loaded.owner_inputs.provenance.producers
    assert loaded.artifact_roots[producers.basis_root_id] == f.parent.directory.resolve()
    assert producers.roster_floor.root_id == producers.cast.root_id == producers.entries.root_id
    assert loaded.artifact_roots[producers.entries.root_id] == child.resolve()
    assert loaded.bound_prose.plan_sha256 == loaded.prepared_plan.plan_sha256
    assert _files(f.parent.directory) == parent_files
    assert _files(f.failed) == failed_files
    assert _files(intermediate) == intermediate_files
    ledger = json.loads(f.parent.ledger.path.read_bytes())
    assert all(ledger["operations"][key] == value for key, value in old_ledger["operations"].items())
    assert ledger["shared_allocations"][prefix.parent_manifest.raw_sha256]["members"] == sorted([
        f.parent.directory.name, f.failed.name, intermediate_id, child_id])
    assert allocation["used_source_actions"] >= 2
    before_dispatches = len(runner.dispatches)
    with pytest.raises(ResearchRuntimeError, match="terminal"):
        execute_entry_prefix_continuation(f.request_path, f.parent.directory, tmp_path / "first-prefix-seed",
            settings=f.settings, campaign_root=f.parent.campaign_root)
    assert len(runner.dispatches) == before_dispatches
