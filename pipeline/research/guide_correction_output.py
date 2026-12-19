"""Correction-only wire records; none of these records grants source authority.

The request owns permission, the accepted selection owns structure, and the
host owns final indices. This module deliberately has no execution/owner imports.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from pipeline.contracts.guide_v2 import (
    ID,
    SHA256,
    CharacterEntry,
    Landmark,
    StoryInvitation,
    WikiURL,
)
from pipeline.research.models import EditorialModel, Text

CollectionName = Literal["landmarks", "story_invitations", "characters"]
CardAction = Literal["added", "removed", "updated"]
AUTHORED_SUFFIXES: dict[str, frozenset[str]] = {
    "landmarks": frozenset({"name", "type_label", "summary/text"}),
    "story_invitations": frozenset({"title", "call_to_action/text", "giver_name"}),
    "characters": frozenset({"default/name", "default/description/text", "revealed/name", "revealed/description/text"}),
}


class CardChangePermission(EditorialModel):
    owner_key: Text
    collection: CollectionName
    actions: list[CardAction] = Field(min_length=1)
    existing_card_ids: list[ID] = Field(default_factory=list)
    allowed_authored_suffixes: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def supported_permission(self) -> Self:
        if (len(set(self.actions)) != len(self.actions)
                or len(set(self.existing_card_ids)) != len(self.existing_card_ids)
                or len(set(self.allowed_authored_suffixes)) != len(self.allowed_authored_suffixes)
                or set(self.allowed_authored_suffixes) - AUTHORED_SUFFIXES[self.collection]
                or (self.allowed_authored_suffixes and "updated" not in self.actions)):
            raise ValueError("Card permission requires unique supported actions and authored fields")
        return self


class GapEditPermission(EditorialModel):
    prior_gap_key: ID
    prior_gap_sha256: SHA256
    question_key: Text
    collection: CollectionName
    allow_relocation: bool = False

    @model_validator(mode="after")
    def existing_question_identity(self) -> Self:
        if self.prior_gap_key != self.question_key:
            raise ValueError("Old warning and owning Question require their exact existing shared key")
        return self


class TargetedAuthoringPolicyV2(EditorialModel):
    schema_version: Literal["targeted_structural.v2"] = "targeted_structural.v2"
    prior_draft_sha256: SHA256
    parent_selection_sha256: SHA256
    owner: Literal["entries", "selection"]
    authoring_approval_raw_sha256: SHA256
    card_permissions: list[CardChangePermission] = Field(min_length=1)
    gap_permissions: list[GapEditPermission] = Field(default_factory=list)

    @model_validator(mode="after")
    def exact_permissions(self) -> Self:
        keys = [(p.owner_key, p.collection) for p in self.card_permissions]
        gaps = [p.prior_gap_key for p in self.gap_permissions]
        if len(set(keys)) != len(keys) or len(set(gaps)) != len(gaps):
            raise ValueError("Targeted policy repeats a card scope or old gap permission")
        return self


class AuthorizedCardEditV2(EditorialModel):
    collection: CollectionName
    card_id: ID
    action: CardAction
    allowed_authored_suffixes: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def exact_fields(self) -> Self:
        if (len(set(self.allowed_authored_suffixes)) != len(self.allowed_authored_suffixes)
                or set(self.allowed_authored_suffixes) - AUTHORED_SUFFIXES[self.collection]
                or (self.action != "updated" and self.allowed_authored_suffixes)):
            raise ValueError("Card edit requires exact supported authored fields")
        return self


class AuthorizedGapAllowance(EditorialModel):
    prior_gap_key: ID
    prior_gap_sha256: SHA256
    question_key: Text
    question_sha256: SHA256
    collection: CollectionName
    card_id: ID | None
    card_ids: list[ID] = Field(min_length=1)
    field_suffix: str
    field_path: Text
    relation_keys: list[Text] = Field(min_length=1)


class GuideStructuralDeltaV2(EditorialModel):
    schema_version: Literal["guide_structural_delta.v2"] = "guide_structural_delta.v2"
    policy_sha256: SHA256
    prior_draft_sha256: SHA256
    parent_selection_sha256: SHA256
    successor_selection_sha256: SHA256
    parent_entries_sha256: SHA256
    successor_entries_sha256: SHA256
    edits: list[AuthorizedCardEditV2]
    assembly_order: dict[CollectionName, list[ID]]
    gap_allowances: list[AuthorizedGapAllowance]

    @model_validator(mode="after")
    def has_owned_work(self) -> Self:
        if not self.edits and not self.gap_allowances:
            raise ValueError("Targeted allowance requires a card edit or an exact owned warning update")
        return self


class StableFieldEvidence(EditorialModel):
    field_suffix: Text
    evidence_ids: list[Text] = Field(min_length=1)


class StableLoreLink(EditorialModel):
    field_suffix: Text
    exact_phrase: Text
    target_id: ID
    target_uri: WikiURL | None = None
    context_evidence_ids: list[Text] = Field(default_factory=list)
    context_text: Text | None = None


class CardOutputMetadata(EditorialModel):
    field_evidence: list[StableFieldEvidence]
    lore_links: list[StableLoreLink]


class AddedLandmarkOutput(CardOutputMetadata):
    kind: Literal["added_landmark"] = "added_landmark"
    collection: Literal["landmarks"] = "landmarks"
    card_id: ID
    card: Landmark


class AddedStoryInvitationOutput(CardOutputMetadata):
    kind: Literal["added_story_invitation"] = "added_story_invitation"
    collection: Literal["story_invitations"] = "story_invitations"
    card_id: ID
    card: StoryInvitation


class AddedCharacterOutput(CardOutputMetadata):
    kind: Literal["added_character"] = "added_character"
    collection: Literal["characters"] = "characters"
    card_id: ID
    card: CharacterEntry


class AuthoredFieldUpdate(EditorialModel):
    field_suffix: Text
    value: Text


class UpdatedCardOutput(CardOutputMetadata):
    kind: Literal["updated"] = "updated"
    collection: CollectionName
    card_id: ID
    authored_fields: list[AuthoredFieldUpdate] = Field(min_length=1)


ChangedCardOutput = Annotated[
    AddedLandmarkOutput | AddedStoryInvitationOutput | AddedCharacterOutput | UpdatedCardOutput,
    Field(discriminator="kind"),
]


class AuthorizedGapUpdate(EditorialModel):
    gap_key: ID
    explanation: Text
    evidence_ids: list[Text]
    collection: CollectionName
    card_id: ID | None
    field_suffix: str = ""


class CorrectionOutputV1(EditorialModel):
    schema_version: Literal["correction_output.v1"] = "correction_output.v1"
    prior_draft_sha256: SHA256
    structural_delta_sha256: SHA256
    card_outputs: list[ChangedCardOutput]
    gap_updates: list[AuthorizedGapUpdate]


class EffectiveLinkDerivationV1(EditorialModel):
    schema_version: Literal["effective_link_derivation.v1"] = "effective_link_derivation.v1"
    original_bound_prose_sha256: SHA256
    original_raw_proposals_sha256: SHA256
    retained_repair_sha256: SHA256 | None
    retained_derivation_sha256: SHA256 | None
    original_effective_proposals_sha256: SHA256
    successor_bound_prose_sha256: SHA256
    successor_raw_proposals_sha256: SHA256
    effective_proposals_sha256: SHA256
    path_map: dict[str, str]
    preserved_fields: list[tuple[str, str, str]]
