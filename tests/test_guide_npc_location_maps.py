"""Literal NPC location proof observed in the full-guide Northridge route."""
from pathlib import Path

import pytest
from test_guide_maps import observation, qualified_catalog
from test_guide_stories import quest_library

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import SourceIdentity, SourceView
from pipeline.research.guide_maps import resolve_giver_map
from pipeline.research.guide_stories import observe_quests
from pipeline.research.normalization import normalize_wikitext

LOCATION = "[[Western Plaguelands]], [[Northridge Lumber Camp]]{{Coords|48|32|Western Plaguelands}}"


def npc_location(tmp_path: Path, *, typed: bool = False, fault: str | None = None):
    previous, _ = quest_library(tmp_path, [{"id": 27000, "title": "Learning the Ropes", "side": "Both",
                                          "start": "[[Nathaniel Dumah]]"}])
    location = LOCATION
    if fault == "wrong-map":
        location = location.replace("48|32|Western Plaguelands", "48|32|Eastern Plaguelands")
    elif fault == "phase-location":
        location = "Before the Shattering: " + location
    elif fault == "multiple-coordinates":
        location += "{{Coords|50|35|Western Plaguelands}}"
    elif fault == "conditional-location":
        location = "{{Classic only|" + location + "}}"
    name = "Another Dumah" if fault == "wrong-name" else "Nathaniel Dumah"
    source = ("{{Npcbox\n | name = " + name + "\n | faction = Neutral\n | aggro = {{Aggro|1|1}}"
              "\n | affiliation = [[Argent Crusade]]\n | location = " + location + "\n}}__NOTOC__")
    if fault == "duplicate-location":
        source = source.replace("\n}}", "\n | location = " + LOCATION + "\n}}")
    if fault == "conditional-owner":
        source = "{{Classic only|" + source + "}}"
    source += "\n\n{{Elinks-NPC|11616}}"
    raw = previous.store.put_raw(source.encode())
    cap = normalize_wikitext(source, identity=SourceIdentity(wiki_id="warcraft-en", page_id=116187,
        canonical_title="Nathaniel Dumah", canonical_url="https://warcraft.wiki.gg/wiki/Nathaniel_Dumah",
        revision_id=6572996), raw_object_hash=raw)
    previous.store.put_capture(cap)
    library = CaptureLibrary(previous.store, SourceView(capture_digests=(*previous.source_view.capture_digests, cap.digest)))
    offered, npc_ids = [], []
    coordinate = None
    for doc, capture in library._captures.items():
        for field in capture.fields:
            if field.text:
                units = library.read(doc, selection="field:" + field.id)["units"]
                offered.extend(unit["evidence_id"] for unit in units)
                if field.group.casefold() == "elinks-npc":
                    npc_ids.extend(unit["evidence_id"] for unit in units)
                if typed and field.group.casefold() == "npcbox" and field.name == "location":
                    coordinate = units[0]["evidence_id"]
        if not typed and capture.digest == cap.digest:
            block = next(block for block in capture.blocks if "Npcbox" in block.text)
            units = library.read(doc, selection=block.id, start=1 if fault == "partial" else 0)["units"]
            offered.extend(unit["evidence_id"] for unit in units)
            coordinate = units[0]["evidence_id"]
    candidate = observation(observe_quests(library, offered)[0])
    candidate.giver_name = "Nathaniel Dumah"
    candidate.npc_id = 11616
    candidate.coordinate_evidence_id = coordinate
    candidate.giver_evidence_ids.extend(npc_ids)
    return library, offered, candidate


@pytest.mark.parametrize("typed", [False, True])
def test_original_npcbox_coords_location_resolves_observed_map(tmp_path: Path, typed: bool):
    library, offered, candidate = npc_location(tmp_path, typed=typed)
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                               offered_evidence_ids=offered, depiction_key="standing")
    assert result.status == "resolved" and result.target is not None
    assert (result.target.ui_map_id, result.target.x, result.target.y) == (22, .48, .32)
    assert result.target.quest_id == 27000 and result.target.npc_id == 11616
    assert candidate.coordinate_evidence_id in result.evidence_ids


@pytest.mark.parametrize("typed", [False, True])
@pytest.mark.parametrize("fault", ["wrong-map", "wrong-name", "partial", "duplicate-location",
                                  "phase-location", "multiple-coordinates", "conditional-location", "conditional-owner"])
def test_npcbox_location_does_not_accept_ambiguous_or_scoped_coordinates(tmp_path: Path, typed: bool, fault: str):
    library, offered, candidate = npc_location(tmp_path, typed=typed, fault=fault)
    if typed and fault == "partial":
        row = library.record(candidate.coordinate_evidence_id)
        units = library.read(row["document_id"], selection="field:" + row["field_id"], start=1)["units"]
        candidate.coordinate_evidence_id = units[0]["evidence_id"]
        offered.append(candidate.coordinate_evidence_id)
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                               offered_evidence_ids=offered, depiction_key="standing")
    assert result.status == "gap" and result.target is None


@pytest.mark.parametrize("fault", ["derived", "unoffered", "rejected-scope"])
def test_npcbox_location_retains_original_evidence_and_scope_requirements(tmp_path: Path, fault: str):
    library, offered, candidate = npc_location(tmp_path)
    if fault == "derived":
        library._records[candidate.coordinate_evidence_id]["source_provenance"] = "legacy_derived_parser_observation"
    elif fault == "unoffered":
        offered.remove(candidate.coordinate_evidence_id)
    if fault in {"derived", "unoffered"}:
        with pytest.raises(ValueError, match="original|offered"):
            resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                              offered_evidence_ids=offered, depiction_key="standing")
    else:
        result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
            offered_evidence_ids=offered, depiction_key="standing",
            rejected_scope_evidence_ids=[candidate.coordinate_evidence_id])
        assert result.status == "gap" and result.target is None
