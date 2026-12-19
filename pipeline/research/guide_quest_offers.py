"""Bind a provider's exact offer to an observed Wiki numeric identity.

Bindings describe source identity. Choosing a meaningful story opening still
requires the original introductory account and an independent editorial review.
An external ID can authorize lookup when the unique Questbox has no ID field,
or investigate a disagreement while retaining every delivered original ID claim.
Its template_context_id still identifies the original name/start owner.
"""
from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any, Literal

import mwparserfromhell
from pydantic import Field

from pipeline.research.models import EditorialModel, Text
from pipeline.research.runtime import digest


class QuestOfferVariant(EditorialModel):
    id: Text
    document_id: Text
    template_context_id: Text
    quest_id: int = Field(gt=0)
    quest_name: Text
    giver_name: Text
    npc_id: int | None
    faction: Literal["alliance", "horde", "shared", "unknown"]
    status: Literal["qualified", "unresolved"]
    issues: list[Text]
    anchor_arguments: dict[str, Any]
    provider_document_id: Text
    capture_digest: Text
    raw_sha256: Text
    source_url: Text
    observed_utc: Text
    live_version: Text
    evidence_ids: list[Text]
    external_coordinate_id: Text | None = None
    snapshot: dict[str, Any]


def _external_quest_member(library: Any, row: dict[str, Any], quest_id: int) -> bool:
    """Read an exact same-article external ID, without inventing a Questbox field."""
    capture = library._captures[row["document_id"]]
    block_id = row.get("block_id")
    if row.get("field_id"):
        unit = library._field_units.get(row["document_id"], {}).get(row["field_id"], {})
        if (unit.get("field_group", "").strip().casefold() != "elinks-quest"
                or unit.get("field_name", "").strip() != "1"
                or unit.get("parent_context_status") != "resolved" or row.get("start") != 0
                or row.get("end") != len(unit.get("text", "")) or row["text"] != unit.get("text")):
            return False
        block_id = unit.get("parent_block_id")
    block = next((block for block in capture.blocks if block.id == block_id), None)
    if block is None or (not row.get("field_id") and (row.get("start") != 0
            or row.get("end") != len(block.text) or row["text"] != block.text)):
        return False
    nodes = mwparserfromhell.parse(block.text.strip()).nodes
    if len(nodes) != 1 or not isinstance(nodes[0], mwparserfromhell.nodes.Template):
        return False
    template = nodes[0]
    return (type(quest_id) is int and quest_id > 0
            and str(template.name).strip().casefold() == "elinks-quest" and len(template.params) == 1
            and str(template.params[0].name).strip() == "1"
            and str(template.params[0].value).strip() == str(quest_id))


