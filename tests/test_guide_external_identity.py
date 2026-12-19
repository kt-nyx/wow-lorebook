"""Literal external IDs permit discovery without qualifying a current offer by themselves."""

from __future__ import annotations

import json
from hashlib import sha256

import httpx
import pytest

from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_maps import GiverCoordinates, MapCatalog, resolve_giver_map
from pipeline.research.guide_quest_fields import validate_quest_start_identity
from pipeline.research.guide_quest_offers import (
    QuestOfferVariant,
    offer_anchor_evidence_ids,
    validate_offer_anchor,
    validate_offer_variant,
)
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    story_family_id,
    story_invitations,
    validate_story_decisions,
)
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.tools import SourceSession, SourceSessionError
from pipeline.research.wiki import WikiClient
from pipeline.research.wire import expand_source_records
from tests.test_guide_coordinates import page as npc_page
from tests.test_guide_coordinates import page_environment
from tests.test_guide_stories import payload_for

QUEST, EARLIER_NPC, START_NPC = 73101, 85101, 85102
TITLE, GIVER, REGION = "Archive Appeal", "Lantern Guide", "Observed Glen"


def session(tmp_path, *, npc_wrapper=None, quest_wrapper=None, extra_box="", original_id="", provider_fault=None):
    calls = []
    directory = tmp_path / "sources"
    store = CaptureStore(directory / "objects")
    npc_wrapper = npc_wrapper or f"{{{{Elinks-NPC2|{EARLIER_NPC}|{START_NPC}}}}}"
    quest_wrapper = quest_wrapper or f"{{{{Elinks-quest|{QUEST}}}}}"
    bodies = [(GIVER, npc_wrapper), (TITLE,
        "{{Questbox|name=Archive Appeal|start=[[Lantern Guide]]|side=Both|previous=None"
        "|description=The guide's initial appeal concerns the archive in Observed Glen."
        + original_id + "}}\n\n" + quest_wrapper + "\n\n" + extra_box)]
    if provider_fault == "faction":
        title, text = bodies[1]
        bodies[1] = title, text.replace("|side=Both", "|side=Alliance")
    captures = []
    for page_id, (title, text) in enumerate(bodies, 1):
        capture = normalize_wikitext(text, identity=SourceIdentity(wiki_id="warcraft-en", page_id=page_id,
            revision_id=7, canonical_title=title,
            canonical_url="https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")),
            raw_object_hash=store.put_raw(text.encode()))
        store.put_capture(capture)
        captures.append(capture.digest)

    def respond(request):
        calls.append(str(request.url))
        assert request.url.host == "www.wowhead.com"
        if request.url.path.startswith("/npc="):
            npc = int(request.url.path.split("=", 1)[1].split("/", 1)[0])
            return httpx.Response(200, content=npc_page(npc=npc, name=GIVER,
                canonical=f"https://www.wowhead.com/npc={npc}/lantern-guide", locations={"77": [dict(
                    uiMapId=202, uiMapName=REGION, coords=[[31, 62], [51, 72]], count=2)]}))
        title = "Another Appeal" if provider_fault == "name" else TITLE
        giver = "Another Guide" if provider_fault == "giver" else GIVER
        side = "Horde" if provider_fault == "faction" else "Both"
        point = dict(type=1, point="start", id=START_NPC, name=giver, coord=[31, 62], coords=[[31, 62]])
        mapper = {"objectives": {"77": {"zone": REGION, "mappable": 1, "levels": [[point]]}}}
        facts = f"[ul][li]Start: [url=/npc={START_NPC}/lantern-guide]{giver}[/url][/li][li]Side: {side}[/li][/ul]"
        raw = (f'<link rel="canonical" href="https://www.wowhead.com/quest={QUEST}/archive-appeal">'
            f'<script>var g_pageInfo={json.dumps(dict(type=5, typeId=QUEST, name=title))};'
            'var env={"dataEnv":"Live","dataTree":"Retail"};'
            f'WH.Gatherer.addData(5, 1, {json.dumps({str(QUEST): {"name_enus": title}})});'
            f'$.extend(g_quests[{QUEST}], {json.dumps(dict(id=QUEST, name=title))});'
            f'WH.markup.printHtml({json.dumps(facts)}, "infobox-contents-0");'
            f'var myMapper=new Mapper({json.dumps(mapper)});</script>'
            + page_environment("Quest") + 'Currently viewing the Live (12.1.5) version')
        if provider_fault != "description":
            raw += '<h2>Description</h2>The guide asks for help preserving the glen archive.<h2>Completion</h2>Later text.'
        return httpx.Response(200, content=raw.encode())

    http = httpx.Client(transport=httpx.MockTransport(respond))
    wiki = WikiClient(store, client=http, allow_templates=True, acquisition_dir=directory / "acquisitions")
    active = SourceSession(directory, base_view=SourceView(capture_digests=tuple(captures)), live=True,
        guide_v2=True, coordinate_provider=True, coordinate_http_client=http, wiki_client=wiki,
        max_source_attempts=20)
    docs = {header["name"]: doc for doc, header in active.library.documents.items()}
    return active, docs, calls


