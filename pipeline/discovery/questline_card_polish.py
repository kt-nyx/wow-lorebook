"""Build per-cluster card metadata after significance (Slice D)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from pipeline.contracts.models import QuestlineCardMetadata, QuestlineCardMetadataArtifact
from pipeline.discovery.questline_anchor import (
    ENTRY_QUEST_TITLE_KEYWORDS,
    resolve_cluster_start_anchor,
    resolve_cluster_start_anchor_ref,
)
from pipeline.discovery.questline_arc_map import map_cluster_to_card_id
from pipeline.discovery.questline_cluster import build_quest_title_index, resolve_title_to_node_id

_ALGORITHM_VERSION = "v2-card-polish-structured-title"
_METADATA_SCHEMA_VERSION = "questline_card_metadata.v2"
_MAX_RENDERED_CHAIN_REFS = 12


def render_questline_title(metadata: dict[str, Any]) -> str:
    """Render the structured title exactly once at the page boundary."""
    base_title = str(metadata.get("base_title", "")).strip()
    faction_variant = str(metadata.get("faction_variant") or "").strip()
    phase_variant = str(metadata.get("phase_variant") or "").strip()
    variants = ([faction_variant.title()] if faction_variant else []) + (
        [phase_variant] if phase_variant else []
    )
    for variant in variants:
        suffix = f" ({variant})"
        if not base_title.casefold().endswith(suffix.casefold()):
            base_title += suffix
    return base_title


def _verified_prefix(
    start_ref: str,
    member_refs: list[str],
    records_by_node: dict[str, dict[str, Any]],
    zone_roster: dict[str, dict[str, Any]],
) -> list[str]:
    """Follow one unambiguous chain through fetched records, stopping at the first gap."""
    title_index = build_quest_title_index(list(zone_roster.values()), records_by_node)
    member_set = set(member_refs)
    prefix = [start_ref]

    def resolve(title: str, record: dict[str, Any]) -> str | None:
        return resolve_title_to_node_id(
            title, title_index=title_index, prefer_faction=str(record.get("faction", "shared")),
            records_by_node=records_by_node, roster_by_node=zone_roster, allow_fuzzy=False,
        )

    while True:
        record = records_by_node[prefix[-1]]
        linked = record.get("next") or []
        if len(linked) != 1:
            break
        next_id = resolve(str(linked[0]), record)
        if not next_id or next_id not in member_set or next_id in prefix:
            break
        next_record = records_by_node.get(next_id)
        if not next_record:
            break
        previous = next_record.get("previous") or []
        if previous and (len(previous) != 1 or resolve(str(previous[0]), next_record) != prefix[-1]):
            break
        prefix.append(next_id)
    return prefix


def build_zone_questline_card_metadata(
    *,
    zone_id: str,
    cluster_summaries: list[dict[str, Any]],
    v3_rows: list[dict[str, Any]],
    quest_records: list[dict[str, Any]],
    included_cluster_ids: list[str],
    arc_candidates_by_id: dict[str, dict[str, Any]],
    arc_families_by_candidate_id: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Return (metadata rows, report metrics)."""
    records_by_node = {
        str(record.get("node_id", "")).strip(): record
        for record in quest_records
        if str(record.get("zone_id", "")).strip() == zone_id
        and record.get("node_id") and record.get("has_questbox", True)
    }
    summaries_by_id = {
        str(summary.get("cluster_id", "")).strip(): summary
        for summary in cluster_summaries
        if str(summary.get("zone_id", "")).strip() == zone_id
    }
    rows_by_cluster: dict[str, list[dict[str, Any]]] = {}
    zone_roster: dict[str, dict[str, Any]] = {}
    for row in v3_rows:
        if str(row.get("zone_id", "")).strip() != zone_id:
            continue
        if str(row.get("node_type", "")) != "quest":
            continue
        cluster_id = str(row.get("cluster_id", "")).strip()
        if cluster_id and row.get("node_id"):
            rows_by_cluster.setdefault(cluster_id, []).append(row)
            zone_roster[str(row["node_id"])] = row

    metadata_rows: list[dict[str, Any]] = []
    entry_anchor_count = 0
    partial_arc_count = 0

    for cluster_id in included_cluster_ids:
        summary = summaries_by_id.get(cluster_id, {})
        quest_rows = sorted(
            rows_by_cluster.get(cluster_id, []),
            key=lambda row: int(row.get("order_in_cluster", 0) or 0),
        )
        candidate = arc_candidates_by_id.get(cluster_id)
        family = arc_families_by_candidate_id.get(cluster_id)
        if candidate is None or family is None:
            raise ValueError(
                f"questline_card_metadata producer: selected arc candidate {cluster_id!r} lacks arc-family membership"
            )
        base_title = str(candidate["base_title"]).strip()
        faction = str(summary.get("faction", "shared"))
        member_node_ids = [
            str(row.get("node_id", "")).strip()
            for row in quest_rows
            if str(row.get("node_id", "")).strip()
        ]
        if not member_node_ids:
            raise ValueError(
                f"questline_card_metadata producer: selected cluster {cluster_id!r} has no quest graph refs"
            )
        start_anchor = resolve_cluster_start_anchor(
            cluster_id=cluster_id,
            ordered_quest_rows=quest_rows,
            records_by_node=records_by_node,
            zone_roster=zone_roster,
        )
        start_anchor_ref = resolve_cluster_start_anchor_ref(
            cluster_id=cluster_id,
            ordered_quest_rows=quest_rows,
            records_by_node=records_by_node,
            zone_roster=zone_roster,
        )
        if not start_anchor_ref or start_anchor_ref not in records_by_node:
            raise ValueError(
                "questline_card_metadata producer: selected cluster "
                f"{cluster_id!r} has no resolvable start anchor record"
            )
        unresolved_refs: list[str] = []
        if any(node_id not in records_by_node for node_id in member_node_ids):
            prefix = _verified_prefix(start_anchor_ref, member_node_ids, records_by_node, zone_roster)
            unresolved_refs = [node_id for node_id in member_node_ids if node_id not in prefix]
            member_node_ids = prefix
            partial_arc_count += 1
        card_id = map_cluster_to_card_id(cluster_id)
        if any(keyword in start_anchor.lower() for keyword in ENTRY_QUEST_TITLE_KEYWORDS):
            entry_anchor_count += 1
        source_refs = [
            str(records_by_node[node_id].get("source_link", "")).strip()
            for node_id in member_node_ids
            if str(records_by_node[node_id].get("source_link", "")).strip()
        ]
        metadata = QuestlineCardMetadata(
            metadata_id=f"metadata-{card_id}",
            zone_id=zone_id,
            cluster_id=cluster_id,
            source_arc_id=str(family["family_id"]),
            card_id=card_id,
            canonical_id=card_id,
            base_title=base_title,
            faction=faction,
            faction_variant=candidate.get("faction_variant"),
            phase_variant=candidate.get("phase_variant"),
            start_anchor=start_anchor,
            start_anchor_ref=start_anchor_ref,
            chain_refs=member_node_ids[:_MAX_RENDERED_CHAIN_REFS],
            overflow_chain_refs=member_node_ids[_MAX_RENDERED_CHAIN_REFS:],
            unresolved_chain_refs=unresolved_refs,
            source_refs=list(dict.fromkeys(source_refs)),
            evidence_refs=member_node_ids,
            algorithm_version=_ALGORITHM_VERSION,
        )
        metadata_rows.append(metadata.model_dump(mode="json"))

    metrics = {
        "card_polish_cluster_count": len(metadata_rows),
        "card_polish_entry_anchor_count": entry_anchor_count,
        "card_polish_partial_arc_count": partial_arc_count,
    }
    return metadata_rows, metrics


