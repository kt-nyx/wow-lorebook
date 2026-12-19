"""Saved source-selection limits frame known originals; they grant no proof."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from pipeline.research.guide_correction_inputs import ParentInputProblem, _basis_source_limits
from pipeline.research.guide_owner_inputs import validate_admitted_bundle
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.wire import expand_source_records
from tests.test_research_packets import Reader, record


def reassemble(packet, reader, offered, required):
    chars, records = _basis_source_limits(packet)
    return select_guide_sources(reader, offered_evidence_ids=offered,
        required_evidence_ids=required, max_chars=chars, max_records=records)


@pytest.mark.parametrize("chars,records", [(180000, 256), (40000, 4096)])
def test_normal_and_retained_packets_replay_the_recorded_host_recipe(chars, records):
    reader = Reader(record("ev-required", text="r" * 50000, end=50000),
        record("ev-neighbor", block_index=1, text="n" * 10000, end=10000))
    offered, required = {"ev-required", "ev-neighbor"}, {"ev-required"}
    saved = select_guide_sources(reader, offered_evidence_ids=offered,
        required_evidence_ids=required, max_chars=chars, max_records=records)
    assert reassemble(saved, reader, offered, required) == saved
    assert saved["source_selection"]["source_max_chars"] == chars
    assert saved["source_selection"]["source_max_records"] == records
    actual = {row["evidence_id"]: row for row in expand_source_records(saved["source_records"])}
    assert actual["ev-required"]["text"] == "r" * 50000
    if chars == 40000:
        # Retained host framing can legitimately differ from a native run's
        # 180,000 target. Required text survives even above this preference.
        assert saved["source_selection"]["mandatory_overflow"]
        assert set(actual) == required
    else:
        assert set(actual) == offered


def test_record_limit_is_replayed_too_not_reset_to_default_256():
    originals = [record(f"ev-{index}", block_index=index, text=f"Original {index}.", end=16)
        for index in range(270)]
    reader = Reader(*originals)
    ids = {row["evidence_id"] for row in originals}
    saved = select_guide_sources(reader, offered_evidence_ids=ids,
        required_evidence_ids=ids, max_chars=180000, max_records=4096)
    assert not saved["source_selection"]["mandatory_overflow"]
    assert reassemble(saved, reader, ids, ids) == saved
    default_records = select_guide_sources(reader, offered_evidence_ids=ids,
        required_evidence_ids=ids, max_chars=180000)
    assert default_records["source_selection"]["mandatory_overflow"]


@pytest.mark.parametrize("legacy", [None, {}, {"source_records": []}])
def test_only_absent_recipe_uses_historical_40000_and_256(legacy):
    assert _basis_source_limits(legacy) == (40000, 256)


@pytest.mark.parametrize("recipe", [None, [], {}, {"policy": "unknown.v1", "source_max_chars": 40000,
    "source_max_records": 256}, {"policy": "original_passages.v1", "source_max_records": 256},
    {"policy": "original_passages.v1", "source_max_chars": 40000}])
def test_present_unknown_or_incomplete_recipe_never_falls_back(recipe):
    with pytest.raises(ParentInputProblem, match="parent_basis_source_recipe_invalid"):
        _basis_source_limits({"source_selection": recipe})


@pytest.mark.parametrize("key,invalid", [("source_max_chars", True), ("source_max_chars", 0),
    ("source_max_chars", -1), ("source_max_chars", "180000"), ("source_max_chars", 180000.0),
    ("source_max_records", False), ("source_max_records", 0), ("source_max_records", "4096")])
def test_explicit_limits_require_positive_json_integers(key, invalid):
    recipe = dict(policy="original_passages.v1", source_max_chars=180000, source_max_records=4096)
    recipe[key] = invalid
    with pytest.raises(ParentInputProblem, match="parent_basis_source_recipe_invalid"):
        _basis_source_limits({"source_selection": recipe})


@pytest.mark.parametrize("tamper", ["selected", "mandatory", "omitted", "original_text"])
def test_framing_recipe_cannot_bypass_full_saved_state_comparison(tamper):
    reader = Reader(record("ev-required", text="Exact original with its uncertainty."))
    offered = required = {"ev-required"}
    saved = select_guide_sources(reader, offered_evidence_ids=offered,
        required_evidence_ids=required, max_chars=180000, max_records=4096)
    changed = deepcopy(saved)
    if tamper == "original_text":
        changed["source_records"]["documents"][0]["contexts"][0]["passages"][0]["text"] = "Invented certainty."
    else:
        changed["source_selection"][tamper + "_evidence_ids"] = ["ev-unread"]
    regenerated = reassemble(changed, reader, offered, required)
    assert regenerated == saved and "ev-unread" not in regenerated["source_selection"]["selected_evidence_ids"]
    # This real early comparator rejects before its unrelated entry-owner
    # machinery. The small domain seam makes no full admission claim.
    bundle = SimpleNamespace(rank_derivation=None, producers=SimpleNamespace(selection_proposal=None),
        basis={"source_packet": changed})
    loaded = SimpleNamespace(basis={"source_packet": regenerated})
    with pytest.raises(ValueError, match="Owner-input declared state does not reproduce: basis:source_packet"):
        validate_admitted_bundle(bundle, loaded)


def test_large_positive_recipe_does_not_authorize_unread_required_originals():
    reader = Reader(record("ev-known"))
    packet = {"source_selection": {"policy": "original_passages.v1", "source_max_chars": 180000,
        "source_max_records": 4096, "selected_evidence_ids": ["ev-unread"]}}
    with pytest.raises(ValueError, match="cannot promote unread evidence"):
        reassemble(packet, reader, {"ev-known"}, {"ev-unread"})