def read(active, doc, *, group=None, name=None, partial=False):
    if group is None:
        result = active.library.read(doc, max_chars=10000)
    else:
        unit = next(unit for unit in active.library._field_units[doc].values()
                    if unit["field_group"].casefold() == group.casefold() and unit["field_name"] == name)
        result = active.library.read(doc, selection="field:" + unit["field_id"], max_chars=1 if partial else 10000)
    return result["units"]


def anchor(active, doc):
    args = dict(document_id=doc, quest_id=QUEST, giver_name=GIVER)
    for field, argument in [("name", "quest_name_evidence_id"), ("start", "giver_evidence_id")]:
        args[argument] = read(active, doc, group="Questbox", name=field)[0]["evidence_id"]
    args["quest_evidence_id"] = read(active, doc, group="Elinks-quest", name="1")[0]["evidence_id"]
    offered = {row["evidence_id"] for row in read(active, doc)} | set(active.library._records)
    for field in ["description", "side", "previous"]:
        offered.add(read(active, doc, group="Questbox", name=field)[0]["evidence_id"])
    return args, offered


def inspect(active, args, offered):
    return active.execute("inspect_quest_offer_variant", args, operation_id="external-offer", role="zone-test-research",
        documents={args["document_id"]}, references=set(offered), offered_evidence_ids=offered)


def competing_ids(active, doc):
    """Deliver original numeric claims independently of the selected external ID."""
    units = [unit for unit in active.library._field_units[doc].values()
             if unit["field_group"].casefold() == "questbox"
             and unit["field_name"].casefold() in {"id", "questid", "quest id"}]
    return {row["evidence_id"] for unit in units
            for row in active.library.read(doc, selection="field:" + unit["field_id"], max_chars=10000)["units"]}


@pytest.mark.parametrize(("npc", "field"), [(EARLIER_NPC, "1"), (START_NPC, "2"), (START_NPC, None)])
def test_npc2_lookup_uses_requested_literal_member_not_template_order(tmp_path, npc, field):
    active, docs, calls = session(tmp_path)
    try:
        row = (read(active, docs[GIVER], group="Elinks-NPC2", name=field) if field else read(active, docs[GIVER]))[0]
        args = dict(document_id=docs[GIVER], npc_id=npc, evidence_id=row["evidence_id"])
        result = active.execute("inspect_npc_coordinates", args, operation_id="npc-member", role="zone-test-research",
            documents={docs[GIVER]}, references={row["evidence_id"]}, offered_evidence_ids={row["evidence_id"]})
        assert result["npc_id"] == npc and len(calls) == 1
    finally:
        active.close()


