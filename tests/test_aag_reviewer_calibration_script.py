"""The small calibration executes production review tasks without leaking labels."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
from research_fakes import ScriptedCodex
from test_aag_evaluation import source_payload, style_payload

from pipeline.evaluation.aag import (
    AAG_EDITORIAL_REVIEW_SHA256,
    AAG_REVIEW_SHA256,
    AagSourceAssessmentV2,
    AagStyleAssessment,
    aag_review_profile,
)
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import atomic_json
from pipeline.research.stage import ResearchConfiguration, _prepare

SPEC = importlib.util.spec_from_file_location("calibrate_aag_reviewer", Path(__file__).parents[1] / "scripts/calibrate_aag_reviewer.py")
calibration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(calibration)


class Provider:
    def __init__(self):
        self.requests = []

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        terminal = body["tools"][0]["name"]
        if terminal == "submit_aag_style_review":
            value = style_payload(packet["caption"]["text"])
            value["profile_sha256"] = packet["profile_sha256"]
            model = AagStyleAssessment
        else:
            eid, text = next(iter(packet["writer_excerpt_texts"].items()))
            value = source_payload(packet["public_caption"]["text"], eid=eid, quote=text)
            value.update(schema_version="aag_source_assessment.v2", profile_sha256=packet["profile_sha256"],
                context_sha256=packet["context_sha256"])
            for gate in value["gates"]:
                gate["correction_owner"] = None
            model = AagSourceAssessmentV2
        # This tests the transport and bounds, not fabricated semantic agreement.
        value = model.model_validate(value).model_dump(mode="json")
        return httpx.Response(200, json={"id": f"calibration-{len(self.requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal, "arguments": json.dumps(value),
                "call_id": f"call-{len(self.requests)}"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})


def test_actual_review_instructions_nine_bounded_phases_and_no_expected_labels(tmp_path):
    corpus = calibration.load_cases(calibration.DEFAULT_CASES)
    rows = calibration.fictional_snapshots(corpus)
    source = tmp_path / "fictional"
    atomic_json(source / "source_snapshots.json", rows)
    atomic_json(source / "source_manifest.json", [{k: r[k] for k in
        ("entity_id", "entity_type", "source_id", "url", "name")} for r in rows])
    provider = Provider()
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "calibration-scripted")
    run = _prepare(source, tmp_path / "run", ScriptedCodex(ledger, provider), ledger,
        "research-codex-calibration-scripted", ResearchConfiguration(publication_format="guide-v2", author_variant="separate"), False)
    try:
        result = calibration.run_calibration(run, corpus)
        assert result["complete"] and result["grades_advisory"]
        assert len(provider.requests) == 9
        for body in provider.requests:
            assert len(body["tools"]) == 1
            assert "style_expectation" not in json.dumps(body) and "source_expectation" not in json.dumps(body)
            assert "adjudication_status" not in json.dumps(body)
            packet = json.loads(body["input"][0]["content"])
            assert packet["profile_sha256"] == AAG_EDITORIAL_REVIEW_SHA256
            role = "source" if "public_caption" in packet else "style"
            assert body["instructions"].endswith(aag_review_profile(AAG_EDITORIAL_REVIEW_SHA256)[role + "_instruction"])
            if role == "style":
                assert "source_records" not in packet and "checked_frame" not in packet
        assert (run.directory / "calibration-results.json").is_file()
    finally:
        run.sources.close()


def test_recorded_old_profile_stays_frozen_and_new_profile_is_explicit():
    assert AAG_REVIEW_SHA256 == "a3283d273f114329566d9396aa0c5bc278accdab447df53e98dd47fc250b0830"
    assert aag_review_profile(AAG_REVIEW_SHA256)["version"] == "aag_section_review.v2"
    assert aag_review_profile(AAG_EDITORIAL_REVIEW_SHA256)["version"] == "aag_section_review.v3"
    assert AAG_REVIEW_SHA256 != AAG_EDITORIAL_REVIEW_SHA256
