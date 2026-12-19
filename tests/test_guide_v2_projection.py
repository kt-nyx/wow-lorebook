"""Reader views must omit inactive content before resolving links and images."""

from __future__ import annotations

import copy
import json
from hashlib import sha256
from itertools import product
from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.addon.guide_v2 import (
    format_guide,
    project_guide,
    runtime_page_payload,
    validate_guide,
)
from pipeline.contracts.guide_v2 import (
    GuideBundleManifestV2,
    InstanceGuideV2,
    ViewContext,
    ZoneGuideV2,
)

FIXTURES = Path(__file__).parent / "fixtures" / "guide_v2"
ZONE = FIXTURES / "zones" / "zone-greenwood.json"
INSTANCE = FIXTURES / "instances" / "instance-emerald-archive.json"
CONTEXTS = list(product(("Alliance", "Horde", "unknown"), ("concealed", "revealed")))


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", [ZONE, INSTANCE, FIXTURES / "instances" / "instance-root-hollow.json"])
def test_runtime_preserves_the_full_explicit_v2_record(path: Path) -> None:
    raw = read(path)
    payload = runtime_page_payload(raw)
    identifier = raw.get("zone_id", raw.get("instance_id"))
    assert payload.pop("id") == identifier
    assert payload.pop("kind") == ("zone" if path == ZONE else "instance")
    assert payload == raw
    assert validate_guide(payload).model_dump(mode="json") == raw


def test_fixture_manifest_links_parents_children_and_local_assets() -> None:
    manifest = GuideBundleManifestV2.model_validate(read(FIXTURES / "manifest.json"))
    zone = ZoneGuideV2.model_validate(read(ZONE))
    children = {entry.target_guide_id for entry in zone.landmarks if entry.target_guide_id}
    assert children == set(manifest.instance_ids)
    assert {entry.instance_kind for entry in zone.landmarks if entry.target_guide_id} == {"dungeon", "raid"}
    for identifier in children:
        instance = InstanceGuideV2.model_validate(read(FIXTURES / "instances" / f"{identifier}.json"))
        assert instance.parent_zone_id == zone.zone_id
    for asset in manifest.assets:
        data = (FIXTURES / asset.path).read_bytes()
        assert sha256(data).hexdigest() == asset.sha256
        assert data[2] == 2 and len(data) == 21  # Uncompressed 1x1 24-bit TGA.


@pytest.mark.parametrize(("faction", "disclosure"), CONTEXTS)
def test_zone_views_filter_invitations_and_references_before_display(faction: str, disclosure: str) -> None:
    context = ViewContext.model_validate(dict(faction=faction, disclosure=disclosure))
    visible = project_guide(read(ZONE), context)
    expected = {"invitation-shared"}
    if faction != "unknown":
        expected.add(f"invitation-{faction.lower()}")
    assert {entry["id"] for entry in visible["story_invitations"]} == expected
    assert {entry["id"] for entry in visible["references"]} == {"river-wardens"} | (
        {f"{faction.lower()}-appeal"} if faction != "unknown" else set()
    )
    assert visible["history_sections"] == read(ZONE)["history_sections"]
    assert visible["landmarks"] == read(ZONE)["landmarks"]
    for entry in visible["story_invitations"]:
        assert entry["map_target"]["ui_map_id"] == 22
        assert entry["map_target"]["x"] == 0.35
        assert entry["entry_ref"].startswith("entry-proof-")
        assert entry["story_family_id"] in {"sanctuary", "dispatches"}
    text = format_guide(read(ZONE), context)
    assert "## Currently" in text and "## Landmarks" in text and "## Local Affairs" in text
    assert "### The woodland covenant" in text and "### The broken seal" in text
    assert "(#instance-emerald-archive)" in text and "(#instance-root-hollow)" in text
    assert "### Quiet Memorial — Memorial" in text
    assert "Mémorial d’Élune" in text
    assert "Related Instances" not in text and "Factions" not in text and "Story Activities" not in text
    if faction != "Alliance":
        assert "Alliance_keeper" not in text and "A missing dispatch" not in text
    if faction != "Horde":
        assert "Horde_keeper" not in text and "The silent road" not in text


@pytest.mark.parametrize("audience", ["alliance", "shared", None])
@pytest.mark.parametrize("faction", ["Alliance", "Horde", "unknown"])
def test_local_affairs_heading_requires_a_visible_invitation(audience: str | None, faction: str) -> None:
    raw = read(ZONE)
    raw["story_invitations"] = [entry for entry in raw["story_invitations"] if entry["faction"] == audience]
    original = copy.deepcopy(raw)
    context = ViewContext(faction=faction)
    visible = project_guide(raw, context)
    expected = audience == "shared" or audience == faction.lower()
    text = format_guide(raw, context)
    assert bool(visible["story_invitations"]) == expected
    assert ("## Local Affairs" in text) == expected
    for heading in ("## Currently", "## History", "## Landmarks"):
        assert heading in text
    for entry in raw["story_invitations"]:
        assert (entry["title"] in text) == expected
    assert raw == original


