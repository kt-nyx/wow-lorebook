"""Known parser transitions require both raw originals to mean exactly the same thing."""

import pytest
from test_guide_map_witnesses import apply, witnesses

from pipeline.research.guide_coordinates import OFFER_POLICY
from pipeline.research.guide_map_witnesses import offer_meaning
from pipeline.research.guide_quest_offer_capture import (
    LEGACY_PAGE_ENVIRONMENT,
    parse_wowhead_quest_offer,
)
from pipeline.research.guide_quest_offers import make_offer_variant


def transition_case(tmp_path, *, flaw=None):
    active, quest, old, fresh, ids, audit, pending = witnesses(tmp_path,
        description_changed=flaw == "description", faction_changed=flaw == "faction")
    raw = active.store.get_raw(old.raw_sha256)
    if flaw == "legacy-primary-environment":
        # Legacy parsing accepts the separate Live/Retail string; the stronger
        # current parser must reject this page's own contradictory context.
        head, match, tail = raw.rpartition(b'"dataEnv":"Live"')
        assert match
        raw = head + b'"dataEnv":"PTR"' + tail
        raw += b'<script>var legacyOnly={"dataEnv":"Live","dataTree":"Retail"};</script>'
    sha = active.store.put_raw(raw)
    parsed = parse_wowhead_quest_offer(raw, source_url=old.source_url, expected_sha256=sha,
        quest_id=old.quest_id, expected_quest_name=old.quest_name, observed_utc=old.observed_utc,
        page_environment_policy=LEGACY_PAGE_ENVIRONMENT)
    active.store.put_capture(parsed.capture)
    view = active.view.model_copy(update={"capture_digests": (*active.view.capture_digests, parsed.capture.digest)})
    active.store.put_view(view)
    active._extend(view)
    document = "doc-" + parsed.capture.digest[:12]
    legacy_ids = set()
    for field in parsed.capture.fields:
        if field.text:
            legacy_ids.update(row["evidence_id"] for row in active.library.read(document,
                selection="field:" + field.id, max_chars=6000)["units"])
    snapshot = {key: value for key, value in old.snapshot.items()
                if key not in {"page_environment_policy", "page_environment_version"}}
    snapshot.update(provider_policy=OFFER_POLICY, capture_digest=parsed.capture.digest, raw_sha256=sha,
                    raw_path="raw/" + sha + ".bin")
    evidence = {old.anchor_arguments[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
    evidence |= legacy_ids | {eid for eid in ids if active.library.record(eid).get("field_name", "").casefold() in {"side", "faction"}}
    legacy = make_offer_variant(active.library, old.anchor_arguments, parsed, provider_document_id=document,
        evidence_ids=evidence, snapshot=snapshot)
    ids |= legacy_ids
    quest = quest.model_copy(update={"offer_variants": [legacy]})
    pending = {key: (group, entry.model_copy(update={"offer_variant_id": legacy.id})) for key, (group, entry) in pending.items()}
    return active, quest, legacy, fresh, ids, audit, pending


def test_known_transition_rederives_both_raws_without_relabeling_archives(tmp_path):
    f = transition_case(tmp_path)
    active, quest, old, fresh, ids, _, _ = f
    before = old.model_dump(mode="json")
    assert offer_meaning(old, library=active.library, sources=active, offered_evidence_ids=ids) != offer_meaning(
        fresh, library=active.library, sources=active, offered_evidence_ids=ids)
    kept, receipt = apply(f)
    assert kept == (quest,) and kept[0].offer_variants == [old]
    assert old.model_dump(mode="json") == before
    assert receipt["schema_version"] == "map_offer_witness_reconciliation.v2"
    row, = receipt["equivalent_additional_witnesses"]
    proof = row["parser_transition"]
    assert proof["policy"] == "known_quest_offer_parser_transition.v1"
    assert proof["archived_captures_unchanged"]
    assert proof["retained_raw_sha256"] == old.raw_sha256
    assert proof["additional_raw_sha256"] == fresh.raw_sha256
    assert len(proof["derived_current_capture_sha256"]) == 2


@pytest.mark.parametrize("flaw", ["description", "faction", "legacy-primary-environment", "unknown-provider",
                                   "page-version", "snapshot-fact", "undelivered", "reverse"])
def test_transition_cannot_ignore_changed_facts_environment_or_unproven_policy(tmp_path, flaw):
    f = transition_case(tmp_path, flaw=flaw)
    active, quest, old, fresh, ids, audit, pending = f
    if flaw == "unknown-provider":
        old.snapshot["provider_policy"] = "unknown-policy"
    elif flaw == "page-version":
        fresh.snapshot["page_environment_version"] = "future-version"
    elif flaw == "snapshot-fact":
        old.snapshot["new_phase_semantics"] = "A real unrecognized qualification cannot be thrown away"
    elif flaw == "undelivered":
        ids.remove(next(eid for eid in old.evidence_ids if active.library.record(eid)["document_id"] == old.provider_document_id))
    elif flaw == "reverse":
        quest = quest.model_copy(update={"offer_variants": [fresh]})
        pending = {key: (group, entry.model_copy(update={"offer_variant_id": fresh.id})) for key, (group, entry) in pending.items()}
        f = active, quest, fresh, old, ids, audit, pending
    with pytest.raises(ValueError):
        apply(f)


def test_default_equal_policy_keeps_legacy_receipt_encoding(tmp_path):
    f = witnesses(tmp_path)
    _, receipt = apply(f)
    assert receipt["schema_version"] == "map_offer_witness_reconciliation.v1"
    assert all("parser_transition" not in row for row in receipt["equivalent_additional_witnesses"])
