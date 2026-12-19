"""Retained zone correction receives only exact versioned coverage authority."""
import json
import time
from copy import deepcopy
from hashlib import sha256

import guide_catalog_fixture
import pytest
from story_reconciliation_fixture import MappedPairRunner, mapped_pair
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai.config import AISettings
from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV7
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.runtime import canonical_bytes, digest


class ZoneReturnRunner(StoryPrefixQualityRunner, MappedPairRunner):
    parent = True
    open_selector = False

    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(prompt["conversation"][0]["content"])
        page = packet.get("subject", {}).get("id")
        protocol = packet.get("proposal_protocol", {})
        if terminal == "submit_guide_selection" and protocol and any(
                row.get("current_selector_question") for row in protocol.get("selection_questions", ())):
            self.calls.append(terminal)
            updates=[]
            for row in protocol["selection_questions"]:
                question=deepcopy(row["current_selector_question"])
                question.update(status="resolved",resolution_or_null="The retained exact qualified map proof supports this marker.",
                    next_discriminating_source_or_null=None)
                updates.append(dict(expected_question_sha256=row["expected_selection_question_sha256"],question=question))
            return {"name":terminal,"arguments":dict(decision_context_sha256=protocol["decision_context_sha256"],
                base_revision_sha256=protocol["base_revision_sha256"],question_updates=[],selector_question_updates=updates,
                coverage_updates=[{**row,"coverage":{**row["coverage"],"complete":True}} for row in protocol["affected_coverage"]],
                reconsideration_requests=[])}
        if terminal == "submit_entry_sources" and "entry_source_coverage_reconciliation" in packet:
            rows = deepcopy(packet["required_coverage"])
            for row in rows:
                if not self.parent:
                    row.update(status="source_backed", reason="The rechecked finite originals account for all significant starts.")
            self.calls.append(terminal)
            return {"name": terminal, "arguments": dict(candidates=[], roster_document_ids=[], coverage=rows,
                coverage_evidence_ids=list(packet_original_records(packet)), questions=packet["prior_source_questions"], research_notes=[])}
        if terminal == "submit_story_decisions" and "retained_story_decisions" in packet:
            self.calls.append(terminal)
            question = deepcopy(packet["retained_story_decisions"]["source_gaps"][0])
            prior_hash = digest(question)
            question.update(status="resolved", resolution_or_null="The already-read original describes this as a small routine errand.")
            return {"name": terminal, "arguments": dict(
                decision_context_sha256=packet["proposal_protocol"]["decision_context_sha256"],
                base_revision_sha256=packet["proposal_protocol"]["base_revision_sha256"],
                entry_replacements=[], entry_additions=[], group_updates=[], omissions_or_null=None,
                question_updates=[dict(expected_question_sha256=prior_hash, question=question)])}
        if terminal == "submit_caption_observations" and not any(
                "ancient trees" in row["text"] for row in packet_original_records(packet).values()):
            from test_guide_accepted_prefix_v3 import PrefixQualityRunner
            return PrefixQualityRunner.response(self, prompt)
        result = super().response(prompt)
        if result["name"] == terminal and page == "zone-grove" and terminal in {"submit_guide_research", "submit_reconciled_research"}:
            eid = next(iter(packet_original_records(packet)))
            result["arguments"]["coverage"] = [dict(key="grove-stories", section="story_invitations", required=True,
                candidate_keys=[], evidence_ids=[eid], status="gap", reason="Significant start coverage awaits final source reconciliation.")]
        if result["name"] == terminal and terminal == "submit_entry_maps":
            result["arguments"]["questions"] = deepcopy(packet.get("prior_source_questions", []))
            known={row["key"] for row in result["arguments"]["questions"]}
            for route in packet["principal_routes"]:
                key="map-identity-"+route["key"]
                if key not in known:
                    result["arguments"]["questions"].append(dict(key=key,
                        question="Which original map clause identifies this existing route?",affected_keys=[route["key"]],
                        material=True,status="resolved",evidence_ids=list(packet_original_records(packet))[:1],
                        resolution_or_null="The retained original giver/map clause supports the qualified destination.",
                        next_discriminating_source_or_null=None))
        if result["name"] == terminal and terminal == "submit_entry_sources" and "prior_source_questions" in packet:
            result["arguments"]["questions"] = packet["prior_source_questions"]
        if self.parent and page == "zone-grove" and terminal == "submit_story_decisions" and not packet.get("prior_source_questions"):
            proof = next(eid for eid,row in packet_original_records(packet).items() if "small routine errand" in row["text"])
            result["arguments"]["source_gaps"] = [dict(key="routine-significance", question="Does this routine errand need a separate major story?",
                affected_keys=["zone-grove"], material=True, evidence_ids=[proof], status="open",
                next_discriminating_source_or_null="The original errand account.", resolution_or_null=None)]
        if self.parent and terminal == "submit_public_selection" and packet.get("envelope", {}).get("page_id") == "zone-grove":
            result["arguments"]["decisions"][0]["evidence_ids"] = ["unread-proof"]
        if self.open_selector and terminal == "submit_guide_selection":
            route=next(key for key,value in packet["qualified_map_status"].items() if value["status"]=="resolved")
            eid=next(iter(packet_original_records(packet)))
            result["arguments"]["questions"].append(dict(key="precise-marker-proof",question="Which exact original supports the retained marker?",
                affected_keys=[route],material=True,status="open",evidence_ids=[eid],
                next_discriminating_source_or_null="The already qualified map proof",resolution_or_null=None))
            next(row for row in result["arguments"]["coverage"] if row["section"]=="story_invitations")["complete"]=False
        if self.open_selector and terminal == "submit_public_selection_check":
            result["arguments"].update(disposition="revise",no_missing_important_meaning=False,
                findings=["The exact selector-owned marker proof remains unresolved."])
        return result


