"""Owned replacements exercise real durable phases, not another workflow engine."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from test_aag_evaluation import source_payload, style_payload
from test_guide_aag_editorial_text import editorial_inputs
from test_guide_aag_stage import seed_for
from test_guide_caption import make_run

from pipeline.research.guide_aag_stage import (
    AAG_STAGE_PROFILE,
    _correction_request,
    run_at_a_glance,
)
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.runtime import atomic_json, digest


def editorial_run(tmp_path, provider):
    run = make_run(tmp_path, provider)
    run.manifest["frozen"]["aag_stage_profile"] = AAG_STAGE_PROFILE
    run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
    atomic_json(run.directory / "run-manifest.json", run.manifest)
    return run


class EditorialProvider:
    def __init__(self, defect=None, *, persistent=False):
        self.defect, self.persistent = defect, persistent
        self.requests, self.counts = [], {}

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        terminal = next(t["name"] for t in body["tools"] if t["name"].startswith("submit_"))
        self.counts[terminal] = ordinal = self.counts.get(terminal, 0) + 1
        first = ordinal == 1 or self.persistent
        if terminal == "submit_aag_descriptive_notes":
            eid, row = next((k, r) for k, r in packet_original_records(packet).items() if "green woodland" in r["text"])
            gap = self.defect == "research" and first
            value = {"notes": [] if gap else [{"key": "woodland", "kind": "description",
                "text": "Tended ancient woodland.", "spatial_scope": "The woodland.",
                "evidence_spans": [{"evidence_id": eid, "start": 0, "end": len(row["text"]), "text": row["text"]}],
                "visual_observation_ids": []}], "selected_note_keys": [] if gap else ["woodland"],
                "orientation": None, "visual_observations": [], "writer_gaps": [{"key": "missing",
                    "field_path": "/at_a_glance/text", "material": True, "evidence_ids": [eid],
                    "explanation": "Selected passage applicability is unresolved."}] if gap else []}
            if self.defect == "selection-loss" and first:
                extra = deepcopy(value["notes"][0])
                extra.update(key="local-addition", text="A proposed local description with unresolved wider scope.")
                value["notes"].append(extra)
                value["selected_note_keys"].append(extra["key"])
        elif terminal == "submit_aag_descriptive_check":
            value = {"proposal_sha256": packet["proposal_sha256"], "frame_sha256": packet["frame_sha256"],
                "decisions": [{"note_key": n["key"], "decision": "approve", "reason": "Checked applicable meaning.",
                    "evidence_ids": [n["evidence_spans"][0]["evidence_id"]], "visual_observation_ids": []}
                    for n in packet["proposal"]["notes"]], "orientation_decision": None, "writer_gaps": []}
            if self.defect == "selection-loss" and first:
                for decision in value["decisions"]:
                    if decision["note_key"] == "local-addition":
                        decision.update(decision="reject",
                            reason="This attached local passage does not justify its proposed wider scope.")
        elif terminal == "submit_guide_caption":
            gap = self.defect == "null" and first
            value = {"page_id": packet["page_id"], "assignment_sha256": packet["assignment_sha256"],
                "text": None if gap else ("Ancient trees shelter a green woodland tended by keepers." if first else
                    "Keepers tend the ancient trees sheltering this green woodland."),
                "evidence_ids": [] if gap else list(packet_original_records(packet)), "lore_links": [],
                "writer_gaps": [{"key": "missing", "field_path": "/at_a_glance/text", "material": True,
                    "evidence_ids": [], "explanation": "The material lacks necessary descriptive applicability."}] if gap else [],
                "private_rationale": "Private fixture rationale."}
        elif terminal == "submit_aag_source_review":
            eid, quote = next(iter(packet["writer_excerpt_texts"].items()))
            value = source_payload(packet["public_caption"]["text"], eid=eid, quote=quote)
            value.update(schema_version="aag_source_assessment.v2", context_sha256=packet["context_sha256"],
                profile_sha256=packet["profile_sha256"])
            for gate in value["gates"]:
                gate["correction_owner"] = None
            if self.defect == "source-writer" and first:
                value["gates"][1].update(state="fail", correction="Remove the writer's region-wide overstatement.",
                    correction_owner="writing")
        elif terminal == "submit_aag_style_review":
            value = style_payload(packet["caption"]["text"], score=3
                if self.defect in {"writing", "selection-loss"} and first else 4)
            value["profile_sha256"] = packet["profile_sha256"]
        else:
            raise AssertionError(terminal)
        from pipeline.evaluation.aag import AagSourceAssessmentV2, AagStyleAssessment
        from pipeline.research.guide_aag_contracts import (
            AagObservationAssessmentV3,
            AagObservationProposalV3,
        )
        from pipeline.research.guide_caption import CaptionResult

        model = {"submit_aag_descriptive_notes": AagObservationProposalV3,
            "submit_aag_descriptive_check": AagObservationAssessmentV3, "submit_guide_caption": CaptionResult,
            "submit_aag_source_review": AagSourceAssessmentV2, "submit_aag_style_review": AagStyleAssessment}[terminal]
        value = model.model_validate(value).model_dump(mode="json")
        return httpx.Response(200, json={"id": f"editorial-{len(self.requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal, "arguments": json.dumps(value),
                "call_id": f"editorial-call-{len(self.requests)}"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})


@pytest.mark.parametrize("defect,owner,research,writers", [
    (None, None, 1, 1), ("writing", "writing", 1, 2), ("source-writer", "writing", 1, 2),
    ("research", "research", 2, 1), ("null", "research", 2, 2),
])
def test_shared_owned_correction_handles_early_and_review_defects(tmp_path, defect, owner, research, writers):
    provider = EditorialProvider(defect)
    run = editorial_run(tmp_path, provider)
    assert run.manifest["frozen"]["aag_stage_profile"] == AAG_STAGE_PROFILE
    try:
        result = run_at_a_glance(run, seed_for(run).basis, seed=seed_for(run))
        assert result.review.passed
        assert provider.counts["submit_aag_descriptive_notes"] == research
        assert provider.counts["submit_guide_caption"] == writers
        assert len(result.report["attempts"]) == (2 if owner else 1)
        if owner:
            first, second = result.report["attempts"]
            assert second["owner"] == owner
            assert first["research_package"] != second["research_package"]
            assert (run.directory / first["research_package"]).is_file()
            assert (run.directory / second["research_package"]).is_file()
            assert result.report["correction_used"]
            if owner == "writing":
                assert first["package_sha256"] == second["package_sha256"]
                assert first["review_sha256"] != second["review_sha256"]
        assert result.report["whole_guide_approval"] is False
    finally:
        run.sources.close()


def test_replacement_failure_stops_with_safe_preview_and_both_judgments(tmp_path):
    provider = EditorialProvider("writing", persistent=True)
    run = editorial_run(tmp_path, provider)
    try:
        result = run_at_a_glance(run, seed_for(run).basis, seed=seed_for(run))
        assert len(result.report["attempts"]) == 2
        assert provider.counts["submit_guide_caption"] == 2
        assert result.report["status"] == "quality-revise"
        assert result.ready and result.report["preview_available"]
        assert not result.report["complete"] and result.report["unresolved_correction"]
        assert len(list((run.directory / "editorial/zone-grove").glob("aag-attempt-*-checked-package.json"))) == 2
    finally:
        run.sources.close()


def test_authenticated_import_lineage_prevents_another_repair(tmp_path, monkeypatch):
    provider = EditorialProvider("writing", persistent=True)
    run = editorial_run(tmp_path, provider)
    try:
        seed = seed_for(run)
        monkeypatch.setattr("pipeline.research.guide_aag_research.research_package_correction_used", lambda *a, **kw: True)
        from pipeline.research.guide_aag_research import research_aag_package

        package = research_aag_package(run, seed.basis, accepted_originals=seed.accepted_originals,
            seed_sha256=seed.seed_sha256, max_turns=1, semantic_version=3)
        # Authentication itself is covered by native import tests. This explicit
        # controlled fixture tests the consuming stage's nonreset behavior.
        run.aag_import_correction_owner = None  # Older transport has no bound lineage record.
        result = run_at_a_glance(run, seed.basis, seed=seed, checked_package=package)
        assert len(result.report["attempts"]) == 1 and result.report["correction_used"]
        assert provider.counts["submit_guide_caption"] == 1
        from pipeline.research.guide_aag_inputs import _import_correction_lineage
        from pipeline.research.guide_correction_inputs import _Root

        transport = json.loads((run.directory / result.report["checked_package"]).read_bytes())
        root = _Root(run.run_id, run.directory)
        assert _import_correction_lineage(transport, root, package=result.package, brief=result.brief) == (True, "research")
        transport["correction_lineage"]["attempt_record_sha256"] = "b" * 64
        with pytest.raises(ValueError, match="manifested component"):
            _import_correction_lineage(transport, root, package=result.package, brief=result.brief)
        with pytest.raises(ValueError, match="already consumed"):
            run_at_a_glance(run, seed.basis, seed=seed, checked_package=package,
                reconsider_research=True, research_feedback=["A concrete evidence defect."])
    finally:
        run.sources.close()


@pytest.mark.parametrize("defect", ["writing", "research"])
def test_full_and_isolated_requests_match_through_owned_replacement(tmp_path, monkeypatch, defect):
    from pipeline.research.guide_aag_commands import run_aag_section
    from pipeline.research.guide_workflow import run_source_ready_at_a_glance

    runs, providers = [], []
    for name in ("full", "isolated"):
        folder = tmp_path / name
        folder.mkdir()
        provider = EditorialProvider(defect)
        runs.append(editorial_run(folder, provider))
        providers.append(provider)
    try:
        seed = seed_for(runs[0])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.export_aag_seed", lambda run, basis: seed)
        full = run_source_ready_at_a_glance(runs[0], seed.basis)
        monkeypatch.setattr("pipeline.research.stage._prepare", lambda *a, **kw: runs[1])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.prepare_seed_source", lambda seed, path: path)
        isolated = run_aag_section(seed, runs[1].directory, client=runs[1].client, ledger=runs[1].ledger,
            run_id=runs[1].run_id, config=runs[1].config)
        assert full.review.passed and isolated["complete"]
        assert providers[0].requests == providers[1].requests
        assert len(full.report["attempts"]) == len(isolated["attempts"]) == 2
    finally:
        for run in runs:
            run.sources.close()


def test_explicit_empty_image_input_withdraws_prior_assets_during_research_return(tmp_path, monkeypatch):
    from pipeline.research import guide_aag_research as research

    provider = EditorialProvider()
    run = editorial_run(tmp_path, provider)
    try:
        seed = seed_for(run)
        clean = research.research_aag_package(run, seed.basis, accepted_originals=seed.accepted_originals,
            seed_sha256=seed.seed_sha256, max_turns=1, semantic_version=3)
        prior = clean.model_copy(update={"image_assets": ["prior-asset"], "image_applicabilities": ["prior-applicability"]})
        # Typed/native proof is covered by image/import tests. This controlled
        # return isolates the host's explicit-empty versus absent-input decision.
        monkeypatch.setattr(research, "research_package_correction_used", lambda *a, **kw: False)
        captured = []

        def returned(*args, **kwargs):
            captured.append(kwargs)
            return clean

        monkeypatch.setattr(research, "research_aag_package", returned)
        run.aag_image_assets, run.aag_image_applicabilities = [], []
        result = run_at_a_glance(run, seed.basis, seed=seed, checked_package=prior,
            reconsider_research=True, research_feedback=["Withdraw inapplicable image material."])
        assert result.review.passed
        assert captured[0]["image_assets"] == [] and captured[0]["image_applicabilities"] == []
    finally:
        run.sources.close()


def test_explicit_return_of_new_initial_package_uses_a_distinct_research_phase(tmp_path, monkeypatch):
    from pipeline.research import guide_aag_research as research

    run = editorial_run(tmp_path, EditorialProvider())
    try:
        seed = seed_for(run)
        prior = research.research_aag_package(run, seed.basis, accepted_originals=seed.accepted_originals,
            seed_sha256=seed.seed_sha256, max_turns=1, semantic_version=3,
            phase_prefix="guide-aag-attempt-0-research")
        old_phase = run.directory / prior.origins[0].artifact_path
        old_bytes = old_phase.read_bytes()
        # Source import authentication has its own cold-native tests. Isolate
        # this new-attempt naming boundary with real source/check phases.
        monkeypatch.setattr(research, "research_package_correction_used", lambda *a, **kw: False)
        result = run_at_a_glance(run, seed.basis, seed=seed, checked_package=prior,
            reconsider_research=True, research_feedback=["Revisit the exact selected descriptive basis."])
        assert result.review.passed
        assert result.report["correction_used"]
        assert "guide-aag-reconsider-0-research" in result.package.origins[0].artifact_path
        assert old_phase.read_bytes() == old_bytes
    finally:
        run.sources.close()


@pytest.mark.parametrize("defect,attempts", [("writing", 1), ("selection-loss", 1), ("source-writer", 2)])
def test_advisory_style_suppresses_only_style_repair_and_reports_mode(tmp_path, defect, attempts):
    provider = EditorialProvider(defect)
    run = editorial_run(tmp_path, provider)
    run.aag_style_review_advisory = True
    try:
        result = run_at_a_glance(run, seed_for(run).basis, seed=seed_for(run))
        assert len(result.report["attempts"]) == attempts
        assert result.report["style_review_advisory"]
        settings = json.loads((run.directory / "editorial/zone-grove/aag-resolved-settings.json").read_bytes())
        assert settings["style_review_advisory"]
        if defect in {"writing", "selection-loss"}:
            assert result.report["status"] == "quality-revise" and result.report["preview_available"]
    finally:
        run.sources.close()


@pytest.mark.parametrize("excluded,impression,flow,source_owner,expected", [
    (True, 3, 4, None, "research"), (False, 3, 4, None, "writing"),
    (True, 4, 3, None, "writing"), (True, 4, 4, None, None),
    (True, 3, 4, "writing", "writing"), (True, 3, 4, "research", "research"),
])
def test_selection_loss_routing_keeps_flow_and_source_owner_controls(excluded, impression, flow, source_owner, expected):
    _, package, _ = editorial_inputs(selected=["banner", "bell", "woodland"] if excluded else ["woodland"],
        rejected=["banner", "bell"] if excluded else [])
    source_safe = source_owner is None
    review = SimpleNamespace(passed=source_safe and impression >= 4 and flow >= 4,
        source_safe=source_safe, source_review=SimpleNamespace(payload=SimpleNamespace(gates=[SimpleNamespace(
            state="pass" if source_safe else "fail", correction_owner=source_owner,
            correction=None if source_safe else "Correct the actual source defect.", explanation="Source decision.")])),
        style_review=SimpleNamespace(payload=SimpleNamespace(
            description_focus=SimpleNamespace(state="pass"),
            descriptive_impression=SimpleNamespace(score=impression, explanation="The description remains thin."),
            flow_economy=SimpleNamespace(score=flow, explanation="The sentence flow needs work."))))
    decision = _correction_request(package, SimpleNamespace(ready=True), review)
    assert (decision[0] if decision else None) == expected
    if source_safe and impression < 4 and excluded:
        exact = {d.note_key: d for d in package.assessment.decisions}
        assert [json.loads(item) for item in decision[1] if item.startswith("{")] == [
            exact[key].model_dump(mode="json") for key in package.excluded_selected_keys]
        assert any("do not restore unsafe claims or require the lost feature" in item for item in decision[1])
    elif decision:
        assert not any(item.startswith("{") for item in decision[1])


@pytest.mark.parametrize("persistent", [False, True])
def test_lost_selection_uses_one_owned_research_return_with_exact_rejection(tmp_path, persistent):
    provider = EditorialProvider("selection-loss", persistent=persistent)
    run = editorial_run(tmp_path, provider)
    try:
        seed = seed_for(run)
        result = run_at_a_glance(run, seed.basis, seed=seed)
        assert result.report["correction_used"] and len(result.report["attempts"]) == 2
        assert provider.counts["submit_aag_descriptive_notes"] == 2
        assert provider.counts["submit_guide_caption"] == 2
        assert result.report["attempts"][1]["owner"] == "research"
        source_packets = [json.loads(body["input"][0]["content"]) for body in provider.requests
            if any(t["name"] == "submit_aag_descriptive_notes" for t in body["tools"])]
        previous = source_packets[1]["descriptive_reconsideration"]
        rejected = [d for d in previous["previous_assessment"]["decisions"] if d["decision"] == "reject"]
        assert len(rejected) == 1 and rejected[0]["note_key"] == "local-addition"
        assert rejected[0] in [json.loads(item) for item in previous["feedback"] if item.startswith("{")]
        for attempt in result.report["attempts"]:
            assert (run.directory / attempt["research_package"]).is_file()
            assert (run.directory / attempt["review"]).is_file()
        assert result.review.passed is not persistent
        if persistent:
            assert result.report["status"] == "quality-revise" and result.report["preview_available"]
    finally:
        run.sources.close()
