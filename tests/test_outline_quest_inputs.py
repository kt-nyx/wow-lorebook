from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.common.io import write_json
from pipeline.common.run_context import RunContext
from pipeline.generate.outline_inputs import collect_inputs
from pipeline.generate.saved_evidence import SavedEvidence

_WIKI = "https://warcraft.wiki.gg/wiki/"


def _capture(
    entity_id: str, name: str, blocks: list[dict[str, Any]], *, kind: str = "zone"
) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "entity_type": kind,
        "name": name,
        "source_id": f"source-{name.lower().replace(' ', '-')}",
        "url": _WIKI + name.replace(" ", "_"),
        "revision_id": "mw:42",
        "section_blocks": blocks,
    }


def _block(role: str, text: str, *paths: str) -> dict[str, Any]:
    return {
        "section_role": role,
        "text": text,
        "links": [{"href": f"/wiki/{path}"} for path in paths],
    }


def _quest(
    name: str,
    *blocks: dict[str, Any],
    previous: list[str] | None = None,
) -> dict[str, Any]:
    anchor = f"quest-{name.lower().replace(' ', '-')}"
    return {
        **_capture("zone-valley", name, list(blocks)),
        "auxiliary_role": "quest",
        "auxiliary_target_id": anchor,
        "quest_record": {
            "node_id": anchor,
            "quest_title": name,
            "has_questbox": True,
            "start_npc": "Miller",
            "source_link": f"/wiki/{name.replace(' ', '_')}",
            "previous": previous or [],
            "previous_mode": "unknown",
        },
    }


def test_direct_story_links_offer_quest_candidates_without_legacy_card_metadata(
    tmp_path: Path,
) -> None:
    root = _capture("zone-valley", "The Valley", [])
    storyline = {
        **_capture(
            "zone-valley",
            "The Valley storyline",
            [
                _block("first_chapter", "[15-30] Meet the Surveyor", "Meet_the_Surveyor"),
                _block("gardening_chapter", "[15-30] Pull the Weeds", "Pull_the_Weeds"),
                _block("gardening_chapter", "The locals also mention Visit the Market."),
            ],
        ),
        "auxiliary_role": "storyline",
    }
    store = SavedEvidence(
        [
            root,
            storyline,
            _quest("Meet the Surveyor", previous=["Gather the Surveyors", "Report to the Steward"]),
            _quest("Pull the Weeds"),
            _quest("Visit the Market"),
        ]
    )
    inputs = collect_inputs(RunContext("preview", tmp_path), store, store.captures[0])

    assert set(inputs.targets) == {"ql-quest-meet-the-surveyor", "ql-quest-pull-the-weeds"}
    surveyor = inputs.targets["ql-quest-meet-the-surveyor"]
    assert surveyor["allowed_entry_kinds"] == ["join"]
    assert surveyor["previous"] == ["Gather the Surveyors", "Report to the Steward"]
    assert surveyor["previous_mode"] == "unknown"
    [direct] = surveyor["direct_anchors"]
    assert store.resolve(inputs.sources[direct].pointer).text == "[15-30] Meet the Surveyor"


def test_only_explicit_instance_quest_relations_can_enter_page_inputs(tmp_path: Path) -> None:
    root = _capture(
        "instance-mill",
        "The Mill",
        [_block("quest_guide_edit", "[25D] Visit the Mill (Optional)", "Visit_the_Mill")],
        kind="instance",
    )
    store = SavedEvidence(
        [
            root,
            _quest("Visit the Mill", _block("lead", "This is an optional dungeon lead-in quest.")),
            _quest(
                "Nearby Farm",
                _block(
                    "objectives_edit", "Talk to the farmer who lives near The Mill.", "The_Mill"
                ),
            ),
            _quest(
                "Help the Miller",
                _block("objectives_edit", "Speak to the Miller inside The Mill.", "The_Mill"),
            ),
        ]
    )
    inputs = collect_inputs(RunContext("preview", tmp_path), store, store.captures[0])

    assert not inputs.targets
    assert [(row["name"], row["optional"]) for row in inputs.related_quests] == [
        ("Visit the Mill", True),
        ("Help the Miller", None),
    ]
    assert inputs.sources[inputs.related_quests[0]["evidence"][0]].source_role == "primary"


