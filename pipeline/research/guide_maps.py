"""Resolve a giver's source-observed coordinates against one qualified UiMap build.

The catalog establishes map identity, never a quest giver's position. Both are
required. A name, legacy AreaID or objective coordinate cannot stand in for that
position, and an unresolved result never acquires a guessed map center.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlsplit

import mwparserfromhell
from pydantic import Field

from pipeline.contracts.guide_v2 import ID, MapTarget
from pipeline.research.guide_quest_coordinates import (
    CURRENT_PAGE_ENVIRONMENT,
    LEGACY_PAGE_ENVIRONMENT,
    live_page_environment_span,
)
from pipeline.research.library import SourceLibrary
from pipeline.research.models import EditorialModel, Text

if TYPE_CHECKING:
    from pipeline.research.guide_quest_coordinates import RetainedQuestStart

LEGACY_MAP_QUALIFICATION = "retained_live_map_qualification.v1"
CURRENT_MAP_QUALIFICATION = "retained_live_map_qualification.v2"
MAP_QUALIFICATION_REVIEW_POLICY = """For a map result explicitly qualified under retained_live_map_qualification.v2,
the approved source-admission rule permits an unknown coordinate-dataset version
when the retained Live Retail proof chain and literal UiMap identity pass all
other checks. page_environment_version is a page label, not dataset-build proof.
Do not reject such a point solely for an unknown dataset version or a differing
page/catalog label, and do not claim those builds are equal. The policy is an
admission rule, not evidence that any point is accurate: independently check the
actual giver, quest/start, faction, local frame, map identity, coordinates and
ambiguities, and reject real source/dataset/environment conflicts. Unlabelled
historical map records retain their original v1 qualification and grades; this
rule does not retroactively approve them or complete a guide.
"""


def retained_map_qualification_policy(resolution: MapResolution) -> str:
    """Select only the policy recorded by an already authenticated map result.

    Unlabelled historical records retain their original page-version equality
    rule. New source admission defaults to v2; importing an old map is not an
    opportunity to regrade it under that changed contract.
    """
    policy = (resolution.coordinate_provenance or {}).get("qualification_policy", LEGACY_MAP_QUALIFICATION)
    if policy not in {LEGACY_MAP_QUALIFICATION, CURRENT_MAP_QUALIFICATION}:
        raise ValueError("Unknown retained map qualification policy")
    return policy


def _live_retail_page_environment(raw: bytes, *, entity_type: str) -> None:
    """Check literal page environment; unrelated navigation is not a dataset version."""
    live_page_environment_span(raw.decode("utf-8"), entity_type=entity_type)


def _historical_location_heading(headings: Collection[str]) -> bool:
    """Explicit historical section labels cannot qualify an unscoped point."""
    return any(value.strip().casefold().rstrip(":") in {
        "history", "historical", "historical locations", "former locations", "removed", "classic only",
    } for value in headings)


def original_npc_template_identity(library: SourceLibrary, row: dict[str, Any], npc_id: int) -> bool:
    """Recognize a literal NPC link or an explicitly requested NPC2/NPC3 member.

    This is the raw original of the existing Elinks-NPC numeric field, not a
    search for an arbitrary number or an expansion of an unknown template.
    A slice of a block with several identities cannot stand in for the whole
    block. Callers still require offered proof and the giver's document.
    """
    capture = getattr(library, "_captures", {}).get(row["document_id"])
    block_id = row.get("block_id")
    member = None
    if row.get("field_id"):
        unit = getattr(library, "_field_units", {}).get(row["document_id"], {}).get(row["field_id"], {})
        member = unit.get("field_name", "").strip()
        group = unit.get("field_group", "").strip().casefold()
        members = {"elinks-npc2": {"1", "2"}, "elinks-npc3": {"1", "2", "3"}}
        if (member not in members.get(group, set())
                or unit.get("parent_context_status") != "resolved" or row.get("start") != 0
                or row.get("end") != len(unit.get("text", "")) or row["text"] != unit.get("text")):
            return False
        block_id = unit.get("parent_block_id")
    block = next((block for block in capture.blocks if block.id == block_id), None) if capture else None
    if block is None or (member is None and (row.get("start") != 0
            or row.get("end") != len(block.text) or row["text"] != block.text)):
        return False
    nodes = mwparserfromhell.parse(block.text.strip()).nodes
    if len(nodes) != 1 or not isinstance(nodes[0], mwparserfromhell.nodes.Template):
        return False
    template = nodes[0]
    name = str(template.name).strip().casefold()
    if name == "elinks-npc" and member is None:
        return (len(template.params) == 1
                and str(template.params[0].name).strip() == "1"
                and str(template.params[0].value).strip() == str(npc_id))
    values = {str(param.name).strip(): str(param.value).strip() for param in template.params}
    identity_keys = {"elinks-npc2": {"1", "2"}, "elinks-npc3": {"1", "2", "3"}}.get(name)
    # NPC3 pairs its explicit IDs with optional location labels. Labels are
    # metadata only: neither their text nor their position establishes an ID,
    # a current version, or a location qualified for a map.
    location_keys = {"loc1", "loc2", "loc3"} if name == "elinks-npc3" else set()
    if (identity_keys is None or len(template.params) != len(values)
            or (member is not None and (member not in identity_keys or group != name))
            or not identity_keys <= set(values) or set(values) - identity_keys - location_keys
            or not all(re.fullmatch(r"[1-9]\d*", values[key]) for key in identity_keys)):
        return False
    # Membership permits lookup, never a current-version choice by position.
    return (values[member] == row["text"].strip() == str(npc_id) if member is not None
            else str(npc_id) in {values[key] for key in identity_keys})


def _original_npc_location(library: SourceLibrary, row: dict[str, Any], giver_name: str) -> str | None:
    """Read a literal location parameter from one whole, named NPC box.

    Capture reads can deliver the complete original box before its individual
    fields are inspected. This does not promote a substring, biography mention
    or a location hidden inside a conditional template into location proof.
    """
    capture = getattr(library, "_captures", {}).get(row["document_id"])
    block_id = row.get("block_id")
    if capture and row.get("field_id"):
        field = next((item for item in capture.fields if item.id == row["field_id"]), None)
        unit = getattr(library, "_field_units", {}).get(row["document_id"], {}).get(row["field_id"], {})
        if (field is None or field.group.strip().casefold() != "npcbox" or field.name.strip().casefold() != "location"
                or row.get("start") != 0 or row.get("end") != len(field.text) or row["text"] != field.text
                or unit.get("parent_context_status") != "resolved"):
            return None
        block_id = unit.get("parent_block_id")
    block = next((item for item in capture.blocks if item.id == block_id), None) if capture else None
    if (block is None or row.get("phase") or _historical_location_heading(row.get("headings", []))
            or (not row.get("field_id") and (
            row.get("start") != 0 or row.get("end") != len(block.text) or row["text"] != block.text))):
        return None
    nodes = mwparserfromhell.parse(block.text).nodes
    boxes = [node for node in nodes if isinstance(node, mwparserfromhell.nodes.Template)]
    if (len(boxes) != 1 or str(boxes[0].name).strip().casefold() != "npcbox"
            or any(node is not boxes[0] and (not isinstance(node, mwparserfromhell.nodes.Text)
                   or str(node).strip() not in {"", "__NOTOC__"}) for node in nodes)):
        return None
    names = [str(param.value).strip() for param in boxes[0].params if str(param.name).strip().casefold() == "name"]
    locations = [str(param.value) for param in boxes[0].params
                 if str(param.name).strip().casefold() == "location"]
    if len(names) != 1 or names[0].casefold() != giver_name.casefold() or len(locations) != 1:
        return None
    if row.get("field_id") and row["text"].strip() != locations[0].strip():
        return None
    return locations[0]


@dataclass(frozen=True)
class _LocationPoint:
    x: float
    y: float
    region: str
    clause_start: int
    clause_stop: int
    point_start: int
    point_stop: int
    faction: str | None
    names: frozenset[str]


def _location_clauses(text: str) -> list[tuple[int, int]]:
    """Split only literal top-level separators, never template/link contents."""
    boundaries = [(0, 0)]
    offset = 0
    for node in mwparserfromhell.parse(text).nodes:
        source = str(node)
        if isinstance(node, mwparserfromhell.nodes.Text):
            boundaries.extend((offset + match.start(), offset + match.end()) for match in re.finditer(r"[;\n]", source))
        elif (isinstance(node, mwparserfromhell.nodes.Tag) and str(node.tag).strip().casefold() == "br"
              and not node.attributes):
            boundaries.append((offset, offset + len(source)))
        offset += len(source)
    boundaries.append((len(text), len(text)))
    clauses = []
    for (_, start), (stop, _) in zip(boundaries, boundaries[1:]):
        raw = text[start:stop]
        left, right = start + len(raw) - len(raw.lstrip()), stop - (len(raw) - len(raw.rstrip()))
        if left < right:
            clauses.append((left, right))
    return clauses


def _parse_location_clause(text: str, start: int, stop: int, *, npc: bool) -> _LocationPoint:
    source = text[start:stop]
    label = None if npc else re.match(r"(Alliance|Horde|Shared|Both|Neutral)\s*:\s*", source, re.I)
    faction = {"both": "shared", "neutral": "shared"}.get(label[1].casefold(), label[1].casefold()) if label else None
    content_start = start + (label.end() if label else 0)
    nodes = mwparserfromhell.parse(text[content_start:stop]).nodes
    points, names, other_text, links = [], set(), [], 0
    offset = content_start
    for node in nodes:
        source = str(node)
        if isinstance(node, mwparserfromhell.nodes.Template):
            if str(node.name).strip().casefold() not in {"co", "coords"}:
                raise ValueError("Coordinate clause has an unsupported conditional/template wrapper")
            if len(node.params) != 3 or [str(param.name).strip() for param in node.params] != ["1", "2", "3"]:
                raise ValueError("Coordinate template needs exactly three literal x/y/region parameters")
            x, y, region = [str(param.value).strip() for param in node.params]
            if not all(re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+)", value) for value in (x, y)):
                raise ValueError("Coordinates are not finite percentages in the declared map space")
            points.append((float(x), float(y), region, offset, offset + len(source)))
        elif isinstance(node, mwparserfromhell.nodes.Wikilink):
            links += 1
            names.add(str(node.title).partition("#")[0].strip().casefold())
            if node.text is not None:
                names.add(str(node.text).strip().casefold())
        elif isinstance(node, mwparserfromhell.nodes.Text):
            other_text.append(source)
        else:
            raise ValueError("Coordinate clause has unsupported formatting or conditional structure")
        offset += len(source)
    if len(points) != 1:
        raise ValueError("Coordinate clause has absent or multiple unqualified points")
    remaining = "".join(other_text).strip(" \t\r\n,()")
    if npc:
        if remaining:
            raise ValueError("NPC location has an unsupported historical/conditional qualifier")
    elif links == 0 and remaining:
        names.add(remaining.casefold())
    elif links != 1 or remaining:
        raise ValueError("Start clause must identify one exact giver without unsupported qualifiers")
    x_value, y_value, region, point_start, point_stop = points[0]
    if not math.isfinite(x_value) or not math.isfinite(y_value) or not 0 <= x_value <= 100 or not 0 <= y_value <= 100:
        raise ValueError("Coordinates are not finite percentages in the declared map space")
    return _LocationPoint(x_value, y_value, region, start, stop, point_start, point_stop, faction, frozenset(names))


def _quest_coordinate_context(library: SourceLibrary, row: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Canonical context can reject a cropped proof; it cannot deliver facts."""
    doc, field_id = row["document_id"], row.get("field_id")
    capture = getattr(library, "_captures", {}).get(doc)
    unit = getattr(library, "_field_units", {}).get(doc, {}).get(field_id)
    if (capture is None or unit is None or unit.get("parent_context_status") != "resolved"
            or unit.get("field_group", "").strip().casefold() not in {"questbox", "quest box", "infobox quest"}
            or unit["text"][row["start"]:row["end"]] != row["text"]):
        raise ValueError("Coordinates need a source-bound complete Start field context")
    if _historical_location_heading(unit.get("headings", [])):
        raise ValueError("Start field belongs to an unsupported historical section")
    parent = next((block for block in capture.blocks if block.id == unit.get("parent_block_id")), None)
    nodes = mwparserfromhell.parse(parent.text).nodes if parent is not None else []
    contexts = {context.id: context for context in capture.contexts}
    owners = {context_id for context_id, scope in unit["_scopes"]
              if contexts[context_id].kind == "template"
              and contexts[context_id].text.strip().casefold() == unit["field_group"].strip().casefold()
              and scope.target_kind == "field" and scope.target_id == field_id}
    if len(owners) != 1 or parent is None:
        raise ValueError("Start field needs one canonical Questbox owner")
    owner = contexts[next(iter(owners))]
    ranges = {(scope.start, scope.stop) for scope in owner.scope
              if scope.target_kind == "block" and scope.target_id == parent.id}
    boxes = []
    offset = 0
    for node in nodes:
        stop = offset + len(str(node))
        if isinstance(node, mwparserfromhell.nodes.Template) and (offset, stop) in ranges:
            boxes.append(node)
        offset = stop
    if len(boxes) != 1 or str(boxes[0].name).strip().casefold() != unit["field_group"].strip().casefold():
        raise ValueError("Start field has an unsupported enclosing historical/conditional context")
    # Ordinary following prose does not enclose this owner. A prefix may govern
    # it, so an unsupported preceding label cannot be erased by a field read.
    for node in nodes:
        if node is boxes[0]:
            break
        if not isinstance(node, mwparserfromhell.nodes.Text) or str(node).strip() not in {"", "__NOTOC__"}:
            raise ValueError("Start field has an unsupported preceding historical/conditional context")
    values = [str(param.value) for param in boxes[0].params
              if str(param.name).strip().casefold() == unit["field_name"].strip().casefold()]
    if values != [unit["text"]]:
        raise ValueError("Start field owner is duplicated or differs from its canonical original")
    return unit["text"], unit


