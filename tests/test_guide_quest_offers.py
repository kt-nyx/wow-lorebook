"""A merged Wiki source can expose one exact offer without losing its originals."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from test_guide_coordinates import page as npc_page
from test_guide_maps import observation, qualified_catalog
from test_guide_quest_coordinate_tools import fields
from test_guide_quest_coordinates import quest_page
from test_guide_stories import payload_for

from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_coordinates import CoordinatesUnavailable
from pipeline.research.guide_maps import resolve_giver_map
from pipeline.research.guide_quest_offers import validate_offer_variant
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    validate_story_decisions,
)
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.packets import referenced_evidence
from pipeline.research.stage import _offered
from pipeline.research.tools import SourceSession, SourceSessionError
from pipeline.research.wiki import WikiClient

RETAINED = Path(__file__).parents[1] / "artifacts/diagnostics/alliance-27158-variant-probe-20261121"


def provider_originals(*, use_retained=False, campaign=False):
    if use_retained:
        if not (RETAINED / "offline-binding-analysis.json").exists():
            pytest.skip("Local investigative originals are not shipped as fixtures")
        record = json.loads((RETAINED / "offline-binding-analysis.json").read_text())
        return ((RETAINED / "provider/raw" / (record["quest_raw_sha256"] + ".bin")).read_bytes(),
                (RETAINED / "provider/raw" / (record["npc_raw_sha256"] + ".bin")).read_bytes(), record)
    # Small artificial originals keep the normal regression suite independent
    # of ignored investigative artifacts. Preserve the relevant provider shapes:
    # unrelated Gatherer calls and multiple generic NPC coordinates.
    point = {"type": 1, "point": "start", "name": "Commander Ashlam Valorfist", "id": 10838,
             "coord": [42.6, 84], "coords": [[42.6, 84], [50, 50]]}
    if campaign:
        point["iconType"] = "campaign"
    quest_raw = quest_page(quest_id=27158, quest_name="The Battle for Andorhal", npc_id=10838,
        giver_name="Commander Ashlam Valorfist", campaign=campaign, mapper={"parent": "map", "objectives": {
            "28": {"zone": "Western Plaguelands", "mappable": 1, "levels": [[point]]}}})
    quest_raw = quest_raw.replace(b"[ul]", b"[ul][li]Side: [span class=icon-alliance]Alliance[/span][/li]", 1)
    quest_raw = quest_raw.replace(b"var g_pageInfo", b'WH.Gatherer.addData(5, 1, {"123456":{"name_enus":"Other offer"}});var g_pageInfo')
    quest_raw += b'<h2>Description</h2>The commander calls for help in Andorhal.<h2>Completion</h2>Excluded outcome.'
    npc_raw = npc_page(npc=10838, name="Commander Ashlam Valorfist",
        canonical="https://www.wowhead.com/npc=10838/commander-ashlam-valorfist", locations={
            "28": [{"uiMapId": 22, "uiMapName": "Western Plaguelands", "coords": [[42.6, 84], [50, 50]], "count": 2}]})
    return quest_raw, npc_raw, {"quest_raw_sha256": sha256(quest_raw).hexdigest(), "npc_raw_sha256": sha256(npc_raw).hexdigest()}


def retained_session(tmp_path, calls, *, flaw=None, previous="None", read_cap=6000, use_retained=False, campaign=False):
    quest_raw, npc_raw, record = provider_originals(use_retained=use_retained, campaign=campaign)
    if flaw == "giver":
        quest_raw = quest_raw.replace(b"Commander Ashlam Valorfist", b"Another original commander")
    elif flaw == "faction":
        quest_raw = quest_raw.replace(b"Side: [span class=icon-alliance]Alliance", b"Side: Unknown")
    elif flaw == "description":
        quest_raw = quest_raw.replace(b">Description</h2>", b">Unsupported heading</h2>")
    elif flaw == "map":
        quest_raw = quest_raw.replace(b"new Mapper(", b"UnsupportedMapper(")
    directory = tmp_path / "sources"
    store = CaptureStore(directory / "objects")
    body = ("{{Questbox|id=27158,28749,28505|name=The Battle for Andorhal|side=Both"
            "|description=The commander's initial campaign appeal mobilizes help for Andorhal."
            "|start=[[Commander Ashlam Valorfist]]; [[Another giver]]|previous=" + previous + "}}\n"
            "The commander's introductory appeal mobilizes Alliance help for the fighting at Andorhal.")
    if flaw == "wiki-faction":
        body = body.replace("side=Both", "side=Horde")
    cap = normalize_wikitext(body, identity=SourceIdentity(wiki_id="warcraft-en", page_id=1,
        revision_id=2, canonical_title="The Battle for Andorhal (Alliance)",
        canonical_url="https://warcraft.wiki.gg/wiki/The_Battle_for_Andorhal_(Alliance)"),
        raw_object_hash=store.put_raw(body.encode()))
    store.put_capture(cap)

    def respond(request):
        calls.append(str(request.url))
        assert request.url.host == "www.wowhead.com"
        return httpx.Response(200, content=quest_raw if request.url.path.startswith("/quest=") else npc_raw)

    http = httpx.Client(transport=httpx.MockTransport(respond))
    wiki = WikiClient(store, client=http, max_attempts=8, allow_templates=True,
                      acquisition_dir=directory / "acquisitions")
    active = SourceSession(directory, base_view=SourceView(capture_digests=(cap.digest,)), live=True,
        guide_v2=True, coordinate_provider=True, coordinate_http_client=http, wiki_client=wiki,
        max_source_attempts=8, read_cap=read_cap)
    args = fields(active)
    args.update(quest_id=27158, giver_name="Commander Ashlam Valorfist")
    offered = {args[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
    doc = args["document_id"]
    for field in cap.fields:
        result = active.execute("read_source", dict(document_id=doc, selection="field:" + field.id,
            start=0, max_chars=6000), operation_id="full-" + field.id.replace(":", "-"), role="zone-test-research",
            documents={doc}, references=set())
        offered.update(row["evidence_id"] for row in result["units"])
    return active, args, offered, record


def inspect(active, args, offered):
    return active.execute("inspect_quest_offer_variant", args, operation_id="offer-discovery",
        role="zone-test-research", documents={args["document_id"]}, references=set(offered),
        offered_evidence_ids=set(offered))


def candidate(active, args, offered, result):
    delivered = set(offered) | {row["evidence_id"] for row in result["units"]}
    variants = active.quest_offer_variants(delivered)
    quest, = observe_quests(active.library, delivered, offer_variants=variants)
    return quest, variants[0], delivered


@pytest.mark.parametrize(("use_retained", "campaign"), [(False, False), (False, True), (True, False)],
    ids=["portable-normal-originals", "portable-campaign-originals", "local-retained-originals"])
def test_variant_has_normal_originals_replay_and_exact_map(tmp_path, use_retained, campaign):
    calls = []
    active, args, offered, record = retained_session(tmp_path, calls, use_retained=use_retained, campaign=campaign)
    original_ids = active.library.record(args["quest_evidence_id"])["text"]
    result = inspect(active, args, offered)
    assert result["status"] == "accepted", result
    assert result["acquisition"]["status"] == "captured" and result["binding"]["status"] == "qualified"
    if campaign:
        assert any("quest-campaign-available.png" in row["text"] for row in result["units"])
    assert len(calls) == 2  # MockTransport only: neither GET reaches the network.
    quest, variant, delivered = candidate(active, args, offered, result)
    assert quest.quest_id is None and quest.observed_quest_ids == [27158, 28505, 28749]
    assert quest.entry_gaps and variant.quest_id == 27158 and variant.faction == "alliance"
    assert active.library.record(args["quest_evidence_id"])["text"] == original_ids
    assert all(row.get("field_group") != "Questbox" for row in result["units"])
    validate_offer_variant(active.library, variant, delivered, require_description=True)
    actual_delivered = set(offered) | _offered(result)[0]
    validate_offer_variant(active.library, variant, actual_delivered, require_description=True)
    metadata_only = {key: value for key, value in result.items() if key != "units"}
    assert _offered(metadata_only)[0] == set()
    with pytest.raises(ValueError, match="dependencies delivered"):
        validate_offer_variant(active.library, variant, set(offered) | _offered(metadata_only)[0])
    with pytest.raises(ValueError, match="dependencies delivered"):
        validate_offer_variant(active.library, variant, offered, require_description=True)

    coordinate = observation(quest).model_copy(update={"quest_id": variant.quest_id, "npc_id": variant.npc_id,
        "giver_name": variant.giver_name, "faction": variant.faction,
        "giver_evidence_ids": variant.evidence_ids, "faction_evidence_ids": variant.evidence_ids})
    resolved = resolve_giver_map(coordinate, catalog=qualified_catalog(), library=active.library,
        offered_evidence_ids=delivered, depiction_key="standing", selected_offer=variant,
        external_mapper=active.coordinate_observation(variant.external_coordinate_id),
        external_quest_start=active.quest_start_observation(variant.external_coordinate_id))
    assert resolved.status == "resolved", resolved.gaps
    assert resolved.target.quest_id == 27158 and resolved.target.ui_map_id == 22
    assert (resolved.target.x, resolved.target.y) == pytest.approx((.426, .84))
    assert set(variant.evidence_ids).issubset(resolved.evidence_ids)
    assert resolved.entry_document_id == quest.document_id and resolved.entry_wiki_url == quest.wiki_url
    assert resolved.coordinate_provenance["quest_start"]["raw_sha256"] == record["quest_raw_sha256"]

    # Selection and whole-guide composition both select originals referenced by
    # MapResolution. A tight soft target must report overflow, not silently drop
    # the Description/sidebar/faction originals before writing or source review.
    required = referenced_evidence({"map_resolutions": {"campaign-entry": resolved.model_dump(mode="json")}})
    packet = select_guide_sources(active.library, offered_evidence_ids=delivered,
        required_evidence_ids=required, max_chars=1, max_records=1)
    forwarded = _offered(packet)[0]
    assert set(variant.evidence_ids).issubset(required & forwarded)
    assert {active.library.record(eid).get("field_id") for eid in forwarded
            if active.library.record(eid)["document_id"] == variant.provider_document_id} >= {
                "quest:description", "quest:sidebar", "quest:faction", "quest:start", "quest:page", "quest:record", "quest:gatherer"}
    # Source review forwards this same source_records envelope without reducing
    # it to the selected binding's normalized metadata.
    assert packet["source_records"] and packet["source_selection"]["mandatory_overflow"]

    replay, replay_args, replay_offered, _ = retained_session(tmp_path, calls, use_retained=use_retained, campaign=campaign)
    assert inspect(replay, replay_args, replay_offered) == result
    assert len(calls) == 2
    with pytest.raises(SourceSessionError, match="permission changed"):
        inspect(replay, replay_args, set())


def test_principal_selection_requires_explicit_variant_and_its_full_proof(tmp_path):
    active, args, offered, _ = retained_session(tmp_path, [])
    result = inspect(active, args, offered)
    quest, variant, delivered = candidate(active, args, offered, result)
    body = payload_for([quest])
    with pytest.raises(ValueError, match="unresolved original"):
        validate_story_decisions(StoryDecisionPayload.model_validate(body), quests=[quest], library=active.library,
                                 offered_evidence_ids=delivered)
    entry = body["groups"][0]["entries"][0]
    description = [eid for eid in variant.evidence_ids
                   if active.library.record(eid).get("field_id") == "quest:description"]
    entry.update(offer_variant_id=variant.id, giver_name=variant.giver_name, faction=variant.faction,
                 principal_evidence_ids=description, safe_surface_evidence_ids=description)
    validate_story_decisions(StoryDecisionPayload.model_validate(body), quests=[quest], library=active.library,
                             offered_evidence_ids=delivered)
    cap = active.library._captures[variant.provider_document_id]
    active.library._captures[variant.provider_document_id] = cap.model_copy(update={"parser_version": "changed-policy"})
    with pytest.raises(ValueError, match="deterministic extraction"):
        validate_offer_variant(active.library, variant, delivered)


@pytest.mark.parametrize("flaw", ["giver", "faction", "wiki-faction", "map"])
def test_later_failure_keeps_identity_valid_originals_without_qualified_map(tmp_path, flaw):
    calls = []
    active, args, offered, _ = retained_session(tmp_path, calls, flaw=flaw)
    result = inspect(active, args, offered)
    assert result["acquisition"]["status"] == "captured" and result["units"]
    assert result["binding"]["external_coordinate_id"] is None
    if flaw in {"giver", "faction", "wiki-faction"}:
        assert result["status"] == "partial" and result["binding"]["status"] == "unresolved"
        assert len(calls) == 1
    else:
        assert result["binding"]["status"] == "qualified" and result["map_issue"]
    assert inspect(active, args, offered) == result


def test_unlisted_id_and_undelivered_anchor_are_rejected_before_acquisition(tmp_path):
    calls = []
    active, args, offered, _ = retained_session(tmp_path, calls)
    args["quest_id"] = 999999
    result = inspect(active, args, offered)
    assert result["status"] == "invalid_request" and calls == []


def test_selected_variant_does_not_erase_original_predecessor_uncertainty(tmp_path):
    calls = []
    active, args, offered, _ = retained_session(tmp_path, calls, previous="[[Earlier obligation]]")
    result = inspect(active, args, offered)
    quest, variant, delivered = candidate(active, args, offered, result)
    body = payload_for([quest])
    entry = body["groups"][0]["entries"][0]
    description_ids = [eid for eid in variant.evidence_ids
        if active.library.record(eid).get("field_id") == "quest:description"]
    body["groups"][0]["evidence_ids"] = description_ids
    entry.update(offer_variant_id=variant.id, giver_name=variant.giver_name, faction=variant.faction,
        principal_evidence_ids=description_ids, safe_surface_evidence_ids=description_ids)
    with pytest.raises(ValueError, match="applicability dispositions"):
        validate_story_decisions(StoryDecisionPayload.model_validate(body), quests=[quest], library=active.library,
                                 offered_evidence_ids=delivered)
    previous = quest.field_evidence["previous"][0]
    entry["variant_requirement_dispositions"] = [{"source_evidence_id": previous,
        "applicability": "unresolved", "evidence_ids": [previous], "reason": "Its selected-offer scope is unknown."}]
    with pytest.raises(ValueError, match="potentially mandatory"):
        validate_story_decisions(StoryDecisionPayload.model_validate(body), quests=[quest], library=active.library,
                                 offered_evidence_ids=delivered)


def test_acquisition_cannot_replace_full_introductory_proof(tmp_path):
    calls = []
    active, args, offered, _ = retained_session(tmp_path, calls, flaw="description")
    result = inspect(active, args, offered)
    _, variant, delivered = candidate(active, args, offered, result)
    assert variant.status == "qualified"
    with pytest.raises(ValueError, match="full initial Description"):
        validate_offer_variant(active.library, variant, delivered, require_description=True)


def test_offer_replay_rechecks_retained_raw_without_new_http(tmp_path):
    calls = []
    active, args, offered, _ = retained_session(tmp_path, calls)
    result = inspect(active, args, offered)
    operation = result["acquisition"]["snapshot"]["receipt_id"]
    raw_path = active.coordinate_client.raw_path(result["binding"]["raw_sha256"])
    raw_path.write_bytes(raw_path.read_bytes() + b"changed")
    with pytest.raises(CoordinatesUnavailable, match="retained_response_changed"):
        active.coordinate_client.fetch_quest_offer(args["quest_id"], result["binding"]["quest_name"],
                                                  operation_id=operation)
    assert len(calls) == 2
