"""Accepted ordinary selection resumes at public meaning, with native proof intact."""
import json
import time
from hashlib import sha256
from shutil import copytree

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import complete_pair
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_selection_resume import (
    SelectionResumeRequest,
    SelectionResumeRequestV2,
    SelectionResumeRequestV3,
    SelectionResumeRequestV4,
    SelectionResumeReview,
    _public_selection_boundary,
    execute_selection_resume,
    load_selection_resume,
    parse_selection_resume_request,
    selection_resume_request_scope,
)
from pipeline.research.runtime import canonical_bytes, digest


class RejectingPublicRunner(StoryPrefixQualityRunner):
    def response(self, prompt):
        result = super().response(prompt)
        if result["name"] == "submit_public_selection":
            result["arguments"]["decisions"][0]["evidence_ids"] = ["unread-public-proof"]
        return result


@pytest.fixture(scope="module")
def selected_parent(tmp_path_factory):
    base = tmp_path_factory.mktemp("accepted-selected-parent")
    patch = pytest.MonkeyPatch()
    campaigns = base / "campaigns"
    original = guide_catalog_fixture.run_guide_preview
    patch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaigns / f"{campaign_id}.json", campaign_id, **kwargs))
    patch.setattr(guide_catalog_fixture, "PairRunner", RejectingPublicRunner)
    patch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "quality_contract": "guide_quality.v1"}))
    try:
        parent = complete_pair(base / "parent", patch)
        parent.ledger.close_run(parent.directory.name, "incomplete")
        parent.campaign_root = campaigns
        assert not parent.report["complete"]
        assert (parent.directory / "editorial/zone-grove/guide-selection.json").is_file(), parent.report
        assert (parent.directory / "editorial/zone-grove/guide-public-selection-failed.json").is_file(), parent.report
        yield parent
    finally:
        patch.undo()


def test_v1_boundary_stays_preselection_and_v2_qualifies_exact_selected_parent(selected_parent, tmp_path):
    before = (selected_parent.directory / "run-manifest.json").read_bytes()
    ledger = selected_parent.ledger.path.read_bytes()
    with pytest.raises(ValueError, match="before first selection"):
        load_selection_resume(selected_parent.directory, "zone-grove", seed_root=tmp_path / "v1")
    loaded = load_selection_resume(selected_parent.directory, "zone-grove", seed_root=tmp_path / "v2",
        next_owner="public_selection")
    selected, failed = _public_selection_boundary(loaded)
    assert selected == loaded.owner_inputs.provenance.producers.selection
    assert failed.path.endswith("/guide-public-selection-failed.json")
    assert before == (selected_parent.directory / "run-manifest.json").read_bytes()
    assert ledger == selected_parent.ledger.path.read_bytes()


