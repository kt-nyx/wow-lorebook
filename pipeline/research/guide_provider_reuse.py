"""Imported provider proof, separate from a child's acquisition operations."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from pipeline.research.archive_read_context import (
    archive_identity_path,
    archive_physical_path,
    archive_read_bytes,
)
from pipeline.research.guide_coordinates import (
    CURRENT_POLICY,
    POLICY,
    provider_receipt_kind,
    retained_provider_snapshot,
    verify_retained_provider_receipt,
)
from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start
from pipeline.research.guide_quest_offer_capture import offer_page_environment_policy
from pipeline.research.guide_quest_offers import (
    QuestOfferVariant,
    make_offer_variant,
    validate_offer_anchor,
)
from pipeline.research.runtime import digest


@dataclass(frozen=True)
class RetainedProviderArchive:
    directory: Path
    file_hashes: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "directory", archive_identity_path(self.directory))
        object.__setattr__(self, "file_hashes", MappingProxyType(dict(self.file_hashes)))

    def read(self, relative: str) -> Any:
        path = archive_identity_path(self.directory / relative)
        if not path.is_relative_to(archive_identity_path(self.directory)) or relative not in self.file_hashes:
            raise ValueError("Retained provider artifact is outside its admitted file map")
        raw = archive_read_bytes(path)
        if sha256(raw).hexdigest() != self.file_hashes[relative]:
            raise ValueError("Retained provider artifact changed")
        return json.loads(raw)

    def verify(self, operation: str) -> Any:
        receipt = self.read("operations/" + operation + ".json")
        policy = self.read("policy.json")
        for key in {receipt.get("raw_sha256"), *(item.get("raw_sha256") for item in receipt.get("requests", []))} - {None}:
            relative = "raw/" + key + ".bin"
            path = archive_identity_path(self.directory / relative)
            if (not path.is_relative_to(archive_identity_path(self.directory)) or relative not in self.file_hashes
                    or sha256(archive_read_bytes(path)).hexdigest() != self.file_hashes[relative]):
                raise ValueError("Retained provider raw proof changed or is unselected")
        kind = provider_receipt_kind(receipt.get("schema_version", ""))
        return verify_retained_provider_receipt(archive_physical_path(self.directory), policy, receipt, receipt["fingerprint"], operation, cast(Literal["npc", "quest", "offer"], kind))


@dataclass(frozen=True)
class RetainedSourceAction:
    operation_id: str
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    offered_evidence_ids: frozenset[str]
    provenance: dict[str, Any]


class RetainedProviderIndex:
    """Resolve only handles derived from admitted original actions and deliveries.

    Construction and every consumption reparse the original receipts/raw data.
    There is no fetch method or access to a child's provider operation cache.
    """

    def __init__(self, archives: Collection[RetainedProviderArchive], actions: Collection[RetainedSourceAction],
                 library: Any) -> None:
        self.archives = tuple(archives)
        self.actions = tuple(action for action in actions if action.name in {
            "inspect_npc_coordinates", "inspect_quest_start_coordinates", "inspect_quest_offer_variant"})
        self._action_hashes = {id(action): self._action_digest(action) for action in self.actions}
        self._coordinates: dict[str, RetainedSourceAction] = {}
        self._variants: dict[str, list[RetainedSourceAction]] = {}
        for action in self.actions:
            mapper, start, variant = self._action_proof(action, library)
            identifier = variant.external_coordinate_id if variant is not None else action.result.get("id")
            if identifier is not None and mapper is not None:
                old = self._coordinates.get(identifier)
                if old is not None and self._identity(old, library) != self._identity(action, library):
                    raise ValueError("Ambiguous retained coordinate ownership")
                self._coordinates.setdefault(identifier, action)
            if variant is not None:
                prior = self._variants.get(variant.id, [])
                # Re-reading the same immutable offer in a later reader view
                # may yield different evidence handles. Keep each qualified
                # proof alternative; never union undelivered dependencies.
                for old in prior:
                    left = {key: value for key, value in old.result["binding"].items() if key != "evidence_ids"}
                    right = {key: value for key, value in action.result["binding"].items() if key != "evidence_ids"}
                    if left != right:
                        raise ValueError("Ambiguous retained offer ownership")
                self._variants.setdefault(variant.id, []).append(action)

    @staticmethod
    def _action_digest(action: RetainedSourceAction) -> str:
        return digest({"operation_id": action.operation_id, "name": action.name, "arguments": action.arguments,
            "result": action.result, "offered_evidence_ids": sorted(action.offered_evidence_ids),
            "provenance": action.provenance})

    def _provider(self, operation: str) -> Any:
        owners = [archive for archive in self.archives if "operations/" + operation + ".json" in archive.file_hashes]
        if not owners:
            raise ValueError("Retained action has no admitted provider receipt")
        if len({archive.file_hashes["operations/" + operation + ".json"] for archive in owners}) != 1:
            raise ValueError("Conflicting retained provider receipt owners")
        return owners[0].verify(operation)

    def _snapshot(self, operation: str) -> dict[str, Any]:
        archive = next((item for item in self.archives if "operations/" + operation + ".json" in item.file_hashes), None)
        if archive is None:
            raise ValueError("Retained snapshot has no admitted provider owner")
        return retained_provider_snapshot(archive.read("operations/" + operation + ".json"), operation)

    def _identity(self, action: RetainedSourceAction, library: Any) -> tuple[Any, ...]:
        mapper, start, variant = self._action_proof(action, library)
        return (mapper.raw_sha256 if mapper is not None else None,
                start.raw_sha256 if start is not None else None,
                variant.model_dump(mode="json", exclude={"evidence_ids"}) if variant is not None else None)

    def _action_proof(self, action: RetainedSourceAction, library: Any) -> tuple[Any, Any, Any]:
        from pipeline.research.guide_quest_fields import validate_quest_start_identity
        from pipeline.research.tools import validate_npc_coordinate_identity

        if self._action_hashes[id(action)] != self._action_digest(action):
            raise ValueError("Retained source-action authority changed")
        result, args, offered = action.result, action.arguments, action.offered_evidence_ids
        if result.get("status") not in {"accepted", "partial"}:
            return None, None, None
        if action.name == "inspect_quest_offer_variant" and result.get("binding"):
            variant = QuestOfferVariant.model_validate(result["binding"])
            validate_offer_anchor(library, args, offered)
            offer = self._provider(variant.snapshot["receipt_id"])
            if variant.snapshot != self._snapshot(variant.snapshot["receipt_id"]):
                raise ValueError("Retained offer snapshot differs from original provider metadata")
            expected = make_offer_variant(library, args, offer, provider_document_id=variant.provider_document_id,
                evidence_ids=variant.evidence_ids, snapshot=variant.snapshot,
                external_coordinate_id=variant.external_coordinate_id)
            if expected != variant or offer.capture.digest != variant.capture_digest:
                raise ValueError("Retained offer differs from its original anchors/provider proof")
            mapper = start = None
            if variant.external_coordinate_id:
                matches = {}
                for archive in self.archives:
                    for path in archive.file_hashes:
                        if not path.startswith("operations/") or not path.endswith(".json"):
                            continue
                        receipt = archive.read(path)
                        if receipt.get("schema_version") not in {POLICY, CURRENT_POLICY} or receipt.get("status") != "acquired":
                            continue
                        identifier = "coordinate-" + digest({"offer": offer.capture.digest, "npc": receipt["raw_sha256"]})[:24]
                        if identifier == variant.external_coordinate_id:
                            value = archive.verify(Path(path).stem)
                            matches[value.raw_sha256] = value
                if len(matches) != 1:
                    raise ValueError("Retained offer has no unique qualified mapper relationship")
                mapper = next(iter(matches.values()))
                start = parse_wowhead_quest_start(offer.raw_bytes, source_url=offer.source_url,
                    expected_sha256=offer.raw_sha256, quest_id=offer.quest_id, expected_quest_name=offer.quest_name,
                    expected_giver_name=variant.giver_name, observed_utc=offer.observed_utc, allow_unrelated_gatherers=True,
                    page_environment_policy=offer_page_environment_policy(offer.capture))
                if mapper.npc_id != start.npc_id or mapper.name.casefold() != start.npc_name.casefold():
                    raise ValueError("Retained offer/start/NPC identities disagree")
            return mapper, start, variant
        if result.get("source_kind") not in {
                "retained_live_wowhead_npc_mapper", "retained_live_wowhead_quest_start_and_npc_mapper"}:
            return None, None, None
        mapper = self._provider(result["snapshot"]["receipt_id"])
        if result["snapshot"] != self._snapshot(result["snapshot"]["receipt_id"]):
            raise ValueError("Retained mapper snapshot differs from original provider metadata")
        if action.name == "inspect_npc_coordinates":
            expected_name = validate_npc_coordinate_identity(library, args, offered)
            if mapper.npc_id != args["npc_id"] or mapper.name.casefold() != expected_name.casefold():
                raise ValueError("Retained NPC proof disagrees with its actual original anchor")
        else:
            expected_name = validate_quest_start_identity(library, args, offered)
        start = None
        if result.get("quest_start"):
            start = self._provider(result["quest_start"]["snapshot"]["receipt_id"])
            if result["quest_start"]["snapshot"] != self._snapshot(result["quest_start"]["snapshot"]["receipt_id"]):
                raise ValueError("Retained quest snapshot differs from original provider metadata")
            if (start.quest_id != args["quest_id"] or start.quest_name.casefold() != expected_name.casefold()
                    or start.npc_name.casefold() != args["giver_name"].casefold() or mapper.npc_id != start.npc_id):
                raise ValueError("Retained quest-start proof disagrees with its exact anchors")
            identifier = "coordinate-" + digest({"npc_id": mapper.npc_id, "npc_raw": mapper.raw_sha256,
                "quest_id": start.quest_id, "quest_raw": start.raw_sha256, "giver": start.npc_name})[:24]
        else:
            identifier = "coordinate-" + digest({"npc_id": mapper.npc_id, "raw": mapper.raw_sha256})[:24]
        if result.get("id") != identifier or result.get("raw_sha256") != mapper.raw_sha256:
            raise ValueError("Retained coordinate handle differs from its immutable provider proof")
        return mapper, start, None

    def has_coordinate(self, identifier: str) -> bool:
        return identifier in self._coordinates

    def coordinate_observation(self, identifier: str, library: Any) -> Any:
        return self._action_proof(self._coordinates[identifier], library)[0]

    def quest_start_observation(self, identifier: str, library: Any) -> Any:
        return self._action_proof(self._coordinates[identifier], library)[1]

    def quest_offer_variants(self, offered: Collection[str], library: Any) -> list[Any]:
        result = []
        for alternatives in self._variants.values():
            eligible = []
            for action in alternatives:
                _, _, variant = self._action_proof(action, library)
                if not set(variant.evidence_ids) - set(offered):
                    eligible.append(variant)
            if not eligible:
                continue
            variant = sorted(eligible, key=lambda item: (-len(item.evidence_ids), digest(item.model_dump(mode="json"))))[0]
            offer = self._provider(variant.snapshot["receipt_id"])
            extra = {eid for eid in offered if library.record(eid)["document_id"] == variant.provider_document_id
                or (library.record(eid)["document_id"] == variant.document_id
                    and library.record(eid).get("field_name", "").casefold() in {"side", "faction"})}
            result.append(make_offer_variant(library, variant.anchor_arguments, offer,
                provider_document_id=variant.provider_document_id, evidence_ids=set(variant.evidence_ids) | extra,
                snapshot=variant.snapshot, external_coordinate_id=variant.external_coordinate_id))
        return result
