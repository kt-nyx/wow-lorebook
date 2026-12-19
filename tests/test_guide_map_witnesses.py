"""A refreshed provider original may add proof, never change entry meaning."""
import json
from dataclasses import replace

import pytest
from test_guide_correction_contracts import save_binding
from test_guide_quest_offers import candidate, inspect, retained_session
from test_guide_stories import payload_for

from pipeline.research.guide_map_witnesses import offer_meaning, retain_quest_decisions_after_map
from pipeline.research.guide_quest_offer_capture import parse_wowhead_quest_offer
from pipeline.research.guide_quest_offers import make_offer_variant
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.runtime import digest


def witnesses(tmp_path, *, description_changed=False, faction_changed=False):
    active, args, offered, _ = retained_session(tmp_path, [])
    first = inspect(active, args, offered)
    quest, original, delivered = candidate(active, args, offered, first)
    original = original.model_copy(update={"external_coordinate_id": None})
    quest = quest.model_copy(update={"offer_variants": [original]})
    raw = active.store.get_raw(original.raw_sha256) + b"<!-- later retained observation -->"
    if description_changed:
        raw = raw.replace(b"calls for help in Andorhal", b"declares the Andorhal conflict already ended")
    if faction_changed:
        raw = raw.replace(b"icon-alliance]Alliance", b"icon-horde]Horde")
    sha = active.store.put_raw(raw)
    offer = parse_wowhead_quest_offer(raw, source_url=original.source_url, expected_sha256=sha,
        quest_id=original.quest_id, expected_quest_name=original.quest_name, observed_utc="2026-11-24T00:00:00Z")
    active.store.put_capture(offer.capture)
    view = active.view.model_copy(update={"capture_digests": (*active.view.capture_digests, offer.capture.digest)})
    active.store.put_view(view)
    active._extend(view)
    document = "doc-" + offer.capture.digest[:12]
    ids = set(delivered)
    for field in offer.capture.fields:
        if field.text:
            ids.update(row["evidence_id"] for row in active.library.read(document,
                selection="field:" + field.id, max_chars=6000)["units"])
    snapshot = {**original.snapshot, "capture_digest": offer.capture.digest, "raw_sha256": sha,
        "observed_utc": offer.observed_utc, "raw_path": "raw/" + sha + ".bin",
        "receipt_id": "map-offer", "receipt_path": "operations/map-offer.json"}
    snapshot["faction"] = offer.faction
    fresh = make_offer_variant(active.library, args, offer, provider_document_id=document,
        evidence_ids={args[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
        | {eid for eid in ids if active.library.record(eid)["document_id"] == document}
        | {eid for eid in delivered if active.library.record(eid).get("field_name", "").casefold() in {"side", "faction"}},
        snapshot=snapshot)
    group = StoryDecisionPayload.model_validate(payload_for([quest])).groups[0]
    entry = group.entries[0].model_copy(update={"offer_variant_id": original.id,
        "giver_name": original.giver_name, "faction": original.faction})
    route = "selected-opening"
    journal = save_binding(tmp_path / "archive", "sources/results/map-offer.json",
        {"status": "completed", "result": {"binding": fresh.model_dump(mode="json")}})
    phase = save_binding(tmp_path / "archive", "editorial/map.json", {"accepted": "phase"})
    # save_binding defaults to parent; these are explicit fake host audit inputs
    # for domain tests. The real map-chain tests verify native delivery/lineage.
    journal = journal.model_copy(update={"root_id": "child"})
    phase = phase.model_copy(update={"root_id": "child"})
    audit = {"schema_version": "guide_correction_map_sources.v2", "source_root": str(tmp_path / "archive"),
        "phase": phase.model_dump(mode="json"), "actions": [{"name": "inspect_quest_offer_variant",
            "matching_routes": [route], "provenance": {"journal": journal.model_dump(mode="json")}}]}
    return active, quest, original, fresh, ids, audit, {route: (group, entry)}


def apply(f, *, changed=None):
    active, quest, old, fresh, ids, audit, pending = f
    observed = changed or quest.model_copy(update={"offer_variants": [old, fresh]})
    return retain_quest_decisions_after_map([quest], [observed], library=active.library, sources=active,
        offered_evidence_ids=ids, map_source_audit=audit, pending=pending)


def test_new_capture_retains_exact_decision_and_both_raw_witnesses(tmp_path):
    f = witnesses(tmp_path)
    kept, receipt = apply(f)
    assert kept[0] is f[1]
    assert kept[0].offer_variants == [f[2]]
    row, = receipt["equivalent_additional_witnesses"]
    assert row["retained_variant"]["raw_sha256"] != row["additional_variant"]["raw_sha256"]
    assert row["meaning_sha256"] == digest(row["meaning"])
    assert receipt["retained_decisions_unchanged"] and not receipt["owner_approval"]


@pytest.mark.parametrize("fault", ["description", "faction", "quest_fact", "prior_removed", "unanchored", "undelivered", "snapshot_field", "coordinates"])
def test_refresh_cannot_hide_changed_or_unproven_meaning(tmp_path, fault):
    f = witnesses(tmp_path, description_changed=fault == "description", faction_changed=fault == "faction")
    active, quest, old, fresh, ids, audit, pending = f
    observed = quest.model_copy(update={"offer_variants": [old, fresh]})
    if fault == "quest_fact":
        observed.faction = "horde"
    elif fault == "prior_removed":
        observed.offer_variants = [fresh]
    elif fault == "unanchored":
        audit["actions"][0]["matching_routes"] = []
    elif fault == "undelivered":
        ids.remove(next(eid for eid in fresh.evidence_ids if active.library.record(eid)["document_id"] == fresh.provider_document_id))
    elif fault == "snapshot_field":
        fresh.snapshot["new_phase_semantics"] = "cannot be discarded"
    elif fault == "coordinates":
        fresh.external_coordinate_id = next(iter(active._coordinate_operations))
    with pytest.raises(ValueError):
        apply(f, changed=observed)


def test_coordinate_projection_compares_actual_mapper_and_start_meaning(tmp_path):
    active, args, offered, _ = retained_session(tmp_path, [])
    result = inspect(active, args, offered)
    _, variant, delivered = candidate(active, args, offered, result)
    before = offer_meaning(variant, library=active.library, sources=active, offered_evidence_ids=delivered)
    original = active.coordinate_observation
    mapper = original(variant.external_coordinate_id)
    changed = json.loads(mapper.mapper_json)
    changed["28"][0]["coords"][0][0] += 1
    active.coordinate_observation = lambda _identifier: replace(mapper, mapper_json=json.dumps(changed))
    after = offer_meaning(variant, library=active.library, sources=active, offered_evidence_ids=delivered)
    assert before != after


def test_equivalent_anchor_reissue_uses_exact_original_pointer_not_handle_text(tmp_path):
    active, quest, old, fresh, ids, audit, pending = witnesses(tmp_path)
    args = dict(fresh.anchor_arguments)
    aliases = set()
    for name in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id"):
        record = active.library.record(args[name])
        issued = active.library.read(record["document_id"], selection="field:" + record["field_id"],
            start=record["start"], max_chars=record["end"] - record["start"])["units"][0]
        args[name] = issued["evidence_id"]
        aliases.add(issued["evidence_id"])
    assert args != old.anchor_arguments
    offer = parse_wowhead_quest_offer(active.store.get_raw(fresh.raw_sha256), source_url=fresh.source_url,
        expected_sha256=fresh.raw_sha256, quest_id=fresh.quest_id, expected_quest_name=fresh.quest_name,
        observed_utc=fresh.observed_utc)
    rebound = make_offer_variant(active.library, args, offer, provider_document_id=fresh.provider_document_id,
        evidence_ids=set(fresh.evidence_ids) | aliases, snapshot=fresh.snapshot)
    ref = save_binding(tmp_path / "archive", "sources/results/map-offer.json",
        {"status": "completed", "result": {"binding": rebound.model_dump(mode="json")}}).model_copy(update={"root_id": "child"})
    audit["actions"][0]["provenance"]["journal"] = ref.model_dump(mode="json")
    kept, _ = apply((active, quest, old, rebound, ids | aliases, audit, pending))
    assert kept[0] is quest


def test_unknown_snapshot_semantics_are_retained_in_projection(tmp_path):
    active, _, _, fresh, ids, _, _ = witnesses(tmp_path)
    before = offer_meaning(fresh, library=active.library, sources=active, offered_evidence_ids=ids)
    fresh.snapshot["future_applicability"] = {"phase": "changed"}
    after = offer_meaning(fresh, library=active.library, sources=active, offered_evidence_ids=ids)
    assert before != after and after.snapshot_fields["future_applicability"] == {"phase": "changed"}
