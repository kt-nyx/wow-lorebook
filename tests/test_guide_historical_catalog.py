"""DRAFT ONLY: run after coordinator applies/reviews the mirrored helper.

These pure tests do not authenticate native history. Callers must supply an
already authenticated prefix/audit; real native/cold integration is a later gate.
No draft test has been executed while active production is frozen.
"""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_guide_authoring import sources

from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    _lore_label_witnesses,
    qualify_current_lore_catalog,
    validate_historical_writer_originals,
    validate_historical_writer_packet_encoding,
    writer_packet_projection,
)
from pipeline.research.runtime import digest
from pipeline.research.wire import compact_source_records


def old_encoding(tmp_path):
    library, units = sources(tmp_path)
    ids = [unit["evidence_id"] for unit in units[:2]]
    records = {key: library.record(key) for key in ids}
    for row in records.values():
        row["pointer"] = row["pointer"].model_dump(mode="json")
    valid = ApprovedLoreTarget(
        id="retained",
        wiki_url="https://warcraft.wiki.gg/wiki/River_wardens",
        evidence_ids=[ids[0]],
        labels=["river wardens"],
    )
    invalid = ApprovedLoreTarget(
        id="old-unused",
        wiki_url="https://warcraft.wiki.gg/wiki/About",
        evidence_ids=[ids[0]],
        labels=["About"],
    )
    targets = [valid, invalid]
    host = {
        "source_records": compact_source_records(list(records.values())),
        "approved_lore_targets": [target.model_dump(mode="json") for target in targets],
        "source_selection": {
            "mandatory_evidence_ids": [ids[0]],
            "selected_evidence_ids": ids,
            "omitted_evidence_ids": ["reread-handle"],
            "policy": "fixture",
        },
        "owner_input_handoff": {
            "schema_version": "guide_owner_handoff.v1",
            "fixture": "unmodified metadata",
        },
        "protected_context": {"selection": "unchanged", "plan": "unchanged"},
    }
    audit = {
        "schema_version": "guide_writer_packet_audit.v1",
        "removed_metadata": {
            "approved_lore_targets": deepcopy(host["approved_lore_targets"]),
            "source_selection": {
                key: deepcopy(host["source_selection"][key])
                for key in (
                    "mandatory_evidence_ids",
                    "selected_evidence_ids",
                    "omitted_evidence_ids",
                )
            },
            "owner_input_handoff": deepcopy(host["owner_input_handoff"]),
        },
        "label_witnesses": {
            "retained": {"river wardens": [ids[0]]},
            "old-unused": {"about": [ids[0]]},
        },
    }
    # Explicit old recorded encoding. Its old positive audit entry is provenance,
    # not a claim that the current reader supports the old unused destination.
    wire = deepcopy(host)
    wire.pop("owner_input_handoff")
    wire["source_selection"] = {
        "mandatory_evidence_count": 1,
        "selected_evidence_count": 2,
        "omitted_evidence_count": 1,
        "policy": "fixture",
    }
    wire["approved_lore_targets"] = {
        "columns": ["id", "wiki_url", "evidence_ids", "labels"],
        "rows": [[target.id, target.wiki_url, [ids[0]], list(target.labels)] for target in targets],
    }
    path = "editorial/fixture/guide-draft-3-metadata-audit.json"
    wire["writer_metadata_audit"] = {
        "artifact_path": path,
        "artifact_digest": digest(audit),
        "note": "The exact full link catalog and source-selection ID lists remain in the host audit and full host packet. "
        "The table retains every target, destination and label with positive original name proofs; "
        "supplied originals and factual authority are unchanged. "
        "The complete owner source-authority receipt is retained in that audit, not model factual permission.",
    }
    return library, records, targets, host, wire, audit, path


def test_exact_old_encoding_does_not_reproject_current_link_judgments(tmp_path, monkeypatch):
    library, records, targets, host, wire, audit, path = old_encoding(tmp_path)
    with pytest.raises(ValueError, match="positive original witness"):
        writer_packet_projection(host, library=library, audit_path=path)
    monkeypatch.setattr(
        "pipeline.research.guide_authoring._lore_label_witnesses",
        lambda *args, **kwargs: pytest.fail(
            "Historical encoding called current label reprojection"
        ),
    )
    snapshot = deepcopy((host, wire, audit))
    validate_historical_writer_packet_encoding(host, wire, audit, audit_path=path)
    validate_historical_writer_originals(
        host, authenticated_prefix_originals=records, library=library
    )
    assert (host, wire, audit) == snapshot


@pytest.mark.parametrize(
    "mutation",
    [
        "schema",
        "full-target",
        "compact-uri",
        "compact-proof",
        "audit-proof",
        "audit-extra",
        "selection-count",
        "boolean-count",
        "handoff",
        "audit-path",
        "context",
        "wire-original",
    ],
)
def test_exact_historical_encoding_rejects_tampering(tmp_path, mutation):
    _, records, _, host, wire, audit, path = old_encoding(tmp_path)
    if mutation == "schema":
        audit["schema_version"] = "unknown"
    elif mutation == "full-target":
        audit["removed_metadata"]["approved_lore_targets"][1]["wiki_url"] += "_different"
    elif mutation == "compact-uri":
        wire["approved_lore_targets"]["rows"][1][1] += "_different"
    elif mutation == "compact-proof":
        wire["approved_lore_targets"]["rows"][1][2] = list(records)[1:]
    elif mutation == "audit-proof":
        audit["label_witnesses"]["old-unused"]["about"] = list(records)[1:]
    elif mutation == "audit-extra":
        audit["unknown"] = "not a supported encoding"
    elif mutation == "selection-count":
        wire["source_selection"]["selected_evidence_count"] = 1
    elif mutation == "boolean-count":
        wire["source_selection"]["mandatory_evidence_count"] = True
    elif mutation == "handoff":
        audit["removed_metadata"]["owner_input_handoff"]["fixture"] = "changed"
    elif mutation == "audit-path":
        wire["writer_metadata_audit"]["artifact_path"] = "different.json"
    elif mutation == "context":
        wire["protected_context"]["selection"] = "changed"
    elif mutation == "wire-original":
        wire["source_records"]["documents"][0]["url"] += "_changed"
    wire["writer_metadata_audit"]["artifact_digest"] = digest(audit)
    with pytest.raises(ValueError):
        validate_historical_writer_packet_encoding(host, wire, audit, audit_path=path)


