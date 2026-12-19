"""Adapt checked editorial units to the existing addon contracts and display.

No content is generated here. Target identities and typed metadata are supplied
by the host registry; missing card metadata requires prose or an incomplete page.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from pipeline.addon.package_runtime import project_page
from pipeline.contracts.models import InstancePage, SourcePointer, ZonePage
from pipeline.research.models import EditorialDraftPayload, ProjectedTextUnit


@dataclass(frozen=True)
class PageMetadata:
    id: str
    kind: Literal["zone", "instance"]
    name: str
    wiki_url: str
    parent_zone_id: str | None = None
    parent_continent: str = "Unknown"
    instance_type: Literal["raid", "dungeon"] | None = None
    expansion_context: str = "retail"


@dataclass(frozen=True)
class Projection:
    page: dict[str, Any]
    display: dict[str, Any]
    text_units: tuple[ProjectedTextUnit, ...]
    unit_to_projection: dict[str, tuple[str, ...]]


_ARRAYS = {
    "history": "history_sections", "activity": "story_activities",
    "faction": "major_factions", "location": "location_cards",
    "character": "key_characters", "instance_link": "instance_links",
    "quest_account": "major_questlines",
}
_TARGET_KINDS = {
    "faction": "faction", "location": "location", "character": "character",
    "instance_link": "instance", "quest_account": "quest",
}
_REGISTRY_PROOF_FIELDS = frozenset({
    "document_id", "subject_page_id", "identity_evidence_ids", "type_evidence_ids",
    "local_relation_evidence_ids", "local_relation", "metadata_fields",
})
_REGISTRY_METADATA_FIELDS = {
    "faction": frozenset(),
    "location": frozenset({"location_type", "significance_tag"}),
    "character": frozenset({"role"}),
    "instance": frozenset({"instance_type"}),
    "quest": frozenset({"faction", "start_anchor", "chain_refs"}),
}
_ALL_REGISTRY_METADATA_FIELDS = frozenset().union(*_REGISTRY_METADATA_FIELDS.values())
_CATALOG_ENRICHMENT_FIELDS = frozenset({
    "subject_page_id", "target_id", "document_id", "field", "value",
    "identity_evidence_ids", "evidence_ids", "catalog_baseline_digest", "entry_digest",
})


def _required(target: Mapping[str, Any], key: str) -> str:
    value = target.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Registered target requires {key}")
    return value


def _wiki_url(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.netloc not in {"warcraft.wiki.gg", "wowpedia.fandom.com"}
            or any(char.isspace() for char in value)):
        raise ValueError("Registered target requires a supported canonical wiki URL")
    return value


def _proof_evidence(value: Any, label: str) -> list[str]:
    if (not isinstance(value, list) or not value
            or any(not isinstance(item, str) or not item.strip() for item in value)):
        raise ValueError(f"Provisional registry target requires {label} evidence")
    return list(dict.fromkeys(value))


def _registry_audit_fields(
    target: Mapping[str, Any], metadata: PageMetadata, slot: str,
) -> list[tuple[str, str, list[str]]]:
    """Expose new registry assumptions to the editor, without publishing them.

    A source-backed name and fluent summary do not establish an entity's type,
    local role or quest entry. These hidden factual units make those assumptions
    part of the same independent source review. Legacy catalog targets preserve
    their existing behavior; newly admitted targets carry an explicit marker.
    """
    if "provisional" not in target and "registry_proof" not in target:
        return []
    proof = target.get("registry_proof")
    if target.get("provisional") is not True or not isinstance(proof, dict):
        raise ValueError("Provisional registry target requires a complete registry_proof")
    if proof.keys() != _REGISTRY_PROOF_FIELDS:
        raise ValueError("Provisional registry target has unknown or missing proof fields")
    if not isinstance(proof["document_id"], str) or not proof["document_id"].strip():
        raise ValueError("Provisional registry target requires a source document identity")
    if proof["subject_page_id"] != metadata.id:
        raise ValueError("Provisional registry target belongs to another subject page")
    if "eligible_slots" in target:
        slots = target["eligible_slots"]
        if not isinstance(slots, list) or slot not in slots:
            raise ValueError("Provisional registry target is not eligible for this draft slot")
    kind, name = _required(target, "kind"), _required(target, "name")
    if kind not in _REGISTRY_METADATA_FIELDS:
        raise ValueError("Unknown provisional registry target kind")
    allowed = _REGISTRY_METADATA_FIELDS[kind]
    if any(field in target for field in _ALL_REGISTRY_METADATA_FIELDS - allowed):
        raise ValueError("Provisional registry target has metadata incompatible with its kind")
    identity_ids = _proof_evidence(proof["identity_evidence_ids"], "identity")
    type_ids = _proof_evidence(proof["type_evidence_ids"], "type")
    relation_ids = _proof_evidence(proof["local_relation_evidence_ids"], "local relationship")
    relation = _required(proof, "local_relation")
    if kind == "location" and target.get("zone_id") != metadata.id:
        raise ValueError("Provisional location target requires its exact subject zone")
    if kind == "instance" and target.get("parent_zone_id") != metadata.id:
        raise ValueError("Provisional instance target requires its exact subject zone")
    fields = proof["metadata_fields"]
    if not isinstance(fields, list):
        raise ValueError("Provisional registry target requires typed metadata proofs")
    by_field: dict[str, list[str]] = {}
    for field in fields:
        if (not isinstance(field, dict) or field.keys() != {"field", "evidence_ids"}
                or not isinstance(field.get("field"), str) or field["field"] not in allowed
                or field["field"] in by_field):
            raise ValueError("Provisional registry target has unknown, incompatible or duplicate metadata proof")
        by_field[field["field"]] = _proof_evidence(field["evidence_ids"], field["field"])
    expected = set(allowed)
    if kind == "character" and target.get("role", "uncertain") == "uncertain":
        expected = set()
    if by_field.keys() != expected:
        raise ValueError("Provisional registry target is missing or has unused typed metadata proof")
    proof_ids = set(identity_ids + type_ids + relation_ids)
    proof_ids.update(key for ids in by_field.values() for key in ids)
    metadata_ids = _proof_evidence(target.get("metadata_evidence_ids"), "combined metadata")
    if not proof_ids.issubset(metadata_ids):
        raise ValueError("Provisional registry metadata evidence omits proof references")
    result = [
        ("kind", f"{name}: entity kind = {kind}.", list(dict.fromkeys(identity_ids + type_ids))),
        ("local_relation", f"{name}: relation to {metadata.name} ({metadata.id}): {relation}", relation_ids),
    ]
    for field in sorted(expected):
        value = target.get(field)
        if field == "chain_refs":
            if (not isinstance(value, list) or not value
                    or any(not isinstance(item, str) or not item.strip() for item in value)):
                raise ValueError("Provisional registry target requires actual chain references")
        else:
            _required(target, field)
        result.append((field, f"{name}: {field} = {json.dumps(value, ensure_ascii=False)}.", by_field[field]))
    return result


def catalog_metadata_audit_unit(
    metadata: PageMetadata, target: Mapping[str, Any], *, owner_path: str,
    evidence_pointers: Mapping[str, SourcePointer | None],
) -> tuple[ProjectedTextUnit, list[str]] | None:
    """Audit a source-backed catalog field without reopening catalog identity.

    A missing catalog instance type may be supplied by research. The independent
    editor must see that proposed value even when the host adds navigation and
    there is no authored card. This unit is internal and cannot count as visible
    story coverage. Identity, ownership and the catalog's other fields remain
    the registry's responsibility; this is deliberately not a new entity.
    """
    if "catalog_metadata_enrichment" not in target:
        return None
    proof = target["catalog_metadata_enrichment"]
    if (not isinstance(proof, dict) or proof.keys() != _CATALOG_ENRICHMENT_FIELDS
            or target.get("provisional") is True or "registry_proof" in target):
        raise ValueError("Catalog metadata enrichment requires a separate complete field proof")
    identifier = _required(target, "id")
    if (proof["subject_page_id"] != metadata.id or proof["target_id"] != identifier
            or target.get("kind") != "instance" or proof["field"] != "instance_type"):
        raise ValueError("Catalog metadata enrichment has incompatible subject, target or field")
    for field in ("document_id", "catalog_baseline_digest", "entry_digest"):
        _required(proof, field)
    value = proof["value"]
    nested = target.get("metadata")
    if (not isinstance(value, str) or value not in {"dungeon", "raid"} or target.get("instance_type") != value
            or (nested is not None and (not isinstance(nested, Mapping) or nested.get("instance_type") != value))):
        raise ValueError("Catalog metadata enrichment does not match its projected value")
    identity = _proof_evidence(proof["identity_evidence_ids"], "catalog identity")
    evidence = _proof_evidence(proof["evidence_ids"], "catalog instance type")
    combined = list(dict.fromkeys(identity + evidence))
    if not set(combined).issubset(_proof_evidence(target.get("metadata_evidence_ids"), "combined catalog metadata")):
        raise ValueError("Catalog metadata enrichment omits its source proof references")
    for label, ids in (("identity", identity), ("instance type", evidence)):
        if set(ids) - evidence_pointers.keys():
            raise ValueError(f"Unknown catalog {label} evidence IDs")
        if not any(evidence_pointers[key] is not None for key in ids):
            raise ValueError(f"Catalog {label} enrichment has no citeable original evidence")
    path = f"{owner_path}.registry_metadata.instance_type"
    text = f"{_required(target, 'name')}: instance_type = {json.dumps(value)}."
    return ProjectedTextUnit(f"{metadata.id}:{path}", path, text, None, identifier, False), combined


def project_draft(
    metadata: PageMetadata, draft: EditorialDraftPayload,
    evidence_pointers: Mapping[str, SourcePointer | None],
    targets: Mapping[str, dict[str, Any]], instance_targets: set[str],
    *, source_urls: Mapping[str, str],
    reviewed_evidence_by_text_unit: Mapping[str, Sequence[str]] | None = None,
) -> Projection:
    """Project a whole draft and inventory every retained factual text field.

    Targets use ``id,kind,name,wiki_url,metadata_evidence_ids`` plus the typed
    fields required by their card. ``source_urls`` maps evidence IDs or source IDs
    to observed URLs. Context evidence may map to ``None``; every prose unit must
    additionally have at least one resolvable public pointer.

    With ``reviewed_evidence_by_text_unit``, use the accepted assertion evidence
    instead of the writer's suggested pointers. Every retained field, including
    metadata/labels, must be covered with citeable evidence. This changes public
    provenance/sources only; callers bind review to the unchanged display digest.
    """
    if metadata.kind not in {"zone", "instance"}:
        raise ValueError("Unsupported research page type")
    zone = metadata.kind == "zone"
    if not zone and (metadata.instance_type is None or metadata.parent_zone_id is None):
        raise ValueError("Instance page metadata requires a known instance type and parent zone")
    page: dict[str, Any] = {
        "zone_id" if zone else "instance_id": metadata.id,
        "name": metadata.name, "wiki_url": _wiki_url(metadata.wiki_url),
        "expansion_context": metadata.expansion_context, "provenance": {}, "field_status": {},
    }
    if zone:
        page["parent_continent"] = metadata.parent_continent
    else:
        page.update(instance_type=metadata.instance_type, parent_zone_id=metadata.parent_zone_id)
    provenance = page["provenance"]
    sources: dict[tuple[str, str], dict[str, str]] = {}
    origins: dict[str, tuple[str, str | None]] = {}
    registry_audit: list[tuple[str, str, str, list[str]]] = []
    catalog_audits: list[tuple[ProjectedTextUnit, list[str]]] = []
    own_type_audit: ProjectedTextUnit | None = None
    own_type_refs: list[dict[str, str]] = []
    seen_targets: set[tuple[str, str]] = set()

    def evidence_for(path: str, suggested: list[str]) -> list[str]:
        if reviewed_evidence_by_text_unit is None:
            return suggested
        prefix = f"{metadata.id}:{path}"
        return list(dict.fromkeys(
            key for field, ids in reviewed_evidence_by_text_unit.items()
            if field == prefix or field.startswith(prefix + ".") for key in ids
        ))

    def pointers(ids: list[str]) -> list[dict[str, str]]:
        resolved: list[dict[str, str]] = []
        for key in dict.fromkeys(ids):
            if key not in evidence_pointers:
                raise ValueError(f"Unknown evidence ID: {key}")
            pointer = evidence_pointers[key]
            if pointer is None:
                continue
            url = source_urls.get(key) or source_urls.get(pointer.source_id)
            if not url:
                raise ValueError(f"Missing observed source URL for evidence: {key}")
            source_key = (pointer.source_id, pointer.revision_id)
            entry = {"source_id": pointer.source_id, "revision_id": pointer.revision_id, "url": url}
            if source_key in sources and sources[source_key] != entry:
                raise ValueError(f"Conflicting source URLs for {pointer.source_id}/{pointer.revision_id}")
            sources[source_key] = entry
            value = pointer.model_dump()
            if value not in resolved:
                resolved.append(value)
        return resolved

    own_target = targets.get(metadata.id)
    if not zone and own_target is not None:
        audit = catalog_metadata_audit_unit(metadata, own_target, owner_path="catalog_metadata",
                                            evidence_pointers=evidence_pointers)
        if audit is not None:
            if own_target["instance_type"] != metadata.instance_type:
                raise ValueError("Own instance type differs from its catalog enrichment")
            own_type_audit = ProjectedTextUnit(f"{metadata.id}:instance_type", "instance_type",
                                               str(metadata.instance_type), None, metadata.id, False)
            own_type_refs = pointers(evidence_for("instance_type", audit[1]))

    for unit in draft.units:
        if (zone and unit.slot == "character") or (
            not zone and unit.slot in {"location", "instance_link", "quest_account"}
        ):
            raise ValueError(f"Illegal {metadata.kind} draft slot: {unit.slot}")
        target_ref = unit.target_ref_or_null
        if unit.slot in {"identity", "present"}:
            field = "at_a_glance" if unit.slot == "identity" else ("currently" if zone else "overview")
            refs = pointers(evidence_for(field, unit.evidence_ids))
            if not refs:
                raise ValueError(f"Draft unit has no citeable evidence: {unit.key}")
            if field in page:
                raise ValueError(f"Duplicate scalar slot: {unit.slot}")
            if not zone and unit.slot == "identity":
                refs.extend(ref for ref in own_type_refs if ref not in refs)
            page[field] = unit.text
            provenance[field if zone else ("identity_header" if unit.slot == "identity" else "story_context")] = refs
            origins[field] = (unit.key, None)
            continue
        array = _ARRAYS[unit.slot]
        rows = page.setdefault(array, [])
        index = len(rows)
        path = f"{array}.{index}"
        refs = pointers(evidence_for(path, unit.evidence_ids))
        if not refs:
            raise ValueError(f"Draft unit has no citeable evidence: {unit.key}")
        origins[path] = (unit.key, target_ref)
        if unit.slot == "history":
            rows.append({"heading": unit.title_or_null, "body": unit.text, "source_refs": refs})
            if zone:
                provenance.setdefault("history", []).extend(ref for ref in refs if ref not in provenance.get("history", []))
            continue
        if unit.slot == "activity":
            # Activities have no title slot; retain an offered title in audited text.
            text = f"{unit.title_or_null}: {unit.text}" if unit.title_or_null else unit.text
            rows.append({"text": text, "source_refs": refs})
            continue
        if target_ref is None or target_ref not in targets:
            raise ValueError(f"Unknown registered target: {target_ref}")
        target = targets[target_ref]
        if target.get("kind") != _TARGET_KINDS[unit.slot]:
            raise ValueError(f"Incompatible target kind for {unit.slot}: {target_ref}")
        identifier = _required(target, "id")
        if (array, identifier) in seen_targets:
            raise ValueError(f"Duplicate card target: {identifier}")
        seen_targets.add((array, identifier))
        name, url = _required(target, "name"), _wiki_url(_required(target, "wiki_url"))
        metadata_ids = target.get("metadata_evidence_ids")
        if not isinstance(metadata_ids, list) or not metadata_ids or not all(isinstance(x, str) for x in metadata_ids):
            raise ValueError(f"Registered target requires metadata evidence: {target_ref}")
        if reviewed_evidence_by_text_unit is None:
            refs.extend(ref for ref in pointers(metadata_ids) if ref not in refs)
        for field, text, proof_ids in _registry_audit_fields(target, metadata, unit.slot):
            if unknown := set(proof_ids) - evidence_pointers.keys():
                raise ValueError(f"Unknown registry proof evidence IDs: {', '.join(sorted(unknown))}")
            if not any(evidence_pointers[key] is not None for key in proof_ids):
                raise ValueError(f"Provisional registry field has no citeable evidence: {target_ref}/{field}")
            registry_audit.append((path, field, text, proof_ids))
        audit = catalog_metadata_audit_unit(metadata, target, owner_path=path, evidence_pointers=evidence_pointers)
        if audit is not None:
            audit_unit, proof_ids = audit
            catalog_audits.append((ProjectedTextUnit(audit_unit.id, audit_unit.field_path, audit_unit.text,
                                                     unit.key, audit_unit.target_ref_or_null, False), proof_ids))
        card = {"id": identifier, "name": name, "summary": unit.text}
        if unit.slot == "faction":
            rows.append({**card, "wiki_url": url})
            provenance.setdefault("major_factions", {})[identifier] = refs
        elif unit.slot == "location":
            if target.get("zone_id") != metadata.id:
                raise ValueError("Location card requires an established local zone relationship")
            rows.append({**card, "wiki_url": url, "zone_id": metadata.id,
                         "location_type": _required(target, "location_type"),
                         "significance_tag": _required(target, "significance_tag"), "provenance": refs})
        elif unit.slot == "character":
            rows.append({**card, "wiki_ref": url, "role": target.get("role", "uncertain")})
            provenance.setdefault("key_characters", {})[identifier] = refs
        elif unit.slot == "instance_link":
            if target.get("instance_type") not in {"raid", "dungeon"}:
                raise ValueError("Instance link requires an established instance type")
            if identifier in instance_targets and target.get("parent_zone_id") != metadata.id:
                raise ValueError("Internal instance link requires matching catalog ownership")
            rows.append({**card, "wiki_url": url})
            provenance.setdefault("instances", {})[identifier] = refs
        elif unit.slot == "quest_account":
            faction = target.get("faction")
            if faction not in {"alliance", "horde", "shared"}:
                raise ValueError("Quest account requires an evidenced faction scope")
            chain = target.get("chain_refs")
            if not isinstance(chain, list) or not chain or not all(isinstance(x, str) and x.strip() for x in chain):
                raise ValueError("Quest account requires actual supported chain references")
            rows.append({"id": identifier, "title": unit.title_or_null, "cta_hook": unit.text,
                         "faction": faction, "start_anchor": _required(target, "start_anchor"),
                         "chain_refs": chain, "wiki_refs": [url], "include_decision": "include"})
            provenance.setdefault(f"major_questlines_{faction}", {})[identifier] = refs
    for field in ("at_a_glance", "currently" if zone else "overview"):
        page["field_status"][field] = "ok" if field in page else "no_evidence"
    page["sources"] = [sources[key] for key in sorted(sources)]
    validated = ZonePage.model_validate(page) if zone else InstancePage.model_validate(page)
    page = validated.model_dump(mode="json", exclude_none=True)
    display = project_page(page, metadata.id, instance_targets=instance_targets)
    text_units: list[ProjectedTextUnit] = []
    mapping: dict[str, list[str]] = {unit.key: [] for unit in draft.units}

    def add(path: str, text: str, *, visible: bool = True, owner_path: str | None = None) -> None:
        owner_path = owner_path or (path if path in origins else path.rsplit(".", 1)[0])
        owner, target = origins.get(owner_path, (None, None))
        identifier = f"{metadata.id}:{path}"
        text_units.append(ProjectedTextUnit(identifier, path, text, owner, target, visible))
        if owner is not None:
            mapping[owner].append(identifier)

    add("name", display["name"])
    for field in ("at_a_glance", "currently", "overview", "instance_type"):
        if field in display:
            if field == "instance_type" and own_type_audit is not None:
                text_units.append(own_type_audit)
            else:
                add(field, display[field], visible=field != "instance_type")
    for index, text in enumerate(display["story_activities"]):
        add(f"story_activities.{index}", text)
    for index, row in enumerate(display["history_sections"]):
        for field in ("heading", "body"):
            if field in row:
                add(f"history_sections.{index}.{field}", row[field])
    for array in ("major_questlines", "major_factions", "location_cards", "key_characters", "instance_links"):
        for index, row in enumerate(display.get(array, [])):
            for field in ("name", "title", "summary", "cta_hook", "faction"):
                if field in row:
                    text = row[field].capitalize() if field == "faction" and row[field] != "shared" else row[field]
                    add(f"{array}.{index}.{field}", text, visible=field != "faction" or row[field] != "shared")
    for owner_path, field, text, _ in registry_audit:
        add(f"{owner_path}.registry_metadata.{field}", text, visible=False, owner_path=owner_path)
    for audit_unit, proof_ids in catalog_audits:
        text_units.append(audit_unit)
        if audit_unit.draft_unit_key_or_null is not None:
            mapping[audit_unit.draft_unit_key_or_null].append(audit_unit.id)
        pointers(evidence_for(audit_unit.field_path, proof_ids))
    for unit in draft.units:
        if not mapping[unit.key]:
            raise ValueError(f"Draft unit did not survive display projection: {unit.key}")
    if reviewed_evidence_by_text_unit is not None:
        expected = {text.id for text in text_units}
        if unexpected := reviewed_evidence_by_text_unit.keys() - expected:
            raise ValueError(f"Unknown reviewed projected text IDs: {', '.join(sorted(unexpected))}")
        for text_unit in text_units:
            if text_unit.id not in reviewed_evidence_by_text_unit:
                raise ValueError(f"Missing reviewed evidence for projected text: {text_unit.id}")
            if not pointers(list(reviewed_evidence_by_text_unit[text_unit.id])):
                raise ValueError(f"Projected text has no citeable reviewed evidence: {text_unit.id}")
        page["sources"] = [sources[key] for key in sorted(sources)]
    return Projection(page, display, tuple(text_units), {key: tuple(value) for key, value in mapping.items()})