def prepared_request(parent, tmp_path, monkeypatch, *, coverage=False, editorial=False):
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation

    loaded = load_selection_resume(parent.directory, "zone-grove", seed_root=tmp_path / "seed",
        next_owner="public_selection")
    selected, failed = _public_selection_boundary(loaded)
    child_id = "research-codex-public-selection-resume"
    allocation = entry_prefix_allocation(loaded, parent.ledger.path, child_run_id=child_id)
    manifest = json.loads((parent.directory / "run-manifest.json").read_bytes())
    config = dict(manifest["frozen"]["configuration"])
    config.update(allocation["remaining"])
    runner = StoryPrefixQualityRunner()
    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model), max_input_tokens=config["max_input_tokens"],
        max_output_tokens=config["max_output_tokens"])
    ledger = json.loads(parent.ledger.path.read_bytes())
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=ledger["campaign_id"], campaign_max_calls=ledger["max_calls"],
        campaign_max_tokens=ledger["max_tokens"], configuration=config,
        profile=execution_profile(client), absolute_deadline_unix=time.time() + 180)
    authority = tmp_path / "authorization"

    def record(name, value):
        return save_binding(authority, name, value).model_copy(update={"root_id": "authorization"})

    keys = [row.proposal.key for row in loaded.entries.candidate_inventory.coverage if row.proposal.required and row.proposal.status == "gap"]
    next_owner = "source_reconciliation" if editorial else "source_coverage" if coverage else "public_selection"
    from pipeline.research.guide_entries import entry_source_reconciliation_scope

    scope = entry_source_reconciliation_scope(loaded.entries, prior_selection_questions=loaded.owner_inputs.selection_proposal.questions) if editorial else {}
    approval = record("owner.json", {"schema_version": "owner_cycle_design_authorization.v1",
        "scope": "current editorial/completeness/recovery cycle only", "publication_approval": False,
        "retained_restrictions": ["preserve evidence and accounting"], "next_owner": next_owner,
        **({"coverage_keys": keys} if coverage or editorial else {}),
        **({name: scope[name] for name in ("story_requiredness_keys", "question_relevance_keys")} if editorial else {})})
    request_type = SelectionResumeRequestV4 if editorial else SelectionResumeRequestV3 if coverage else SelectionResumeRequestV2
    request = request_type(parent_manifest=loaded.parent_manifest, page_id=loaded.page_id,
        next_owner=next_owner,
        **({"coverage_keys": keys, "accepted_entries": loaded.owner_inputs.provenance.producers.entries} if coverage or editorial else {}),
        **({"accepted_selection_proposal": loaded.owner_inputs.provenance.producers.selection_proposal,
            "story_requiredness_keys": scope["story_requiredness_keys"], "question_relevance_keys": scope["question_relevance_keys"]} if editorial else {}), owner_snapshot_sha256=loaded.owner_inputs.snapshot_sha256,
        source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode="json")),
        accepted_selection=selected, failed_public_selection=failed, owner_approval=approval,
        independent_review=approval, execution=execution)
    review = SelectionResumeReview(request_scope_sha256=selection_resume_request_scope(request),
        reviewer_id="independent-native-fixture", approved=True, reason="Exact selected owner and unfinished phase checked.")
    request = request.model_copy(update={"independent_review": record("review.json", review.model_dump(mode="json"))})
    path = authority / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    return loaded, request, path, settings, runner, allocation


def test_native_resume_starts_public_selection_and_cold_reopens_without_research_or_selection(selected_parent, tmp_path, monkeypatch):
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.results import read_research_result

    loaded, request, path, settings, runner, allocation = prepared_request(selected_parent, tmp_path, monkeypatch)
    manifest_before = (selected_parent.directory / "run-manifest.json").read_bytes()
    ledger_before = json.loads(selected_parent.ledger.path.read_bytes())
    result = execute_selection_resume(path, selected_parent.directory, tmp_path / "seed",
        settings=settings, campaign_root=selected_parent.campaign_root)
    assert result.report["complete"], result.report
    assert runner.calls[0] == "submit_public_selection"
    assert "submit_guide_selection" not in runner.calls and "submit_entry_sources" not in runner.calls
    assert "submit_story_decisions" not in runner.calls and "submit_guide_research" not in runner.calls
    assert runner.calls.count("submit_public_selection") == 1
    row = result.report["pages"]["zone-grove"]
    assert row["source_disposition"] == "pass" and row["reader_dispositions"] == ["pass"] * 6
    output = tmp_path / request.execution.child_run_id
    assert read_research_result(output).complete
    cold = load_parent_inputs(output, "zone-grove", seed_root=tmp_path / "cold")
    old, new = loaded.owner_inputs.provenance.producers, cold.owner_inputs.provenance.producers
    assert new.entries == old.entries and new.selection == old.selection and new.selection_proposal == old.selection_proposal
    assert cold.selection == loaded.selection
    assert cold.authoring_artifacts.schema_version == "guide_authoring_artifacts.v2"
    assert cold.selection.landmarks[0].target_guide_id == "instance-school"
    assert manifest_before == (selected_parent.directory / "run-manifest.json").read_bytes()
    after = json.loads(selected_parent.ledger.path.read_bytes())
    assert all(after["operations"][key] == value for key, value in ledger_before["operations"].items())
    state = json.loads((output / "runtime-state.json").read_bytes())
    assert state["limits"] == allocation["remaining_role_limits"]
    assert state["deadline"] == request.execution.absolute_deadline_unix


