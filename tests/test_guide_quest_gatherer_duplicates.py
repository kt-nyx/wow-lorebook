"""Duplicate provider records may agree; partial/conflicting records are not merged."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from test_guide_quest_coordinates import QUEST, QUEST_NAME, URL, quest_page

from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_identity
from pipeline.research.guide_quest_offer_capture import (
    parse_wowhead_quest_offer,
    verify_wowhead_quest_offer,
)


def initial_target(record):
    raw = quest_page()
    before = json.dumps({str(QUEST): {"name_enus": QUEST_NAME}}).encode()
    return raw.replace(before, json.dumps({str(QUEST): record}).encode(), 1)


def append_call(raw, records):
    return raw + ("<script>WH.Gatherer.addData(5, 1, "
                  + json.dumps(records) + ");</script>").encode()


def identity(raw, *, allow_unrelated=True):
    return parse_wowhead_quest_identity(
        raw, source_url=URL, expected_sha256=sha256(raw).hexdigest(),
        quest_id=QUEST, expected_quest_name=QUEST_NAME,
        allow_unrelated_gatherers=allow_unrelated,
    )


def test_identical_target_in_larger_call_keeps_first_complete_original_span():
    raw = quest_page()
    original = identity(raw)
    repeated = append_call(raw, {
        "999": {"name_enus": "Unrelated quest"},
        str(QUEST): {"name_enus": QUEST_NAME},
    })
    result = identity(repeated)
    assert result.gatherer == original.gatherer
    assert (result.gatherer_start, result.gatherer_stop) == (
        original.gatherer_start, original.gatherer_stop
    )
    assert json.loads(repeated.decode()[result.gatherer_start:result.gatherer_stop]) == original.gatherer


def test_equivalent_object_key_order_is_not_conflicting():
    first = {"name_enus": QUEST_NAME, "_side": 1, "reqclass": 0}
    repeated = {"reqclass": 0, "_side": 1, "name_enus": QUEST_NAME}
    result = identity(append_call(initial_target(first), {str(QUEST): repeated}))
    assert result.gatherer[str(QUEST)] == first


@pytest.mark.parametrize("conflict", [
    {"name_enus": "A different quest", "_side": 1},
    {"name_enus": QUEST_NAME},
    {"_side": 1},
    {"name_enus": QUEST_NAME, "_side": True},
    {"name_enus": QUEST_NAME, "_side": 1.0},
])
def test_conflicting_partial_or_type_distinct_targets_remain_rejected(conflict):
    raw = initial_target({"name_enus": QUEST_NAME, "_side": 1})
    with pytest.raises(ValueError, match="Conflicting requested quest Gatherer data"):
        identity(append_call(raw, {str(QUEST): conflict}))


def test_unrelated_call_filter_stays_unchanged():
    original = identity(quest_page())
    result = identity(append_call(quest_page(), {"999": {"name_enus": "Other"}}))
    assert result.gatherer == original.gatherer


def test_legacy_global_call_uniqueness_is_not_relaxed():
    raw = append_call(quest_page(), {str(QUEST): {"name_enus": QUEST_NAME}})
    with pytest.raises(ValueError, match="Missing or ambiguous quest provider data"):
        identity(raw, allow_unrelated=False)


@pytest.mark.parametrize("raw_hash", [
    "727a4f48201331fd63ca690aff4b644dc79a4857d38a608814c7cfdcc5639f1f",
    "7df5cfbba83693a5c4e06e553bd1a2c6afb2257b7065490d591daf89953965a8",
])
def test_retained_duplicate_target_pages_replay_exact_capture_and_provenance(raw_hash):
    directory = Path(__file__).parents[1] / (
        "artifacts/runs/research-codex-editorial-20261201-northern-stranglethorn-zulgurub-01"
        "/sources/coordinates/raw"
    )
    path = directory / (raw_hash + ".bin")
    if not path.exists():
        pytest.skip("Local retained source regression is unavailable")
    raw = path.read_bytes()
    assert sha256(raw).hexdigest() == raw_hash
    result = parse_wowhead_quest_offer(
        raw, source_url="https://www.wowhead.com/quest=26732/bad-medicine",
        expected_sha256=raw_hash, quest_id=26732, expected_quest_name="Bad Medicine",
        observed_utc="2026-12-01T00:00:00Z",
    )
    assert result.quest_id == 26732 and result.quest_name == "Bad Medicine"
    assert result.raw_bytes == raw and result.raw_sha256 == raw_hash
    gatherer = next(block for block in result.capture.blocks if block.id == "quest:gatherer")
    assert "26732" in json.loads(gatherer.text)
    assert len(json.loads(gatherer.text)) > 1  # First eligible call, not the singleton.
    assert all(origin.raw_sha256 == raw_hash for origin in gatherer.origins)
    verify_wowhead_quest_offer(result)
