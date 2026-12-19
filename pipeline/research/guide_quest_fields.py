"""Expose indexed quest fields only when their complete original was offered.

This is a coordinate-preserving view of already visible source text. It never
fetches a source, expands a template, or modifies the frozen capture collection.
"""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from pipeline.research.captures import ContextOrigin
from pipeline.research.library import SourceLibrary

_QUEST_GROUPS = {"questbox", "quest box", "infobox quest"}


@dataclass(frozen=True)
class QuestFieldProjection:
    additional_evidence_ids: frozenset[str]
    original_evidence_ids: frozenset[str]
    lineage: tuple[dict[str, Any], ...]
    diagnostics: tuple[dict[str, Any], ...]


def _contains(outer: ContextOrigin, inner: ContextOrigin) -> bool:
    return (
        (outer.raw_sha256, outer.locator_kind, outer.locator)
        == (inner.raw_sha256, inner.locator_kind, inner.locator)
        and outer.start is not None and outer.stop is not None
        and inner.start is not None and inner.stop is not None
        and outer.start <= inner.start <= inner.stop <= outer.stop
    )


def project_quest_fields(
    library: SourceLibrary, offered_evidence_ids: Collection[str]
) -> QuestFieldProjection:
    """Issue ordinary field reads backed by one actually offered raw excerpt.

Diagnostics describe individual documents' source inventory; they are not
publication blockers. Existing complete typed reads take priority, and several
Questbox variants in one document remain separate, unprojected source text.
"""
    offered = frozenset(offered_evidence_ids)
    records = {eid: library.record(eid) for eid in sorted(offered)}
    additional, originals = set(), set()
    lineage, diagnostics = [], []
    captures = getattr(library, "_captures", {})
    field_units = getattr(library, "_field_units", {})

    def exact(row: dict[str, Any]) -> bool:
        pointer = library.pointer_for(row["evidence_id"])
        return (
            pointer is not None
            and row.get("source_provenance") != "legacy_derived_parser_observation"
            and library.resolve(pointer)["text"] == row["text"]
        )

    for doc in sorted({row["document_id"] for row in records.values()} & captures.keys()):
        cap = captures[doc]
        fields = [field for field in cap.fields if field.group.strip().casefold() in _QUEST_GROUPS and field.text]
        if not fields:
            continue
        rows = [row for row in records.values() if row["document_id"] == doc]
        complete = {
            field.id for field in fields for row in rows
            if row.get("field_id") == field.id
            and row.get("field_group", "").strip().casefold() in _QUEST_GROUPS
            and row.get("start") == 0 and row.get("end") == len(field.text)
            and row["text"] == field.text and exact(row)
        }
        missing = [field for field in fields if field.id not in complete]
        if not missing:
            continue
        contexts = [context for context in cap.contexts
                    if context.kind == "template" and context.text.strip().casefold() in _QUEST_GROUPS]

        def diagnose(code: str, reason: str, field_id: str | None = None) -> None:
            diagnostics.append({"document_id": doc, "code": code, "reason": reason,
                                **({"field_id": field_id} if field_id else {})})

        if len(contexts) != 1:
            diagnose("ambiguous_questbox" if len(contexts) > 1 else "missing_template_context",
                     "Untyped quest fields require exactly one recorded Questbox template; variants are not coalesced.")
            continue
        context = contexts[0]
        scopes = {(scope.target_kind, scope.target_id, scope.start, scope.stop): scope for scope in context.scope}
        scopes.update({(edge.subject.target_kind, edge.subject.target_id, edge.subject.start, edge.subject.stop): edge.subject
                       for edge in cap.context_edges if edge.context_id == context.id})
        blocks = {block.id: block for block in cap.blocks}
        raw_rows = [row for row in rows if row.get("block_id") and not row.get("field_id") and exact(row)]
        for field in missing:
            unit = field_units.get(doc, {}).get(field.id, {})
            parent = blocks.get(unit.get("parent_block_id"))
            field_scope = [scope for scope in scopes.values() if scope.target_kind == "field" and scope.target_id == field.id
                           and (scope.start is None or (scope.start == 0 and scope.stop == len(field.text)))]
            if unit.get("parent_context_status") != "resolved" or parent is None or not field_scope:
                diagnose("unresolved_field_owner", "Field has no unique proven parent block and whole-template ownership.", field.id)
                continue
            if (not context.origins or not field.origins
                    or not all(any(_contains(outer, origin) for outer in parent.origins) for origin in context.origins)
                    or not all(any(_contains(outer, origin) for outer in context.origins) for origin in field.origins)):
                diagnose("uncovered_field_origins", "Recorded template and field original coordinates do not establish complete containment.", field.id)
                continue
            block_scopes = [scope for scope in scopes.values() if scope.target_kind == "block"]
            # A template spanning several blocks cannot be vouched for by a
            # collection of fragments. Require one exact offered original.
            if (not block_scopes or any(scope.target_id != parent.id for scope in block_scopes)
                    or any(scope.start is None or scope.stop is None
                           or not 0 <= scope.start <= scope.stop <= len(parent.text) for scope in block_scopes)):
                diagnose("unresolved_template_range", "Template lacks one exact enclosing block range.", field.id)
                continue
            supporting = [row for row in raw_rows if row["block_id"] == parent.id
                          and all(row["start"] <= scope.start and row["end"] >= scope.stop for scope in block_scopes)]
            if not supporting:
                diagnose("partial_original_questbox", "No single offered original excerpt covers the complete recorded Questbox range.", field.id)
                continue
            original = supporting[0]
            result = library.read(doc, selection=f"field:{field.id}", max_chars=len(field.text))
            projected = result["units"][0]
            eid = projected["evidence_id"]
            additional.add(eid)
            originals.add(original["evidence_id"])
            lineage.append({"document_id": doc, "original_evidence_id": original["evidence_id"],
                            "field_id": field.id, "field_evidence_id": eid,
                            "template_context_id": context.id, "parent_block_id": parent.id})
    return QuestFieldProjection(frozenset(additional), frozenset(originals), tuple(lineage), tuple(diagnostics))


