"""Keep an entry decision when map research adds only equivalent offer proof.

Provider captures have their own versions. A new capture must not silently pick
a different quest, giver, faction, opening account, or coordinate meaning.
"""
from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideArtifactBinding,
    verify_artifact_binding,
)
from pipeline.research.guide_quest_offers import QuestOfferVariant, validate_offer_variant
from pipeline.research.guide_stories import (
    QuestObservation,
    StoryEntry,
    StoryGroup,
    entry_access_quest,
    selected_offer_variant,
)
from pipeline.research.runtime import digest


@dataclass(frozen=True)
class OfferMeaning:
    variant_fields: dict[str, Any]
    snapshot_fields: dict[str, Any]
    parser_context: dict[str, Any]
    normalized_fields: tuple[dict[str, Any], ...]
    description: str | None
    parser_issues: tuple[str, ...]
    coordinates: dict[str, Any] | None


def _anchor_meaning(arguments: Mapping[str, Any], library: Any) -> dict[str, Any]:
    result = dict(arguments)
    for name in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id"):
        record = library.record(arguments[name])
        pointer = library.pointer_for(arguments[name])
        if pointer is None or library.resolve(pointer)["text"] != record["text"]:
            raise ValueError("Offer anchor lacks exact original identity")
        result[name] = {"pointer": pointer.model_dump(mode="json"), "document_id": record["document_id"],
            "field_id": record.get("field_id"), "field_group": record.get("field_group"),
            "field_name": record.get("field_name"), "text": record["text"]}
    return result


def _coordinate_meaning(sources: Any, identifier: str | None) -> dict[str, Any] | None:
    if identifier is None:
        return None
    mapper = sources.coordinate_observation(identifier)
    start = sources.quest_start_observation(identifier)
    # These are source-provenance/byte-location fields, never coordinates or
    # provider phase keys. Every other declared field remains compared.
    witness_fields = {"raw_bytes", "raw_sha256", "observed_utc", "json_start", "json_stop",
                      "mapper_json_start", "mapper_json_stop"}
    npc = {key: value for key, value in asdict(mapper).items() if key not in witness_fields}
    npc["mapper_json"] = json.loads(npc["mapper_json"])
    quest = None
    if start is not None:
        quest = {key: value for key, value in asdict(start).items() if key not in witness_fields}
        quest["mapper_json"] = json.loads(quest["mapper_json"])
        quest["start_json"] = json.loads(quest["start_json"])
    return {"npc": npc, "quest_start": quest}


def offer_meaning(variant: QuestOfferVariant, *, library: Any, sources: Any,
                  offered_evidence_ids: Collection[str]) -> OfferMeaning:
    """Revalidate exact originals before deriving this closed domain projection."""
    offer = validate_offer_variant(library, variant, offered_evidence_ids, require_description=True)
    variant_witnesses = {"id", "provider_document_id", "capture_digest", "raw_sha256", "observed_utc", "evidence_ids"}
    snapshot_witnesses = {"capture_digest", "raw_sha256", "raw_path", "receipt_id", "receipt_path", "observed_utc"}
    fields = variant.model_dump(mode="json", exclude=variant_witnesses | {"snapshot", "external_coordinate_id"})
    fields["anchor_arguments"] = _anchor_meaning(variant.anchor_arguments, library)
    snapshot = {key: value for key, value in variant.snapshot.items() if key not in snapshot_witnesses}
    cap = offer.capture
    parser = {"schema_version": cap.schema_version, "acquisition_format": cap.acquisition_format,
        "parser_version": cap.parser_version, "normalization_version": cap.normalization_version,
        "content_status": cap.content_status, "context_warnings": cap.context_warnings,
        "missing_capabilities": cap.missing_capabilities}
    return OfferMeaning(fields, snapshot, parser,
        tuple(field.model_dump(mode="json", exclude={"origins"}) for field in cap.fields),
        offer.description, offer.issues, _coordinate_meaning(sources, variant.external_coordinate_id))