@pytest.mark.parametrize("fault", ["owner", "sources", "selection", "failure", "calls", "unknown_boundary"])
def test_changed_authority_or_allocation_refuses_before_dispatch(selected_parent, tmp_path, monkeypatch, fault):
    from pipeline.research.guide_selection_resume import _validate_request

    loaded, request, path, _, runner, _ = prepared_request(selected_parent, tmp_path, monkeypatch)
    value = request.model_dump(mode="json")
    if fault == "owner":
        value["owner_snapshot_sha256"] = "0" * 64
    elif fault == "sources":
        value["source_bindings_sha256"] = "0" * 64
    elif fault in {"selection", "failure"}:
        value["accepted_selection" if fault == "selection" else "failed_public_selection"]["raw_sha256"] = "0" * 64
    elif fault == "calls":
        value["execution"]["configuration"]["codex_run_max_calls"] += 1
    else:
        value["next_owner"] = "writing"
    before = selected_parent.ledger.path.read_bytes()
    with pytest.raises(ValueError):
        changed = parse_selection_resume_request(value)
        if fault == "calls":
            from test_guide_correction_contracts import save_binding

            review = SelectionResumeReview(request_scope_sha256=selection_resume_request_scope(changed),
                reviewer_id="independent-budget-fixture", approved=True, reason="Requested ceiling inspected.")
            binding = save_binding(path.parent, "budget-review.json", review.model_dump(mode="json"))
            changed = changed.model_copy(update={"independent_review": binding.model_copy(update={"root_id": "authorization"})})
        roots = {**loaded.artifact_roots, "authorization": path.parent}
        _validate_request(changed, loaded, roots, selected_parent.ledger.path, now=time.time())
    assert selected_parent.ledger.path.read_bytes() == before and runner.calls == []


def test_v1_wire_cannot_silently_select_new_boundary(selected_parent, tmp_path, monkeypatch):
    _, request, _, _, _, _ = prepared_request(selected_parent, tmp_path, monkeypatch)
    value = request.model_dump(mode="json")
    value["schema_version"] = "guide_selection_resume_request.v1"
    with pytest.raises(ValueError):
        SelectionResumeRequest.model_validate(value)


@pytest.mark.parametrize("fault", ["active_parent", "accepted_public", "changed_native_terminal"])
def test_later_work_and_forged_failure_cannot_reopen_boundary(selected_parent, tmp_path, fault):
    copied = tmp_path / "parent"
    copytree(selected_parent.directory, copied)
    if fault == "active_parent":
        state = json.loads((copied / "runtime-state.json").read_bytes())
        state["state"] = "researching"
        (copied / "runtime-state.json").write_bytes(canonical_bytes(state))
    else:
        manifest = json.loads((copied / "run-manifest.json").read_bytes())
        if fault == "accepted_public":
            path = "editorial/zone-grove/guide-public-selection-accepted.json"
            raw = canonical_bytes({"schema_version": "guide_public_selection.v1"})
        else:
            path = "editorial/zone-grove/guide-public-selection-failed.json"
            value = json.loads((copied / path).read_bytes())
            value["last_terminal"]["arguments"]["decisions"][0]["reason"] = "A forged native answer."
            raw = canonical_bytes(value)
        (copied / path).write_bytes(raw)
        manifest["artifacts"][path] = sha256(raw).hexdigest()
        (copied / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    with pytest.raises(ValueError):
        load_selection_resume(copied, "zone-grove", seed_root=tmp_path / "seed", next_owner="public_selection")


class CoverageParentRunner(RejectingPublicRunner):
    def response(self, prompt):
        result = super().response(prompt)
        packet = json.loads(prompt["conversation"][0]["content"])
        if result["name"] == "submit_entry_sources" and packet.get("subject", {}).get("id") == "zone-grove":
            from pipeline.research.guide_delivery import packet_original_records

            records = packet_original_records(packet)
            proof = next(iter(records))
            result["arguments"]["coverage"] = [{"key": "regional-invitations", "section": "story_invitations",
                "status": "gap", "candidate_keys": [], "required": True, "evidence_ids": [proof],
                "reason": "The independent story owner must still assess the observed invitation."}]
        return result


class CoverageResumeRunner(StoryPrefixQualityRunner):
    def response(self, prompt):
        packet = json.loads(prompt["conversation"][0]["content"])
        marker = packet.get("entry_source_coverage_reconciliation")
        if marker is not None:
            self.calls.append("submit_entry_sources")
            rows = [dict(row, status="source_backed",
                reason="The original describes a small routine errand; independent story judgment explicitly omits it.")
                for row in packet["required_coverage"]]
            from pipeline.research.guide_entries import EntrySourcePayload

            payload = EntrySourcePayload.model_validate({"coverage": rows,
                "coverage_evidence_ids": sorted({key for row in rows for key in row["evidence_ids"]}),
                "questions": packet["prior_source_questions"], "research_notes": []})
            return {"name": "submit_entry_sources", "arguments": payload.model_dump(mode="json")}
        return super().response(prompt)


@pytest.fixture(scope="module")
def coverage_parent(tmp_path_factory):
    # This is a genuine historical pre-reconciliation owner: all native source,
    # story, selection and rejected public requests are still independently made.
    import pipeline.research.guide_entries as entries_module

    base = tmp_path_factory.mktemp("selected-coverage-parent")
    patch = pytest.MonkeyPatch()
    campaigns = base / "campaigns"
    original = guide_catalog_fixture.run_guide_preview
    patch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaigns / f"{campaign_id}.json", campaign_id, **kwargs))
    patch.setattr(guide_catalog_fixture, "PairRunner", CoverageParentRunner)
    patch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "quality_contract": "guide_quality.v1"}))
    patch.setattr(entries_module, "reconcile_entry_source_coverage", lambda run, basis, entries, **kwargs: entries)
    try:
        parent = complete_pair(base / "parent", patch)
        parent.ledger.close_run(parent.directory.name, "incomplete")
        parent.campaign_root = campaigns
        assert (parent.directory / "editorial/zone-grove/guide-public-selection-failed.json").is_file(), parent.report
    finally:
        patch.undo()
    return parent


