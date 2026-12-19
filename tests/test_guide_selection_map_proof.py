"""Selection receives existing qualified maps and exact provider originals."""

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_maps import observation, qualified_catalog
from test_guide_quest_start_maps import POINTS, mapper, originals, start
from test_guide_stories import quest_library

from pipeline.research.guide_entries import selection_map_proof_context
from pipeline.research.guide_maps import MapResolution, resolve_giver_map
from pipeline.research.guide_stories import observe_quests
from pipeline.research.runtime import digest


def case(tmp_path):
    library, offered, candidate = originals(tmp_path)
    npc, quest = mapper(), start()
    catalog = qualified_catalog()
    resolved = resolve_giver_map(candidate, catalog=catalog, library=library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=npc, external_quest_start=quest)
    assert resolved.status == "resolved"
    calls = []

    def read(kind, identifier):
        expected = "coordinate-" + digest({"npc_id": npc.npc_id, "npc_raw": npc.raw_sha256,
            "quest_id": quest.quest_id, "quest_raw": quest.raw_sha256, "giver": quest.npc_name})[:24]
        assert identifier == expected
        calls.append((kind, identifier))
        return npc if kind == "npc" else quest

    sources = SimpleNamespace(coordinate_observation=lambda key: read("npc", key),
        quest_start_observation=lambda key: read("quest", key))
    return SimpleNamespace(map_resolutions={"story-route": resolved}), sources, catalog, npc, quest, calls


def test_retained_start_and_complete_npc_locations_reproduce_after_json_roundtrip(tmp_path):
    entries, sources, catalog, npc, quest, calls = case(tmp_path)
    before = entries.map_resolutions["story-route"].model_dump(mode="json")
    proof = selection_map_proof_context(entries, sources=sources, map_catalog=catalog)
    row = proof["maps"]["story-route"]
    assert row["catalog_record"] == catalog.by_id[22]
    assert row["map_resolution"]["target"]["ui_map_id"] == 22
    assert row["npc_original"]["original_json"]["28"][0]["coords"] == POINTS
    assert row["quest_start_original"]["original_json"]["coord"] == [47, 63.8]
    assert row["quest_mapper_original"]["original_json"] == json.loads(quest.mapper_json)
    assert len(row["quest_mapper_original"]["original_json"]["objectives"]["28"]["levels"][0]) == 3
    assert row["npc_original"]["json_offset_unit"] == "decoded UTF-8 characters"
    assert row["map_resolution_sha256"] == digest(before)
    assert len(calls) == 2  # These are existing provider reads, never acquisition or model calls.
    assert entries.map_resolutions["story-route"].model_dump(mode="json") == before
    entries.map_resolutions["story-route"] = MapResolution.model_validate_json(json.dumps(before))
    assert selection_map_proof_context(entries, sources=sources, map_catalog=catalog) == proof
    assert npc.raw_bytes.decode()[npc.json_start:npc.json_stop] == npc.mapper_json


@pytest.mark.parametrize("fault", ["catalog", "target", "npc", "map-key", "record", "offset", "raw"])
def test_changed_qualified_owner_or_original_cannot_be_delivered_as_map_proof(tmp_path, fault):
    entries, sources, catalog, npc, quest, _ = case(tmp_path)
    resolution = entries.map_resolutions["story-route"]
    if fault == "catalog":
        resolution.catalog_sha256 = "0" * 64
    elif fault == "target":
        resolution.target.x = .1
    elif fault == "npc":
        resolution.target.npc_id = 999
    elif fault == "map-key":
        resolution.coordinate_provenance["provider_map_key"] = "22"
    elif fault == "record":
        resolution.coordinate_provenance["raw_record"]["coords"] = [[47, 63.8]]
    elif fault == "offset":
        resolution.coordinate_provenance["json_start"] += 1
    else:
        sources.coordinate_observation = lambda _: replace(npc, raw_bytes=npc.raw_bytes + b" ")
    with pytest.raises(ValueError, match="Selection map"):
        selection_map_proof_context(entries, sources=sources, map_catalog=catalog)


def test_wiki_only_map_keeps_exact_proof_and_never_asks_for_provider(tmp_path):
    library, offered = quest_library(tmp_path)
    resolved = resolve_giver_map(observation(observe_quests(library, offered)[0]), catalog=qualified_catalog(),
        library=library, offered_evidence_ids=offered, depiction_key="standing")
    assert resolved.status == "resolved"
    proof = selection_map_proof_context(SimpleNamespace(map_resolutions={"wiki-route": resolved}),
        sources=SimpleNamespace(), map_catalog=qualified_catalog())
    assert proof["maps"]["wiki-route"]["map_resolution"] == resolved.model_dump(mode="json", exclude={"coordinate_provenance"})
    assert proof["maps"]["wiki-route"]["wiki_coordinate_provenance"] == resolved.coordinate_provenance
    assert not any("original" in key for key in proof["maps"]["wiki-route"])


def test_unresolved_map_is_not_promoted_or_given_a_placeholder(tmp_path):
    entries, sources, catalog, *_ = case(tmp_path)
    gap = deepcopy(entries.map_resolutions["story-route"])
    gap.status, gap.target = "gap", None
    entries.map_resolutions["other-route"] = gap
    proof = selection_map_proof_context(entries, sources=sources, map_catalog=catalog)
    assert set(proof["maps"]) == {"story-route"}
    assert entries.map_resolutions["other-route"].status == "gap"
