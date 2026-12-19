from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.common.run_context import RunContext
from pipeline.generate.outline_inputs import collect_inputs
from pipeline.generate.saved_evidence import SavedEvidence

_WIKI = "https://warcraft.wiki.gg/wiki/"


def _block(role: str, text: str, *links: str, parent: str = "") -> dict[str, Any]:
    return {
        "section_role": role,
        "parent_section_role": parent or role,
        "text": text,
        "links": [{"href": f"/wiki/{link}"} for link in links],
    }


def _capture(
    title: str, *blocks: dict[str, Any], role: str = "", starter: str = ""
) -> dict[str, Any]:
    slug = title.replace(" ", "_")
    row = {
        "entity_id": "zone-tide-valley",
        "entity_type": "zone",
        "name": "Tide Valley",
        "source_id": slug.lower(),
        "url": _WIKI + slug,
        "revision_id": "mw:42",
        "auxiliary_role": role,
        "auxiliary_target_id": slug.lower(),
        "section_blocks": blocks,
    }
    if starter:
        row["quest_record"] = {
            "quest_title": title,
            "has_questbox": True,
            "start_npc": starter,
            "source_link": f"/wiki/{slug}",
        }
    return row


def test_linked_unlock_and_public_event_without_quest_box(tmp_path: Path) -> None:
    store = SavedEvidence(
        [
            _capture(
                "Tide Valley",
                _block(
                    "early_history_edit",
                    "RPG lore links to the Night Banquet.",
                    "Night_Banquet",
                    parent="in_the_rpg_edit",
                ),
            ),
            _capture(
                "Tide Valley storyline",
                _block("campaign_edit", "Welcome to the Valley", "Welcome_to_the_Valley"),
                role="storyline",
            ),
            _capture(
                "Welcome to the Valley",
                _block(
                    "lead",
                    "Welcome to the Valley unlocks outdoor activities, including the River Watch.",
                    "River_Watch",
                ),
                role="quest",
                starter="Harbor Keeper",
            ),
            _capture(
                "River Watch",
                _block(
                    "lead", "River Watch is a public event in Tide Valley to protect the harbor."
                ),
                _block(
                    "guard_the_bank_edit",
                    "Follow the harbor keeper and defend the fishermen.",
                    parent="event_edit",
                ),
                role="quest",
            ),
            _capture(
                "Night Banquet",
                _block(
                    "lead", "Night Banquet is a public event in Far Valley for visiting travelers."
                ),
                role="quest",
            ),
        ]
    )
    inputs = collect_inputs(RunContext("preview", tmp_path), store, store.captures[0])

    [event] = inputs.activities
    assert event["name"] == "River Watch"
    assert event["url"] == _WIKI + "River_Watch"
    assert {store.resolve(inputs.sources[alias].pointer).text for alias in event["evidence"]} == {
        "River Watch is a public event in Tide Valley to protect the harbor.",
        "Follow the harbor keeper and defend the fishermen.",
        "Welcome to the Valley unlocks outdoor activities, including the River Watch.",
    }
    assert all("RPG lore" not in source.text for source in inputs.sources.values())


def test_repeatable_activity_keeps_late_storyline_section_and_named_start(tmp_path: Path) -> None:
    store = SavedEvidence(
        [
            _capture(
                "Tide Valley",
                _block(
                    "gardeners_edit",
                    "Farmers at the market offer daily quests with the Gardeners.",
                    "Gardeners",
                ),
            ),
            _capture(
                "Tide Valley storyline",
                *(
                    _block("chapter_edit", "Travel across the coast to reach the watchtower.")
                    for _ in range(30)
                ),
                _block(
                    "gardeners_edit",
                    "A side quest line at the gardens leads to daily quests with the Gardeners.",
                    "Gardeners",
                ),
                _block(
                    "gardeners_edit",
                    "First help clear the overgrown garden with A Helping Hand.",
                    "A_Helping_Hand",
                ),
                _block(
                    "gardeners_edit", "Daily quests become available after tending your first crop."
                ),
                role="storyline",
            ),
            _capture(
                "Gardeners",
                _block(
                    "player_operated_garden_edit",
                    "A short quest chain leads to a farming mini-game at the market garden.",
                ),
                _block(
                    "player_operated_garden_edit",
                    "Once the first plot is unlocked, plant seeds and harvest the ripened crops.",
                ),
                role="faction_profile",
            ),
            _capture(
                "A Helping Hand",
                _block("objectives_edit", "Clear the larger rocks so the garden can be planted."),
                role="quest",
                starter="Farmer Grey",
            ),
        ]
    )
    inputs = collect_inputs(RunContext("preview", tmp_path), store, store.captures[0])

    [activity] = inputs.activities
    assert activity["name"] == "Gardeners"
    excerpts = {store.resolve(inputs.sources[alias].pointer).text for alias in activity["evidence"]}
    assert {
        "Daily quests become available after tending your first crop.",
        "Once the first plot is unlocked, plant seeds and harvest the ripened crops.",
        "A Helping Hand",
        "Farmer Grey",
    } <= excerpts