def _known_parser_transition(previous: QuestOfferVariant, current: QuestOfferVariant, *,
        left: OfferMeaning, right: OfferMeaning, library: Any) -> tuple[OfferMeaning, dict[str, Any]] | None:
    """Prove the known v1→v2 environment-parser transition from both raw originals.

    This is a derived comparison, not a relabeling of either archived capture.
    All other source/offer/map meaning stays under the original exact checks.
    """
    from pipeline.research.guide_coordinates import CURRENT_OFFER_POLICY, OFFER_POLICY
    from pipeline.research.guide_quest_offer_capture import (
        CURRENT_PAGE_ENVIRONMENT,
        LEGACY_OFFER_CAPTURE_POLICY,
        OFFER_CAPTURE_POLICY,
        parse_wowhead_quest_offer,
    )

    old_cap, new_cap = (library._captures[variant.provider_document_id] for variant in (previous, current))
    if ((old_cap.parser_version, old_cap.normalization_version, previous.snapshot.get("provider_policy"))
            != (LEGACY_OFFER_CAPTURE_POLICY, LEGACY_OFFER_CAPTURE_POLICY, OFFER_POLICY)
            or (new_cap.parser_version, new_cap.normalization_version, current.snapshot.get("provider_policy"))
            != (OFFER_CAPTURE_POLICY, OFFER_CAPTURE_POLICY, CURRENT_OFFER_POLICY)
            or any(key in previous.snapshot for key in ("page_environment_policy", "page_environment_version"))
            or current.snapshot.get("page_environment_policy") != CURRENT_PAGE_ENVIRONMENT):
        return None
    if (left.variant_fields != right.variant_fields or left.coordinates != right.coordinates
            or left.description != right.description or left.parser_issues != right.parser_issues
            or {k: v for k, v in left.parser_context.items() if k not in {"parser_version", "normalization_version"}}
                != {k: v for k, v in right.parser_context.items() if k not in {"parser_version", "normalization_version"}}
            or [field for field in left.normalized_fields if field["id"] != "quest:environment"]
                != [field for field in right.normalized_fields if field["id"] != "quest:environment"]):
        return None
    meanings = []
    captures = []
    for variant, original in ((previous, left), (current, right)):
        parsed = parse_wowhead_quest_offer(library.store.get_raw(variant.raw_sha256), source_url=variant.source_url,
            expected_sha256=variant.raw_sha256, quest_id=variant.quest_id, expected_quest_name=variant.quest_name,
            observed_utc=variant.observed_utc, page_environment_policy=CURRENT_PAGE_ENVIRONMENT)
        if (parsed.description != original.description or parsed.issues != original.parser_issues
                or variant.snapshot.get("live_version") != parsed.live_version
                or (variant is current and variant.snapshot.get("page_environment_version") != parsed.live_version)):
            return None
        context = {"schema_version": parsed.capture.schema_version, "acquisition_format": parsed.capture.acquisition_format,
            "parser_version": parsed.capture.parser_version, "normalization_version": parsed.capture.normalization_version,
            "content_status": parsed.capture.content_status, "context_warnings": parsed.capture.context_warnings,
            "missing_capabilities": parsed.capture.missing_capabilities}
        if any(context[key] != value for key, value in original.parser_context.items()
               if key not in {"parser_version", "normalization_version"}):
            return None
        snapshot = {**original.snapshot_fields, "provider_policy": CURRENT_OFFER_POLICY,
            "page_environment_policy": CURRENT_PAGE_ENVIRONMENT, "page_environment_version": parsed.live_version}
        meanings.append(replace(original, snapshot_fields=snapshot, parser_context=context,
            normalized_fields=tuple(field.model_dump(mode="json", exclude={"origins"}) for field in parsed.capture.fields)))
        captures.append(parsed.capture.digest)
    if meanings[0] != meanings[1]:
        return None
    return meanings[0], {"policy": "known_quest_offer_parser_transition.v1",
        "retained_policy": OFFER_POLICY, "additional_policy": CURRENT_OFFER_POLICY,
        "common_page_environment_policy": CURRENT_PAGE_ENVIRONMENT,
        "retained_raw_sha256": previous.raw_sha256, "additional_raw_sha256": current.raw_sha256,
        "derived_current_capture_sha256": captures,
        "retained_original_meaning_sha256": digest(asdict(left)),
        "additional_original_meaning_sha256": digest(asdict(right)),
        "archived_captures_unchanged": True}


