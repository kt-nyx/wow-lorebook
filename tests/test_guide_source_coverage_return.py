"""Exact source-only returns retain native choices and replay from real fake-native receipts."""
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
import story_reconciliation_fixture
from test_codex_research_client import Runner, _client
from test_guide_correction_contracts import correction as correction
from test_guide_entry_requalification_v7 import ZoneReturnRunner
from test_guide_entry_requalification_v7 import zone_parent as zone_parent
from test_guide_source_coverage_reconciliation import fixture, response

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_contracts import (
    GuideCorrectionRequestV8,
    SourceCoverageReturnScope,
)
from pipeline.research.guide_correction_inputs import _completed_phase, _Root, load_parent_inputs
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import (
    apply_entry_source_coverage,
    entry_source_coverage_context,
    selection_map_proof_context,
)
from pipeline.research.guide_owner_inputs import owner_producer_binding, producer_created_at
from pipeline.research.guide_source_coverage_revision import (
    qualify_accepted_source_return,
    qualify_source_coverage_return,
    run_source_coverage_return,
    validate_source_coverage_return_scope,
)
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _prepare


def test_explicit_coverage_slice_preserves_every_untargeted_row_and_legacy_requires_all(tmp_path):
    f = fixture(tmp_path)
    keys = [row.proposal.key for row in f.entries.candidate_inventory.coverage]
    payload = response(f)
    payload.coverage = payload.coverage[:1]
    kwargs = dict(library=f.library, delivered_evidence_ids=f.entries.offered_evidence_ids,
        depiction_key=f.depiction, representation_refs=f.refs)
    with pytest.raises(ValueError, match="every exact required"):
        apply_entry_source_coverage(f.basis, f.entries, payload, **kwargs)
    updated = apply_entry_source_coverage(f.basis, f.entries, payload, coverage_keys=keys[:1], **kwargs)
    assert updated.coverage[0].proposal.status == "source_backed"
    assert updated.coverage[1] == f.entries.candidate_inventory.coverage[1]
    assert updated.candidates == f.entries.candidate_inventory.candidates
    for invalid in ([], ["foreign"], [keys[0], "foreign"]):
        with pytest.raises(ValueError, match="existing required gap"):
            entry_source_coverage_context(f.basis, f.entries, depiction_key=f.depiction,
                representation_refs=f.refs, coverage_keys=invalid)


def test_inventory_model_view_preserves_complete_decisions_and_source_handles(tmp_path):
    from pipeline.research.guide_role_views import decision_view
    from pipeline.research.guide_source_coverage_revision import _project_inventory_view

    f = fixture(tmp_path)
    full = f.entries.candidate_inventory.model_dump(mode="json")
    context = {"prior_candidate_inventory": full, "unchanged_context": ["exact"]}
    before = canonical_bytes(context)
    packet = _project_inventory_view(context)
    assert canonical_bytes(context) == before
    assert packet["prior_candidate_inventory"] == decision_view(full, kind="inventory")
    assert packet["unchanged_context"] == context["unchanged_context"]
    marker = packet["source_coverage_inventory_view"]
    assert marker["full_sha256"] == digest(full)
    assert marker["view_sha256"] == digest(packet["prior_candidate_inventory"])
    for collection in ("candidates", "coverage"):
        originals = full[collection]
        projected = packet["prior_candidate_inventory"][collection]
        assert len(projected) == len(originals)
        for old, new in zip(originals, projected, strict=True):
            assert new == {**{k: v for k,v in old.items() if k != "source_evidence"},
                "source_evidence_ids": [row["evidence_id"] for row in old["source_evidence"]]}


