"""One actual native intent return, normal composition, and cold source replay."""
import json
import time
from copy import deepcopy
from hashlib import sha256

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import complete_pair
from test_guide_accepted_prefix_v3 import PrefixQualityRunner
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai.config import AISettings
from pipeline.research.guide_correction_contracts import (
    CastPublicLinkIntentScope,
    GuideCorrectionRequestV7,
)
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
from pipeline.research.runtime import canonical_bytes, digest


class LinkIntentRunner(StoryPrefixQualityRunner):
    parent=True
    def response(self,prompt):
        terminal=prompt["enabled_actions"][-1]["name"]
        packet=json.loads(prompt["conversation"][0]["content"])
        if terminal=="submit_cast_public_link_intent":
            context=packet["cast_public_link_intent_context"]
            return {"name":terminal,"arguments":dict(schema_version="cast_public_link_intent_decision.v1",
                context_sha256=digest(context),disposition="withhold",evidence_ids=context["scope"]["evidence_ids"],
                reason="The original article names a later office; the supplied suppression independently settles the exact old capability gap without changing the guardian.")}
        if terminal=="submit_caption_observations" and packet.get("subject",{}).get("id")=="instance-school":
            return PrefixQualityRunner.response(self,prompt)
        result=super().response(prompt)
        if terminal=="submit_cast_research":
            result["arguments"]["source_gaps"]=["The current article exposes a future office; retain its exact private URI but publish an unlinked ordinary portrait if all public links can be suppressed."]
        if self.parent and terminal=="submit_public_selection" and packet.get("envelope",{}).get("page_id")=="instance-school":
            result["arguments"]["decisions"][0]["evidence_ids"]=["unread-proof"]
        return result


@pytest.fixture(scope="module")
def link_parent(tmp_path_factory):
    tmp_path=tmp_path_factory.mktemp("cast-link-parent")
    monkeypatch=pytest.MonkeyPatch()
    runner=LinkIntentRunner()
    original_normalize=guide_catalog_fixture.normalize_wikitext
    def normalize(raw,**kwargs):
        if kwargs["identity"].canonical_title=="The School":
            raw=raw.replace("Captain Rook guards the School.", "Captain Rook guards the School. His present identity is [[Captain Rook]]; an article at [[Marshal Rook]] includes a future office.")
        return original_normalize(raw,**kwargs)
    monkeypatch.setattr(guide_catalog_fixture,"normalize_wikitext",normalize)
    monkeypatch.setattr(guide_catalog_fixture,"PairRunner",lambda:runner)
    original=guide_catalog_fixture.run_guide_preview
    monkeypatch.setattr(guide_catalog_fixture,"run_guide_preview",lambda *args,**kwargs:original(*args,**{**kwargs,"quality_contract":"guide_quality.v1"}))
    parent=complete_pair(tmp_path/"parent",monkeypatch)
    parent.ledger.close_run(parent.directory.name,"incomplete")
    assert (parent.directory/"editorial/instance-school/guide-selection.json").is_file(),parent.report
    yield parent
    monkeypatch.undo()