def _coordinate_scope(library: SourceLibrary, row: dict[str, Any], unit: dict[str, Any], *,
                      start: int, stop: int, faction: str) -> None:
    capture = getattr(library, "_captures")[row["document_id"]]
    contexts = {context.id: context for context in capture.contexts}
    for context_id, scope in unit["_scopes"]:
        context = contexts[context_id]
        if scope.start is not None and (scope.stop <= start or scope.start >= stop):
            continue
        if context.kind in {"notice", "edition", "tab", "quest_phase", "speaker"}:
            if context.kind not in {"tab", "quest_phase"} or context.text.strip().casefold() != faction:
                raise ValueError("Coordinate clause has an unsupported historical/conditional source scope")
            if not any(span["kind"] == context.kind and span["text"] == context.text
                       and not span.get("text_truncated") for span in row.get("context_spans", [])):
                raise ValueError("Coordinate clause's qualifying scope was not delivered")


def _source_route_matches(library: SourceLibrary, row: dict[str, Any], *, giver_name: str, faction: str) -> bool:
    """A faction word inside someone's name is not a route eligibility label."""
    try:
        text, unit = _quest_coordinate_context(library, row)
        for start, stop in _location_clauses(text):
            if row["start"] > start or row["end"] < stop:
                continue
            _coordinate_scope(library, row, unit, start=start, stop=stop, faction=faction)
            source = text[start:stop]
            label = re.match(r"(Alliance|Horde)\s*:\s*", source, re.I)
            scoped = any(span.get("covers_excerpt") and span.get("kind") in {"tab", "quest_phase"}
                         and span.get("text", "").strip().casefold() == faction
                         for span in row.get("context_spans", []))
            if not ((label and label[1].casefold() == faction) or (label is None and scoped)):
                continue
            nodes = mwparserfromhell.parse(source[label.end():] if label else source).nodes
            links = [node for node in nodes if isinstance(node, mwparserfromhell.nodes.Wikilink)]
            if any(not isinstance(node, (mwparserfromhell.nodes.Text, mwparserfromhell.nodes.Wikilink))
                   and (not isinstance(node, mwparserfromhell.nodes.Template)
                        or str(node.name).strip().casefold() not in {"co", "coords"}) for node in nodes):
                continue
            plain = "".join(str(node) for node in nodes if isinstance(node, mwparserfromhell.nodes.Text)).strip(" \t\r\n,()")
            if not links and plain.casefold() == giver_name.casefold():
                return True
            if len(links) == 1 and not plain and giver_name.casefold() in {
                str(links[0].title).partition("#")[0].strip().casefold(),
                str(links[0].text).strip().casefold() if links[0].text is not None else "",
            }:
                return True
    except ValueError:
        return False
    return False


