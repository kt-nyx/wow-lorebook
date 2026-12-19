"""Read an explicit Live quest-start marker from retained provider originals."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

LEGACY_PAGE_ENVIRONMENT = "retained_live_page_environment.v1"
CURRENT_PAGE_ENVIRONMENT = "retained_live_page_environment.v2"


def live_page_environment_span(text: str, *, entity_type: str,
                               policy: str = CURRENT_PAGE_ENVIRONMENT) -> tuple[int, int]:
    """Validate the detail page's own JSON context, not incidental page strings.

    The legacy branch exists only to reproduce authenticated old receipts. The
    current context is the provider's uniquely identified application/json
    element; JSON key order and unrelated keys do not change its meaning.
    Its labels identify the page environment, never a coordinate-dataset build.
    """
    if policy == LEGACY_PAGE_ENVIRONMENT:
        old = re.search(r'"dataEnv"\s*:\s*"Live"\s*,\s*"dataTree"\s*:\s*"Retail"', text)
        if old is None:
            raise ValueError("Provider is not verified Live Retail")
        return old.start(), old.end()
    if policy != CURRENT_PAGE_ENVIRONMENT or entity_type not in {"NPC", "Quest"}:
        raise ValueError("Unknown provider page-environment policy or entity type")
    elements = BeautifulSoup(text, "html.parser").find_all("script", id="data.WAS.init")
    if len(elements) != 1 or elements[0].get("type", "").casefold() != "application/json":
        raise ValueError("Provider has no unique structured detail-page environment")
    original = elements[0].string or elements[0].get_text()

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("Ambiguous provider page-environment JSON keys")
        return value

    payload = json.loads(original, object_pairs_hook=unique_object)
    context = payload.get("targetData") if isinstance(payload, dict) else None
    expected = {"channelGroup": "Database Detail", "channelName": entity_type,
                "entityType": entity_type, "game": "WoW", "universe": "Warcraft",
                "dataEnv": "Live", "dataTree": "Retail"}
    if not isinstance(context, dict) or any(context.get(key) != value for key, value in expected.items()):
        raise ValueError("Provider detail-page context is not verified Live Retail for the requested entity")
    spans = list(re.finditer(re.escape(original), text))
    if len(spans) != 1:
        raise ValueError("Provider page-environment original span is ambiguous")
    return spans[0].start(), spans[0].end()


@dataclass(frozen=True)
class RetainedQuestStart:
    source_url: str
    quest_id: int
    quest_name: str
    npc_id: int
    npc_name: str
    provider_area_key: str
    zone: str
    level_index: int
    x: float
    y: float
    raw_sha256: str
    observed_utc: str
    live_version: str
    start_json: str
    json_start: int
    json_stop: int
    mapper_json: str
    mapper_json_start: int
    mapper_json_stop: int
    raw_bytes: bytes = field(repr=False)


def _name(value: str) -> str:
    return " ".join(value.split()).casefold()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate provider JSON member")
        result[key] = value
    return result


_DECODER = json.JSONDecoder(object_pairs_hook=_unique_object)


def _json_after(text: str, pattern: str) -> tuple[Any, int, int]:
    matches = list(re.finditer(pattern, text))
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous quest provider data")
    start = matches[0].end()
    while start < len(text) and text[start].isspace():
        start += 1
    value, stop = _DECODER.raw_decode(text, start)
    return value, start, stop


def _requested_gatherer(text: str, quest_id: int, *, allow_unrelated: bool) -> tuple[Any, int, int]:
    pattern = r"\bWH\.Gatherer\.addData\(5\s*,\s*1\s*,\s*"
    if not allow_unrelated:
        # The original coordinate policy keeps its global-call interpretation.
        return _json_after(text, pattern)
    selected = []
    for match in re.finditer(pattern, text):
        start = match.end()
        while start < len(text) and text[start].isspace():
            start += 1
        value, stop = _DECODER.raw_decode(text, start)
        if not isinstance(value, dict):
            raise ValueError("Quest Gatherer payload is not an object")
        if str(quest_id) in value:
            selected.append((value, start, stop))
    if not selected:
        raise ValueError("Missing or ambiguous requested quest Gatherer data")
    if len(selected) > 1:
        def target_json(candidate: tuple[Any, int, int]) -> str:
            return json.dumps(candidate[0][str(quest_id)], sort_keys=True,
                              separators=(",", ":"), ensure_ascii=False, allow_nan=False)

        target = target_json(selected[0])
        if any(target_json(candidate) != target for candidate in selected[1:]):
            raise ValueError("Conflicting requested quest Gatherer data")
    # Repeated identical target records are corroboration, not ambiguity.
    # Keep the first eligible complete call and its exact original JSON span.
    return selected[0]


@dataclass(frozen=True)
class QuestPageIdentity:
    """Identity-only parse, before a giver or a map can qualify the offer."""

    text: str = field(repr=False)
    quest_name: str
    live_version: str
    page: dict[str, Any]
    record: dict[str, Any]
    gatherer: dict[str, Any]
    page_start: int
    page_stop: int
    record_start: int
    record_stop: int
    gatherer_start: int
    gatherer_stop: int
    environment_start: int
    environment_stop: int


def parse_wowhead_quest_identity(
    raw_bytes: bytes, *, source_url: str, expected_sha256: str, quest_id: int,
    expected_quest_name: str, allow_unrelated_gatherers: bool = False,
    page_environment_policy: str = CURRENT_PAGE_ENVIRONMENT,
) -> QuestPageIdentity:
    """Verify one retained Live quest without requiring its Start role or map."""
    parsed = urlsplit(source_url)
    if (type(quest_id) is not int or quest_id <= 0 or not expected_quest_name.strip()
            or parsed.scheme != "https" or parsed.netloc != "www.wowhead.com" or parsed.query or parsed.fragment
            or re.fullmatch(rf"/quest={quest_id}(?:/[^/\s]+)?", parsed.path) is None
            or len(raw_bytes) > 2_000_000 or sha256(raw_bytes).hexdigest() != expected_sha256):
        raise ValueError("Quest requires exact retained bytes and canonical Live quest identity")
    text = raw_bytes.decode("utf-8")
    canonicals = BeautifulSoup(text, "html.parser").find_all("link", rel="canonical")
    if len(canonicals) != 1 or canonicals[0].get("href") != source_url:
        raise ValueError("Quest canonical identity is unverified")
    environment_start, environment_stop = live_page_environment_span(text, entity_type="Quest", policy=page_environment_policy)
    versions = re.findall(r"Currently viewing the Live \(([^)]+)\) version", text)
    if len(set(versions)) != 1:
        raise ValueError("Quest Live version is missing or conflicting")
    page, page_start, page_stop = _json_after(text, r"\bg_pageInfo\s*=\s*")
    record, record_start, record_stop = _json_after(text, rf"\$\.extend\(g_quests\[{quest_id}\]\s*,\s*")
    gatherer, gatherer_start, gatherer_stop = _requested_gatherer(
        text, quest_id, allow_unrelated=allow_unrelated_gatherers)
    if (not isinstance(page, dict) or type(page.get("type")) is not int or page["type"] != 5
            or type(page.get("typeId")) is not int or page["typeId"] != quest_id
            or not isinstance(record, dict) or type(record.get("id")) is not int or record["id"] != quest_id
            or not isinstance(gatherer, dict) or not isinstance(gatherer.get(str(quest_id)), dict)):
        raise ValueError("Quest data identity does not match the requested quest")
    names = [page.get("name"), record.get("name"), gatherer[str(quest_id)].get("name_enus")]
    if any(not isinstance(name, str) or _name(name) != _name(expected_quest_name) for name in names):
        raise ValueError("Quest name conflicts with the source-observed quest")
    return QuestPageIdentity(text=text, quest_name=page["name"], live_version=versions[0],
        page=page, record=record, gatherer=gatherer, page_start=page_start, page_stop=page_stop,
        record_start=record_start, record_stop=record_stop, gatherer_start=gatherer_start, gatherer_stop=gatherer_stop,
        environment_start=environment_start, environment_stop=environment_stop)


def _coordinate(value: Any) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(type(number) in {int, float} and math.isfinite(number) and 0 <= number <= 100 for number in value))


def _sidebar_start_npc(sidebar: str) -> tuple[int, str] | None:
    """Read a unique literal Start link with known presentational decorations."""
    items = [item for item in re.findall(r"\[li\](.*?)\[/li\]", sidebar, re.DOTALL)
             if re.search(r"\bStart:", item)]
    if len(items) != 1 or len(re.findall(r"\bStart:", sidebar)) != 1:
        return None
    icon = (r'\[img src=https://wow\.zamimg\.com/images/wow/TextureAtlas/live/'
            r'(?:questnormal|quest-campaign-available)\.png '
            r'style="vertical-align: middle; max-height: 1\.5em;"\]')
    match = re.fullmatch(
        rf"\s*(?:{icon}\s*)?Start:\s*\[url=/npc=([1-9]\d*)(?:/[^\]\s]+)?\]([^\[]+)\[/url\]\s*",
        items[0])
    if match is None or not match[2].strip():
        return None
    return int(match[1]), match[2].strip()


def parse_wowhead_quest_start(
    raw_bytes: bytes, *, source_url: str, expected_sha256: str, quest_id: int,
    expected_quest_name: str, expected_giver_name: str, observed_utc: str,
    allow_unrelated_gatherers: bool = False,
    page_environment_policy: str = CURRENT_PAGE_ENVIRONMENT,
) -> RetainedQuestStart:
    """Require one NPC Start role and its scalar marker, never choose a spawn.

    The provider area key is not UiMapID. Alternative coordinates stay in the
    retained mapper; this marker alone does not prove their phase applicability.
    No JavaScript is evaluated and no source is fetched.
    """
    if not expected_giver_name.strip():
        raise ValueError("Quest start requires a source-observed giver name")
    identity = parse_wowhead_quest_identity(raw_bytes, source_url=source_url, expected_sha256=expected_sha256,
        quest_id=quest_id, expected_quest_name=expected_quest_name,
        allow_unrelated_gatherers=allow_unrelated_gatherers, page_environment_policy=page_environment_policy)
    text = identity.text

    # Quick Facts is a JSON string passed to this fixed provider markup call.
    # Decode the string as data, never execute its surrounding JavaScript.
    facts = []
    for match in re.finditer(r"\bWH\.markup\.printHtml\(\s*", text):
        value, stop = _DECODER.raw_decode(text, match.end())
        if isinstance(value, str) and re.match(r'\s*,\s*"infobox-contents-0"', text[stop:]):
            facts.append(value)
    if len(facts) != 1:
        raise ValueError("Quest has no unique explicit sidebar Start role")
    sidebar = _sidebar_start_npc(facts[0])
    if sidebar is None or _name(sidebar[1]) != _name(expected_giver_name):
        raise ValueError("Quest sidebar Start giver does not match the observed giver")
    npc_id = sidebar[0]

    mapper, mapper_start, mapper_stop = _json_after(text, r"\bnew\s+Mapper\(\s*")
    if not isinstance(mapper, dict) or not isinstance(mapper.get("objectives"), dict):
        raise ValueError("Quest start mapper is unavailable")
    if set(mapper) - {"parent", "objectives", "zoneparent", "zones", "missing"}:
        raise ValueError("Quest mapper has unqualified context")
    starts: list[tuple[str, dict[str, Any], int, dict[str, Any]]] = []
    for area, location in mapper["objectives"].items():
        if not isinstance(location, dict) or not isinstance(location.get("levels"), list):
            raise ValueError("Quest mapper location is malformed")
        for level_index, level in enumerate(location["levels"]):
            if not isinstance(level, list) or any(not isinstance(point, dict) for point in level):
                raise ValueError("Quest mapper points are malformed")
            starts.extend((area, location, level_index, point) for point in level if point.get("point") == "start")
    if len(starts) != 1:
        raise ValueError("Quest has absent or multiple declared start records")
    area, location, level_index, start = starts[0]
    if (not re.fullmatch(r"[1-9]\d*", area) or not isinstance(location.get("zone"), str) or not location["zone"].strip()
            or type(location.get("mappable")) is not int or location["mappable"] != 1
            or set(location) - {"zone", "mappable", "levels"} or level_index != 0 or len(location["levels"]) != 1
            or set(start) - {"type", "point", "name", "coord", "coords", "id", "reactalliance", "reacthorde", "iconType"}
            or ("iconType" in start and start["iconType"] != "campaign")
            or type(start.get("type")) is not int or start["type"] != 1
            or type(start.get("id")) is not int or start["id"] != npc_id
            or not isinstance(start.get("name"), str) or _name(start["name"]) != _name(expected_giver_name)):
        raise ValueError("Quest start NPC, location or phase context is unqualified")
    if (not _coordinate(start.get("coord")) or not isinstance(start.get("coords"), list) or not start["coords"]
            or any(not _coordinate(coord) for coord in start["coords"]) or start["coord"] not in start["coords"]):
        raise ValueError("Quest scalar start coordinate is not a finite member of its original coordinates")

    # Find the exact selected object in the retained JSON, ignoring braces in
    # string values. Its unique Start role has already been checked above.
    spans = []
    quoted = escaped = False
    for index in range(mapper_start, mapper_stop):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "{":
            value, stop = _DECODER.raw_decode(text, index)
            if value == start:
                spans.append((index, stop))
    if len(spans) != 1:
        raise ValueError("Quest start original JSON span is ambiguous")
    json_start, json_stop = spans[0]
    return RetainedQuestStart(source_url=source_url, quest_id=quest_id, quest_name=identity.quest_name,
        npc_id=npc_id, npc_name=start["name"], provider_area_key=area, zone=location["zone"], level_index=level_index,
        x=float(start["coord"][0]), y=float(start["coord"][1]), raw_sha256=expected_sha256,
        observed_utc=observed_utc, live_version=identity.live_version, start_json=text[json_start:json_stop],
        json_start=json_start, json_stop=json_stop, mapper_json=text[mapper_start:mapper_stop],
        mapper_json_start=mapper_start, mapper_json_stop=mapper_stop, raw_bytes=raw_bytes)
