"""Reuse complete typed editorial views at model handoffs.

The full qualified cast/inventory and citation pointers remain host-side. Models
receive every decision and exact evidence handle, with original passages/context
supplied separately and unchanged. A view grants no additional source authority.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from pipeline.research.guide_cast import FinalizedCast
from pipeline.research.guide_models import GuideCandidateInventory
from pipeline.research.runtime import digest

POLICY = "qualified_decision_evidence_handles.v1"
MARKER = "qualified_decision_views"
_SLOTS = (("frozen_cast", "cast"), ("independent_cast", "cast"), ("candidate_inventory", "inventory"))


def decision_view(value: Mapping[str, Any], *, kind: str) -> dict[str, Any]:
    """Use the existing full-duty editorial schemas, not a new summary model."""
    from pipeline.research.guide_source_review_context import (
        cast_decision_view,
        inventory_decision_view,
    )

    if kind == "cast":
        view = cast_decision_view(FinalizedCast.model_validate(value))
    elif kind == "inventory":
        view = inventory_decision_view(GuideCandidateInventory.model_validate(value))
    else:
        raise ValueError("Unknown qualified decision view kind")
    if view is None:
        raise ValueError("A present decision slot requires its complete qualified value")
    return view.model_dump(mode="json")


def project_role_decisions(packet: dict[str, Any]) -> dict[str, Any] | None:
    """Project declared typed slots only; never traverse original source records."""
    if MARKER in packet:
        raise ValueError("Qualified decision views must be projected once from complete host decisions")
    rows = []
    for prefix in ((), ("story_context",)):
        parent = packet
        for key in prefix:
            parent = parent.get(key)
            if not isinstance(parent, dict):
                break
        if not isinstance(parent, dict):
            continue
        for name, kind in _SLOTS:
            value = parent.get(name)
            if value is None:
                continue
            projected = decision_view(value, kind=kind)
            rows.append({"path": [*prefix, name], "kind": kind, "full_sha256": digest(value),
                         "view_sha256": digest(projected)})
            parent[name] = projected
    if not rows:
        return None
    marker = {"policy": POLICY, "decisions": rows,
        "note": "Complete qualified decisions and exact evidence handles are retained. Repeated citation pointers remain in the full host owner; original passages and context are supplied separately, unchanged. This view adds no evidence authority."}
    packet[MARKER] = marker
    return deepcopy(marker)


def verify_role_decision_slot(packet: Mapping[str, Any], path: tuple[str, ...], full: Any) -> None:
    """Reproduce this native role's decision from its actual qualified owner."""
    raw = full.model_dump(mode="json") if hasattr(full, "model_dump") else full
    current: Any = packet
    for key in path:
        current = current.get(key) if isinstance(current, Mapping) else None
    marker = packet.get(MARKER)
    if marker is None:
        if current != raw:
            raise ValueError("Legacy role decision differs from its full qualified state")
        return
    if not isinstance(marker, dict) or marker.get("policy") != POLICY:
        raise ValueError("Unknown qualified decision view policy")
    matches = [row for row in marker.get("decisions", []) if row.get("path") == list(path)]
    if len(matches) != 1:
        raise ValueError("Qualified role decision lacks its exact projection binding")
    row = matches[0]
    expected_kind = next((kind for name, kind in _SLOTS if name == path[-1]), None)
    if row.get("kind") != expected_kind or set(row) != {"path", "kind", "full_sha256", "view_sha256"}:
        raise ValueError("Qualified decision binding has an unexpected shape or subject")
    expected = decision_view(raw, kind=expected_kind)
    if row["full_sha256"] != digest(raw) or row["view_sha256"] != digest(expected) or current != expected:
        raise ValueError("Qualified role view changed its source state or semantic fields")
