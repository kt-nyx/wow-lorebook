from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pipeline.common.io import read_json, write_json
from pipeline.common.run_context import ensure_run_context
from pipeline.generate.outline_authoring import (
    _outline_item,
    build_outline,
    game_language,
    review_note_timing,
    verify_outline,
    write_outline,
)
from pipeline.generate.outline_inputs import OutlineInputs
from pipeline.generate.outline_stage import (
    _preserve_reviewable_links,
    _review_catalog,
    bundle_outline_preview,
    run_outline_stage,
)
from pipeline.generate.page_outline import ItemVerdict
from pipeline.generate.saved_evidence import SavedEvidence


def test_item_metadata_alias_keeps_content_and_requirement() -> None:
    raw = _item("identity", "at_a_glance", _note("The bridge spans a river.", "e1", "timeless"))
    raw.pop("essential", None)
    raw.update(required=True, gaps=["A profile could not be resolved."])
    item = _outline_item(raw)
    assert item.essential
    assert item.notes[0].text == "The bridge spans a river."
    assert "gaps" in raw


def test_item_metadata_normalization_still_rejects_unknown_content() -> None:
    raw = _item("identity", "at_a_glance", _note("The bridge spans a river.", "e1", "timeless"))
    raw["unreviewed_claim"] = "A hidden king built the bridge."
    with pytest.raises(ValidationError):
        _outline_item(raw)


def _source() -> dict[str, Any]:
    return {
        "entity_id": "zone-valley",
        "entity_type": "zone",
        "name": "The Valley",
        "source_id": "source-valley",
        "url": "https://warcraft.wiki.gg/wiki/The_Valley",
        "revision_id": "mw:55",
        "infobox": {"Location": "The Hills"},
        "section_blocks": [
            {
                "section_role": "lead",
                "text": "A ruined bridge crosses the river in the sheltered valley.",
                "links": [],
            },
            {
                "section_role": "quests",
                "text": "The opening quest asks the player to warn the town watch.",
                "links": [],
            },
        ],
    }


def test_expansion_marker_stays_with_its_saved_section() -> None:
    source = _source()
    source["section_blocks"] = [
        {"section_role": "background", "text": "Unmarked original background."},
        {
            "section_role": "background",
            "text": "This section concerns content related to Midnight .",
        },
        {"section_role": "background", "text": "A group later passed through the old tunnel."},
        {"section_role": "entrance", "text": "The entrance lies below the watchtower."},
    ]
    store = SavedEvidence([source])
    capture = store.captures[0]
    excerpt = store.excerpt(capture, "block:2")
    assert store.resolve(excerpt.pointer).section == "background / expansion marker: Midnight"
    assert store.excerpt(capture, "block:0").section == "background"
    assert store.excerpt(capture, "block:3").section == "entrance"


def test_saved_table_keeps_boundaries_between_linked_names() -> None:
    source = _source()
    source["section_blocks"] = [
        {
            "section_role": "denizens",
            "text": "Scout Guard Sergeant Ash",
            "links": [{"anchor_text": "Scout Guard"}, {"anchor_text": "Sergeant Ash"}],
        }
    ]
    store = SavedEvidence([source])
    excerpt = store.excerpt(store.captures[0], "block:0")
    assert store.resolve(excerpt.pointer).linked_names == "Scout Guard | Sergeant Ash"


def test_long_review_diagnostic_does_not_discard_a_valid_verdict() -> None:
    verdict = ItemVerdict(id="history", support="supported", scope="applicable", reason="x" * 700)
    assert verdict.support == "supported"
    assert len(verdict.reason) == 600