@pytest.mark.parametrize("flaw", ["nonmember", "partial", "nested", "duplicate", "unread", "wrong-doc"])
def test_npc2_invalid_identity_cannot_dispatch_provider(tmp_path, flaw):
    wrapper = {"nested": "{{Unknown|{{Elinks-NPC2|" + str(EARLIER_NPC) + "|" + str(START_NPC) + "}}}}",
        "duplicate": f"{{{{Elinks-NPC2|1={EARLIER_NPC}|1={START_NPC}}}}}"}.get(flaw)
    active, docs, calls = session(tmp_path, npc_wrapper=wrapper)
    try:
        row = (read(active, docs[GIVER], group="Elinks-NPC2", name="2", partial=True)
               if flaw == "partial" else read(active, docs[GIVER]))[0]
        args = dict(document_id=docs[TITLE] if flaw == "wrong-doc" else docs[GIVER],
            npc_id=99999 if flaw == "nonmember" else START_NPC, evidence_id=row["evidence_id"])
        result = active.execute("inspect_npc_coordinates", args, operation_id="invalid-member", role="zone-test-research",
            documents=set(docs.values()), references={row["evidence_id"]},
            offered_evidence_ids=set() if flaw == "unread" else {row["evidence_id"]})
        assert result["status"] == "invalid_request"
        assert not calls
    finally:
        active.close()



@pytest.mark.parametrize(("npc", "field"), [
    (44084, None), (52685, None), (143136, None), (44084, "1"), (52685, "2"), (143136, "3"),
])
def test_npc3_explicit_identity_allows_lookup_without_promoting_location_labels(tmp_path, npc, field):
    wrapper = "{{Elinks-NPC3|44084|52685|143136|loc1=Cape of Stranglethorn|loc2=Zul'Gurub|loc3=Dazar'alor}}"
    active, docs, calls = session(tmp_path, npc_wrapper=wrapper)
    try:
        row = (read(active, docs[GIVER], group="Elinks-NPC3", name=field)
               if field else read(active, docs[GIVER]))[0]
        result = active.execute("inspect_npc_coordinates",
            dict(document_id=docs[GIVER], npc_id=npc, evidence_id=row["evidence_id"]),
            operation_id="npc3-member", role="zone-test-research", documents={docs[GIVER]},
            references={row["evidence_id"]}, offered_evidence_ids={row["evidence_id"]})
        assert result["npc_id"] == npc and len(calls) == 1
        assert calls[0] == f"https://www.wowhead.com/npc={npc}"
        # The original link labels cannot replace independently returned live location proof.
        assert "Zul'Gurub" not in json.dumps(result)
    finally:
        active.close()


@pytest.mark.parametrize("flaw", [
    "nonmember", "location-number", "wrong-member", "location-field", "partial", "unread", "wrong-doc",
    "missing-id", "extra-id", "nonnumeric", "zero", "negative", "nested-id", "duplicate-id-key",
    "duplicate-location-key", "unknown-key", "nested-template", "multiple-templates",
])
def test_npc3_malformed_or_unoffered_identity_cannot_dispatch_provider(tmp_path, flaw):
    wrapper = {
        "missing-id": "{{Elinks-NPC3|44084|52685|loc3=143136}}",
        "extra-id": "{{Elinks-NPC3|44084|52685|143136|99999}}",
        "nonnumeric": "{{Elinks-NPC3|44084|52685|unknown}}",
        "zero": "{{Elinks-NPC3|44084|52685|0}}",
        "negative": "{{Elinks-NPC3|44084|52685|-143136}}",
        "nested-id": "{{Elinks-NPC3|44084|52685|{{ID|143136}}}}",
        "duplicate-id-key": "{{Elinks-NPC3|1=44084|2=52685|3=143136|2=99999}}",
        "duplicate-location-key": "{{Elinks-NPC3|44084|52685|143136|loc2=One|loc2=Two}}",
        "unknown-key": "{{Elinks-NPC3|44084|52685|143136|id=99999}}",
        "nested-template": "{{Unknown|{{Elinks-NPC3|44084|52685|143136}}}}",
        "multiple-templates": "{{Elinks-NPC3|44084|52685|143136}}{{Elinks-NPC3|99999|88888|77777}}",
    }.get(flaw, "{{Elinks-NPC3|44084|52685|143136|loc1=99999|loc2=Zul'Gurub|loc3=Dazar'alor}}")
    active, docs, calls = session(tmp_path, npc_wrapper=wrapper)
    try:
        field = {"wrong-member": "1", "location-field": "loc2", "partial": "2"}.get(flaw)
        row = (read(active, docs[GIVER], group="Elinks-NPC3", name=field, partial=flaw == "partial")
               if field else read(active, docs[GIVER]))[0]
        result = active.execute("inspect_npc_coordinates", dict(
            document_id=docs[TITLE] if flaw == "wrong-doc" else docs[GIVER],
            npc_id=99999 if flaw in {"nonmember", "location-number"} else 52685,
            evidence_id=row["evidence_id"]), operation_id="npc3-invalid", role="zone-test-research",
            documents=set(docs.values()), references={row["evidence_id"]},
            offered_evidence_ids=set() if flaw == "unread" else {row["evidence_id"]})
        assert result["status"] == "invalid_request"
        assert not calls
    finally:
        active.close()