def _location_coordinates(library: SourceLibrary, row: dict[str, Any], *, giver_name: str, faction: str,
                          original_npc_location: str | None) -> tuple[_LocationPoint, dict[str, Any]]:
    npc = original_npc_location is not None
    if original_npc_location is not None:
        text = original_npc_location
        unit = None
    else:
        text, unit = _quest_coordinate_context(library, row)
    ranges = [(0, len(text))] if npc else _location_clauses(text)
    points = [_parse_location_clause(text, start, stop, npc=npc) for start, stop in ranges]
    if not npc and len(points) > 1 and any(point.faction is None for point in points):
        raise ValueError("Multiple Start clauses require explicit faction/giver associations")
    applicable = points if npc else [point for point in points if giver_name.casefold() in point.names
                                   and point.faction in {None, faction}]
    if len(applicable) != 1:
        raise ValueError("No unique coordinate clause binds the exact giver and faction")
    point = applicable[0]
    if not npc and (row["start"] > point.clause_start or row["end"] < point.clause_stop):
        raise ValueError("Coordinate reread omits its complete governing giver/faction clause")
    if unit is not None:
        _coordinate_scope(library, row, unit, start=point.clause_start, stop=point.clause_stop, faction=faction)
    provenance = {"source_kind": "retained_wiki_giver_coordinate_clause", "evidence_id": row["evidence_id"],
        "source_url": row["url"], "field_id": row.get("field_id"), "block_id": row.get("block_id"),
        "coordinate_space": "verified_npc_location_parameter" if npc else "canonical_start_field",
        "offset_unit": "Unicode code points", "clause_start": point.clause_start, "clause_stop": point.clause_stop,
        "coordinate_start": point.point_start, "coordinate_stop": point.point_stop,
        "original_clause": text[point.clause_start:point.clause_stop],
        "coordinate_template": text[point.point_start:point.point_stop], "giver_name": giver_name, "faction": faction}
    return point, provenance


