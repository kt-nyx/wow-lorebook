from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from pipeline.common.io import write_json
from pipeline.common.page_catalog import (
    PageLink,
    build_page_catalog,
    expected_page_types,
    load_page_catalog,
)
from pipeline.common.run_context import RunContext
from pipeline.generate.outline_stage import expected_pages


def _row(entity_id: str, entity_type: str, **metadata: Any) -> dict[str, Any]:
    return {"entity_id": entity_id, "entity_type": entity_type, **metadata}


def test_legacy_wrapper_keeps_order_duplicates_and_ignores_optional_metadata(tmp_path: Path) -> None:
    rows = [
        _row("instance-school", "instance", parent_zone_id="not a valid ID"),
        _row("zone-plaguelands", "zone"),
        _row("instance-school", "instance", parent_zone_id="different-parent"),
        _row("character-teacher", "character"),
        _row("other-kind", "future_type"),
    ]
    write_json(tmp_path / "source_manifest.json", rows)
    result = expected_pages(RunContext("legacy", tmp_path))
    assert list(result.items()) == [
        ("instance-school", "instance"),
        ("zone-plaguelands", "zone"),
    ]
    assert result == expected_page_types(rows)


@pytest.mark.parametrize("bad_id", [None, 42, "", "Zone", "zone_name", "zone--name", "../zone"])
@pytest.mark.parametrize("kind", ["zone", "character"])
def test_legacy_wrapper_preserves_id_validation_on_all_rows(
    tmp_path: Path, bad_id: Any, kind: str
) -> None:
    rows = [_row("zone-valid", "zone"), {"entity_id": bad_id, "entity_type": kind}]
    write_json(tmp_path / "source_manifest.json", rows)
    with pytest.raises(ValueError, match="^Invalid page ID in source manifest$"):
        expected_pages(RunContext("legacy", tmp_path))


@pytest.mark.parametrize(
    "rows, error",
    [
        ([], "Outline generation requires a zone or instance in the source manifest"),
        (
            [_row("character-only", "character")],
            "Outline generation requires a zone or instance in the source manifest",
        ),
        (
            [_row("same-page", "zone"), _row("same-page", "instance")],
            "Conflicting page types for same-page",
        ),
    ],
)
def test_legacy_wrapper_preserves_missing_page_and_conflict_errors(
    tmp_path: Path, rows: list[dict[str, Any]], error: str
) -> None:
    write_json(tmp_path / "source_manifest.json", rows)
    with pytest.raises(ValueError, match=f"^{error}$"):
        expected_pages(RunContext("legacy", tmp_path))
    with pytest.raises(ValueError, match=f"^{error}$"):
        build_page_catalog(rows)


def test_catalog_retains_explicit_ownership_source_metadata_and_duplicate_rows(tmp_path: Path) -> None:
    instance = _row(
        "instance-school",
        "instance",
        parent_zone_id="zone-plaguelands",
        source_id="historical-source-alias",
        source_url="https://warcraft.wiki.gg/wiki/Scholomance",
        canonical_source_id="mw:example:123",
        revision_id="mw:456",
        metadata={"observed": True},
    )
    rows = [
        _row("zone-plaguelands", "zone"),
        instance,
        deepcopy(instance),
        _row("instance-school", "instance", source_id="second-source"),
        _row("character-teacher", "character"),
    ]
    path = tmp_path / "source_manifest.json"
    write_json(path, rows)
    catalog = load_page_catalog(path)
    assert catalog.page_types == {"zone-plaguelands": "zone", "instance-school": "instance"}
    page = catalog.pages[1]
    assert page.parent_zone_id == "zone-plaguelands"
    assert page.source_rows == tuple(rows[1:4])
    assert catalog.required_internal_links == (PageLink("zone-plaguelands", "instance-school"),)
    catalog.validate_pages(catalog.page_types)
    catalog.validate_internal_links(catalog.required_internal_links)

    built = build_page_catalog(rows)
    instance["metadata"]["observed"] = False
    assert built.pages[1].source_rows[0]["metadata"] == {"observed": True}
    returned = built.pages[1].source_rows
    returned[0]["metadata"]["observed"] = False
    returned[0]["entity_id"] = "zone-mutated"
    assert built.pages[1].source_rows[0] == catalog.pages[1].source_rows[0]
    returned_types = built.page_types
    returned_types["zone-added"] = "zone"
    assert built.page_types == catalog.page_types