def index_card_metadata_by_cluster(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index metadata rows by cluster_id for draft consumption."""
    indexed: dict[str, dict[str, Any]] = {}
    for row in rows:
        metadata = QuestlineCardMetadata.model_validate(row)
        indexed[metadata.cluster_id] = metadata.model_dump(mode="json")
    return indexed


def questline_card_metadata_artifact(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Serialize the one versioned discovery-to-draft metadata artifact."""
    return QuestlineCardMetadataArtifact(
        metadata=[QuestlineCardMetadata.model_validate(row) for row in rows]
    ).model_dump(mode="json")


def load_questline_card_metadata(path: Path) -> dict[str, dict[str, Any]]:
    """Load the clean-break metadata artifact, rejecting obsolete list artifacts."""
    if not path.exists():
        raise FileNotFoundError(
            f"questline_card_metadata reader: missing artifact from discovery.questline_card_polish; "
            f"expected schema {_METADATA_SCHEMA_VERSION} at {path}"
        )
    try:
        artifact = QuestlineCardMetadataArtifact.model_validate(
            json.loads(path.read_text(encoding="utf-8"))
        )
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(
            "questline_card_metadata reader: expected artifact from "
            f"discovery.questline_card_polish with schema {_METADATA_SCHEMA_VERSION}: {exc}"
        ) from exc
    return index_card_metadata_by_cluster(
        [metadata.model_dump(mode="json") for metadata in artifact.metadata]
    )
