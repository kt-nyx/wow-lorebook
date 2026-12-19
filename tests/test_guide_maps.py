from __future__ import annotations

import csv
import io
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_guide_stories import quest_library

from pipeline.research.guide_maps import (
    GiverCoordinates,
    MapCatalog,
    parse_wowhead_mapper,
    resolve_giver_map,
)
from pipeline.research.guide_stories import observe_quests

ROOT = Path(__file__).resolve().parents[1]


def qualified_catalog() -> MapCatalog:
    root = ROOT / "pipeline/data/maps"
    return MapCatalog.load(root / "catalog-12.1.5.70961.json", root / "UiMap-12.1.5.70961.csv")


def observation(quest) -> GiverCoordinates:
    return GiverCoordinates(destination_id="warden-camp", giver_name="Warden Lysa", quest_id=quest.quest_id,
        giver_evidence_ids=[*quest.giver_evidence_ids, *quest.field_evidence["id"]],
        coordinate_evidence_id=quest.giver_evidence_ids[0], coordinate_role="giver", faction=quest.faction,
        faction_evidence_ids=quest.faction_evidence_ids, map_identity={"name": "Western Plaguelands",
            "parent_ui_map_id": 13, "map_type": "Zone", "incarnation": "standing-retail-region",
            "depiction_key": "standing", "scope_evidence_ids": quest.field_evidence["description"]})


def test_real_qualified_map_catalog_uses_normal_retail_not_adventure_duplicate(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path)
    quest = observe_quests(library, offered)[0]
    result = resolve_giver_map(observation(quest), catalog=qualified_catalog(), library=library,
                               offered_evidence_ids=offered, depiction_key="standing")
    assert result.status == "resolved" and result.target.ui_map_id == 22
    assert result.target.x == .35 and result.target.y == .62
    assert result.catalog_build == "12.1.5.70961"
    assert result.target.quest_id == 101


@pytest.mark.parametrize("fault", ["objective", "unknown-role", "unknown-faction", "no-faction-proof", "legacy-area",
                                  "wrong-parent", "adventure-map", "wrong-type", "wrong-id", "wrong-depiction",
                                  "no-scope", "wrong-giver", "wrong-quest-id", "invented-npc-id", "unread", "rejected"])
def test_map_resolution_rejects_wrong_role_identity_scope_and_proof(tmp_path: Path, fault: str) -> None:
    library, offered = quest_library(tmp_path)
    candidate = observation(observe_quests(library, offered)[0])
    rejected = []
    if fault == "objective":
        candidate.coordinate_role = "objective"
    elif fault == "unknown-role":
        candidate.coordinate_role = "unknown"
    elif fault == "unknown-faction":
        candidate.faction = "unknown"
    elif fault == "no-faction-proof":
        candidate.faction_evidence_ids = []
    elif fault == "legacy-area":
        candidate.map_identity.id_namespace = "legacy_area"
    elif fault == "wrong-parent":
        candidate.map_identity.parent_ui_map_id = 12
    elif fault == "adventure-map":
        candidate.map_identity.ui_map_id = 1249
    elif fault == "wrong-type":
        candidate.map_identity.map_type = "Dungeon"
    elif fault == "wrong-id":
        candidate.map_identity.ui_map_id = 153
    elif fault == "wrong-depiction":
        candidate.map_identity.depiction_key = "later"
    elif fault == "no-scope":
        candidate.map_identity.scope_evidence_ids = []
    elif fault == "wrong-giver":
        candidate.giver_name = "Another Warden"
    elif fault == "wrong-quest-id":
        candidate.quest_id = 999
    elif fault == "invented-npc-id":
        candidate.npc_id = 999
    elif fault == "unread":
        offered.remove(candidate.coordinate_evidence_id)
    else:
        rejected = candidate.map_identity.scope_evidence_ids
    if fault == "unread":
        with pytest.raises(ValueError, match="not actually offered"):
            resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                              offered_evidence_ids=offered, depiction_key="standing")
    else:
        result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                                  offered_evidence_ids=offered, depiction_key="standing", rejected_scope_evidence_ids=rejected)
        assert result.status == "gap" and result.target is None


