"""Capture source structure without deciding its lore meaning.

Raw wikitext is deliberately not rendered. Template invocations and arguments
remain observations; anything supplied by their expansion remains unknown.
Offsets in raw wikitext and normalized strings count Unicode code points.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from html.entities import html5 as HTML_ENTITIES
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import mwparserfromhell
from bs4 import BeautifulSoup, NavigableString, Tag
from bs4 import Comment as HtmlComment
from mwparserfromhell.nodes import (
    Comment,
    ExternalLink,
    Heading,
    HTMLEntity,
    Template,
    Text,
    Wikilink,
)
from mwparserfromhell.nodes import Tag as WikiTag
from mwparserfromhell.wikicode import Wikicode

from pipeline.research.captures import (
    BlockRecord,
    CategoryRecord,
    ContextEdge,
    ContextOrigin,
    ContextRecord,
    FieldRecord,
    HeadingRecord,
    LinkRecord,
    ReferenceRecord,
    SourceCaptureV1,
    SourceIdentity,
    SourceRange,
    TablePosition,
)

GROUPED_REFERENCE_PARSER_VERSION = "lorebook_structure.v3/mwparserfromhell-0.7.2/beautifulsoup-html.parser"
PARSER_VERSION = GROUPED_REFERENCE_PARSER_VERSION


def grouped_reference_label(capture: SourceCaptureV1, selector: str) -> str | None:
    """Decode only selectors introduced by the new raw-reference parser.

    Old names may literally resemble this serialization. Their saved context
    meaning must not change when a current reader opens a historical capture.
    """
    if (capture.acquisition_format != "revision_wikitext"
            or capture.parser_version != GROUPED_REFERENCE_PARSER_VERSION
            or not selector.startswith("cite:")):
        return None
    try:
        parts = json.loads(selector[5:])
    except ValueError:
        return None
    if (not isinstance(parts, list) or len(parts) != 3
            or parts[0] not in {"named", "anonymous"} or not isinstance(parts[1], str)
            or (parts[0] == "named" and not isinstance(parts[2], str))
            or (parts[0] == "anonymous" and type(parts[2]) is not int)):
        return None
    label = f"Reference {parts[2]}" if parts[0] == "named" else "Anonymous reference"
    return label + (f" (group: {parts[1]})" if parts[1] else " (default group)")


def _reference_selector(group: str, name: str | None, occurrence: int) -> str:
    parts = ["named", group, name] if name else ["anonymous", group, occurrence]
    return "cite:" + json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def _reference_attribute_value(value: str) -> str:
    """Match literal extension-tag attribute decoding, without expansion.

    MediaWiki normalizes literal ASCII whitespace before decoding semicolon-
    terminated character references once. Bare html.unescape would also decode
    semicolonless/unknown-name prefixes and could merge distinct identities.
    """
    literal = re.sub(r"[\t\r\n ]+", " ", value).strip(" \t\r\n\x00\x0b")

    def decode(match: re.Match[str]) -> str:
        decimal, hexadecimal, named = match.groups()
        if named is not None:
            # These two literal entity aliases are part of MediaWiki's table.
            name = {"רלמ;": "rlm;", "رلم;": "rlm;"}.get(named, named)
            return HTML_ENTITIES.get(name, match.group())
        try:
            point = int(decimal, 10) if decimal is not None else int(hexadecimal, 16)
        except ValueError:
            return "\ufffd"
        valid = (point in {0x09, 0x0a} or 0x20 <= point <= 0x7e or 0xa0 <= point <= 0xd7ff
                 or 0xe000 <= point <= 0xfffd or 0x10000 <= point <= 0x10ffff)
        return chr(point) if valid else "\ufffd"

    return re.sub(r"&(?:#([0-9]+);|#[xX]([0-9A-Fa-f]+);|([A-Za-z0-9\u0080-\U0010ffff]+;))", decode, literal)


def _target(href: str) -> tuple[str | None, str | None, str | None]:
    """Decode only the observed URL; resolving aliases is a separate operation."""
    parts = urlsplit(href)
    query = parse_qs(parts.query)
    title = query.get("title", [None])[0]
    if title is None and parts.path.startswith("/wiki/"):
        title = unquote(parts.path[6:]).replace("_", " ")
    return title, unquote(parts.fragment) or None, query.get("oldid", [None])[0]


def _plain(code: Wikicode) -> str:
    """Keep template source visible rather than inventing rendered output."""
    pieces: list[str] = []
    for node in code.nodes:
        if isinstance(node, (Text, Template)):
            pieces.append(str(node))
        elif isinstance(node, Wikilink):
            pieces.append(_plain(node.text if node.text is not None else node.title))
        elif isinstance(node, ExternalLink):
            pieces.append(_plain(node.title) if node.title is not None else str(node.url))
        elif isinstance(node, HTMLEntity):
            pieces.append(node.normalize())
        elif isinstance(node, WikiTag):
            if str(node.tag).lower() == "br":
                pieces.append("\n")
            elif node.contents is not None:
                pieces.append(_plain(node.contents))
        elif isinstance(node, Heading):
            pieces.append(_plain(node.title))
        elif not isinstance(node, Comment):
            pieces.append(str(node))
    return "".join(pieces)


def _wiki_children(code: Wikicode, start: int) -> Iterable[tuple[Any, int, int]]:
    offset = start
    for node in code.nodes:
        end = offset + len(str(node))
        yield node, offset, end
        offset = end


def _contents_start(node: WikiTag, start: int) -> int:
    # Contents are a literal substring of the preserved node serialization.
    # Searching after the opening delimiter avoids mistaking an attribute value
    # for its repeated body. Wikitext table delimiters do not contain '<'.
    raw = str(node)
    body = str(node.contents or "")
    opening_end = raw.find(">") + 1 if raw.startswith("<") else 0
    return start + raw.find(body, opening_end)


def _dom_path(tag: Tag) -> str:
    parts: list[str] = []
    current: Tag | None = tag
    while current is not None and current.name != "[document]":
        previous = [
            s for s in current.previous_siblings if isinstance(s, Tag) and s.name == current.name
        ]
        parts.append(f"{current.name}[{len(previous) + 1}]")
        current = current.parent if isinstance(current.parent, Tag) else None
    return "/" + "/".join(reversed(parts))


def _html_text(tag: Tag) -> str:
    # No separator is inserted around inline tags: 'hero<b>es</b>' is 'heroes'.
    return tag.get_text().strip()


def _span(value: Any) -> int:
    try:
        result = int(str(value))
    except ValueError:
        return 1
    return result if result > 0 else 1


@dataclass
class _Collected:
    """Mutable parser state, converted to strict capture records at the boundary."""

    raw_hash: str
    raw_path: str
    origin_kind: str = "wikitext"
    headings: list[dict[str, Any]] = field(default_factory=list)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    fields: list[dict[str, Any]] = field(default_factory=list)
    contexts: list[dict[str, Any]] = field(default_factory=list)
    edges: list[dict[str, Any]] = field(default_factory=list)
    references: list[dict[str, Any]] = field(default_factory=list)
    reference_definitions: list[dict[str, Any]] = field(default_factory=list)
    reference_occurrences: int = 0
    categories: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stack: list[dict[str, Any]] = field(default_factory=list)
    dom_contexts: dict[tuple[str, str, str], str] = field(default_factory=dict)

    def origin(
        self, start: int | None = None, end: int | None = None, *, path: str | None = None
    ) -> dict[str, Any]:
        return {
            "raw_sha256": self.raw_hash,
            "locator_kind": self.origin_kind,
            "locator": path or self.raw_path,
            "start": start,
            "stop": end,
            "parser_version": PARSER_VERSION,
        }

    def context(self, kind: str, value: str, origin: dict[str, Any]) -> str:
        identifier = f"context:{len(self.contexts)}"
        self.contexts.append(
            {"context_id": identifier, "kind": kind, "value": value, "origin": origin}
        )
        return identifier

    def dom_context(self, kind: str, value: str, origin: dict[str, Any]) -> str:
        # Inline spans and structural descendants can share one DOM owner.
        # Equal text in a different node remains a different context.
        key = (kind, value, origin["locator"])
        if key not in self.dom_contexts:
            self.dom_contexts[key] = self.context(kind, value, origin)
        return self.dom_contexts[key]

    def heading(
        self, level: int, text: str, origin: dict[str, Any], anchor: str | None = None
    ) -> None:
        while self.stack and self.stack[-1]["level"] >= level:
            self.stack.pop()
        identifier = f"heading:{len(self.headings)}"
        heading = {
            "heading_id": identifier,
            "parent_id": self.stack[-1]["heading_id"] if self.stack else None,
            "level": level,
            "text": text,
            "anchor": anchor,
            "order": len(self.headings),
            "origin": origin,
        }
        self.headings.append(heading)
        self.stack.append(heading)

    def block(
        self,
        kind: str,
        text: str,
        origin: dict[str, Any],
        scopes: tuple[str, ...] = (),
        **extra: Any,
    ) -> dict[str, Any]:
        identifier = f"block:{len(self.blocks)}"
        block = {
            "block_id": identifier,
            "index": len(self.blocks),
            "kind": kind,
            "text": text,
            "section_id": self.stack[-1]["heading_id"] if self.stack else None,
            "origin": origin,
            "links": [],
            **extra,
        }
        self.blocks.append(block)
        for context_id in scopes:
            self.edges.append({"block_id": identifier, "context_id": context_id})
        return block


def _observe_template(
    node: Template,
    raw_start: int,
    normalized_start: int,
    state: _Collected,
    block: dict[str, Any],
    parent_contexts: tuple[str, ...] = (),
) -> None:
    name = str(node.name)
    context_id = state.context(
        "template", name.strip(), state.origin(raw_start, raw_start + len(str(node)))
    )
    state.edges.append(
        {
            "block_id": block["block_id"],
            "context_id": context_id,
            "start": normalized_start,
            "stop": normalized_start + len(str(node)),
        }
    )
    # Parser functions and dynamic template names cannot be resolved to a page
    # merely by observing their source spelling.
    target = (
        None
        if name.strip().startswith("#") or "{{" in name
        else name.strip()
        if ":" in name
        else f"Template:{name.strip()}"
    )
    block["links"].append(
        {
            "anchor_text": name,
            "href": name,
            "target_title": target,
            "fragment": None,
            "revision_id": None,
            "kind": "transclusion",
            "start": normalized_start + 2,
            "end": normalized_start + 2 + len(name),
            "origin": state.origin(raw_start, raw_start + len(str(node))),
        }
    )
    cursor = raw_start + 2 + len(name)
    for parameter in node.params:
        serialized = str(parameter)
        parameter_start = str(node).find(serialized, cursor - raw_start)
        cursor = raw_start + parameter_start + len(serialized)
        value_start = cursor - len(str(parameter.value))
        state.fields.append(
            {
                "field_id": f"field:{len(state.fields)}",
                "name": str(parameter.name).strip(),
                "value": str(parameter.value),
                "template_name": name.strip(),
                "origin": state.origin(value_start, cursor),
                "block_id": block["block_id"],
                "context_ids": (*parent_contexts, context_id),
                "normalized_start": normalized_start + value_start - raw_start,
                "normalized_stop": normalized_start + cursor - raw_start,
            }
        )
        for child, start, _ in _wiki_children(parameter.value, value_start):
            if isinstance(child, Template):
                _observe_template(
                    child,
                    start,
                    normalized_start + start - raw_start,
                    state,
                    block,
                    (*parent_contexts, context_id),
                )
            elif isinstance(child, Wikilink):
                title, _, fragment = str(child.title).partition("#")
                label = str(child.text if child.text is not None else child.title)
                label_start = start + (len(str(child)) - 2 - len(label))
                block["links"].append(
                    {
                        "anchor_text": label,
                        "href": str(child.title),
                        "target_title": title,
                        "fragment": fragment or None,
                        "revision_id": None,
                        "kind": "transclusion",
                        "start": normalized_start + label_start - raw_start,
                        "end": normalized_start + label_start - raw_start + len(label),
                        "origin": state.origin(start, start + len(str(child))),
                    }
                )


def _wiki_inline(
    code: Wikicode,
    start: int,
    state: _Collected,
    block: dict[str, Any],
    kind: str = "inline",
    normalized_offset: int = 0,
    reference_group: str | None = None,
    in_reference_list: bool = False,
) -> str:
    pieces: list[str] = []
    size = 0
    for node, raw_start, raw_end in _wiki_children(code, start):
        origin = state.origin(raw_start, raw_end)
        text = str(node)
        if isinstance(node, Wikilink):
            title, _, fragment = str(node.title).partition("#")
            text = _plain(node.text if node.text is not None else node.title)
            link_kind = "category" if title.lower().startswith("category:") else kind
            block["links"].append(
                {
                    "anchor_text": text,
                    "href": str(node.title),
                    "target_title": title.replace("_", " "),
                    "fragment": fragment or None,
                    "revision_id": None,
                    "kind": link_kind,
                    "start": normalized_offset + size,
                    "end": normalized_offset + size + len(text),
                    "origin": origin,
                }
            )
            if link_kind == "category":
                state.categories.append({"value": title.split(":", 1)[1], "origin": origin})
        elif isinstance(node, ExternalLink):
            text = _plain(node.title) if node.title is not None else str(node.url)
            external_title, external_fragment, revision = _target(str(node.url))
            block["links"].append(
                {
                    "anchor_text": text,
                    "href": str(node.url),
                    "target_title": external_title,
                    "fragment": external_fragment,
                    "revision_id": revision,
                    "kind": "external",
                    "start": normalized_offset + size,
                    "end": normalized_offset + size + len(text),
                    "origin": origin,
                }
            )
        elif isinstance(node, Template):
            _observe_template(node, raw_start, normalized_offset + size, state, block)
        elif isinstance(node, HTMLEntity):
            text = node.normalize()
        elif isinstance(node, WikiTag):
            tag_name = str(node.tag).lower()
            attrs = {str(a.name): str(a.value or "") for a in node.attributes}
            local_contexts: list[str] = []
            for attribute, context_kind in (
                ("data-speaker", "speaker"),
                ("data-phase", "quest_phase"),
                ("data-edition", "edition"),
            ):
                if attribute in attrs:
                    observed = next(a for a in node.attributes if str(a.name) == attribute)
                    attribute_source = str(observed).lstrip()
                    attribute_start = raw_start + str(node).find(attribute_source)
                    cid = state.context(
                        context_kind,
                        attrs[attribute],
                        state.origin(attribute_start, attribute_start + len(attribute_source)),
                    )
                    local_contexts.append(cid)
            if "tabbertab" in attrs.get("class", "").split() and "title" in attrs:
                observed = next(a for a in node.attributes if str(a.name) == "title")
                attribute_source = str(observed).lstrip()
                attribute_start = raw_start + str(node).find(attribute_source)
                cid = state.context(
                    "tab",
                    attrs["title"],
                    state.origin(attribute_start, attribute_start + len(attribute_source)),
                )
                local_contexts.append(cid)
            if tag_name in {"ref", "references"}:
                # MediaWiki's extension-hook attributes have lowercase keys.
                # Values retain their exact spelling: Note and note are groups.
                attrs = {str(a.name).strip().lower(): _reference_attribute_value(str(a.value or ""))
                         for a in node.attributes}
            if tag_name == "ref":
                group = attrs.get("group", reference_group if reference_group is not None else "")
                name = attrs.get("name")
                target = _reference_selector(group, name, state.reference_occurrences)
                state.reference_occurrences += 1
                unresolved = (
                    (in_reference_list and group != reference_group)
                    or any("{{" in value for value in (group, name or ""))
                    or any(attribute in attrs for attribute in ("follow", "details"))
                )
                if unresolved:
                    state.warnings.append("Reference group/name or unsupported reference semantics remain unresolved: " + target)
                text = ""  # A note's content is a separate evidence block.
                note_block = None
                if node.contents is not None and str(node.contents):
                    note_block = state.block(
                        "reference", "", state.origin(_contents_start(node, raw_start), raw_end)
                    )
                    note_block["text"] = _wiki_inline(
                        node.contents, _contents_start(node, raw_start), state, note_block
                    )
                    state.reference_definitions.append({"target": target, "body": str(node.contents),
                        "note_block_id": note_block["block_id"], "unresolved": unresolved})
                # A ref inside <references> defines a note, not a new marker at
                # that position. Its original body remains a separate block.
                if not in_reference_list:
                    state.references.append({
                        "reference_id": f"reference:{len(state.references)}", "target": target,
                        "label": _plain(node.contents) if node.contents is not None else None,
                        "origin": origin, "block_id": block["block_id"], "unresolved": unresolved,
                    })
                    cid = state.context("source_reference", target, origin)
                    state.edges.append({"block_id": block["block_id"], "context_id": cid})
                    if note_block:
                        state.edges.append({"block_id": note_block["block_id"], "context_id": cid})
            elif tag_name == "references":
                # Literal definition containers carry their group only into
                # descendants. They do not change following sibling refs.
                text = _wiki_inline(node.contents or Wikicode([]), _contents_start(node, raw_start),
                    state, block, kind, normalized_offset + size, attrs.get("group", ""), True)
            elif tag_name == "br":
                text = "\n"
            elif tag_name == "table":
                text = str(node)
                state.warnings.append(
                    f"Nested raw table relationships in {block['block_id']} remain unresolved; literal table source and origin are retained."
                )
            elif node.contents is not None:
                # Local formatting tags do not create a section-wide context.
                text = _wiki_inline(
                    node.contents,
                    _contents_start(node, raw_start),
                    state,
                    block,
                    kind,
                    normalized_offset + size,
                    reference_group,
                    in_reference_list,
                )
            for cid in local_contexts:
                state.edges.append(
                    {
                        "block_id": block["block_id"],
                        "context_id": cid,
                        "start": normalized_offset + size,
                        "stop": normalized_offset + size + len(text),
                    }
                )
        elif isinstance(node, Comment):
            text = ""
        pieces.append(text)
        size += len(text)
    return "".join(pieces)


def _finish(state: _Collected, identity: SourceIdentity, *, raw: bool) -> SourceCaptureV1:
    def origin(value: dict[str, Any]) -> tuple[ContextOrigin, ...]:
        return (ContextOrigin.model_validate(value),)

    edges = [
        ContextEdge(
            subject=SourceRange(
                target_kind="block",
                target_id=e["block_id"],
                start=e.get("start"),
                stop=e.get("stop"),
            ),
            context_id=e["context_id"],
        )
        for e in state.edges
    ]
    context_kinds = {c["context_id"]: c["kind"] for c in state.contexts}
    for field_value in state.fields:
        for context_id in field_value.get("context_ids", ()):
            edges.append(
                ContextEdge(
                    subject=SourceRange(target_kind="field", target_id=field_value["field_id"]),
                    context_id=context_id,
                )
            )
        for edge in tuple(edges):
            if (
                edge.subject.target_kind == "block"
                and edge.subject.target_id == field_value["block_id"]
                and context_kinds[edge.context_id] != "template"
            ):
                relative_start, relative_stop = None, None
                if edge.subject.start is not None and edge.subject.stop is not None:
                    start = field_value.get("normalized_start", 0)
                    stop = field_value.get("normalized_stop", len(field_value["value"]))
                    if edge.subject.stop <= start or edge.subject.start >= stop:
                        continue
                    relative_start = max(0, edge.subject.start - start)
                    relative_stop = min(stop, edge.subject.stop) - start
                edges.append(
                    ContextEdge(
                        subject=SourceRange(
                            target_kind="field",
                            target_id=field_value["field_id"],
                            start=relative_start,
                            stop=relative_stop,
                        ),
                        context_id=edge.context_id,
                    )
                )
    # Scope is repeated in the context record so readers can inspect either side
    # without guessing where a preceding label stopped applying.
    contexts = tuple(
        ContextRecord(
            id=c["context_id"],
            kind=c["kind"],
            text=c["value"],
            origins=origin(c["origin"]),
            scope=tuple(e.subject for e in edges if e.context_id == c["context_id"]),
        )
        for c in state.contexts
    )
    blocks = []
    for b in state.blocks:
        links = []
        for link in b["links"]:
            kind = link["kind"]
            links.append(
                LinkRecord(
                    anchor_text=link["anchor_text"],
                    href=link["href"],
                    target_title=link["target_title"],
                    fragment=link["fragment"],
                    revision_id=int(link["revision_id"])
                    if link["revision_id"] and str(link["revision_id"]).isdigit()
                    else None,
                    kind="unknown" if kind in {"category", "external"} else kind,
                    start=link["start"],
                    stop=link["end"],
                    origins=origin(link["origin"]),
                )
            )
        blocks.append(
            BlockRecord(
                id=b["block_id"],
                index=b["index"],
                kind=b["kind"],
                text=b["text"],
                section_id=b["section_id"],
                links=tuple(links),
                origins=origin(b["origin"]),
                table=TablePosition(**b["table"]) if b.get("table") else None,
                list_id=b.get("list_id"),
                list_depth=b.get("list_depth"),
            )
        )
    references = []
    # Named raw references may precede their note definition. Bind every marker
    # to the same literal note target, and retain the actual note block when known.
    if raw:
        notes: dict[str, str] = {}
        definitions: dict[str, set[str]] = {}
        unresolved = {r["target"] for r in state.references if r.get("unresolved")}
        for definition in state.reference_definitions:
            target = definition["target"]
            definitions.setdefault(target, set()).add(definition["body"])
            notes.setdefault(target, definition["note_block_id"])
            if definition["unresolved"]:
                unresolved.add(target)
        for target, bodies in definitions.items():
            if len(bodies) > 1:
                unresolved.add(target)
                state.warnings.append("Conflicting reference definitions remain unresolved: " + target)
        for target in unresolved:
            notes.pop(target, None)
    else:
        notes = {r["target"]: r["note_block_id"] for r in state.references if r.get("note_block_id")}
    for r in state.references:
        note = notes.get(r["target"])
        references.append(
            ReferenceRecord(
                id=r["reference_id"],
                label=r.get("label") or r["target"],
                text=r.get("label") or "",
                targets=tuple(x for x in (r["target"], note) if x),
                origins=origin(r["origin"]),
            )
        )
    warnings = list(dict.fromkeys(state.warnings))
    missing: tuple[str, ...] = ()
    if raw:
        warnings.extend(
            (
                "Raw revision wikitext is not rendered HTML; template invocations and arguments remain unexpanded.",
                "Template-generated fields, categories, links, notices and conditional context are unknown; material uses depending on them remain unresolved.",
            )
        )
        missing = (
            "template_expansion",
            "rendered_conditional_context",
            "template_generated_categories_and_links",
        )
    return SourceCaptureV1(
        identity=identity,
        acquisition_format="revision_wikitext" if raw else "rendered_html",
        parser_version=PARSER_VERSION,
        content_status="partial" if raw or warnings else "complete",
        context_warnings=tuple(warnings),
        missing_capabilities=missing,
        raw_object_refs=(state.raw_hash,),
        blocks=tuple(blocks),
        headings=tuple(
            HeadingRecord(
                id=h["heading_id"],
                parent_id=h["parent_id"],
                level=h["level"],
                text=h["text"],
                anchor=h["anchor"],
                order=h["order"],
                origins=origin(h["origin"]),
            )
            for h in state.headings
        ),
        fields=tuple(
            FieldRecord(
                id=f["field_id"],
                group=f["template_name"],
                name=f["name"] or "unnamed",
                text=f["value"],
                origins=origin(f["origin"]),
            )
            for f in state.fields
        ),
        categories=tuple(
            CategoryRecord(
                value=c["value"],
                provenance="literal_wikitext" if raw else "captured_render",
                origins=origin(c["origin"]),
            )
            for c in state.categories
        ),
        contexts=contexts,
        context_edges=tuple(edges),
        references=tuple(references),
    )


def normalize_wikitext(
    text: str,
    *,
    identity: SourceIdentity,
    raw_object_hash: str,
    raw_path: str = "$",
    origin_kind: str = "wikitext",
) -> SourceCaptureV1:
    """Normalize exact revision text, with coordinates inside its retained slot.

    For API JSON bodies pass the slot's JSON path and ``origin_kind="json"``.
    The caller must verify page/revision ownership before invoking this function.
    No fetching, template expansion or lore/edition classification occurs here.
    """
    _verified_identity(identity)
    state = _Collected(raw_object_hash, raw_path, origin_kind)
    code = mwparserfromhell.parse(text)
    pending: list[str] = []
    pending_start = 0

    def flush() -> None:
        nonlocal pending
        raw_text = "".join(pending)
        offset = pending_start
        # Only text nodes supply paragraph/list boundaries. A blank line inside
        # a template argument or a reference does not split that source node.
        boundaries = {0, len(raw_text)}
        for segment, segment_start, _ in _wiki_children(mwparserfromhell.parse(raw_text), 0):
            if isinstance(segment, Text):
                for separator in re.finditer(
                    r"\n[ \t]*\n|\n(?=[*#;:])|(?<=[\n])(?=[*#;:])", str(segment)
                ):
                    boundaries.add(segment_start + separator.start())
                    boundaries.add(segment_start + separator.end())
        points = sorted(boundaries)
        for begin, finish in zip(points, points[1:], strict=False):
            original = raw_text[begin:finish]
            source = original.strip("\n")
            if not source.strip():
                continue
            start = offset + begin + len(original) - len(original.lstrip("\n"))
            stripped = source.lstrip()
            kind = "list_item" if re.match(r"^[*#;:]", stripped) else "paragraph"
            if stripped.startswith("{{") and stripped.endswith("}}"):
                kind = "template"
            block = state.block(kind, "", state.origin(start, start + len(source)))
            if kind == "list_item":
                marker = re.match(r"^[*#;:]+", stripped)
                block["list_id"], block["list_depth"] = (
                    f"list:{len(state.headings)}",
                    len(marker.group()) if marker else 1,
                )
            block["text"] = _wiki_inline(mwparserfromhell.parse(source), start, state, block)
        pending = []

    for node, start, end in _wiki_children(code, 0):
        if isinstance(node, Heading):
            flush()
            state.heading(node.level, _plain(node.title).strip(), state.origin(start, end))
        elif isinstance(node, WikiTag) and str(node.tag).lower() == "table":
            flush()
            _wiki_table(node, start, state)
        else:
            if not pending:
                pending_start = start
            pending.append(str(node))
    flush()
    return _finish(state, identity, raw=True)


def _table_grid(
    state: _Collected, rows: list[list[dict[str, Any]]], table_id: str, scopes: tuple[str, ...]
) -> None:
    occupied: set[tuple[int, int]] = set()
    column_headers: dict[int, list[str]] = {}
    spanning_row_headers: list[tuple[int, str]] = []
    for row_index, row in enumerate(rows):
        column = 0
        row_headers = [cid for stop, cid in spanning_row_headers if row_index < stop]
        for cell in row:
            while (row_index, column) in occupied:
                column += 1
            rowspan, colspan = cell.pop("rowspan"), cell.pop("colspan")
            is_header, scope = cell.pop("is_header"), cell.pop("scope")
            block = cell["block"]
            applicable = (
                list(scopes)
                + row_headers
                + [
                    cid
                    for c in range(column, column + colspan)
                    for cid in column_headers.get(c, [])
                ]
            )
            if is_header:
                context_id = state.context("table_header", block["text"], block["origin"])
                applicable.append(context_id)
                if scope in {"col", "colgroup"} or (not scope and row_index == 0):
                    for c in range(column, column + colspan):
                        column_headers.setdefault(c, []).append(context_id)
                elif scope in {"row", "rowgroup"} or (not scope and column == 0):
                    row_headers.append(context_id)
                    if rowspan > 1:
                        spanning_row_headers.append((row_index + rowspan, context_id))
                    if scope == "rowgroup":
                        state.warnings.append(
                            f"Explicit rowgroup scope in {table_id} is retained only within its recorded rowspan; broader row-group membership remains unresolved."
                        )
                elif not scope:
                    state.warnings.append(
                        f"Ambiguous table header scope in {table_id}; coordinates retained without inferred header relationships."
                    )
            headers = tuple(
                cid
                for cid in applicable
                if next((c for c in state.contexts if c["context_id"] == cid), {}).get("kind")
                == "table_header"
            )
            block["table"] = {
                "table_id": table_id,
                "row": row_index,
                "column": column,
                "rowspan": rowspan,
                "colspan": colspan,
                "header_context_ids": headers,
            }
            for cid in dict.fromkeys(applicable):
                state.edges.append({"block_id": block["block_id"], "context_id": cid})
            for r in range(row_index, row_index + rowspan):
                for c in range(column, column + colspan):
                    occupied.add((r, c))
            column += colspan


def _wiki_table(node: WikiTag, start: int, state: _Collected) -> None:
    table_id = f"table:{len(state.blocks)}"
    rows: list[list[dict[str, Any]]] = [[]]
    scopes: list[str] = []

    def cells(code: Wikicode, offset: int) -> None:
        for child, child_start, child_end in _wiki_children(code, offset):
            if not isinstance(child, WikiTag):
                continue
            tag = str(child.tag).lower()
            if tag == "tr":
                if rows[-1]:
                    rows.append([])
                if child.contents is not None:
                    cells(child.contents, _contents_start(child, child_start))
            elif tag in {"td", "th"}:
                attrs = {str(a.name): str(a.value or "") for a in child.attributes}
                block = state.block("table_cell", "", state.origin(child_start, child_end))
                caption = str(child).startswith("|+")
                contents = child.contents or Wikicode([])
                contents_start = _contents_start(child, child_start)
                if caption:
                    contents = mwparserfromhell.parse(str(contents).removeprefix("+"))
                    contents_start += 1
                block["text"] = _wiki_inline(
                    contents,
                    contents_start,
                    state,
                    block,
                )
                if caption:
                    block["kind"] = "table_caption"
                    scopes.append(
                        state.context("table_caption", block["text"].strip(), block["origin"])
                    )
                else:
                    rows[-1].append(
                        {
                            "block": block,
                            "rowspan": _span(attrs.get("rowspan", 1)),
                            "colspan": _span(attrs.get("colspan", 1)),
                            "is_header": tag == "th",
                            "scope": attrs.get("scope", ""),
                        }
                    )

    cells(node.contents or Wikicode([]), _contents_start(node, start))
    _table_grid(state, [row for row in rows if row], table_id, tuple(scopes))


@dataclass(frozen=True)
class _HtmlScope:
    contexts: tuple[str, ...]
    navigation: bool
    notice: bool
    exclusive: bool


def _html_scope(tag: Tag, state: _Collected) -> _HtmlScope:
    """The same local DOM scope for inline spans and skipped list descendants."""
    classes = set(str(tag.get("class", "")).lower().translate(str.maketrans("", "", "[]',")).split())
    contexts = []
    def context(kind: str, value: str, attribute: str | None = None) -> None:
        path = f"{state.raw_path}:{_dom_path(tag)}" + (f"/@{attribute}" if attribute else "")
        contexts.append(state.dom_context(kind, value, state.origin(path=path)))
    for attribute, kind in (
        ("data-speaker", "speaker"), ("data-phase", "quest_phase"),
        ("data-quest-phase", "quest_phase"), ("data-edition", "edition"), ("data-version", "edition"),
    ):
        if tag.has_attr(attribute):
            context(kind, str(tag[attribute]), attribute)
    tab_attr = ("title" if "tabbertab" in classes else "data-title" if tag.has_attr("data-title")
                else "aria-label" if tag.get("role") == "tabpanel" else None)
    if tab_attr and tag.has_attr(tab_attr):
        context("tab", str(tag[tab_attr]), tab_attr)
    notice = bool(classes & {"notice", "ambox", "hatnote", "mw-message-box", "warningbox", "versionbox"}) or tag.get("role") == "note"
    if notice:
        context("notice", _html_text(tag))
    return _HtmlScope(tuple(contexts), bool(classes & {"navbox", "navigation", "toc", "mw-navigation"})
                      or tag.name == "nav", notice,
                      bool(tab_attr or tag.has_attr("data-edition") or tag.has_attr("data-version")))


def _html_inline(
    tag: Tag,
    state: _Collected,
    block: dict[str, Any],
    kind: str = "inline",
    normalized_offset: int = 0,
) -> str:
    pieces: list[str] = []
    size = 0
    for child in tag.children:
        if isinstance(child, HtmlComment):
            continue
        if isinstance(child, NavigableString):
            value = str(child)
        elif isinstance(child, Tag):
            if child.name in {"script", "style", "ul", "ol", "dl", "table"}:
                continue
            local = _html_scope(child, state)
            value = (
                "\n"
                if child.name == "br"
                else _html_inline(child, state, block, "navigation" if local.navigation else kind, normalized_offset + size)
            )
            for cid in local.contexts:
                state.edges.append(
                    {"block_id": block["block_id"], "context_id": cid,
                     "start": normalized_offset + size, "stop": normalized_offset + size + len(value)}
                )
            if child.name == "a":
                href = str(child.get("href", ""))
                title, fragment, revision = _target(href)
                link_kind = (
                    "reference"
                    if "reference" in str(child.get("class", "")) or href.startswith("#cite_")
                    else "navigation" if local.navigation else kind
                )
                block["links"].append(
                    {
                        "anchor_text": value,
                        "href": href,
                        "target_title": title,
                        "fragment": fragment,
                        "revision_id": revision,
                        "kind": link_kind,
                        "start": normalized_offset + size,
                        "end": normalized_offset + size + len(value),
                        "origin": state.origin(path=f"{state.raw_path}:{_dom_path(child)}/@href"),
                    }
                )
        else:
            continue
        pieces.append(value)
        size += len(value)
    return "".join(pieces)


def normalize_html(
    text: str, *, identity: SourceIdentity, raw_object_hash: str, raw_path: str = "$"
) -> SourceCaptureV1:
    """Preserve rendered source structure and local, observed DOM context.

    ``raw_path`` names the retained HTML value when it came inside API JSON.
    DOM paths are relative to that value, never offsets into reserialized HTML.
    """
    _verified_identity(identity)
    state = _Collected(raw_object_hash, raw_path, "dom")
    soup = BeautifulSoup(text, "html.parser")
    root = soup.select_one(".mw-parser-output") or soup

    def origin(tag: Tag, attribute: str | None = None) -> dict[str, Any]:
        path = f"{raw_path}:{_dom_path(tag)}"
        return state.origin(path=path + (f"/@{attribute}" if attribute else ""))

    def visit(container: Tag, scopes: tuple[str, ...] = (), navigation: bool = False,
              table: dict[str, Any] | None = None) -> None:
        # This list belongs to this container invocation. A sibling container
        # cannot inherit its notices, labels or speakers.
        notices: list[tuple[str | None, str]] = []
        for child in container.children:
            if isinstance(child, HtmlComment):
                continue
            if isinstance(child, NavigableString) and str(child).strip():
                state.block("paragraph", str(child), origin(container), scopes,
                            **({"table": dict(table)} if table is not None else {}))
                continue
            if not isinstance(child, Tag) or child.name in {"script", "style"}:
                continue
            own = _html_scope(child, state)
            nav = navigation or own.navigation
            if re.fullmatch(r"h[1-6]", child.name):
                anchor_tag = child.find(id=True)
                anchor = child.get("id") or (anchor_tag.get("id") if anchor_tag else None)
                state.heading(
                    int(child.name[1]),
                    _html_text(child),
                    origin(child),
                    str(anchor) if anchor else None,
                )
                active = {h["heading_id"] for h in state.stack}
                notices[:] = [
                    (section, cid)
                    for section, cid in notices
                    if section is None or section in active
                ]
                continue
            local = list(scopes) + [cid for _, cid in notices] + list(own.contexts)
            previous_headings = list(state.stack)
            is_notice = own.notice
            if is_notice:
                cid = own.contexts[-1]
                # Standalone notices label their enclosing section; a notice
                # nested in a tab remains confined to the tab's invocation.
                notices.append((state.stack[-1]["heading_id"] if state.stack else None, cid))
            if child.name == "table":
                html_table(child, tuple(local), nav)
            elif child.name in {"p", "li", "dt", "dd", "blockquote", "pre"} or is_notice:
                kind = (
                    "notice"
                    if is_notice
                    else "reference"
                    if str(child.get("id", "")).startswith("cite_note")
                    else "list_item"
                    if child.name in {"li", "dt", "dd"}
                    else "paragraph"
                )
                block = state.block(kind, "", origin(child), tuple(local))
                if table is not None:
                    block["table"] = dict(table)
                block["text"] = _html_inline(child, state, block, "navigation" if nav else "inline")
                if kind == "list_item":
                    parents = [
                        p
                        for p in child.parents
                        if isinstance(p, Tag) and p.name in {"ul", "ol", "dl"}
                    ]
                    block["list_depth"] = len(parents)
                    block["list_id"] = _dom_path(parents[-1]) if parents else _dom_path(child)
                skipped_lists(child, tuple(local), nav, table)
                if kind == "reference":
                    target = str(child.get("id"))
                    state.references.append(
                        {
                            "reference_id": f"reference:{len(state.references)}",
                            "target": target,
                            "label": block["text"],
                            "note_block_id": block["block_id"],
                            "block_id": block["block_id"],
                            "origin": origin(child),
                        }
                    )
            else:
                if child.name in {
                    "a",
                    "span",
                    "b",
                    "i",
                    "strong",
                    "em",
                    "small",
                    "sup",
                    "sub",
                    "code",
                }:
                    block = state.block("paragraph", "", origin(child), tuple(local))
                    # Retain a standalone link itself as well as links below it.
                    if child.name == "a":
                        block["text"] = _html_inline(child, state, block, "navigation" if nav else "inline")
                        href = str(child.get("href", ""))
                        title, fragment, revision = _target(href)
                        block["links"].append({"anchor_text": block["text"], "href": href,
                            "target_title": title, "fragment": fragment, "revision_id": revision,
                            "kind": "reference" if "reference" in str(child.get("class", "")) or href.startswith("#cite_")
                            else "navigation" if nav else "inline", "start": 0,
                            "end": len(block["text"]), "origin": origin(child, "href")})
                    else:
                        block["text"] = _html_inline(
                            child, state, block, "navigation" if nav else "inline"
                        )
                    if table is not None:
                        block["table"] = dict(table)
                    skipped_lists(child, tuple(local), nav, table)
                else:
                    visit(child, tuple(local), nav, table)
            if own.exclusive:
                # Headings inside exclusive alternatives belong to that
                # alternative. Ordinary MediaWiki heading wrappers still use
                # the document's continuing section stack.
                state.stack[:] = previous_headings

    def skipped_lists(container: Tag, scopes: tuple[str, ...], navigation: bool,
                      table: dict[str, Any] | None = None) -> None:
        """Reopen each skipped list root once without emitting wrapper prose."""
        notices: list[tuple[str | None, str]] = []
        for child in container.children:
            if not isinstance(child, Tag) or child.name in {"script", "style"}:
                continue
            if child.name == "table":
                state.warnings.append("Nested HTML table relationships remain unresolved; retained parent text and raw DOM context.")
                continue  # A nested table cannot inherit the enclosing cell's coordinates.
            own = _html_scope(child, state)
            local = (*scopes, *(cid for _, cid in notices), *own.contexts)
            nav = navigation or own.navigation
            previous_headings = list(state.stack)
            if re.fullmatch(r"h[1-6]", child.name):
                anchor_tag = child.find(id=True)
                anchor = child.get("id") or (anchor_tag.get("id") if anchor_tag else None)
                state.heading(int(child.name[1]), _html_text(child), origin(child), str(anchor) if anchor else None)
                active = {heading["heading_id"] for heading in state.stack}
                notices[:] = [(section, cid) for section, cid in notices if section is None or section in active]
            elif child.name in {"ul", "ol", "dl"}:
                visit(child, local, nav, table)
            else:
                skipped_lists(child, local, nav, table)
            if own.notice:
                notices.append((state.stack[-1]["heading_id"] if state.stack else None, own.contexts[-1]))
            if own.exclusive:
                state.stack[:] = previous_headings

    def html_table(table: Tag, scopes: tuple[str, ...], nav: bool) -> None:
        local = list(scopes)
        caption = table.find("caption", recursive=False)
        if isinstance(caption, Tag):
            own = _html_scope(caption, state)
            caption_scopes = (*scopes, *own.contexts)
            block = state.block("table_caption", "", origin(caption), caption_scopes)
            block["text"] = _html_inline(caption, state, block, "navigation" if nav or own.navigation else "inline")
            local.append(state.dom_context("table_caption", block["text"], origin(caption)))
            previous_headings = list(state.stack)
            skipped_lists(caption, (*caption_scopes, local[-1]), nav or own.navigation)
            state.stack[:] = previous_headings
        rows: list[list[dict[str, Any]]] = []
        for row in table.find_all("tr"):
            if row.find_parent("table") is not table:
                continue
            cells: list[dict[str, Any]] = []
            # A tbody/thead wrapper can qualify its rows just like an ordinary
            # source wrapper qualifies a list. The table itself is already bound.
            row_owners = [row]
            for ancestor in row.parents:
                if ancestor is table:
                    break
                if isinstance(ancestor, Tag):
                    row_owners.append(ancestor)
            row_contexts: list[str] = []
            row_nav = nav
            for owner in reversed(row_owners):
                row_scope = _html_scope(owner, state)
                row_contexts.extend(row_scope.contexts)
                row_nav = row_nav or row_scope.navigation
            for cell in row.find_all(["td", "th"], recursive=False):
                cell_scope = _html_scope(cell, state)
                cell_scopes = (*local, *row_contexts, *cell_scope.contexts)
                cell_nav = row_nav or cell_scope.navigation
                block = state.block("table_cell", "", origin(cell), cell_scopes)
                block["text"] = _html_inline(cell, state, block, "navigation" if cell_nav else "inline")
                descendant_start = len(state.blocks)
                previous_headings = list(state.stack)
                skipped_lists(cell, cell_scopes, cell_nav)
                state.stack[:] = previous_headings
                cells.append(
                    {
                        "block": block,
                        "descendants": list(state.blocks[descendant_start:]),
                        "rowspan": _span(cell.get("rowspan", "1")),
                        "colspan": _span(cell.get("colspan", "1")),
                        "is_header": cell.name == "th",
                        "scope": str(cell.get("scope", "")),
                    }
                )
            rows.append(cells)
        _table_grid(state, rows, f"table:{_dom_path(table)}", tuple(local))
        # Grid resolution supplies row/column/header ownership after all cells
        # are known. Attach that ownership to their already ordered descendants.
        for cells in rows:
            for item in cells:
                block = item["block"]
                contexts = {edge["context_id"] for edge in state.edges
                            if edge["block_id"] == block["block_id"] and "start" not in edge}
                for descendant in item["descendants"]:
                    descendant["table"] = dict(block["table"])
                    existing = {edge["context_id"] for edge in state.edges
                                if edge["block_id"] == descendant["block_id"] and "start" not in edge}
                    for cid in sorted(contexts - existing):
                        state.edges.append({"block_id": descendant["block_id"], "context_id": cid})

    visit(root)
    # Marker occurrences retain their exact href-to-note relation. The note can
    # appear later, and repeated markers deliberately remain distinct records.
    for block in state.blocks:
        for link in block["links"]:
            if link["kind"] == "reference":
                target = link["fragment"] or link["href"]
                state.references.append(
                    {
                        "reference_id": f"reference:{len(state.references)}",
                        "target": target,
                        "label": link["anchor_text"],
                        "origin": link["origin"],
                        "block_id": block["block_id"],
                    }
                )
                cid = state.context("source_reference", target, link["origin"])
                state.edges.append({"block_id": block["block_id"], "context_id": cid})
    return _finish(state, identity, raw=False)


def _verified_identity(identity: SourceIdentity) -> None:
    if identity.page_id is None or identity.revision_id is None:
        raise ValueError("New normalization requires verified numeric page and revision identity")