@pytest.mark.parametrize(("faction", "disclosure"), CONTEXTS)
def test_character_visibility_role_and_link_matrix(faction: str, disclosure: str) -> None:
    context = ViewContext.model_validate(dict(faction=faction, disclosure=disclosure))
    visible = project_guide(read(INSTANCE), context)
    cards = {entry["id"]: entry for entry in visible["characters"]}
    assert len(cards) > 10
    assert cards["keeper-liana"]["role"] == "Ally"
    assert "role" not in cards["quiet-scribe"]
    if faction == "unknown":
        assert "role" not in cards["border-guard"]
    else:
        assert cards["border-guard"]["role"] == ("Ally" if faction == "Alliance" else "Enemy")
    assert ("alliance-envoy" in cards) == (faction == "Alliance")
    assert ("horde-courier" in cards) == (faction == "Horde")
    assert ("ash-witness" in cards) == (disclosure == "revealed")
    assert cards["masked-guide"]["name"] == ("Arcanist Veyra" if disclosure == "revealed" else "The talking mask")
    assert cards["masked-guide"]["role"] == "Neutral"
    serialized = json.dumps(visible, ensure_ascii=False)
    formatted = format_guide(read(INSTANCE), context)
    assert "initial_roles" not in serialized and "disclosure" not in serialized
    assert '"revealed"' not in serialized and '"default"' not in serialized
    assert "Unused_record" not in serialized
    assert "## Overview" in formatted and "## Characters" in formatted
    assert "## Currently" not in formatted and "## Factions" not in formatted
    assert "(#zone-greenwood)" in formatted
    if disclosure == "concealed":
        for forbidden in ("Arcanist Veyra", "Arcanist_Veyra", "The Ash Witness", "Ash_Witness",
                          "ash-witness", "revealed-portrait", "hidden-portrait", '"veyra"', '"witness"'):
            assert forbidden not in serialized
            assert forbidden not in formatted
        assert {entry["id"] for entry in visible["references"]} == {"river-wardens", "keeper", "mask"}
    else:
        assert {entry["id"] for entry in visible["references"]} == {"river-wardens", "keeper", "veyra", "witness"}
        assert "Talking_mask" not in serialized and "safe-portrait" not in serialized


def test_known_ally_has_identical_portrait_in_both_views_without_future_hints() -> None:
    raw = read(INSTANCE)
    cards = []
    for disclosure in ("concealed", "revealed"):
        visible = project_guide(raw, ViewContext(disclosure=disclosure))
        cards.append(next(card for card in visible["characters"] if card["id"] == "keeper-liana"))
    assert cards[0] == cards[1]
    assert cards[0]["role"] == "Ally"
    assert "spoiler" not in json.dumps(cards)


def test_default_formatter_and_projection_never_mutate_input() -> None:
    raw = read(INSTANCE)
    original = copy.deepcopy(raw)
    assert format_guide(raw) == format_guide(raw, ViewContext())
    project_guide(raw, ViewContext(disclosure="revealed"))
    assert raw == original
    assert "Arcanist Veyra" not in format_guide(raw)


def test_empty_sections_are_retained_without_hidden_count_or_placeholder() -> None:
    raw = read(FIXTURES / "instances" / "instance-root-hollow.json")
    visible = project_guide(raw, ViewContext())
    assert visible["characters"] == []
    text = format_guide(raw)
    assert "## Characters" in text
    assert "hidden characters" not in text and "concealed" not in text and "0 characters" not in text


@pytest.mark.parametrize("marker", [None, "v1", "zone_guide.v9"])
def test_no_legacy_inference_or_unknown_version(marker: str | None) -> None:
    raw = read(ZONE)
    raw.pop("schema_version")
    if marker:
        raw["schema_version"] = marker
    with pytest.raises(ValueError, match="explicit"):
        runtime_page_payload(raw)


def test_typed_objects_are_revalidated_and_derived_fields_are_not_accepted_as_source() -> None:
    model = ZoneGuideV2.model_validate(read(ZONE))
    model.story_invitations[0].map_target.x = float("nan")
    with pytest.raises(ValidationError):
        project_guide(model, ViewContext())
    with pytest.raises(ValidationError):
        validate_guide(runtime_page_payload(read(INSTANCE)))


def test_rich_links_keep_exact_accented_segments_and_do_not_execute_source_markup() -> None:
    raw = read(ZONE)
    text = "Séra [false](https://evil.example) <script> & Élune"
    raw["at_a_glance"] = {"text": text, "segments": [
        {"text": "Séra ", "reference_id": "river-wardens"},
        {"text": "[false](https://evil.example) <script> & Élune", "reference_id": None},
    ]}
    visible = project_guide(raw, ViewContext())
    assert visible["at_a_glance"] == raw["at_a_glance"]
    assert "".join(part["text"] for part in visible["at_a_glance"]["segments"]) == text
    formatted = format_guide(raw)
    assert "[Séra ](<https://warcraft.wiki.gg/wiki/River_wardens>)" in formatted
    assert "[false](https://evil.example)" not in formatted
    assert "<script>" not in formatted and "&lt;script&gt; &amp; Élune" in formatted