def test_v3_coverage_return_uses_new_native_sources_and_selector_then_cold_reopens(coverage_parent, tmp_path, monkeypatch):
    from pipeline.ai import codex_research_client
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_owner_inputs import owner_state
    from pipeline.research.results import read_research_result

    loaded, request, path, settings, _, allocation = prepared_request(coverage_parent, tmp_path, monkeypatch, coverage=True)
    assert not loaded.selection.inventory_complete
    runner = CoverageResumeRunner()
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    before = (coverage_parent.directory / "run-manifest.json").read_bytes()
    result = execute_selection_resume(path, coverage_parent.directory, tmp_path / "seed",
        settings=settings, campaign_root=coverage_parent.campaign_root)
    assert result.report["complete"], result.report
    assert runner.calls[0] == "submit_entry_sources"
    assert runner.calls.count("submit_entry_sources") == 1
    assert runner.calls.count("submit_guide_selection") == 1
    assert "submit_story_decisions" not in runner.calls and "submit_guide_research" not in runner.calls
    output = tmp_path / request.execution.child_run_id
    assert read_research_result(output).complete
    cold = load_parent_inputs(output, "zone-grove", seed_root=tmp_path / "cold")
    assert cold.selection.inventory_complete
    from dataclasses import replace

    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import _verify_entry_source_coverage

    native = [_completed_phase(_Root(ref.root_id, cold.artifact_roots[ref.root_id]), ref.path)
        for ref in cold.owner_inputs.provenance.native_phases]
    changed_inventory = cold.entries.candidate_inventory.model_copy(deep=True)
    changed_inventory.coverage[0].proposal.required = False
    with pytest.raises(ValueError, match="exact native derivation"):
        _verify_entry_source_coverage(cold.basis, replace(cold.entries, candidate_inventory=changed_inventory),
            native, library=cold.library)
    coverage_native = next(phase for phase in native if "entry_source_coverage_reconciliation" in phase.packet)
    coverage_native.packet["entry_source_coverage_reconciliation"]["story_decisions_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="qualified decisions or original context"):
        _verify_entry_source_coverage(cold.basis, cold.entries, native, library=cold.library)
    assert cold.entries.story_decisions == loaded.entries.story_decisions
    assert cold.entries.story_cards == loaded.entries.story_cards
    assert cold.entries.map_resolutions == loaded.entries.map_resolutions
    assert cold.entries.quests == loaded.entries.quests
    assert cold.entries.candidate_inventory.candidates == loaded.entries.candidate_inventory.candidates
    assert cold.owner_inputs.provenance.producers.entries != loaded.owner_inputs.provenance.producers.entries
    assert cold.owner_inputs.provenance.producers.selection != loaded.owner_inputs.provenance.producers.selection
    assert cold.selection.landmarks[0].target_guide_id == "instance-school"
    assert all(row.proposal.required for row in cold.entries.candidate_inventory.coverage)
    assert before == (coverage_parent.directory / "run-manifest.json").read_bytes()
    assert owner_state(cold.entries)["phase_paths"][:-1] == owner_state(loaded.entries)["phase_paths"]
    state = json.loads((output / "runtime-state.json").read_bytes())
    assert state["limits"] == allocation["remaining_role_limits"]
    assert state["deadline"] == request.execution.absolute_deadline_unix


@pytest.mark.parametrize("fault", ["missing_key", "extra_key", "duplicate_key", "accepted_entries", "v2_disguise"])
def test_v3_scope_changes_refuse_before_any_dispatch(coverage_parent, tmp_path, monkeypatch, fault):
    from pipeline.research.guide_selection_resume import _validate_request

    loaded, request, path, _, runner, _ = prepared_request(coverage_parent, tmp_path, monkeypatch, coverage=True)
    value = request.model_dump(mode="json")
    if fault == "missing_key":
        value["coverage_keys"] = []
    elif fault == "extra_key":
        value["coverage_keys"].append("unowned-gap")
    elif fault == "duplicate_key":
        value["coverage_keys"] *= 2
    elif fault == "accepted_entries":
        value["accepted_entries"]["raw_sha256"] = "0" * 64
    else:
        value["schema_version"] = "guide_selection_resume_request.v2"
    before = coverage_parent.ledger.path.read_bytes()
    with pytest.raises(ValueError):
        changed = parse_selection_resume_request(value)
        _validate_request(changed, loaded, {**loaded.artifact_roots, "authorization": path.parent},
            coverage_parent.ledger.path, now=time.time())
    assert runner.calls == [] and coverage_parent.ledger.path.read_bytes() == before


class RequiredStoryParentRunner(RejectingPublicRunner):
    def response(self, prompt):
        from pipeline.research.guide_delivery import packet_original_records
        from pipeline.research.guide_models import GuideCandidate
        from pipeline.research.guide_stories import StoryGroup
        from pipeline.research.models import Question

        result = super().response(prompt)
        packet = json.loads(prompt["conversation"][0]["content"])
        name = result["name"]
        records = packet_original_records(packet)
        if name in {"submit_guide_research", "submit_reconciled_research"} and packet.get("subject", {}).get("id") == "zone-grove":
            proof = next(key for key, row in records.items() if "small routine errand" in row["text"])
            native_scope = result["arguments"]["candidates"][0]["scope"]
            proposal = GuideCandidate.model_validate({"key": "small-errand", "kind": "story",
                "observed_name": "A Small Errand", "identity_evidence_ids": [proof],
                "type_description": "routine errand", "type_evidence_ids": [proof],
                "local_relation": "A local routine request in the Grove.", "local_relation_evidence_ids": [proof],
                "wiki_url": "https://warcraft.wiki.gg/wiki/A_Small_Errand", "required": True,
                "required_evidence_ids": [proof], "scope": {"depiction_key": native_scope["depiction_key"],
                    "representation_refs": native_scope["representation_refs"], "applicability": "current",
                    "evidence_ids": [proof], "qualification": "Initial research importance is provisional."}})
            result["arguments"]["candidates"].append(proposal.model_dump(mode="json"))
        elif name == "submit_story_decisions":
            quest = packet["quest_observations"][0]
            proof = quest["field_evidence"]["description"]
            group = StoryGroup.model_validate({"key": "routine-errand", "identity_anchor_quest_key": quest["key"],
                "member_quest_keys": [quest["key"]], "disposition": "supporting", "entries": [], "joins": [], "gaps": [],
                "significance_reason": "The original routine errand adds local context without a separate major story.",
                "evidence_ids": proof})
            result["arguments"].update(groups=[group.model_dump(mode="json")], omissions=[])
        elif name == "submit_guide_selection" and packet.get("subject", {}).get("id") == "zone-grove":
            candidate = next(row for row in packet["candidate_inventory"]["candidates"] if row["proposal"]["key"] == "small-errand")
            question = Question.model_validate({"key": "errand-required-map", "question": "Where does the required errand invitation start?",
                "affected_keys": [candidate["id"]], "material": True, "status": "open",
                "evidence_ids": candidate["proposal"]["required_evidence_ids"],
                "next_discriminating_source_or_null": "The exact initial contact location.", "resolution_or_null": None})
            result["arguments"]["questions"].append(question.model_dump(mode="json"))
            for row in result["arguments"]["coverage"]:
                if row["section"] == "story_invitations":
                    row.update(complete=False, reason="The provisionally required invitation has no qualified map.")
        return result


class EditorialResumeRunner(StoryPrefixQualityRunner):
    def response(self, prompt):
        from pipeline.research.guide_entries import EntrySourceReconciliationPayloadV2

        packet = json.loads(prompt["conversation"][0]["content"])
        if (getattr(self, "copy_stale_selection", False) and getattr(self, "stale_submitted", False)
                and prompt["enabled_actions"][-1]["name"] == "submit_guide_selection"):
            assert "latest accepted source-owner status" in json.dumps(prompt["conversation"])
            self.calls.append("submit_guide_selection")
            return self.correct_selection
        if packet.get("entry_source_coverage_reconciliation", {}).get("schema_version") == "entry_source_coverage_reconciliation.v2":
            self.calls.append("submit_entry_sources")
            item = packet["story_requiredness_inputs"][0]
            question = dict(packet["question_relevance_inputs"][0]["question"])
            reason = "The original explicitly calls this a routine errand; its supported context remains private supporting material."
            question.update(status="resolved", next_discriminating_source_or_null=None,
                evidence_ids=list(dict.fromkeys([*question["evidence_ids"], *item["evidence_ids"]])),
                resolution_or_null=packet["question_relevance_inputs"][0]["resolution_prefix"] + reason)
            payload = EntrySourceReconciliationPayloadV2(coverage_evidence_ids=item["evidence_ids"], coverage=[],
                questions=[*packet["prior_source_questions"], question], research_notes=[],
                story_requiredness=[{"candidate_id": item["candidate_id"], "candidate_key": item["candidate_key"],
                    "prior_required": True, "required": False, "story_group_key": item["story_group_key"],
                    "evidence_ids": item["evidence_ids"], "reason": reason}],
                question_relevance_resolutions=[{"question_key": question["key"], "candidate_id": item["candidate_id"],
                    "story_group_key": item["story_group_key"], "disposition": "editorial_requirement_withdrawn",
                    "evidence_ids": item["evidence_ids"], "reason": reason}])
            return {"name": "submit_entry_sources", "arguments": payload.model_dump(mode="json")}
        result = super().response(prompt)
        if (getattr(self, "copy_stale_selection", False) and result["name"] == "submit_guide_selection"
                and packet.get("latest_source_question_assessments") and not getattr(self, "stale_submitted", False)):
            self.stale_submitted = True
            self.correct_selection = json.loads(json.dumps(result))
            old = dict(packet["historical_selection_questions"][0])
            operative = packet["latest_source_question_assessments"][0]
            old["evidence_ids"] = list(dict.fromkeys([*old["evidence_ids"], *operative["evidence_ids"]]))
            result["arguments"]["questions"] = [old]
        return result


@pytest.fixture(scope="module")
def editorial_parent(tmp_path_factory):
    import pipeline.research.guide_entries as entries_module

    base = tmp_path_factory.mktemp("selected-editorial-parent")
    patch = pytest.MonkeyPatch()
    campaigns = base / "campaigns"
    original = guide_catalog_fixture.run_guide_preview
    patch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaigns / f"{campaign_id}.json", campaign_id, **kwargs))
    patch.setattr(guide_catalog_fixture, "PairRunner", RequiredStoryParentRunner)
    original_write = guide_catalog_fixture.write_json

    def write_named_quest(path, value):
        if path.name == "source_snapshots.json":
            for row in value:
                if row.get("source_id") == "small-errand":
                    row["section_blocks"][0]["text"] = row["section_blocks"][0]["text"].replace(
                        "{{Questbox|id=", "{{Questbox|name=A Small Errand|id=")
        return original_write(path, value)

    patch.setattr(guide_catalog_fixture, "write_json", write_named_quest)
    patch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "quality_contract": "guide_quality.v1"}))
    patch.setattr(entries_module, "reconcile_entry_source_coverage", lambda run, basis, entries, **kwargs: entries)
    try:
        parent = complete_pair(base / "parent", patch)
        parent.ledger.close_run(parent.directory.name, "incomplete")
        parent.campaign_root = campaigns
        assert (parent.directory / "editorial/zone-grove/guide-public-selection-failed.json").is_file(), parent.report
    finally:
        patch.undo()
    return parent


