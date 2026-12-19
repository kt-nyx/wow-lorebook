"""Compact model-facing source records without changing retained evidence.

Each document contains consecutive contextual groups, each containing consecutive
passages. Document and context fields apply to their nested passages. Grouping is
strictly adjacent: matching headings later in an article do not move earlier text.
Repeated inline-context labels use a per-document dictionary; each passage keeps
its original distinct scope handle, range and whole-excerpt flag in the declared
column order. All other fields remain on their individual passage, including
unknown extensions. Expanding the wire restores the exact original records.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from copy import deepcopy
from typing import Any

_DOCUMENT_FIELDS = frozenset({
    "document_id", "url", "revision_id", "capture_digest", "wrapper_digest", "content_status",
})
_CONTEXT_FIELDS = frozenset({
    "headings", "heading_ids", "phase", "pointer_status", "raw_match_status",
    "kind", "legacy_match_status", "table",
})
_SPAN_COLUMNS = ["context_definition_index", "context_handle", "start", "end", "covers_excerpt"]
_SPAN_SCOPE_FIELDS = frozenset(_SPAN_COLUMNS[1:])
_DOCUMENT_ENCODING_FIELDS = frozenset({"contexts", "context_definitions", "encoded_context_span_positions"})


def _compact_spans(document: dict[str, Any]) -> bool:
    """Share label text without conflating distinct scope handles or ranges."""
    definitions: list[dict[str, Any]] = []
    indices: dict[str, int] = {}
    positions = []
    for context_index, context in enumerate(document["contexts"]):
        for passage_index, passage in enumerate(context["passages"]):
            spans = passage.get("context_spans")
            if not isinstance(spans, list) or not spans or not all(
                isinstance(span, dict) and _SPAN_SCOPE_FIELDS.issubset(span)
                and isinstance(span["context_handle"], str)
                and type(span["start"]) is int and type(span["end"]) is int
                and type(span["covers_excerpt"]) is bool for span in spans
            ):
                continue
            encoded = []
            for span in spans:
                definition = {key: value for key, value in span.items() if key not in _SPAN_SCOPE_FIELDS}
                key = json.dumps(definition, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if key not in indices:
                    indices[key] = len(definitions)
                    definitions.append(definition)
                encoded.append([indices[key], *(span[field] for field in _SPAN_COLUMNS[1:])])
            passage["context_spans"] = encoded
            positions.append([context_index, passage_index])
    if positions:
        document["context_definitions"] = definitions
        document["encoded_context_span_positions"] = positions
    return bool(positions)


def compact_source_records(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Retain exact record order and values, sharing metadata and context labels.

    Evidence IDs, text, ranges and arbitrary additional fields remain explicit on
    every occurrence. Identical text in different contexts is never deduplicated.
    The returned structure owns its values; it cannot mutate canonical records.
    """
    documents: list[dict[str, Any]] = []
    previous_document: dict[str, Any] | None = None
    previous_context: dict[str, Any] | None = None
    for original in records:
        record = deepcopy(original)
        document = {key: value for key, value in record.items() if key in _DOCUMENT_FIELDS}
        context = {key: value for key, value in record.items() if key in _CONTEXT_FIELDS}
        passage = {key: value for key, value in record.items()
                   if key not in _DOCUMENT_FIELDS | _CONTEXT_FIELDS}
        if document != previous_document:
            documents.append({**document, "contexts": []})
            previous_document = document
            previous_context = None
        contexts = documents[-1]["contexts"]
        if context != previous_context:
            contexts.append({**context, "passages": []})
            previous_context = context
        contexts[-1]["passages"].append(passage)
    encoded = [_compact_spans(document) for document in documents]
    return {"documents": documents, **({"context_span_columns": list(_SPAN_COLUMNS)} if any(encoded) else {})}


def expand_source_records(wire: dict[str, Any]) -> list[dict[str, Any]]:
    """Reconstruct the exact ordered canonical records from compact source data."""
    records: list[dict[str, Any]] = []
    for document in wire["documents"]:
        document_fields = {key: value for key, value in document.items() if key not in _DOCUMENT_ENCODING_FIELDS}
        definitions = document.get("context_definitions", [])
        positions = document.get("encoded_context_span_positions", [])
        if positions and wire.get("context_span_columns") != _SPAN_COLUMNS:
            raise ValueError("Unknown compact context span encoding")
        if (not isinstance(positions, list)
                or any(not isinstance(position, list) or len(position) != 2
                       or any(type(index) is not int or index < 0 for index in position) for position in positions)):
            raise ValueError("Invalid compact context span positions")
        encoded_positions = {tuple(position) for position in positions}
        if len(encoded_positions) != len(positions):
            raise ValueError("Repeated compact context span position")
        found_positions: set[tuple[int, int]] = set()
        for context_index, context in enumerate(document["contexts"]):
            context_fields = {key: value for key, value in context.items() if key != "passages"}
            for passage_index, original in enumerate(context["passages"]):
                passage = deepcopy(original)
                position = (context_index, passage_index)
                if position in encoded_positions:
                    found_positions.add(position)
                    spans = passage.get("context_spans")
                    if not isinstance(spans, list) or not spans:
                        raise ValueError("Missing compact context spans")
                    decoded = []
                    for span in spans:
                        if (not isinstance(span, list) or len(span) != len(_SPAN_COLUMNS)
                                or type(span[0]) is not int or not 0 <= span[0] < len(definitions)
                                or not isinstance(definitions[span[0]], dict)
                                or definitions[span[0]].keys() & _SPAN_SCOPE_FIELDS
                                or not isinstance(span[1], str) or type(span[2]) is not int
                                or type(span[3]) is not int or type(span[4]) is not bool):
                            raise ValueError("Invalid compact context span reference")
                        decoded.append({**definitions[span[0]], **dict(zip(_SPAN_COLUMNS[1:], span[1:], strict=True))})
                    passage["context_spans"] = decoded
                if (document_fields.keys() & context_fields.keys()
                        or document_fields.keys() & passage.keys()
                        or context_fields.keys() & passage.keys()):
                    raise ValueError("Compact source metadata overlaps passage fields")
                records.append(deepcopy({**document_fields, **context_fields, **passage}))
        if found_positions != encoded_positions:
            raise ValueError("Compact context span position does not exist")
    return records
