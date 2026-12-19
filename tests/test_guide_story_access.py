"""A story's opening and its evidenced item-acquisition contact stay distinct."""

from __future__ import annotations

import csv
import io
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_stories import payload_for, quest_library

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import SourceIdentity, SourceView
from pipeline.research.guide_entries import entry_map_source_packet
from pipeline.research.guide_maps import GiverCoordinates, MapCatalog, resolve_giver_map
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    bind_story_access_map,
    entry_access_quest,
    observe_quests,
    story_family_id,
    story_invitations,
    validate_story_decisions,
)
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.stage import _offered


def access_catalog() -> MapCatalog:
    rows = [{"ui_map_id": 11, "name": "Test Continent", "parent_ui_map_id": 0,
             "map_type": "Continent", "map_type_value": 2, "map_system": "World", "map_system_value": 0},
            {"ui_map_id": 22, "name": "Harbor March", "parent_ui_map_id": 11,
             "map_type": "Zone", "map_type_value": 3, "map_system": "World", "map_system_value": 0},
            {"ui_map_id": 33, "name": "Neighbor Vale", "parent_ui_map_id": 11,
             "map_type": "Zone", "map_type_value": 3, "map_system": "World", "map_system_value": 0}]
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Name_lang", "ParentUiMapID", "Type", "System"])
    writer.writerows((row["ui_map_id"], row["name"], row["parent_ui_map_id"], row["map_type_value"], row["map_system_value"])
                    for row in rows)
    raw = output.getvalue().encode()
    return MapCatalog({"schema_version": "retained_uimap_catalog.v1", "client_product": "wow", "client_build": "fixture",
        "locale": "enUS", "source_sha256": sha256(raw).hexdigest(), "maps": rows}, expected_build="fixture", source_bytes=raw)


def letter_access(tmp_path, *, contact_zone="Harbor March", item_link="Courier Notice",
                  access_faction="Alliance", gate_faction="Alliance", access_previous="[[Supply Audit]]"):
    library, _ = quest_library(tmp_path, [
        dict(id=101, title="Harbor Appeal", side="Alliance", category="Harbor March", start="[[Sealed Instructions]]",
             previous="[[Courier Notice]]", description="The archivist asks for help preserving the harbor's oldest records."),
        dict(id=102, title="Courier Notice", side=access_faction, category=contact_zone,
             start="[[Courier Mira]] {{Co|35|62|" + contact_zone + "}}", previous=access_previous,
             rewards="[[Sealed Instructions]]", description="A letter from the archivist awaits you. Collect [[Sealed Instructions]] to hear her appeal."),
        dict(id=103, title="Supply Audit", side=gate_faction, category="Neighbor Vale",
             start="[[Quartermaster Velan]] {{Co|45|60|Neighbor Vale}}", previous="None",
             description="Count the quartermaster's rope and flour before the next supply shipment."),
    ])
    item_source = "Sealed Instructions is a letter obtained from [[" + item_link + "]]. The letter begins [[Harbor Appeal]]."
    store = library.store
    raw_hash = store.put_raw(item_source.encode())
    capture = normalize_wikitext(item_source, identity=SourceIdentity(wiki_id="warcraft-en", page_id=4000,
        canonical_title="Sealed Instructions", canonical_url="https://warcraft.wiki.gg/wiki/Sealed_Instructions",
        revision_id=5000), raw_object_hash=raw_hash)
    store.put_capture(capture)
    library = CaptureLibrary(store, SourceView(capture_digests=(*library.source_view.capture_digests, capture.digest)))
    offered = set()
    for document, cap in library._captures.items():
        for field in cap.fields:
            if field.text:
                offered.update(unit["evidence_id"] for unit in library.read(document, selection="field:" + field.id)["units"])
        offered.update(unit["evidence_id"] for unit in library.read(document, max_chars=6000)["units"])
    quests = observe_quests(library, offered)
    narrative, access, gate = (next(q for q in quests if q.quest_id == ident) for ident in [101, 102, 103])
    item_doc = next(doc for doc, header in library.documents.items() if header["name"] == "Sealed Instructions")
    item_ids = [unit["evidence_id"] for unit in library.read(item_doc, max_chars=6000)["units"]]
    source_proof = [*narrative.giver_evidence_ids, *narrative.field_evidence["previous"],
        *access.field_evidence["description"], *access.field_evidence["rewards"], *item_ids]
    raw = payload_for(quests, members=[narrative.key])
    entry = raw["groups"][0]["entries"][0]
    entry.update(giver_name="Courier Mira", faction="alliance", faction_evidence_ids=narrative.faction_evidence_ids,
        principal_evidence_ids=narrative.field_evidence["description"],
        safe_surface_evidence_ids=[*narrative.field_evidence["description"], *access.field_evidence["description"]],
        prerequisite_dispositions=[dict(target_url=access.wiki_url, disposition="mandatory", story_relation="access_only",
            evidence_ids=source_proof, reason="The original item is acquired through the courier's offer, not a preceding chapter of the appeal.")],
        access_anchor=dict(kind="item_acquisition", acquisition_quest_key=access.key, item_document_id=item_doc,
            item_name="Sealed Instructions", evidence_ids=source_proof, scope_evidence_ids=source_proof,
            prerequisite_dispositions=[dict(target_url=gate.wiki_url, disposition="mandatory", story_relation="external",
                evidence_ids=[*access.field_evidence["previous"], *gate.field_evidence["description"], *gate.faction_evidence_ids],
                reason="The original prerequisite is a separate provisioning account; it remains a condition of collecting the letter.")],
            reason="The letter contains the substantive appeal; the courier's original offer is the evidenced place to acquire it."))
    return SimpleNamespace(library=library, offered=offered, quests=quests, narrative=narrative,
        access=access, gate=gate, item_doc=item_doc, item_ids=item_ids,
        payload=StoryDecisionPayload.model_validate(raw), contact_zone=contact_zone)


