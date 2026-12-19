"""Parse Warcraft Wiki storyline page HTML into quest graph v3 rows."""

from __future__ import annotations

import re
from typing import Any

from bs4.element import Tag

from pipeline.common import wiki_html
from pipeline.common.text_ids import slugify
from pipeline.discovery.entity_typing import is_valid_quest_graph_link
from pipeline.discovery.storyline_parser import _to_entity_id, _wiki_title

_LEVEL_RE = re.compile(r"\[[0-9]+(?:-[0-9]+)?\]")
_OPTIONAL_RE = re.compile(r"\b(?:optional|side (?:chain|quest)s?)\b", re.IGNORECASE)
_ALL_OF_RE = re.compile(r"\b(?:both|all) of (?:the following|these)\b", re.IGNORECASE)
_ANY_OF_RE = re.compile(r"\b(?:either|one|any) of (?:the following|these)\b", re.IGNORECASE)
_CHAPTER_LABEL_RE = re.compile(r"^(?:chapter|part)\s+[\divxlc]+\b", re.IGNORECASE)
_ICON_FACTION = (
    ("alliance", "alliance_15"),
    ("horde", "horde_15"),
    ("neutral", "neutral_15"),
    ("shared", "both_15"),
)


def _slugify(text: str) -> str:
    return slugify(text) or "cluster-main"


def _clean(element: Tag) -> str:
    return " ".join(element.get_text(" ").split()).strip()


def _has_class(element: Tag, token: str) -> bool:
    return token in (element.get("class") or [])


def _heading_candidate(element: Tag) -> tuple[str, str, int] | None:
    """Return (slug, title, heading_level) when an element qualifies as a cluster heading."""
    name = element.name.lower()
    if name in {"h2", "h3", "h4"}:
        headline = element.select_one(".mw-headline") or element
        title = re.sub(r"\s*\[\s*edit\s*\]\s*$", "", _clean(headline))
        return (_slugify(title), title, int(name[1])) if title else None
    if name == "th":
        title = _clean(element)
        return (_slugify(title), title, 4) if title and len(title.split()) >= 2 else None
    if name == "dt" or (name in {"b", "strong"} and element.find_parent("dt") is None):
        title = _clean(element)
        if _CHAPTER_LABEL_RE.search(title):
            return (_slugify(title), title, 6)
    return None


def _faction_from_icon_chunk(icon_chunk: str, anchor_chunk: str = "") -> str:
    lowered = f"{icon_chunk} {anchor_chunk}".lower()
    for binding, token in _ICON_FACTION:
        if token in lowered:
            return binding
    return "shared"


def _level_range_from_chunk(html_chunk: str) -> str | None:
    match = _LEVEL_RE.search(wiki_html.strip_tags(html_chunk))
    if not match:
        return None
    return match.group(0).strip()


def _following_quest_anchor(span: Tag) -> Tag | None:
    """Return the anchor that immediately follows ``span`` (whitespace only between)."""
    for sibling in span.next_siblings:
        if isinstance(sibling, Tag):
            if sibling.name.lower() == "a" and str(sibling.get("href", "")).startswith("/wiki/"):
                return sibling
            return None
        if str(sibling).strip():
            return None
    return None


def _row_label(row: Tag) -> str:
    """Extract label and connectors belonging to this row, excluding nested branches and quests."""
    return " ".join(
        _clean(child) if isinstance(child, Tag) else str(child).strip()
        for child in row.children
        if not isinstance(child, Tag)
        or (child.name not in {"ol", "ul"} and not _has_class(child, "questlink"))
    ).strip()


def _source_row_context(row: Tag, indexes: dict[int, int]) -> dict[str, Any]:
    path = [row, *row.find_parents("li")]
    labels = [_row_label(item) for item in path]
    group = next(
        (
            (indexes[id(item)], "all_of" if _ALL_OF_RE.search(label) else "any_of")
            for item, label in zip(path, labels, strict=True)
            if _ALL_OF_RE.search(label) or _ANY_OF_RE.search(label)
        ),
        None,
    )
    if group is None and labels[0].casefold() in {"and", "or"}:
        quest_links = [child for child in row.children if isinstance(child, Tag) and _has_class(child, "questlink")]
        if len(quest_links) > 1:
            group = (indexes[id(row)], "all_of" if labels[0].casefold() == "and" else "any_of")
    result: dict[str, Any] = {
        "source_list_path": [indexes[id(item)] for item in reversed(path)],
        "source_optional": any(_OPTIONAL_RE.search(label) for label in labels),
    }
    if group:
        result.update(source_group_index=group[0], source_group_mode=group[1])
    return result


