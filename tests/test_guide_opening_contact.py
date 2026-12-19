"""An item's first directed meeting is distinct from obtaining its letter."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_stories import payload_for
from test_guide_story_access import access_catalog, letter_access

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import SourceIdentity, SourceView
from pipeline.research.guide_entries import EntryMapPayload, entry_map_source_packet
from pipeline.research.guide_maps import OpeningContactCoordinates, resolve_opening_contact_map
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    bind_story_access_map,
    observe_quests,
    story_family_id,
    story_invitations,
    validate_opening_contact,
    validate_story_decisions,
)
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.packets import referenced_evidence
from pipeline.research.stage import _offered


def contact_case(
    tmp_path,
    *,
    objectives="Speak with [[Keeper Sela]].",
    description=None,
    self_start=False,
    section_opening=False,
    repeated_role=None,
):
    old = letter_access(tmp_path)
    store = old.library.store
    description = (
        description
        or "Archivist Iren asks you to meet [[Keeper Sela]] in Neighbor Vale and hear the harbor's old account."
    )
    source = (
        "{{Questbox\n|id=101\n|side=Alliance\n|category=Harbor March\n|start="
        + ("Automatically accepted on arrival" if self_start else "[[Sealed Instructions]]")
        + ("\n|previous=None" if self_start else "\n|previous=[[Courier Notice]]")
        + (
            ""
            if section_opening
            else "\n|objectives=" + objectives + "\n|description=" + description
        )
        + (
            "\n|description=The same appeal first directs a meeting with [[Keeper Sela]]."
            if repeated_role == "field"
            else ""
        )
        + "\n|end=[[Keeper Sela]]\n|completion=Only later does the keeper explain the recovered records.\n}}"
    )
    if section_opening:
        source += (
            "\n== Description ==\n"
            + description
            + "\n\nHer first request is a conversation, before any search begins.\n== Objectives ==\n"
            + objectives
        )
        if repeated_role == "section":
            source += (
                "\n== Description ==\nThe same appeal first directs a meeting with [[Keeper Sela]]."
            )
    npc = "{{Npcbox|name=Keeper Sela|id=501|location={{Co|40|51|Neighbor Vale}}}}"
    caps = [cap for doc, cap in old.library._captures.items() if doc != old.narrative.document_id]
    for index, (name, text) in enumerate([("Harbor Appeal", source), ("Keeper Sela", npc)]):
        raw = store.put_raw(text.encode())
        cap = normalize_wikitext(
            text,
            identity=SourceIdentity(
                wiki_id="warcraft-en",
                page_id=7000 + index,
                canonical_title=name,
                canonical_url="https://warcraft.wiki.gg/wiki/" + name.replace(" ", "_"),
                revision_id=8000 + index,
            ),
            raw_object_hash=raw,
        )
        store.put_capture(cap)
        caps.append(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=tuple(cap.digest for cap in caps)))
    offered = set()
    for doc, cap in library._captures.items():
        for field in cap.fields:
            if field.text:
                offered.update(
                    x["evidence_id"]
                    for x in library.read(doc, selection="field:" + field.id)["units"]
                )
        offered.update(x["evidence_id"] for x in library.read(doc, max_chars=20000)["units"])
    quests = observe_quests(library, offered)
    narrative, acquisition, gate = [
        next(q for q in quests if q.quest_id == ident) for ident in [101, 102, 103]
    ]

    def opening_ids(role):
        return narrative.field_evidence.get(role) or [
            eid
            for eid in offered
            if library.record(eid)["document_id"] == narrative.document_id
            and library.record(eid).get("headings", [])[-1:] == [role.title()]
        ]

    description_ids, objective_ids = opening_ids("description"), opening_ids("objectives")
    item_doc = next(d for d, h in library.documents.items() if h["name"] == "Sealed Instructions")
    item_ids = [x["evidence_id"] for x in library.read(item_doc, max_chars=6000)["units"]]
    npc_doc = next(d for d, h in library.documents.items() if h["name"] == "Keeper Sela")
    npc_ids = [
        eid
        for eid in offered
        if library.record(eid)["document_id"] == npc_doc and library.record(eid).get("field_id")
    ]
    location = next(eid for eid in npc_ids if library.record(eid).get("field_name") == "location")
    data = payload_for(old.quests, members=[narrative.key])
    data["groups"][0]["evidence_ids"] = description_ids
    data["omissions"] = [
        dict(
            quest_key=quest.key,
            reason="A separate access account.",
            evidence_ids=quest.evidence_ids,
        )
        for quest in quests
        if quest.key != narrative.key
    ]
    entry = data["groups"][0]["entries"][0]
    proof = [
        *narrative.giver_evidence_ids,
        *narrative.field_evidence["previous"],
        *acquisition.field_evidence["description"],
        *item_ids,
    ]
    entry.update(
        giver_name=None if self_start else "Courier Mira",
        faction="alliance",
        faction_evidence_ids=narrative.faction_evidence_ids,
        principal_evidence_ids=description_ids,
        title="An Appeal for the Old Records",
        call_to_action="Seek Keeper Sela in Neighbor Vale to hear the harbor's old account.",
        safe_surface_evidence_ids=description_ids,
        prerequisite_dispositions=[]
        if self_start
        else [
            dict(
                target_url=acquisition.wiki_url,
                disposition="mandatory",
                story_relation="access_only",
                evidence_ids=proof,
                reason="The courier supplies the opening letter.",
            )
        ],
        access_anchor=None
        if self_start
        else dict(
            acquisition_quest_key=acquisition.key,
            item_document_id=item_doc,
            item_name="Sealed Instructions",
            evidence_ids=proof,
            scope_evidence_ids=proof,
            prerequisite_dispositions=[
                dict(
                    target_url=gate.wiki_url,
                    disposition="mandatory",
                    story_relation="external",
                    evidence_ids=[
                        *acquisition.field_evidence["previous"],
                        *gate.field_evidence["description"],
                    ],
                    reason="The supply audit is an unrelated mandatory acquisition condition.",
                )
            ],
            reason="The original item binds the courier offer.",
        ),
        opening_contact=dict(
            introduction_kind="self_start" if self_start else "item",
            contact_name="Keeper Sela",
            contact_document_id=npc_doc,
            depiction_key="standing",
            introduction_evidence_ids=narrative.giver_evidence_ids,
            objective_evidence_ids=objective_ids,
            description_evidence_ids=description_ids,
            identity_evidence_ids=npc_ids,
            faction_evidence_ids=narrative.faction_evidence_ids,
            frame_evidence_ids=[location],
            safe_surface_evidence_ids=description_ids,
            meeting_order="initial_meeting",
            reason="The complete opening directly asks for this initial meeting, before any other activity.",
        ),
    )
    payload = StoryDecisionPayload.model_validate(data)
    return SimpleNamespace(
        library=library,
        offered=offered,
        quests=quests,
        narrative=narrative,
        acquisition=acquisition,
        payload=payload,
        entry=payload.groups[0].entries[0],
        npc_ids=npc_ids,
        location=location,
    )


def validate(case):
    validate_story_decisions(
        case.payload,
        quests=case.quests,
        library=case.library,
        offered_evidence_ids=case.offered,
        depiction_key="standing",
    )
    return validate_opening_contact(
        case.entry,
        quests=case.quests,
        library=case.library,
        offered_evidence_ids=case.offered,
        depiction_key="standing",
    )


def coordinates(case):
    return OpeningContactCoordinates(
        destination_id="sela-first-meeting",
        contact_name="Keeper Sela",
        npc_id=501,
        contact_evidence_ids=case.npc_ids,
        coordinate_evidence_id=case.location,
        coordinate_role="opening_contact",
        faction="alliance",
        faction_evidence_ids=case.narrative.faction_evidence_ids,
        map_identity=dict(
            name="Neighbor Vale",
            parent_ui_map_id=11,
            map_type="Zone",
            incarnation="standing",
            depiction_key="standing",
            scope_evidence_ids=[case.location],
        ),
    )


@pytest.mark.parametrize("self_start", [False, True])
def test_first_meeting_keeps_narrative_acquisition_contact_and_public_roles_distinct(
    tmp_path, self_start
):
    case = contact_case(tmp_path, self_start=self_start)
    proof = validate(case)
    resolution = resolve_opening_contact_map(
        coordinates(case),
        opening=proof,
        catalog=access_catalog(),
        library=case.library,
        offered_evidence_ids=case.offered,
        depiction_key="standing",
    )
    assert resolution.status == "resolved" and resolution.target.ui_map_id == 33
    assert (
        resolution.target.quest_id is None
        and resolution.giver_name is None
        and resolution.contact_name == "Keeper Sela"
    )
    bound = bind_story_access_map(
        resolution,
        entry=case.entry,
        group=case.payload.groups[0],
        quests=case.quests,
        library=case.library,
        offered_evidence_ids=case.offered,
    )
    key = story_family_id("zone-harbor-march", case.narrative) + "-" + case.entry.route_key
    cards, gaps = story_invitations(
        case.payload, zone_id="zone-harbor-march", quests=case.quests, maps={key: bound}
    )
    assert not gaps and len(cards) == 1
    assert cards[0].entry_ref == case.narrative.key and cards[0].giver_name is None
    assert (
        "Courier Mira" not in cards[0].model_dump_json()
        and "Supply Audit" not in cards[0].model_dump_json()
    )
    assert bound.story_access["destination_mode"] == "opening_contact"
    if not self_start:
        assert bound.story_access["acquisition_giver_name"] == "Courier Mira"
        assert (
            bound.story_access["item_access"]["prerequisite_dispositions"][0]["disposition"]
            == "mandatory"
        )
    assert referenced_evidence(case.entry) <= set(bound.evidence_ids)


@pytest.mark.parametrize("order", ["intervening_activity", "ambiguous"])
def test_activity_before_meeting_or_ambiguous_order_cannot_qualify(tmp_path, order):
    case = contact_case(
        tmp_path, objectives="Recover the stolen seals, then speak with [[Keeper Sela]]."
    )
    case.entry.opening_contact.meeting_order = order
    with pytest.raises(ValueError, match="before the meeting|ordering"):
        validate(case)


def test_clearly_ordered_later_activity_does_not_disqualify_first_meeting(tmp_path):
    case = contact_case(
        tmp_path,
        objectives="First speak with [[Keeper Sela]], then follow her directions to collect the old seals.",
    )
    validate(case)


def test_whole_original_sections_are_required_not_one_convenient_paragraph(tmp_path):
    case = contact_case(tmp_path, section_opening=True)
    validate(case)
    assert len(case.entry.opening_contact.description_evidence_ids) > 1
    case.entry.opening_contact.description_evidence_ids = (
        case.entry.opening_contact.description_evidence_ids[:1]
    )
    with pytest.raises(ValueError, match="section coverage"):
        validate(case)


@pytest.mark.parametrize("role", ["field", "section"])
def test_one_selected_excerpt_cannot_hide_another_unqualified_opening_alternative(tmp_path, role):
    case = contact_case(tmp_path, section_opening=role == "section", repeated_role=role)
    validate(case)  # All originals can establish a consistent initial meeting.
    case.entry.opening_contact.description_evidence_ids = (
        case.entry.opening_contact.description_evidence_ids[:1]
    )
    with pytest.raises(ValueError, match="coverage"):
        validate(case)


def test_end_field_cannot_replace_an_explicit_initial_meeting_instruction(tmp_path):
    case = contact_case(
        tmp_path,
        objectives="Recover the stolen seals.",
        description="Archivist Iren asks for the recovery of the harbor's missing seals.",
    )
    assert case.narrative.field_evidence["end"]
    with pytest.raises(ValueError, match="does not explicitly bind"):
        validate(case)


@pytest.mark.parametrize(
    "fault",
    [
        "completion",
        "end-only",
        "unoffered",
        "partial",
        "identity",
        "faction",
        "frame",
        "missing-acquisition",
    ],
)
def test_opening_contact_does_not_promote_wrong_or_incomplete_original_proof(tmp_path, fault):
    case = contact_case(tmp_path)
    anchor = case.entry.opening_contact
    if fault == "completion":
        anchor.description_evidence_ids = case.narrative.field_evidence["completion"]
    elif fault == "end-only":
        # A canonical NPC identity elsewhere cannot replace an opening instruction.
        anchor.contact_document_id = case.acquisition.document_id
        anchor.contact_name = case.acquisition.title
        anchor.identity_evidence_ids = case.acquisition.evidence_ids
    elif fault == "unoffered":
        case.offered.remove(anchor.objective_evidence_ids[0])
    elif fault == "partial":
        row = case.library.record(anchor.description_evidence_ids[0])
        unit = case.library.read(
            case.narrative.document_id, selection="field:" + row["field_id"], max_chars=12
        )["units"][0]
        case.offered.add(unit["evidence_id"])
        anchor.description_evidence_ids = [unit["evidence_id"]]
    elif fault == "identity":
        anchor.contact_name = "Another Keeper"
    elif fault == "faction":
        anchor.faction_evidence_ids = case.acquisition.faction_evidence_ids
    elif fault == "frame":
        anchor.depiction_key = "another-frame"
    else:
        case.entry.access_anchor = None
    with pytest.raises(ValueError):
        validate(case)


@pytest.mark.parametrize(
    "fault",
    ["missing-position", "wrong-contact", "wrong-faction", "wrong-frame", "objective-coordinate"],
)
def test_initial_meeting_has_independent_position_and_scope_guards(tmp_path, fault):
    case = contact_case(tmp_path)
    proof = validate(case)
    proposal = coordinates(case)
    if fault == "missing-position":
        proposal.coordinate_evidence_id = None
    elif fault == "wrong-contact":
        proposal.contact_name = "Courier Mira"
    elif fault == "wrong-faction":
        proposal.faction = "horde"
    elif fault == "wrong-frame":
        proposal.map_identity.depiction_key = "another-frame"
    else:
        proposal.coordinate_evidence_id = case.narrative.field_evidence["objectives"][0]
    try:
        result = resolve_opening_contact_map(
            proposal,
            opening=proof,
            catalog=access_catalog(),
            library=case.library,
            offered_evidence_ids=case.offered,
            depiction_key="standing",
        )
    except ValueError:
        return
    assert result.status == "gap" and result.target is None


def test_changed_private_contact_binding_cannot_publish_a_card(tmp_path):
    case = contact_case(tmp_path)
    proof = validate(case)
    result = resolve_opening_contact_map(
        coordinates(case),
        opening=proof,
        catalog=access_catalog(),
        library=case.library,
        offered_evidence_ids=case.offered,
        depiction_key="standing",
    )
    bound = bind_story_access_map(
        result,
        entry=case.entry,
        group=case.payload.groups[0],
        quests=case.quests,
        library=case.library,
        offered_evidence_ids=case.offered,
    )
    forged = deepcopy(bound)
    forged.contact_name = "Another Keeper"
    key = story_family_id("zone-harbor-march", case.narrative) + "-" + case.entry.route_key
    cards, gaps = story_invitations(
        case.payload, zone_id="zone-harbor-march", quests=case.quests, maps={key: forged}
    )
    assert not cards and gaps


def test_typed_map_packet_carries_opening_contact_and_private_acquisition_originals(tmp_path):
    case = contact_case(tmp_path)
    validate(case)
    proposal = EntryMapPayload.model_validate(
        dict(
            entries=[
                dict(
                    route_key="first-meeting",
                    coordinates=coordinates(case).model_dump(mode="json"),
                    external_coordinate_id=None,
                )
            ],
            questions=[],
        )
    )
    assert isinstance(proposal.entries[0].coordinates, OpeningContactCoordinates)
    catalog = access_catalog()
    packet = entry_map_source_packet(
        library=case.library,
        body={"subject": {"page_id": "zone-harbor-march"}, "depiction_key": "standing"},
        principals={"first-meeting": case.entry},
        quests=case.quests,
        questions=[],
        offered_evidence_ids=case.offered,
        projection_lineage=[],
        qualified_map_candidates=catalog.rows,
        catalog_build=catalog.build,
        max_chars=100000,
    )
    assert packet["principal_routes"][0]["entry"][
        "opening_contact"
    ] == case.entry.opening_contact.model_dump(mode="json")
    assert referenced_evidence(case.entry) <= _offered(packet)[0]