def validate(case, payload=None, *, offered=None):
    validate_story_decisions(payload or case.payload, quests=case.quests, library=case.library,
        offered_evidence_ids=case.offered if offered is None else offered, subject_page_id="zone-harbor-march")


def mapped_access(case, *, quest_id=102):
    candidate = GiverCoordinates(destination_id="courier-desk", giver_name="Courier Mira", quest_id=quest_id,
        giver_evidence_ids=[*case.access.giver_evidence_ids, *case.access.field_evidence["id"]],
        coordinate_evidence_id=case.access.giver_evidence_ids[0], coordinate_role="giver", faction=case.access.faction,
        faction_evidence_ids=case.access.faction_evidence_ids,
        map_identity=dict(name=case.contact_zone, parent_ui_map_id=11, map_type="Zone", incarnation="standing",
            depiction_key="standing", scope_evidence_ids=case.access.field_evidence["description"]))
    resolution = resolve_giver_map(candidate, catalog=access_catalog(), library=case.library,
        offered_evidence_ids=case.offered, depiction_key="standing")
    assert resolution.status == "resolved", resolution.gaps
    return resolution


def bind(case, resolution=None, *, payload=None, offered=None):
    group = (payload or case.payload).groups[0]
    return bind_story_access_map(resolution or mapped_access(case), entry=group.entries[0], group=group,
        quests=case.quests, library=case.library, offered_evidence_ids=case.offered if offered is None else offered)


def test_named_letter_access_preserves_story_and_original_conditions(tmp_path):
    case = letter_access(tmp_path)
    before = [q.model_dump(mode="json") for q in case.quests]
    validate(case)
    entry = case.payload.groups[0].entries[0]
    assert entry_access_quest(entry, case.quests) == case.access
    resolution = bind(case)
    assert resolution.story_access
    retained = resolution.story_access["item_access"]["prerequisite_dispositions"][0]
    assert retained["disposition"] == "mandatory" and retained["target_url"] == case.gate.wiki_url
    assert set(case.access.field_evidence["previous"] + case.gate.field_evidence["description"]) <= set(retained["evidence_ids"])
    assert resolution.story_access["narrative_conditions"][0]["story_relation"] == "access_only"
    assert resolution.target.quest_id == 102 and resolution.entry_document_id == case.access.document_id
    key = story_family_id("zone-harbor-march", case.narrative) + "-" + entry.route_key
    cards, gaps = story_invitations(case.payload, zone_id="zone-harbor-march", quests=case.quests, maps={key: resolution})
    assert not gaps and len(cards) == 1
    assert cards[0].entry_ref == case.narrative.key and cards[0].map_target.quest_id == 102
    assert cards[0].giver_name == "Courier Mira"
    assert [q.model_dump(mode="json") for q in case.quests] == before
    assert entry.access_anchor.prerequisite_dispositions[0].disposition == "mandatory"
    assert case.access.relations[0].targets == [case.gate.wiki_url]


