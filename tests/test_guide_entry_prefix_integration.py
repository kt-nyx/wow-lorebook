"""Entry-prefix recovery through real native receipts and pipeline stages.

Fictional immutable originals and the existing simulated external Codex process
are reused. No source/owner/planning verifier is replaced by an accepted seal.
"""
from __future__ import annotations

import json
import time
from copy import deepcopy
from hashlib import sha256

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import PairRunner, complete_pair

from pipeline.research.codex_runtime import CodexCampaignLedger


class RejectingRosterRunner(PairRunner):
    """Keep native roster rejection under both historical and focused repair grammars."""

    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal != "submit_roster_floor":
            return super().response(prompt)
        conversation = prompt["conversation"]
        if len(conversation) == 1:
            action = super().response(prompt)
            action["arguments"]["proposal"]["rows"][0]["observed_name"] = "Unattested Guardian"
            return action
        self.calls.append(terminal)
        feedback = json.loads(conversation[-1]["output"])["proposal_protocol"]
        # This is a real rejected native proposal, not a host-authored floor.
        row = deepcopy(feedback["row_directory"][0]["row"])
        if feedback.get("identity_row_repair"):
            return {"name": terminal, "arguments": {"proposal": {"kind": "repair_rows", "repairs": [{
                "kind": "replace_identity", "row_address": feedback["row_directory"][0]["row_address"],
                "observed_name": row["observed_name"], "evidence_ids": row["evidence_ids"]}]}}}
        return {"name": terminal, "arguments": {
            **{key: feedback[key] for key in ("decision_context_sha256", "base_revision_sha256")},
            "proposal": {"kind": "correct_floor", "operations": [{"kind": "add_row", "row": row}]}}}


@pytest.fixture
def partial_pair(tmp_path, monkeypatch):
    # Put the real fixture ledger at the ordinary service's campaign path from
    # creation; no copied ledger or refreshed allowance is introduced later.
    campaign_root = tmp_path / "campaigns"

    def ledger_at_campaign_path(_path, campaign_id, **kwargs):
        return CodexCampaignLedger(campaign_root / f"{campaign_id}.json", campaign_id, **kwargs)

    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", RejectingRosterRunner)
    monkeypatch.setattr(guide_catalog_fixture, "CodexCampaignLedger", ledger_at_campaign_path)
    parent = complete_pair(tmp_path / "parent", monkeypatch)
    # complete_pair calls the ordinary workflow directly; mirror the service's
    # real terminal ledger close without dropping either page's charges.
    parent.ledger.close_run(parent.directory.name, status="incomplete")
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", PairRunner)
    parent.campaign_root = campaign_root
    return parent


def test_native_partial_pair_stops_at_unaccepted_roster_without_losing_prefix(partial_pair):
    parent = partial_pair
    page = parent.directory / "editorial/instance-school"
    assert (page / "guide-research.json").is_file()
    assert (page / "guide-boundary.json").is_file()
    assert (page / "guide-reconciled-research.json").is_file()
    assert (page / "guide-entry-sources.json").is_file()
    failed = json.loads((page / "guide-roster-floor-failed.json").read_text())
    assert failed["stop_kind"] == "invalid_terminals"
    # Four genuinely stored but source-invalid proposals; focused repair no
    # longer permits additive duplicates as a substitute for fixing the row.
    assert len(failed["proposal_audit"]["commands"]) == 4
    assert len(failed["proposal_audit"]["state"]["rows"]) == 1
    assert not (page / "guide-roster-floor.json").exists()
    assert not (page / "guide-entries.json").exists()
    assert not (parent.directory / "guides/instance-school/revision-0/page.json").exists()
    assert (parent.directory / "guides/zone-grove/revision-0/page.json").is_file()
    ledger = json.loads(parent.ledger.path.read_text())
    assert ledger["runs"][parent.directory.name]["status"] == "incomplete"
    assert not ledger["blocked"]