def catalog():
    raw = b"ID,Name_lang,ParentUiMapID,Type,System\n201,Observed Continent,0,2,0\n202,Observed Glen,201,3,0\n"
    rows = [dict(ui_map_id=201, name="Observed Continent", parent_ui_map_id=0, map_type="Continent", map_type_value=2,
        map_system="World", map_system_value=0), dict(ui_map_id=202, name=REGION, parent_ui_map_id=201,
        map_type="Zone", map_type_value=3, map_system="World", map_system_value=0)]
    return MapCatalog(dict(schema_version="retained_uimap_catalog.v1", client_product="wow", client_build="12.1.5.fixture",
        locale="enUS", source_sha256=sha256(raw).hexdigest(), maps=rows), expected_build="12.1.5.fixture", source_bytes=raw)


@pytest.mark.parametrize("external_form", ["field", "block"])
def test_external_quest_lookup_keeps_literal_anchor_replay_full_description_and_map_guards(tmp_path, external_form):
    active, docs, calls = session(tmp_path)
    try:
        args, offered = anchor(active, docs[TITLE])
        if external_form == "block":
            args["quest_evidence_id"] = next(row["evidence_id"] for row in read(active, docs[TITLE])
                if row["text"].strip() == f"{{{{Elinks-quest|{QUEST}}}}}")
        assert validate_offer_anchor(active.library, args, offered)[0] == TITLE
        with pytest.raises(ValueError, match="whole original Questbox"):
            validate_quest_start_identity(active.library, args, offered)
        result = inspect(active, args, offered)
        delivered = offered | {row["evidence_id"] for row in result["units"]}
        variant, = active.quest_offer_variants(delivered)
        assert variant.status == "qualified" and args["quest_evidence_id"] in variant.evidence_ids
        validate_offer_variant(active.library, variant, delivered, require_description=True)
        quest, = observe_quests(active.library, delivered, offer_variants=[variant])
        assert quest.quest_id is None and not quest.observed_quest_ids and quest.offer_variants == [variant]
        assert inspect(active, args, offered) == result and len(calls) == 2
        assert not any(field.name.casefold() == "id" for field in active.library._captures[docs[TITLE]].fields
                       if field.group.casefold() == "questbox")
        coordinate = GiverCoordinates(destination_id="archive", giver_name=GIVER, quest_id=QUEST, npc_id=START_NPC,
            giver_evidence_ids=variant.evidence_ids, coordinate_evidence_id=args["giver_evidence_id"], coordinate_role="giver",
            faction=variant.faction, faction_evidence_ids=variant.evidence_ids, map_identity=dict(name=REGION,
                parent_ui_map_id=201, map_type="Zone", incarnation="standing-region", depiction_key="standing",
                scope_evidence_ids=quest.field_evidence["description"]))
        options = dict(catalog=catalog(), library=active.library, offered_evidence_ids=delivered, depiction_key="standing",
            selected_offer=variant, external_mapper=active.coordinate_observation(variant.external_coordinate_id),
            external_quest_start=active.quest_start_observation(variant.external_coordinate_id))
        resolved = resolve_giver_map(coordinate, **options)
        assert resolved.status == "resolved", resolved.gaps
        assert (resolved.target.x, resolved.target.y, resolved.target.ui_map_id) == (.31, .62, 202)
        assert args["quest_evidence_id"] in resolved.evidence_ids
        description = [eid for eid in variant.evidence_ids
                       if active.library.record(eid).get("field_id") == "quest:description"]
        story = payload_for([quest])
        story["groups"][0]["entries"][0].update(offer_variant_id=variant.id, giver_name=GIVER,
            principal_evidence_ids=description, safe_surface_evidence_ids=description,
            title="The Archive Appeal", call_to_action="Help the guide protect the archive.")
        decisions = StoryDecisionPayload.model_validate(story)
        validate_story_decisions(decisions, quests=[quest], library=active.library, offered_evidence_ids=delivered)
        route = story_family_id("zone-glen", quest) + "-shared-main"
        invitations, gaps = story_invitations(decisions, zone_id="zone-glen", quests=[quest], maps={route: resolved})
        assert not gaps and invitations[0].map_target.quest_id == QUEST
        coordinate.map_identity.depiction_key = "another-opening"
        assert resolve_giver_map(coordinate, **options).status == "gap"
        replay, replay_docs, replay_calls = session(tmp_path)
        try:
            replay_args, replay_offered = anchor(replay, replay_docs[TITLE])
            if external_form == "block":
                replay_args["quest_evidence_id"] = args["quest_evidence_id"]
            assert inspect(replay, replay_args, replay_offered) == result
            assert not replay_calls
            replay_delivered = replay_offered | {row["evidence_id"] for row in result["units"]}
            validate_offer_variant(replay.library, QuestOfferVariant.model_validate(result["binding"]),
                replay_delivered, require_description=True)
        finally:
            replay.close()
    finally:
        active.close()