def validate_quest_field_projection(record: dict[str, Any], *, library: SourceLibrary,
                                    subject_id: str) -> None:
    """Repeat a host view of originals; this does not establish native delivery."""
    from pipeline.research.runtime import digest

    offered = record.get("offered_evidence_ids")
    if (record.get("schema_version") != "guide_quest_field_projection.v1"
            or record.get("subject_id") != subject_id
            or not isinstance(offered, list)
            or any(not isinstance(key, str) or not key for key in offered)
            or offered != sorted(set(offered))
            or record.get("source_view_digest") != library.view_digest):
        raise ValueError("Quest field projection changed its exact subject, reader or inputs")
    inputs = {"offered_evidence_ids": offered, "source_view_digest": library.view_digest}
    result = project_quest_fields(library, offered)
    expected = {"schema_version": "guide_quest_field_projection.v1", "subject_id": subject_id,
        **inputs, "input_digest": digest(inputs),
        "additional_evidence_ids": sorted(result.additional_evidence_ids),
        "original_evidence_ids": sorted(result.original_evidence_ids),
        "lineage": list(result.lineage), "diagnostics": list(result.diagnostics)}
    if digest(record) != digest(expected):
        raise ValueError("Quest field projection does not reproduce from its exact originals")


def validate_quest_start_identity(library: Any, args: dict[str, Any], offered: Collection[str]) -> str:
    """Require complete original fields belonging to one recorded Questbox."""
    import mwparserfromhell

    owners = []
    values: dict[str, str] = {}
    for argument, names in (("quest_evidence_id", {"id"}),
                            ("quest_name_evidence_id", {"name"}),
                            ("giver_evidence_id", {"start", "giver", "questgiver", "quest giver"})):
        eid = args[argument]
        if eid not in offered:
            raise ValueError("Quest-start identity evidence was not actually delivered to this role")
        row = library.record(eid)
        pointer = library.pointer_for(eid)
        field_id = row.get("field_id")
        unit = library._field_units.get(args["document_id"], {}).get(field_id) if isinstance(field_id, str) else None
        if (row["document_id"] != args["document_id"] or pointer is None
                or row.get("pointer_status") != "resolved"
                or row.get("source_provenance") == "legacy_derived_parser_observation"
                or library.resolve(pointer, document_id=args["document_id"])["text"] != row["text"]
                or unit is None or unit.get("field_group", "").strip().casefold() != "questbox"
                or unit.get("field_name", "").strip().casefold() not in names
                or row.get("start") != 0 or row.get("end") != len(unit["text"])
                or row["text"] != unit["text"] or unit.get("parent_context_status") != "resolved"):
            raise ValueError("Quest-start lookup needs whole original Questbox ID, name and start fields from this document")
        contexts = {context.id: context for context in library._captures[args["document_id"]].contexts}
        owning = {context_id for context_id, scope in unit["_scopes"]
                  if contexts[context_id].kind == "template"
                  and contexts[context_id].text.strip().casefold() == "questbox"
                  and scope.target_kind == "field" and scope.target_id == row["field_id"]}
        if len(owning) != 1:
            raise ValueError("Quest-start fields need one unambiguous original Questbox owner")
        owner = next(iter(owning))
        siblings = [candidate for candidate in library._field_units[args["document_id"]].values()
                    if candidate.get("field_group", "").strip().casefold() == "questbox"
                    and candidate.get("field_name", "").strip().casefold() in names
                    and any(context_id == owner and scope.target_kind == "field"
                            and scope.target_id == candidate["field_id"]
                            for context_id, scope in candidate["_scopes"])]
        if len(siblings) != 1:
            raise ValueError("Quest-start identity field is duplicated or ambiguous within its Questbox")
        owners.append(owner)
        values[argument] = row["text"].strip()
    if len(set(owners)) != 1:
        raise ValueError("Quest-start ID, name and giver fields belong to different Questbox owners")
    if values["quest_evidence_id"] != str(args["quest_id"]):
        raise ValueError("Quest numeric identity does not match its complete original ID field")
    quest_name = values["quest_name_evidence_id"]
    if not quest_name or str(mwparserfromhell.parse(quest_name).strip_code()).strip() != quest_name:
        raise ValueError("Quest name needs a literal original Questbox name")
    giver = mwparserfromhell.parse(values["giver_evidence_id"])
    observed = {str(link.title).strip() for link in giver.filter_wikilinks()}
    observed.update(str(link.text).strip() for link in giver.filter_wikilinks() if link.text is not None)
    if not giver.filter_wikilinks() and not giver.filter_templates():
        observed.add(str(giver.strip_code()).strip())
    if args["giver_name"] not in observed:
        raise ValueError("Quest giver name is not an exact original start-field name or link label")
    return quest_name
