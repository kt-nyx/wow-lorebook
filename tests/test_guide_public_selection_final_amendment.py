"""A separately reviewed final pair retains every exhausted native predecessor."""
import json
import time
from hashlib import sha256
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from test_guide_correction_contracts import save_binding
from test_guide_public_selection_resume import coverage_parent as historical_coverage_parent
from test_guide_public_selection_revision_resume import (
    RevisingCoverageRunner,
    authorized,
    revision_request,
)
from test_guide_public_selection_revision_resume import (
    revision_parent as historical_revision_parent,
)
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai import codex_research_client
from pipeline.ai import config as ai_config
from pipeline.ai.config import AISettings
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_corrections import execution_profile
from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
from pipeline.research.guide_selection_resume import (
    SelectionResumeRequestV6,
    _public_revision_boundary,
    _selection_resume_allocation,
    _selection_resume_allocation_root,
    _selection_resume_claim_directory,
    _validate_request,
    execute_selection_resume,
    load_selection_resume,
    parse_selection_resume_request,
)
from pipeline.research.results import read_research_result
from pipeline.research.runtime import canonical_bytes, digest


@pytest.fixture(scope="module", params=["ordinary", "v5"])
def exhausted_parent(tmp_path_factory, request):
    patch = pytest.MonkeyPatch()
    if request.param == "ordinary":
        base = tmp_path_factory.mktemp("ordinary-exhausted-pairs")
        campaigns = base / "campaigns"
        original = guide_catalog_fixture.run_guide_preview
        patch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
            CodexCampaignLedger(campaigns / (campaign_id + ".json"), campaign_id, **kwargs))
        patch.setattr(guide_catalog_fixture, "PairRunner", RevisingCoverageRunner)
        patch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
            original(*args, **{**kwargs, "quality_contract": "guide_quality.v1"}))
        try:
            parent = guide_catalog_fixture.complete_pair(base / "parent", patch)
            parent.ledger.close_run(parent.directory.name, "incomplete")
            assert not parent.report["complete"], parent.report
            return SimpleNamespace(directory=parent.directory, original_parent=parent.directory,
                executable=parent.directory.parent / "codex.exe", campaign_root=campaigns, ledger=parent.ledger)
        finally:
            patch.undo()
    source = historical_coverage_parent.__wrapped__(tmp_path_factory)
    first = historical_revision_parent.__wrapped__(source, tmp_path_factory)
    base = tmp_path_factory.mktemp("exhausted-v5-pair")
    try:
        _, revision, path, settings, _, _ = revision_request(first, base, patch)
        patch.setattr(codex_research_client.subprocess, "run", RevisingCoverageRunner())
        result = execute_selection_resume(path, first.directory, base / "seed", settings=settings,
            campaign_root=first.campaign_root)
        assert not result.complete, result.report
        return SimpleNamespace(directory=base / revision.execution.child_run_id, original_parent=source.directory,
            executable=first.executable, campaign_root=first.campaign_root, ledger=first.ledger)
    finally:
        patch.undo()


