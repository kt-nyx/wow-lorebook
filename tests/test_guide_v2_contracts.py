"""Structural publication boundaries, independent of source/editorial acceptance."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from pipeline.contracts.guide_v2 import (
    CastActor,
    CastInventory,
    CharacterEntry,
    CoverageInventory,
    CoverageItem,
    GuideAsset,
    GuideBundleManifestV2,
    GuidePlan,
    InitialRoles,
    InstanceGuideV2,
    Landmark,
    MapTarget,
    RichText,
    StoryInvitation,
    ViewContext,
    ZoneGuideV2,
    export_v2_schemas,
)


def text(value: str) -> dict[str, Any]:
    return {"text": value}


def source() -> dict[str, str]:
    return {"source_id": "mw:123", "revision_id": "mw:456", "locator": "capture:original/block:1:0:20",
            "excerpt_hash": "sha256:" + "a" * 64}


def portrait(name: str = "The Scholar") -> dict[str, Any]:
    return {"name": name, "description": text("A scholar seeking the lost records of the town.")}


def character(identifier: str = "character-scholar") -> dict[str, Any]:
    return {"id": identifier, "audience": "shared", "initial_roles": {"shared": "ally"},
            "default": portrait(), "revealed": portrait()}


def zone() -> dict[str, Any]:
    return {
        "schema_version": "zone_guide.v2", "zone_id": "zone-greenwood", "name": "Greenwood",
        "wiki_url": "https://warcraft.wiki.gg/wiki/Greenwood", "at_a_glance": text("A wooded heartland."),
        "currently": text("The old farms are growing again."),
        "history_sections": [{"id": "the-old-fields", "heading": "The Old Fields", "body": text("The town traded grain.")}],
        "landmarks": [], "story_invitations": [],
    }


def instance() -> dict[str, Any]:
    return {
        "schema_version": "instance_guide.v2", "instance_id": "instance-archive", "name": "The Archive",
        "parent_zone_id": "zone-greenwood", "wiki_url": "https://warcraft.wiki.gg/wiki/Archive",
        "at_a_glance": text("An archive beneath the old keep."), "overview": text("The keep became a library."),
        "history_sections": [{"id": "the-bargain", "heading": "The Bargain", "body": text("The keep was sold.")}],
        "characters": [character()],
    }


def landmark() -> dict[str, Any]:
    return {"id": "instance-archive", "name": "The Archive", "place_type": "academy", "type_label": "Academy",
            "summary": text("The old keep houses a school."), "instance_kind": "dungeon",
            "target_guide_id": "instance-archive"}


def invitation() -> dict[str, Any]:
    return {"id": "invitation-the-fields", "story_family_id": "story-the-fields", "entry_variant_id": "entry-the-fields-alliance",
            "title": "The Threat to the Fields", "call_to_action": text("Lend the wardens your aid."), "faction": "alliance",
            "entry_ref": "entry-the-wardens", "map_target": {"ui_map_id": 22, "x": 0.25, "y": 0.75,
                                                                  "destination_id": "place-wardens-camp"}}


def test_distinct_pages_roundtrip_without_removed_collections() -> None:
    for model, payload in [(ZoneGuideV2, zone()), (InstanceGuideV2, instance())]:
        result = model.model_validate(payload)
        assert model.model_validate_json(result.model_dump_json()) == result
        assert "major_factions" not in result.model_dump()
        assert "story_activities" not in result.model_dump()
        assert "instance_links" not in result.model_dump()


@pytest.mark.parametrize("field", ["schema_version", "history_sections"])
@pytest.mark.parametrize("model,make", [(ZoneGuideV2, zone), (InstanceGuideV2, instance)])
def test_core_fields_require_explicit_current_contract(model: Any, make: Any, field: str) -> None:
    payload = make()
    payload.pop(field)
    with pytest.raises(ValidationError):
        model.model_validate(payload)
    payload = make()
    payload["schema_version"] = "v1"
    with pytest.raises(ValidationError):
        model.model_validate(payload)


@pytest.mark.parametrize("field", ["major_factions", "story_activities", "instance_links", "key_characters"])
def test_zone_rejects_old_or_removed_public_sections(field: str) -> None:
    payload = zone()
    payload[field] = []
    with pytest.raises(ValidationError):
        ZoneGuideV2.model_validate(payload)


@pytest.mark.parametrize("field", ["major_factions", "story_activities", "landmarks", "currently"])
def test_instance_rejects_wrong_section_jobs(field: str) -> None:
    payload = instance()
    payload[field] = [] if field != "currently" else text("They wait.")
    with pytest.raises(ValidationError):
        InstanceGuideV2.model_validate(payload)


def test_exact_unicode_segments_keep_spaces_and_require_declared_reference() -> None:
    payload = zone()
    payload["history_sections"][0]["body"] = {
        "text": "Éowyn — the scholar.",
        "segments": [{"text": "Éowyn", "reference_id": "ref-scholar"}, {"text": " "}, {"text": "— the scholar."}],
    }
    with pytest.raises(ValidationError, match="Unknown lore reference"):
        ZoneGuideV2.model_validate(payload)
    payload["references"] = [{"id": "ref-scholar", "wiki_url": "https://warcraft.wiki.gg/wiki/Scholar#History"}]
    result = ZoneGuideV2.model_validate(payload)
    assert "".join(segment.text for segment in result.history_sections[0].body.segments) == "Éowyn — the scholar."
    payload["history_sections"][0]["body"]["segments"][1]["text"] = "  "
    with pytest.raises(ValidationError, match="concatenate"):
        ZoneGuideV2.model_validate(payload)


@pytest.mark.parametrize("url", ["http://warcraft.wiki.gg/wiki/Town", "https://evil.example/wiki/Town",
                                  "https://warcraft.wiki.gg.evil.example/wiki/Town",
                                  "https://warcraft.wiki.gg/wiki/Town?oldid=3", "https://warcraft.wiki.gg/wiki/"])
def test_reject_unapproved_or_noncanonical_wiki_destinations(url: str) -> None:
    payload = zone()
    payload["wiki_url"] = url
    with pytest.raises(ValidationError):
        ZoneGuideV2.model_validate(payload)


def test_physical_type_is_separate_from_instance_icon_and_destination() -> None:
    result = Landmark.model_validate(landmark())
    assert result.place_type == "academy" and result.instance_kind == "dungeon"
    assert result.wiki_url is None  # Direct local identity proof need not own a separate article.
    for key in ["instance_kind", "target_guide_id"]:
        payload = landmark()
        payload.pop(key)
        with pytest.raises(ValidationError, match="both icon kind"):
            Landmark.model_validate(payload)
    payload = landmark()
    payload["target_guide_id"] = "zone-greenwood"
    with pytest.raises(ValidationError):
        Landmark.model_validate(payload)
    payload = landmark()
    payload["type_label"] = "Instance"
    with pytest.raises(ValidationError, match="in-world"):
        Landmark.model_validate(payload)


def test_city_and_containing_site_can_both_exist_with_distinct_identities() -> None:
    payload = zone()
    payload["landmarks"] = [landmark(), {"id": "place-old-city", "name": "Old City", "place_type": "city",
                                             "type_label": "City", "summary": text("The city surrounds the academy.")}]
    assert len(ZoneGuideV2.model_validate(payload).landmarks) == 2
    payload["landmarks"].append(deepcopy(payload["landmarks"][0]))
    with pytest.raises(ValidationError, match="Duplicate landmark"):
        ZoneGuideV2.model_validate(payload)


@pytest.mark.parametrize("changes", [{"ui_map_id": 0}, {"ui_map_id": True}, {"x": -0.1}, {"y": 1.01},
                                    {"x": float("nan")}, {"y": float("inf")}, {"x": "0.25"}, {"x": False}])
def test_map_data_is_finite_typed_and_normalized(changes: dict[str, Any]) -> None:
    payload = invitation()["map_target"] | changes
    with pytest.raises(ValidationError):
        MapTarget.model_validate(payload)


def test_invitations_require_known_faction_real_entry_and_map() -> None:
    assert StoryInvitation.model_validate(invitation()).faction == "alliance"
    for key in ["entry_ref", "map_target"]:
        payload = invitation()
        payload.pop(key)
        with pytest.raises(ValidationError):
            StoryInvitation.model_validate(payload)
    payload = invitation()
    payload["faction"] = "unknown"
    with pytest.raises(ValidationError):
        StoryInvitation.model_validate(payload)


def test_known_ally_is_identical_under_both_settings_and_unknown_is_not_neutral() -> None:
    result = CharacterEntry.model_validate(character())
    assert result.portrait_for_view(ViewContext()) == result.portrait_for_view(ViewContext(disclosure="revealed"))
    assert result.initial_roles.for_view(ViewContext()) == "ally"
    assert InitialRoles().for_view(ViewContext()) is None
    with pytest.raises(ValidationError):
        InitialRoles(shared="boss")  # type: ignore[arg-type]
    payload = character()
    payload["revealed"]["description"] = text("The ally later turns against the visitors.")
    with pytest.raises(ValidationError, match="same portrait"):
        CharacterEntry.model_validate(payload)


def test_faction_specific_relationship_is_not_applied_to_unknown_audience() -> None:
    roles = InitialRoles(alliance="ally", horde="enemy")
    assert roles.for_view(ViewContext(faction="Alliance")) == "ally"
    assert roles.for_view(ViewContext(faction="Horde")) == "enemy"
    assert roles.for_view(ViewContext(faction="unknown")) is None
    with pytest.raises(ValidationError, match="shared relationship"):
        InitialRoles(shared="ally", horde="enemy")


def test_concealed_identity_can_have_safe_persona_and_presence_must_be_fully_hidden() -> None:
    payload = character()
    payload["disclosure"] = {"identity_is_spoiler": True}
    payload["default"] = portrait("The Talking Skull")
    payload["revealed"] = portrait("The Noble")
    result = CharacterEntry.model_validate(payload)
    assert result.default and result.default.name == "The Talking Skull"
    payload["disclosure"] = {"presence_is_spoiler": True}
    with pytest.raises(ValidationError, match="whole default card"):
        CharacterEntry.model_validate(payload)
    payload["default"] = None
    result = CharacterEntry.model_validate(payload)
    assert result.portrait_for_view(ViewContext()) is None
    assert result.portrait_for_view(ViewContext(disclosure="revealed")) is not None
    payload["disclosure"] = {}
    with pytest.raises(ValidationError):
        CharacterEntry.model_validate(payload)


def test_current_cast_has_no_ten_character_ceiling_or_biography_requirement() -> None:
    payload = instance()
    payload["characters"] = [character(f"character-{index}") for index in range(24)]
    result = InstanceGuideV2.model_validate(payload)
    assert len(result.characters) == 24
    assert all(item.revealed.wiki_url is None for item in result.characters)


def test_private_roster_unknown_scope_is_explicit_and_required_rank_cannot_be_optional() -> None:
    actor = {"id": "character-scholar", "canonical_name": "The Scholar", "inclusion": "required",
             "encounter_classification": "boss", "audience": "unknown", "presence_scope": "Conditional original row",
             "conditional_presence": True, "variant_keys": ["variant-current"], "source_refs": [source()]}
    result = CastInventory(page_id="instance-archive", depiction_key="current", actors=[CastActor.model_validate(actor)])
    assert result.actors[0].audience == "unknown"
    actor["inclusion"] = "significant"
    with pytest.raises(ValidationError, match="required coverage"):
        CastActor.model_validate(actor)
    public = character()
    public["audience"] = "unknown"
    with pytest.raises(ValidationError):
        CharacterEntry.model_validate(public)


def test_private_coverage_cannot_excuse_required_actors_or_use_wrong_sections() -> None:
    payload = {"id": "character-scholar", "section": "characters", "required": True, "status": "missing_evidence",
               "reason": "The source is not yet readable."}
    assert CoverageItem.model_validate(payload).status == "missing_evidence"
    payload["status"] = "excluded"
    with pytest.raises(ValidationError, match="cannot be excused"):
        CoverageItem.model_validate(payload)
    payload.update(status="selected", source_refs=[source()])
    with pytest.raises(ValidationError, match="not supported"):
        CoverageInventory(page_id="zone-greenwood", depiction_key="current", items=[CoverageItem.model_validate(payload)])
    with pytest.raises(ValidationError, match="Zone guides"):
        GuidePlan(page_id="zone-greenwood", depiction_key="current", main_story="The fields were poisoned.",
                  chapters=[{"id": "plague", "purpose": "Explain the poison", "developments": ["The poison spread."]}],
                  selected_character_ids=["character-scholar"])


@pytest.mark.parametrize("path", ["../outside.tga", "/absolute.tga", "C:/outside.tga", "Textures\\image.tga",
                                 "https://example.org/image.tga", "Textures/image.png", "Textures/\nimage.tga"])
def test_assets_are_real_local_texture_references_not_arbitrary_paths(path: str) -> None:
    with pytest.raises(ValidationError):
        GuideAsset(id="asset-school", path=path, sha256="a" * 64, width=128, height=128)


def test_public_bundle_marker_and_policy_are_explicit() -> None:
    payload = {"schema_version": "guide_bundle.v2", "disclosure_policy": "character_presence.v1",
               "zone_ids": ["zone-greenwood"], "instance_ids": ["instance-archive"]}
    assert GuideBundleManifestV2.model_validate(payload).schema_version == "guide_bundle.v2"
    for key in ["schema_version", "disclosure_policy"]:
        invalid = payload.copy()
        invalid.pop(key)
        with pytest.raises(ValidationError):
            GuideBundleManifestV2.model_validate(invalid)


def test_generated_schemas_are_deterministic_and_agree_with_public_shapes(tmp_path: Path) -> None:
    written = export_v2_schemas(tmp_path)
    before = {path.name: path.read_bytes() for path in written}
    export_v2_schemas(tmp_path)
    assert before == {path.name: path.read_bytes() for path in written}
    for filename, payload in [("zone_page.schema.json", zone()), ("instance_page.schema.json", instance())]:
        schema = json.loads((tmp_path / filename).read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        assert not list(validator.iter_errors(payload))
        payload.pop("schema_version")
        assert list(validator.iter_errors(payload))
    assert len(written) == 6


def test_richtext_rejects_empty_body_but_preserves_exact_plain_text() -> None:
    assert RichText(text="A story.").text == "A story."
    with pytest.raises(ValidationError):
        RichText(text=" ")