class GapParent(ZoneReturnRunner):
    extra_row = False
    def response(self, prompt):
        result = super().response(prompt)
        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(prompt["conversation"][0]["content"])
        if result["name"] == terminal and packet.get("subject", {}).get("id") == "zone-grove":
            if terminal == "submit_story_decisions" and "retained_story_decisions" not in packet:
                result["arguments"]["source_gaps"] = []
            if terminal in {"submit_guide_research", "submit_reconciled_research"}:
                eid = next(iter(packet_original_records(packet)))
                result["arguments"]["coverage"] = [dict(key="regional-starts", section="story_invitations",
                    required=True, candidate_keys=[], evidence_ids=[eid], status="gap",
                    reason="Exact original starts await a source coverage judgment.")]
                if self.extra_row:
                    result["arguments"]["coverage"].append({**result["arguments"]["coverage"][0],
                        "key": "another-start-survey"})
            if terminal == "submit_entry_sources" and "required_coverage" in packet:
                result["arguments"].update(coverage=deepcopy(packet["required_coverage"]),
                    questions=packet["prior_source_questions"])
        return result


class CoverageRunner(Runner):
    remain_gap = False

    def __call__(self, arguments, **kwargs):
        if "exec" in arguments:
            prompt = json.loads(kwargs["input"])
            packet = json.loads(prompt["conversation"][0]["content"])
            assert packet["qualified_map_proof"]["maps"]
            assert packet["source_coverage_return_authority"]["path"] == "correction/request.json"
            assert prompt["enabled_actions"][-1]["name"] == "submit_entry_sources"
            self.action = {"name": "submit_entry_sources", "arguments": dict(
                coverage_evidence_ids=sorted(packet_original_records(packet)), questions=packet["prior_source_questions"],
                research_notes=[], candidates=[], roster_document_ids=[], coverage=[{**row,
                    "status": "gap" if self.remain_gap else "source_backed",
                    "reason": "A remaining exact limitation." if self.remain_gap else "The delivered original map and start evidence accounts for the selected opening."}
                    for row in packet["required_coverage"]])}
        return super().__call__(arguments, **kwargs)


def native_case(tmp_path, monkeypatch, template, *, remain_gap=False, extra_row=False):
    monkeypatch.setattr(GapParent, "extra_row", extra_row)
    monkeypatch.setattr(story_reconciliation_fixture, "MappedPairRunner", GapParent)
    preview = guide_catalog_fixture.run_guide_preview
    monkeypatch.setattr(guide_catalog_fixture, "run_guide_preview",
        lambda *a, **kw: preview(*a, **{**kw, "quality_contract": "guide_quality.v1"}))
    parent = story_reconciliation_fixture.mapped_pair(tmp_path / "parent", monkeypatch)
    loaded = load_parent_inputs(parent.directory, "zone-grove", seed_root=tmp_path / "import")
    owner = loaded.owner_inputs
    assert owner is not None and owner.selection_proposal is not None and not owner.selection.inventory_complete
    row = owner.entries.candidate_inventory.coverage[0].proposal
    assert row.status == "gap"
    candidates = []
    for ref in owner.producer_bindings:
        value = json.loads((owner.artifact_roots[ref.root_id] / ref.path).read_bytes())
        if any(value.get("key") == row.key for value in value.get("payload", {}).get("coverage", [])):
            phase = _completed_phase(_Root(ref.root_id, owner.artifact_roots[ref.root_id]), ref.path)
            candidates.append((producer_created_at(phase), ref))
    source_ref = max(candidates, key=lambda value: value[0])[1]
    sources = SimpleNamespace()
    scope = SourceCoverageReturnScope(entries=owner.provenance.producers.entries,
        prior_inventory_sha256=digest(owner.entries.candidate_inventory.model_dump(mode="json")),
        source_questions_sha256=digest([q.model_dump(mode="json") for q in owner.entries.source_questions]),
        coverage_revisions={row.key: digest(row.model_dump(mode="json"))}, source_producers={row.key: source_ref},
        selection_proposal=owner.provenance.producers.selection_proposal, selection=owner.provenance.producers.selection,
        selector_question_revisions={q.key: digest(q.model_dump(mode="json")) for q in owner.selection_proposal.questions},
        qualified_map_proof_sha256=digest(selection_map_proof_context(owner.entries, sources=sources)))
    run, runner, authority = domain_run(tmp_path / "child", monkeypatch, template, owner, scope, parent.source,
        remain_gap=remain_gap)
    return SimpleNamespace(parent=parent, loaded=loaded, owner=owner, scope=scope, sources=sources,
        run=run, runner=runner, authority=authority)