def _quest_start_position(start: RetainedQuestStart, *, mapper: RetainedMapper,
                          observation: GiverCoordinates, location_key: str,
                          location: dict[str, Any], giver_rows: list[dict[str, Any]],
                          entry_document_id: str, library: SourceLibrary,
                          selected_offer: Any = None,
                          qualification_policy: str = CURRENT_MAP_QUALIFICATION) -> tuple[float, float, dict[str, Any]]:
    """Verify a quest's advertised start, rather than choose a generic spawn.

    A character may have several positions. Only the source's explicitly marked
    starting point for this exact offer can disambiguate that narrower action.
    It does not establish that all other appearances or phases are absent.
    """
    from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start
    from pipeline.research.guide_quest_fields import validate_quest_start_identity

    original_rows = [row for row in giver_rows if row["document_id"] == entry_document_id]
    choices = [[row for row in original_rows if row.get("field_name", "").strip().casefold() in names]
               for names in ({"id"}, {"name"}, {"start", "giver", "questgiver", "quest giver"})]
    proofs: dict[tuple[str, str, str], str] = {}
    for identity, name, giver in product(*choices) if selected_offer is None else ():
        try:
            quest_name = validate_quest_start_identity(library, {
                "document_id": entry_document_id, "quest_id": observation.quest_id,
                "quest_evidence_id": identity["evidence_id"], "quest_name_evidence_id": name["evidence_id"],
                "giver_evidence_id": giver["evidence_id"], "giver_name": observation.giver_name,
            }, {row["evidence_id"] for row in original_rows})
        except ValueError:
            continue
        # Equivalent rereads of one source field are not different owners.
        proofs[(identity["field_id"], name["field_id"], giver["field_id"])] = quest_name
    if selected_offer is not None:
        from pipeline.research.guide_quest_offers import validate_offer_variant

        offer = validate_offer_variant(library, selected_offer, {row["evidence_id"] for row in giver_rows},
                                       require_description=True)
        if (offer.raw_sha256 != start.raw_sha256 or offer.quest_id != observation.quest_id
                or selected_offer.giver_name != observation.giver_name or selected_offer.faction != observation.faction):
            raise ValueError("Quest-start marker differs from the selected exact offer binding")
        quest_name = offer.quest_name
    elif len(proofs) != 1 or observation.quest_id is None:
        raise ValueError("Quest-start coordinates require whole original ID/name/start proof from one unambiguous Questbox owner")
    else:
        quest_name = next(iter(proofs.values()))
    if observation.quest_id is None:
        raise ValueError("Quest-start coordinates require an exact quest identity")
    checked = parse_wowhead_quest_start(start.raw_bytes, source_url=start.source_url,
        expected_sha256=start.raw_sha256, quest_id=observation.quest_id,
        expected_quest_name=quest_name, expected_giver_name=observation.giver_name,
        observed_utc=start.observed_utc, allow_unrelated_gatherers=True,
        page_environment_policy=LEGACY_PAGE_ENVIRONMENT if qualification_policy == LEGACY_MAP_QUALIFICATION else CURRENT_PAGE_ENVIRONMENT)
    if checked != start:
        raise ValueError("Retained quest-start marker metadata differs from its original response")
    if (start.npc_id != mapper.npc_id or start.npc_id != observation.npc_id
            or start.npc_name.casefold() != mapper.name.casefold()
            or qualification_policy == LEGACY_MAP_QUALIFICATION and start.live_version != mapper.live_version):
        raise ValueError("Quest-start marker and NPC identity/Live version disagree")
    if qualification_policy == CURRENT_MAP_QUALIFICATION:
        _live_retail_page_environment(start.raw_bytes, entity_type="Quest")
    if (start.provider_area_key != location_key
            or start.zone.casefold() != observation.map_identity.name.casefold()
            or start.zone.casefold() != location.get("uiMapName", "").casefold()):
        raise ValueError("Quest-start marker and explicit NPC map representation disagree")
    if start.level_index != 0 or observation.map_identity.map_type != "Zone":
        raise ValueError("Quest-start floor needs an independently qualified map representation")
    coords = location.get("coords", [])
    if [start.x, start.y] not in coords:
        raise ValueError("Quest-declared starting marker is not an observed position on the NPC's explicit map")
    provenance = {
        "source_kind": "retained_live_wowhead_quest_start_marker", "source_url": start.source_url,
        "quest_id": start.quest_id, "quest_name": start.quest_name,
        "npc_id": start.npc_id, "npc_name": start.npc_name,
        "raw_sha256": start.raw_sha256, "observed_utc": start.observed_utc,
        "live_version": start.live_version, "provider_area_key": start.provider_area_key,
        "zone": start.zone, "level_index": start.level_index,
        "json_start": start.json_start, "json_stop": start.json_stop,
        "json_offset_unit": "decoded UTF-8 characters", "start_record": json.loads(start.start_json),
        "mapper_json_sha256": sha256(start.mapper_json.encode()).hexdigest(),
        "mapper_json_start": start.mapper_json_start, "mapper_json_stop": start.mapper_json_stop,
        "interpretation": "Publisher-declared starting marker for this exact offer; not a unique NPC spawn or an assertion that other phases are absent.",
    }
    if qualification_policy == CURRENT_MAP_QUALIFICATION:
        provenance.update(page_environment_version=start.live_version, coordinate_dataset_version=None,
                          version_interpretation="Page environment label, not a declared coordinate-dataset build")
    return start.x, start.y, provenance


class MapIdentity(EditorialModel):
    name: Text
    parent_ui_map_id: Annotated[int, Field(ge=0)]
    map_type: Literal["Zone", "Dungeon", "Micro"]
    map_system: Literal["World"] = "World"
    ui_map_id: Annotated[int, Field(gt=0)] | None = None
    id_namespace: Literal["ui_map", "legacy_area", "unknown"] = "ui_map"
    incarnation: Text
    depiction_key: ID
    scope_evidence_ids: list[Text]
    # Explicitly qualified depiction/floor set, supplied by source research.
    allowed_ui_map_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list)


class GiverCoordinates(EditorialModel):
    destination_id: ID
    giver_name: Text
    npc_id: Annotated[int, Field(gt=0)] | None = None
    quest_id: Annotated[int, Field(gt=0)] | None = None
    giver_evidence_ids: list[Text]
    coordinate_evidence_id: Text | None = None
    coordinate_role: Literal["giver", "objective", "unknown"]
    faction: Literal["alliance", "horde", "shared", "unknown"]
    faction_evidence_ids: list[Text]
    route_scope_evidence_ids: list[Text] = Field(default_factory=list)
    map_identity: MapIdentity


