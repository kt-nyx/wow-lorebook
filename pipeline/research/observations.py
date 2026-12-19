"""Bounded structural observations of delivered originals, without lore judgments.

These helpers read the same frozen captures as read_source. A table cell, link,
template name or field is an observation to investigate, never a conclusion that
an actor is current, hostile or important, or that two quests form one story.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Literal

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.source_links import source_link_url

Inspection = Literal["inspect_roster", "inspect_story_structure", "inspect_media"]
INSPECTION_TOOLS = frozenset({"inspect_roster", "inspect_story_structure", "inspect_media"})
OBSERVATION_POLICY = "guide_source_observations.v1"
_MAX_LINKS = 20
_MAX_UNITS = 20
_MAX_VALUE = 240
_MEDIA_LITERAL = re.compile(r"(?i)(?:File:|Image:)?[^\n\r|{}<>\[\]]{1,160}\.(?:png|jpe?g|webp|tga|blp|gif)\b")


def inspect_quest_fields(reader: CaptureLibrary, document_id: str, start: int = 0,
                         limit: int = 20, max_chars: int = 6000, *, whole_field_cap: int = 6000) -> dict[str, Any]:
    """One total character allowance across bounded original Questbox fields."""
    if document_id not in reader.documents or start < 0 or not 1 <= limit <= 20 or max_chars < 1:
        raise ValueError("Unknown source document or invalid bounded quest-field read")
    fields = [unit for unit in reader._field_units[document_id].values()
              if unit["field_group"].strip().casefold() in {"questbox", "quest box", "infobox quest"} and unit["text"].strip()]
    chosen = fields[start:start + limit]
    with reader.store.verification_batch():
        result = reader._read_units(document_id, chosen, 0, max_chars)
    consumed_fields = len(result["units"])
    next_field = start + consumed_fields
    partial = []
    for unit in result["units"]:
        original = reader._field_units[document_id][unit["field_id"]]
        if unit["end"] < len(original["text"]):
            partial.append({"tool": "read_source", "document_id": document_id,
                            "selection": f"field:{unit['field_id']}", "start": unit["end"], "max_chars": max_chars,
                            "unread_chars": len(original["text"]) - unit["end"],
                            "complete_reread": {"tool": "read_source", "document_id": document_id,
                                                "selection": f"field:{unit['field_id']}", "start": 0,
                                                "max_chars": len(original["text"])} if len(original["text"]) <= whole_field_cap else None,
                            "note": "Tail continuation preserves progress. Normalization requires one complete original field; complete_reread is offered only when it fits the source read ceiling, otherwise retain a structural gap."})
    result.update(inspection="inspect_quest_fields", observation_policy=OBSERVATION_POLICY,
                  acquisition_format=reader._captures[document_id].acquisition_format,
                  total_fields=len(fields), next_start=next_field if next_field < len(fields) else None,
                  partial_fields=partial, result_complete=next_field >= len(fields) and not partial,
                  interpretation="Original quest fields, not inferred sequence, faction defaults, story groups or initial entries.")
    result["continuation"] = {"tool": "inspect_quest_fields", "document_id": document_id,
                              "start": next_field, "limit": limit, "max_chars": max_chars} if next_field < len(fields) else None
    return result


def inspect_source(
    reader: CaptureLibrary,
    inspection: str,
    document_id: str,
    selection: str | None = None,
    start: int = 0,
    max_chars: int = 6000,
) -> dict[str, Any]:
    """Return exact read units plus bounded, explicitly scoped source metadata.

    Continuation coordinates have precisely read_source's meaning. Link scope is
    limited to complete occurrences inside each delivered excerpt; no other cell
    or later part of a clipped paragraph becomes evidence through inspection.
    """
    if inspection not in INSPECTION_TOOLS:
        raise ValueError("Unknown structural source inspection")
    result = reader.read(document_id, selection=selection, start=start, max_chars=max_chars)
    capture = reader._captures[document_id]
    blocks = {block.id: block for block in capture.blocks}
    observations = []
    for unit in result["units"][:_MAX_UNITS]:
        block = blocks.get(unit.get("block_id"))
        links = []
        unknown_links = 0
        if block is not None:
            for link in block.links:
                if link.start is None or link.stop is None:
                    unknown_links += 1
                    continue
                if not unit["start"] <= link.start <= link.stop <= unit["end"]:
                    continue
                url = source_link_url(capture.identity, capture.acquisition_format, link)
                links.append({
                    "text": link.anchor_text[:_MAX_VALUE], "target_title": link.target_title,
                    "url": url, "kind": link.kind,
                    "start": link.start, "stop": link.stop,
                    "excerpt_start": link.start - unit["start"], "excerpt_stop": link.stop - unit["start"],
                    "evidence_id": unit["evidence_id"], "block_id": block.id,
                    "link_is_lore_evidence": False,
                })
        offered_links = links[:_MAX_LINKS]
        observation: dict[str, Any] = {
            "evidence_id": unit["evidence_id"], "document_id": document_id,
            "source_scope": {"block_id": unit.get("block_id"), "field_id": unit.get("field_id"),
                             "start": unit["start"], "end": unit["end"]},
            "kind": unit["kind"], "headings": deepcopy(unit.get("headings", [])),
            "table": deepcopy(unit.get("table")),
            "scoped_context": deepcopy(unit.get("context_spans", [])),
            "links": offered_links, "links_complete": len(links) <= _MAX_LINKS and not unknown_links,
            "unlocated_link_count": unknown_links,
        }
        if unit.get("field_id"):
            observation["field"] = {"id": unit["field_id"], "name": unit["field_name"], "group": unit["field_group"]}
        if inspection == "inspect_media":
            observation["media_leads"] = [
                {**link, "qualification": "Observed file link; image identity, depiction, spoiler safety and rights unverified"}
                for link in offered_links
                if (link.get("target_title") or "").casefold().startswith(("file:", "image:"))
            ]
            observation["literal_media_names"] = [
                {"text": match.group(0), "evidence_id": unit["evidence_id"],
                 "start": unit["start"] + match.start(), "end": unit["start"] + match.end(),
                 "qualification": "Literal filename lead only; not a verified media destination"}
                for match in list(_MEDIA_LITERAL.finditer(unit["text"]))[:_MAX_LINKS]
            ]
        observation["transclusion_gaps"] = [
            {"template_title": link["target_title"], "observed_name": link["text"],
             "evidence_id": unit["evidence_id"], "scope": deepcopy(observation["source_scope"]),
             "reason": "Literal template invocation retained; expansion and generated roster/links are unavailable"}
            for link in offered_links if link["kind"] == "transclusion"
            and capture.acquisition_format == "revision_wikitext"
        ]
        if not observation["links_complete"]:
            observation["link_continuation"] = {"tool": "list_source_links", "document_id": document_id,
                                                  "start": 0, "limit": 20,
                                                  "note": "Link-directory leads require original scoped reading; no lore permission is granted"}
        observations.append(observation)
    result.update(
        inspection=inspection, observation_policy=OBSERVATION_POLICY,
        acquisition_format=capture.acquisition_format, capture_digest=capture.digest,
        observations=observations,
        observations_complete=len(result["units"]) <= _MAX_UNITS,
        observation_limit=_MAX_UNITS,
        continuation={"tool": inspection, "document_id": document_id, "selection": selection,
                      "start": result["next_start"], "max_chars": max_chars} if result["next_start"] is not None else None,
        interpretation="Structural source observations only. Encounter columns do not establish hostility, current presence or significance. Fields and links do not establish story grouping, prerequisites, faction eligibility or a safe entry point.",
    )
    if len(result["units"]) > _MAX_UNITS:
        unit = result["units"][_MAX_UNITS]
        result["observation_continuation"] = {
            "tool": inspection, "document_id": document_id,
            "selection": f"field:{unit['field_id']}" if unit.get("field_id") else unit["block_id"],
            "start": unit["start"], "max_chars": max_chars,
            "note": "Original text above was delivered; structural metadata was bounded. Inspect this selection next.",
        }
    if inspection == "inspect_media":
        result["media_limitations"] = [
            "Only retained original file links and literal filenames are exposed; no implicit media or page fetch occurs.",
            "Rendered image src attributes absent from capture normalization are unavailable here; absence of a media lead does not mean the article has no image.",
            "Image description, subject identity, phase, attribution, licensing and spoiler safety require independent verification.",
        ]
    return result
