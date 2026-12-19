"""Missing catalog subtype can be proposed from read originals, never guessed."""

from copy import deepcopy

import pytest

from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.normalization import normalize_html, normalize_wikitext
from pipeline.research.registry import (
    EntityRegistry,
    RegistrationBatch,
    RegistryProposal,
    strip_catalog_metadata_enrichment,
)
from pipeline.research.tools import SourceSession, SourceSessionError


def _capture(store, number, name, text, *, html=False):
    raw = store.put_raw(text.encode())
    identity = SourceIdentity(
        wiki_id="synthetic",
        page_id=number,
        revision_id=100 + number,
        canonical_title=name,
        canonical_url="https://warcraft.wiki.gg/wiki/" + name.replace(" ", "_"),
    )
    cap = (normalize_html if html else normalize_wikitext)(
        text, identity=identity, raw_object_hash=raw
    )
    store.put_capture(cap)
    return cap


def _session(tmp_path, *, known_type=None, wording="The Hall is a dungeon in The Grove."):
    directory = tmp_path / "session"
    store = CaptureStore(directory / "objects")
    zone = _capture(store, 1, "The Grove", "The Grove is a woodland containing The Hall.")
    type_field = f"|type={known_type}\n" if known_type is not None else ""
    hall = _capture(
        store,
        2,
        "The Hall",
        "{{Infobox instance\n" + type_field + "}}\nThe Hall is a three-wing instance in The Grove.",
    )
    guide = _capture(
        store,
        3,
        "The Grove Dungeons",
        f'<p><span data-edition="Retail">{wording}</span></p>',
        html=True,
    )
    view = SourceView(capture_digests=(zone.digest, hall.digest, guide.digest))
    bindings = {
        zone.digest: CaptureBinding(
            project_page_id="zone-grove", entity_type="zone", source_role="primary"
        ),
        hall.digest: CaptureBinding(
            project_page_id="instance-hall",
            entity_type="instance",
            source_role="primary",
            parent_zone_id="zone-grove",
        ),
    }
    return SourceSession(directory, base_view=view, bindings=bindings)


def _read(source, title, *, subject="instance-hall"):
    doc = next(key for key, header in source.library.documents.items() if header["name"] == title)
    result = source.execute(
        "read_source",
        {"document_id": doc, "selection": None, "start": 0, "max_chars": 2000},
        operation_id=subject + "-read-" + title.replace(" ", "-"),
        role=subject + "-research",
        documents={doc},
        references=set(),
    )
    return doc, result["units"][0]["evidence_id"]


def _proposal(
    source, *, subtype="dungeon", subject="instance-hall", field_source="The Grove Dungeons"
):
    doc, identity = _read(source, "The Hall", subject=subject)
    _, field = _read(source, field_source, subject=subject)
    proposal = RegistryProposal(
        document_id=doc,
        kind="instance",
        identity_evidence_ids=[identity],
        type_evidence_ids=[identity],
        local_relation="The Hall is the requested instance in The Grove.",
        local_relation_evidence_ids=[identity],
        instance_type=subtype,
        metadata_fields=[{"field": "instance_type", "evidence_ids": [field]}],
    )
    return RegistrationBatch(subject_page_id=subject, proposals=[proposal]), {identity, field}


def _register(source, batch, evidence, *, operation="register", offered=None):
    return source.execute(
        "register_targets",
        batch.model_dump(mode="json"),
        operation_id=operation,
        role=batch.subject_page_id + "-research",
        documents={batch.proposals[0].document_id},
        references=evidence | {batch.subject_page_id},
        allow_registry=True,
        subject_id=batch.subject_page_id,
        offered_evidence_ids=evidence if offered is None else offered,
    )


