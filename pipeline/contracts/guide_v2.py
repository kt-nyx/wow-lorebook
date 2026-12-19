"""Version-2 guide publication contracts, isolated from historical v1 models.

These models describe supported shape, not factual or editorial approval. Source
bindings, the independent cast inventory and the chapter plan remain private run
artifacts. A valid page can still fail coverage, chronology or reader review.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from pipeline.contracts.models import SourcePointer

ID = Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]
ZoneID = Annotated[str, Field(pattern=r"^zone-[a-z0-9]+(?:-[a-z0-9]+)*$")]
InstanceID = Annotated[str, Field(pattern=r"^instance-[a-z0-9]+(?:-[a-z0-9]+)*$")]
PageID = Annotated[str, Field(pattern=r"^(?:zone|instance)-[a-z0-9]+(?:-[a-z0-9]+)*$")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
SHA256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Relationship = Literal["ally", "enemy", "neutral"]
Faction = Literal["alliance", "horde", "shared"]
DISCLOSURE_POLICY = "character_presence.v1"


def _wiki_url(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.netloc not in {"warcraft.wiki.gg", "wowpedia.fandom.com"}
            or not parsed.path.startswith("/wiki/") or not parsed.path.removeprefix("/wiki/")
            or parsed.query or any(char.isspace() or ord(char) < 32 for char in value)):
        raise ValueError("Use an observed canonical HTTPS wiki article destination")
    return value


WikiURL = Annotated[str, Field(min_length=1, pattern=(
    r"^https://(?:warcraft\.wiki\.gg|wowpedia\.fandom\.com)/wiki/[^\s?#]+(?:#[^\s?]+)?$"
)), AfterValidator(_wiki_url)]


class GuideModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _unique(values: list[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate {label}")


class ViewContext(GuideModel):
    faction: Literal["Alliance", "Horde", "unknown"] = "unknown"
    disclosure: Literal["concealed", "revealed"] = "concealed"


class TextSegment(GuideModel):
    # A gap between adjacent linked phrases can consist entirely of whitespace.
    text: Annotated[str, Field(min_length=1)]
    reference_id: ID | None = None


class RichText(GuideModel):
    text: Text
    segments: list[TextSegment] = Field(default_factory=list)

    @model_validator(mode="after")
    def segments_preserve_text(self) -> Self:
        if self.segments and "".join(segment.text for segment in self.segments) != self.text:
            raise ValueError("Link segments must concatenate to the exact reviewed text")
        return self


class LoreReference(GuideModel):
    id: ID
    wiki_url: WikiURL


class ImageReference(GuideModel):
    asset_id: ID
    alt_text: Text | None = None


class HistoryChapter(GuideModel):
    id: ID
    heading: Text
    body: RichText


class MapTarget(GuideModel):
    ui_map_id: Annotated[int, Field(gt=0)]
    x: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    y: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    destination_id: ID
    npc_id: Annotated[int, Field(gt=0)] | None = None
    quest_id: Annotated[int, Field(gt=0)] | None = None


class Landmark(GuideModel):
    id: ID
    name: Text
    place_type: Literal[
        "city", "town", "village", "fortress", "ruins", "temple", "academy",
        "shrine", "outpost", "natural_feature", "estate", "monastery", "landmark",
    ]
    type_label: Text
    summary: RichText
    wiki_url: WikiURL | None = None
    image: ImageReference | None = None
    instance_kind: Literal["dungeon", "raid"] | None = None
    target_guide_id: InstanceID | None = None

    @model_validator(mode="after")
    def navigation_and_label(self) -> Self:
        if (self.instance_kind is None) != (self.target_guide_id is None):
            raise ValueError("An instance landmark needs both icon kind and guide destination")
        if self.type_label.strip().casefold() in {"instance", "dungeon", "raid", "boss", "quest"}:
            raise ValueError("The public type label must describe an in-world place")
        return self


class StoryInvitation(GuideModel):
    id: ID
    story_family_id: ID
    entry_variant_id: ID
    title: Text
    call_to_action: RichText
    faction: Faction
    entry_ref: ID
    map_target: MapTarget
    giver_name: Text | None = None
    wiki_url: WikiURL | None = None


class InitialRoles(GuideModel):
    """An unknown viewer may use only a genuinely shared relationship."""

    shared: Relationship | None = None
    alliance: Relationship | None = None
    horde: Relationship | None = None

    @model_validator(mode="after")
    def shared_does_not_contradict_specific(self) -> Self:
        if self.shared is not None and any(
            value is not None and value != self.shared for value in (self.alliance, self.horde)
        ):
            raise ValueError("A shared relationship cannot conflict with a faction-specific one")
        return self

    def for_view(self, context: ViewContext) -> Relationship | None:
        if context.faction == "Alliance":
            return self.alliance or self.shared
        if context.faction == "Horde":
            return self.horde or self.shared
        return self.shared


class CharacterPortrait(GuideModel):
    name: Text
    description: RichText
    wiki_url: WikiURL | None = None
    image: ImageReference | None = None


class CharacterDisclosure(GuideModel):
    identity_is_spoiler: bool = False
    presence_is_spoiler: bool = False


class CharacterEntry(GuideModel):
    id: ID
    audience: Faction
    initial_roles: InitialRoles = Field(default_factory=InitialRoles)
    disclosure: CharacterDisclosure = Field(default_factory=CharacterDisclosure)
    default: CharacterPortrait | None
    revealed: CharacterPortrait

    @model_validator(mode="after")
    def reveal_does_not_advertise_future_turns(self) -> Self:
        protected = self.disclosure.identity_is_spoiler or self.disclosure.presence_is_spoiler
        if self.disclosure.presence_is_spoiler and self.default is not None:
            raise ValueError("Protected presence requires the whole default card to be concealed")
        if not protected and self.default != self.revealed:
            raise ValueError("Known characters need the same portrait in both disclosure views")
        if self.default is None and not protected:
            raise ValueError("A concealed card needs an explicit identity or presence disclosure reason")
        if protected and self.default == self.revealed:
            raise ValueError("A spoiler tag must protect an actual difference in public presentation")
        return self

    def portrait_for_view(self, context: ViewContext) -> CharacterPortrait | None:
        return self.revealed if context.disclosure == "revealed" else self.default


def _reference_check(texts: list[RichText], references: list[LoreReference]) -> None:
    _unique([reference.id for reference in references], "lore reference ID")
    allowed = {reference.id for reference in references}
    used = {segment.reference_id for text in texts for segment in text.segments if segment.reference_id is not None}
    if unknown := used - allowed:
        raise ValueError("Unknown lore reference IDs: " + ", ".join(sorted(unknown)))


class ZoneGuideV2(GuideModel):
    schema_version: Literal["zone_guide.v2"]
    zone_id: ZoneID
    name: Text
    wiki_url: WikiURL
    at_a_glance: RichText
    currently: RichText
    history_sections: Annotated[list[HistoryChapter], Field(min_length=1)]
    landmarks: list[Landmark]
    story_invitations: list[StoryInvitation]
    references: list[LoreReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def identity_and_references(self) -> Self:
        _unique([item.id for item in self.history_sections], "chapter ID")
        _unique([item.id for item in self.landmarks], "landmark ID")
        _unique([item.id for item in self.story_invitations], "invitation ID")
        _unique([item.entry_variant_id for item in self.story_invitations], "story entry variant")
        texts = [self.at_a_glance, self.currently, *(item.body for item in self.history_sections),
                 *(item.summary for item in self.landmarks),
                 *(item.call_to_action for item in self.story_invitations)]
        _reference_check(texts, self.references)
        return self


class InstanceGuideV2(GuideModel):
    schema_version: Literal["instance_guide.v2"]
    instance_id: InstanceID
    name: Text
    parent_zone_id: ZoneID
    wiki_url: WikiURL
    at_a_glance: RichText
    overview: RichText
    history_sections: Annotated[list[HistoryChapter], Field(min_length=1)]
    characters: list[CharacterEntry]
    references: list[LoreReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def identity_and_references(self) -> Self:
        _unique([item.id for item in self.history_sections], "chapter ID")
        _unique([item.id for item in self.characters], "character ID")
        texts = [self.at_a_glance, self.overview, *(item.body for item in self.history_sections)]
        for item in self.characters:
            texts.append(item.revealed.description)
            if item.default is not None:
                texts.append(item.default.description)
        _reference_check(texts, self.references)
        return self


class FieldEvidence(GuideModel):
    """Private original-source proof for an exact public JSON-pointer field."""

    field_path: Annotated[str, Field(pattern=r"^/")]
    source_refs: Annotated[list[SourcePointer], Field(min_length=1)]
    purpose: Literal["identity", "type", "local_role", "chronology", "disclosure", "map", "text"]


class PlannedIntroduction(GuideModel):
    entity_id: ID
    needed_context: Text


class PlannedChapter(GuideModel):
    id: ID
    purpose: Text
    developments: Annotated[list[Text], Field(min_length=1)]
    introductions: list[PlannedIntroduction] = Field(default_factory=list)
    transition_to_next: Text | None = None
    source_refs: list[SourcePointer] = Field(default_factory=list)


class GuidePlan(GuideModel):
    schema_version: Literal["guide_plan.v2"] = "guide_plan.v2"
    page_id: PageID
    depiction_key: ID
    main_story: Text
    chapters: Annotated[list[PlannedChapter], Field(min_length=1)]
    selected_landmark_ids: list[ID] = Field(default_factory=list)
    selected_story_variant_ids: list[ID] = Field(default_factory=list)
    selected_character_ids: list[ID] = Field(default_factory=list)
    unresolved_questions: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def selected_ids_unique(self) -> Self:
        _unique([chapter.id for chapter in self.chapters], "planned chapter ID")
        for values in (self.selected_landmark_ids, self.selected_story_variant_ids, self.selected_character_ids):
            _unique(values, "selected entry ID")
        if self.page_id.startswith("zone-") and self.selected_character_ids:
            raise ValueError("Zone guides do not have a Characters section")
        if self.page_id.startswith("instance-") and (self.selected_landmark_ids or self.selected_story_variant_ids):
            raise ValueError("Instance guides do not have landmark or story-invitation sections")
        return self


class CastActor(GuideModel):
    """Private roster classification; never use encounter rank as public role."""

    id: ID
    canonical_name: Text
    inclusion: Literal["required", "significant"]
    encounter_classification: Literal["boss", "mini_boss", "participant", "other"]
    audience: Literal["alliance", "horde", "shared", "unknown"]
    presence_scope: Text
    variant_keys: list[ID] = Field(default_factory=list)
    conditional_presence: bool = False
    later_created: bool = False
    source_refs: Annotated[list[SourcePointer], Field(min_length=1)]
    aliases: list[Text] = Field(default_factory=list)
    npc_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list)
    roster_row_keys: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def roster_floor_is_mandatory(self) -> Self:
        if self.encounter_classification in {"boss", "mini_boss"} and self.inclusion != "required":
            raise ValueError("Verified boss/mini-boss roster actors are required coverage")
        _unique([str(value) for value in self.npc_ids], "NPC identity")
        _unique(self.roster_row_keys, "roster row key")
        return self


class CastInventory(GuideModel):
    schema_version: Literal["cast_inventory.v2"] = "cast_inventory.v2"
    page_id: InstanceID
    depiction_key: ID
    actors: list[CastActor]
    unresolved_questions: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def actor_ids_unique(self) -> Self:
        _unique([actor.id for actor in self.actors], "cast actor ID")
        return self


class CoverageItem(GuideModel):
    id: ID
    section: Literal["history", "landmarks", "story_invitations", "characters"]
    required: bool
    status: Literal["selected", "not_applicable", "missing_evidence", "excluded"]
    reason: Text
    source_refs: list[SourcePointer] = Field(default_factory=list)

    @model_validator(mode="after")
    def required_cannot_be_excused(self) -> Self:
        if self.required and self.status in {"not_applicable", "excluded"}:
            raise ValueError("Required coverage cannot be excused as excluded or inapplicable")
        if self.status != "missing_evidence" and not self.source_refs:
            raise ValueError("A selected or excluded coverage decision requires source evidence")
        return self


class CoverageInventory(GuideModel):
    schema_version: Literal["coverage_inventory.v2"] = "coverage_inventory.v2"
    page_id: PageID
    depiction_key: ID
    items: list[CoverageItem]
    field_evidence: list[FieldEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def item_ids_unique(self) -> Self:
        _unique([item.id for item in self.items], "coverage item ID")
        allowed = {"history", "landmarks", "story_invitations"} if self.page_id.startswith("zone-") else {"history", "characters"}
        if any(item.section not in allowed for item in self.items):
            raise ValueError("Coverage item names a section not supported by this page kind")
        return self


class GuideAsset(GuideModel):
    id: ID
    path: Text
    sha256: SHA256
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]

    @model_validator(mode="after")
    def local_safe_texture(self) -> Self:
        path = PurePosixPath(self.path)
        if (path.is_absolute() or ".." in path.parts or "\\" in self.path or ":" in self.path
                or any(ord(char) < 32 for char in self.path)
                or path.suffix.casefold() not in {".tga", ".blp"}):
            raise ValueError("Use a safe relative packaged TGA/BLP texture path")
        return self


class GuideBundleManifestV2(GuideModel):
    schema_version: Literal["guide_bundle.v2"]
    disclosure_policy: Literal["character_presence.v1"]
    zone_ids: list[ZoneID]
    instance_ids: list[InstanceID]
    assets: list[GuideAsset] = Field(default_factory=list)

    @model_validator(mode="after")
    def manifest_ids_unique(self) -> Self:
        _unique(self.zone_ids + self.instance_ids, "guide ID")
        _unique([asset.id for asset in self.assets], "asset ID")
        _unique([asset.path.casefold() for asset in self.assets], "asset path")
        return self


V2_SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "zone_page": ZoneGuideV2, "instance_page": InstanceGuideV2,
    "bundle_manifest": GuideBundleManifestV2, "guide_plan": GuidePlan,
    "coverage_inventory": CoverageInventory, "cast_inventory": CastInventory,
}


def export_v2_schemas(output_dir: Path) -> list[Path]:
    """Generate only v2 schemas; never rewrite archived v1 contracts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in sorted(V2_SCHEMA_MODELS.items()):
        destination = output_dir / f"{name}.schema.json"
        destination.write_text(json.dumps(model.model_json_schema(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(destination)
    return written


if __name__ == "__main__":
    export_v2_schemas(Path(__file__).resolve().parents[2] / "schemas" / "v2")