class OpeningContactCoordinates(EditorialModel):
    """An opening's explicitly directed meeting, not an offer's giver."""

    destination_id: ID
    contact_name: Text
    npc_id: Annotated[int, Field(gt=0)] | None = None
    quest_id: None = None
    contact_evidence_ids: list[Text] = Field(description=(
        "NPC identity proof only: every ID must be an original record from the validated "
        "opening contact's contact_document_id. Put narrative introduction, objective, "
        "prerequisite and eligibility proof in their existing opening/route/faction fields."
    ))
    coordinate_evidence_id: Text | None = None
    coordinate_role: Literal["opening_contact"]
    faction: Literal["alliance", "horde", "shared", "unknown"]
    faction_evidence_ids: list[Text]
    route_scope_evidence_ids: list[Text] = Field(default_factory=list)
    map_identity: MapIdentity


@dataclass(frozen=True)
class OpeningContactProof:
    """Host-validated opening-to-contact binding; never a model tool result."""

    contact_name: str
    contact_document_id: str
    narrative_document_id: str
    narrative_wiki_url: str
    faction: str
    depiction_key: str
    evidence_ids: tuple[str, ...]


class MapResolution(EditorialModel):
    status: Literal["resolved", "gap"]
    target: MapTarget | None
    gaps: list[Text]
    catalog_build: Text
    catalog_sha256: Text
    evidence_ids: list[Text]
    faction: Literal["alliance", "horde", "shared", "unknown"]
    giver_name: Text | None
    contact_name: Text | None = None
    coordinate_provenance: dict[str, Any] | None = None
    entry_document_id: Text | None = None
    entry_wiki_url: str | None = None
    story_access: dict[str, Any] | None = None


@dataclass(frozen=True)
class RetainedMapper:
    source_url: str
    npc_id: int
    name: str
    raw_sha256: str
    json_start: int
    json_stop: int
    mapper_json: str
    live_version: str
    observed_utc: str
    raw_bytes: bytes = field(repr=False)


def parse_wowhead_mapper(raw: bytes, *, source_url: str, expected_sha256: str,
                         npc_id: int, observed_utc: str,
                         page_environment_policy: str = CURRENT_PAGE_ENVIRONMENT) -> RetainedMapper:
    """Parse one retained Live NPC page, without networking or JS execution.

    The outer mapper dictionary's legacy/provider key is deliberately not used
    as a UiMapID. Only the publisher's explicit uiMapId and map-space data apply.
    """
    from bs4 import BeautifulSoup

    parsed = urlsplit(source_url)
    if (parsed.scheme != "https" or parsed.netloc != "www.wowhead.com" or parsed.query or parsed.fragment
            or not re.fullmatch(rf"/npc={npc_id}(?:/[^/]+)?", parsed.path)
            or len(raw) > 2_000_000 or sha256(raw).hexdigest() != expected_sha256):
        raise ValueError("Mapper requires exact retained bytes and a canonical Live NPC source")
    text = raw.decode("utf-8")
    canonical = BeautifulSoup(text, "html.parser").find("link", rel="canonical")
    if canonical is None or canonical.get("href") != source_url:
        raise ValueError("Mapper canonical NPC identity does not match the observed destination")
    identity = re.search(r"\bg_pageInfo\s*=\s*\{\s*type:\s*1\s*,\s*typeId:\s*(\d+)", text)
    live_page_environment_span(text, entity_type="NPC", policy=page_environment_policy)
    version = re.search(r"Currently viewing the Live \(([^)]+)\) version", text)
    if identity is None or int(identity[1]) != npc_id or version is None:
        raise ValueError("Mapper NPC identity or Live Retail version is unverified")
    decoder = json.JSONDecoder()
    names = []
    for match in re.finditer(r"WH\.Gatherer\.addData\(1,\s*1,\s*", text):
        value, _ = decoder.raw_decode(text[match.end():])
        if str(npc_id) in value and value[str(npc_id)].get("name_enus"):
            names.append(value[str(npc_id)]["name_enus"])
    matches = list(re.finditer(r"\bg_mapperData\s*=\s*", text))
    if len(set(names)) != 1 or len(matches) != 1:
        raise ValueError("Mapper NPC name/data is absent or ambiguous")
    start = matches[0].end()
    value, consumed = decoder.raw_decode(text[start:])
    if not isinstance(value, dict):
        raise ValueError("Mapper data must be one original JSON object")
    return RetainedMapper(source_url=source_url, npc_id=npc_id, name=names[0], raw_sha256=expected_sha256,
                          json_start=start, json_stop=start + consumed, mapper_json=text[start:start + consumed],
                          live_version=version[1], observed_utc=observed_utc, raw_bytes=raw)


class MapCatalog:
    def __init__(self, payload: dict, *, expected_build: str, source_bytes: bytes) -> None:
        if (payload.get("schema_version") != "retained_uimap_catalog.v1"
                or payload.get("client_product") != "wow" or payload.get("client_build") != expected_build
                or payload.get("locale") != "enUS"
                or payload.get("source_sha256") != sha256(source_bytes).hexdigest()):
            raise ValueError("Map catalog must match the qualified Retail build and exact retained CSV")
        self.build = expected_build
        self.source_sha256 = payload["source_sha256"]
        self.rows = payload["maps"]
        if len({row["ui_map_id"] for row in self.rows}) != len(self.rows):
            raise ValueError("Duplicate UiMap identity")
        self.by_id = {row["ui_map_id"]: row for row in self.rows}
        csv_rows = list(csv.DictReader(io.StringIO(source_bytes.decode("utf-8-sig"))))
        expected_rows = {(int(row["ID"]), row["Name_lang"], int(row["ParentUiMapID"]), int(row["Type"]), int(row["System"]))
                         for row in csv_rows}
        actual_rows = {(row["ui_map_id"], row["name"], row["parent_ui_map_id"], row["map_type_value"], row["map_system_value"])
                       for row in self.rows}
        if len(csv_rows) != len(self.rows) or expected_rows != actual_rows:
            raise ValueError("Normalized map rows do not match the retained CSV")
        types = {0: "Cosmic", 1: "World", 2: "Continent", 3: "Zone", 4: "Dungeon", 5: "Micro", 6: "Orphan"}
        systems = {0: "World", 1: "Taxi", 2: "Adventure", 3: "Minimap"}
        if any(types.get(row["map_type_value"]) != row["map_type"]
               or systems.get(row["map_system_value"]) != row["map_system"] for row in self.rows):
            raise ValueError("Map type/system labels disagree with qualified numeric enums")
        if any(row["parent_ui_map_id"] and row["parent_ui_map_id"] not in self.by_id for row in self.rows):
            raise ValueError("Missing catalog parent identity")

    @classmethod
    def load(cls, path: Path, csv_path: Path, *, expected_build: str = "12.1.5.70961") -> MapCatalog:
        return cls(json.loads(path.read_text(encoding="utf-8")), expected_build=expected_build,
                   source_bytes=csv_path.read_bytes())