def test_roster_uses_recorded_presence_role_and_a_canonical_tactics_link(tmp_path: Path) -> None:
    root = _capture(
        "instance-mill",
        "The Mill",
        [
            _block("denizens_of_the_mill", "Keeper Farrow", "Keeper_Farrow_(tactics)"),
            _block("history_edit", "Foreman Jarvis abandoned the mill after a flood.", "Jarvis"),
        ],
        kind="instance",
    )
    root["structured_links"] = [{"href": "/wiki/Keeper_Farrow", "canonical_path": "Farrow"}]
    root["instance_participant_evidence"] = [
        {
            "candidate_id": f"character-{name.lower()}",
            "candidate_name": name,
            "canonical_path": f"/wiki/{name}",
            "entity_kind": "named_actor",
            "retail_scope": "retail_confirmed",
            "instance_presence_evidence": ["source:source-the-mill:section:denizens_of_the_mill"],
        }
        for name in ("Farrow", "Jarvis")
    ]
    profile = {
        **_capture(
            "instance-other-mill",
            "Farrow",
            [_block("lead", "Farrow protects the river millers from flooding.")],
        ),
        "auxiliary_role": "character_profile",
    }
    store = SavedEvidence([root, profile])
    inputs = collect_inputs(RunContext("preview", tmp_path), store, store.captures[0])

    assert set(inputs.targets) == {"character-farrow"}
    target = inputs.targets["character-farrow"]
    assert [inputs.sources[alias].text for alias in target["direct_anchors"]] == ["Keeper Farrow"]
    assert "Farrow protects the river millers from flooding." in {
        inputs.sources[alias].text for alias in target["anchors"]
    }


def test_instance_reuses_linked_lore_dialogue_from_a_capture_owned_by_another_page(
    tmp_path: Path,
) -> None:
    root = _capture("instance-mill", "The Mill", [], kind="instance")
    lore = {
        **_capture(
            "zone-valley",
            "Guard the Mill",
            [
                _block(
                    "description_edit",
                    "The miller fears that raiders will cut off the grain supply.",
                ),
                _block(
                    "completion_edit", "The raiders have fled and the valley is safe once more."
                ),
            ],
        ),
        "auxiliary_role": "quest",
    }
    context = RunContext("preview", tmp_path)
    write_json(
        context.stage_dir("discovery") / "lore_traversal_targets.json",
        [
            {
                "instance_id": "instance-mill",
                "candidate_kind": "parent",
                "source_link": "/wiki/Guard_the_Mill",
            }
        ],
    )
    store = SavedEvidence([root, lore])
    inputs = collect_inputs(context, store, store.captures[0])

    [dialogue] = inputs.sources.values()
    assert "grain supply" in store.resolve(dialogue.pointer).text
    assert dialogue.pointer.source_id == lore["source_id"]


def test_story_arc_retains_the_linked_quest_dialogue_without_a_known_starter(
    tmp_path: Path,
) -> None:
    root = _capture("zone-valley", "The Valley", [])
    storyline = {
        **_capture(
            "zone-valley",
            "The Valley storyline",
            [_block("chapter", "Report the Flood", "Report_the_Flood")],
        ),
        "auxiliary_role": "storyline",
    }
    report = _quest(
        "Report the Flood",
        _block("description_edit", "The low farms have flooded since the river changed course."),
    )
    report["quest_record"].update(start_npc="", next=["Repair the Dike"])
    repair = _quest(
        "Repair the Dike",
        _block(
            "description_edit",
            "The millers need to hold the river back to provide food for the town.",
        ),
    )
    store = SavedEvidence([root, storyline, report, repair])
    inputs = collect_inputs(RunContext("preview", tmp_path), store, store.captures[0])

    target = inputs.targets["ql-quest-report-the-flood"]
    [next_step] = target["story_context"]
    assert next_step["relation"] == "next"
    assert any("provide food" in inputs.sources[alias].text for alias in next_step["evidence"])