@pytest.fixture(scope="module")
def zone_parent(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("zone-requalification-parent")
    monkeypatch = pytest.MonkeyPatch()
    runner = ZoneReturnRunner()
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", lambda: runner)
    original = guide_catalog_fixture.run_guide_preview
    monkeypatch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *a, **kw:
        original(*a, **{**kw, "quality_contract": "guide_quality.v1"}))
    import story_reconciliation_fixture

    monkeypatch.setattr(story_reconciliation_fixture, "MappedPairRunner", ZoneReturnRunner)
    parent = mapped_pair(tmp / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    assert (parent.directory / "editorial/zone-grove/guide-selection.json").is_file(), parent.report
    loaded = load_parent_inputs(parent.directory, "zone-grove", seed_root=tmp / "seed")
    assert loaded.entries.candidate_inventory.coverage[0].proposal.status == "gap"
    yield parent, loaded
    monkeypatch.undo()


@pytest.mark.parametrize("technical_retry", [False, True, "schema_continuation", "selected_continuation"])
def test_native_zone_return_exact_coverage_fresh_selection_and_cold(zone_parent, tmp_path, monkeypatch, correction, technical_retry):
    parent, loaded = zone_parent
    runner = ZoneReturnRunner()
    runner.parent = False
    runner.open_selector = technical_retry == "selected_continuation"
    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation

    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model))
    ledger = json.loads(parent.ledger.path.read_bytes())
    original_ledger_bytes = parent.ledger.path.read_bytes()
    child_id = "research-codex-zone-requalification-" + ("schema" if technical_retry=="schema_continuation" else "technical" if technical_retry else "ordinary")
    assert child_id not in ledger["runs"]
    old_operations = deepcopy(ledger["operations"])
    old_manifest = (parent.directory / "run-manifest.json").read_bytes()
    snapshot = loaded.correction_snapshot("entries", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"], include_entry_coverage=True)
    raw = correction[0].model_dump(mode="json")
    mutations = {(loaded.page_id, "coverage"), (loaded.page_id, "gaps"), (loaded.page_id, "questions")}
    artifacts = next(role.artifacts for role in loaded.artifact_roles if role.role == "original_evidence")
    ids = sorted(loaded.entries.offered_evidence_ids)
    raw["justification"].update(target_keys=[loaded.page_id,"routine-significance"], original_evidence_ids=ids,
        original_artifacts=[r.model_dump(mode="json") for r in artifacts])
    raw["adjudication"].update(target_keys=[loaded.page_id,"routine-significance"], justification_sha256=digest(raw["justification"]),
        parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256, page_id=loaded.page_id, page_sha256=None,
        source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode="json")), original_evidence_ids=ids)
    auth = tmp_path / "authorization"
    def record(name, value):
        return save_binding(auth, name, value).model_copy(update={"root_id": "authorization"}).model_dump(mode="json")
    config = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"]
    allocation = entry_prefix_allocation(loaded, parent.ledger.path, child_run_id=child_id)
    config.update(allocation["remaining"])
    raw.update(schema_version="guide_correction_request.v7", kind="entry_requalification",
        parent_run_id=loaded.parent_run_id, parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id, root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        page_id=loaded.page_id, depiction_key=loaded.depiction_key, parent_page_sha256=None, affected_keys=[loaded.page_id,"routine-significance"],
        allowed_mutations=[dict(target_key=k, field_name=f) for k,f in mutations],
        preserved_records=[dict(target_key=k, field_name=f, canonical_sha256=v) for (k,f),v in snapshot.record_hashes.items() if (k,f) not in mutations],
        question_revisions=dict(snapshot.question_revisions), inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles],
        sources=loaded.source_bindings.model_dump(mode="json"), decision_context=snapshot.decision_context.model_dump(mode="json"),
        requalification_scope=dict(kind="zone_entries",
            prior_candidate_inventory_sha256=digest(loaded.entries.candidate_inventory.model_dump(mode="json")),
            prior_quest_universe_sha256=digest([q.model_dump(mode="json") for q in loaded.entries.quests]),
            coverage_keys=[r.proposal.key for r in loaded.entries.candidate_inventory.coverage if r.proposal.required and r.proposal.status == "gap"]),
        justification_artifact=record("justification.json", raw["justification"]), adjudication_artifact=record("adjudication.json", raw["adjudication"]))
    raw["execution"].update(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=ledger["campaign_id"], campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"],
        configuration=config, profile=execution_profile(client).model_dump(mode="json"), absolute_deadline_unix=time.time()+600)
    request = GuideCorrectionRequestV7.model_validate_json(canonical_bytes(raw))
    path = auth / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    campaigns = tmp_path / "campaigns"
    campaigns.mkdir()
    campaign = campaigns / (ledger["campaign_id"] + ".json")
    campaign.write_bytes(original_ledger_bytes)
    retry_options = {"lineage_roots": {"authorization": auth}}
    if technical_retry and technical_retry != "selected_continuation":
        from technical_retest_fixture import prepare_native_technical_retry
        request, path, retry_options, preserved_failure = prepare_native_technical_retry(
            request, path, loaded, settings, campaigns, monkeypatch, runner, zero=True,
            default_namespace=technical_retry=="schema_continuation")
    parent_root=parent.directory
    execution_seed=tmp_path/"execution-seed"
    if technical_retry=="selected_continuation":
        from accepted_entry_continuation_fixture import prepare_accepted_entry_continuation
        request,path,parent_root,retry_options,preserved_failure=prepare_accepted_entry_continuation(
            request,path,loaded,settings,campaigns,monkeypatch,runner,selected_checkpoint=True)
    if technical_retry=="schema_continuation":
        execution_seed=path.parent.parent/"continuation-seed"
        from schema_rejection_continuation_fixture import prepare_schema_rejection_continuation
        request,path,parent_root,retry_options,preserved_schema=prepare_schema_rejection_continuation(
            request,path,loaded,settings,campaigns,monkeypatch,runner,retry_options)
    result = execute_guide_correction(path, parent_root, execution_seed, settings=settings,
        campaign_root=campaigns, **retry_options)
    assert result.complete, result
    from pipeline.research.guide_correction_entries import prepare_entry_correction
    for field, value in (("prior_candidate_inventory_sha256", "0"*64),
            ("prior_quest_universe_sha256", "0"*64), ("coverage_keys", ("unrequested-gap",))):
        changed = request.model_copy(update={"requalification_scope": request.requalification_scope.model_copy(update={field:value})})
        with pytest.raises(ValueError, match="retained_inventory_or_coverage_scope"):
            prepare_entry_correction(loaded, changed, source_followup=False)
    cold = load_parent_inputs(tmp_path / request.execution.child_run_id, loaded.page_id, seed_root=tmp_path / "cold")
    assert cold.entries.quests == loaded.entries.quests
    assert cold.entries.story_decisions.groups == loaded.entries.story_decisions.groups
    assert cold.entries.source_questions[0].status == "resolved"
    assert loaded.entries.source_questions[0].status == "open"
    assert cold.entries.candidate_inventory.candidates == loaded.entries.candidate_inventory.candidates
    assert cold.entries.candidate_inventory.coverage[0].proposal.status == "source_backed"
    assert cold.selection.inventory_complete and cold.prepared_draft is not None
    assert "submit_guide_selection" in runner.calls and "submit_guide_research" not in runner.calls
    assert (parent.directory / "run-manifest.json").read_bytes() == old_manifest
    assert all(json.loads(campaign.read_bytes())["operations"][k] == v for k,v in old_operations.items())
    assert parent.ledger.path.read_bytes() == original_ledger_bytes
    if technical_retry:
        preserved_failure()
    if technical_retry=="selected_continuation":
        manifest=json.loads((tmp_path/request.execution.child_run_id/"run-manifest.json").read_bytes())
        assert manifest["frozen"]["guide_authorized_continuation"]["max_public_pairs"]==1
        assert len(manifest["frozen"]["guide_authorized_continuation"]["prior_public_history"])==4
        assert cold.selection.inventory_complete
        assert cold.selection.landmarks==loaded.selection.landmarks
        assert cold.entries.map_resolutions==loaded.entries.map_resolutions
    if technical_retry=="schema_continuation":
        preserved_schema()


def test_equal_story_payloads_follow_exact_declared_owner_order():
    from types import SimpleNamespace

    from pipeline.research.guide_owner_inputs import _final_declared_story_phase
    initial = SimpleNamespace(path="initial.json", root=SimpleNamespace(root_id="owner"))
    followup = SimpleNamespace(path="followup.json", root=SimpleNamespace(root_id="owner"))
    unrelated = SimpleNamespace(path="followup.json", root=SimpleNamespace(root_id="unbound-other"))
    result = _final_declared_story_phase([unrelated, followup, initial],
        phase_paths=("initial.json", "source.json", "followup.json"), producer_root_id="owner")
    assert result is followup
    for candidates, paths, owner in (([initial,followup], (), "owner"),
            ([initial,followup], ("initial.json","followup.json"), "wrong-root"),
            ([unrelated], ("followup.json",), "owner"),
            ([followup,followup], ("followup.json",), "owner")):
        with pytest.raises(ValueError):
            _final_declared_story_phase(candidates, phase_paths=paths, producer_root_id=owner)
