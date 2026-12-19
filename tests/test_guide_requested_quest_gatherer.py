"""Unrelated provider records cannot hide an exact, unambiguous quest start."""

from __future__ import annotations

import json

import pytest
import test_guide_quest_coordinate_tools as sources
from test_guide_maps import observation, qualified_catalog

from pipeline.research.guide_coordinates import CoordinatesUnavailable
from pipeline.research.guide_maps import resolve_giver_map
from pipeline.research.guide_stories import observe_quests


def gatherer(identifier: int, name: str) -> bytes:
    return f'WH.Gatherer.addData(5, 1, {json.dumps({str(identifier): {"name_enus": name}})});'.encode()


def capture_sources(tmp_path, monkeypatch, *, fault=None):
    original_page = sources.quest_page
    npc_page = sources.npc_page
    calls = []

    def quest_page():
        raw = original_page()
        # A scalar offer marker may be one of several observed NPC positions.
        raw = raw.replace(b'"coords": [[49.2, 54.8]]', b'"coords": [[49.2, 54.8], [49.4, 54.8]]')
        if fault == "duplicate":
            extra = gatherer(sources.QUEST, sources.QUEST_NAME)
        elif fault == "conflicting_duplicate":
            extra = gatherer(sources.QUEST, "Another account")
        else:
            extra = gatherer(999, "An unrelated account")
        if fault == "wrong_requested_name":
            raw = raw.replace(gatherer(sources.QUEST, sources.QUEST_NAME), gatherer(sources.QUEST, "Another account"))
        elif fault == "missing_requested":
            raw = raw.replace(gatherer(sources.QUEST, sources.QUEST_NAME), gatherer(998, sources.QUEST_NAME))
        return raw.replace(b"var g_pageInfo", extra + b"var g_pageInfo")

    def npc_with_alternates(**kwargs):
        return npc_page(**kwargs, locations={"28": [{"uiMapId": 22, "uiMapName": "Western Plaguelands",
            "coords": [[49.2, 54.8], [49.4, 54.8]], "count": 2}]})

    monkeypatch.setattr(sources, "quest_page", quest_page)
    monkeypatch.setattr(sources, "npc_page", npc_with_alternates)
    original = (f"{{{{Questbox|id={sources.QUEST}|name={sources.QUEST_NAME}|start=[[{sources.GIVER}]]"
                "|faction=Neutral|description=The keeper asks for help in Western Plaguelands.}}")
    active = sources.session(tmp_path, calls, maximum=2, original=original)
    args = sources.fields(active)
    return active, args, calls


@pytest.mark.parametrize("fault", [None, "duplicate"], ids=["unique", "identical-duplicate"])
def test_direct_start_acquisition_retained_replay_and_map_use_agreeing_requested_records(tmp_path, monkeypatch, fault):
    active, args, calls = capture_sources(tmp_path, monkeypatch, fault=fault)
    result = sources.lookup(active, args)
    assert result["status"] == "accepted", result
    assert result["quest_start"]["quest_id"] == sources.QUEST
    assert (result["quest_start"]["x"], result["quest_start"]["y"]) == (49.2, 54.8)
    start = active.quest_start_observation(result["id"])
    mapper = active.coordinate_observation(result["id"])
    assert start.quest_id == sources.QUEST and len(calls) == 2
    assert (start.quest_name, start.npc_id, start.npc_name) == (sources.QUEST_NAME, sources.NPC, sources.GIVER)
    assert start.source_url == sources.QUEST_URL
    assert start.raw_bytes.decode()[start.json_start:start.json_stop] == start.start_json
    assert result["quest_start"]["giver_evidence_id"] == args["giver_evidence_id"]
    assert json.loads(start.start_json)["coords"] == [[49.2, 54.8], [49.4, 54.8]]

    offered = set()
    for unit in active.library._field_units[args["document_id"]].values():
        read = active.execute("read_source", {"document_id": args["document_id"],
            "selection": "field:" + unit["field_id"], "start": 0, "max_chars": 6000},
            operation_id="map-proof-" + unit["field_id"].replace(":", "-"), role="zone-test-research",
            documents={args["document_id"]}, references=set())
        offered.update(row["evidence_id"] for row in read["units"])
    quest = next(row for row in observe_quests(active.library, offered) if row.quest_id == sources.QUEST)
    candidate = observation(quest).model_copy(update={"giver_name": sources.GIVER, "npc_id": sources.NPC,
        "coordinate_evidence_id": None,
        "giver_evidence_ids": [*quest.giver_evidence_ids, *quest.field_evidence["id"], *quest.field_evidence["name"]]})
    ordinary = resolve_giver_map(candidate, catalog=qualified_catalog(), library=active.library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=mapper)
    assert ordinary.status == "gap" and ordinary.target is None
    resolved = resolve_giver_map(candidate, catalog=qualified_catalog(), library=active.library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=mapper, external_quest_start=start)
    assert resolved.status == "resolved", resolved.gaps
    assert (resolved.target.x, resolved.target.y) == pytest.approx((.492, .548))
    assert resolved.coordinate_provenance["quest_start"]["quest_id"] == sources.QUEST
    assert resolved.coordinate_provenance["raw_record"]["coords"] == [[49.2, 54.8], [49.4, 54.8]]
    # Retained provider rereads remain offline, as does a repeated tool action.
    assert sources.lookup(active, args) == result
    assert active.quest_start_observation(result["id"]) == start and len(calls) == 2


@pytest.mark.parametrize("fault", ["conflicting_duplicate", "wrong_requested_name", "missing_requested"])
def test_requested_records_must_remain_agreeing_and_identity_consistent(tmp_path, monkeypatch, fault):
    active, args, calls = capture_sources(tmp_path, monkeypatch, fault=fault)
    result = sources.lookup(active, args)
    assert result["status"] == "unavailable" and result["reason"] == "invalid_live_quest_start"
    assert len(calls) == 1  # Rejection happens before any NPC acquisition.
    path = active.coordinate_client.receipt_path("quest-position-quest")
    receipt = path.read_bytes()
    with pytest.raises(CoordinatesUnavailable, match="invalid_live_quest_start"):
        active.coordinate_client.fetch_quest_start(sources.QUEST, sources.QUEST_NAME, sources.GIVER,
                                                   operation_id="quest-position-quest")
    assert path.read_bytes() == receipt and len(calls) == 1