def test_item_access_keeps_an_optional_map_quest_id_absent(tmp_path):
    case = letter_access(tmp_path)
    validate(case)
    physical = mapped_access(case, quest_id=None)
    assert physical.target.quest_id is None
    bound = bind(case, physical)
    entry = case.payload.groups[0].entries[0]
    key = story_family_id("zone-harbor-march", case.narrative) + "-" + entry.route_key
    cards, gaps = story_invitations(case.payload, zone_id="zone-harbor-march", quests=case.quests, maps={key: bound})
    assert not gaps and len(cards) == 1
    assert cards[0].map_target.quest_id is None and cards[0].entry_ref == case.narrative.key
    assert bound.story_access["acquisition_quest_key"] == case.access.key


@pytest.mark.parametrize("fault", ["same-story", "unknown", "unread-gate", "wrong-gate-proof", "wrong-item",
                                  "wrong-item-document", "wrong-contact", "wrong-faction", "missing-access-proof"])
def test_item_access_cannot_erase_or_guess_actual_requirements(tmp_path, fault):
    case = letter_access(tmp_path)
    payload, offered = deepcopy(case.payload), set(case.offered)
    entry = payload.groups[0].entries[0]
    condition = entry.access_anchor.prerequisite_dispositions[0]
    if fault == "same-story":
        condition.story_relation = "same_story"
    elif fault == "unknown":
        condition.story_relation = "unknown"
    elif fault == "unread-gate":
        offered.remove(case.gate.field_evidence["description"][0])
    elif fault == "wrong-gate-proof":
        condition.evidence_ids = [*case.access.field_evidence["previous"], *case.narrative.field_evidence["description"]]
    elif fault == "wrong-item":
        entry.access_anchor.item_name = "Another Letter"
    elif fault == "wrong-item-document":
        entry.access_anchor.item_document_id = case.gate.document_id
    elif fault == "wrong-contact":
        entry.giver_name = "Quartermaster Velan"
    elif fault == "wrong-faction":
        entry.faction = "horde"
    else:
        entry.access_anchor.prerequisite_dispositions = []
    with pytest.raises(ValueError):
        validate(case, payload, offered=offered)


def test_read_item_original_must_bind_the_actual_acquisition_offer(tmp_path):
    case = letter_access(tmp_path, item_link="Supply Audit")
    with pytest.raises(ValueError):
        validate(case)


@pytest.mark.parametrize("fault", ["quest", "document", "giver", "unread-item"])
def test_access_map_binding_rechecks_identity_and_original_proof(tmp_path, fault):
    case = letter_access(tmp_path)
    resolution, offered = mapped_access(case), set(case.offered)
    if fault == "quest":
        resolution.target.quest_id = 101
    elif fault == "document":
        resolution.entry_document_id = case.narrative.document_id
    elif fault == "giver":
        resolution.giver_name = "Another Courier"
    else:
        offered.difference_update(case.item_ids)
    with pytest.raises(ValueError):
        bind(case, resolution, offered=offered)


def test_unbound_or_mismatched_access_resolution_cannot_publish_an_invitation(tmp_path):
    case = letter_access(tmp_path)
    entry = case.payload.groups[0].entries[0]
    key = story_family_id("zone-harbor-march", case.narrative) + "-" + entry.route_key
    cards, gaps = story_invitations(case.payload, zone_id="zone-harbor-march", quests=case.quests,
        maps={key: mapped_access(case)})
    assert not cards and gaps
    resolution = bind(case)
    changed = deepcopy(case.payload)
    changed.groups[0].entries[0].access_anchor.acquisition_quest_key = case.gate.key
    cards, gaps = story_invitations(changed, zone_id="zone-harbor-march", quests=case.quests, maps={key: resolution})
    assert not cards and gaps