def domain_run(child, monkeypatch, template, owner, scope, source, *, remain_gap=False,
        run_id="research-codex-source-coverage-return", ordinal=2):
    runner = CoverageRunner()
    runner.remain_gap = remain_gap
    child.mkdir()
    client, _, _ = _client(child, monkeypatch, runner=runner)
    ledger = CodexCampaignLedger(child / "campaign.json", "coverage-return", max_calls=20, max_tokens=2_000_000)
    client.ledger = ledger
    config = ResearchConfiguration(publication_format="guide-v2", codex_run_max_calls=20, codex_run_max_tokens=2_000_000)
    run = _prepare(source, child / "run", client, ledger, run_id, config, False,
        quality_contract="guide_quality.v1")
    run.sources.library = owner.library
    raw = template.model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v8", correction_ordinal=ordinal, owner="entries", kind="source_coverage_return",
        page_id=owner.basis.metadata.id, depiction_key=owner.entries.candidate_inventory.depiction_key,
        affected_keys=[owner.basis.metadata.id], allowed_mutations=[dict(target_key=owner.basis.metadata.id, field_name="coverage")], work_scope=scope.model_dump(mode="json"),
        work_authorization=template.justification_artifact.model_dump(mode="json"),
        work_review=template.adjudication_artifact.model_dump(mode="json"),
        inputs=[dict(role="entries", artifacts=[scope.entries.model_dump(mode="json")])])
    raw["execution"].update(child_run_id=run.run_id, output_path=str(run.directory))
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    run.manifest["frozen"]["guide_correction_lineage"] = {"request_sha256": digest(request.model_dump(mode="json"))}
    run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
    run.save("correction/request.json", request.model_dump(mode="json"))
    authority = owner_producer_binding(run, "correction/request.json")
    return run, runner, authority



