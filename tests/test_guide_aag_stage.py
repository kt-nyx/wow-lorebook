"""Full/isolated routing is checked at the final model request boundary.

These use the normal durable phase runner and a scripted Codex transport. They
prove host parity, not real native execution or editorial quality.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_aag_evaluation import source_payload, style_payload
from test_guide_aag_descriptive import AagRunner
from test_guide_caption import make_run
from test_guide_descriptive import basis_inputs

from pipeline.research.guide_aag_commands import run_aag_section
from pipeline.research.guide_aag_contracts import (
    AagObservationAssessmentV2,
    AagObservationProposalV2,
)
from pipeline.research.guide_aag_inputs import (
    AagPinnedInputs,
    LoadedAagSeed,
    restore_seed_session,
    source_snapshot,
)
from pipeline.research.guide_aag_research import research_aag_package
from pipeline.research.guide_aag_stage import LEGACY_AAG_STAGE_PROFILE as AAG_STAGE_PROFILE
from pipeline.research.guide_aag_stage import run_at_a_glance
from pipeline.research.guide_caption import CaptionResult
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_workflow import run_source_ready_at_a_glance


class Provider:
    def __init__(self, *, followup=False, invalid_caption=False):
        self.requests, self.run, self.followup, self.read_requested = [], None, followup, False
        self.invalid_caption = invalid_caption

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        names = {tool["name"] for tool in body["tools"]}
        terminals = {"submit_aag_descriptive_notes": AagObservationProposalV2,
            "submit_aag_descriptive_check": AagObservationAssessmentV2, "submit_guide_caption": CaptionResult}
        if "submit_aag_descriptive_notes" in names and self.followup and not self.read_requested:
            self.read_requested = True
            record = next(row for row in packet_original_records(packet).values() if "green woodland" in row["text"])
            terminal, value = "read_source", {"document_id": record["document_id"], "selection": "block:0", "start": 0, "max_chars": 1000}
        elif names.intersection(terminals):
            terminal = next(name for name in terminals if name in names)
            fake = AagRunner(self.run.library)
            value = fake.phase("zone-grove", "fake", "fake", terminals[terminal], "", packet,
                source_tools=False, semantic_validator=lambda result, ids: None).payload.model_dump(mode="json")
            if terminal == "submit_guide_caption" and self.invalid_caption:
                self.invalid_caption = False
                value["evidence_ids"] = ["unread-evidence"]
        elif "submit_aag_source_review" in names:
            terminal = "submit_aag_source_review"
            eid, quote = next(iter(packet["writer_excerpt_texts"].items()))
            value = source_payload(packet["public_caption"]["text"], eid=eid, quote=quote)
            value["context_sha256"] = packet["context_sha256"]
        elif "submit_aag_style_review" in names:
            terminal, value = "submit_aag_style_review", style_payload(packet["caption"]["text"])
        else:
            raise AssertionError(names)
        return httpx.Response(200, json={"id": f"aag-request-{len(self.requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal, "arguments": json.dumps(value),
                "call_id": f"aag-call-{len(self.requests)}"}], "usage": {"input_tokens": 1000, "output_tokens": 200}})


def seed_for(run):
    basis, originals = basis_inputs(run.library)
    content = {"accepted_originals": originals, "sources": source_snapshot(run),
        "source_manifest": json.loads((run.directory / "source_manifest.json").read_bytes()),
        "configuration": run.manifest["frozen"]["configuration"], "client": run.manifest["frozen"]["client"],
        "remaining_role_limits": dict(run.state.data["limits"])}
    value = {"schema_version": "aag_source_seed.v1", "content": content}
    root = SimpleNamespace(identity_path=run.directory)
    return LoadedAagSeed(run.directory / "synthetic-seed.json", value, basis, run.library, root)


@pytest.mark.parametrize("invalid_caption", [False, True])
def test_full_hook_and_isolated_adapter_have_exact_final_requests_including_followup(tmp_path, monkeypatch, invalid_caption):
    providers, runs = [], []
    for name in ("full", "isolated"):
        folder = tmp_path / name
        folder.mkdir()
        provider = Provider(followup=True, invalid_caption=invalid_caption)
        run = make_run(folder, provider)
        provider.run = run
        run.manifest["frozen"]["aag_stage_profile"] = AAG_STAGE_PROFILE
        providers.append(provider)
        runs.append(run)
    try:
        seed = seed_for(runs[0])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.export_aag_seed", lambda run, basis: seed)
        full = run_source_ready_at_a_glance(runs[0], seed.basis)
        monkeypatch.setattr("pipeline.research.stage._prepare", lambda *args, **kwargs: runs[1])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.prepare_seed_source", lambda seed, path: path)
        isolated = run_aag_section(seed, runs[1].directory, client=runs[1].client,
            ledger=runs[1].ledger, run_id=runs[1].run_id, config=runs[1].config)
        assert full.review.passed and isolated["complete"]
        assert providers[0].requests == providers[1].requests
        assert len(providers[0].requests) == 6 + int(invalid_caption)
        assert all(not any(t["name"] in {"submit_guide_plan", "submit_guide_body", "submit_reader_review"}
            for t in request["tools"]) for request in providers[1].requests)
        assert not isolated["whole_guide_approval"]
    finally:
        for run in runs:
            run.sources.close()


def test_snapshot_restores_discovery_order_and_does_not_alias_future_changes(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    run = make_run(folder, Provider())
    try:
        run.sources._discovered_documents = {"z-last-sort": {"document_id": "z", "name": "Z"},
            "a-first-sort": {"document_id": "a", "name": "A"}}
        seed = seed_for(run)
        original = list(run.sources._discovered_documents.items())
        run.sources._discovered_documents["z-last-sort"]["name"] = "MUTATED"
        snap = json.loads(json.dumps(seed.value["content"]["sources"], sort_keys=True))
        restore_seed_session(run, seed, snapshot=snap)
        assert list(run.sources._discovered_documents) == [key for key, _ in original]
        assert run.sources._discovered_documents["z-last-sort"]["name"] == "Z"
    finally:
        run.sources.close()


def test_reconsider_source_gap_has_same_explicit_feedback_and_final_requests_in_both_flows(tmp_path, monkeypatch):
    providers, runs = [], []
    for name in ("full", "isolated"):
        folder = tmp_path / name
        folder.mkdir()
        provider = Provider(followup=True)
        run = make_run(folder, provider)
        provider.run = run
        run.manifest["frozen"]["aag_stage_profile"] = AAG_STAGE_PROFILE
        providers.append(provider)
        runs.append(run)
    try:
        seed = seed_for(runs[0])
        prior = research_aag_package(AagRunner(runs[0].library, reject=True), seed.basis,
            accepted_originals=seed.accepted_originals, seed_sha256=seed.seed_sha256, max_turns=1)
        assert not prior.ready and prior.writer_gaps
        setattr(seed.library, "_aag_package_snapshot", source_snapshot(runs[0]))
        # Native import authentication has its separate archive tests. This
        # controlled failed-research fixture tests routing and actual requests.
        monkeypatch.setattr("pipeline.research.guide_aag_research.authenticate_aag_package", lambda *args, **kwargs: None)
        feedback = ["Reconsider whether the notes give one overall picture rather than a tour of individual landmarks."]
        full = run_source_ready_at_a_glance(runs[0], seed.basis,
            checked_package=AagPinnedInputs(seed, prior, None), reconsider_research=True, research_feedback=feedback)
        monkeypatch.setattr("pipeline.research.stage._prepare", lambda *args, **kwargs: runs[1])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.prepare_seed_source", lambda seed, path: path)
        isolated = run_aag_section(seed, runs[1].directory, client=runs[1].client,
            ledger=runs[1].ledger, run_id=runs[1].run_id, config=runs[1].config,
            checked_package=prior, reconsider_research=True, research_feedback=feedback)
        assert full.review.passed and isolated["complete"]
        assert providers[0].requests == providers[1].requests
        assert len(providers[0].requests) == 6
        packet = json.loads(providers[0].requests[0]["input"][0]["content"])
        assert packet["descriptive_reconsideration"]["feedback"] == feedback
        assert packet["descriptive_reconsideration"]["previous_package_sha256"] == prior.package_sha256
        assert full.report["input_mode"] == isolated["input_mode"] == "saved_research_reconsideration"
        assert full.report["research_reconsideration_attempts"] == 1
        assert all("guide-aag-research-reconsider-1" in origin.artifact_path for origin in full.package.origins)
    finally:
        for run in runs:
            run.sources.close()


def test_shared_stage_rejects_changed_source_ready_constraints(tmp_path):
    run = make_run(tmp_path, Provider())
    try:
        seed = seed_for(run)
        boundary = seed.basis.boundary.model_copy(deep=True)
        boundary.constraints[0].text = "A different protected local identity."
        with pytest.raises(ValueError, match="frozen source-ready seed"):
            run_at_a_glance(run, replace(seed.basis, boundary=boundary), seed=seed)
    finally:
        run.sources.close()


def test_normal_orchestration_reaches_aag_before_any_entry_work(tmp_path, monkeypatch):
    from pipeline.research.guide_maps import MapCatalog
    from pipeline.research.guide_workflow import run_guide_preview
    run = make_run(tmp_path, Provider())
    basis, _ = basis_inputs(run.library)
    calls = []
    monkeypatch.setattr("pipeline.research.stage._prepare", lambda *args, **kwargs: run)
    monkeypatch.setattr("pipeline.research.stage._fit_initial_primer", lambda run, page, packet: packet)
    monkeypatch.setattr("pipeline.research.guide_research.research_guide_basis", lambda *args, **kwargs: basis)
    monkeypatch.setattr(MapCatalog, "load", lambda *args: None)
    def prepared_section(run, basis, **kwargs):
        calls.append("aag")
        return SimpleNamespace(report={"section": "at-a-glance", "status": "section-pass", "whole_guide_approval": False})

    monkeypatch.setattr("pipeline.research.guide_workflow.run_source_ready_at_a_glance", prepared_section)

    def stop_entries(*args, **kwargs):
        calls.append("entries")
        raise ValueError("Deliberate unrelated public-entry stop")

    monkeypatch.setattr("pipeline.research.guide_entries.research_guide_entries", stop_entries)
    result = run_guide_preview(Path("synthetic-source"), run.directory, client=run.client,
        ledger=run.ledger, run_id=run.run_id, config=run.config)
    assert calls == ["aag", "entries"]
    assert not result["complete"]
    section = result["pages"]["zone-grove"]["partial_sections"]["at-a-glance"]
    assert section["status"] == "section-pass" and not section["whole_guide_approval"]


def test_legacy_profile_keeps_old_path_without_export(tmp_path, monkeypatch):
    run = make_run(tmp_path, Provider())
    try:
        seed = seed_for(run)
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.export_aag_seed",
            lambda *args: pytest.fail("Legacy profile exported a new source seed"))
        assert run_source_ready_at_a_glance(run, seed.basis) is None
    finally:
        run.sources.close()
