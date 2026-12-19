"""Resolve questline card start anchors from QuestRecord chain heads (Slice D)."""

from __future__ import annotations

from typing import Any

from pipeline.common.discovery_vocab import entry_quest_title_keywords
from pipeline.discovery.questline_cluster import (
    build_quest_title_index,
    normalize_quest_title,
    resolve_title_to_node_id,
)

# WS-C: externalized to pipeline/data/discovery_classification_vocab.v1.json (D-6).
# Chain heads are computed structurally (indegree 0); this list only PREFERS the
# breadcrumb head by title. Game-wide breadcrumb conventions only (Slice 11 evicted
# the zone-specific titles).
ENTRY_QUEST_TITLE_KEYWORDS = entry_quest_title_keywords()


def _record_faction(record: dict[str, Any], roster_row: dict[str, Any]) -> str:
    faction = str(record.get("faction", "")).strip().lower()
    if faction in {"alliance", "horde"}:
        return faction
    binding = str(roster_row.get("faction_binding", "shared")).strip().lower()
    if binding in {"alliance", "horde", "shared"}:
        return binding
    return "shared"


def _quest_title(record: dict[str, Any], roster_row: dict[str, Any]) -> str:
    return str(record.get("quest_title", "") or roster_row.get("title", "")).strip()


def _title_matches_entry_keyword(title: str) -> bool:
    normalized = normalize_quest_title(title)
    return any(keyword in normalized for keyword in ENTRY_QUEST_TITLE_KEYWORDS)


def chain_head_node_ids(
    member_node_ids: list[str],
    *,
    records_by_node: dict[str, dict[str, Any]],
    roster_by_node: dict[str, dict[str, Any]],
) -> list[str]:
    """Return fetched quests without known incoming links, including external predecessors."""
    member_set = set(member_node_ids)
    title_index = build_quest_title_index(list(roster_by_node.values()), records_by_node)
    linked_from_previous: set[str] = set()
    for node_id, record in records_by_node.items():
        if not record.get("has_questbox", True):
            continue
        faction = _record_faction(record, roster_by_node.get(node_id, {}))
        for next_title in record.get("next", []):
            next_id = resolve_title_to_node_id(
                str(next_title),
                title_index=title_index,
                prefer_faction=faction,
                records_by_node=records_by_node,
                roster_by_node=roster_by_node,
                allow_fuzzy=False,
            )
            if next_id and next_id in member_set and next_id != node_id:
                linked_from_previous.add(next_id)
    return [
        node_id
        for node_id in member_node_ids
        if node_id in records_by_node
        and records_by_node[node_id].get("has_questbox", True)
        and not records_by_node[node_id].get("previous")
        and node_id not in linked_from_previous
    ]


def _resolve_cluster_start_anchor_node(
    *,
    cluster_id: str,
    ordered_quest_rows: list[dict[str, Any]],
    records_by_node: dict[str, dict[str, Any]],
    zone_roster: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Return the selected chain-head id and its record/roster evidence."""
    _ = cluster_id
    roster_by_node = {
        str(row.get("node_id", "")): row
        for row in ordered_quest_rows
        if str(row.get("node_id", "")).strip()
    }
    member_node_ids = sorted(
        roster_by_node,
        key=lambda node_id: int(roster_by_node[node_id].get("order_in_cluster", 0) or 0),
    )
    if not member_node_ids:
        return "", {}, {}

    heads = chain_head_node_ids(
        member_node_ids,
        records_by_node=records_by_node,
        roster_by_node=zone_roster if zone_roster is not None else roster_by_node,
    )
    entry_heads = [
        node_id
        for node_id in heads
        if _title_matches_entry_keyword(
            _quest_title(records_by_node.get(node_id, {}), roster_by_node[node_id])
        )
    ]
    if not heads:
        return "", {}, {}
    chosen = sorted(
        entry_heads or heads,
        key=lambda node_id: int(roster_by_node[node_id].get("order_in_cluster", 0) or 0),
    )[0]
    return chosen, records_by_node.get(chosen, {}), roster_by_node.get(chosen, {})


def resolve_cluster_start_anchor(
    *,
    cluster_id: str,
    ordered_quest_rows: list[dict[str, Any]],
    records_by_node: dict[str, dict[str, Any]],
    zone_roster: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Pick the player-facing breadcrumb quest title for a cluster card."""
    _node_id, record, roster = _resolve_cluster_start_anchor_node(
        cluster_id=cluster_id,
        ordered_quest_rows=ordered_quest_rows,
        records_by_node=records_by_node,
        zone_roster=zone_roster,
    )
    return _quest_title(record, roster)


def resolve_cluster_start_anchor_ref(
    *,
    cluster_id: str,
    ordered_quest_rows: list[dict[str, Any]],
    records_by_node: dict[str, dict[str, Any]],
    zone_roster: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Return the graph node backing the selected player-facing start anchor."""
    node_id, _record, _roster = _resolve_cluster_start_anchor_node(
        cluster_id=cluster_id,
        ordered_quest_rows=ordered_quest_rows,
        records_by_node=records_by_node,
        zone_roster=zone_roster,
    )
    return node_id