@pytest.mark.parametrize("remain_gap", [False, True])
def test_native_current_and_cold_source_successor_preserves_old_selector(tmp_path, monkeypatch, correction, remain_gap):
    f = native_case(tmp_path, monkeypatch, correction[0], remain_gap=remain_gap)
    before = canonical_bytes(f.owner.entries.candidate_inventory.model_dump(mode="json"))
    selector = canonical_bytes(f.owner.selection_proposal.model_dump(mode="json"))
    result = run_source_coverage_return(f.run, f.owner, f.scope, authority_binding=f.authority,
        child_guides=f.loaded.child_guides)
    try:
        assert len(f.runner.dispatches) == 1
        assert result.ready is not remain_gap
        assert canonical_bytes(f.owner.entries.candidate_inventory.model_dump(mode="json")) == before
        assert canonical_bytes(f.owner.selection_proposal.model_dump(mode="json")) == selector
        assert result.entries.map_resolutions == f.owner.entries.map_resolutions
        assert result.entries.source_questions == f.owner.entries.source_questions
        roots = {**f.owner.artifact_roots, f.authority.root_id: f.run.directory}
        cold = qualify_source_coverage_return(f.owner, f.scope, current_entries=result.entries,
            current_selection=result.selection, receipt=result.receipt, roots=roots, library=f.owner.library,
            sources=f.sources, authority_binding=f.authority, child_guides=f.loaded.child_guides)
        assert cold == result and len(f.runner.dispatches) == 1
        if not remain_gap:
            from pipeline.research import guide_source_coverage_revision as domain

            original_projection = domain._project_inventory_view
            def changed_view(packet):
                projected = original_projection(packet)
                projected["source_coverage_inventory_view"]["full_sha256"] = "0" * 64
                return projected
            with monkeypatch.context() as changed:
                changed.setattr(domain, "_project_inventory_view", changed_view)
                with pytest.raises(ValueError, match="current-owner context"):
                    qualify_source_coverage_return(f.owner, f.scope, current_entries=result.entries,
                        current_selection=result.selection, receipt=result.receipt, roots=roots, library=f.owner.library,
                        sources=f.sources, authority_binding=f.authority, child_guides=f.loaded.child_guides)
        for fault in ("map", "row", "producer", "selector", "facts"):
            scope, current = f.scope.model_copy(deep=True), result.entries
            if fault == "map":
                scope = scope.model_copy(update={"qualified_map_proof_sha256": "0" * 64})
            elif fault == "row":
                scope.coverage_revisions[next(iter(scope.coverage_revisions))] = "0" * 64
            elif fault == "producer":
                scope.source_producers[next(iter(scope.source_producers))] = scope.selection_proposal
            elif fault == "selector":
                scope = scope.model_copy(update={"selection": scope.entries})
            else:
                current = replace(current, source_questions=())
                if not result.entries.source_questions:
                    current = replace(current, gaps=(*current.gaps, "Invented changed source fact"))
            with pytest.raises((ValueError, KeyError)):
                qualify_source_coverage_return(f.owner, scope, current_entries=current,
                    current_selection=result.selection, receipt=result.receipt, roots=roots, library=f.owner.library,
                    sources=f.sources, authority_binding=f.authority, child_guides=f.loaded.child_guides)
        # Current scope checking itself refuses stale/missing map proof before dispatch.
        bad = f.scope.model_copy(update={"qualified_map_proof_sha256": "0" * 64})
        with pytest.raises(ValueError, match="map originals"):
            validate_source_coverage_return_scope(f.owner, bad, sources=f.sources)
        for name in ("row", "producer", "selector"):
            bad = f.scope.model_copy(deep=True)
            if name == "row":
                bad.coverage_revisions[next(iter(bad.coverage_revisions))] = "0" * 64
            elif name == "producer":
                bad.source_producers[next(iter(bad.source_producers))] = bad.selection_proposal
            else:
                bad = bad.model_copy(update={"selection": bad.entries})
            with pytest.raises(ValueError):
                validate_source_coverage_return_scope(f.owner, bad, sources=f.sources)
        assert len(f.runner.dispatches) == 1
    finally:
        f.run.sources.close()


@pytest.mark.parametrize("remain_gap", [False, True])
def test_actual_accepted_source_can_finish_host_work_without_another_call(tmp_path, monkeypatch, correction, remain_gap):
    f = native_case(tmp_path, monkeypatch, correction[0], remain_gap=remain_gap)
    first = run_source_coverage_return(f.run, f.owner, f.scope, authority_binding=f.authority,
        child_guides=f.loaded.child_guides)
    roots = {**f.owner.artifact_roots, f.authority.root_id: f.run.directory}
    phase = __import__("pipeline.research.guide_correction_contracts", fromlist=["GuideArtifactBinding"]).GuideArtifactBinding.model_validate(first.receipt["source_phase"])
    accepted = qualify_accepted_source_return(f.owner, f.authority, phase, roots=roots,
        library=f.owner.library, sources=f.sources)
    # A separate current request authorizes only host completion. The real common
    # service tests separately bind its technical claim/transition; no native
    # output is invented here and no old body/owner acceptance is fabricated.
    run, second_runner, authority = domain_run(tmp_path / "completion", monkeypatch, correction[0],
        f.owner, f.scope, f.parent.source, run_id="research-codex-source-coverage-completion", ordinal=3)
    result = run_source_coverage_return(run, f.owner, f.scope, authority_binding=authority,
        child_guides=f.loaded.child_guides, retained_source=accepted)
    try:
        assert not second_runner.dispatches and len(f.runner.dispatches) == 1
        assert result.ready is not remain_gap
        assert result.entries.candidate_inventory == first.entries.candidate_inventory
        assert result.receipt["authority"] == authority.model_dump(mode="json")
        assert result.receipt["native_authority"] == f.authority.model_dump(mode="json")
        roots[authority.root_id] = run.directory
        cold = qualify_source_coverage_return(f.owner, f.scope, current_entries=result.entries,
            current_selection=result.selection, receipt=result.receipt, roots=roots,
            library=f.owner.library, sources=f.sources, authority_binding=authority,
            child_guides=f.loaded.child_guides, retained_source=accepted)
        assert cold == result and not second_runner.dispatches
        with pytest.raises(ValueError, match="Foreign native authority"):
            qualify_source_coverage_return(f.owner, f.scope, current_entries=result.entries,
                current_selection=result.selection, receipt=result.receipt, roots=roots,
                library=f.owner.library, sources=f.sources, authority_binding=authority,
                child_guides=f.loaded.child_guides)
    finally:
        f.run.sources.close()
        run.sources.close()


