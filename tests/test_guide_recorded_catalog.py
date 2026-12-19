"""Pure captured-source replay; native/receipt authentication is the caller's job.

The saved subset is an explicit birth-time classification fixture. Today's real
CaptureLibrary/URI interpreter finds the previously excluded parenthesized wiki
title. No current witness, source or compilation validator is replaced.
"""
from __future__ import annotations

from copy import deepcopy

import pytest
from test_guide_authoring import sources

from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    CurrentLoreCatalogEligibility,
    HistoricalLoreTargetExclusion,
    qualify_current_lore_catalog,
    requalify_recorded_lore_catalog,
)
from pipeline.research.runtime import digest


def captured_catalog(tmp_path):
    library, units = sources(tmp_path)
    records = {unit["evidence_id"]: library.record(unit["evidence_id"]) for unit in units}
    for row in records.values():
        row["pointer"] = row["pointer"].model_dump(mode="json")
    targets = [
        ApprovedLoreTarget(id="retained", wiki_url="https://warcraft.wiki.gg/wiki/River_wardens",
            evidence_ids=[units[0]["evidence_id"]], labels=["river wardens"]),
        ApprovedLoreTarget(id="new-positive", wiki_url="https://warcraft.wiki.gg/wiki/Watcher_(east)",
            evidence_ids=[units[1]["evidence_id"]], labels=["Watcher"]),
        ApprovedLoreTarget(id="retained-west", wiki_url="https://warcraft.wiki.gg/wiki/Watcher_%28west%29",
            evidence_ids=[units[2]["evidence_id"]], labels=["Watcher"]),
        ApprovedLoreTarget(id="still-unsupported", wiki_url="https://warcraft.wiki.gg/wiki/About",
            evidence_ids=[units[0]["evidence_id"]], labels=["About"]),
    ]
    saved = CurrentLoreCatalogEligibility(
        offered_catalog_sha256=digest([row.model_dump(mode="json") for row in targets]),
        eligible_catalog_sha256=digest([targets[i].model_dump(mode="json") for i in (0, 2)]),
        eligible_targets=[targets[i].model_copy(deep=True) for i in (0, 2)],
        excluded_targets=[HistoricalLoreTargetExclusion(target_id=targets[i].id,
            reason="missing_current_literal_label_witness") for i in (1, 3)],
        required_target_ids=["retained"],
    )
    return library, records, targets, saved


def replay(library, records, targets, saved, *, required=("retained",)):
    return requalify_recorded_lore_catalog(targets, recorded=saved, library=library,
        offered_evidence_ids=set(records), source_records=records, required_target_ids=required)


def test_new_positive_unused_target_does_not_expand_authenticated_birth_selection(tmp_path):
    library, records, targets, saved = captured_catalog(tmp_path)
    fresh = qualify_current_lore_catalog(targets, library=library, offered_evidence_ids=set(records),
        source_records=records, required_target_ids={"retained"})
    assert [target.id for target in fresh.eligible_targets] == ["retained", "new-positive", "retained-west"]
    before = deepcopy((records, targets, saved))
    result = replay(library, records, targets, saved)
    assert result.model_dump(mode="json") == saved.model_dump(mode="json")
    assert [target.id for target in result.eligible_targets] == ["retained", "retained-west"]
    assert result.excluded_targets[0].reason == "missing_current_literal_label_witness"
    assert (records, targets, saved) == before
    # The historical reason stays an immutable birth diagnostic, while fresh
    # current qualification explicitly considers this exact target positive.
    assert targets[1] in fresh.eligible_targets


@pytest.mark.parametrize("fault", [
    "missing", "foreign", "duplicate-selected", "duplicate-excluded", "overlap",
    "selected-order", "excluded-order", "target-row", "offered-hash", "eligible-hash", "required-ids",
])
def test_saved_inventory_cannot_change_membership_rows_order_hashes_or_required_ids(tmp_path, fault):
    library, records, targets, saved = captured_catalog(tmp_path)
    if fault == "missing":
        saved.excluded_targets.pop()
    elif fault == "foreign":
        saved.eligible_targets.append(targets[0].model_copy(update={"id": "foreign"}))
    elif fault == "duplicate-selected":
        saved.eligible_targets.append(saved.eligible_targets[0].model_copy(deep=True))
    elif fault == "duplicate-excluded":
        saved.excluded_targets.append(saved.excluded_targets[0].model_copy(deep=True))
    elif fault == "overlap":
        saved.excluded_targets.append(HistoricalLoreTargetExclusion(target_id="retained",
            reason="missing_current_literal_label_witness"))
    elif fault == "selected-order":
        saved.eligible_targets.reverse()
    elif fault == "excluded-order":
        saved.excluded_targets.reverse()
    elif fault == "target-row":
        saved.eligible_targets[0].labels = ["woodland guardians"]
    elif fault == "offered-hash":
        saved.offered_catalog_sha256 = "a" * 64
    elif fault == "eligible-hash":
        saved.eligible_catalog_sha256 = "a" * 64
    else:
        saved.required_target_ids = ["retained-west"]
    if fault != "eligible-hash":
        saved.eligible_catalog_sha256 = digest([target.model_dump(mode="json") for target in saved.eligible_targets])
    with pytest.raises(ValueError):
        replay(library, records, targets, saved)


def test_new_required_target_cannot_hide_in_historical_exclusion(tmp_path):
    library, records, targets, saved = captured_catalog(tmp_path)
    saved.required_target_ids = ["new-positive", "retained"]
    with pytest.raises(ValueError, match="required coverage"):
        replay(library, records, targets, saved, required=saved.required_target_ids)


def test_saved_selected_target_without_current_positive_witness_still_rejects(tmp_path):
    library, records, targets, saved = captured_catalog(tmp_path)
    # Matching saved/offered rows and recomputed hashes do not grant proof.
    targets[2].labels = ["Not present in the original"]
    saved.eligible_targets[1] = targets[2].model_copy(deep=True)
    saved.offered_catalog_sha256 = digest([row.model_dump(mode="json") for row in targets])
    saved.eligible_catalog_sha256 = digest([row.model_dump(mode="json") for row in saved.eligible_targets])
    with pytest.raises(ValueError, match="current positive witnesses"):
        replay(library, records, targets, saved)


@pytest.mark.parametrize("fault", ["record", "pointer", "alias", "excluded-target-evidence"])
def test_unused_sources_and_target_proof_are_validated_before_saved_selection(tmp_path, fault):
    library, records, targets, saved = captured_catalog(tmp_path)
    if fault == "record":
        next(reversed(records.values()))["text"] += " changed"
    elif fault == "pointer":
        next(reversed(records.values()))["pointer"]["excerpt_hash"] = "sha256:" + "0" * 64
    elif fault == "alias":
        key = next(reversed(records))
        records["foreign-alias"] = records.pop(key)
        records["foreign-alias"]["evidence_id"] = "foreign-alias"
    else:
        targets[-1].evidence_ids = ["never-delivered"]
        saved.offered_catalog_sha256 = digest([row.model_dump(mode="json") for row in targets])
    # Also break the saved partition: the complete current source proof must
    # fail first rather than returning a catalogue/selection validation error.
    saved.excluded_targets.clear()
    with pytest.raises(ValueError) as failure:
        replay(library, records, targets, saved)
    assert "Recorded catalog" not in str(failure.value)