def retain_quest_decisions_after_map(before: Sequence[QuestObservation], observed: Sequence[QuestObservation], *,
        library: Any, sources: Any, offered_evidence_ids: Collection[str], map_source_audit: Mapping[str, Any],
        pending: Mapping[str, tuple[StoryGroup, StoryEntry]]) -> tuple[tuple[QuestObservation, ...], dict[str, Any]]:
    """Return exact old decisions only after every added witness is equivalent."""
    def require(condition: bool) -> None:
        if not condition:
            raise CorrectionContractProblem("correction_map_source_growth_requires_entry_return")

    old = {q.key: q for q in before}
    new = {q.key: q for q in observed}
    require(len(old) == len(before) and len(new) == len(observed) and old.keys() == new.keys())
    require(map_source_audit.get("schema_version") == "guide_correction_map_sources.v2")
    roots = {"child": Path(map_source_audit["source_root"])}
    verify_artifact_binding(GuideArtifactBinding.model_validate(map_source_audit["phase"]), roots)
    bindings = []
    for action in map_source_audit["actions"]:
        if action["name"] != "inspect_quest_offer_variant":
            continue
        journal = GuideArtifactBinding.model_validate(action["provenance"]["journal"])
        receipt = verify_artifact_binding(journal, roots).value
        if receipt.get("status") == "completed" and isinstance(receipt.get("result", {}).get("binding"), dict):
            bindings.append((action, journal, QuestOfferVariant.model_validate(receipt["result"]["binding"])))
    reconciled = []
    for key, previous in old.items():
        current = new[key]
        require(previous.model_dump(mode="json", exclude={"offer_variants"})
                == current.model_dump(mode="json", exclude={"offer_variants"}))
        previous_variants = {v.id: v for v in previous.offer_variants}
        current_variants = {v.id: v for v in current.offer_variants}
        require(len(previous_variants) == len(previous.offer_variants)
            and len(current_variants) == len(current.offer_variants)
            and all(current_variants.get(identifier) == v for identifier, v in previous_variants.items()))
        for variant in current.offer_variants:
            if variant.id in previous_variants:
                continue
            candidates = []
            for route, (_, entry) in pending.items():
                quest = entry_access_quest(entry, before)
                selected = selected_offer_variant(quest, entry)
                if (quest.key == key and selected is not None
                        and all(getattr(selected, field) == getattr(variant, field) for field in (
                            "document_id", "template_context_id", "quest_id", "quest_name", "giver_name",
                            "npc_id", "faction"))):
                    candidates.append((route, selected))
            require(len(candidates) == 1)
            route, selected = candidates[0]
            witnesses = [(action, ref, bound) for action, ref, bound in bindings
                if bound.id == variant.id and route in action["matching_routes"]
                and bound.model_dump(mode="json", exclude={"evidence_ids"}) == variant.model_dump(mode="json", exclude={"evidence_ids"})
                and set(bound.evidence_ids).issubset(variant.evidence_ids)]
            require(bool(witnesses))
            left = offer_meaning(selected, library=library, sources=sources, offered_evidence_ids=offered_evidence_ids)
            right = offer_meaning(variant, library=library, sources=sources, offered_evidence_ids=offered_evidence_ids)
            transition = None
            if left != right:
                derived = _known_parser_transition(selected, variant, left=left, right=right, library=library)
                require(derived is not None)
                assert derived is not None
                left, transition = derived
            row = {"quest_key": key, "route_key": route,
                "retained_variant": selected.model_dump(mode="json"), "additional_variant": variant.model_dump(mode="json"),
                "meaning_sha256": digest(asdict(left)), "meaning": asdict(left),
                "source_actions": [ref.model_dump(mode="json") for _, ref, _ in witnesses]}
            if transition is not None:
                row["parser_transition"] = transition
            reconciled.append(row)
    return tuple(before), {"schema_version": "map_offer_witness_reconciliation.v2" if any("parser_transition" in row for row in reconciled)
            else "map_offer_witness_reconciliation.v1",
        "before_quests_sha256": digest([q.model_dump(mode="json") for q in before]),
        "observed_quests_sha256": digest([q.model_dump(mode="json") for q in observed]),
        "map_source_audit_sha256": digest(dict(map_source_audit)), "equivalent_additional_witnesses": reconciled,
        "retained_decisions_unchanged": True, "owner_approval": False}
