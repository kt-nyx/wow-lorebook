from __future__ import annotations

from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest

from pipeline.addon.package_runtime import package_runtime
from pipeline.common.io import read_json, write_json
from pipeline.common.run_context import RunContext
from pipeline.generate.outline_inputs import OutlineInputs, collect_inputs
from pipeline.generate.outline_stage import _preserve_reviewable_links, bundle_outline_preview
from pipeline.generate.saved_evidence import SavedEvidence

_WIKI = "https://warcraft.wiki.gg/wiki/"
_ZONE = "zone-eversong-woods"
_INSTANCE = "instance-windrunner-spire"


def _inputs(
    context: RunContext,
    *,
    geography_role: str = "maps_and_subregions_edit",
    guide_site: str = "/wiki/Windrunner_Spire",
    location_zone_url: str = "/wiki/Eversong_Woods",
) -> OutlineInputs:
    store = SavedEvidence(
        [
            {
                "entity_id": _ZONE,
                "entity_type": "zone",
                "name": "Eversong Woods",
                "source_id": "eversong-woods",
                "url": _WIKI + "Eversong_Woods",
                "revision_id": "mw:101",
                "section_blocks": [
                    {
                        "section_role": geography_role,
                        "parent_section_role": "geography_edit",
                        "text": "Fairbreeze Village Sunsail Anchorage Windrunner Spire Windrunner Village",
                        "links": [{"href": "/wiki/Windrunner_Spire"}],
                    },
                ],
            },
            {
                "entity_id": _INSTANCE,
                "entity_type": "instance",
                "parent_zone_id": _ZONE,
                "name": "Windrunner Spire",
                "source_id": "windrunner-spire",
                "url": _WIKI + "Windrunner_Spire_(instance)",
                "revision_id": "mw:102",
                "infobox": {
                    "_title": "Windrunner Spire",
                    "Type": "Dungeon",
                    "Location": "Eversong",
                },
                "structured_links": [
                    {"href": location_zone_url, "section_role": "other"},
                    {"href": guide_site, "section_role": "adventure_guide_edit"},
                ],
                "section_blocks": [],
            },
        ]
    )
    return collect_inputs(context, store, store.captures[0])


def test_mapped_typed_instance_gets_a_packaged_button_without_lore_prose(tmp_path: Path) -> None:
    context = RunContext("preview", tmp_path)
    inputs = _inputs(context)
    zone: dict[str, Any] = {
        "zone_id": _ZONE,
        "name": "Eversong Woods",
        "wiki_url": inputs.root.url,
        "provenance": {},
    }
    _preserve_reviewable_links(inputs, zone, {})
    assert zone["instance_links"] == [
        {
            "id": _INSTANCE,
            "name": "Windrunner Spire",
            "wiki_url": _WIKI + "Windrunner_Spire_(instance)",
        }
    ]
    assert {ref["source_id"] for ref in zone["provenance"]["instances"][_INSTANCE]} == {
        "eversong-woods",
        "windrunner-spire",
    }

    zone_draft = context.stage_dir("zone_page") / f"{_ZONE}.json"
    instance_draft = context.stage_dir("instance_page") / f"{_INSTANCE}.json"
    write_json(zone_draft, zone)
    write_json(
        instance_draft,
        {
            "instance_id": _INSTANCE,
            "name": "Windrunner Spire",
            "wiki_url": _WIKI + "Windrunner_Spire_(instance)",
            "instance_type": "dungeon",
        },
    )
    bundle = bundle_outline_preview(context, [zone_draft, instance_draft])
    assert read_json(bundle / "nav" / "index.json") == [
        {"zone_id": _ZONE, "instance_id": _INSTANCE}
    ]
    archive = tmp_path / "preview.zip"
    package_runtime(bundle, archive, interface=123456, preview=True)
    with ZipFile(archive) as addon:
        runtime = addon.read("Lorebook/Data.lua").decode()
    assert '["name"] = "Windrunner Spire"' in runtime
    assert '["target_id"] = "instance-windrunner-spire"' in runtime


@pytest.mark.parametrize(
    "geography_role, guide_site, location_zone_url",
    [
        ("portals_edit", "/wiki/Windrunner_Spire", "/wiki/Eversong_Woods"),
        ("maps_and_subregions_edit", "/wiki/Windrunner_Spire_(other_site)", "/wiki/Eversong_Woods"),
        ("maps_and_subregions_edit", "/wiki/Windrunner_Spire", "/wiki/Eversong_(other_zone)"),
    ],
)
def test_shortened_location_needs_corroborating_links(
    tmp_path: Path, geography_role: str, guide_site: str, location_zone_url: str
) -> None:
    inputs = _inputs(
        RunContext("preview", tmp_path),
        geography_role=geography_role,
        guide_site=guide_site,
        location_zone_url=location_zone_url,
    )
    payload: dict[str, Any] = {"provenance": {}}
    _preserve_reviewable_links(inputs, payload, {})
    assert payload["instance_links"] == []