def test_actual_native_prefix_loader_preserves_parent_and_rejects_other_page(partial_pair, tmp_path):
    from pipeline.research.guide_correction_inputs import ParentInputProblem
    from pipeline.research.guide_entry_prefix import load_entry_prefix

    parent = partial_pair
    manifest = parent.directory / "run-manifest.json"
    manifest_before, ledger_before = manifest.read_bytes(), parent.ledger.path.read_bytes()
    dispatches_before = len(parent.runner.dispatches)
    prefix = load_entry_prefix(parent.directory, "instance-school", seed_root=tmp_path / "prefix-seed")
    prefix.validate()
    assert prefix.page_id == prefix.basis.metadata.id == "instance-school"
    assert prefix.parent_run_id == parent.directory.name
    assert prefix.basis.ready
    assert not hasattr(prefix, "entries") and not hasattr(prefix, "selection")
    assert prefix.entry_source_result.model_dump(mode="json") == prefix.entry_source_phase.artifact["payload"]
    assert prefix.entry_source_phase.path.endswith("guide-entry-sources.json")
    assert all("roster-floor" not in ref.path for ref in prefix.native_phases)
    assert prefix.source_seed_path.is_file()
    imported = json.loads((prefix.source_seed_path.parent / "entry-prefix-import.json").read_text())
    assert imported["accepted_roster"] is False
    assert imported["new_model_calls"] == imported["new_source_fetches"] == 0
    with pytest.raises(ParentInputProblem, match="entry_prefix_has_later_accepted_work"):
        load_entry_prefix(parent.directory, "zone-grove", seed_root=tmp_path / "wrong-page-seed")
    assert manifest.read_bytes() == manifest_before
    assert parent.ledger.path.read_bytes() == ledger_before
    assert len(parent.runner.dispatches) == dispatches_before