def collect_heading_events(html: str) -> list[tuple[int, str, str, int]]:
    """Return deduped cluster headings as ``(doc_index, slug, title, heading_level)``.

    Document-order index replaces the previous character offset; it is stable across calls
    on the same HTML, so it can be compared against :func:`anchor_index_map` values.
    """
    headings: list[tuple[int, str, str, int]] = []
    seen_slugs: set[str] = set()
    for index, element in enumerate(wiki_html.soup(html).descendants):
        if not isinstance(element, Tag):
            continue
        candidate = _heading_candidate(element)
        if candidate is not None and candidate[0] not in seen_slugs:
            seen_slugs.add(candidate[0])
            headings.append((index, candidate[0], candidate[1], candidate[2]))
    return headings


def anchor_index_map(html: str) -> dict[str, int]:
    """Map ``/wiki/...`` href (without fragment) to its first document-order index."""
    out: dict[str, int] = {}
    for index, element in enumerate(wiki_html.soup(html).descendants):
        if isinstance(element, Tag) and element.name.lower() == "a":
            href = str(element.get("href", "")).split("#", 1)[0]
            if href and href not in out:
                out[href] = index
    return out


def parse_storyline_html(
    html: str,
    *,
    zone_id: str,
    zone_name: str = "",
) -> list[dict[str, Any]]:
    """Return v3 quest graph rows from storyline page HTML."""
    if not html.strip():
        return []

    default_cluster_id = "cluster-main"
    default_cluster_title = "Main storylines"

    # Deduped headings + quest rows (questlong-prefix span + following anchor, inside a list
    # item), tagged with monotonic document-order indices so cluster assignment matches the
    # old character-offset walk.
    headings = collect_heading_events(html)
    elements = list(wiki_html.soup(html).descendants)
    indexes = {id(element): index for index, element in enumerate(elements) if isinstance(element, Tag)}
    quest_events: list[tuple[int, Tag, Tag, Tag]] = []
    for index, element in enumerate(elements):
        if (
            isinstance(element, Tag)
            and element.name.lower() == "span"
            and _has_class(element, "questlong-prefix")
        ):
            row = element.find_parent("li")
            if row is None:
                paragraph = element.find_parent("p")
                if paragraph is None or not _row_label(paragraph).casefold().startswith(
                    "optional breadcrumb"
                ):
                    continue
                row = paragraph
            anchor = _following_quest_anchor(element)
            if anchor is not None:
                quest_events.append((index, element, anchor, row))

    def cluster_for_index(index: int) -> tuple[str, str, int, int]:
        active = None
        for heading in headings:
            if heading[0] <= index:
                active = heading
            else:
                break
        if active is None:
            return default_cluster_id, default_cluster_title, 1, 2
        slug, title, heading_level = active[1], active[2], active[3]
        order = next((i + 1 for i, item in enumerate(headings) if item[1] == slug), 1)
        return slug, title, order, heading_level

    rows: list[dict[str, Any]] = []
    cluster_order_counters: dict[str, int] = {}
    seen_hrefs: set[str] = set()
    for index, span, anchor, row in quest_events:
        href = str(anchor.get("href", ""))
        normalized_href = href.split("#", 1)[0]
        if normalized_href in seen_hrefs:
            continue
        valid, _reasons = is_valid_quest_graph_link(normalized_href, zone_name=zone_name)
        if not valid:
            continue
        title = _wiki_title(normalized_href)
        if not title:
            continue
        seen_hrefs.add(normalized_href)
        cid, ctitle, corder, heading_level = cluster_for_index(index)
        cluster_order_counters[cid] = cluster_order_counters.get(cid, 0) + 1
        chunk = str(span)
        rows.append(
            {
                "zone_id": zone_id,
                "cluster_id": cid,
                "cluster_title": ctitle,
                "cluster_order": corder,
                "heading_level": heading_level,
                "node_id": _to_entity_id("quest", title),
                "title": title,
                "node_type": "quest",
                "faction_binding": _faction_from_icon_chunk(chunk, str(anchor)),
                "level_range": _level_range_from_chunk(chunk),
                "order_in_cluster": cluster_order_counters[cid],
                "source_link": normalized_href,
                "source_chapter_id": cid if cid != default_cluster_id else "",
                "source_chapter_title": ctitle if cid != default_cluster_id else "",
                "source_chapter_order": corder if cid != default_cluster_id else 0,
                **_source_row_context(row, indexes),
            }
        )

    return rows


def v3_to_legacy_v1(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project v3 quest nodes to legacy v1 quest graph shape."""
    legacy: list[dict[str, Any]] = []
    for row in rows:
        if str(row.get("node_type", "")) != "quest":
            continue
        legacy.append(
            {
                "zone_id": str(row.get("zone_id", "")),
                "quest_node_id": str(row.get("node_id", "")),
                "title": str(row.get("title", "")),
                "source_link": str(row.get("source_link", "")),
                "faction_binding": str(row.get("faction_binding", "shared")),
                "location_binding": str(row.get("zone_id", "")),
                "source_section_role": "quests_or_storyline",
            }
        )
    return legacy
