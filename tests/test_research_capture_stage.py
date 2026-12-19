"""The normal saved-capture envelope reaches the existing preview and replay."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_inputs import _capture
from test_research_stage import _client, _Provider

from pipeline.common.io import read_json
from pipeline.contracts.models import InstancePage, SourcePointer, ZonePage
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.runtime import ResearchRuntimeError
from pipeline.research.stage import ResearchConfiguration, run_research_preview


def _typed_pair(path: Path):
    store = CaptureStore(path / "objects")
    zone = _capture(
        store,
        1,
        "The Grove",
        "The Grove is a green woodland. Keepers tend ancient trees. Their school stands within the Grove.",
    )
    school = _capture(
        store,
        2,
        "The School",
        "{{Infobox instance\n|type=Dungeon\n}}\nThe School is a dungeon in the Grove. Scholars remain confined within its old walls.",
    )
    view = SourceView(capture_digests=(zone.digest, school.digest))
    store.put_view(view)
    envelope = {
        "schema_version": "capture_research_input.v1",
        "store_path": "objects",
        "source_view_ref": view.digest,
        "bindings": {
            zone.digest: {
                "project_page_id": "zone-grove",
                "entity_type": "zone",
                "source_role": "primary",
            },
            school.digest: {
                "project_page_id": "instance-school",
                "entity_type": "instance",
                "source_role": "primary",
                "parent_zone_id": "zone-grove",
            },
        },
        "requested_pages": [
            {
                "entity_id": "zone-grove",
                "entity_type": "zone",
                "primary_capture_digest": zone.digest,
            },
            {
                "entity_id": "instance-school",
                "entity_type": "instance",
                "parent_zone_id": "zone-grove",
                "primary_capture_digest": school.digest,
            },
        ],
    }
    (path / "capture-input.json").write_text(json.dumps(envelope), encoding="utf-8")
    return store, view


def test_typed_pair_projects_replays_and_preserves_original_raw_pointers(tmp_path):
    source = tmp_path / "source"
    store, view = _typed_pair(source)
    provider = _Provider(read_tool=True)
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"
    result = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert result["complete"], result
    ZonePage.model_validate(read_json(directory / "bundle/zones/zone-grove.json"))
    instance = InstancePage.model_validate(
        read_json(directory / "bundle/instances/instance-school.json")
    )
    assert instance.instance_type == "dungeon"
    assert read_json(directory / "bundle/nav/index.json") == [
        {"zone_id": "zone-grove", "instance_id": "instance-school"}
    ]
    assert (directory / "inputs/capture-input.json").read_bytes() == (
        source / "capture-input.json"
    ).read_bytes()
    retained = CaptureStore(directory / "sources/objects")
    assert retained.get_view(view.digest) == view
    checked = 0
    for page_id in ("zone-grove", "instance-school"):
        evidence = read_json(directory / "editorial" / page_id / "source-view.json")[
            "actually_offered_evidence"
        ]
        for row in evidence:
            if row["pointer"] is None:
                continue
            pointer = SourcePointer.model_validate(row["pointer"])
            assert store.resolve(pointer, view) == retained.resolve(pointer, view) == row["text"]
            capture_digest = pointer.locator.split("/", 1)[0].removeprefix("capture:")
            capture = store.get_capture(capture_digest)
            assert any(
                row["text"] in store.get_raw(raw).decode("utf-8") for raw in capture.raw_object_refs
            )
            checked += 1
    assert checked > 0
    calls, tokens = len(provider.requests), ledger.summary()["reported_or_reserved_tokens"]
    resumed = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        resume=True,
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert resumed["complete"], resumed
    assert len(provider.requests) == calls
    assert ledger.summary()["reported_or_reserved_tokens"] == tokens
    envelope = source / "capture-input.json"
    envelope.write_bytes(envelope.read_bytes() + b"\n")
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run_research_preview(
            source,
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            resume=True,
            config=ResearchConfiguration(author_variant="separate"),
        )
    assert len(provider.requests) == calls