def test_unknown_type_is_enriched_from_supporting_original_without_changing_catalog(tmp_path):
    source = _session(tmp_path)
    batch, evidence = _proposal(source)
    base = source.library.registry_targets("instance-hall")
    assert base["instance-hall"]["instance_type"] is None
    result = _register(source, batch, evidence)
    assert result["provisional_targets"] == [] and not result["conflicts"]
    target = source.registry.apply_catalog_enrichments("instance-hall", base)["instance-hall"]
    assert source.registry.targets_for("instance-hall") == {}  # No duplicate public page/entity.
    assert target["instance_type"] == target["metadata"]["instance_type"] == "dungeon"
    assert target["id"] == "instance-hall" and target["parent_zone_id"] == "zone-grove"
    assert target["name"] == "The Hall" and "provisional" not in target
    assert {
        k: v
        for k, v in target.items()
        if k
        not in {"instance_type", "metadata", "metadata_evidence_ids", "catalog_metadata_enrichment"}
    } == {
        k: v
        for k, v in base["instance-hall"].items()
        if k not in {"instance_type", "metadata", "metadata_evidence_ids"}
    }
    assert (
        source.library.metadata("instance-hall")["instance_type"] is None
    )  # Frozen input is untouched.
    marker = target["catalog_metadata_enrichment"]
    assert marker["evidence_ids"] == batch.proposals[0].metadata_fields[0].evidence_ids
    assert evidence <= set(target["metadata_evidence_ids"])
    proof = source.library.record(marker["evidence_ids"][0])
    pointer = source.library.pointer_for(proof["evidence_id"])
    assert pointer and source.store.resolve(pointer, source.view) == proof["text"]
    assert pointer.source_id == "mw:synthetic:3" and pointer.revision_id == "mw:103"
    assert (
        proof["context_spans"][0]["kind"] == "edition"
        and proof["context_spans"][0]["text"] == "Retail"
    )
    neutral = strip_catalog_metadata_enrichment(target)
    assert neutral["instance_type"] is neutral["metadata"]["instance_type"] is None
    assert neutral["id"] == target["id"] and neutral["parent_zone_id"] == "zone-grove"
    assert "catalog_metadata_enrichment" not in neutral


def test_instance_word_player_count_and_unoffered_evidence_cannot_fill_type(tmp_path):
    source = _session(tmp_path, wording="The Hall is a five-player instance.")
    batch, evidence = _proposal(source)
    result = _register(source, batch, evidence)
    assert "explicit dungeon/raid" in result["prose_fallbacks"][0]["reason"]
    assert (
        source.registry.apply_catalog_enrichments(
            "instance-hall", source.library.registry_targets("instance-hall")
        )["instance-hall"]["instance_type"]
        is None
    )
    assert (
        _register(source, batch, evidence, operation="unoffered", offered=set())["status"]
        == "invalid_request"
    )


@pytest.mark.parametrize("subtype", ["dungeon", "raid"])
def test_explicit_plural_supporting_list_can_propose_type_for_editor_review(tmp_path, subtype):
    source = _session(tmp_path, wording=f"The Hall is listed among the {subtype}s of The Grove.")
    batch, evidence = _proposal(source, subtype=subtype)
    assert _register(source, batch, evidence)["provisional_catalog_metadata"]


@pytest.mark.parametrize("proposed,conflict", [("dungeon", False), ("raid", True)])
def test_known_infobox_type_is_preserved_and_conflicting_proposal_rejected(
    tmp_path, proposed, conflict
):
    source = _session(
        tmp_path, known_type="dungeon", wording="The Hall is a dungeon; the nearby Tower is a raid."
    )
    batch, evidence = _proposal(source, subtype=proposed)
    result = _register(source, batch, evidence)
    assert bool(result["conflicts"]) is conflict
    assert source.library.metadata("instance-hall")["instance_type"] == "dungeon"
    assert source.registry.correction_entry_digests_for("instance-hall") == {}


def test_zone_child_enrichment_is_scoped_and_contradictory_other_scope_rejected(tmp_path):
    source = _session(tmp_path, wording="The Hall is a dungeon; the Tower is a raid.")
    batch, evidence = _proposal(source, subject="zone-grove")
    assert _register(source, batch, evidence)["provisional_catalog_metadata"]
    zone_targets = source.registry.apply_catalog_enrichments(
        "zone-grove", source.library.registry_targets("zone-grove")
    )
    assert zone_targets["instance-hall"]["instance_type"] == "dungeon"
    assert (
        source.registry.apply_catalog_enrichments(
            "instance-hall", source.library.registry_targets("instance-hall")
        )["instance-hall"]["instance_type"]
        is None
    )
    other, evidence = _proposal(source, subtype="raid")
    assert _register(source, other, evidence, operation="conflicting-other-scope")["conflicts"]