def _validate_offer_anchor(library: Any, args: dict[str, Any], offered: Collection[str]) -> tuple[str, str, set[str]]:
    """Authorize discovery and retain all original claims used to permit it."""
    owners, values = [], {}
    dependencies = {args[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
    external_id = False
    doc = args["document_id"]
    contexts = {context.id: context for context in library._captures[doc].contexts}
    for argument, names in (("quest_evidence_id", {"id"}), ("quest_name_evidence_id", {"name"}),
                            ("giver_evidence_id", {"start", "giver", "questgiver", "quest giver"})):
        eid = args[argument]
        if eid not in offered:
            raise ValueError("Offer candidate anchor was not actually delivered to this role")
        row = library.record(eid)
        pointer = library.pointer_for(eid)
        if (row["document_id"] != doc or pointer is None or row.get("pointer_status") != "resolved"
                or row.get("source_provenance") == "legacy_derived_parser_observation"
                or library.resolve(pointer, document_id=doc)["text"] != row["text"]):
            raise ValueError("Offer lookup needs whole original ID/name/start fields from one Questbox")
        if argument == "quest_evidence_id" and _external_quest_member(library, row, args["quest_id"]):
            external_id = True
            values[argument] = str(args["quest_id"])
            continue
        unit = library._field_units.get(doc, {}).get(row.get("field_id"))
        if (unit is None
                or unit.get("field_group", "").strip().casefold() != "questbox"
                or unit.get("field_name", "").strip().casefold() not in names
                or row.get("start") != 0 or row.get("end") != len(unit["text"])
                or row["text"] != unit["text"] or unit.get("parent_context_status") != "resolved"):
            raise ValueError("Offer lookup needs whole original ID/name/start fields from one Questbox")
        owning = {context_id for context_id, scope in unit["_scopes"]
                  if contexts[context_id].kind == "template" and contexts[context_id].text.strip().casefold() == "questbox"
                  and scope.target_kind == "field" and scope.target_id == row["field_id"]}
        if len(owning) != 1:
            raise ValueError("Offer anchor has no unique original Questbox owner")
        owner = next(iter(owning))
        siblings = [candidate for candidate in library._field_units[doc].values()
                    if candidate.get("field_group", "").strip().casefold() == "questbox"
                    and candidate.get("field_name", "").strip().casefold() in names
                    and any(context_id == owner and scope.target_kind == "field"
                            and scope.target_id == candidate["field_id"] for context_id, scope in candidate["_scopes"])]
        if len(siblings) != 1:
            raise ValueError("Offer anchor field is duplicated within its original Questbox")
        owners.append(owner)
        values[argument] = row["text"].strip()
    if len(set(owners)) != 1:
        raise ValueError("Offer anchor fields belong to different original Questboxes")
    if external_id:
        questboxes = {context.id for context in contexts.values()
                      if context.kind == "template" and context.text.strip().casefold() == "questbox"}
        if questboxes != set(owners):
            raise ValueError("External quest ID needs one unambiguous same-article Questbox name/start owner")
        # A conflicting external lead permits investigation, not replacement of
        # the Wiki's numeric claims. Every competing field must travel with it.
        id_units = [unit for unit in library._field_units[doc].values()
                    if unit.get("field_group", "").strip().casefold() == "questbox"
                    and unit.get("field_name", "").strip().casefold() in {"id", "questid", "quest id"}]
        original_ids: set[int] = set()
        for unit in id_units:
            owning = {context_id for context_id, scope in unit.get("_scopes", [])
                      if contexts[context_id].kind == "template"
                      and contexts[context_id].text.strip().casefold() == "questbox"
                      and scope.target_kind == "field" and scope.target_id == unit["field_id"]}
            if unit.get("parent_context_status") != "resolved" or owning != set(owners):
                raise ValueError("Competing original Questbox IDs need the same unique name/start owner")
            complete = set()
            for eid in offered:
                row = library.record(eid)
                if (row["document_id"] != doc or row.get("field_id") != unit["field_id"]
                        or row.get("start") != 0 or row.get("end") != len(unit["text"])
                        or row["text"] != unit["text"]):
                    continue
                pointer = library.pointer_for(eid)
                if (pointer is not None and row.get("pointer_status") == "resolved"
                        and row.get("source_provenance") != "legacy_derived_parser_observation"
                        and library.resolve(pointer, document_id=doc)["text"] == row["text"]):
                    complete.add(eid)
            if not complete:
                raise ValueError("External quest ID disagreement needs every competing original ID field fully read and offered")
            text = unit["text"].strip()
            if (re.fullmatch(r"\d+(?:\s*,\s*\d+)*", text) is None
                    or any(int(value) <= 0 for value in text.split(","))):
                raise ValueError("Competing original Questbox ID fields must contain complete positive numeric IDs")
            original_ids.update(int(value) for value in text.split(","))
            dependencies.update(complete)
        if id_units and args["quest_id"] in original_ids:
            raise ValueError("Use the original Questbox ID anchor when the external ID does not disagree")
    ids = values["quest_evidence_id"]
    if (type(args["quest_id"]) is not int or args["quest_id"] <= 0
            or re.fullmatch(r"\d+(?:\s*,\s*\d+)*", ids) is None
            or args["quest_id"] not in {int(value) for value in ids.split(",")}):
        raise ValueError("Requested quest ID is not a member of its complete original ID field")
    title = values["quest_name_evidence_id"]
    if not title or str(mwparserfromhell.parse(title).strip_code()).strip() != title:
        raise ValueError("Offer lookup needs a literal original quest name")
    giver = mwparserfromhell.parse(values["giver_evidence_id"])
    names = {str(link.title).strip() for link in giver.filter_wikilinks()}
    names.update(str(link.text).strip() for link in giver.filter_wikilinks() if link.text is not None)
    if not giver.filter_wikilinks() and not giver.filter_templates():
        names.add(str(giver.strip_code()).strip())
    if args["giver_name"] not in names:
        raise ValueError("Chosen giver candidate is not an exact original name or link label")
    return title, owners[0], dependencies


def validate_offer_anchor(library: Any, args: dict[str, Any], offered: Collection[str]) -> tuple[str, str]:
    """Authorize one candidate lookup, without claiming an ID-to-giver mapping."""
    title, owner, _ = _validate_offer_anchor(library, args, offered)
    return title, owner


def offer_anchor_evidence_ids(library: Any, args: dict[str, Any], offered: Collection[str]) -> set[str]:
    """Keep competing original IDs in the binding and its exact replay permission."""
    return _validate_offer_anchor(library, args, offered)[2]


def make_offer_variant(library: Any, args: dict[str, Any], offer: Any, *, provider_document_id: str,
                       evidence_ids: Collection[str], snapshot: dict[str, Any],
                       external_coordinate_id: str | None = None) -> QuestOfferVariant:
    """Record verified provider facts separately from later story approval."""
    title, owner = validate_offer_anchor(library, args, evidence_ids)
    issues = []
    if offer.start_npc_name is None or offer.start_npc_id is None:
        issues.append("Provider has no unique supported explicit Start NPC")
    elif " ".join(offer.start_npc_name.split()).casefold() != " ".join(args["giver_name"].split()).casefold():
        issues.append("Provider Start disagrees with the selected original giver candidate")
    if offer.faction == "unknown":
        issues.append("Provider quest faction is missing or conflicting")
    for eid in evidence_ids:
        row = library.record(eid)
        if (row["document_id"] == args["document_id"] and row.get("field_name", "").casefold() in {"side", "faction"}
                and row.get("field_group", "").casefold() == "questbox"):
            unit = library._field_units[args["document_id"]].get(row.get("field_id"), {})
            if not any(context_id == owner and scope.target_kind == "field"
                       and scope.target_id == row.get("field_id") for context_id, scope in unit.get("_scopes", [])):
                continue
            value = re.sub(r"[{}\[\]]", "", row["text"]).strip().casefold()
            wiki_faction = {"alliance": "alliance", "horde": "horde", "both": "shared", "neutral": "shared",
                            "shared": "shared", "alliance/horde": "shared", "alliance and horde": "shared"}.get(value)
            if wiki_faction and wiki_faction != "shared" and wiki_faction != offer.faction:
                issues.append("Provider faction conflicts with the original Wiki quest scope")
    return QuestOfferVariant(id="offer-" + digest({"anchor": args, "capture": offer.capture.digest})[:24],
        document_id=args["document_id"], template_context_id=owner, quest_id=offer.quest_id, quest_name=title,
        giver_name=args["giver_name"], npc_id=offer.start_npc_id, faction=offer.faction,
        status="unresolved" if issues else "qualified", issues=issues, anchor_arguments=dict(args),
        provider_document_id=provider_document_id, capture_digest=offer.capture.digest, raw_sha256=offer.raw_sha256,
        source_url=offer.source_url, observed_utc=offer.observed_utc, live_version=offer.live_version,
        evidence_ids=sorted(set(evidence_ids)), external_coordinate_id=external_coordinate_id, snapshot=snapshot)


def validate_offer_variant(library: Any, variant: QuestOfferVariant, offered: Collection[str], *,
                           require_description: bool = False) -> Any:
    """Rederive captured facts from raw bytes; a normalized pointer alone is insufficient."""
    from pipeline.research.guide_quest_offer_capture import parse_wowhead_quest_offer

    if set(variant.evidence_ids) - set(offered):
        raise ValueError("Selected offer variant needs all its original dependencies delivered")
    for eid in variant.evidence_ids:
        row = library.record(eid)
        pointer = library.pointer_for(eid)
        if (pointer is None or row.get("source_provenance") == "legacy_derived_parser_observation"
                or library.resolve(pointer)["text"] != row["text"]):
            raise ValueError("Offer variant dependency is not a resolved original")
    cap = library._captures[variant.provider_document_id]
    from pipeline.research.guide_quest_offer_capture import offer_page_environment_policy

    offer = parse_wowhead_quest_offer(library.store.get_raw(variant.raw_sha256), source_url=variant.source_url,
        expected_sha256=variant.raw_sha256, quest_id=variant.quest_id, expected_quest_name=variant.quest_name,
        observed_utc=variant.observed_utc, page_environment_policy=offer_page_environment_policy(cap))
    if cap != offer.capture or cap.digest != variant.capture_digest:
        raise ValueError("Provider capture differs from deterministic extraction of its retained original")
    expected = make_offer_variant(library, variant.anchor_arguments, offer,
        provider_document_id=variant.provider_document_id, evidence_ids=variant.evidence_ids,
        snapshot=variant.snapshot, external_coordinate_id=variant.external_coordinate_id)
    if expected != variant or variant.status != "qualified":
        raise ValueError("Selected offer binding is unresolved or differs from its original proof")
    records = [library.record(eid) for eid in variant.evidence_ids]
    required_fields = {field.id for field in cap.fields if field.id != "quest:description"}
    required_fields.update({"quest:id", "quest:name", "quest:start", "quest:faction", "quest:sidebar"})
    for field_id in required_fields:
        field = next((item for item in cap.fields if item.id == field_id), None)
        if field is None or not any(row["document_id"] == variant.provider_document_id
                and row.get("field_id") == field_id and row.get("start") == 0
                and row.get("end") == len(field.text) and row["text"] == field.text for row in records):
            raise ValueError("Selected binding needs complete original provider identity/sidebar/faction reads")
    if require_description:
        block = next((item for item in cap.blocks if item.index == 2), None)
        if not offer.description or block is None or not any(row["document_id"] == variant.provider_document_id
                and (row.get("block_index") == 2 or row.get("field_id") == "quest:description")
                and row.get("start") == 0 and row.get("end") == len(block.text)
                and row["text"] == block.text for row in records):
            raise ValueError("A principal offer requires its full initial Description original")
    return offer