def test_second_explicit_row_return_keeps_first_gap_and_appends_exact_receipt(tmp_path, monkeypatch, correction):
    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_owner_inputs import _verified_owner_inputs, owner_state

    f = native_case(tmp_path, monkeypatch, correction[0], remain_gap=True, extra_row=True)
    first = run_source_coverage_return(f.run, f.owner, f.scope, authority_binding=f.authority,
        child_guides=f.loaded.child_guides)
    roots = {**f.owner.artifact_roots, f.authority.root_id: f.run.directory}
    qualify_source_coverage_return(f.owner, f.scope, current_entries=first.entries,
        current_selection=first.selection, receipt=first.receipt, roots=roots,
        library=f.owner.library, sources=f.sources, authority_binding=f.authority, child_guides=f.loaded.child_guides)
    prefix = "editorial/zone-grove/"
    f.run.save(prefix + "guide-entries.json", owner_state(first.entries))
    f.run.save(prefix + "guide-selection.json", first.selection.model_dump(mode="json"))
    entries_ref, selection_ref = (owner_producer_binding(f.run, prefix + name)
        for name in ("guide-entries.json", "guide-selection.json"))
    phase_ref = GuideArtifactBinding.model_validate(first.receipt["source_phase"])
    # Seal only after the actual first native/current/cold derivation above.
    provenance = f.owner.provenance.model_copy(update={
        "entries": first.entries, "selection": first.selection,
        "producers": f.owner.provenance.producers.model_copy(update={"entries": entries_ref, "selection": selection_ref}),
        "native_phases": [*f.owner.provenance.native_phases, phase_ref]})
    owner = _verified_owner_inputs(basis=f.owner.basis, entries=first.entries, library=f.owner.library,
        records=f.owner.source_records, by_owner=f.owner.by_owner,
        producer_bindings=[*f.owner.producer_bindings, phase_ref, entries_ref, selection_ref],
        selection_proposal=f.owner.selection_proposal, selection=first.selection,
        provenance=provenance, artifact_roots=roots)
    other = owner.entries.candidate_inventory.coverage[1].proposal
    scope = f.scope.model_copy(update={"entries": entries_ref, "selection": selection_ref,
        "prior_inventory_sha256": digest(owner.entries.candidate_inventory.model_dump(mode="json")),
        "coverage_revisions": {other.key: digest(other.model_dump(mode="json"))},
        "source_producers": {other.key: next(iter(f.scope.source_producers.values()))}})
    run, runner, authority = domain_run(tmp_path / "second-row", monkeypatch, correction[0], owner, scope,
        f.parent.source, run_id="research-codex-source-second-row", ordinal=3)
    result = run_source_coverage_return(run, owner, scope, authority_binding=authority, child_guides=f.loaded.child_guides)
    try:
        assert len(runner.dispatches) == 1
        assert result.receipt["previous"] == first.receipt
        assert result.entries.candidate_inventory.coverage[0] == first.entries.candidate_inventory.coverage[0]
        assert result.entries.candidate_inventory.coverage[0].proposal.status == "gap"
        assert result.entries.candidate_inventory.coverage[1].proposal.status == "source_backed"
        assert not result.ready
        roots[authority.root_id] = run.directory
        cold = qualify_source_coverage_return(owner, scope, current_entries=result.entries,
            current_selection=result.selection, receipt=result.receipt, roots=roots,
            library=owner.library, sources=f.sources, authority_binding=authority, child_guides=f.loaded.child_guides)
        assert cold == result and len(runner.dispatches) == 1
    finally:
        f.run.sources.close()
        run.sources.close()