def test_append_unrelated_capture_changes_reader_handles_without_staling_overlay(tmp_path):
    source = _session(tmp_path)
    batch, evidence = _proposal(source)
    _register(source, batch, evidence)
    original = source.registry.correction_entry_digests_for("instance-hall")
    extra = _capture(source.store, 4, "Unrelated", "An unrelated article.")
    view = source.view.model_copy(
        update={"capture_digests": (*source.view.capture_digests, extra.digest)}
    )
    reader = CaptureLibrary(source.store, view, bindings=source.bindings)
    base = reader.registry_targets("instance-hall")
    assert set(base["instance-hall"]["metadata_evidence_ids"]).isdisjoint(evidence)
    enriched = source.registry.apply_catalog_enrichments("instance-hall", base)
    assert enriched["instance-hall"]["instance_type"] == "dungeon"
    assert source.registry.correction_entry_digests_for("instance-hall") == original
    changed = deepcopy(base)
    changed["instance-hall"]["metadata"]["parent_zone_id"] = "zone-other"
    with pytest.raises(ValueError, match="fixed identity"):
        source.registry.apply_catalog_enrichments("instance-hall", changed)


def test_overlay_registration_and_exact_authorized_withdrawal_replay_without_new_work(
    tmp_path, monkeypatch
):
    source = _session(tmp_path)
    batch, evidence = _proposal(source)
    result = _register(source, batch, evidence)
    digest = source.registry.correction_entry_digests_for("instance-hall")["instance-hall"]
    request = {
        "subject_page_id": "instance-hall",
        "finding_key": "wrong-type",
        "targets": [{"target_id": "instance-hall", "expected_entry_digest": digest}],
    }
    kwargs = {
        "operation_id": "withdraw",
        "role": "instance-hall-research",
        "documents": set(),
        "references": {"instance-hall", "wrong-type"},
        "subject_id": "instance-hall",
        "allow_registry": True,
        "authorized_registry_corrections": {"wrong-type": {"instance-hall"}},
    }
    withdrawn = source.execute("withdraw_registry_targets", request, **kwargs)
    assert withdrawn["withdrawn_targets"][0]["target_id"] == "instance-hall"
    assert source.registry.correction_entry_digests_for("instance-hall") == {}
    assert (
        source.registry.apply_catalog_enrichments(
            "instance-hall", source.library.registry_targets("instance-hall")
        )["instance-hall"]["instance_type"]
        is None
    )
    state = source.registry.export_state()
    assert state["retired_catalog_enrichments"][0]["entry_digest"] == digest
    replay = _session(tmp_path)
    batch2, evidence2 = _proposal(replay)
    monkeypatch.setattr(
        replay.registry,
        "admit",
        lambda *a, **k: pytest.fail("Cached registration must not re-admit"),
    )
    assert _register(replay, batch2, evidence2) == result
    assert replay.registry.correction_entry_digests_for("instance-hall")["instance-hall"] == digest
    monkeypatch.setattr(
        replay.registry,
        "withdraw",
        lambda *a, **k: pytest.fail("Cached withdrawal must not reapply"),
    )
    assert replay.execute("withdraw_registry_targets", request, **kwargs) == withdrawn
    assert replay.registry.export_state() == state
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        replay.execute(
            "withdraw_registry_targets",
            request,
            **{**kwargs, "authorized_registry_corrections": {}},
        )
    restored = EntityRegistry()
    restored.restore_state(state)
    assert restored.export_state() == state


def test_withdrawal_checks_stale_scope_and_all_targets_before_mutation(tmp_path):
    source = _session(tmp_path)
    batch, evidence = _proposal(source)
    _register(source, batch, evidence)
    original = source.registry.export_state()
    digest = source.registry.correction_entry_digests_for("instance-hall")["instance-hall"]
    request = {
        "subject_page_id": "instance-hall",
        "finding_key": "fix",
        "targets": [
            {"target_id": "instance-hall", "expected_entry_digest": digest},
            {"target_id": "zone-grove", "expected_entry_digest": "0" * 64},
        ],
    }
    with pytest.raises(ValueError, match="catalog targets"):
        source.registry.withdraw(
            request, authorized_corrections={"fix": {"instance-hall", "zone-grove"}}
        )
    assert source.registry.export_state() == original
    request["targets"] = [{"target_id": "instance-hall", "expected_entry_digest": "0" * 64}]
    with pytest.raises(ValueError, match="stale"):
        source.registry.withdraw(request, authorized_corrections={"fix": {"instance-hall"}})
    request["subject_page_id"] = "zone-grove"
    request["targets"][0]["expected_entry_digest"] = digest
    with pytest.raises(ValueError, match="this subject"):
        source.registry.withdraw(request, authorized_corrections={"fix": {"instance-hall"}})
    assert source.registry.export_state() == original
