"""Read a frozen capture collection without losing the scope of source labels.

Only source text becomes searchable prose. A label attached to part of a block
is returned beside that exact span; it cannot silently qualify the whole block.
Detailed raw coordinates remain in the immutable captures, behind local handles.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256
from typing import Any
from urllib.parse import unquote, urlsplit

from pipeline.contracts.models import SourcePointer
from pipeline.generate.saved_evidence import SavedEvidence, content_digest
from pipeline.research.captures import (
    CaptureModel,
    CaptureStore,
    ContextRecord,
    FieldRecord,
    HeadingRecord,
    SourceCaptureV1,
    SourceRange,
    SourceView,
)
from pipeline.research.library import _SEARCH_NOISE, SourceLibrary, _search_words
from pipeline.research.normalization import grouped_reference_label
from pipeline.research.source_links import source_link_url


class CaptureBinding(CaptureModel):
    """Trusted project ownership, separate from facts observed in a wiki page."""

    project_page_id: str | None = None
    source_role: str = "related_lore"
    entity_type: str | None = None
    parent_zone_id: str | None = None


def reader_view_digest(source_view_ref: str, bindings: Mapping[str, Any]) -> str:
    """Hash reader membership and project ownership in the reader hash domain."""
    return content_digest({"schema_version": "capture_reader_view.v1",
                           "source_view_ref": source_view_ref, "bindings": dict(bindings)})


class CaptureLibrary(SourceLibrary):
    def __init__(
        self,
        store: CaptureStore,
        view: SourceView,
        *,
        bindings: Mapping[str, CaptureBinding | dict[str, Any]] | None = None,
    ) -> None:
        super().__init__([])
        # Validation and publication verify all selected objects and any legacy
        # resolver relationships before the first passage can be offered.
        with store.verification_batch():
            store.put_view(view)
            selected_view = store.get_view(view.digest)
            loaded = {digest: store.get_capture(digest) for digest in view.capture_digests}
        self.store = store
        self.source_view = selected_view
        self.source_view_ref = view.digest
        self._captures: dict[str, SourceCaptureV1] = {}
        self._capture_digests: dict[str, str] = {}
        self._bindings: dict[str, CaptureBinding] = {}
        self._field_units: dict[str, dict[str, dict[str, Any]]] = {}
        self._display_name_fields: dict[str, str] = {}
        self._legacy_keys: dict[str, tuple[str, str, str]] = {}
        self._legacy_wrappers: dict[str, str] = {}
        self._selected = {entry.key: entry for entry in view.legacy_resolvers}
        supplied = bindings or {}
        if not set(supplied).issubset(view.capture_digests):
            raise ValueError("Project binding capture is outside the frozen source view")
        for digest in view.capture_digests:
            cap = loaded[digest]
            doc = self._handle("doc", digest)
            self._captures[doc] = cap
            self._capture_digests[doc] = digest
            binding = supplied.get(digest)
            self._bindings[doc] = (
                binding
                if isinstance(binding, CaptureBinding)
                else CaptureBinding.model_validate(binding)
                if binding is not None
                else CaptureBinding()
            )
            self._add_document(doc, cap, binding is not None)
        self.view_digest = reader_view_digest(self.source_view_ref, {
            self._capture_digests[doc]: binding.model_dump(mode="json")
            for doc, binding in self._bindings.items()
        })

    def _add_document(self, doc: str, cap: SourceCaptureV1, bound: bool) -> None:
        binding = self._bindings[doc]
        observed_name = cap.identity.canonical_title
        name_origin = "captured_identity"
        owner_name = None
        if cap.acquisition_format == "legacy_snapshot":
            wrapper = next(f.text for f in cap.fields if f.id == "legacy:original_wrapper")
            row = json.loads(wrapper)
            owner_name = row.get("name")
            observed_title = (row.get("infobox") or {}).get("_title")
            url_path = urlsplit(str(row["url"])).path
            url_title = (unquote(url_path.split("/wiki/", 1)[1]).replace("_", " ")
                         if "/wiki/" in url_path else "")
            if isinstance(observed_title, str) and observed_title.strip():
                observed_name, name_origin = observed_title, "infobox_title"
            else:
                observed_name = url_title or owner_name or cap.identity.canonical_title
                name_origin = "url_title_unverified" if url_title else "owner_label"
            saved = SavedEvidence([row])
            if not saved.captures:
                raise ValueError("Legacy capture has no original pointer identity")
            self._libraries[doc] = saved
            key = str(row["source_id"]), str(row["revision_id"]), saved.captures[0].digest
            self._legacy_keys[doc] = key
            self._legacy_wrappers[doc] = content_digest(row)
            self._legacy.setdefault(key, []).append(doc)
            if not bound:
                binding = CaptureBinding(
                    project_page_id=row.get("entity_id"),
                    source_role=row.get("auxiliary_role") or "primary",
                    entity_type=row.get("entity_type"),
                    parent_zone_id=row.get("parent_zone_id") or None,
                )
                self._bindings[doc] = binding
            self._rows[doc] = deepcopy(row)
        else:
            self._rows[doc] = {}
            names = [field for field in cap.fields
                     if "infobox" in field.group.casefold() and field.name.casefold() == "name"]
            values = {field.text.strip() for field in names}
            # A literal retained value may be a display name; unresolved wiki
            # markup, differing variants and title suffixes establish no alias.
            if len(values) == 1:
                value = next(iter(values))
                if (value and not re.search(r"[\[\]{}<>|\r\n]|''|&(?:#[0-9]+|#x[0-9a-fA-F]+|[A-Za-z]+);", value)
                        and value != cap.identity.canonical_title):
                    observed_name, name_origin = value, "infobox_name"
                    self._display_name_fields[doc] = names[0].id
        # Registry/metadata code only receives explicit host ownership. Its name
        # and URL are observed identity; source fields cannot set project IDs.
        self._rows[doc].update(
            {
                "entity_id": binding.project_page_id,
                "entity_type": binding.entity_type,
                "parent_zone_id": binding.parent_zone_id,
                "auxiliary_role": binding.source_role,
                "name": observed_name if cap.acquisition_format != "legacy_snapshot" else cap.identity.canonical_title,
                "url": cap.identity.canonical_url,
            }
        )
        context_handles: dict[str, str] = {}
        for context in cap.contexts:
            context_handles[context.id] = self._register_context(doc, context)
        references = []
        for ref in cap.references:
            handle = self._handle(
                "ctx", content_digest({"capture": self._capture_digests[doc], "reference": ref.id})
            )
            self._contexts[handle] = self._reference_context(
                doc, ref.id, ref.label, ref.text, ref.targets
            )
            references.append(handle)
        categories = None
        if cap.categories:
            categories = self._context(
                doc,
                "categories",
                json.dumps(
                    [
                        {"value": item.value, "provenance": item.provenance}
                        for item in cap.categories
                    ],
                    ensure_ascii=False,
                ),
            )
        self._documents[doc] = {
            "document_id": doc,
            "page_id": binding.project_page_id,
            "name": observed_name,
            "name_origin": name_origin,
            "owner_name": owner_name,
            "url": cap.identity.canonical_url,
            "source_id": cap.identity.source_id,
            "revision_id": cap.identity.revision_key,
            "capture_digest": self._capture_digests[doc],
            "wrapper_digest": self._capture_digests[doc],
            "source_role": binding.source_role,
            "outline": [h.text for h in cap.headings],
            "content_status": cap.content_status,
            "limitations": list(cap.context_warnings),
            "missing_capabilities": list(cap.missing_capabilities),
            "context_handles": ([categories] if categories else []),
            "reference_handles": references,
            "field_inventory": self._inventory(cap),
            "raw_context_available": True,
        }
        scopes: dict[tuple[str, str], list[tuple[str, SourceRange]]] = {}
        for edge in cap.context_edges:
            scopes.setdefault((edge.subject.target_kind, edge.subject.target_id), []).append(
                (edge.context_id, edge.subject)
            )
        # Some producers record the relation on the context side only. Reusing
        # both sides is safe because issuance deduplicates identical spans.
        for context in cap.contexts:
            for scope in context.scope:
                scopes.setdefault((scope.target_kind, scope.target_id), []).append(
                    (context.id, scope)
                )
        page_scopes = scopes.get(("page", "page"), [])
        headings = {h.id: h for h in cap.headings}
        legacy_labels: dict[str, list[str]] = {}
        if cap.acquisition_format == "legacy_snapshot":
            # Historical imports retain these two original labels even when a
            # complete heading tree is unavailable. Keep their known discovery
            # value without manufacturing missing intermediate ancestry/IDs.
            for context in cap.contexts:
                if context.kind == "legacy_section":
                    for scope in context.scope:
                        if scope.target_kind == "block" and scope.start is None:
                            legacy_labels.setdefault(scope.target_id, []).append(context.text)
        units: list[dict[str, Any]] = []
        for block in cap.blocks:
            ancestry: list[HeadingRecord] = []
            current = block.section_id
            while current is not None:
                ancestry.insert(0, headings[current])
                current = headings[current].parent_id
            relevant = list(page_scopes) + scopes.get(("block", block.id), [])
            for heading in ancestry:
                relevant += [
                    item
                    for item in scopes.get(("heading", heading.id), [])
                    if item[1].start is None
                ]
            units.append(
                {
                    "block_index": block.index,
                    "block_id": block.id,
                    "text": block.text,
                    "headings": list(dict.fromkeys(legacy_labels.get(block.id, [])))
                    if cap.acquisition_format == "legacy_snapshot" else [h.text for h in ancestry],
                    "heading_ids": [h.id for h in ancestry],
                    "kind": block.kind,
                    "phase": [],
                    "context_handles": [],
                    "raw_match_status": "retained_capture",
                    "_coordinate": f"block:{block.index}",
                    "_scopes": relevant,
                    "_context_handles": context_handles,
                    "table": block.table.model_dump(mode="json") if block.table else None,
                }
            )
        self._units[doc] = units
        if cap.acquisition_format == "legacy_snapshot":
            self._documents[doc]["outline"] = list(dict.fromkeys(label for unit in units for label in unit["headings"]))
            self._documents[doc]["outline_provenance"] = "retained_legacy_section_labels; full ancestry unavailable"
        units_by_id = {unit["block_id"]: unit for unit in units}

        def field_parent(field: FieldRecord) -> tuple[str, dict[str, Any] | None]:
            # A separately read value retains its enclosing source section only
            # when original coordinates prove that relationship. Matching text
            # or the nearest heading would incorrectly qualify repeated fields.
            parents: set[str] = set()
            if not field.origins:
                return "unavailable", None
            for origin in field.origins:
                if origin.start is None or origin.stop is None:
                    return "unavailable", None
                containing = {
                    block.id for block in cap.blocks for outer in block.origins
                    if (outer.raw_sha256, outer.locator_kind, outer.locator)
                    == (origin.raw_sha256, origin.locator_kind, origin.locator)
                    and outer.start is not None and outer.stop is not None
                    and outer.start <= origin.start <= origin.stop <= outer.stop
                }
                if not containing:
                    return "unavailable", None
                if len(containing) != 1:
                    return "ambiguous", None
                parents.update(containing)
            if len(parents) != 1:
                return "ambiguous", None
            return "resolved", units_by_id[next(iter(parents))]

        field_units = {}
        for field in cap.fields:
            if field.id == "legacy:original_wrapper":
                continue
            parent_status, parent = field_parent(field)
            inherited = []
            if parent is not None:
                # Direct field edges already preserve partial-block contexts
                # with their field-relative bounds. Only whole-parent scopes
                # can be safely forwarded without a new coordinate transform.
                inherited = [(context_id, SourceRange(target_kind="field", target_id=field.id))
                             for context_id, scope in parent["_scopes"]
                             if scope.start is None or (scope.start == 0 and scope.stop == len(parent["text"]))]
            field_units[field.id] = {
                "block_index": None,
                "block_id": None,
                "field_id": field.id,
                "field_group": field.group,
                "field_name": field.name,
                "text": field.text,
                "headings": list(parent["headings"]) if parent is not None else [],
                "heading_ids": list(parent["heading_ids"]) if parent is not None else [],
                "parent_context_status": parent_status,
                "parent_block_id": parent["block_id"] if parent is not None else None,
                "phase": [],
                "kind": "field",
                "context_handles": [],
                "raw_match_status": "retained_capture",
                "_coordinate": f"field:{field.id}",
                "_scopes": list(page_scopes) + scopes.get(("field", field.id), []) + inherited,
                "_context_handles": context_handles,
            }
        self._field_units[doc] = field_units

    @staticmethod
    def _inventory(cap: SourceCaptureV1, start: int = 0, limit: int = 20) -> dict[str, Any]:
        fields = [field for field in cap.fields if field.id != "legacy:original_wrapper"]
        end = min(len(fields), start + limit)
        return {
            "items": [
                {"id": field.id, "group": field.group, "name": field.name}
                for field in fields[start:end]
            ],
            "total": len(fields),
            "next_start": end if end < len(fields) else None,
            "result_complete": end >= len(fields),
        }

    def field_inventory(self, document_id: str, start: int = 0, limit: int = 20) -> dict[str, Any]:
        """Offer field names without indexing their values as narrative prose."""
        if document_id not in self._captures or start < 0 or not 1 <= limit <= 50:
            raise ValueError("Unknown source document or invalid field inventory bounds")
        return self._inventory(self._captures[document_id], start, limit)

    def _reference_context(
        self, doc: str, identifier: str, label: str, text: str, targets: tuple[str, ...]
    ) -> dict[str, Any]:
        cap = self._captures[doc]
        blocks = [block for block in cap.blocks if block.id in targets]
        grouped_label = next((value for target in targets
                              if (value := grouped_reference_label(cap, target)) is not None), None)
        if grouped_label is not None:
            label = grouped_label
            if not blocks:
                # Do not turn an unresolved selector or a conflicting body's
                # occurrence label into apparently original note prose.
                text = "Reference definition is unresolved; inspect the retained source and normalization limitations."
        return {
            "document_id": doc,
            "kind": "source_reference",
            "capture_context_id": identifier,
            "label": label,
            "text": "\n".join(b.text for b in blocks) or text,
            "block_ids": [b.id for b in blocks],
            "targets": list(targets),
            "links": [
                {
                    "text": link.anchor_text,
                    "url": source_link_url(cap.identity, cap.acquisition_format, link),
                    "kind": link.kind,
                }
                for block in blocks
                for link in block.links
            ],
            "unavailable": not blocks,
        }

    def _register_context(self, doc: str, context: ContextRecord) -> str:
        cap = self._captures[doc]
        handle = self._handle("ctx", content_digest({"capture": self._capture_digests[doc], "context": context.id}))
        record: dict[str, Any] = {
            "document_id": doc,
            "kind": context.kind,
            "text": context.text,
            "capture_context_id": context.id,
            "block_ids": list(
                dict.fromkeys(s.target_id for s in context.scope if s.target_kind == "block")
            ),
        }
        record["block_ids"] = list(
            dict.fromkeys(
                [
                    *record["block_ids"],
                    *(
                        edge.subject.target_id
                        for edge in cap.context_edges
                        if edge.context_id == context.id and edge.subject.target_kind == "block"
                    ),
                ]
            )
        )
        if context.kind == "source_reference":
            refs = [ref for ref in cap.references if context.text in ref.targets]
            targets = tuple(dict.fromkeys(target for ref in refs for target in ref.targets))
            record = self._reference_context(doc, context.id, context.text, context.text, targets)
        self._contexts[handle] = record
        return handle

    def _issue(self, doc: str, unit: dict[str, Any], left: int, right: int) -> dict[str, Any]:
        cap = self._captures[doc]
        text = unit["text"][left:right]
        pointer = None
        status = "resolved"
        source, revision, digest = cap.identity.source_id, cap.identity.revision_key, self._capture_digests[doc]
        if cap.acquisition_format == "legacy_snapshot":
            key = self._legacy_keys[doc]
            selected = self._selected.get(key)
            if selected is None or selected.capture_digest != self._capture_digests[doc]:
                status = (
                    "ambiguous_legacy_context"
                    if len({self._legacy_wrappers[d] for d in self._legacy[key]}) > 1
                    else "context_only"
                )
            source, revision, digest = key
        if status == "resolved":
            pointer = SourcePointer(
                source_id=source,
                revision_id=revision,
                locator=f"capture:{digest}/{unit['_coordinate']}:{left}:{right}",
                excerpt_hash="sha256:" + sha256(text.encode("utf-8")).hexdigest(),
            )
            self.store.resolve(pointer, self.source_view)
        spans = []
        phase = []
        seen = set()
        context_by_id = {context.id: context for context in cap.contexts}
        for context_id, scope in unit["_scopes"]:
            start = scope.start if scope.start is not None else 0
            stop = scope.stop if scope.stop is not None else len(unit["text"])
            low, high = max(left, start), min(right, stop)
            if low >= high or (context_id, low, high) in seen:
                continue
            seen.add((context_id, low, high))
            context = context_by_id[context_id]
            handle = unit["_context_handles"][context_id]
            spans.append(
                {
                    "context_handle": handle,
                    "kind": context.kind,
                    "text": context.text[:240],
                    "text_truncated": len(context.text) > 240,
                    "start": low - left,
                    "end": high - left,
                    "covers_excerpt": low == left and high == right,
                }
            )
            if (
                low == left
                and high == right
                and len(context.text) <= 240
                and context.kind in {"notice", "tab", "edition", "quest_phase", "speaker"}
            ):
                phase.append(context.text)
        record = {
            **{k: deepcopy(v) for k, v in unit.items() if not k.startswith("_")},
            "document_id": doc,
            "text": text,
            "start": left,
            "end": right,
            "url": cap.identity.canonical_url,
            "pointer": pointer,
            "pointer_status": status,
            "phase": list(dict.fromkeys(phase)),
            "context_spans": spans,
            "context_handles": list(dict.fromkeys(span["context_handle"] for span in spans)),
            "content_status": cap.content_status,
        }
        if cap.acquisition_format == "legacy_snapshot" and unit.get("field_group") == "quest_record":
            record["source_provenance"] = "legacy_derived_parser_observation"
            record["provenance_warning"] = (
                "This is an archived parser-derived quest record, not a literal wiki statement. "
                "Its original parse tree and derivation are not retained; unknown faction may have defaulted to shared. "
                "Use it as a research lead/corroboration, and read retained original prose, infobox or fresh source fields "
                "before asserting faction, entry or chain membership. The pointer verifies the archived value only."
            )
        evidence_id = self._handle(
            "ev",
            content_digest(
                {
                    "reader_view": self.view_digest,
                    "doc": doc,
                    "coordinate": unit["_coordinate"],
                    "start": left,
                    "end": right,
                }
            ),
        )
        record["evidence_id"] = evidence_id
        self._records[evidence_id] = record
        return deepcopy({k: v for k, v in record.items() if k != "pointer"})

    def read(
        self, document_id: str, selection: Any = None, start: int = 0, max_chars: int = 6000
    ) -> dict[str, Any]:
        # A coherent read may cite many blocks from the same archived file.
        # Verify that immutable file once for this read, not once per block.
        with self.store.verification_batch():
            return self._read_capture(document_id, selection, start, max_chars)

    def orientation(self, page_id: str, max_chars: int = 16000) -> dict[str, Any]:
        with self.store.verification_batch():
            return super().orientation(page_id, max_chars)

    def _read_capture(
        self, document_id: str, selection: Any, start: int, max_chars: int
    ) -> dict[str, Any]:
        if document_id not in self._documents:
            raise ValueError("Unknown source document")
        if start < 0 or max_chars <= 0:
            raise ValueError("Read bounds must be nonnegative with a positive allowance")
        if isinstance(selection, str) and selection.startswith("field:"):
            field = self._field_units[document_id].get(selection[6:])
            if field is None:
                raise ValueError("Unknown or internal source field")
            return self._read_units(document_id, [field], start, max_chars)
        if isinstance(selection, str) and any(
            selection in unit["heading_ids"] for unit in self._units[document_id]
        ):
            units = [unit for unit in self._units[document_id] if selection in unit["heading_ids"]]
            return self._read_units(document_id, units, start, max_chars)
        if isinstance(selection, str) and any(
            selection == unit["block_id"] for unit in self._units[document_id]
        ):
            units = [unit for unit in self._units[document_id] if selection == unit["block_id"]]
            return self._read_units(document_id, units, start, max_chars)
        result = super().read(document_id, selection, start, max_chars)
        result["content_status"] = self._captures[document_id].content_status
        result["missing_capabilities"] = list(self._captures[document_id].missing_capabilities)
        result["field_inventory"] = self.field_inventory(document_id)
        return result

    def _read_units(
        self, doc: str, units: list[dict[str, Any]], start: int, max_chars: int
    ) -> dict[str, Any]:
        result = []
        remaining = max_chars
        offset = 0
        for unit in units:
            size = len(unit["text"])
            if start < offset + size:
                left = max(0, start - offset)
                right = min(size, left + remaining)
                if right > left:
                    result.append(self._issue(doc, unit, left, right))
                    remaining -= right - left
            offset += size
            if remaining == 0:
                break
        total = sum(len(unit["text"]) for unit in units)
        consumed = max_chars - remaining
        unread = max(0, total - start - consumed)
        return {
            "document_id": doc,
            "units": result,
            "next_start": start + consumed if unread else None,
            "unread": unread,
            "limitations": self._documents[doc]["limitations"],
            "content_status": self._captures[doc].content_status,
            "missing_capabilities": list(self._captures[doc].missing_capabilities),
            "field_inventory": self.field_inventory(doc),
        }

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        if limit < 1:
            return []
        results = super().search(query, max(limit, len(self._documents)))
        raw_words = _search_words(query)
        terms = set(raw_words) - _SEARCH_NOISE
        phrases = {
            " ".join(_search_words(value)) for value in re.findall(r'["“]([^"”]+)["”]', query)
        }
        if not terms and not phrases:
            return []
        for doc, header in self._documents.items():
            if any(unit["text"] for unit in self._units[doc]) or not self._field_units[doc]:
                continue
            title = " ".join(_search_words(header["name"]))
            exact = bool(title) and (title == " ".join(raw_words) or title in phrases)
            quoted = any(phrase and f" {phrase} " in f" {title} " for phrase in phrases)
            title_hits = len(terms.intersection(_search_words(title)))
            if exact or quoted or title_hits:
                results.append(
                    {
                        **deepcopy(header),
                        "block_index": None,
                        "snippet": "",
                        "field_only": True,
                        "score": (1000 if exact else 300 if quoted else 0) + title_hits * 3,
                        "exact_title_match": exact,
                        "quoted_title_match": quoted,
                    }
                )
        return sorted(
            results,
            key=lambda item: (
                -item["exact_title_match"],
                -item["quoted_title_match"],
                -item["score"],
                item["document_id"],
            ),
        )[:limit]

    def read_context(self, handle: str, max_chars: int = 6000, start: int = 0) -> dict[str, Any]:
        if handle not in self._contexts or start < 0 or max_chars <= 0:
            raise ValueError("Unknown context handle or invalid bounds")
        context = self._contexts[handle]
        text = context["text"][start : start + max_chars]
        evidence_id = self._handle(
            "ev",
            content_digest(
                {"reader_view": self.view_digest, "context": handle, "start": start, "text": text}
            ),
        )
        record = {
            "document_id": context["document_id"],
            "context_handle": handle,
            "kind": context["kind"],
            "text": text,
            "evidence_id": evidence_id,
            "start": start,
            "end": start + len(text),
            "pointer": None,
            "pointer_status": "context_only",
            "context_handles": [],
            "phase": [],
            "headings": [],
            "block_ids": context.get("block_ids", [])[:12],
            "block_count": len(context.get("block_ids", [])),
            "member_list_complete": len(context.get("block_ids", [])) <= 12,
            "targets": context.get("targets", []),
            "links": deepcopy(context.get("links", [])[:20]),
            "links_complete": len(context.get("links", [])) <= 20,
            "unavailable": context.get("unavailable", False),
            "url": self._documents[context["document_id"]]["url"],
        }
        if context["kind"] == "source_reference" and any(
            grouped_reference_label(self._captures[context["document_id"]], target) is not None
            for target in context.get("targets", [])
        ):
            record["label"] = context["label"]
        self._records[evidence_id] = record
        unread = max(0, len(context["text"]) - start - len(text))
        return {
            "units": [deepcopy({k: v for k, v in record.items() if k != "pointer"})],
            "unread": unread,
            "next_start": start + len(text) if unread else None,
            "note": "Original saved context; open its block IDs for an exact source passage.",
        }

    def resolve(
        self, evidence: str | SourcePointer, *, document_id: str | None = None
    ) -> dict[str, Any]:
        if isinstance(evidence, str):
            record = self.record(evidence)
            if document_id is not None and record["document_id"] != document_id:
                raise ValueError("Evidence handle belongs to another document")
            return record
        match = re.fullmatch(r"capture:([a-f0-9]{64})/(.+):(\d+):(\d+)", evidence.locator)
        if match is None:
            raise ValueError("Expected a capture-owned evidence locator")
        digest = match[1]
        key = evidence.source_id, evidence.revision_id, digest
        selected = self._selected.get(key)
        if key in self._legacy and selected is None:
            if len({self._legacy_wrappers[d] for d in self._legacy[key]}) > 1:
                raise ValueError(
                    "ambiguous_legacy_context: select a wrapper in the frozen source view"
                )
            raise ValueError(
                "Legacy context is not selected for citation in this frozen source view"
            )
        text = self.store.resolve(evidence, self.source_view)
        target = selected.capture_digest if selected else digest
        doc = next((doc for doc, capture_digest in self._capture_digests.items() if capture_digest == target), None)
        if doc is None or (document_id is not None and document_id != doc):
            raise ValueError("Source pointer is unavailable in this selected document")
        return {
            "document_id": doc,
            "text": text,
            "url": self._documents[doc]["url"],
            "pointer": evidence,
            "wrapper_digest": target,
        }

    def list_links(self, document_id: str) -> list[dict[str, Any]]:
        if document_id not in self._captures:
            raise ValueError("Unknown source document")
        cap = self._captures[document_id]
        return [
            {
                **link.model_dump(mode="json"),
                "text": link.anchor_text,
                "url": source_link_url(cap.identity, cap.acquisition_format, link),
                "block_index": block.index,
                "block_id": block.id,
            }
            for block in cap.blocks
            for link in block.links
        ]

    def metadata(self, page_id: str) -> dict[str, Any]:
        values = []
        for doc, cap in self._captures.items():
            binding = self._bindings[doc]
            if binding.project_page_id != page_id or binding.source_role != "primary":
                continue
            if cap.acquisition_format == "legacy_snapshot":
                selected = self._selected.get(self._legacy_keys[doc])
                if selected is None or selected.capture_digest != self._capture_digests[doc]:
                    continue
            observed_types = {
                field.text.strip().casefold()
                for field in cap.fields
                if "infobox" in field.group.casefold() and field.name.casefold() == "type"
            }
            if cap.acquisition_format == "legacy_snapshot":
                infobox = self._rows[doc].get("infobox") or {}
                observed_types.update(
                    str(v).strip().casefold() for k, v in infobox.items() if k.casefold() == "type"
                )
            instance_type = next(iter(observed_types)) if len(observed_types) == 1 else None
            values.append(
                {
                    "id": page_id,
                    "kind": binding.entity_type,
                    "name": self._documents[doc]["name"] if cap.acquisition_format != "legacy_snapshot" else cap.identity.canonical_title,
                    "wiki_url": cap.identity.canonical_url,
                    "parent_zone_id": binding.parent_zone_id,
                    "instance_type": instance_type
                    if instance_type in {"dungeon", "raid"}
                    else None,
                    "parent_continent": "Unknown",
                    "expansion_context": "retail",
                }
            )
        if not values:
            raise ValueError("No primary source metadata for requested page")
        if any(value != values[0] for value in values[1:]):
            raise ValueError("ambiguous_source_metadata")
        return values[0]

    def _metadata_evidence_ids(self, page_id: str) -> list[str]:
        """Offer the exact original field behind a differing display alias."""
        evidence = []
        with self.store.verification_batch():
            for doc, field_id in self._display_name_fields.items():
                binding = self._bindings[doc]
                if binding.project_page_id == page_id and binding.source_role == "primary":
                    unit = self._field_units[doc][field_id]
                    issued = self._issue(doc, unit, 0, len(unit["text"]))
                    if issued["pointer_status"] == "resolved":
                        evidence.append(issued["evidence_id"])
        return evidence

    def manifest(self) -> dict[str, Any]:
        return {
            "schema_version": "capture_reader_view.v1",
            "view_digest": self.view_digest,
            "source_view_ref": self.source_view_ref,
            "documents": self.documents,
            "bindings": {
                self._capture_digests[doc]: binding.model_dump(mode="json")
                for doc, binding in self._bindings.items()
            },
            "legacy_selections": [
                entry.model_dump(mode="json") for entry in self._selected.values()
            ],
            "ambiguous_legacy_contexts": [
                {
                    "source_id": key[0],
                    "revision_id": key[1],
                    "capture_digest": key[2],
                    "document_ids": sorted(docs),
                }
                for key, docs in sorted(self._legacy.items())
                if len({self._legacy_wrappers[d] for d in docs}) > 1 and key not in self._selected
            ],
        }