def amendment_request(parent, directory, patch):
    loaded = load_selection_resume(parent.directory, "zone-grove", seed_root=directory / "seed",
        next_owner="public_selection", review_revision=True, final_amendment=True)
    proposal, assessment, _ = _public_revision_boundary(loaded, final_amendment=True)
    origin = _selection_resume_allocation_root(loaded, final_amendment=True)
    runner = StoryPrefixQualityRunner()
    expected = sha256(parent.executable.read_bytes()).hexdigest()
    patch.setattr(ai_config, "QUALIFIED_CLI_SHA256", expected)
    patch.setattr(codex_research_client, "QUALIFIED_CLI_SHA256", expected)
    patch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=parent.executable)
    config = json.loads((origin.parent_root / "run-manifest.json").read_bytes())["frozen"]["configuration"]
    campaign = json.loads(parent.ledger.path.read_bytes())
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=parent.executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model), max_input_tokens=config["max_input_tokens"],
        max_output_tokens=config["max_output_tokens"])
    child_id = "research-codex-final-public-amendment"
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(directory / child_id),
        campaign_id=campaign["campaign_id"], campaign_max_calls=campaign["max_calls"], campaign_max_tokens=campaign["max_tokens"],
        configuration=config, profile=execution_profile(client),
        absolute_deadline_unix=json.loads((parent.directory / "runtime-state.json").read_bytes())["deadline"])
    authority = directory / "authorization"
    owner = save_binding(authority, "owner.json", {"schema_version": "owner_cycle_design_authorization.v1",
        "scope": "current editorial/completeness/recovery cycle only", "publication_approval": False,
        "retained_restrictions": ["preserve evidence and accounting"], "next_owner": "public_selection",
        "semantic_revision_pairs": 1, "final_revision_amendment": True}).model_copy(update={"root_id": "authorization"})
    request = SelectionResumeRequestV6(parent_manifest=loaded.parent_manifest, page_id=loaded.page_id,
        owner_snapshot_sha256=loaded.owner_inputs.snapshot_sha256,
        source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode="json")), owner_approval=owner,
        independent_review=owner, execution=execution, next_owner="public_selection", final_revision_amendment=True,
        accepted_selection=loaded.owner_inputs.provenance.producers.selection,
        prior_public_proposal=proposal, prior_public_assessment=assessment, allocation_manifest=origin.parent_manifest)
    allocation = _selection_resume_allocation(request, loaded, parent.ledger.path)
    request = request.model_copy(update={"execution": execution.model_copy(update={"configuration": {
        **config, **allocation["remaining"]}})})
    path = authority / "request.json"
    request = authorized(path, request)
    return loaded, request, path, settings, runner, allocation


def assert_final_pair(parent, tmp_path, monkeypatch):
    loaded, request, path, settings, runner, allocation = amendment_request(parent, tmp_path, monkeypatch)
    before = json.loads(parent.ledger.path.read_bytes())
    manifest = (parent.directory / "run-manifest.json").read_bytes()
    result = execute_selection_resume(path, parent.directory, tmp_path / "seed", settings=settings,
        campaign_root=parent.campaign_root)
    assert result.complete, result.report
    assert runner.calls[:2] == ["submit_public_selection", "submit_public_selection_check"]
    assert runner.calls.count("submit_public_selection") == runner.calls.count("submit_public_selection_check") == 1
    assert not {"submit_entry_sources", "submit_guide_selection", "submit_story_decisions"} & set(runner.calls)
    output = tmp_path / request.execution.child_run_id
    assert read_research_result(output).complete
    cold = load_parent_inputs(output, "zone-grove", seed_root=tmp_path / "cold")
    assert cold.entries == loaded.entries and cold.selection == loaded.selection
    state = json.loads((output / "runtime-state.json").read_bytes())
    assert state["deadline"] == request.execution.absolute_deadline_unix
    assert state["limits"] == allocation["remaining_role_limits"]
    assert (parent.directory / "run-manifest.json").read_bytes() == manifest
    after = json.loads(parent.ledger.path.read_bytes())
    assert all(after["operations"][k] == v for k, v in before["operations"].items())
    origin = _selection_resume_allocation_root(loaded, request.allocation_manifest, final_amendment=True)
    totals = entry_prefix_allocation(origin, parent.ledger.path, child_run_id="future-child")
    assert totals["used_calls"] == sum(CodexCampaignLedger._totals(after, k)[0] for k in totals["linked_roots"])
    assert request.execution.child_run_id in totals["linked_roots"]
    # Even a different predecessor cannot buy another final pair for this page.
    slot = _selection_resume_claim_directory(request, loaded, parent.ledger.path)
    assert slot.name == "public-final-amendment"
    sibling = request.model_copy(update={"execution": request.execution.model_copy(update={
        "child_run_id": "another-final-amendment", "output_path": str(tmp_path / "another-final-amendment")})})
    sibling = authorized(path.parent / "sibling.json", sibling)
    calls = len(runner.calls)
    with pytest.raises(ValueError, match="already claimed"):
        _validate_request(sibling, loaded, {**loaded.artifact_roots, "authorization": path.parent},
            parent.ledger.path, now=time.time())
    assert len(runner.calls) == calls


def test_final_pair_keeps_exhausted_history_pool_deadline_and_cold_receipts(exhausted_parent, tmp_path, monkeypatch):
    assert_final_pair(exhausted_parent, tmp_path, monkeypatch)


