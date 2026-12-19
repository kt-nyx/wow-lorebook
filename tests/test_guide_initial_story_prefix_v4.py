"""Accepted source work can precede a failed first story result without accepting it."""
import json
import time
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import PairRunner, complete_pair

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.guide_delivery import history_original_records
from pipeline.research.guide_entry_prefix import (
    _validate_initial_story_source_checkpoint,
    load_entry_prefix,
)


class RejectFirstStoryRunner(PairRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal == "submit_story_decisions":
            self.calls.append(terminal)
            packet = json.loads(prompt["conversation"][0]["content"])
            result = {"groups": [], "omissions": [], "pair_decisions": [], "source_gaps": [], "research_notes": []}
            if "owned_result_domain" in packet:
                protocol = packet["proposal_protocol"]
                result.update({key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")})
                result["research_notes"] = []
            return {"name": terminal, "arguments": result}
        return super().response(prompt)


@pytest.fixture
def initial_story_parent(tmp_path, monkeypatch):
    campaign_root = tmp_path / "campaigns"
    monkeypatch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaign_root / f"{campaign_id}.json", campaign_id, **kwargs))
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", RejectFirstStoryRunner)
    parent = complete_pair(tmp_path / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    return parent


def test_first_story_v4_authenticates_sources_and_projection_without_an_accepted_partition(initial_story_parent, tmp_path):
    parent = initial_story_parent
    page = parent.directory / "editorial/zone-grove"
    assert (page / "guide-major-stories-failed.json").is_file(), parent.report
    assert not (page / "guide-major-stories.json").exists()
    before_manifest = (parent.directory / "run-manifest.json").read_bytes()
    before_ledger, before_calls = parent.ledger.path.read_bytes(), len(parent.runner.dispatches)
    prefix = load_entry_prefix(parent.directory, "zone-grove", seed_root=tmp_path / "seed",
        accepted_boundary="story_initial")
    prefix.validate()
    assert prefix.next_owner == "story_initial"
    assert prefix.failed_source_prefix is None and prefix.failed_source_prefixes == ()
    assert prefix.accepted_source_prefix.artifact.path.endswith("guide-entry-sources.json")
    assert prefix.accepted_predecessor_phases == ()
    assert len(prefix.initial_story_quests) == 1
    assert prefix.initial_story_projection.path.endswith("guide-quest-field-projection.json")
    snapshot = prefix._snapshot()["accepted_entry_boundary"]
    assert snapshot["schema_version"] == "accepted_entry_boundary.v4"
    assert snapshot["predecessors"] == []
    assert snapshot["accepted_source_prefix"] == prefix.accepted_source_prefix.model_dump(mode="json")
    assert snapshot["initial_story_projection"]["raw_sha256"]
    assert json.loads((tmp_path / "seed/entry-prefix-import.json").read_bytes())["schema_version"] == "guide_entry_prefix_import.v4"
    assert all("failed" not in ref.path for ref in prefix.native_phases)
    assert before_manifest == (parent.directory / "run-manifest.json").read_bytes()
    assert before_ledger == parent.ledger.path.read_bytes()
    assert before_calls == len(parent.runner.dispatches)
    failed = json.loads((page / "guide-major-stories-failed.json").read_bytes())
    for fault in ("frame", "projection", "quest_universe"):
        packet = deepcopy(failed["phase_packet"])
        if fault == "frame":
            packet["independent_boundary"]["entry_situation"] = "An incompatible later opening."
        elif fault == "projection":
            packet["quest_field_projection"]["artifact_digest"] = "0" * 64
        else:
            packet["quest_observations"] = []
        with pytest.raises(ValueError, match="entry_prefix_initial_story"):
            _validate_initial_story_source_checkpoint(_Root("parent", parent.directory),
                SimpleNamespace(packet=packet, artifact=failed, delivered=set(history_original_records(failed["history"]))),
                library=prefix.library, provider_index=prefix.provider_index, basis=prefix.basis,
                source_result=prefix.entry_source_result, accepted_records=prefix.source_records,
                representation_refs=prefix.representation_refs)
    altered = deepcopy(prefix.initial_story_quests[0])
    altered.title = "Changed source universe"
    object.__setattr__(prefix, "initial_story_quests", (altered,))
    with pytest.raises(ValueError, match="changed_after_qualification"):
        prefix.validate()


@pytest.mark.parametrize("next_owner,page_id,stopped_phase", [
    ("story_initial", "zone-grove", "guide-major-stories"),
    ("roster_initial", "instance-school", "guide-roster-floor"),
])
def test_v4_source_boundary_without_failed_artifact_runs_native_owner_and_cold_imports(
        tmp_path, monkeypatch, next_owner, page_id, stopped_phase):
    from test_guide_accepted_prefix_v3 import PrefixQualityRunner
    from test_guide_correction_contracts import save_binding
    from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixContinuationReview,
        InitialStoryEntryPrefixRequest,
        entry_prefix_allocation,
        entry_prefix_request_scope,
        execute_entry_prefix_continuation,
    )
    from pipeline.research.runtime import canonical_bytes
    from pipeline.research.stage import _Run

    campaign_root = tmp_path / "campaigns"
    monkeypatch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaign_root / f"{campaign_id}.json", campaign_id, **kwargs))
    phase = _Run.phase

    def host_io_stop(run, subject, name, *args, **kwargs):
        if subject == page_id and name == stopped_phase:
            raise PermissionError("Fixture host storage stop after accepted entry sources")
        return phase(run, subject, name, *args, **kwargs)

    monkeypatch.setattr(_Run, "phase", host_io_stop)
    parent = complete_pair(tmp_path / "parent", monkeypatch)
    monkeypatch.setattr(_Run, "phase", phase)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    directory = parent.directory / "editorial" / page_id
    assert not (directory / (stopped_phase + "-failed.json")).exists()
    assert not (directory / (stopped_phase + ".json")).exists()
    assert parent.report["pages"][page_id]["error_type"] == "PermissionError"
    manifest_before = (parent.directory / "run-manifest.json").read_bytes()
    ledger_before = json.loads(parent.ledger.path.read_bytes())
    prefix = load_entry_prefix(parent.directory, page_id, seed_root=tmp_path / "seed", accepted_boundary=next_owner)
    assert prefix.failed_source_prefixes == () and prefix.accepted_predecessor_phases == ()
    assert prefix.accepted_source_prefix.artifact.path.endswith("guide-entry-sources.json")
    if next_owner == "story_initial":
        assert prefix.initial_story_quests
    child_id = "research-codex-v4-" + next_owner
    allocation = entry_prefix_allocation(prefix, parent.ledger.path, child_run_id=child_id)
    configuration = json.loads(manifest_before)["frozen"]["configuration"]
    configuration.update(allocation["remaining"])
    runner = StoryPrefixQualityRunner() if next_owner == "story_initial" else PrefixQualityRunner()
    executable = tmp_path / "parent/codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model), max_input_tokens=configuration["max_input_tokens"],
        max_output_tokens=configuration["max_output_tokens"])
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=ledger_before["campaign_id"], campaign_max_calls=ledger_before["max_calls"],
        campaign_max_tokens=ledger_before["max_tokens"], configuration=configuration,
        profile=execution_profile(client), absolute_deadline_unix=time.time() + 180)
    authority = tmp_path / "authorization"

    def record(name, value):
        return save_binding(authority, name, value).model_copy(update={"root_id": "authorization"})

    approval = record("owner.json", {"publication_approval": False, "next_owner": next_owner,
        "authorized_plan": "docs/guide-quality-implementation-plan.md",
        "owner_instruction": "Fixture authorization of the checked accepted-source boundary.",
        "scope": "verified accepted entry checkpoint; unfinished owner and full downstream checks; original shared accounting retained"})
    request = InitialStoryEntryPrefixRequest(parent_manifest=prefix.parent_manifest, page_id=page_id,
        prefix_sha256=prefix.snapshot_sha256, next_owner=next_owner, accepted_source_prefix=prefix.accepted_source_prefix,
        owner_approval=approval, independent_review=approval, execution=execution)
    review = EntryPrefixContinuationReview(request_scope_sha256=entry_prefix_request_scope(request),
        reviewer_id="independent-v4-fixture", approved=True, reason="Exact accepted source and original finite allocation checked.")
    request = request.model_copy(update={"independent_review": record("review.json", review.model_dump(mode="json"))})
    path = authority / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    result = execute_entry_prefix_continuation(path, parent.directory, tmp_path / "seed", settings=settings,
        campaign_root=campaign_root)
    assert result.report["complete"], result.report
    assert "submit_entry_sources" not in runner.calls
    assert runner.calls[0] == ("submit_story_decisions" if next_owner == "story_initial" else "submit_roster_floor")
    cold = load_parent_inputs(tmp_path / child_id, page_id, seed_root=tmp_path / "cold")
    assert cold.authoring_artifacts.schema_version == "guide_authoring_artifacts.v2"
    assert manifest_before == (parent.directory / "run-manifest.json").read_bytes()
    after = json.loads(parent.ledger.path.read_bytes())
    assert all(after["operations"][key] == value for key, value in ledger_before["operations"].items())