def _records(library: SourceLibrary, evidence_ids: Collection[str], offered: Collection[str]) -> dict[str, dict]:
    if set(evidence_ids) - set(offered):
        raise ValueError("Map evidence was not actually offered")
    result = {}
    for eid in evidence_ids:
        record = library.record(eid)
        pointer = library.pointer_for(eid)
        if (pointer is None or record.get("source_provenance") == "legacy_derived_parser_observation"
                or library.resolve(pointer)["text"] != record["text"]):
            raise ValueError("Map observations require exact retained original evidence")
        result[eid] = record
    return result


def _resolve_npc_map(observation: GiverCoordinates | OpeningContactCoordinates, *, catalog: MapCatalog, library: SourceLibrary,
                      offered_evidence_ids: Collection[str], depiction_key: str,
                      rejected_scope_evidence_ids: Collection[str] = (),
                      external_mapper: RetainedMapper | None = None,
                      external_quest_start: RetainedQuestStart | None = None,
                      selected_offer: Any = None, opening: OpeningContactProof | None = None,
                      qualification_policy: str = CURRENT_MAP_QUALIFICATION) -> MapResolution:
    if qualification_policy not in {LEGACY_MAP_QUALIFICATION, CURRENT_MAP_QUALIFICATION}:
        raise ValueError("Unknown map qualification policy")
    directed = isinstance(observation, OpeningContactCoordinates)
    if directed != (opening is not None):
        raise ValueError("An opening-contact map requires its separately validated opening proof")
    name = observation.contact_name if isinstance(observation, OpeningContactCoordinates) else observation.giver_name
    identity_ids = observation.contact_evidence_ids if isinstance(observation, OpeningContactCoordinates) else observation.giver_evidence_ids
    if opening is not None and (
        name != opening.contact_name or observation.faction != opening.faction
        or depiction_key != opening.depiction_key or selected_offer is not None or external_quest_start is not None
        or library.documents.get(opening.narrative_document_id, {}).get("url") != opening.narrative_wiki_url
    ):
        raise ValueError("Opening-contact map changed the validated contact, faction, frame or route kind")
    identity = observation.map_identity
    ids = list(dict.fromkeys([*identity_ids,
                              *([observation.coordinate_evidence_id] if observation.coordinate_evidence_id else []),
                              *identity.scope_evidence_ids, *observation.faction_evidence_ids]))
    ids = list(dict.fromkeys([*ids, *observation.route_scope_evidence_ids]))
    if opening is not None:
        ids = list(dict.fromkeys([*ids, *opening.evidence_ids]))
    if selected_offer is not None:
        from pipeline.research.guide_quest_offers import validate_offer_variant

        validate_offer_variant(library, selected_offer, offered_evidence_ids, require_description=True)
        if (observation.quest_id != selected_offer.quest_id or observation.npc_id != selected_offer.npc_id
                or name != selected_offer.giver_name or observation.faction != selected_offer.faction):
            raise ValueError("Map proposal changed the selected offer's exact identity/giver/faction")
        ids = list(dict.fromkeys([*ids, *selected_offer.evidence_ids]))
    rows = _records(library, ids, offered_evidence_ids)
    if opening is not None:
        mismatches = [(eid, rows[eid]["document_id"]) for eid in identity_ids
                      if rows[eid]["document_id"] != opening.contact_document_id]
        actual_name = library.documents.get(opening.contact_document_id, {}).get("name", "")
        if not identity_ids or mismatches or actual_name.casefold() != name.casefold():
            raise ValueError(
                "Opening-contact coordinate proof belongs to another NPC source identity; "
                f"expected {name!r} in NPC document {opening.contact_document_id}, "
                f"whose retained name is {actual_name!r}. contact_evidence_ids must contain "
                f"only that NPC's original identity proof; mismatched evidence/documents: {mismatches!r}. "
                "Keep narrative and route proof in the separate opening/route/faction fields; "
                "do not discard their required meaning."
            )
    gaps = []
    if identity.id_namespace != "ui_map":
        gaps.append("Map reference is a legacy AreaID or unknown namespace")
    if identity.depiction_key != depiction_key or not identity.scope_evidence_ids or set(ids) & set(rejected_scope_evidence_ids):
        gaps.append("Map incarnation/representation lacks applicable source proof")
    if not directed and observation.coordinate_role != "giver":
        gaps.append("Coordinates do not identify the initial giver destination")
    if observation.faction == "unknown" or not observation.faction_evidence_ids:
        gaps.append("Faction eligibility is unknown or unsupported")
    explicit_factions = {opening.faction} if opening is not None else set()
    if selected_offer is not None:
        explicit_factions.add(selected_offer.faction)
    for eid in observation.faction_evidence_ids if selected_offer is None and opening is None else ():
        row = rows[eid]
        if (row.get("field_name", "").strip().casefold() in {"side", "faction"}
                and row.get("field_group", "").strip().casefold() in {"questbox", "quest box", "infobox quest"}):
            value = re.sub(r"[{}\[\]]", "", row["text"]).strip().casefold()
            explicit_factions.add({"alliance": "alliance", "horde": "horde", "both": "shared", "shared": "shared",
                                   "alliance and horde": "shared", "alliance/horde": "shared", "neutral": "shared"}.get(value, "unknown"))
    route_bound = False
    quest_start_docs = {rows[eid]["document_id"] for eid in identity_ids
                        if rows[eid].get("field_name", "").strip().casefold() in {"start", "giver", "questgiver", "quest giver"}
                        and name.casefold() in rows[eid]["text"].casefold()}
    for eid in observation.route_scope_evidence_ids:
        row = rows[eid]
        if (row["document_id"] not in quest_start_docs
                or row.get("field_name", "").strip().casefold() not in {"start", "giver", "questgiver", "quest giver"}):
            continue  # NPC allegiance or a biography does not establish a quest's route eligibility.
        route_bound = route_bound or _source_route_matches(library, row, giver_name=name, faction=observation.faction)
    if explicit_factions != {observation.faction} and not (explicit_factions == {"shared"}
            and observation.faction in {"alliance", "horde"} and route_bound):
        gaps.append("Declared map-route faction disagrees with observed quest eligibility")
    giver_rows = [rows[eid] for eid in identity_ids]
    # A source's start/giver field must actually identify this person. A generic
    # quest objective or an arbitrary name elsewhere is insufficient.
    starters = [row for row in giver_rows if row.get("field_name", "").casefold() in {"start", "giver", "questgiver", "quest giver"}
                and name.casefold() in row["text"].casefold()]
    if selected_offer is not None:
        # The provider's original Start is separate from the merged Wiki field.
        giver_rows = [rows[eid] for eid in ids]
        starters = [row for row in giver_rows if row["document_id"] == selected_offer.provider_document_id
                    and row.get("field_group") == "quest_offer" and row.get("field_name") == "start"
                    and name.casefold() in row["text"].casefold()]
    if not starters and not directed:
        gaps.append("No original start/giver field binds this quest entry to the named giver")
    starter_docs = {row["document_id"] for row in starters}
    if len(starter_docs) != 1 and not directed:
        gaps.append("Entry giver proof does not select one quest source identity")
    entry_document = opening.narrative_document_id if opening is not None else (next(iter(starter_docs)) if len(starter_docs) == 1 else None)
    if selected_offer is not None and entry_document is not None:
        entry_document = selected_offer.document_id
    x = y = None
    coordinate_provenance = None
    mapper_id = None
    quest_start_verified = False
    if external_quest_start is not None and external_mapper is None:
        gaps.append("Quest-declared coordinates require the retained NPC identity/map cross-check")
    if external_mapper is None:
        coordinate = rows.get(observation.coordinate_evidence_id) if observation.coordinate_evidence_id else None
        if coordinate is None:
            gaps.append("No retained giver-coordinate observation")
        else:
            field_name = coordinate.get("field_name", "").casefold()
            permitted_fields = {"start", "giver", "questgiver", "quest giver", "location", "coords", "coordinates", "coord"}
            own_giver_page = library.documents[coordinate["document_id"]]["name"].casefold() == name.casefold()
            original_location = _original_npc_location(library, coordinate, name) if own_giver_page else None
            if opening is not None:
                permitted_fields = {"location", "coords", "coordinates", "coord"}
                if coordinate["document_id"] != opening.contact_document_id:
                    gaps.append("Initial-contact coordinates belong to another NPC source identity")
            if ((field_name not in permitted_fields and original_location is None)
                    or (coordinate not in starters and not own_giver_page)):
                gaps.append("Coordinate source is neither the entry giver field nor that giver's original location field")
            try:
                if own_giver_page and original_location is None:
                    raise ValueError("NPC coordinates need one complete applicable named NPC location owner")
                point, provenance = _location_coordinates(library, coordinate, giver_name=name,
                    faction=observation.faction, original_npc_location=original_location)
                if point.region.casefold() != identity.name.casefold():
                    raise ValueError("No explicit same-map Co/Coords region identity in the original location")
                x, y = point.x, point.y
                coordinate_provenance = provenance
            except ValueError as exc:
                gaps.append(str(exc))
    else:
        mapper = parse_wowhead_mapper(external_mapper.raw_bytes, source_url=external_mapper.source_url,
            expected_sha256=external_mapper.raw_sha256, npc_id=external_mapper.npc_id, observed_utc=external_mapper.observed_utc,
            page_environment_policy=LEGACY_PAGE_ENVIRONMENT if qualification_policy == LEGACY_MAP_QUALIFICATION else CURRENT_PAGE_ENVIRONMENT)
        if (observation.npc_id != mapper.npc_id or mapper.name.casefold() != name.casefold()
                or qualification_policy == LEGACY_MAP_QUALIFICATION and not catalog.build.startswith(mapper.live_version + ".")):
            gaps.append("External mapper NPC/name/Live version does not match the source-bound giver and catalog")
        mapper_data = json.loads(mapper.mapper_json)
        if qualification_policy == CURRENT_MAP_QUALIFICATION:
            try:
                _live_retail_page_environment(mapper.raw_bytes, entity_type="NPC")
            except ValueError as exc:
                gaps.append(str(exc))
            # The currently qualified coordinate format declares no dataset
            # version. Never silently ignore additional top-level metadata:
            # an explicit dataset conflict or an unknown wrapper needs its own
            # source qualification, rather than inheriting unknown-version admission.
            if any(not re.fullmatch(r"\d+", key) or not isinstance(values, list)
                   or any(not isinstance(item, dict) for item in values)
                   for key, values in mapper_data.items()):
                gaps.append("External mapper has unqualified dataset metadata or coordinate structure")
        locations = [(key, item) for key, values in mapper_data.items()
                     if isinstance(values, list) for item in values if isinstance(item, dict)]
        matching = [(key, item) for key, item in locations if item.get("uiMapName", "").casefold() == identity.name.casefold()]
        if len(matching) != 1:
            gaps.append("External mapper has absent or multiple applicable spawn locations")
        else:
            key, item = matching[0]
            mapper_id = item.get("uiMapId")
            coords = item.get("coords", [])
            qualifiers = {key: value for key, value in item.items() if key not in {"uiMapId", "uiMapName", "coords", "count"}}
            if type(mapper_id) is not int or mapper_id <= 0:
                gaps.append("External mapper offers only a legacy/provider map key, not an explicit UiMapID")
            quest_provenance = None
            if external_quest_start is not None:
                if qualifiers or entry_document is None:
                    gaps.append("Quest-start marker has unresolved NPC phase/condition or quest-source scope")
                else:
                    try:
                        if not isinstance(observation, GiverCoordinates):
                            raise ValueError("An initial-contact destination cannot use quest-Start coordinates")
                        x, y, quest_provenance = _quest_start_position(external_quest_start, mapper=mapper,
                            observation=observation, location_key=key, location=item,
                            giver_rows=giver_rows, entry_document_id=entry_document, library=library,
                            selected_offer=selected_offer, qualification_policy=qualification_policy)
                        quest_start_verified = True
                    except ValueError as exc:
                        gaps.append(str(exc))
            else:
                if (len(coords) != 1 or item.get("count") != 1 or len(locations) != 1 or qualifiers):
                    gaps.append("External mapper multiplicity or phase/condition qualifiers require further source resolution")
                elif (not isinstance(coords[0], list) or len(coords[0]) != 2
                      or any(type(number) not in {int, float} or not math.isfinite(number) or not 0 <= number <= 100 for number in coords[0])):
                    gaps.append("External mapper coordinates are not finite map percentages")
                else:
                    x, y = coords[0]
            coordinate_provenance = {"source_kind": "retained_live_wowhead_npc_mapper", "source_url": mapper.source_url,
                "npc_id": mapper.npc_id, "name": mapper.name, "raw_sha256": mapper.raw_sha256,
                "json_start": mapper.json_start, "json_stop": mapper.json_stop, "json_sha256": sha256(mapper.mapper_json.encode()).hexdigest(),
                "provider_map_key": key, "explicit_ui_map_id": mapper_id, "raw_record": item,
                "live_version": mapper.live_version, "observed_utc": mapper.observed_utc,
                "revision_kind": "retained response hash, not a MediaWiki revision or full client-build claim"}
            coordinate_provenance["json_offset_unit"] = "decoded UTF-8 characters"
            if qualification_policy == CURRENT_MAP_QUALIFICATION:
                coordinate_provenance.update(
                    qualification_policy=CURRENT_MAP_QUALIFICATION,
                    page_environment_version=mapper.live_version,
                    coordinate_dataset_version=None,
                    coordinate_dataset_version_basis="Not declared by the admitted coordinate record format",
                    page_version_matches_catalog=catalog.build.startswith(mapper.live_version + "."),
                    version_interpretation="Page environment is separate from coordinate-dataset provenance; unknown dataset version admitted by approved v2 policy")
            if quest_provenance is not None:
                coordinate_provenance["source_kind"] = "retained_live_wowhead_quest_start_with_npc_crosscheck"
                coordinate_provenance["quest_start"] = quest_provenance
                if selected_offer is not None:
                    coordinate_provenance["offer_variant"] = selected_offer.model_dump(mode="json")
    if observation.npc_id is not None:
        if not quest_start_verified and not any((row.get("field_name", "").casefold() in {"id", "npc id", "npcid"}
                    and row["text"].strip() == str(observation.npc_id)
                    and library.documents[row["document_id"]]["name"].casefold() == name.casefold())
                   or (row.get("field_group", "").strip().casefold() == "elinks-npc"
                       and row["text"].strip() == str(observation.npc_id)
                       and library.documents[row["document_id"]]["name"].casefold() == name.casefold())
                   or (original_npc_template_identity(library, row, observation.npc_id)
                       and library.documents[row["document_id"]]["name"].casefold() == name.casefold())
                   or (row in starters and re.search(rf"\b(?:npc|id)\s*[:=| ]\s*{observation.npc_id}(?!\d)", row["text"], re.I))
                   for row in giver_rows):
            gaps.append("NPC numeric identity is not observed in giver proof")
    if observation.quest_id is not None and selected_offer is None and not any(
        row.get("field_name", "").casefold() in {"id", "quest id", "questid"}
        and row["text"].strip() == str(observation.quest_id) and row.get("field_group", "").casefold() in {"questbox", "quest box"}
        and row["document_id"] in {starter["document_id"] for starter in starters}
        for row in giver_rows
    ):
        gaps.append("Quest numeric identity is not observed in entry proof")
    contextual = [row for row in catalog.rows if row["name"].casefold() == identity.name.casefold()
                  and row["parent_ui_map_id"] == identity.parent_ui_map_id
                  and row["map_type"] == identity.map_type and row["map_system"] == identity.map_system]
    if len(contextual) > 1 and not identity.allowed_ui_map_ids and mapper_id is None:
        gaps.append("Duplicate map representations need a qualified incarnation/floor set or an explicitly observed mapper UiMapID")
    candidates = [row for row in contextual
                  if (identity.ui_map_id is None or row["ui_map_id"] == identity.ui_map_id)
                  and (mapper_id is None or row["ui_map_id"] == mapper_id)
                  and (not identity.allowed_ui_map_ids or row["ui_map_id"] in identity.allowed_ui_map_ids)]
    if identity.map_type in {"Dungeon", "Micro"} and not identity.allowed_ui_map_ids:
        gaps.append("Instance/floor maps require an explicitly qualified incarnation/floor identity set")
    if len(candidates) != 1:
        gaps.append("Map identity is absent or ambiguous after parent/type/system/incarnation filters")
    target = None
    if not gaps and x is not None and y is not None:
        target = MapTarget(ui_map_id=candidates[0]["ui_map_id"], x=x / 100, y=y / 100,
                           destination_id=observation.destination_id, npc_id=observation.npc_id, quest_id=observation.quest_id)
    return MapResolution(status="gap" if gaps else "resolved", target=target, gaps=gaps,
                         catalog_build=catalog.build, catalog_sha256=catalog.source_sha256, evidence_ids=ids,
                         faction=observation.faction, giver_name=None if directed else name,
                         contact_name=name if directed else None,
                         coordinate_provenance=coordinate_provenance, entry_document_id=entry_document,
                         entry_wiki_url=library.documents[entry_document]["url"] if entry_document else None)