@pytest.mark.parametrize("flaw", ["nonmember", "partial", "nested", "duplicate", "wrong-doc", "unread", "existing-id", "two-boxes"])
def test_external_anchor_must_be_exact_same_subject_without_competing_questbox_identity(tmp_path, flaw):
    wrapper = {"nested": "{{Unknown|{{Elinks-quest|" + str(QUEST) + "}}}}",
        "duplicate": f"{{{{Elinks-quest|1={QUEST}|1=73102}}}}"}.get(flaw)
    active, docs, calls = session(tmp_path, original_id="|id=73102" if flaw == "existing-id" else "",
        quest_wrapper=wrapper,
        extra_box="{{Questbox|name=Another Appeal|start=[[Another Guide]]}}" if flaw == "two-boxes" else "")
    try:
        args, offered = anchor(active, docs[TITLE])
        if flaw == "nonmember":
            args["quest_id"] += 1
        elif flaw == "partial":
            args["quest_evidence_id"] = read(active, docs[TITLE], group="Elinks-quest", name="1", partial=True)[0]["evidence_id"]
            offered.add(args["quest_evidence_id"])
        elif flaw == "wrong-doc":
            args["quest_evidence_id"] = read(active, docs[GIVER])[0]["evidence_id"]
            offered.add(args["quest_evidence_id"])
        elif flaw == "unread":
            offered.remove(args["quest_evidence_id"])
        assert inspect(active, args, offered)["status"] == "invalid_request"
        assert not calls
    finally:
        active.close()


@pytest.mark.parametrize("fault", ["name", "giver", "faction", "description"])
@pytest.mark.parametrize("original_id", ["", "|id=73102"])
def test_external_anchor_does_not_waive_provider_identity_or_offer_qualification(tmp_path, fault, original_id):
    active, docs, _calls = session(tmp_path, provider_fault=fault, original_id=original_id)
    try:
        args, offered = anchor(active, docs[TITLE])
        offered |= competing_ids(active, docs[TITLE])
        if fault == "name":
            assert inspect(active, args, offered)["status"] in {"invalid_request", "unavailable"}
            return
        result = inspect(active, args, offered)
        delivered = offered | {row["evidence_id"] for row in result["units"]}
        variant, = active.quest_offer_variants(delivered)
        if fault == "description":
            with pytest.raises(ValueError, match="full initial Description"):
                validate_offer_variant(active.library, variant, delivered, require_description=True)
        else:
            assert variant.status == "unresolved"
            with pytest.raises(ValueError, match="unresolved"):
                validate_offer_variant(active.library, variant, delivered, require_description=True)
    finally:
        active.close()


