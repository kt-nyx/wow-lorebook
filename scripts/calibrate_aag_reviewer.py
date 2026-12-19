"""Execute nine bounded native review judgments on private fictional contrasts.

This is a development script, not a runtime approval gate. It uses the actual
review instructions, schemas, durable phases, validators and subscription ledger.
Case labels never enter model requests. No writer or source network call occurs.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.evaluation.aag import (  # noqa: E402
    AAG_EDITORIAL_REVIEW_SHA256,
    AAG_FIELD,
    SOURCE_CRITERIA,
    AagSourceAssessmentV2,
    AagStyleAssessment,
    aag_review_profile,
    caption_digest,
    validate_source_assessment,
    validate_style_assessment,
)
from pipeline.research.guide_aag_review import style_review_packet  # noqa: E402
from pipeline.research.runtime import atomic_json, digest, run_lock, safe_id  # noqa: E402

DEFAULT_CASES = ROOT / "evaluation/guide-review/aag/editorial-contrasts.json"


def load_cases(path: Path) -> dict[str, Any]:
    corpus = json.loads(path.read_bytes())
    cases = corpus["cases"]
    if (corpus.get("schema_version") != "aag_editorial_contrasts.v1" or len(cases) != 6
            or len({c["id"] for c in cases}) != 6 or sum(bool(c["source_review"]) for c in cases) != 3):
        raise ValueError("Calibration requires the reviewed six contrasts and three source checks")
    return corpus


def fictional_snapshots(corpus: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"entity_id": "zone-calibration-" + c["id"].replace("_", "-"), "entity_type": "zone",
        "name": c["page_name"], "source_id": "fictional-calibration-" + c["id"],
        "url": "https://example.invalid/aag-calibration/" + c["id"], "revision_id": "fictional:1",
        "section_blocks": [{"section_role": "writing_material", "text": c["writer_text"]},
            {"section_role": "private_qualification", "text": c["private_text"]}]} for c in corpus["cases"]]


def case_source_packet(run: Any, case: dict[str, Any]) -> dict[str, Any]:
    """Use genuine local source-reader records for the explicitly fictional proof."""
    page = "zone-calibration-" + case["id"].replace("_", "-")
    document = next(k for k, row in run.library.documents.items() if row["page_id"] == page)
    records = run.library.read(document, max_chars=12000)["units"]
    writing = [r for r in records if r["text"] == case["writer_text"]]
    if len(writing) != 1:
        raise ValueError("Calibration writing material must have one exact reader record")
    profile = aag_review_profile(AAG_EDITORIAL_REVIEW_SHA256)
    context = {"page_id": page, "page_kind": "zone", "page_name": case["page_name"],
        "package_sha256": digest({"fictional_source_records": records}),
        "brief_sha256": digest({"fictional_writer_records": writing}),
        "checked_frame": {"subject": case["page_name"], "checked_opening": case["private_text"]},
        "current_frame": None, "accepted_notes": [],
        "writer_brief": {"page_id": page, "page_name": case["page_name"], "qualifications": case["private_text"]},
        "writer_excerpt_texts": {r["evidence_id"]: r["text"] for r in writing},
        "public_caption": {"field": AAG_FIELD, "text": case["caption"], "lore_links": []},
        "source_records": records, "visual_observations": [], "writer_visual_observations": [],
        "image_assets": [], "image_applicabilities": [], "image_deliveries": []}
    return {**context, "caption_sha256": caption_digest(case["caption"]), "context_sha256": digest(context),
        "profile_sha256": profile["sha256"], "review_profile": profile["version"],
        "source_criteria": list(SOURCE_CRITERIA),
        "generation_policy": style_review_packet(text=case["caption"], page_name=case["page_name"],
            page_kind="zone", profile_sha256=profile["sha256"])["generation_policy"]}


def run_calibration(run: Any, corpus: dict[str, Any]) -> dict[str, Any]:
    profile = aag_review_profile(AAG_EDITORIAL_REVIEW_SHA256)
    results = []
    for case in corpus["cases"]:
        page = "zone-calibration-" + case["id"].replace("_", "-")
        text = case["caption"]
        packet = style_review_packet(text=text, page_name=case["page_name"], page_kind="zone",
            profile_sha256=profile["sha256"])
        style = run.phase(page, "calibration-style", page + "-review", AagStyleAssessment,
            profile["style_instruction"], packet, terminal="submit_aag_style_review", max_turns=1,
            source_tools=False, policy_profile="aag_review",
            semantic_validator=lambda value, ids, text=text: validate_style_assessment(value, text=text))
        row = {"id": case["id"], "style": style.payload.model_dump(mode="json"),
            "style_producer": {"operation_id": style.operation_id, "artifact_path": style.artifact_path},
            "source": None, "source_producer": None}
        if case["source_review"]:
            source = case_source_packet(run, case)
            sources = {r["evidence_id"]: r["text"] for r in source["source_records"]}
            phase = run.phase(page, "calibration-source", page + "-review", AagSourceAssessmentV2,
                profile["source_instruction"], source, terminal="submit_aag_source_review", max_turns=1,
                source_tools=False, policy_profile="aag_review",
                semantic_validator=lambda value, ids, source=source, sources=sources, text=text:
                    validate_source_assessment(value, text=text, context_sha256=source["context_sha256"],
                        sources=sources, writer_sources=source["writer_excerpt_texts"]))
            row.update(source=phase.payload.model_dump(mode="json"), source_producer={
                "operation_id": phase.operation_id, "artifact_path": phase.artifact_path})
        # Expectations are added only to the saved report, after all requests
        # for this contrast have been constructed and completed.
        row.update(style_expectation=case["style_expectation"], source_expectation=case["source_expectation"])
        results.append(row)
        run.save("calibration-" + case["id"] + "-result.json", row)
    run.save("calibration-results.json", {"schema_version": "aag_editorial_calibration.v1",
            "classification": "Fictional native reviewer diagnostic; no product or publication approval",
            "corpus_sha256": digest(corpus), "profile_sha256": profile["sha256"], "cases": results,
            "complete": len(results) == len(corpus["cases"]), "grades_advisory": True})
    return {"cases": results, "complete": True, "grades_advisory": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--run-id", default="research-codex-aag-editorial-calibration")
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--reasoning-effort", default="medium")
    parser.add_argument("--case-id", action="append", default=[],
        help="Explicit affected contrast/control for a separately logged follow-up; repeat as needed.")
    parser.add_argument("--execute", action="store_true", help="Explicitly dispatch the nine native checks after code freeze.")
    args = parser.parse_args()
    corpus = load_cases(args.cases)
    if args.case_id:
        selected = set(args.case_id)
        known = {c["id"] for c in corpus["cases"]}
        if len(selected) != len(args.case_id) or selected - known:
            raise ValueError("Calibration follow-up IDs must be distinct known contrasts")
        corpus = {**corpus, "parent_corpus_sha256": digest(corpus),
            "cases": [c for c in corpus["cases"] if c["id"] in selected]}
    planned = len(corpus["cases"]) + sum(c["source_review"] for c in corpus["cases"])
    if not args.execute:
        print(json.dumps({"native_calls": 0, "planned_calls": planned, "corpus_sha256": digest(corpus),
            "adjudication_status": corpus.get("adjudication_status"), "profile_sha256": AAG_EDITORIAL_REVIEW_SHA256}, indent=2))
        return
    if corpus.get("adjudication_status") != "independently reviewed":
        raise ValueError("Independent case-label review must be recorded before native calibration")
    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.ai.config import load_ai_settings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.stage import ResearchConfiguration, _prepare

    identifier, campaign = safe_id(args.run_id), safe_id(args.campaign)
    if not identifier.startswith("research-codex-"):
        raise ValueError("Calibration run ID must begin research-codex-")
    if args.output.exists() and any(args.output.iterdir()):
        raise FileExistsError("Calibration requires a fresh output directory; no hidden retries")
    settings = load_ai_settings()
    if not settings.provider_ready:
        raise ValueError("Native Codex subscription authentication is unavailable")
    config = ResearchConfiguration(publication_format="guide-v2", author_variant="separate")
    ledger_path = ROOT / "artifacts/codex/campaigns" / (campaign + ".json")
    existing = json.loads(ledger_path.read_bytes()) if ledger_path.exists() else {}
    ledger = CodexCampaignLedger(ledger_path, campaign, max_calls=existing.get("max_calls", config.codex_run_max_calls),
        max_tokens=existing.get("max_tokens", config.codex_run_max_tokens))
    client = CodexResearchClient(ledger, executable=settings.codex_executable, model=args.model,
        reasoning_effort=args.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        max_input_tokens=config.max_input_tokens, max_output_tokens=config.max_output_tokens,
        input_counter=CodexTokenEstimate(args.model))
    inputs = args.output / "fictional-source-input"
    rows = fictional_snapshots(corpus)
    atomic_json(inputs / "source_snapshots.json", rows)
    atomic_json(inputs / "source_manifest.json", [{k: row[k] for k in
        ("entity_id", "entity_type", "source_id", "url", "name")} for row in rows])
    with run_lock(args.output / "stage-ownership"):
        run = _prepare(inputs, args.output / "run", client, ledger, identifier, config, False)
        try:
            run.save("calibration-corpus.json", corpus)
            result = run_calibration(run, corpus)
            if not ledger.summary().get("blocked"):
                ledger.close_run(identifier, "complete")
            print(json.dumps({"complete": result["complete"], "grades_advisory": True,
                "output": str(run.directory / "calibration-results.json"), "accounting": ledger.summary()}, indent=2))
        finally:
            run.sources.close()


if __name__ == "__main__":
    main()