def test_catalog_leaves_unknown_ownership_and_canonical_identity_unknown() -> None:
    catalog = build_page_catalog(
        [
            _row("zone-only", "zone"),
            _row("instance-unknown", "instance", source_id="legacy-slug"),
        ]
    )
    page = catalog.pages[1]
    assert page.parent_zone_id is None
    assert "canonical_source_id" not in page.source_rows[0]
    assert catalog.required_internal_links == ()


def test_catalog_keeps_outside_parent_without_expanding_requested_pages() -> None:
    catalog = build_page_catalog(
        [_row("instance-brewery", "instance", parent_zone_id="zone-isle-of-dorn")]
    )
    assert catalog.page_types == {"instance-brewery": "instance"}
    assert catalog.pages[0].parent_zone_id == "zone-isle-of-dorn"
    assert catalog.required_internal_links == ()


@pytest.mark.parametrize("parent", ["", "Zone", "zone--invalid", 12])
def test_catalog_rejects_invalid_explicit_parent(parent: Any) -> None:
    with pytest.raises(ValueError, match="^Invalid parent zone ID for instance-child$"):
        build_page_catalog([_row("instance-child", "instance", parent_zone_id=parent)])


def test_catalog_rejects_conflicting_explicit_ownership() -> None:
    with pytest.raises(ValueError, match="^Conflicting parent zones for instance-child$"):
        build_page_catalog(
            [
                _row("instance-child", "instance", parent_zone_id="zone-one"),
                _row("instance-child", "instance", parent_zone_id="zone-two"),
            ]
        )


def test_catalog_rejects_instance_as_an_explicit_zone_parent() -> None:
    with pytest.raises(ValueError, match="^Parent of instance-child is not a zone: instance-other$"):
        build_page_catalog(
            [
                _row("instance-child", "instance", parent_zone_id="instance-other"),
                _row("instance-other", "instance"),
            ]
        )


@pytest.mark.parametrize(
    "actual, error",
    [
        ({"zone-parent": "zone"}, "Missing expected pages: instance-child"),
        (
            {"zone-parent": "zone", "instance-child": "instance", "zone-new": "zone"},
            "Unexpected pages: zone-new",
        ),
        (
            {"zone-parent": "zone", "instance-child": "zone"},
            "Conflicting page types for instance-child",
        ),
    ],
)
def test_catalog_requires_exact_requested_page_set(actual: dict[str, str], error: str) -> None:
    catalog = build_page_catalog(
        [
            _row("zone-parent", "zone"),
            _row("instance-child", "instance", parent_zone_id="zone-parent"),
        ]
    )
    with pytest.raises(ValueError, match=f"^{error}$"):
        catalog.validate_pages(actual)


@pytest.mark.parametrize(
    "actual, error",
    [
        ([], "Missing required page link: zone-parent -> instance-child"),
        (
            [PageLink("zone-wrong", "instance-child")],
            "Missing required page link: zone-parent -> instance-child",
        ),
        (
            [PageLink("zone-parent", "instance-child"), PageLink("zone-parent", "instance-extra")],
            "Unexpected page link: zone-parent -> instance-extra",
        ),
    ],
)
def test_catalog_requires_explicit_internal_navigation(actual: list[PageLink], error: str) -> None:
    catalog = build_page_catalog(
        [
            _row("zone-parent", "zone"),
            _row("instance-child", "instance", parent_zone_id="zone-parent"),
        ]
    )
    with pytest.raises(ValueError, match=f"^{error}$"):
        catalog.validate_internal_links(actual)