def test_neighboring_start_uses_its_own_qualified_map_not_the_story_zone(tmp_path):
    case = letter_access(tmp_path, contact_zone="Neighbor Vale")
    validate(case)
    resolution = bind(case)
    assert resolution.target.ui_map_id == 33
    assert resolution.target.x == .35 and resolution.target.y == .62


def test_map_packet_retains_story_item_acquisition_and_mandatory_gate_originals(tmp_path):
    case = letter_access(tmp_path, contact_zone="Neighbor Vale")
    entry = case.payload.groups[0].entries[0]
    before = case.payload.model_dump(mode="json")
    route = story_family_id("zone-harbor-march", case.narrative) + "-" + entry.route_key
    catalog = access_catalog()
    kwargs = dict(library=case.library, body=dict(subject=dict(id="zone-harbor-march", name="Harbor March")),
        principals={route: entry}, quests=case.quests, questions=[], projection_lineage=[],
        qualified_map_candidates=catalog.rows, catalog_build=catalog.build, max_chars=180_000)
    packet = entry_map_source_packet(**kwargs, offered_evidence_ids=case.offered)
    assert {quest["key"] for quest in packet["quest_observations"]} == {"quest-101", "quest-102", "quest-103"}
    assert {eid for quest in case.quests for eid in quest.evidence_ids} | set(case.item_ids) <= _offered(packet)[0]
    assert packet["principal_routes"][0]["entry"]["access_anchor"] == entry.access_anchor.model_dump(mode="json")
    assert packet["qualified_map_candidates"] == catalog.rows
    assert case.payload.model_dump(mode="json") == before
    with pytest.raises(ValueError, match="unread"):
        entry_map_source_packet(**kwargs, offered_evidence_ids=case.offered - set(case.gate.field_evidence["description"]))


def test_shared_physical_offer_keeps_the_narrower_story_audience(tmp_path):
    case = letter_access(tmp_path, access_faction="Both", gate_faction="Both")
    validate(case)
    physical = mapped_access(case)
    assert physical.faction == "shared"
    bound = bind(case, physical)
    assert bound.faction == "alliance" and bound.story_access["access_source_faction"] == "shared"
    entry = case.payload.groups[0].entries[0]
    key = story_family_id("zone-harbor-march", case.narrative) + "-" + entry.route_key
    cards, gaps = story_invitations(case.payload, zone_id="zone-harbor-march", quests=case.quests, maps={key: bound})
    assert not gaps and len(cards) == 1 and cards[0].faction == "alliance"
    assert physical.faction == "shared"


def test_incompatible_original_gate_faction_cannot_be_assumed_available(tmp_path):
    case = letter_access(tmp_path, access_faction="Both", gate_faction="Horde")
    with pytest.raises(ValueError, match="faction"):
        validate(case)


def test_item_without_supported_acquisition_route_stays_unresolved(tmp_path):
    case = letter_access(tmp_path)
    payload = deepcopy(case.payload)
    entry = payload.groups[0].entries[0]
    entry.access_anchor = None
    with pytest.raises(ValueError):
        validate(case, payload)
    entry.kind = "unresolved"
    entry.prerequisite_dispositions = []
    validate(case, payload)
    cards, _ = story_invitations(payload, zone_id="zone-harbor-march", quests=case.quests, maps={})
    assert not cards