@pytest.mark.parametrize("mutation", ["missing", "text", "pointer", "extra-corrupt"])
def test_actual_prefix_literals_cannot_be_missing_changed_or_ignored(tmp_path, mutation):
    library, records, _, host, _, _, _ = old_encoding(tmp_path)
    prefix = deepcopy(records)
    first = next(iter(prefix))
    if mutation == "missing":
        prefix.pop(first)
    elif mutation == "text":
        prefix[first]["text"] += " altered"
    elif mutation == "pointer":
        prefix[first]["pointer"]["excerpt_hash"] = "sha256:" + "0" * 64
    else:
        extra = deepcopy(next(iter(records.values())))
        extra["evidence_id"] = "not-issued"
        prefix["not-issued"] = extra
    with pytest.raises(ValueError):
        validate_historical_writer_originals(
            host, authenticated_prefix_originals=prefix, library=library
        )


def test_prefix_optional_pointer_policy_preserves_literal_bytes(tmp_path):
    library, records, _, host, _, _, _ = old_encoding(tmp_path)
    prefix = deepcopy(records)
    for row in prefix.values():
        row.pop("pointer")
    before = deepcopy((host, prefix))
    validate_historical_writer_originals(
        host, authenticated_prefix_originals=prefix, library=library
    )
    assert (host, prefix) == before


def test_unused_literal_label_failure_is_explicit_but_strict_current_offer_still_rejects(tmp_path):
    library, records, targets, _, _, _, _ = old_encoding(tmp_path)
    result = qualify_current_lore_catalog(
        targets,
        library=library,
        source_records=records,
        offered_evidence_ids=set(records),
        required_target_ids={"retained"},
    )
    assert result.eligible_targets == targets[:1]
    assert [(row.target_id, row.reason) for row in result.excluded_targets] == [
        ("old-unused", "missing_current_literal_label_witness")
    ]
    with pytest.raises(ValueError, match="positive original witness"):
        _lore_label_witnesses(targets, library=library, offered_evidence_ids=set(records))


@pytest.mark.parametrize("required", [{"old-unused"}, {"missing-target"}])
def test_required_effective_public_or_fixed_target_must_be_currently_eligible(tmp_path, required):
    library, records, targets, _, _, _, _ = old_encoding(tmp_path)
    with pytest.raises(ValueError, match="required|Required"):
        qualify_current_lore_catalog(
            targets,
            library=library,
            source_records=records,
            offered_evidence_ids=set(records),
            required_target_ids=required,
        )


@pytest.mark.parametrize(
    "failure", ["closure-trim", "record-text", "unknown-alias", "target-undelivered"]
)
def test_source_integrity_failures_are_fatal_before_unused_exclusion(tmp_path, failure):
    library, records, targets, _, _, _, _ = old_encoding(tmp_path)
    offered = set(records)
    if failure == "closure-trim":
        records.pop(next(iter(records)))
    elif failure == "record-text":
        next(iter(records.values()))["text"] += " changed"
    elif failure == "unknown-alias":
        row = records.pop(next(iter(records)))
        offered.remove(row["evidence_id"])
        row["evidence_id"] = "unknown-alias"
        records[row["evidence_id"]] = row
        offered.add(row["evidence_id"])
    else:
        targets[1].evidence_ids = ["not-delivered"]
    with pytest.raises(ValueError):
        qualify_current_lore_catalog(
            targets,
            library=library,
            source_records=records,
            offered_evidence_ids=offered,
            required_target_ids={"retained"},
        )


@pytest.mark.parametrize(
    "field,canonical_value,substitution",
    [
        pytest.param("start", 0, False, id="false-is-not-zero-start"),
        pytest.param("block_index", 1, True, id="true-is-not-one-block"),
        pytest.param("start", 0, 0.0, id="float-is-not-integer-start"),
    ],
)
@pytest.mark.parametrize("route", ["historical-prefix", "current-eligibility"])
def test_equal_python_scope_values_still_require_exact_source_json(
    tmp_path, field, canonical_value, substitution, route
):
    library, records, targets, host, _, _, _ = old_encoding(tmp_path)
    matching = [
        key
        for key, row in records.items()
        if type(row.get(field)) is int and row[field] == canonical_value
    ]
    assert matching, "The retained raw-source fixture must contain this canonical scope value"
    records[matching[0]][field] = substitution
    if route == "historical-prefix":
        # Both supplied sides agree; only exact comparison to the independent
        # source reader can detect the changed JSON scope encoding.
        host["source_records"] = compact_source_records(list(records.values()))
        with pytest.raises(ValueError, match="exact source field encoding"):
            validate_historical_writer_originals(
                host, authenticated_prefix_originals=deepcopy(records), library=library
            )
    else:
        with pytest.raises(ValueError, match="exact source field encoding"):
            qualify_current_lore_catalog(
                targets,
                library=library,
                source_records=records,
                offered_evidence_ids=set(records),
                required_target_ids={"retained"},
            )