@pytest.mark.parametrize("original_id", ["|id=73102", "|id=73102,73103|questid=73104"])
def test_disagreeing_external_id_retains_every_original_claim_and_fresh_replay(tmp_path, original_id):
    active, docs, calls = session(tmp_path, original_id=original_id)
    try:
        args, offered = anchor(active, docs[TITLE])
        original_proof = competing_ids(active, docs[TITLE])
        offered |= original_proof
        original_text = {eid: active.library.record(eid)["text"] for eid in original_proof}
        assert original_proof <= offer_anchor_evidence_ids(active.library, args, offered)
        result = inspect(active, args, offered)
        assert result["status"] == "accepted"
        variant = QuestOfferVariant.model_validate(result["binding"])
        delivered = offered | {row["evidence_id"] for row in result["units"]}
        assert original_proof <= set(variant.evidence_ids)
        validate_offer_variant(active.library, variant, delivered, require_description=True)
        assert {eid: active.library.record(eid)["text"] for eid in original_proof} == original_text
        assert all(row["document_id"] != docs[TITLE] for row in result["units"])
        packet = select_guide_sources(active.library, offered_evidence_ids=delivered,
            required_evidence_ids=variant.evidence_ids, max_chars=1, max_records=1)
        assert original_proof <= {row["evidence_id"] for row in expand_source_records(packet["source_records"])}
        journal = json.loads((active.directory / "results/external-offer.json").read_text())
        assert original_proof <= set(journal["request"]["actually_offered_offer_identity"])
        for eid in original_proof:
            without = variant.model_copy(update={"evidence_ids": [v for v in variant.evidence_ids if v != eid]})
            with pytest.raises(ValueError, match="every competing original ID field"):
                validate_offer_variant(active.library, without, delivered, require_description=True)
            with pytest.raises(ValueError, match="dependencies delivered"):
                validate_offer_variant(active.library, variant, delivered - {eid}, require_description=True)
        replay, replay_docs, replay_calls = session(tmp_path, original_id=original_id)
        try:
            replay_args, replay_offered = anchor(replay, replay_docs[TITLE])
            replay_offered |= competing_ids(replay, replay_docs[TITLE])
            assert inspect(replay, replay_args, replay_offered) == result
            assert not replay_calls
            replay_delivered = replay_offered | {row["evidence_id"] for row in result["units"]}
            validate_offer_variant(replay.library, variant, replay_delivered, require_description=True)
            with pytest.raises(SourceSessionError, match="permission changed"):
                inspect(replay, replay_args, replay_offered - original_proof)
        finally:
            replay.close()
        assert len(calls) == 2  # Synthetic MockTransport responses only.
    finally:
        active.close()


@pytest.mark.parametrize("flaw", ["missing", "unread", "partial", "wrong-owner", "same-id", "invalid-id", "missing-alias"])
def test_disagreeing_external_id_needs_all_complete_delivered_competing_fields(tmp_path, flaw):
    original_id = {"same-id": f"|id={QUEST}", "invalid-id": "|id=73102,0",
                   "missing-alias": "|id=73102|questid=73103"}.get(flaw, "|id=73102")
    active, docs, calls = session(tmp_path, original_id=original_id)
    try:
        args, offered = anchor(active, docs[TITLE])
        if flaw == "partial":
            offered.add(read(active, docs[TITLE], group="Questbox", name="id", partial=True)[0]["evidence_id"])
        elif flaw == "unread":
            competing_ids(active, docs[TITLE])  # Issuance is not delivery to this role.
        elif flaw != "missing":
            offered |= competing_ids(active, docs[TITLE])
        if flaw == "missing-alias":
            offered = {eid for eid in offered if active.library.record(eid).get("field_name") != "questid"}
        if flaw == "wrong-owner":
            unit = next(unit for unit in active.library._field_units[docs[TITLE]].values()
                        if unit["field_name"] == "id")
            unit["_scopes"] = []
        assert inspect(active, args, offered)["status"] == "invalid_request"
        assert not calls
    finally:
        active.close()
