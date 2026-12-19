"""Saved AAG packages keep native research proof and source handles on import."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_guide_aag_composition import descriptive_composition

from pipeline.research.capture_library import CaptureBinding
from pipeline.research.guide_aag_inputs import load_aag_package_transport, source_snapshot
from pipeline.research.registry import EntityRegistry
from pipeline.research.runtime import canonical_bytes
from pipeline.research.tools import SourceSession


def test_checked_transport_restores_acquired_reader_and_authenticates_actual_origin(tmp_path, monkeypatch):
    f, brief, caption, _, _ = descriptive_composition(tmp_path, monkeypatch)
    run = f.run
    run.sources = SimpleNamespace(directory=run.directory / "sources", store=run.library.store,
        view=run.library.source_view, bindings={key: CaptureBinding.model_validate(row)
            for key, row in run.library.manifest()["bindings"].items()}, registry=EntityRegistry(),
        candidates={}, _discovered_documents={}, _discovered_wiki_candidates={},
        _captured_candidate_handles=set(), _json_record=SourceSession._json_record)
    snapshot = source_snapshot(run)
    snapshot_path = "editorial/zone-valley/test-aag-source-snapshot.json"
    run.save(snapshot_path, snapshot)
    seed = SimpleNamespace(path=run.directory / "seed.json", value={"content": {}},
        basis=f.base.f.basis, seed_sha256=caption.package.seed_sha256)
    monkeypatch.setattr("pipeline.research.guide_aag_inputs.load_aag_seed", lambda path: seed)
    value = {"schema_version": "aag_checked_package_transport.v1", "producer_root": str(run.directory),
        "research_producer_root": str(run.directory), "source_snapshot_path": snapshot_path,
        "seed_path": str(seed.path), "store_path": str(run.library.store.root),
        "package": caption.package.model_dump(mode="json"), "brief": brief.model_dump(mode="json")}
    path = "editorial/zone-valley/test-aag-checked-package.json"
    run.save(path, value)
    loaded, package, imported_brief = load_aag_package_transport(run.directory / path)
    assert package == caption.package and imported_brief == brief
    assert loaded.root.identity_path == run.directory.resolve()
    assert loaded.library.view_digest == run.library.view_digest
    assert loaded.library._aag_package_snapshot == snapshot
    assert set(loaded.library._records) == set(run.library._records)

    no_brief = {**value, "brief": None}
    missing_path = "editorial/zone-valley/test-aag-no-brief-package.json"
    run.save(missing_path, no_brief)
    with pytest.raises(ValueError, match="no checked writer brief"):
        load_aag_package_transport(run.directory / missing_path)
    _, checked_without_brief, missing_brief = load_aag_package_transport(run.directory / missing_path,
        allow_source_gap=True)
    assert checked_without_brief == caption.package and missing_brief is None

    # A self-consistent transport digest never substitutes for actual native
    # source/check producer proof. The native proposal still has its old bytes.
    changed = json.loads(canonical_bytes(value))
    changed["package"]["accepted_notes"][0]["text"] = "Unsupported replacement description."
    run.save("editorial/zone-valley/test-aag-tampered-package.json", changed)
    with pytest.raises(ValueError):
        load_aag_package_transport(run.directory / "editorial/zone-valley/test-aag-tampered-package.json")
