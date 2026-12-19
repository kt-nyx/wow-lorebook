"""The cohort diagnostic exercises the real explicit full pin path, offline."""
from __future__ import annotations

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from test_aag_evaluation import source_payload, style_payload
from test_guide_aag_composition import descriptive_composition

from pipeline.common.page_catalog import build_page_catalog
from pipeline.research.capture_library import CaptureBinding
from pipeline.research.guide_aag_inputs import AagPinnedInputs, admit_full_aag_pin, source_snapshot
from pipeline.research.guide_aag_review import source_review_packet
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_owner_inputs import _current_root
from pipeline.research.registry import EntityRegistry
from pipeline.research.stage import ResearchConfiguration
from pipeline.research.tools import SourceSession
from scripts.compare_aag_requests import compare_pinned_case


def _native_pinned_fixture(tmp_path, monkeypatch):
    f, brief, caption, _, _ = descriptive_composition(tmp_path / "native", monkeypatch)
    run = f.run
    run.sources = SimpleNamespace(directory=run.directory / "sources", store=run.library.store,
        view=run.library.source_view, bindings={key: CaptureBinding.model_validate(row)
            for key, row in run.library.manifest()["bindings"].items()}, registry=EntityRegistry(),
        candidates={}, _discovered_documents={}, _discovered_wiki_candidates={},
        _captured_candidate_handles=set(), _json_record=SourceSession._json_record)
    snapshot = source_snapshot(run)
    setattr(run.library, "_aag_package_snapshot", snapshot)
    source_rows = []
    for key, binding in run.sources.bindings.items():
        if binding.source_role == "primary":
            header = next(row for row in run.library.documents.values() if row["capture_digest"] == key)
            source_rows.append({"entity_id": binding.project_page_id, "entity_type": binding.entity_type,
                "parent_zone_id": binding.parent_zone_id, "source_id": header["source_id"],
                "url": header["url"], "name": run.library.metadata(binding.project_page_id)["name"]})
    config = ResearchConfiguration(publication_format="guide-v2", writer_turns=12, review_turns=48)
    client_record = {"model": "gpt-6.2-sol", "reasoning_effort": "medium", "service_tier": "codex_subscription",
        "max_input_tokens": config.max_input_tokens, "max_output_tokens": config.max_output_tokens}
    page = f.base.f.basis.metadata.id
    # The existing native-compatible fixture deliberately used a literal opaque
    # seed ID in its native producer. This controlled input preserves that ID;
    # production cohort mode always goes through the authentic transport loader.
    seed = SimpleNamespace(path=run.directory / "fixture-seed.json", library=run.library,
        root=_current_root(run), basis=f.base.f.basis, seed_sha256=caption.package.seed_sha256,
        value={"schema_version": "aag_source_seed.v1", "content": {"sources": snapshot,
            "source_manifest": source_rows, "configuration": asdict(config), "client": client_record,
            "remaining_role_limits": {f"{page}-{role}": count for role, count in (
                ("writer", config.writer_turns), ("research", config.research_turns),
                ("boundary", config.boundary_turns), ("review", config.review_turns), ("revisits", config.max_revisits),
                ("direct-writer", 2), ("direct-review", config.review_turns))}}})
    review_packet = source_review_packet(caption=caption, package=caption.package, brief=brief, library=run.library)
    eid, row = next(iter(packet_original_records(brief.model_dump(mode="json")).items()))
    source = source_payload(caption.result.text, eid=eid, quote=row["text"])
    source["context_sha256"] = review_packet["context_sha256"]
    review = {"source_review": {"payload": source}, "style_review": {"payload": style_payload(caption.result.text)}}
    return run, AagPinnedInputs(seed, caption.package, brief), caption, review, config


def test_native_compatible_fixture_compares_real_full_pin_and_isolated_requests(tmp_path, monkeypatch):
    _, pinned, caption, review, _ = _native_pinned_fixture(tmp_path, monkeypatch)
    result = compare_pinned_case(pinned,
        caption.result.model_dump(mode="json"), review, tmp_path / "comparison")
    assert result["exact_requests_equal"]
    assert result["full_request_sha256"] == result["isolated_request_sha256"]
    assert result["normalized_fields"] == [] and result["native_model_calls"] == 0


def _admission_fixture(tmp_path, monkeypatch):
    run, pinned, _, _, config = _native_pinned_fixture(tmp_path, monkeypatch)
    run.catalog = build_page_catalog(pinned.seed.value["content"]["source_manifest"])
    run.config = config
    run.client = SimpleNamespace(**pinned.seed.value["content"]["client"])
    run.remaining_before_phase = lambda role, name: 48
    run.sources._extend = lambda view: None  # Same immutable view: no append needed.
    return run, pinned


def test_full_pin_rejects_different_effective_review_turn_policy(tmp_path, monkeypatch):
    run, pinned = _admission_fixture(tmp_path, monkeypatch)
    run.config = replace(run.config, review_check_turns=run.config.review_check_turns + 1)
    with pytest.raises(ValueError, match="effective role allowance differs"):
        admit_full_aag_pin(run, pinned.seed.basis, pinned)


def test_full_pin_accepts_identical_effective_output_cap(tmp_path, monkeypatch):
    run, pinned = _admission_fixture(tmp_path, monkeypatch)
    pinned.seed.value["content"]["client"]["max_output_tokens"] = run.config.max_output_tokens * 2
    # The writer in both entrypoints still receives the lower configuration cap.
    admit_full_aag_pin(run, pinned.seed.basis, pinned)