@pytest.mark.parametrize("location", ["{{Co|135|62|Western Plaguelands}}", "{{Co|35|62|Eastern Kingdoms}}",
                                    "{{Co|35|62}}", "{{Co|NaN|62|Western Plaguelands}}", "Somewhere nearby"])
def test_coordinate_map_space_scale_and_unknowns_are_not_guessed(tmp_path: Path, location: str) -> None:
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Call", "side": "Both",
                                               "start": "[[Warden Lysa]] " + location}])
    result = resolve_giver_map(observation(observe_quests(library, offered)[0]), catalog=qualified_catalog(),
                               library=library, offered_evidence_ids=offered, depiction_key="standing")
    assert result.status == "gap" and result.target is None


def test_catalog_has_no_silent_build_or_row_substitution(tmp_path: Path) -> None:
    root = ROOT / "pipeline/data/maps"
    csv_path = root / "UiMap-12.1.5.70961.csv"
    changed = tmp_path / "changed.csv"
    changed.write_bytes(csv_path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="qualified Retail"):
        MapCatalog.load(root / "catalog-12.1.5.70961.json", changed)
    with pytest.raises(ValueError, match="qualified Retail"):
        MapCatalog.load(root / "catalog-12.1.5.70961.json", csv_path, expected_build="12.0.7.68275")


def synthetic_catalog(*, ambiguous: bool = False) -> MapCatalog:
    rows = [{"ui_map_id": 13, "name": "Continent", "parent_ui_map_id": 0, "map_type": "Continent", "map_type_value": 2,
             "map_system": "World", "map_system_value": 0},
            {"ui_map_id": 22, "name": "Western Plaguelands", "parent_ui_map_id": 13, "map_type": "Zone", "map_type_value": 3,
             "map_system": "World", "map_system_value": 0}]
    if ambiguous:
        rows.append({**rows[-1], "ui_map_id": 23})
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Name_lang", "ParentUiMapID", "Type", "System"])
    writer.writerows((row["ui_map_id"], row["name"], row["parent_ui_map_id"], row["map_type_value"], row["map_system_value"]) for row in rows)
    raw = output.getvalue().encode()
    return MapCatalog({"schema_version": "retained_uimap_catalog.v1", "client_product": "wow", "client_build": "fixture",
                       "locale": "enUS", "source_sha256": sha256(raw).hexdigest(), "maps": rows}, expected_build="fixture", source_bytes=raw)


def test_duplicate_name_parent_type_requires_an_explicit_unique_match(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path)
    candidate = observation(observe_quests(library, offered)[0])
    catalog = synthetic_catalog(ambiguous=True)
    result = resolve_giver_map(candidate, catalog=catalog, library=library, offered_evidence_ids=offered, depiction_key="standing")
    assert result.status == "gap" and "ambiguous" in result.gaps[-1]
    candidate.map_identity.ui_map_id = 22
    assert resolve_giver_map(candidate, catalog=catalog, library=library,
                              offered_evidence_ids=offered, depiction_key="standing").status == "gap"
    candidate.map_identity.allowed_ui_map_ids = [22]
    assert resolve_giver_map(candidate, catalog=catalog, library=library,
                              offered_evidence_ids=offered, depiction_key="standing").status == "resolved"


def test_name_only_map_identity_is_not_a_supported_request() -> None:
    with pytest.raises(ValidationError):
        from pipeline.research.guide_maps import MapIdentity
        MapIdentity.model_validate({"name": "Scholomance"})


