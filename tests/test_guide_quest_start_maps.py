"""A quest-declared start can qualify a marker, never an arbitrary NPC spawn."""

from dataclasses import replace
from hashlib import sha256

import pytest
from test_guide_coordinates import page as npc_page
from test_guide_maps import observation, qualified_catalog
from test_guide_quest_coordinates import quest_page
from test_guide_stories import quest_library

from pipeline.research.guide_maps import parse_wowhead_mapper, resolve_giver_map
from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start
from pipeline.research.guide_stories import observe_quests

QUEST_NAME = "Scourge First... Alliance Later"
GIVER = "Koltira Deathweaver"
POINTS = [[45.2, 72.6], [45.4, 72.4], [47, 63.8], [47.6, 65]]


def originals(tmp_path):
    library, offered = quest_library(tmp_path, [{"id": 26921, "title": QUEST_NAME, "name": QUEST_NAME,
        "side": "Horde", "start": f"[[{GIVER}]]", "description": "Aid the defense in Western Plaguelands."}])
    quest = observe_quests(library, offered)[0]
    candidate = observation(quest).model_copy(update={"giver_name": GIVER, "npc_id": 44452,
        "coordinate_evidence_id": None,
        "giver_evidence_ids": [*quest.giver_evidence_ids, *quest.field_evidence["id"], *quest.field_evidence["name"]]})
    return library, offered, candidate


def mapper(*, points=None, phase=None, ui_map=22):
    location = {"uiMapId": ui_map, "uiMapName": "Western Plaguelands", "coords": points or POINTS,
                "count": len(points or POINTS)}
    if phase is not None:
        location["phase"] = phase
    url = "https://www.wowhead.com/npc=44452/koltira-deathweaver"
    raw = npc_page(npc=44452, name=GIVER, canonical=url, locations={"28": [location]})
    return parse_wowhead_mapper(raw, source_url=url, expected_sha256=sha256(raw).hexdigest(),
        npc_id=44452, observed_utc="2026-11-20T21:00:00Z")


def start():
    raw = quest_page()
    return parse_wowhead_quest_start(raw,
        source_url="https://www.wowhead.com/quest=26921/scourge-first-alliance-later",
        expected_sha256=sha256(raw).hexdigest(), quest_id=26921,
        expected_quest_name=QUEST_NAME, expected_giver_name=GIVER, observed_utc="2026-11-20T21:00:00Z")


def test_exact_quest_start_qualifies_marker_without_claiming_unique_npc_spawn(tmp_path):
    library, offered, candidate = originals(tmp_path)
    source = mapper()
    ordinary = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=source)
    assert ordinary.status == "gap" and ordinary.target is None
    declared = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=source, external_quest_start=start())
    assert declared.status == "resolved"
    assert declared.target.ui_map_id == 22  # The provider's area key 28 is not UiMapID.
    assert (declared.target.x, declared.target.y) == pytest.approx((.47, .638))
    assert declared.coordinate_provenance["raw_record"]["coords"] == POINTS
    assert declared.coordinate_provenance["quest_start"]["quest_id"] == 26921
    assert declared.coordinate_provenance["source_kind"] == "retained_live_wowhead_quest_start_with_npc_crosscheck"


@pytest.mark.parametrize("fault", ["wrong-quest", "wrong-giver", "missing-name-proof", "changed-marker",
                                  "changed-start-json", "no-npc-source", "not-npc-position", "phase",
                                  "no-ui-map", "missing-npc-id", "unknown-faction"])
def test_quest_marker_does_not_bypass_identity_scope_or_original_proof(tmp_path, fault):
    library, offered, candidate = originals(tmp_path)
    npc, quest_start = mapper(), start()
    if fault == "wrong-quest":
        candidate.quest_id = 27159
    elif fault == "wrong-giver":
        candidate.giver_name = "Another commander"
    elif fault == "missing-name-proof":
        candidate.giver_evidence_ids = [eid for eid in candidate.giver_evidence_ids
                                        if library.record(eid).get("field_name") != "name"]
    elif fault == "changed-marker":
        quest_start = replace(quest_start, x=45.2, y=72.6)
    elif fault == "changed-start-json":
        quest_start = replace(quest_start, start_json='{"point":"start"}')
    elif fault == "no-npc-source":
        npc = None
    elif fault == "not-npc-position":
        npc = mapper(points=[[45.2, 72.6]])
    elif fault == "phase":
        npc = mapper(phase="later")
    elif fault == "no-ui-map":
        npc = mapper(ui_map=None)
    elif fault == "missing-npc-id":
        candidate.npc_id = None
    elif fault == "unknown-faction":
        candidate.faction = "unknown"
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=npc, external_quest_start=quest_start)
    assert result.status == "gap" and result.target is None and result.gaps


def test_quest_start_cannot_mix_fields_from_two_templates_in_one_document(tmp_path):
    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.normalization import normalize_wikitext

    original = ("{{Questbox|id=26921|name=Different quest name|start=[[Koltira Deathweaver]]"
                "|side=Horde|description=Western Plaguelands}}\n\n"
                "{{Questbox|id=27159|name=Scourge First... Alliance Later|start=[[Another giver]]}}")
    store = CaptureStore(tmp_path / "mixed-source")
    raw = store.put_raw(original.encode())
    capture = normalize_wikitext(original, identity=SourceIdentity(wiki_id="warcraft-en", page_id=10,
        canonical_title="Variant quest", canonical_url="https://warcraft.wiki.gg/wiki/Variant_quest", revision_id=20),
        raw_object_hash=raw)
    store.put_capture(capture)
    library = CaptureLibrary(store, SourceView(capture_digests=(capture.digest,)))
    document = next(iter(library.documents))
    fields = {}
    offered = []
    for field in capture.fields:
        if field.group.casefold() != "questbox":
            continue
        row = library.read(document, selection="field:" + field.id)["units"][0]
        offered.append(row["evidence_id"])
        fields[(field.name, field.text)] = row["evidence_id"]
    _, _, candidate = originals(tmp_path / "shape")
    candidate.giver_evidence_ids = [fields[("id", "26921")], fields[("name", QUEST_NAME)],
                                    fields[("start", "[[Koltira Deathweaver]]")]]
    candidate.faction_evidence_ids = [fields[("side", "Horde")]]
    candidate.map_identity.scope_evidence_ids = [fields[("description", "Western Plaguelands")]]
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=mapper(), external_quest_start=start())
    assert result.status == "gap" and result.target is None
    assert any("Questbox owner" in gap for gap in result.gaps)