def test_outline_accepts_an_exact_target_url() -> None:
    store = SavedEvidence([_source()])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    assert inputs.add(store, capture, "block:0") == "e1"
    url = "https://warcraft.wiki.gg/wiki/The_Bridge"
    inputs.targets["old-bridge"] = {
        "section": "location",
        "name": "The Bridge",
        "url": url,
        "anchors": ["e1"],
    }

    def author(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {"edition": "unresolved"}
        item = {
            "id": "bridge",
            "section": "location",
            "target": url,
            "notes": [
                {
                    "text": "A ruined bridge stands here.",
                    "evidence": ["e1"],
                    "world_time": "present",
                    "applies_to": "Location",
                    "reveal": "known_by_present",
                }
            ],
        }
        assert "old-bridge" in data["target_candidates"]
        return {"items": [item, {**item, "id": "bogus", "target": "uncaptured-place"}]}

    outline = build_outline(inputs, author)
    assert [(row.id, row.target) for row in outline.selection.items] == [("bridge", "old-bridge")]


@pytest.mark.parametrize("initial_roster_support", [False, True])
def test_local_profile_fact_survives_without_repeating_admitted_roster(
    initial_roster_support: bool,
) -> None:
    source = _source()
    source.update(entity_id="instance-school", entity_type="instance", name="The School")
    source["section_blocks"] = [
        {"section_role": "lead", "text": "The School is an active academy of magic."},
        {"section_role": "denizens", "text": "Professor Ash is the second boss in the School."},
    ]
    role = "Professor Ash teaches the academy's students how to shape convincing illusions."
    profile = {
        **source,
        "source_id": "source-ash",
        "url": "https://warcraft.wiki.gg/wiki/Professor_Ash",
        "auxiliary_role": "character_profile",
        "section_blocks": [{"section_role": "adventure_guide_edit", "text": role}],
    }
    store = SavedEvidence([source, profile])
    root, person = store.captures
    inputs = OutlineInputs(root)
    inputs.add(store, root, "block:0")
    inputs.add(store, root, "block:1")
    inputs.add(store, person, "block:0")
    inputs.targets["character-ash"] = {
        "section": "character",
        "name": "Professor Ash",
        "url": profile["url"],
        "anchors": ["e2", "e3"],
        "direct_anchors": ["e2"],
    }

    def select(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {
                "edition": "retail",
                "situation": {"text": "The School is active.", "evidence": ["e1"]},
            }
        note = _note("Professor Ash teaches illusions at the School.", "e3", "present")
        if initial_roster_support:
            note["evidence"].append("e2")
        return {"items": [{**_item("ash", "character", note), "target": "character-ash"}]}

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "approved_claims_to_challenge" in data:
            return {"objections": []}
        if "units" in data:
            [unit] = data["units"]
            assert "e2" in unit["target_relationship"]
            return {"items": [_supported(unit)]}
        return {
            "items": [
                {**_approval(claim, data), "spans": [{"alias": "e3", "quote": role}]}
                for claim in data.get("proposed_claims", [])
            ]
        }

    outline = build_outline(inputs, select)
    if not initial_roster_support:
        assert not outline.selection.items
        return
    review_note_timing(outline, inputs, store, judge)
    assert [item.id for item in outline.selection.items] == ["ash"]

    def write(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        assert "second boss" not in json.dumps(data)
        return {"items": [_written(item) for item in data["items"]]}

    written = write_outline(outline, inputs, store, write)
    assert written["ash"].evidence == ["e3"]
    assert verify_outline(outline, written, inputs, store, judge).items[0].support == "supported"


def test_exact_excerpt_does_not_resolve_against_a_different_capture() -> None:
    source = _source()
    store = SavedEvidence([source])
    pointer = store.excerpt(store.captures[0], "block:0").pointer
    assert store.resolve(pointer).text == source["section_blocks"][0]["text"]
    relocated = {**source, "section_blocks": list(reversed(source["section_blocks"]))}
    with pytest.raises(ValueError, match="unavailable"):
        SavedEvidence([relocated]).resolve(pointer)
    with pytest.raises(ValueError, match="fingerprint"):
        store.resolve(pointer.model_copy(update={"excerpt_hash": "sha256:wrong"}))


@pytest.mark.parametrize("duplicate", [False, True])
def test_narrowed_quote_retains_actual_source_spacing_and_quote_marks(duplicate: bool) -> None:
    source = _source()
    text = "Ash’s  ‘promise’ kept the bridge open."
    source["section_blocks"][0]["text"] = f"{text} {text}" if duplicate else text
    store = SavedEvidence([source])
    pointer = store.excerpt(store.captures[0], "block:0").pointer
    quote = "Ash's ‘promise’ kept the bridge open."
    if duplicate:
        with pytest.raises(ValueError, match="exactly once"):
            store.narrow(pointer, quote)
    else:
        narrowed = store.narrow(pointer, quote)
        assert store.resolve(narrowed).text == text
        assert narrowed.excerpt_hash == pointer.excerpt_hash


def _note(text: str, key: str, when: str, reveal: str = "known_by_present") -> dict[str, Any]:
    return {
        "text": text,
        "evidence": [key],
        "world_time": when,
        "applies_to": "The Valley",
        "reveal": reveal,
    }


def _item(id: str, section: str, *notes: dict[str, Any], essential: bool = False) -> dict[str, Any]:
    return {"id": id, "section": section, "notes": list(notes), "essential": essential}


def _written(item: dict[str, Any]) -> dict[str, Any]:
    note = item["notes"][0]
    return {"id": item["id"], "text": note["text"], "evidence": note["evidence"]}


def _approval(
    claim: dict[str, Any], data: dict[str, Any], quote: str | None = None
) -> dict[str, Any]:
    note = claim["note"]
    alias = note["evidence"][0]
    return {
        "id": claim["id"],
        "disposition": "keep",
        "world_time": note["world_time"],
        "reveal": note["reveal"],
        "applicability": "applies",
        "spans": [{"alias": alias, "quote": quote or data["cited_sources"][alias]["text"]}],
        "later_relations": {key: "distinct" for key in data.get("later_anchors", {})},
    }


def _supported(unit: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": unit["id"],
        "support": "supported",
        "scope": "applicable",
        "disclosure": "safe",
        "voice": "in_world",
        "realized_claim_ids": [claim["id"] for claim in unit["allowed"]],
    }


def _complete_review() -> dict[str, str]:
    return {"situation": "supported", "coherence": "coherent", "coverage": "adequate"}


def test_voice_check_distinguishes_patch_from_in_world_work() -> None:
    assert game_language("The heroic-mode instance was added in Patch 5.0.4.")
    assert game_language("Players join an expedition.")
    assert not game_language("A patch of green moss grows under the bridge.")


@pytest.mark.parametrize("resolved", [False, True])
def test_preview_preserves_prior_causes_but_withholds_hidden_old_events(
    tmp_path: Path, resolved: bool, monkeypatch
) -> None:
    # Scripted historical archive construction, not a supported generation route.
    monkeypatch.setattr("pipeline.generate.outline_stage.reject_legacy_aag_generation", lambda: None)
    context = ensure_run_context("outline", artifacts_root=tmp_path)
    source = _source()
    secret = "A watchman named Ash sabotaged the bridge."
    safe = "The bridge once carried miners."
    source["section_blocks"].append(
        {
            "section_role": "history_edit",
            "text": f"{safe} {secret}",
            "links": [],
        }
    )
    write_json(context.root_dir / "source_manifest.json", [source])
    write_json(context.stage_dir("ingest") / "source_snapshots.json", [source])
    checked = []

    def author(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            if not resolved:
                return {"edition": "unresolved"}
            return {
                "edition": "retail",
                "situation": {"text": "The bridge is ruined.", "evidence": ["e1"]},
                "later": [{"text": secret, "evidence": ["e3"]}],
            }
        if "target_candidates" in data:
            return {
                "items": [
                    _item(
                        "identity",
                        "at_a_glance",
                        _note("The river divides the valley.", "e1", "timeless"),
                    ),
                    {
                        **_item(
                            "history",
                            "history",
                            _note("The bridge served the miners.", "e3", "background"),
                            _note(secret, "e3", "background"),
                            _note(
                                "A watchman secretly signaled to the miners.", "e3", "background"
                            ),
                            _note(
                                "The identity became public.", "e3", "background", reveal="later"
                            ),
                        ),
                        "title": secret,
                    },
                    _item(
                        "aftermath", "activity", _note("The bridge was restored.", "e3", "later")
                    ),
                ]
                + (
                    [_item("setup", "setup", _note("The bridge lies ruined.", "e1", "present"))]
                    if resolved
                    else []
                )
            }
        assert secret not in json.dumps(data)
        assert all(
            note["reveal"] == "known_by_present" for item in data["items"] for note in item["notes"]
        )
        history = next(item for item in data["items"] if item["section"] == "history")
        assert [note["text"] for note in history["notes"]] == ["The bridge served the miners."]
        assert safe in (row["text"] for row in data["sources"].values())
        return {"items": [_written(item) for item in data["items"]]}

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return author(_prompt, data)
        if "approved_claims_to_challenge" in data:
            return {"objections": []}
        if "proposed_claims" in data:
            rows = []
            for claim in data["proposed_claims"]:
                verdict = _approval(claim, data, safe if claim["id"] == "history/0" else None)
                if claim["id"] == "history/2":
                    verdict.update(disposition="uncertain", applicability="unknown")
                if claim["id"] in {"history/1", "history/@label"} and not resolved:
                    verdict.update(disposition="withhold")
                rows.append(verdict)
            return {"items": rows}
        if "coverage_review" in data:
            return {"items": []}
        if "projected_guide" in data:
            assert (
                data["projected_guide"]["history_sections"][0]["body"]
                == "The bridge served the miners."
            )
            assert (
                "story_activities" not in data["projected_guide"]
                or not data["projected_guide"]["story_activities"]
            )
            return _complete_review()
        checked.extend(unit["id"] for unit in data["units"])
        return {"items": [_supported(unit) for unit in data["units"]]}

    [draft] = run_outline_stage(context, author=author, judge=judge)
    bundle = bundle_outline_preview(context, [draft])
    page = read_json(bundle / "zones" / "zone-valley.json")
    assert page["history_sections"][0]["body"] == "The bridge served the miners."
    assert page["history_sections"][0]["heading"] == "Background"
    assert ("currently" in page) == resolved
    assert set(checked) == (
        {"identity", "history", "setup"} if resolved else {"identity", "history"}
    )
    report = read_json(context.reports_dir / "outline_report.json")
    assert report["complete"] == resolved
    outline = read_json(context.root_dir / "data" / "outlines" / "zone-valley.json")
    assert outline["claims"]["history/0"]["disposition"] == "approved"
    assert outline["claims"]["history/1"]["disposition"] == "withheld"
    assert outline["claims"]["history/2"]["disposition"] == "unresolved"
    assert outline["claims"]["history/@label"]["disposition"] == "withheld"
    assert any(
        gap.startswith("Timing review omitted history/1")
        for gap in report["pages"]["zone-valley"]["omissions"]
    )


def test_writer_requires_fresh_approval_when_depicted_situation_changes() -> None:
    store = SavedEvidence([_source()])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    assert inputs.add(store, capture, "block:0") == "e1"

    def select(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {
                "edition": "retail",
                "situation": {"text": "The bridge is ruined.", "evidence": ["e1"]},
            }
        return {
            "items": [
                _item(
                    "identity", "at_a_glance", _note("A bridge spans the river.", "e1", "timeless")
                )
            ]
        }

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "approved_claims_to_challenge" in data:
            return {"objections": []}
        return {"items": [_approval(claim, data) for claim in data.get("proposed_claims", [])]}

    outline = build_outline(inputs, select)
    review_note_timing(outline, inputs, store, judge)
    assert outline.claims["identity/0"].disposition == "approved"

    def write(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        return {"items": [_written(item) for item in data["items"]]}

    assert "identity" in write_outline(outline, inputs, store, write)
    outline.selection.context.situation = None

    def unexpected_write(_prompt: str, _data: dict[str, Any]) -> dict[str, Any]:
        pytest.fail("The writer received claims for a changed depiction")

    assert write_outline(outline, inputs, store, unexpected_write) == {}


@pytest.mark.parametrize("audit_error", [None, "quote", "id"])
def test_coverage_recovery_reviews_new_causes_before_the_writer_sees_them(
    audit_error: str | None,
) -> None:
    source = _source()
    source["section_blocks"].append(
        {
            "section_role": "history_edit",
            "text": "The river flooded and swept away the bridge. Repairs began the following year.",
        }
    )
    store = SavedEvidence([source])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    assert inputs.add(store, capture, "block:0") == "e1"
    assert inputs.add(store, capture, "block:2") == "e2"

    def select(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {
                "edition": "retail",
                "situation": {"text": "The bridge is ruined.", "evidence": ["e1"]},
            }
        return {
            "items": [
                _item(
                    "identity", "at_a_glance", _note("A bridge spans the river.", "e1", "timeless")
                )
            ]
        }

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "approved_claims_to_challenge" in data:
            assert "flood/1" in data["approved_claims_to_challenge"]
            return {
                "objections": [
                    {
                        "id": "unknown-claim" if audit_error == "id" else "flood/1",
                        "kind": "later_event",
                        "reason": "The repairs occur after the currently ruined state.",
                        "proof": {
                            "alias": "e2",
                            "quote": "Uncaptured source text."
                            if audit_error == "quote"
                            else "Repairs began the following year.",
                        },
                    }
                ]
            }
        if "coverage_review" in data:
            assert {item["id"] for item in data["approved"]} == {"identity"}
            return {
                "items": [
                    _item(
                        "flood",
                        "history",
                        _note("The flooded river ruined the bridge.", "e2", "background"),
                        _note("Repairs began a year after the flood.", "e2", "background"),
                    )
                ]
            }
        rows = []
        for claim in data["proposed_claims"]:
            if claim["id"] == "flood/0":
                rows.append(_approval(claim, data, "The river flooded and swept away the bridge."))
            elif claim["id"] == "flood/1":
                rows.append(_approval(claim, data, "Repairs began the following year."))
            else:
                rows.append(_approval(claim, data))
        return {"items": rows}

    def write(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        assert "Repairs began" not in json.dumps(data)
        return {"items": [_written(item) for item in data["items"]]}

    outline = build_outline(inputs, select)
    if audit_error == "id":
        with pytest.raises(ValueError, match="audit"):
            review_note_timing(outline, inputs, store, judge)
        assert outline.approval_digest is None
        return
    review_note_timing(outline, inputs, store, judge)
    written = write_outline(outline, inputs, store, write)
    assert written["flood"].text == "The flooded river ruined the bridge."
    expected = "unresolved" if audit_error == "quote" else "withheld"
    assert outline.claims["flood/1"].disposition == expected


@pytest.mark.parametrize("include_spoiler", [False, True])
def test_approved_span_must_exclude_a_known_later_fact(include_spoiler: bool) -> None:
    safe = "The bridge once carried miners."
    secret = "A watchman named Ash sabotaged the bridge."
    source = _source()
    source["section_blocks"].append({"section_role": "history_edit", "text": f"{safe} {secret}"})
    store = SavedEvidence([source])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    inputs.add(store, capture, "block:0")
    inputs.add(store, capture, "block:2")

    def select(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {
                "edition": "retail",
                "situation": {"text": "The bridge is ruined.", "evidence": ["e1"]},
                "later": [{"text": secret, "evidence": ["e2"]}],
            }
        return {"items": [_item("history", "history", _note(safe, "e2", "background"))]}

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "approved_claims_to_challenge" in data:
            return {"objections": []}
        return {
            "items": [
                _approval(claim, data, f"{safe} {secret}" if include_spoiler else safe)
                for claim in data.get("proposed_claims", [])
            ]
        }

    outline = build_outline(inputs, select)
    review_note_timing(outline, inputs, store, judge)
    if include_spoiler:
        assert outline.claims["history/0"].disposition != "approved"
        assert not outline.selection.items
    else:
        claim = outline.claims["history/0"]
        assert claim.disposition == "approved"
        assert [store.resolve(pointer).text for pointer in claim.evidence.values()] == [safe]


@pytest.mark.parametrize(
    "proposed_time,proposed_reveal", [("later", "known_by_present"), ("background", "later")]
)
def test_independent_review_can_restore_history_misclassified_by_selection(
    proposed_time: str, proposed_reveal: str
) -> None:
    source = _source()
    history = "Before the flood, miners used this bridge to carry ore across the river."
    source["section_blocks"].append({"section_role": "history_edit", "text": history})
    store = SavedEvidence([source])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    inputs.add(store, capture, "block:0")
    inputs.add(store, capture, "block:2")

    def select(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {
                "edition": "retail",
                "situation": {"text": "The bridge is ruined.", "evidence": ["e1"]},
            }
        return {
            "items": [
                _item("history", "history", _note(history, "e2", proposed_time, proposed_reveal))
            ]
        }

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "approved_claims_to_challenge" in data:
            return {"objections": []}
        return {
            "items": [
                {
                    **_approval(claim, data, history),
                    "world_time": "background",
                    "reveal": "known_by_present",
                }
                for claim in data.get("proposed_claims", [])
            ]
        }

    outline = build_outline(inputs, select)
    review_note_timing(outline, inputs, store, judge)
    assert outline.claims["history/0"].disposition == "approved"
    assert outline.selection.items[0].notes[0].world_time == "background"
    assert outline.selection.items[0].notes[0].reveal == "known_by_present"


@pytest.mark.parametrize(
    "relation,expected",
    [
        ("same_event", "withheld"),
        ("depends_on", "withheld"),
        ("unknown", "unresolved"),
        (None, "unresolved"),
    ],
)
def test_later_relation_blocks_a_paraphrase_while_preserving_independent_history(
    relation: str | None, expected: str
) -> None:
    source = _source()
    safe = "The bridge carried miners before the flood."
    hidden = "Ash had secretly cut the bridge cables."
    source["section_blocks"].append({"section_role": "history_edit", "text": f"{safe} {hidden}"})
    store = SavedEvidence([source])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    inputs.add(store, capture, "block:0")
    inputs.add(store, capture, "block:2")

    def select(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {
                "edition": "retail",
                "situation": {"text": "The bridge is ruined.", "evidence": ["e1"]},
                "later": [
                    {
                        "text": "Ash is later identified as the bridge's saboteur.",
                        "evidence": ["e2"],
                    }
                ],
            }
        return {
            "items": [
                _item("history", "history", _note(safe, "e2", "background")),
                _item(
                    "cause",
                    "history",
                    _note("The watchman cut the bridge's supporting cables.", "e2", "background"),
                ),
            ]
        }

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "approved_claims_to_challenge" in data:
            return {"objections": []}
        rows = []
        for claim in data.get("proposed_claims", []):
            is_hidden = claim["id"] == "cause/0"
            row = _approval(claim, data, hidden if is_hidden else safe)
            if is_hidden:
                row["later_relations"] = {} if relation is None else {"later-1": relation}
            rows.append(row)
        return {"items": rows}

    outline = build_outline(inputs, select)
    review_note_timing(outline, inputs, store, judge)
    assert outline.claims["cause/0"].disposition == expected
    assert outline.claims["history/0"].disposition == "approved"
    assert [item.id for item in outline.selection.items] == ["history"]


def test_repair_checks_only_failed_units_and_keeps_essential_omission_visible(
    tmp_path: Path, monkeypatch,
) -> None:
    # Scripted historical archive construction, not a supported generation route.
    monkeypatch.setattr("pipeline.generate.outline_stage.reject_legacy_aag_generation", lambda: None)
    context = ensure_run_context("outline", artifacts_root=tmp_path)
    source = _source()
    write_json(context.root_dir / "source_manifest.json", [source])
    write_json(context.stage_dir("ingest") / "source_snapshots.json", [source])
    checked = []

    def author(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return {
                "edition": "retail",
                "situation": {"text": "The bridge is ruined.", "evidence": ["e1"]},
            }
        if "target_candidates" in data:
            return {
                "items": [
                    _item(
                        "identity",
                        "at_a_glance",
                        _note("A bridge spans the valley.", "e1", "timeless"),
                    ),
                    _item("premise", "setup", _note("The bridge lies ruined.", "e1", "present")),
                    _item(
                        "history",
                        "history",
                        _note("Miners once crossed here.", "e1", "background"),
                        essential=True,
                    ),
                ]
            }
        items = [_written(item) for item in data["items"]]
        if data["feedback"] is None:
            return {"items": [items[0], {"id": items[1]["id"], "text": "Broken shape"}, items[2]]}
        assert set(data["feedback"]) == {item["id"] for item in items}
        assert "Miners once crossed here." not in json.dumps(data["feedback"])
        assert "Source does not establish miners." not in json.dumps(data["feedback"])
        return {"items": [items[0], {**items[1], "evidence": ["unavailable"]}]}

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, Any]:
        if "scope_context_only" in data:
            return author(_prompt, data)
        if "approved_claims_to_challenge" in data:
            return {"objections": []}
        if "proposed_claims" in data:
            return {"items": [_approval(claim, data) for claim in data["proposed_claims"]]}
        if "coverage_review" in data:
            return {"items": []}
        if "projected_guide" in data:
            assert data["projected_guide"]["currently"] == "The bridge lies ruined."
            assert not data["projected_guide"]["history_sections"]
            return _complete_review()
        checked.append({unit["id"] for unit in data["units"]})
        return {
            "items": [
                {
                    **_supported(unit),
                    "support": "unsupported",
                    "reason": "Source does not establish miners.",
                }
                if unit["id"] == "history"
                else _supported(unit)
                for unit in data["units"]
            ]
        }

    [draft] = run_outline_stage(context, author=author, judge=judge)
    assert checked == [{"identity", "history"}, {"premise"}]
    assert read_json(draft)["currently"] == "The bridge lies ruined."
    report = read_json(context.reports_dir / "outline_report.json")
    assert report["pages"]["zone-valley"]["missing_essential_units"] == ["history"]
    assert report["complete"] is False


def test_catalog_checks_linked_overlap_and_missing_reachability() -> None:
    expected = {"zone-valley": "zone", "instance-tower": "instance"}
    zone = {"projected_guide": {"instance_links": [{"target_id": "instance-tower"}]}}
    instance = {"projected_guide": {}}

    def judge(_prompt: str, data: dict[str, Any]) -> dict[str, str]:
        assert data["zone"] == zone
        assert data["instance"] == instance
        return {"coherence": "conflict", "reason": "The early link reveals a later event."}

    assert (
        _review_catalog({"zone-valley": zone, "instance-tower": instance}, expected, judge)[0]
        == "conflict"
    )
    assert (
        _review_catalog({"zone-valley": instance, "instance-tower": instance}, expected, judge)[0]
        == "unverified"
    )


def test_confirmed_navigation_survives_without_unverified_summary() -> None:
    store = SavedEvidence([_source()])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    assert inputs.add(store, capture, "block:0") == "e1"
    assert inputs.add(store, capture, "field:infobox:Location") == "e2"
    instance = {
        "section": "instance",
        "name": "Watchtower",
        "url": "https://warcraft.wiki.gg/wiki/Watchtower",
        "instance_type": "dungeon",
        "direct_anchors": ["e1"],
        "location_anchor": "e2",
    }
    inputs.targets = {
        "instance-tower": instance,
        "instance-unproven": {**instance, "location_anchor": None},
    }
    payload: dict[str, Any] = {"provenance": {}}
    sources: dict[str, Any] = {}
    _preserve_reviewable_links(inputs, payload, sources)
    assert payload["instance_links"] == [
        {"id": "instance-tower", "name": "Watchtower", "wiki_url": instance["url"]}
    ]
    assert len(payload["provenance"]["instances"]["instance-tower"]) == 2