class PartialSourceRunner(ZoneReturnRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(prompt["conversation"][0]["content"])
        protocol = packet.get("proposal_protocol", {})
        if terminal == "submit_guide_selection" and protocol and not any(
                row.get("current_selector_question") for row in protocol.get("selection_questions", [])):
            self.calls.append(terminal)
            return {"name": terminal, "arguments": dict(
                decision_context_sha256=protocol["decision_context_sha256"],
                base_revision_sha256=protocol["base_revision_sha256"],
                question_updates=[dict(expected_selection_question_sha256=row["expected_selection_question_sha256"],
                    expected_entry_question_sha256=row["expected_entry_question_sha256"], question=row["current_entry"])
                    for row in protocol["selection_questions"]],
                coverage_updates=protocol["affected_coverage"], reconsideration_requests=[])}
        value = super().response(prompt)
        if terminal == "submit_entry_sources" and "entry_source_coverage_reconciliation" in packet:
            value["arguments"]["coverage"] = [{**row, "reason": "Rechecked source coverage still has this exact unresolved requirement."}
                for row in packet["required_coverage"]]
        if terminal == "submit_guide_selection" and not protocol:
            prior = {row["key"]: row for row in packet.get("retained_selection_questions", [])}
            value["arguments"]["questions"] = [deepcopy(prior.get(row["key"], row))
                if row["key"] == "precise-marker-proof" else row for row in value["arguments"]["questions"]]
        return value


def partial_v3_parent(tmp_path, monkeypatch, correction, zone_parent):
    import time
    from hashlib import sha256

    from test_guide_correction_contracts import save_binding

    from pipeline.ai.config import AISettings
    from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV7
    from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
    parent, loaded = zone_parent
    runner = PartialSourceRunner()
    runner.parent = False
    runner.open_selector = True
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
    child_id = "research-codex-source-partial-first"
    assert child_id not in ledger["runs"]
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

    from accepted_entry_continuation_fixture import prepare_accepted_entry_continuation

    request, path, parent_root, options, preserved = prepare_accepted_entry_continuation(
        request, path, loaded, settings, campaigns, monkeypatch, runner, selected_checkpoint=True)
    result = execute_guide_correction(path, parent_root, tmp_path / "partial-execution-seed",
        settings=settings, campaign_root=campaigns, **options)
    assert not result.complete
    child = __import__("pathlib").Path(request.execution.output_path)
    manifest = json.loads((child / "run-manifest.json").read_bytes())
    assert "guide_owner_input_states" not in manifest
    assert (child / "editorial/zone-grove/guide-selection.json").is_file()
    preserved()
    return child, parent_root, options, runner


def test_exact_partial_v3_intake_qualifies_current_selector_without_inventing_saved_state(
        tmp_path, monkeypatch, correction):
    from hashlib import sha256

    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_correction_inputs import load_accepted_component_inputs
    from pipeline.research.guide_source_coverage_revision import _phase

    class BaseWithSelectorQuestion(ZoneReturnRunner):
        def response(self, prompt):
            packet = json.loads(prompt["conversation"][0]["content"])
            self.open_selector = (packet.get("subject", {}).get("id") or packet.get("envelope", {}).get("page_id")) == "zone-grove"
            return super().response(prompt)

    monkeypatch.setattr(story_reconciliation_fixture, "MappedPairRunner", BaseWithSelectorQuestion)
    preview = guide_catalog_fixture.run_guide_preview
    monkeypatch.setattr(guide_catalog_fixture, "run_guide_preview",
        lambda *a, **kw: preview(*a, **{**kw, "quality_contract": "guide_quality.v1"}))
    parent = story_reconciliation_fixture.mapped_pair(tmp_path / "base", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    prior = load_parent_inputs(parent.directory, "zone-grove", seed_root=tmp_path / "base-import")
    child, old, options, runner = partial_v3_parent(tmp_path, monkeypatch, correction, (parent, prior))
    before = {p:p.read_bytes() for root in (child, old) for p in root.rglob("*") if p.is_file()}
    manifest = json.loads((child / "run-manifest.json").read_bytes())
    old_manifest = json.loads((old / "run-manifest.json").read_bytes())
    state = json.loads((old / old_manifest["guide_owner_input_states"]["zone-grove"]).read_bytes())
    entries = state["entries"]
    row = entries["candidate_inventory"]["coverage"][0]["proposal"]
    roots = {**{k:__import__("pathlib").Path(v) for k,v in state["artifact_roots"].items()},
        **options["lineage_roots"], "owner-"+manifest["frozen"]["run_id"]:child}
    retained = json.loads((child / "correction/retained-entry-owner.json").read_bytes())
    roots[retained["accepted_checkpoint"]["root_id"]] = old
    def binding(name):
        raw = (child / name).read_bytes()
        return GuideArtifactBinding(root_id="owner-"+manifest["frozen"]["run_id"], path=name,
            raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=digest(json.loads(raw)))
    selection_ref = binding("editorial/zone-grove/guide-selection.json")
    selector_ref = binding("editorial/zone-grove/correction-entry-selection.json")
    selector = json.loads((child / selector_ref.path).read_bytes())
    packet = json.loads(selector["history"][0]["content"])
    producers = []
    for value in state["native_phases"]:
        ref = GuideArtifactBinding.model_validate(value)
        if ref.path not in entries["phase_paths"]:
            continue
        phase = _phase(ref, roots, state["native_origins"])
        if any(item.get("key") == row["key"] for item in phase.artifact["payload"].get("coverage", [])):
            producers.append((producer_created_at(phase),ref))
    source_ref = max(producers,key=lambda x:x[0])[1]
    scope = SourceCoverageReturnScope(entries=state["producers"]["entries"],
        prior_inventory_sha256=digest(entries["candidate_inventory"]),
        source_questions_sha256=digest(entries["source_questions"]),
        coverage_revisions={row["key"]:digest(row)}, source_producers={row["key"]:source_ref},
        selection_proposal=selector_ref, selection=selection_ref,
        selector_question_revisions={q["key"]:digest(q) for q in selector["payload"]["questions"]},
        qualified_map_proof_sha256=digest(packet["qualified_map_proof"]))
    calls = list(runner.calls)
    loaded = load_accepted_component_inputs(child, "zone-grove", seed_root=tmp_path / "component-import",
        lineage_roots=roots, work_scope=scope)
    assert loaded.parent_run_id == manifest["frozen"]["run_id"]
    assert loaded.accepted_component_normalization["whole_owner_acceptance_claimed"] is False
    assert loaded.owner_inputs.selection_proposal == loaded.selection_proposal
    assert all(q.status == "resolved" for q in loaded.selection_proposal.questions if q.key=="precise-marker-proof")
    assert not loaded.selection.inventory_complete
    assert loaded.entries.candidate_inventory.coverage[0].proposal.status == "gap"
    sources = SimpleNamespace(
        coordinate_observation=lambda key:loaded.provider_index.coordinate_observation(key,loaded.library),
        quest_start_observation=lambda key:loaded.provider_index.quest_start_observation(key,loaded.library))
    context = validate_source_coverage_return_scope(loaded.owner_inputs, scope, sources=sources)
    assert context["qualified_map_proof"] == packet["qualified_map_proof"]
    assert list(runner.calls)==calls and all(p.read_bytes()==raw for p,raw in before.items())
    assert "guide_owner_input_states" not in json.loads((child/"run-manifest.json").read_bytes())
