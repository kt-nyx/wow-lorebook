"""Normal capture inputs select pages without receiving editorial answers."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote

import pytest
from pydantic import ValidationError

from pipeline.common.page_catalog import PageLink
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.inputs import load_capture_input
from pipeline.research.normalization import normalize_wikitext


def _capture(store: CaptureStore, number: int, title: str, text: str):
    raw_hash = store.put_raw(text.encode("utf-8"))
    identity = SourceIdentity(wiki_id="synthetic_wiki", page_id=number, revision_id=number + 100,
                              canonical_title=title, canonical_url="https://warcraft.wiki.gg/wiki/" + quote(title.replace(" ", "_")))
    capture = normalize_wikitext(text, identity=identity, raw_object_hash=raw_hash)
    store.put_capture(capture)
    return capture


def _input(tmp_path: Path):
    store = CaptureStore(tmp_path / "store")
    zone = _capture(store, 1, "Synthetic_Grove", "The Grove contains an old school.")
    instance = _capture(store, 2, "Synthetic_School", "The school lies within the Grove.")
    # This is unrelated synthetic material, deliberately outside the selection.
    extra = _capture(store, 3, "Unselected", "An unrelated synthetic source.")
    view = SourceView(capture_digests=(zone.digest, instance.digest))
    store.put_view(view)
    envelope = {
        "schema_version": "capture_research_input.v1", "store_path": "store", "source_view_ref": view.digest,
        "bindings": {
            zone.digest: {"project_page_id": "zone-grove", "entity_type": "zone", "source_role": "primary"},
            instance.digest: {"project_page_id": "instance-school", "entity_type": "instance", "source_role": "primary", "parent_zone_id": "zone-grove"},
        },
        "requested_pages": [
            {"entity_id": "zone-grove", "entity_type": "zone", "primary_capture_digest": zone.digest},
            {"entity_id": "instance-school", "entity_type": "instance", "parent_zone_id": "zone-grove", "primary_capture_digest": instance.digest},
        ],
    }
    path = tmp_path / "research-input.json"
    path.write_text(json.dumps(envelope), encoding="utf-8")
    return path, envelope, store, zone, instance, extra


def test_raw_capture_pair_supplies_exact_catalog_and_source_metadata(tmp_path):
    path, _, _, zone, instance, _ = _input(tmp_path)
    loaded = load_capture_input(path)
    assert loaded.catalog.page_types == {"zone-grove": "zone", "instance-school": "instance"}
    assert loaded.catalog.required_internal_links == (PageLink("zone-grove", "instance-school"),)
    metadata = loaded.library.metadata("instance-school")
    assert metadata["name"] == instance.identity.canonical_title
    assert metadata["wiki_url"] == instance.identity.canonical_url
    assert metadata["parent_zone_id"] == "zone-grove"
    assert metadata["instance_type"] is None  # A school name does not prove dungeon/raid.
    assert loaded.source_manifest()[0]["capture_digest"] == zone.digest
    assert loaded.provenance()["input_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert loaded.provenance() == load_capture_input(path).provenance()
    assert "entry_situation" not in loaded.source_manifest()[0]
    assert set(loaded.library.registry_targets("zone-grove")) == {"zone-grove", "instance-school"}
    assert set(loaded.library.registry_targets("instance-school")) == {"zone-grove", "instance-school"}
    assert {doc["page_id"] for doc in loaded.library.orientation("zone-grove")["documents"]} == {"zone-grove"}


def test_retained_store_reopens_exact_sources_without_admitting_unselected_capture(tmp_path):
    path, _, _, _, _, extra = _input(tmp_path)
    original = load_capture_input(path)
    retained = load_capture_input(path, destination_store=tmp_path / "run/sources/objects")
    assert retained.store.capture_digests() == tuple(sorted(retained.view.capture_digests))
    assert extra.digest not in retained.store.capture_digests()
    assert retained.provenance() == original.provenance()
    assert retained.store.get_view(retained.view.digest) == original.view
    for doc in original.library.documents:
        before = original.library.read(doc)
        after = retained.library.read(doc)
        assert before == after
        for unit in after["units"]:
            pointer = retained.library.pointer_for(unit["evidence_id"])
            assert retained.store.resolve(pointer, retained.view) == unit["text"]


@pytest.mark.parametrize("source_type,expected", [("Dungeon", "dungeon"), ("Raid", "raid"), ("{{Dungeon}}", None)])
def test_raw_infobox_type_is_observed_without_request_hints(tmp_path, source_type, expected):
    path, envelope, store, *_ = _input(tmp_path)
    capture = _capture(store, 4, "Typed_School", "{{Infobox instance\n| type=" + source_type + "\n}}\nThe school endures.")
    prior = envelope["requested_pages"][1]["primary_capture_digest"]
    envelope["bindings"][capture.digest] = envelope["bindings"].pop(prior)
    envelope["requested_pages"][1]["primary_capture_digest"] = capture.digest
    view = SourceView(capture_digests=(envelope["requested_pages"][0]["primary_capture_digest"], capture.digest))
    store.put_view(view)
    envelope["source_view_ref"] = view.digest
    path.write_text(json.dumps(envelope), encoding="utf-8")
    assert load_capture_input(path).library.metadata("instance-school")["instance_type"] == expected


@pytest.mark.parametrize("mutation,match", [
    (lambda e: e.update(schema_version="capture_research_input.v2"), "schema_version"),
    (lambda e: e.update(editorial_answer="Secret answer"), "editorial_answer"),
    (lambda e: e["requested_pages"].append(e["requested_pages"][0]), "unique"),
    (lambda e: e["requested_pages"][0].update(parent_zone_id="zone-other"), "cannot have a parent"),
])
def test_malformed_envelope_is_rejected_before_retention(tmp_path, mutation, match):
    path, envelope, *_ = _input(tmp_path)
    mutation(envelope)
    path.write_text(json.dumps(envelope), encoding="utf-8")
    destination = tmp_path / "retained"
    with pytest.raises(ValidationError, match=match):
        load_capture_input(path, destination_store=destination)
    assert not destination.exists()


@pytest.mark.parametrize("mutation,match", [
    (lambda e: e["requested_pages"][1].update(parent_zone_id="zone-other"), "binding conflicts"),
    (lambda e: e["requested_pages"][1].update(primary_capture_digest="0" * 64), "Primary source binding"),
    (lambda e: e["bindings"][next(iter(e["bindings"]))].update(source_role="related_lore"), "binding conflicts"),
    (lambda e: e["requested_pages"].pop(), "Primary source binding"),
])
def test_catalog_ownership_and_primary_source_cannot_silently_drift(tmp_path, mutation, match):
    path, envelope, *_ = _input(tmp_path)
    mutation(envelope)
    path.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        load_capture_input(path)


def test_raw_object_tampering_is_rejected_before_retention(tmp_path):
    path, _, store, zone, *_ = _input(tmp_path)
    raw_digest = zone.raw_object_refs[0]
    raw_path = store.root / "raw" / raw_digest[:2] / f"{raw_digest}.bin"
    raw_path.write_bytes(b"changed source bytes")
    destination = tmp_path / "retained"
    with pytest.raises(ValueError, match="raw object hash mismatch"):
        load_capture_input(path, destination_store=destination)
    assert not destination.exists()