def resolve_giver_map(observation: GiverCoordinates, *, catalog: MapCatalog, library: SourceLibrary,
                      offered_evidence_ids: Collection[str], depiction_key: str,
                      rejected_scope_evidence_ids: Collection[str] = (),
                      external_mapper: RetainedMapper | None = None,
                      external_quest_start: RetainedQuestStart | None = None,
                      selected_offer: Any = None,
                      qualification_policy: str = CURRENT_MAP_QUALIFICATION) -> MapResolution:
    """Resolve an original offer's giver with the unchanged strict route guards."""
    return _resolve_npc_map(observation, catalog=catalog, library=library,
        offered_evidence_ids=offered_evidence_ids, depiction_key=depiction_key,
        rejected_scope_evidence_ids=rejected_scope_evidence_ids, external_mapper=external_mapper,
        external_quest_start=external_quest_start, selected_offer=selected_offer,
        qualification_policy=qualification_policy)


def resolve_opening_contact_map(observation: OpeningContactCoordinates, *, opening: OpeningContactProof,
                               catalog: MapCatalog, library: SourceLibrary,
                               offered_evidence_ids: Collection[str], depiction_key: str,
                               rejected_scope_evidence_ids: Collection[str] = (),
                               external_mapper: RetainedMapper | None = None,
                               qualification_policy: str = CURRENT_MAP_QUALIFICATION) -> MapResolution:
    """Locate a separately proved initial meeting using only NPC position proof."""
    return _resolve_npc_map(observation, opening=opening, catalog=catalog, library=library,
        offered_evidence_ids=offered_evidence_ids, depiction_key=depiction_key,
        rejected_scope_evidence_ids=rejected_scope_evidence_ids, external_mapper=external_mapper,
        qualification_policy=qualification_policy)