def test_direct_offer_keeps_previous_map_and_entry_behavior(tmp_path):
    library, offered = quest_library(tmp_path, [dict(id=201, title="A Direct Appeal", side="Both", previous="None",
        start="[[Warden Lysa]] {{Co|35|62|Harbor March}}")])
    quests = observe_quests(library, offered)
    payload = StoryDecisionPayload.model_validate(payload_for(quests))
    quest, entry, group = quests[0], payload.groups[0].entries[0], payload.groups[0]
    assert entry.access_anchor is None and entry_access_quest(entry, quests) == quest
    validate_story_decisions(payload, quests=quests, library=library, offered_evidence_ids=offered)
    candidate = GiverCoordinates(destination_id="warden-desk", giver_name="Warden Lysa", quest_id=201,
        giver_evidence_ids=[*quest.giver_evidence_ids, *quest.field_evidence["id"]], coordinate_evidence_id=quest.giver_evidence_ids[0],
        coordinate_role="giver", faction="shared", faction_evidence_ids=quest.faction_evidence_ids,
        map_identity=dict(name="Harbor March", parent_ui_map_id=11, map_type="Zone", incarnation="standing",
            depiction_key="standing", scope_evidence_ids=quest.field_evidence["description"]))
    resolution = resolve_giver_map(candidate, catalog=access_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing")
    assert resolution.status == "resolved"
    bound = bind_story_access_map(resolution, entry=entry, group=group, quests=quests, library=library, offered_evidence_ids=offered)
    assert bound.model_dump(mode="json") == resolution.model_dump(mode="json")
    key = story_family_id("zone-harbor-march", quest) + "-" + entry.route_key
    cards, gaps = story_invitations(payload, zone_id="zone-harbor-march", quests=quests, maps={key: bound})
    assert not gaps and cards[0].entry_ref == quest.key and cards[0].map_target.quest_id == 201


def test_direct_npc_opening_retains_a_known_external_gate_without_an_item_anchor(tmp_path):
    library, offered = quest_library(tmp_path, [
        dict(id=201, title="Harbor Appeal", side="Both", previous="[[Supply Audit]]",
             start="[[Warden Lysa]] {{Co|35|62|Harbor March}}",
             description="The warden asks for help preserving the harbor's oldest records."),
        dict(id=202, title="Supply Audit", side="Both", previous="None",
             start="[[Quartermaster Velan]] {{Co|45|60|Neighbor Vale}}",
             description="Count the quartermaster's rope and flour before the next supply shipment."),
    ])
    quests = observe_quests(library, offered)
    quest, gate = (next(q for q in quests if q.quest_id == ident) for ident in [201, 202])
    raw = payload_for(quests, members=[quest.key])
    raw["groups"][0]["entries"][0].update(giver_name="Warden Lysa", prerequisite_dispositions=[dict(
        target_url=gate.wiki_url, disposition="mandatory", story_relation="external",
        evidence_ids=[*quest.field_evidence["previous"], *gate.field_evidence["description"], *gate.faction_evidence_ids],
        reason="The original required supply audit concerns provisioning, not the warden's appeal about the old records.")])
    payload = StoryDecisionPayload.model_validate(raw)
    validate_story_decisions(payload, quests=quests, library=library, offered_evidence_ids=offered)
    group, entry = payload.groups[0], payload.groups[0].entries[0]
    assert entry.access_anchor is None and entry_access_quest(entry, quests) == quest
    candidate = GiverCoordinates(destination_id="warden-desk", giver_name="Warden Lysa", quest_id=201,
        giver_evidence_ids=[*quest.giver_evidence_ids, *quest.field_evidence["id"]], coordinate_evidence_id=quest.giver_evidence_ids[0],
        coordinate_role="giver", faction="shared", faction_evidence_ids=quest.faction_evidence_ids,
        map_identity=dict(name="Harbor March", parent_ui_map_id=11, map_type="Zone", incarnation="standing",
            depiction_key="standing", scope_evidence_ids=quest.field_evidence["description"]))
    resolution = resolve_giver_map(candidate, catalog=access_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing")
    assert resolution.status == "resolved"
    bound = bind_story_access_map(resolution, entry=entry, group=group, quests=quests, library=library, offered_evidence_ids=offered)
    assert bound.story_access["item_access"] is None
    assert bound.story_access["narrative_conditions"] == [entry.prerequisite_dispositions[0].model_dump(mode="json")]
    key = story_family_id("zone-harbor-march", quest) + "-" + entry.route_key
    cards, gaps = story_invitations(payload, zone_id="zone-harbor-march", quests=quests, maps={key: bound})
    assert not gaps and len(cards) == 1 and cards[0].entry_ref == quest.key and cards[0].map_target.quest_id == 201
    changed = deepcopy(payload)
    changed.groups[0].entries[0].prerequisite_dispositions[0].story_relation = "same_story"
    with pytest.raises(ValueError, match="same-story"):
        validate_story_decisions(changed, quests=quests, library=library, offered_evidence_ids=offered)
