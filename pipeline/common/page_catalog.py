"""Requested guide pages and explicit manifest metadata, independent of authoring.

The manifest chooses the page set. Discovered sources cannot silently add pages.
Project entity IDs are not canonical wiki identities: source rows retain whatever
identity metadata was actually recorded, without deriving it from titles or URLs.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline.common.io import read_json

_PAGE_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def expected_page_types(rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Return the historical outline page set, preserving its validation/errors.

    Every row's ID is checked, including rows that do not request a guide page.
    Repeated sources for the same entity and type are legal. Optional metadata is
    deliberately ignored here so old previews retain their original behavior.
    """
    expected: dict[str, str] = {}
    for row in rows:
        key, kind = row.get("entity_id"), row.get("entity_type")
        if not isinstance(key, str) or not _PAGE_ID.fullmatch(key):
            raise ValueError("Invalid page ID in source manifest")
        if kind in {"zone", "instance"}:
            if key in expected and expected[key] != kind:
                raise ValueError(f"Conflicting page types for {key}")
            expected[key] = kind
    if not expected:
        raise ValueError("Outline generation requires a zone or instance in the source manifest")
    return expected


@dataclass(frozen=True)
class ExpectedPage:
    """One requested project page, with all of its original source rows.

    A missing parent is unknown, even when only one zone is requested. Source
    rows preserve duplicates and explicit source/canonical metadata verbatim;
    historical ``source_id`` values are not promoted to canonical wiki IDs.
    """

    entity_id: str
    entity_type: str
    parent_zone_id: str | None
    _source_rows_json: tuple[str, ...]

    @property
    def source_rows(self) -> tuple[dict[str, Any], ...]:
        """Return fresh JSON rows so callers cannot mutate the captured metadata."""
        return tuple(json.loads(row) for row in self._source_rows_json)


@dataclass(frozen=True)
class PageLink:
    """A requested zone and its explicitly owned, also-requested instance."""

    zone_id: str
    instance_id: str


@dataclass(frozen=True)
class PageCatalog:
    """Fixed requested page membership and the links within that selection.

    Source rows are stored as JSON strings and exposed as fresh copies. A
    persisted run must separately bind its catalog bytes to its manifest digest.
    """

    pages: tuple[ExpectedPage, ...]
    required_internal_links: tuple[PageLink, ...]

    @property
    def page_types(self) -> dict[str, str]:
        return {page.entity_id: page.entity_type for page in self.pages}

    def validate_pages(self, actual: Mapping[str, str]) -> None:
        """Reject missing/extra pages or changed types before claiming completeness."""
        expected = self.page_types
        if missing := expected.keys() - actual.keys():
            raise ValueError(f"Missing expected pages: {', '.join(sorted(missing))}")
        if extra := actual.keys() - expected.keys():
            raise ValueError(f"Unexpected pages: {', '.join(sorted(extra))}")
        for key, kind in expected.items():
            if actual[key] != kind:
                raise ValueError(f"Conflicting page types for {key}")

    def validate_internal_links(self, actual: Iterable[PageLink]) -> None:
        """Check required navigation edges as well as the separately checked pages."""
        expected = set(self.required_internal_links)
        observed = set(actual)
        for link in self.required_internal_links:
            if link not in observed:
                raise ValueError(f"Missing required page link: {link.zone_id} -> {link.instance_id}")
        for link in sorted(observed - expected, key=lambda edge: (edge.zone_id, edge.instance_id)):
            raise ValueError(f"Unexpected page link: {link.zone_id} -> {link.instance_id}")


def build_page_catalog(rows: Iterable[Mapping[str, Any]]) -> PageCatalog:
    """Collect explicit ownership and source metadata for future authoring routes.

    Unlike the legacy page-set helper, this checks explicit instance parents.
    A parent outside the selection remains recorded but creates no internal link.
    Missing metadata remains unknown; captures may establish it in a later stage.
    """
    materialized = list(rows)
    expected = expected_page_types(materialized)
    sources: dict[str, list[str]] = {key: [] for key in expected}
    parents: dict[str, str] = {}
    for row in materialized:
        key = row["entity_id"]
        if row.get("entity_type") not in {"zone", "instance"}:
            continue
        sources[key].append(
            json.dumps(dict(row), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        )
        parent = row.get("parent_zone_id")
        if row["entity_type"] != "instance" or parent is None:
            continue
        if not isinstance(parent, str) or not _PAGE_ID.fullmatch(parent):
            raise ValueError(f"Invalid parent zone ID for {key}")
        if key in parents and parents[key] != parent:
            raise ValueError(f"Conflicting parent zones for {key}")
        if parent in expected and expected[parent] != "zone":
            raise ValueError(f"Parent of {key} is not a zone: {parent}")
        parents[key] = parent
    pages = tuple(
        ExpectedPage(key, kind, parents.get(key), tuple(sources[key]))
        for key, kind in expected.items()
    )
    links = tuple(
        PageLink(page.parent_zone_id, page.entity_id)
        for page in pages
        if page.entity_type == "instance"
        and page.parent_zone_id is not None
        and expected.get(page.parent_zone_id) == "zone"
    )
    return PageCatalog(pages, links)


def load_page_catalog(path: Path) -> PageCatalog:
    """Read a catalog from a saved source manifest without changing that file."""
    return build_page_catalog(read_json(path))
