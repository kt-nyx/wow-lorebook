"""Quest-specific start roles are retained evidence, not generic NPC spawns."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import FrozenInstanceError
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from test_guide_coordinates import Guard, client, page, page_environment

from pipeline.research.guide_coordinates import CoordinatesUnavailable
from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start

QUEST = 26921
QUEST_NAME = "Scourge First... Alliance Later"
NPC = 44452
GIVER = "Koltira Deathweaver"
URL = "https://www.wowhead.com/quest=26921/scourge-first-alliance-later"
RETAINED = Path(__file__).parents[1] / "artifacts/diagnostics/current09-map-quest-giver-investigation"


def quest_page(*, quest_id=QUEST, quest_name=QUEST_NAME, npc_id=NPC, giver_name=GIVER,
               mapper=None, sidebar_npc_id=None, sidebar_giver_name=None, campaign=False):
    start = {"type": 1, "point": "start", "name": giver_name, "id": npc_id, "coord": [47, 63.8],
             "coords": [[45.2, 72.6], [45.4, 72.4], [47, 63.8], [47.6, 65]], "reactalliance": -1, "reacthorde": 1}
    if campaign:
        start["iconType"] = "campaign"
    mapper = mapper if mapper is not None else {"parent": "map", "objectives": {
        "28": {"zone": "Western Plaguelands", "mappable": 1, "levels": [[start,
            {**deepcopy(start), "point": "end"}, {"type": 1, "point": "requirement", "id": 999, "name": "Another actor"}]]}},
        "zoneparent": "zone", "zones": [[28, 3]], "missing": 1}
    icon = ('[img src=https://wow.zamimg.com/images/wow/TextureAtlas/live/quest-campaign-available.png '
            'style="vertical-align: middle; max-height: 1.5em;"]') if campaign else ""
    facts = f"[ul][li]{icon}Start: [url=/npc={sidebar_npc_id or npc_id}/giver]{sidebar_giver_name or giver_name}[/url][/li][/ul]"
    canonical = f"https://www.wowhead.com/quest={quest_id}/scourge-first-alliance-later"
    return (f'<link rel="canonical" href="{canonical}"><script>'
        f'var g_pageInfo = {json.dumps({"type": 5, "typeId": quest_id, "name": quest_name})};'
        'var env={"dataEnv":"Live","dataTree":"Retail"};'
        f'WH.Gatherer.addData(5, 1, {json.dumps({str(quest_id): {"name_enus": quest_name}})});'
        f'$.extend(g_quests[{quest_id}], {json.dumps({"id": quest_id, "name": quest_name})});'
        f'WH.markup.printHtml({json.dumps(facts)}, "infobox-contents-0", {{}});'
        f'var myMapper = new Mapper({json.dumps(mapper)});</script>'
        + page_environment("Quest") + 'Currently viewing the Live (12.1.5) version').encode()


def parsed(raw=None, **kwargs):
    raw = raw if raw is not None else quest_page()
    return parse_wowhead_quest_start(raw, source_url=URL, expected_sha256=sha256(raw).hexdigest(),
        quest_id=QUEST, expected_quest_name=QUEST_NAME, expected_giver_name=GIVER, observed_utc="2026-11-20T00:00:00Z", **kwargs)


def test_explicit_start_marker_retains_scalar_alternatives_and_exact_json_offsets():
    raw = quest_page()
    result = parsed(raw)
    assert result.quest_id == QUEST and result.quest_name == QUEST_NAME and result.npc_id == NPC and result.npc_name == GIVER
    assert (result.provider_area_key, result.zone, result.level_index) == ("28", "Western Plaguelands", 0)
    assert (result.x, result.y) == (47, 63.8) and result.live_version == "12.1.5"
    assert result.raw_bytes == raw and raw.decode()[result.json_start:result.json_stop] == result.start_json
    assert raw.decode()[result.mapper_json_start:result.mapper_json_stop] == result.mapper_json
    point = json.loads(result.start_json)
    assert point["point"] == "start" and len(point["coords"]) == 4
    assert json.loads(result.mapper_json)["objectives"]["28"]["levels"][0][1]["point"] == "end"
    with pytest.raises(FrozenInstanceError):
        result.x = 99


def test_campaign_presentation_preserves_explicit_start_and_all_alternative_coordinates():
    raw = quest_page(campaign=True)
    result = parsed(raw)
    marker = json.loads(result.start_json)
    assert marker["iconType"] == "campaign" and marker["point"] == "start"
    assert result.npc_id == NPC and (result.x, result.y) == (47, 63.8)
    assert [result.x, result.y] == marker["coord"] and marker["coord"] in marker["coords"]
    assert len(marker["coords"]) == 4 and result.raw_bytes == raw
    assert raw.decode()[result.json_start:result.json_stop] == result.start_json


@pytest.mark.parametrize("decoration", ["questnormal", "quest-campaign-available"])
def test_known_start_icons_are_decoration_not_an_alternative_role(decoration):
    raw = quest_page(campaign=True).replace(b"quest-campaign-available", decoration.encode())
    assert parsed(raw).npc_id == NPC
    with pytest.raises(ValueError):
        parsed(raw.replace(b"Start:", b"End:"))


@pytest.mark.parametrize("icon", ["quest-campaign-turnin", "quest-campaign-unrecognized"])
def test_unqualified_campaign_decorations_still_reject(icon):
    raw = quest_page(campaign=True).replace(b"quest-campaign-available", icon.encode())
    with pytest.raises(ValueError):
        parsed(raw)


@pytest.mark.parametrize("value", [None, True, "unknown", "later-phase"])
def test_unknown_marker_icon_context_is_not_silently_ignored(value):
    mapper = json.loads(parsed().mapper_json)
    mapper["objectives"]["28"]["levels"][0][0]["iconType"] = value
    with pytest.raises(ValueError, match="phase context is unqualified"):
        parsed(quest_page(mapper=mapper, campaign=True))


@pytest.mark.parametrize("case", [0, 1])
def test_actual_retained_quest_starts_parse_without_network(case):
    if not (RETAINED / "findings.json").exists():
        pytest.skip("Local investigative originals are not shipped as fixtures")
    record = json.loads((RETAINED / "findings.json").read_text())["cases"][case]
    raw = (RETAINED / record["raw_file"]).read_bytes()
    start = record["quest_declared_start_records"][0]
    result = parse_wowhead_quest_start(raw, source_url=record["canonical_url"], expected_sha256=record["source_raw_sha256"],
        quest_id=record["quest_id"], expected_quest_name=record["page_identity"]["name"], expected_giver_name=start["name"],
        observed_utc="2026-11-20T00:00:00Z")
    assert result.npc_id == start["id"] and [result.x, result.y] == start["coord"]
    assert json.loads(result.start_json)["coords"] == start["coords"]


@pytest.mark.parametrize("fault", [
    "quest_id", "quest_name", "giver_name", "sidebar_id", "sidebar_name", "end_only", "object_start", "multiple_start",
    "conflicting_start", "phase", "floor", "location_phase", "not_mappable", "not_member", "nonfinite", "bad_alternate",
    "classic", "canonical", "hash", "missing_sidebar", "sidebar_qualifier", "sidebar_alternative", "conflicting_name", "duplicate_json",
])
@pytest.mark.parametrize("campaign", [False, True])
def test_quest_start_rejects_wrong_identity_role_ambiguity_or_unqualified_coordinates(fault, campaign):
    raw = quest_page(campaign=campaign)
    mapper = json.loads(parsed(raw).mapper_json)
    level = mapper["objectives"]["28"]["levels"][0]
    if fault in {"quest_id", "quest_name", "giver_name", "sidebar_id", "sidebar_name"}:
        raw = quest_page(campaign=campaign, **{"quest_id": {"quest_id": 777}, "quest_name": {"quest_name": "Another quest"},
            "giver_name": {"giver_name": "Another giver"}, "sidebar_id": {"sidebar_npc_id": 777},
            "sidebar_name": {"sidebar_giver_name": "Another giver"}}[fault])
    elif fault == "classic":
        raw = raw.replace(b'"Live"', b'"Classic"')
    elif fault == "canonical":
        raw = raw.replace(b'www.wowhead.com/quest=', b'www.wowhead.com/classic/quest=')
    elif fault == "hash":
        with pytest.raises(ValueError):
            parse_wowhead_quest_start(raw + b"changed", source_url=URL, expected_sha256=sha256(raw).hexdigest(),
                quest_id=QUEST, expected_quest_name=QUEST_NAME, expected_giver_name=GIVER, observed_utc="now")
        return
    elif fault == "missing_sidebar":
        raw = raw.replace(b'Start:', b'End:')
    elif fault == "sidebar_qualifier":
        raw = raw.replace(b'[/url][/li]', b'[/url] (only after a later quest)[/li]', 1)
    elif fault == "sidebar_alternative":
        raw = raw.replace(b'[/url][/li]', b'[/url] or [url=/npc=999/other]Other giver[/url][/li]', 1)
    elif fault == "conflicting_name":
        raw = raw.replace(b'"name_enus": "Scourge First... Alliance Later"', b'"name_enus": "Another quest"')
    elif fault == "duplicate_json":
        raw = raw.replace(b'"typeId": 26921', b'"typeId": 777, "typeId": 26921')
    else:
        if fault == "end_only":
            level[0]["point"] = "end"
        elif fault == "object_start":
            level[0]["type"] = 2
        elif fault in {"multiple_start", "conflicting_start"}:
            level.append(deepcopy(level[0]))
            if fault == "conflicting_start":
                level[-1]["coord"] = [45.2, 72.6]
        elif fault == "phase":
            level[0]["phase"] = "later"
        elif fault == "floor":
            mapper["objectives"]["28"]["levels"] = [[], level]
        elif fault == "location_phase":
            mapper["objectives"]["28"]["phase"] = "later"
        elif fault == "not_mappable":
            mapper["objectives"]["28"]["mappable"] = 0
        elif fault == "not_member":
            level[0]["coord"] = [20, 20]
        elif fault == "nonfinite":
            level[0]["coord"] = [float("nan"), 20]
        else:
            level[0]["coords"].append([True, 20])
        raw = quest_page(mapper=mapper, campaign=campaign)
    with pytest.raises(ValueError):
        parsed(raw)


def test_quest_provider_replay_and_npc_fetch_share_attempt_guard_and_namespace(tmp_path):
    guard = Guard(limit=2)
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=quest_page() if '/quest=' in req.url.path else page()), guard=guard)
    result = provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest")
    assert provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest") == result
    assert provider.snapshot_metadata("quest")["quest_id"] == QUEST
    with pytest.raises(CoordinatesUnavailable, match="operation_identity_changed"):
        provider.fetch(44454, "Field Agent Kaartish", operation_id="quest")
    provider.fetch(44454, "Field Agent Kaartish", operation_id="npc")
    with pytest.raises(CoordinatesUnavailable, match="source_attempt_limit"):
        provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="another")
    with pytest.raises(CoordinatesUnavailable, match="operation_identity_changed"):
        provider.fetch_quest_start(QUEST, QUEST_NAME, "Another giver", operation_id="quest")
    assert len(calls) == 2 and len(guard.claims) == 2


@pytest.mark.parametrize("field", ["quest_id", "npc_id", "x", "start_json_sha256", "schema_version"])
def test_quest_receipt_identity_or_selected_marker_tampering_cannot_replay(tmp_path, field):
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=quest_page()))
    provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest")
    path = provider.receipt_path("quest")
    receipt = json.loads(path.read_text())
    receipt[field] = 777 if field in {"quest_id", "npc_id", "x"} else "changed"
    path.write_text(json.dumps(receipt))
    with pytest.raises(CoordinatesUnavailable, match="retained_response_changed"):
        provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest")
    assert len(calls) == 1


def test_quest_provider_redirect_and_expired_replay_preserve_receipt_and_raw_bytes(tmp_path):
    now = [100.0]
    provider, calls = client(tmp_path, lambda req: httpx.Response(302, headers={"Location": URL})
        if req.url.path == f"/quest={QUEST}" else httpx.Response(200, content=quest_page()),
        clock=lambda: now[0], deadline=110)
    result = provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest")
    receipt = provider.receipt_path("quest").read_bytes()
    now[0] = 200
    assert provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest") == result
    assert provider.receipt_path("quest").read_bytes() == receipt and len(calls) == 2
    provider.raw_path(result.raw_sha256).write_bytes(quest_page() + b"changed")
    with pytest.raises(CoordinatesUnavailable, match="retained_response_changed"):
        provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest")
    assert len(calls) == 2