def test_service_runs_fresh_roster_through_cold_loaded_current_manuscript(partial_pair, tmp_path, monkeypatch):
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_correction_inputs import _Root, load_parent_inputs
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_entry_prefix import load_entry_prefix
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixContinuationRequest,
        EntryPrefixContinuationReview,
        entry_prefix_allocation,
        entry_prefix_request_scope,
        execute_entry_prefix_continuation,
    )
    from pipeline.research.guide_owner_inputs import _inherited_prefix_entry_source
    from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes

    parent = partial_pair
    manifest_path = parent.directory / "run-manifest.json"
    manifest_before = manifest_path.read_bytes()
    old_ledger = json.loads(parent.ledger.path.read_bytes())
    seed = tmp_path / "continuation-seed"
    prefix = load_entry_prefix(parent.directory, "instance-school", seed_root=seed)
    child_id = "research-codex-prefix-school"
    allocation = entry_prefix_allocation(prefix, parent.ledger.path, child_run_id=child_id)
    configuration = deepcopy(json.loads(manifest_before)["frozen"]["configuration"])
    configuration.update(allocation["remaining"])

    # Simulate only the external native process, including readiness metadata.
    runner = PairRunner()
    executable = tmp_path / "parent/codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    counter = CodexTokenEstimate(settings.model)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds, input_counter=counter,
        max_input_tokens=configuration["max_input_tokens"], max_output_tokens=configuration["max_output_tokens"])
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=old_ledger["campaign_id"], campaign_max_calls=old_ledger["max_calls"],
        campaign_max_tokens=old_ledger["max_tokens"], configuration=configuration,
        profile=execution_profile(client), absolute_deadline_unix=time.time() + 120)
    authorization = tmp_path / "authorization"

    def authorize(name, value):
        return save_binding(authorization, name, value).model_copy(update={"root_id": "authorization"})

    approval = authorize("owner-approval.json", {"answer": "Approve and implement (Recommended)",
        "publication_approval": False,
        "scope": "verified completed research through entry-sources; fresh roster; full downstream checks; original shared accounting retained"})
    request = EntryPrefixContinuationRequest(parent_manifest=prefix.parent_manifest, page_id=prefix.page_id,
        prefix_sha256=prefix.snapshot_sha256, owner_approval=approval, independent_review=approval, execution=execution)
    def reviewed(candidate, label):
        review = EntryPrefixContinuationReview(request_scope_sha256=entry_prefix_request_scope(candidate),
            reviewer_id="fictional-independent-reviewer", approved=True,
            reason="The exact fictional prefix and finite allocation are checked.")
        candidate = candidate.model_copy(update={"independent_review": authorize(label + "-review.json", review.model_dump(mode="json"))})
        path = authorization / (label + ".json")
        path.write_bytes(canonical_bytes(candidate.model_dump(mode="json")))
        return candidate, path

    request, request_path = reviewed(request, "request")
    before_admission = parent.ledger.path.read_bytes()
    for label, changes, error in [
        ("other-author", {"author_variant": "separate"}, "original normal complete guide route"),
        ("integrated-author", {"author_variant": "integrated"}, "original normal complete guide route"),
        ("live-sources", {"live_sources": True}, "original source permissions"),
        ("provider", {"coordinate_provider": "live-wowhead", "live_sources": True}, "original source permissions"),
        ("acquisition", {"acquisition_mode": "rendered_html"}, "original source permissions"),
    ]:
        altered = request.model_copy(update={"execution": execution.model_copy(update={
            "configuration": {**configuration, **changes}})})
        _, altered_path = reviewed(altered, label)
        with pytest.raises(ValueError, match=error):
            execute_entry_prefix_continuation(altered_path, parent.directory, seed, settings=settings,
                campaign_root=parent.campaign_root)
    assert not runner.dispatches
    assert parent.ledger.path.read_bytes() == before_admission
    result = execute_entry_prefix_continuation(request_path, parent.directory, seed, settings=settings,
        campaign_root=parent.campaign_root)
    assert result.report["complete"], result.report
    assert set(result.report["pages"]) == {"instance-school"}
    assert not {"submit_guide_research", "submit_boundary_check", "submit_reconciled_research", "submit_entry_sources"} & set(runner.calls)
    assert runner.calls[0] == "submit_roster_floor"
    first_packet = json.loads(runner.dispatches[0]["prompt"]["conversation"][0]["content"])
    assert first_packet["proposal_protocol"]["initialized"] is False
    assert first_packet["proposal_protocol"]["row_directory"] == []
    assert "Unattested Guardian" not in json.dumps(first_packet)
    assert runner.calls.count("submit_guide_source_review") == 1
    assert runner.calls.count("submit_guide_reader_review") == 6
    loaded = load_parent_inputs(tmp_path / child_id, "instance-school", seed_root=tmp_path / "cold-seed")
    assert loaded.owner_inputs.basis.metadata.id == "instance-school"
    assert loaded.owner_inputs.entries.cast is not None
    producers = loaded.owner_inputs.provenance.producers
    assert producers.basis_root_id != producers.entries.root_id
    assert producers.roster_floor.root_id == producers.cast.root_id == producers.entries.root_id
    assert loaded.bound_prose.plan_sha256 == loaded.prepared_plan.plan_sha256
    assert loaded.authoring_artifacts.prepared_plan.root_id == producers.entries.root_id
    # This exact inherited producer is mandatory; the mixed-root exception does
    # not allow an arbitrary missing child-manifest path to disappear.
    bundle = loaded.owner_inputs.provenance
    without_source = bundle.model_copy(update={"native_phases": [ref for ref in bundle.native_phases
        if not (ref.root_id == producers.basis_root_id and ref.path.endswith("guide-entry-sources.json"))]})
    root = _Root(producers.entries.root_id, loaded.artifact_roots[producers.entries.root_id])
    with pytest.raises(ValueError, match="differs from prefix lineage"):
        _inherited_prefix_entry_source(root, without_source, page_id=loaded.page_id, depiction_key=loaded.depiction_key,
            basis=loaded.basis, artifact_roots=loaded.artifact_roots)
    assert manifest_path.read_bytes() == manifest_before
    ledger = json.loads(parent.ledger.path.read_bytes())
    assert all(ledger["operations"][key] == value for key, value in old_ledger["operations"].items())
    assert ledger["shared_allocations"][prefix.parent_manifest.raw_sha256]["members"] == sorted([parent.directory.name, child_id])
    before_retry = len(runner.dispatches)
    with pytest.raises(ResearchRuntimeError, match="terminal"):
        execute_entry_prefix_continuation(request_path, parent.directory, seed, settings=settings,
            campaign_root=parent.campaign_root)
    assert len(runner.dispatches) == before_retry
