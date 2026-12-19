"""The old input companion must reproduce the full original-backed preparation."""
from dataclasses import asdict
from hashlib import sha256
from types import SimpleNamespace

import pytest

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionInputRole,
)
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.guide_entries import GuideEntries, resolve_child_metadata
from pipeline.research.guide_owner_inputs import _original_child_normalized_entries, owner_state
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import canonical_bytes, digest


@pytest.mark.parametrize("fault", [None, "bound_child", "manifested_child", "unbound_child"])
def test_old_child_companion_replays_exact_bound_original_classification(tmp_path, fault):
    store = CaptureStore(tmp_path / "objects")
    text = "{{Infobox instance|name=The Library|type=Dungeon}}"
    capture = normalize_wikitext(text, identity=SourceIdentity(wiki_id="warcraft-en", page_id=80, revision_id=81,
        canonical_title="The Library", canonical_url="https://warcraft.wiki.gg/wiki/The_Library"),
        raw_object_hash=store.put_raw(text.encode()))
    store.put_capture(capture)
    library = CaptureLibrary(store, SourceView(capture_digests=(capture.digest,)))
    doc = next(iter(library.documents))
    library.read(doc)
    for field in capture.fields:
        library.read(doc, selection="field:" + field.id)
    ids = frozenset(library._records)
    entries = GuideEntries(None, None, (), {}, (), ids, frozenset([doc]),
        select_guide_sources(library, offered_evidence_ids=ids, required_evidence_ids=ids, max_records=256), (), ())
    before = owner_state(entries)
    child = PageMetadata("instance-library", "instance", "The Library", capture.identity.canonical_url,
        parent_zone_id="zone-citadel", instance_type="dungeon")
    parent_path = tmp_path / "parent"
    path = "editorial/zone-citadel/guide-child-metadata.json"
    (parent_path / path).parent.mkdir(parents=True)
    raw = canonical_bytes({"child_guides": [asdict(child)], "gaps": [], "evidence_ids": []})
    (parent_path / path).write_bytes(raw)
    frozen = {"run_id": "research-codex-original-child-parent"}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen),
        "artifacts": {path: sha256(raw).hexdigest()}}
    (parent_path / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    parent = _Root("old-parent", parent_path)
    children = [asdict(child)]
    if fault == "bound_child":
        children[0]["instance_type"] = "raid"
    seed_path = tmp_path / "historical-seed"
    seed_path.mkdir()
    raw = canonical_bytes({"child_metadata": children})
    (seed_path / "semantic-input-roles.json").write_bytes(raw)
    reference = GuideArtifactBinding(root_id="old-seed", path="semantic-input-roles.json", json_member="child_metadata",
        raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=digest(children))
    request = SimpleNamespace(parent_manifest=parent.manifest_binding, page_id="zone-citadel",
        inputs=() if fault == "unbound_child" else (GuideCorrectionInputRole(role="child_metadata", artifacts=(reference,)),))
    if fault == "manifested_child":
        (parent_path / path).write_bytes(canonical_bytes({"child_guides": []}))
    if fault:
        with pytest.raises(ValueError):
            _original_child_normalized_entries(entries, request=request,
                historical={"old-parent": parent_path, "old-seed": seed_path}, library=library)
    else:
        actual = _original_child_normalized_entries(entries, request=request,
            historical={"old-parent": parent_path, "old-seed": seed_path}, library=library)
        expected = resolve_child_metadata([child], entries=entries, library=library)
        assert owner_state(actual) == owner_state(expected.entries)
        assert actual.source_packet["child_type_evidence_ids"]
        assert actual.source_packet["source_selection"]["source_max_records"] == 1024
        assert owner_state(entries) == before and actual.offered_evidence_ids == entries.offered_evidence_ids
