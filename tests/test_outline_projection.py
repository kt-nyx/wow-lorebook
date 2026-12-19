from __future__ import annotations

from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest

from pipeline.addon.package_runtime import package_runtime
from pipeline.common.io import read_json, write_json
from pipeline.common.run_context import ensure_run_context
from pipeline.generate import outline_stage
from pipeline.generate.outline_inputs import OutlineInputs
from pipeline.generate.page_outline import (
    FinalPageVerdict,
    PageOutline,
    PageVerdicts,
    ReviewedClaim,
    WrittenItem,
)
from pipeline.generate.saved_evidence import SavedEvidence


@pytest.mark.parametrize("replacement_safe", [False, True])
def test_final_review_rechecks_corrected_prose_and_withholds_unsafe_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement_safe: bool
) -> None:
    snapshot = {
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
                "text": "Floodwater destroyed the road. Townspeople barricaded the bridge afterward.",
                "links": [],
            },
        ],
    }
    store = SavedEvidence([snapshot])
    capture = store.captures[0]
    inputs = OutlineInputs(capture)
    key = inputs.add(store, capture, "block:0")
    assert key
    inputs.targets = {
        "instance-bad": {
            "section": "instance",
            "name": "The Town's Fall",
            "url": "https://warcraft.wiki.gg/wiki/The_Town%27s_Fall",
            "instance_type": "dungeon",
            "listed_anchors": [key],
        },
        "instance-safe": {
            "section": "instance",
            "name": "Watchtower",
            "url": "https://warcraft.wiki.gg/wiki/Watchtower",
            "instance_type": "dungeon",
            "listed_anchors": [key],
        },
    }
    outline = PageOutline.model_validate(
        {
            "page_id": "zone-valley",
            "page_type": "zone",
            "selection": {
                "context": {},
                "items": [
                    {
                        "id": id,
                        "section": section,
                        "title": title,
                        "notes": [
                            {
                                "text": snapshot["section_blocks"][0]["text"],
                                "evidence": [key],
                                "world_time": "present",
                                "applies_to": "The Valley",
                                "reveal": "known_by_present",
                            },
                        ],
                    }
                    for id, section, title in [
                        ("identity", "at_a_glance", ""),
                        ("situation", "setup", ""),
                        ("early", "history", "The Flood"),
                        ("late", "history", "The Town's Fall"),
                    ]
                ],
            },
            "evidence": {key: inputs.sources[key].pointer},
        }
    )
    outline.claims = {
        f"{id}/0": ReviewedClaim(
            item_id=id,
            text=f"Required claim in {id}",
            required=True,
            disposition="approved",
            world_time="background",
            reveal="known_by_present",
            proposed_evidence=[key],
            evidence={key: inputs.sources[key].pointer},
        )
        for id in ("early", "late")
    }
    monkeypatch.setattr(outline_stage, "build_outline", lambda *_, **__: outline)
    monkeypatch.setattr(outline_stage, "review_note_timing", lambda *_: None)
    monkeypatch.setattr(outline_stage, "visible_title", lambda item, _: item.title)
    repaired: list[dict[str, Any]] = []

    def write(*_: Any, feedback: dict[str, Any] | None = None) -> dict[str, WrittenItem]:
        if feedback:
            repaired.append(feedback)
            return {
                "situation": WrittenItem(
                    id="situation",
                    text=(
                        "The flood left the road in ruins."
                        if replacement_safe
                        else "The road lay ruined after the town fell."
                    ),
                    evidence=[key],
                )
            }
        return {
            id: WrittenItem(id=id, text=text, evidence=[key])
            for id, text in {
                "identity": "The valley road descends to the bridge.",
                "situation": "Barricades on the bridge caused the road to flood.",
                "early": "Floodwater destroyed the road.",
                "late": "Townspeople barricaded the bridge afterward.",
            }.items()
        }

    def verify(_outline: PageOutline, written: dict[str, WrittenItem], *_: Any) -> PageVerdicts:
        return PageVerdicts.model_validate(
            {
                "items": [
                    {
                        "id": key,
                        "support": "supported",
                        "scope": "applicable",
                        "disclosure": "safe",
                        "voice": "in_world",
                        "realized_claim_ids": [f"{key}/0"],
                    }
                    for key in written
                ]
            }
        )

    projected: list[dict[str, Any]] = []

    def final_review(
        _outline: PageOutline,
        _inputs: OutlineInputs,
        _store: SavedEvidence,
        projection: dict[str, Any],
        *_: Any,
        display_items: dict[str, str],
    ) -> FinalPageVerdict:
        projected.append(projection)
        common = {"situation": "supported", "coherence": "coherent", "coverage": "adequate"}
        if len(projected) == 1:
            assert display_items["history_sections.1"] == "late"
            return FinalPageVerdict.model_validate(
                {
                    **common,
                    "coherence": "conflict",
                    "issues": [
                        {
                            "path": "currently",
                            "kind": "unsupported",
                            "reason": "Reversed the causal order.",
                        },
                        {
                            "path": "history_sections.1.heading",
                            "kind": "unsafe",
                            "reason": "Reveals the end.",
                        },
                        {
                            "path": "instance_links.0.name",
                            "kind": "unsafe",
                            "reason": "Reveals the end.",
                        },
                        {
                            "path": "key_characters.0.summary",
                            "kind": "unverified",
                            "reason": "No character account is present.",
                        },
                    ],
                }
            )
        if not replacement_safe and len(projected) == 2:
            assert projection["currently"] == "The road lay ruined after the town fell."
            return FinalPageVerdict.model_validate(
                {
                    **common,
                    "issues": [{"path": "currently", "kind": "unsafe", "reason": "Later event."}],
                }
            )
        if replacement_safe:
            assert projection["currently"] == "The flood left the road in ruins."
        else:
            assert "currently" not in projection
        assert [row["heading"] for row in projection["history_sections"]] == ["The Flood"]
        assert [row["target_id"] for row in projection["instance_links"]] == ["instance-safe"]
        return FinalPageVerdict.model_validate(common)

    monkeypatch.setattr(outline_stage, "write_outline", write)
    monkeypatch.setattr(outline_stage, "verify_outline", verify)
    monkeypatch.setattr(outline_stage, "verify_displayed_page", final_review)
    context = ensure_run_context("projection", artifacts_root=tmp_path)
    payload, report, _ = outline_stage._author_page(
        context, store, inputs, lambda *_: {}, lambda *_: {}, {"instance-safe", "instance-bad"}
    )
    draft_path = context.stage_dir("drafts") / "zone_page" / "zone-valley.json"
    draft_path.parent.mkdir()
    write_json(draft_path, payload)
    instance_path = context.stage_dir("drafts") / "instance_page" / "instance-safe.json"
    instance_path.parent.mkdir()
    write_json(
        instance_path,
        {
            "instance_id": "instance-safe",
            "name": "Watchtower",
            "wiki_url": inputs.targets["instance-safe"]["url"],
        },
    )
    bundle = outline_stage.bundle_outline_preview(context, [draft_path, instance_path])
    assert len(projected) == (2 if replacement_safe else 3)
    assert repaired == [{"situation": {"reason": "Display review failed."}}]
    assert report["verified_item_ids"] == ["early", "identity"] + (
        ["situation"] if replacement_safe else []
    )
    assert report["excluded_display_links"] == ["instance-bad"]
    assert report["missing_essential_claims"] == ["late/0"]
    assert report["complete"] is False
    assert read_json(bundle / "zones" / "zone-valley.json") == payload
    assert read_json(bundle / "nav" / "index.json") == [
        {"zone_id": "zone-valley", "instance_id": "instance-safe"}
    ]
    archive = tmp_path / "preview.zip"
    package_runtime(bundle, archive, interface=1, preview=True)
    with ZipFile(archive) as package:
        data = package.read("Lorebook/Data.lua").decode()
    assert '["target_id"] = "instance-safe"' in data
    assert "The Town's Fall" not in data
    assert "after the town fell" not in data
