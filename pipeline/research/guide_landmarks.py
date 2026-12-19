"""Consistent public place labels for newly authored landmark selections.

Archived guides keep their original labels. The catalog constrains a new
selection, not the public archive reader or the factual identity of a site.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

LANDMARK_TYPE_LABELS = (
    "City", "Town", "Village", "Stronghold", "Camp", "Ruin", "Temple",
    "Sanctuary", "Academy", "Tomb", "Monument", "Tower", "Estate",
    "Monastery", "Harbor", "Mine", "Grove", "Cavern", "Mountain", "Lake", "Island",
    "Natural Landmark",
)


def validate_new_landmark_labels(choices: Iterable[Any]) -> None:
    """Reject improvised types before new choices reach writing."""
    for choice in choices:
        if choice.type_label not in LANDMARK_TYPE_LABELS:
            raise ValueError(
                "New landmark selections require one exact catalog type label; "
                f"got {choice.type_label!r}. Allowed labels: {', '.join(LANDMARK_TYPE_LABELS)}"
            )