def test_v4_editorial_source_owner_preserves_unknown_location_and_reopens_completed_guide(editorial_parent, tmp_path, monkeypatch):
    from pipeline.ai import codex_research_client
    from pipeline.research.guide_correction_inputs import load_parent_inputs

    loaded, request, path, settings, _, _ = prepared_request(editorial_parent, tmp_path, monkeypatch, editorial=True)
    assert request.coverage_keys == [] and len(request.story_requiredness_keys) == 1
    old_question = loaded.owner_inputs.selection_proposal.questions[0]
    assert old_question.material and old_question.status == "open"
    runner = EditorialResumeRunner()
    copy_stale = runner.copy_stale_selection = True
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    before = (editorial_parent.directory / "run-manifest.json").read_bytes()
    result = execute_selection_resume(path, editorial_parent.directory, tmp_path / "seed",
        settings=settings, campaign_root=editorial_parent.campaign_root)
    assert result.report["complete"], result.report
    assert runner.calls[:2] == ["submit_entry_sources", "submit_guide_selection"]
    assert runner.calls.count("submit_guide_selection") == (2 if copy_stale else 1)
    assert "submit_story_decisions" not in runner.calls and "submit_guide_research" not in runner.calls
    cold = load_parent_inputs(tmp_path / request.execution.child_run_id, "zone-grove", seed_root=tmp_path / "cold")
    assert cold.selection.inventory_complete and cold.selection.landmarks[0].target_guide_id == "instance-school"
    assert cold.entries.story_decisions == loaded.entries.story_decisions and not cold.entries.story_cards
    assert cold.entries.map_resolutions == loaded.entries.map_resolutions == {}
    question = next(q for q in cold.entries.source_questions if q.key == old_question.key)
    assert question.question == old_question.question and question.material and question.status == "resolved"
    assert "exact starting location remains unknown" in question.resolution_or_null
    original = loaded.entries.candidate_inventory.model_dump(mode="json")
    revised = cold.entries.candidate_inventory.model_dump(mode="json")
    for row in original["candidates"]:
        if row["id"] in request.story_requiredness_keys:
            row["proposal"]["required"] = False
    assert revised == original
    assert before == (editorial_parent.directory / "run-manifest.json").read_bytes()
    phase = json.loads((tmp_path / request.execution.child_run_id / "editorial/zone-grove/guide-entry-selection.json").read_bytes())
    packet = json.loads(phase["history"][0]["content"])
    assert not packet.get("selection_continuation")  # Changed candidate requiredness needs a fresh selection owner.
    assert packet["historical_selection_questions"][0]["status"] == "open"
    assert packet["retained_selection_questions"][0] == packet["latest_source_question_assessments"][0]
    if copy_stale:
        assert "latest accepted source-owner status" in json.dumps(phase["history"])
    public = json.loads((tmp_path / request.execution.child_run_id / "editorial/zone-grove/guide-public-selection.json").read_bytes())
    context = json.loads(public["history"][0]["content"])["current_selection_context"]
    assert context["selected_story_cards"] == []
    assert context["story_judgments"][0]["disposition"] == "supporting"
    assert context["story_candidates"][0]["required"] is False
    assert "current_selection_context" not in json.loads((tmp_path / request.execution.child_run_id /
        "editorial/zone-grove/guide-public-selection-assignment.json").read_bytes())


@pytest.mark.parametrize("field", ["story_requiredness_keys", "question_relevance_keys", "accepted_selection_proposal", "v3_disguise"])
def test_v4_editorial_scope_is_explicit_and_cannot_expand(editorial_parent, tmp_path, monkeypatch, field):
    from pipeline.research.guide_selection_resume import _validate_request

    loaded, request, path, _, runner, _ = prepared_request(editorial_parent, tmp_path, monkeypatch, editorial=True)
    value = request.model_dump(mode="json")
    if field == "accepted_selection_proposal":
        value[field]["raw_sha256"] = "0" * 64
    elif field == "v3_disguise":
        value["schema_version"] = "guide_selection_resume_request.v3"
    else:
        value[field].append("unowned-obligation")
    before = editorial_parent.ledger.path.read_bytes()
    with pytest.raises(ValueError):
        changed = parse_selection_resume_request(value)
        _validate_request(changed, loaded, {**loaded.artifact_roots, "authorization": path.parent},
            editorial_parent.ledger.path, now=time.time())
    assert runner.calls == [] and editorial_parent.ledger.path.read_bytes() == before