def test_entry_prefix_parent_keeps_original_family_accounting_and_final_slot(tmp_path, monkeypatch):
    from test_guide_initial_story_prefix_v4 import initial_story_parent

    from pipeline.research.guide_entry_prefix import load_entry_prefix
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixContinuationReview,
        InitialStoryEntryPrefixRequest,
        entry_prefix_request_scope,
        execute_entry_prefix_continuation,
    )

    base = tmp_path / "prefix-family"
    base.mkdir()
    parent = initial_story_parent.__wrapped__(base, monkeypatch)
    prefix = load_entry_prefix(parent.directory, "zone-grove", seed_root=base / "seed", accepted_boundary="story_initial")
    child_id = "research-codex-prefix-exhausted-pairs"
    allocation = entry_prefix_allocation(prefix, parent.ledger.path, child_run_id=child_id)
    config = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"]
    config.update(allocation["remaining"])
    runner = RevisingCoverageRunner()
    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model), max_input_tokens=config["max_input_tokens"],
        max_output_tokens=config["max_output_tokens"])
    campaign = json.loads(parent.ledger.path.read_bytes())
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(base / child_id),
        campaign_id=campaign["campaign_id"], campaign_max_calls=campaign["max_calls"], campaign_max_tokens=campaign["max_tokens"],
        configuration=config, profile=execution_profile(client), absolute_deadline_unix=time.time() + 1200)
    authority = base / "authority"
    owner = save_binding(authority, "owner.json", {"publication_approval": False, "next_owner": "story_initial",
        "authorized_plan": "docs/guide-quality-implementation-plan.md", "owner_instruction": "Resume exact source owner.",
        "scope": "verified accepted entry checkpoint; unfinished owner and full downstream checks; original shared accounting retained"}
        ).model_copy(update={"root_id": "authorization"})
    request = InitialStoryEntryPrefixRequest(parent_manifest=prefix.parent_manifest, page_id="zone-grove",
        prefix_sha256=prefix.snapshot_sha256, next_owner="story_initial", accepted_source_prefix=prefix.accepted_source_prefix,
        owner_approval=owner, independent_review=owner, execution=execution)
    review = EntryPrefixContinuationReview(request_scope_sha256=entry_prefix_request_scope(request),
        reviewer_id="independent-prefix-fixture", approved=True, reason="Verify exact existing native prefix and pool.")
    request = request.model_copy(update={"independent_review": save_binding(authority, "review.json",
        review.model_dump(mode="json")).model_copy(update={"root_id": "authorization"})})
    path = authority / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    result = execute_entry_prefix_continuation(path, parent.directory, base / "seed", settings=settings,
        campaign_root=base / "campaigns")
    assert not result.complete, result.report
    exhausted = SimpleNamespace(directory=base / child_id, original_parent=parent.directory,
        executable=executable, campaign_root=base / "campaigns", ledger=parent.ledger)
    assert_final_pair(exhausted, tmp_path / "amended-prefix", monkeypatch)


@pytest.mark.parametrize("fault", ["proposal", "deadline", "pairs", "v5_disguise", "owner_amendment"])
def test_final_amendment_scope_changes_refuse_without_dispatch(exhausted_parent, tmp_path, monkeypatch, fault):
    loaded, request, path, _, runner, _ = amendment_request(exhausted_parent, tmp_path, monkeypatch)
    value = request.model_dump(mode="json")
    if fault == "proposal":
        value["prior_public_proposal"]["raw_sha256"] = "0" * 64
    elif fault == "deadline":
        value["execution"]["absolute_deadline_unix"] += 1
    elif fault == "pairs":
        value["semantic_revision_pairs"] = 2
    elif fault == "v5_disguise":
        value["schema_version"] = "guide_selection_resume_request.v5"
    else:
        owner = save_binding(path.parent, "not-amended.json", {"schema_version": "owner_cycle_design_authorization.v1",
            "scope": "current editorial/completeness/recovery cycle only", "publication_approval": False,
            "retained_restrictions": ["preserve evidence and accounting"], "next_owner": "public_selection",
            "semantic_revision_pairs": 1}).model_copy(update={"root_id": "authorization"})
        value["owner_approval"] = owner.model_dump(mode="json")
    before = exhausted_parent.ledger.path.read_bytes()
    with pytest.raises(ValueError):
        changed = authorized(path, parse_selection_resume_request(value))
        _validate_request(changed, loaded, {**loaded.artifact_roots, "authorization": path.parent},
            exhausted_parent.ledger.path, now=time.time())
    assert not runner.calls and exhausted_parent.ledger.path.read_bytes() == before