@pytest.mark.parametrize("accepted_continuation", [False, True])
def test_native_cast_link_intent_composition_and_cold_import(link_parent, tmp_path, monkeypatch, correction, accepted_continuation):
    parent = link_parent
    loaded = load_parent_inputs(parent.directory,"instance-school",seed_root=tmp_path/"loaded")
    cast = loaded.entries.cast
    actor = cast.actors[0]
    scope = CastPublicLinkIntentScope(kind="cast_public_link_intent",actor_id=actor.id,
        candidate_sha256=digest(actor.proposal.candidate.model_dump(mode="json")),cast_sha256=digest(cast.model_dump(mode="json")),
        withheld_wiki_url="https://warcraft.wiki.gg/wiki/Marshal_Rook",evidence_ids=tuple(actor.proposal.candidate.identity_evidence_ids),
        prior_cast_gap=cast.gaps[0],prior_cast_gap_sha256=digest(cast.gaps[0]))
    runner = LinkIntentRunner()
    runner.parent = False
    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.research_tokens import CodexTokenEstimate

    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model))
    ledger = json.loads(parent.ledger.path.read_bytes())
    original_operations = deepcopy(ledger["operations"])
    parent_manifest_before = (parent.directory / "run-manifest.json").read_bytes()
    snapshot = loaded.correction_snapshot("entries", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"])
    raw = correction[0].model_dump(mode="json")
    mutations = {(loaded.page_id,field) for field in ("cast","cast_obligations","gaps")}
    mutations.add((scope.actor_id,"publication_metadata"))
    artifacts = next(role.artifacts for role in loaded.artifact_roles if role.role == "original_evidence")
    raw["justification"].update(target_keys=[loaded.page_id,scope.actor_id], original_evidence_ids=list(scope.evidence_ids),
        original_artifacts=[ref.model_dump(mode="json") for ref in artifacts])
    raw["adjudication"].update(target_keys=[loaded.page_id,scope.actor_id], justification_sha256=digest(raw["justification"]),
        parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256, page_id=loaded.page_id,page_sha256=None,
        source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode="json")),original_evidence_ids=list(scope.evidence_ids))
    auth=tmp_path/"authorization"
    def record(name,value):return save_binding(auth,name,value).model_copy(update={"root_id":"authorization"}).model_dump(mode="json")
    config=json.loads((parent.directory/"run-manifest.json").read_bytes())["frozen"]["configuration"]
    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
    allocation=entry_prefix_allocation(loaded,parent.ledger.path,child_run_id="research-codex-cast-link-intent")
    config.update(allocation["remaining"])
    raw.update(schema_version="guide_correction_request.v7",kind="entry_requalification", parent_run_id=loaded.parent_run_id,
        parent_manifest=loaded.parent_manifest.model_dump(mode="json"),correction_root_run_id=loaded.parent_run_id,
        root_manifest=loaded.parent_manifest.model_dump(mode="json"),page_id=loaded.page_id,depiction_key=loaded.depiction_key,
        parent_page_sha256=None,affected_keys=[loaded.page_id,scope.actor_id],
        allowed_mutations=[dict(target_key=k,field_name=f) for k,f in mutations],
        preserved_records=[dict(target_key=k,field_name=f,canonical_sha256=value) for (k,f),value in snapshot.record_hashes.items() if (k,f) not in mutations],
        question_revisions=dict(snapshot.question_revisions),inputs=[role.model_dump(mode="json") for role in loaded.artifact_roles],
        sources=loaded.source_bindings.model_dump(mode="json"),decision_context=snapshot.decision_context.model_dump(mode="json"),
        requalification_scope=scope.model_dump(mode="json"),justification_artifact=record("justification.json",raw["justification"]),
        adjudication_artifact=record("adjudication.json",raw["adjudication"]))
    raw["execution"].update(child_run_id="research-codex-cast-link-intent",output_path=str(tmp_path/"research-codex-cast-link-intent"),
        campaign_id=ledger["campaign_id"],campaign_max_calls=ledger["max_calls"],campaign_max_tokens=ledger["max_tokens"],
        configuration=config,profile=execution_profile(client).model_dump(mode="json"),absolute_deadline_unix=time.time()+600)
    request=GuideCorrectionRequestV7.model_validate_json(canonical_bytes(raw))
    path=auth/"request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    campaigns=tmp_path/"campaigns"
    campaigns.mkdir()
    campaign=campaigns/(ledger["campaign_id"]+".json")
    original_ledger_path=parent.ledger.path
    original_ledger_bytes=original_ledger_path.read_bytes()
    campaign.write_bytes(original_ledger_bytes)
    parent_root=parent.directory
    options={"lineage_roots":{"authorization":auth}}
    if accepted_continuation:
        from accepted_entry_continuation_fixture import prepare_accepted_entry_continuation
        request,path,parent_root,options,unchanged=prepare_accepted_entry_continuation(
            request,path,loaded,settings,campaigns,monkeypatch,runner)
    result=execute_guide_correction(path,parent_root,tmp_path/"execution-seed",settings=AISettings(codex_executable=executable),
        campaign_root=campaigns,**options)
    if accepted_continuation:
        unchanged()
    assert result.complete,result
    output=tmp_path/request.execution.child_run_id
    cold=load_parent_inputs(output,loaded.page_id,seed_root=tmp_path/"cold")
    assert cold.entries.source_questions==loaded.entries.source_questions
    assert cold.entries.cast.rows==cast.rows
    unchanged=deepcopy(cold.entries.cast.actors)
    unchanged[0].proposal.candidate.metadata.pop()
    assert unchanged==cast.actors
    assert cold.selection.characters[0].default_identity.wiki_url is None
    assert cold.selection.characters[0].revealed_identity.wiki_url is None
    assert not cold.selection.characters[0].disclosure.identity_is_spoiler
    assert cold.entries.cast.required_roster_keys==cast.required_roster_keys
    assert cold.entries.cast.pending_rank_coverage==cast.pending_rank_coverage
    assert not cold.entries.cast.gaps and not cold.entries.gaps
    assert cold.selection.inventory_complete
    assert not cold.selection.inventory_gaps
    assert cold.entries.source_packet["cast_public_link_intent"]["scope"]==scope.model_dump(mode="json")
    assert cold.prepared_draft is not None
    assert "submit_cast_research" not in runner.calls and "submit_roster_floor" not in runner.calls
    assert (parent.directory / "run-manifest.json").read_bytes() == parent_manifest_before
    assert original_ledger_path.read_bytes()==original_ledger_bytes
    after_ledger = json.loads(campaign.read_bytes())
    assert all(after_ledger["operations"][key] == value for key,value in original_operations.items())
    runtime = json.loads((output / "runtime-state.json").read_bytes())
    assert runtime["deadline"] == request.execution.absolute_deadline_unix
    from pipeline.research.guide_cast import qualify_cast_public_link_intent
    for defect in ("producer", "predecessor", "actor", "retained-source"):
        changed=deepcopy(cold.entries)
        receipt=changed.source_packet["cast_public_link_intent"]
        if defect=="producer":
            receipt["intent_phase"]["raw_sha256"]="0"*64
        elif defect=="predecessor":
            receipt["predecessor_entries"]["raw_sha256"]="0"*64
        elif defect=="actor":
            changed.cast.actors[0].proposal.candidate.observed_name="Another actor"
        else:
            changed.cast.actors[0].proposal.candidate.local_relation="Changed source fact"
        with pytest.raises(ValueError):
            qualify_cast_public_link_intent(changed,roots=cold.owner_inputs.artifact_roots,library=cold.library,
                native_origins=cold.owner_inputs.provenance.native_origins)