def test_shared_quest_has_source_bound_faction_specific_start_locations(tmp_path: Path) -> None:
    source = "Alliance: [[Warden Lysa]] {{Co|35|62|Western Plaguelands}}; Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}"
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Common Danger", "side": "Both", "start": source}])
    quest = observe_quests(library, offered)[0]
    full = library.record(quest.giver_evidence_ids[0])
    for faction, giver, start, size, expected_x in [("alliance", "Warden Lysa", 0, source.index(";"), .35),
                                                 ("horde", "Warden Varo", source.index(";") + 1, len(source), .45)]:
        result = library.read(full["document_id"], selection=f"field:{full['field_id']}", start=start, max_chars=size)
        eid = result["units"][0]["evidence_id"]
        candidate = observation(quest).model_copy(update={"faction": faction, "giver_name": giver,
            "coordinate_evidence_id": eid, "giver_evidence_ids": [eid, *quest.field_evidence["id"]], "route_scope_evidence_ids": [eid]})
        resolution = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                                        offered_evidence_ids=offered + [eid], depiction_key="standing")
        assert resolution.status == "resolved" and resolution.target.x == expected_x
        candidate.route_scope_evidence_ids = []
        assert resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                                  offered_evidence_ids=offered + [eid], depiction_key="standing").status == "gap"


def retained_mapper(raw: bytes | None = None):
    raw = raw or (ROOT / "artifacts/guide-implementation/stage3/story-probe/coordinate-provider-probe/wowhead-npc-page.html").read_bytes()
    return parse_wowhead_mapper(raw, source_url="https://www.wowhead.com/npc=44454/field-agent-kaartish",
        expected_sha256=sha256(raw).hexdigest(), npc_id=44454, observed_utc="2026-11-20T00:00:00Z")


def test_actual_retained_live_mapper_qualifies_explicit_uimap_not_provider_key() -> None:
    snapshot = retained_mapper()
    assert snapshot.name == "Field Agent Kaartish" and snapshot.live_version == "12.1.5"
    import json
    data = json.loads(snapshot.mapper_json)
    assert data["28"][0]["uiMapId"] == 22 and data["28"][0]["coords"] == [[49.2, 54.8]]
    assert snapshot.raw_bytes.decode("utf-8")[snapshot.json_start:snapshot.json_stop] == snapshot.mapper_json


@pytest.mark.parametrize("fault", ["wrong-id", "classic", "changed-bytes"])
def test_mapper_source_identity_live_scope_and_bytes_are_required(fault: str) -> None:
    snapshot = retained_mapper()
    raw, npc_id = snapshot.raw_bytes, snapshot.npc_id
    if fault == "wrong-id":
        npc_id = 999
    elif fault == "classic":
        raw = raw.replace(b'"dataEnv":"Live","dataTree":"Retail"', b'"dataEnv":"Classic","dataTree":"Classic"')
    else:
        raw += b"changed"
    with pytest.raises(ValueError):
        parse_wowhead_mapper(raw, source_url=snapshot.source_url, expected_sha256=snapshot.raw_sha256 if fault == "changed-bytes"
                            else sha256(raw).hexdigest(), npc_id=npc_id, observed_utc=snapshot.observed_utc)


def actual_giver_binding(*, raw_identity: bool = False):
    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceView

    root = ROOT / "artifacts/guide-implementation/stage3/story-probe"
    store = CaptureStore(root / "sources-expanded/objects")
    view = SourceView.model_validate_json((root / "source-view-expanded.json").read_bytes())
    library = CaptureLibrary(store, view)
    offered, npc_evidence = [], []
    for doc, cap in library._captures.items():
        for field in cap.fields:
            if ((cap.identity.canonical_title == "A New Era for the Plaguelands" and field.group.strip().casefold() == "questbox")
                    or (cap.identity.canonical_title == "Field Agent Kaartish" and field.group.strip().casefold() == "elinks-npc")):
                units = library.read(doc, selection=f"field:{field.id}")["units"]
                offered.extend(unit["evidence_id"] for unit in units)
                if field.group.strip().casefold() == "elinks-npc":
                    if raw_identity:
                        parent = library._field_units[doc][field.id]["parent_block_id"]
                        raw_units = library.read(doc, selection=parent)["units"]
                        npc_evidence.extend(unit["evidence_id"] for unit in raw_units)
                        offered.extend(unit["evidence_id"] for unit in raw_units)
                        offered = [eid for eid in offered if eid not in {unit["evidence_id"] for unit in units}]
                    else:
                        npc_evidence.extend(unit["evidence_id"] for unit in units)
    quest = observe_quests(library, offered)[0]
    assert quest.quest_id == 26999 and quest.faction == "shared"
    candidate = GiverCoordinates(destination_id="field-agent-kaartish", giver_name="Field Agent Kaartish", npc_id=44454,
        quest_id=26999, giver_evidence_ids=quest.giver_evidence_ids + quest.field_evidence["id"] + npc_evidence,
        coordinate_role="giver", faction="shared", faction_evidence_ids=quest.faction_evidence_ids,
        map_identity={"name": "Western Plaguelands", "parent_ui_map_id": 13, "map_type": "Zone",
            "incarnation": "standing-retail-quest", "depiction_key": "standing", "scope_evidence_ids": quest.field_evidence["category"]})
    return library, offered, candidate


@pytest.mark.parametrize("fault", [None, "multiple", "legacy-only", "phase"])
@pytest.mark.parametrize("raw_identity", [False, True])
def test_actual_giver_source_and_mapper_binding_or_explicit_gap(fault: str | None, raw_identity: bool) -> None:
    library, offered, candidate = actual_giver_binding(raw_identity=raw_identity)
    snapshot = retained_mapper()
    raw = snapshot.raw_bytes
    if fault == "multiple":
        raw = raw.replace(b'"count":1,"coords":[[49.2,54.8]]', b'"count":2,"coords":[[49.2,54.8],[50,55]]')
    elif fault == "legacy-only":
        raw = raw.replace(b'"uiMapId":22,', b'')
    elif fault == "phase":
        raw = raw.replace(b'"uiMapId":22,', b'"uiMapId":22,"phase":"later",')
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library, offered_evidence_ids=offered,
                              depiction_key="standing", external_mapper=retained_mapper(raw))
    if fault:
        assert result.status == "gap" and result.target is None
    else:
        assert result.status == "resolved" and result.target.ui_map_id == 22
        assert result.target.x == pytest.approx(.492) and result.target.y == pytest.approx(.548)
        assert result.coordinate_provenance["provider_map_key"] == "28"
        assert result.coordinate_provenance["explicit_ui_map_id"] == 22
        assert result.coordinate_provenance["raw_sha256"] == snapshot.raw_sha256


def test_instance_floor_requires_current_incarnation_set(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Call", "side": "Both",
        "start": "[[Warden Lysa]] {{Co|35|62|Scholomance}}"}])
    candidate = observation(observe_quests(library, offered)[0])
    candidate.map_identity.name = "Scholomance"
    candidate.map_identity.parent_ui_map_id = 22
    candidate.map_identity.map_type = "Dungeon"
    assert resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                              offered_evidence_ids=offered, depiction_key="standing").status == "gap"
    candidate.map_identity.allowed_ui_map_ids = [476, 477, 478, 479]
    candidate.map_identity.ui_map_id = 476
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                              offered_evidence_ids=offered, depiction_key="standing")
    assert result.status == "resolved" and result.target.ui_map_id == 476
    candidate.map_identity.ui_map_id = 306
    assert resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                              offered_evidence_ids=offered, depiction_key="standing").status == "gap"


def test_npc_affiliation_is_not_a_shared_quests_route_eligibility(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Call", "side": "Both",
        "description": "Warden Lysa belongs to the Alliance."}])
    quest = observe_quests(library, offered)[0]
    candidate = observation(quest).model_copy(update={"faction": "alliance", "route_scope_evidence_ids": quest.field_evidence["description"]})
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
                              offered_evidence_ids=offered, depiction_key="standing")
    assert result.status == "gap" and result.target is None


def test_catalog_labels_cannot_disagree_with_numeric_client_data() -> None:
    import json
    root = ROOT / "pipeline/data/maps"
    payload = json.loads((root / "catalog-12.1.5.70961.json").read_text(encoding="utf-8"))
    payload["maps"][0]["map_system"] = "Adventure"
    with pytest.raises(ValueError, match="numeric enums"):
        MapCatalog(payload, expected_build="12.1.5.70961", source_bytes=(root / "UiMap-12.1.5.70961.csv").read_bytes())
