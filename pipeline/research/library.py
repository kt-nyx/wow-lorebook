"""A frozen, file-based view of saved sources; no acquisition or editorial policy."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from pipeline.contracts.models import SourcePointer
from pipeline.generate.saved_evidence import SavedEvidence, content_digest

_SEARCH_NOISE = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "with",
    }
)


def _search_words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def _plain(text: str) -> str:
    return re.sub(r"\[\s*(\d+)\s*\]", r"[\1]", " ".join(text.split()))


class SourceLibrary:
    """Keep original coordinates and separate conflicting contextual wrappers.

    Document/evidence/context handles are deterministic across restarts. A context
    handle is readable original context, never a newly invented legacy citation.
    The caller owns which handles have actually been offered to each model role.
    """

    def __init__(self, snapshots: list[dict[str, Any]]) -> None:
        self._documents: dict[str, dict[str, Any]] = {}
        self._rows: dict[str, dict[str, Any]] = {}
        self._libraries: dict[str, SavedEvidence] = {}
        self._records: dict[str, dict[str, Any]] = {}
        self._contexts: dict[str, dict[str, Any]] = {}
        self._units: dict[str, list[dict[str, Any]]] = {}
        self._handle_digests: dict[str, str] = {}
        self._legacy: dict[tuple[str, str, str], list[str]] = {}
        self._unavailable: list[dict[str, Any]] = []
        for original in snapshots:
            row = deepcopy(original)
            wrapper_digest = content_digest(row)
            document_id = self._handle("doc", wrapper_digest)
            if document_id in self._documents:
                continue
            # One resolver per row: a historical locator must never select the
            # last imported wrapper when its categories or ownership differ.
            saved = SavedEvidence([row])
            if not saved.captures:
                self._unavailable.append(
                    {"wrapper_digest": wrapper_digest, "reason": "missing_source_identity"}
                )
                continue
            capture = saved.captures[0]
            self._libraries[document_id] = saved
            self._rows[document_id] = row
            self._legacy.setdefault(
                (str(row["source_id"]), str(row["revision_id"]), capture.digest), []
            ).append(document_id)
            outline = list(
                dict.fromkeys(
                    str(b.get("section_role", ""))
                    for b in row.get("section_blocks", [])
                    if b.get("section_role")
                )
            )
            infobox = row.get("infobox") or {}
            observed_title = infobox.get("_title") if isinstance(infobox, dict) else None
            url_path = urlsplit(str(row["url"])).path
            url_title = (
                unquote(url_path.split("/wiki/", 1)[1]).replace("_", " ")
                if "/wiki/" in url_path
                else ""
            )
            observed_name = isinstance(observed_title, str) and bool(observed_title.strip())
            self._documents[document_id] = {
                "document_id": document_id,
                "page_id": row.get("entity_id"),
                "name": observed_title if observed_name else (url_title or row.get("name")),
                "name_origin": "infobox_title"
                if observed_name
                else ("url_title_unverified" if url_title else "owner_label"),
                "owner_name": row.get("name"),
                "url": row["url"],
                "source_id": row["source_id"],
                "revision_id": row["revision_id"],
                "wrapper_digest": wrapper_digest,
                "capture_digest": capture.digest,
                "source_role": row.get("auxiliary_role") or "primary",
                "outline": outline,
                "raw_context_available": bool(row.get("parse_html")),
                "limitations": [
                    "Original HTML context is restored only for unique matching blocks; "
                    "unparsed wrappers and dependencies may remain."
                    if row.get("parse_html")
                    else "Legacy headings, tabs, speakers and citation dependencies may be incomplete."
                ],
            }
        self.view_digest = content_digest(
            {
                "documents": sorted(h["wrapper_digest"] for h in self._documents.values()),
                "unavailable": sorted(self._unavailable, key=lambda item: item["wrapper_digest"]),
            }
        )
        for document_id in self._documents:
            self._prepare(document_id)

    @property
    def documents(self) -> dict[str, dict[str, Any]]:
        """Return detached headers; caller annotations cannot change this view."""
        return deepcopy(self._documents)

    def has_document(self, document_id: str) -> bool:
        """Check admitted membership without copying unrelated document headers."""
        return document_id in self._documents

    def document_header(self, document_id: str) -> dict[str, Any]:
        """Return one detached header, preserving the full registry's isolation."""
        return deepcopy(self._documents[document_id])

    @classmethod
    def from_view(cls, store: Any, view: Any, *, bindings: Any = None) -> SourceLibrary:
        """Open immutable captures selected by a frozen source view."""
        from pipeline.research.capture_library import CaptureLibrary

        return CaptureLibrary(store, view, bindings=bindings)

    @classmethod
    def from_run(cls, path: str | Path) -> SourceLibrary:
        path = Path(path)
        if path.is_file():
            selected = path
        else:
            candidates = [
                path / "data/ingest/source_snapshots.json",
                path / "data/raw/source_snapshots.ndjson",
                path / "source_snapshots.json",
            ]
            found = next((p for p in candidates if p.is_file()), None)
            if found is None:
                raise ValueError(f"No saved source snapshots at {path}")
            selected = found
        text = selected.read_text(encoding="utf-8")
        rows = (
            [json.loads(line) for line in text.splitlines() if line.strip()]
            if selected.suffix in {".ndjson", ".jsonl"}
            else json.loads(text)
        )
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError("Saved source snapshots must contain a list of rows")
        return cls(rows)

    def _handle(self, prefix: str, digest: str) -> str:
        handle = f"{prefix}-{digest[:12]}"
        existing = self._handle_digests.get(handle)
        if existing is not None and existing != digest:
            raise ValueError("Source handle digest prefix collision")
        self._handle_digests[handle] = digest
        return handle

    def _context(self, doc: str, kind: str, text: str, **extra: Any) -> str:
        record = {"document_id": doc, "kind": kind, "text": text, **extra}
        handle = self._handle("ctx", content_digest(record))
        self._contexts[handle] = {**record, "context_handle": handle}
        return handle

    def _prepare(self, doc: str) -> None:
        row = self._rows[doc]
        # Original structural metadata is selectively readable context, not an
        # inference that every profile or category establishes local membership.
        self._documents[doc]["context_handles"] = [
            self._context(doc, key, json.dumps(row[key], ensure_ascii=False, sort_keys=True))
            for key in ("categories", "infobox", "quest_record")
            if row.get(key)
        ]
        soup = BeautifulSoup(row.get("parse_html") or "", "html.parser")
        # A unique normalized textual match is required; repeated quotations do
        # not acquire whichever heading happens to occur first in the HTML.
        tags: dict[str, list[Tag]] = {}
        for tag in soup.find_all(["p", "li", "td", "th", "dd"]):
            tags.setdefault(_plain(tag.get_text(" ", strip=True)), []).append(tag)
        units = []
        for index, block in enumerate(row.get("section_blocks", [])):
            text = block.get("text", "")
            if not isinstance(text, str) or not text:
                continue
            headings = list(
                dict.fromkeys(
                    str(block[k]) for k in ("parent_section_role", "section_role") if block.get(k)
                )
            )
            contexts: list[str] = []
            matches = tags.get(_plain(text), [])
            if len(matches) == 1:
                tag = matches[0]
                ancestors: list[str] = []
                ancestor_tags: list[Tag] = []
                level = 7
                for heading in tag.find_all_previous(re.compile(r"^h[1-6]$")):
                    current = int(heading.name[1])
                    if current < level:
                        ancestors.insert(0, heading.get_text(" ", strip=True))
                        ancestor_tags.insert(0, heading)
                        level = current
                if ancestors:
                    headings = ancestors
                for parent in [tag, *tag.parents]:
                    if not isinstance(parent, Tag):
                        continue
                    label = parent.get("data-title") or parent.get("data-tab-name")
                    if label:
                        contexts.append(self._context(doc, "tab", str(label)))
                    if parent.name == "table":
                        # Structure and cell content share one paginated stream;
                        # an additional full cells array would bypass the limit.
                        table_lines = []
                        caption = parent.find("caption", recursive=False)
                        if caption:
                            table_lines.append("Caption: " + caption.get_text(" ", strip=True))
                        for row_index, tr in enumerate(parent.find_all("tr")):
                            if tr.find_parent("table") is not parent:
                                continue
                            for cell_index, cell in enumerate(
                                tr.find_all(["th", "td"], recursive=False)
                            ):
                                table_lines.append(
                                    f"Row {row_index}, cell {cell_index}, {cell.name}, "
                                    f"rowspan={cell.get('rowspan', '1')}, "
                                    f"colspan={cell.get('colspan', '1')}: "
                                    + cell.get_text(" ", strip=True)
                                )
                        contexts.append(self._context(doc, "table", "\n".join(table_lines)))
                        break
                if tag.name == "dd":
                    speaker = tag.find_previous_sibling("dt")
                    if speaker:
                        contexts.append(
                            self._context(doc, "speaker", speaker.get_text(" ", strip=True))
                        )
                for link in tag.select('a[href^="#cite_note"]'):
                    target = str(link.get("href", ""))[1:]
                    note = soup.find(id=target)
                    if note:
                        contexts.append(
                            self._context(
                                doc, "footnote", note.get_text(" ", strip=True), origin_id=target
                            )
                        )
                    else:
                        contexts.append(
                            self._context(
                                doc, "missing_footnote", "", origin_id=target, unavailable=True
                            )
                        )
                # Original section notices are context, including noncanonical
                # variant notices. Keep their scope without treating them as facts.
                for notice in tag.find_all_previous(class_=re.compile(r"hatnote|ambox|dablink")):
                    scope = notice.find_previous(re.compile(r"^h[1-6]$"))
                    if scope is not None and not any(
                        scope is ancestor for ancestor in ancestor_tags
                    ):
                        continue
                    contexts.append(self._context(doc, "notice", notice.get_text(" ", strip=True)))
            phase: list[str] = (
                [str(block["section_role"])]
                if any(
                    name in str(block.get("section_role", "")).lower()
                    for name in ("description", "progress", "completion", "objectives")
                )
                else []
            )
            for prior in reversed(row.get("section_blocks", [])[: index + 1]):
                if any(
                    prior.get(key) != block.get(key)
                    for key in (
                        "section_role",
                        "parent_section_role",
                        "heading_path",
                        "section_path",
                    )
                ):
                    break
                if str(prior.get("text", "")).startswith("This section concerns"):
                    phase.insert(0, prior["text"])
            units.append(
                {
                    "block_index": index,
                    "text": text,
                    "headings": headings,
                    "phase": phase,
                    "context_handles": list(dict.fromkeys(contexts)),
                    "raw_match_status": "unique"
                    if len(matches) == 1
                    else ("ambiguous" if matches else "unavailable"),
                }
            )
        if not units and row.get("body"):
            handle = self._context(doc, "legacy_body_without_coordinates", str(row["body"]))
            units.append(
                {
                    "block_index": None,
                    "text": str(row["body"]),
                    "headings": [],
                    "phase": [],
                    "context_handles": [handle],
                    "raw_match_status": "unavailable",
                }
            )
        self._units[doc] = units

    def _issue(self, doc: str, unit: dict[str, Any], left: int, right: int) -> dict[str, Any]:
        text = unit["text"][left:right]
        pointer = None
        status = "context_only"
        if unit["block_index"] is not None:
            capture = self._libraries[doc].captures[0]
            row = self._rows[doc]
            key = (row["source_id"], row["revision_id"], capture.digest)
            status = "ambiguous_legacy_context" if len(self._legacy[key]) > 1 else "resolved"
            if status == "resolved":
                pointer = SourcePointer(
                    source_id=row["source_id"],
                    revision_id=row["revision_id"],
                    locator=f"capture:{capture.digest}/block:{unit['block_index']}:{left}:{right}",
                    excerpt_hash="sha256:" + sha256(text.encode()).hexdigest(),
                )
        record = {
            **unit,
            "document_id": doc,
            "text": text,
            "start": left,
            "end": right,
            "url": self._documents[doc]["url"],
            "pointer": pointer,
            "pointer_status": status,
        }
        evidence_id = self._handle(
            "ev",
            content_digest({"doc": doc, "block": unit["block_index"], "start": left, "end": right}),
        )
        record["evidence_id"] = evidence_id
        self._records[evidence_id] = record
        # Model-facing reads use compact handles. Full pointers stay host-side.
        return deepcopy({key: value for key, value in record.items() if key != "pointer"})

    def read(
        self, document_id: str, selection: Any = None, start: int = 0, max_chars: int = 6000
    ) -> dict[str, Any]:
        if document_id not in self._documents:
            raise ValueError("Unknown source document")
        if start < 0 or max_chars <= 0:
            raise ValueError("Read bounds must be nonnegative with a positive allowance")
        units = self._units[document_id]
        if isinstance(selection, int):
            units = [u for u in units if u["block_index"] == selection]
        elif isinstance(selection, str):
            if selection.startswith("block:"):
                units = [u for u in units if str(u["block_index"]) == selection[6:]]
            else:
                units = [
                    u for u in units if selection.casefold() in " / ".join(u["headings"]).casefold()
                ]
        elif selection is not None:
            raise ValueError("Selection must be a block index, block:N or heading text")
        total = sum(len(u["text"]) for u in units)
        remaining = max_chars
        offset = 0
        result = []
        for unit in units:
            size = len(unit["text"])
            if start >= offset + size:
                offset += size
                continue
            left = max(0, start - offset)
            right = min(size, left + remaining)
            if right > left:
                result.append(self._issue(document_id, unit, left, right))
                remaining -= right - left
            offset += size
            if remaining == 0:
                break
        consumed = max_chars - remaining
        next_start = start + consumed if start + consumed < total else None
        return {
            "document_id": document_id,
            "units": result,
            "next_start": next_start,
            "unread": max(0, total - start - consumed),
            "limitations": self._documents[document_id]["limitations"],
        }

    def read_context(self, handle: str, max_chars: int = 6000, start: int = 0) -> dict[str, Any]:
        if handle not in self._contexts or max_chars <= 0 or start < 0:
            raise ValueError("Unknown context handle or invalid bounds")
        context = self._contexts[handle]
        text = context["text"][start : start + max_chars]
        evidence_id = self._handle(
            "ev", content_digest({"context": handle, "start": start, "text": text})
        )
        record = {
            **context,
            "evidence_id": evidence_id,
            "pointer": None,
            "pointer_status": "context_only",
            "text": text,
            "url": self._documents[context["document_id"]]["url"],
            "headings": [],
            "phase": [],
            "context_handles": [],
        }
        self._records[evidence_id] = record
        unread = max(0, len(context["text"]) - start - len(text))
        return {
            "units": [deepcopy(record)],
            "unread": unread,
            "next_start": start + len(text) if unread else None,
            "note": "Context only; not a public legacy citation."
            + (" Context is truncated; resume with next_start." if unread else ""),
        }

    def record(self, evidence_id: str) -> dict[str, Any]:
        try:
            return deepcopy(self._records[evidence_id])
        except KeyError as exc:
            raise ValueError("Unknown or unread evidence handle") from exc

    def pointer_for(self, evidence_id: str) -> SourcePointer | None:
        pointer = self.record(evidence_id)["pointer"]
        return pointer if isinstance(pointer, SourcePointer) else None

    def resolve(
        self, evidence: str | SourcePointer, *, document_id: str | None = None
    ) -> dict[str, Any]:
        if isinstance(evidence, str):
            return self.record(evidence)
        candidates = []
        for doc, saved in self._libraries.items():
            if document_id is not None and doc != document_id:
                continue
            try:
                resolved = saved.resolve(evidence)
                candidates.append((doc, resolved))
            except ValueError:
                continue
        if not candidates:
            raise ValueError("Source pointer is unavailable in this view")
        if len(candidates) != 1:
            raise ValueError("ambiguous_legacy_context: select an explicit document_id")
        doc, excerpt = candidates[0]
        return {
            "document_id": doc,
            "text": excerpt.text,
            "url": excerpt.url,
            "pointer": evidence,
            "section": excerpt.section,
            "wrapper_digest": self._documents[doc]["wrapper_digest"],
        }

    def validate_evidence(
        self, ids: list[str], allowed_ids: set[str] | None = None
    ) -> list[dict[str, Any]]:
        if allowed_ids is not None and not set(ids).issubset(allowed_ids):
            raise ValueError("Evidence was not offered to this role")
        return [self.record(eid) for eid in ids]

    def source_manifest(self, ids: list[str]) -> list[dict[str, Any]]:
        records = self.validate_evidence(ids)
        result = []
        for record in records:
            pointer = record["pointer"]
            result.append(
                {
                    **record,
                    "pointer": pointer.model_dump(mode="json") if pointer else None,
                    "wrapper_digest": self._documents[record["document_id"]]["wrapper_digest"],
                }
            )
        return result

    def list_links(self, document_id: str) -> list[dict[str, Any]]:
        if document_id not in self._documents:
            raise ValueError("Unknown source document")
        row = self._rows[document_id]
        result = []
        for index, block in enumerate(row.get("section_blocks", [])):
            for link in block.get("links", []):
                href = link.get("href")
                if isinstance(href, str):
                    result.append(
                        {
                            "text": link.get("anchor_text", ""),
                            "url": urljoin(str(row["url"]), href),
                            "block_index": index,
                        }
                    )
        return result

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        raw_words = _search_words(query)
        terms = set(raw_words) - _SEARCH_NOISE
        phrases = {
            " ".join(_search_words(value)) for value in re.findall(r'["“]([^"”]+)["”]', query)
        }
        if (not terms and not phrases) or limit < 1:
            return []
        results = []
        for doc, header in self._documents.items():
            title = " ".join(_search_words(str(header.get("name") or "")))
            exact = bool(title) and (title == " ".join(raw_words) or title in phrases)
            quoted = any(phrase and f" {phrase} " in f" {title} " for phrase in phrases)
            title_hits = len(terms.intersection(_search_words(title)))
            best = None
            best_score = -1
            for unit in self._units[doc]:
                body_hits = len(terms.intersection(_search_words(unit["text"])))
                heading_hits = len(terms.intersection(_search_words(" ".join(unit["headings"]))))
                score = body_hits * 2 + heading_hits
                if score > best_score:
                    best, best_score = unit, score
            if best is None or not (exact or quoted or title_hits or best_score > 0):
                continue
            # A named article must not lose to a navigation list repeating its
            # title. One best passage per document keeps duplicates from using
            # the entire result allowance; every hit still needs an exact read.
            folded = best["text"].casefold()
            first = min((folded.find(term) for term in terms if term in folded), default=0)
            results.append(
                {
                    **header,
                    "block_index": best["block_index"],
                    "snippet": best["text"][max(0, first - 80) : first + 400],
                    "score": (1000 if exact else 300 if quoted else 0)
                    + title_hits * 3
                    + best_score,
                    "exact_title_match": exact,
                    "quoted_title_match": quoted,
                }
            )
        return deepcopy(
            sorted(
                results,
                key=lambda r: (
                    -r["exact_title_match"],
                    -r["quoted_title_match"],
                    -r["score"],
                    r["document_id"],
                ),
            )[:limit]
        )

    def orientation(self, page_id: str, max_chars: int = 16000) -> dict[str, Any]:
        if max_chars < 1:
            raise ValueError("Orientation allowance must be positive")
        own = [doc for doc, h in self._documents.items() if h["page_id"] == page_id]
        primary = [d for d in own if self._documents[d]["source_role"] == "primary"]
        setup = [
            d
            for d in own
            if any(
                t
                in str(self._rows[d].get("auxiliary_role", "")).lower()
                + str(self._rows[d].get("url", "")).lower()
                for t in ("storyline", "guide")
            )
        ]
        selected = list(dict.fromkeys(primary + setup))
        if not selected:
            selected = own[:1]
        # Each root/setup document receives a share before any large root can
        # consume the budget. Source outlines and omissions remain explicit.
        share = max(1, max_chars // max(1, len(selected)))
        reads = []
        for doc in selected:
            guides = list(
                dict.fromkeys(
                    h
                    for u in self._units[doc]
                    for h in u["headings"]
                    if "adventure" in h.lower() and "guide" in h.lower()
                )
            )
            if guides:
                guide_share = max(1, share // 2)
                opening = self.read(doc, max_chars=max(1, share - guide_share))
                opening["selection"] = None
                reads.append(opening)
                # A title can recur; substring selection returns all matching
                # blocks, with unread content explicitly identified per read.
                guide = self.read(doc, selection=guides[0], max_chars=guide_share)
                guide["selection"] = guides[0]
                reads.append(guide)
            else:
                read = self.read(doc, max_chars=share)
                read["selection"] = None
                reads.append(read)
        return {
            "page_id": page_id,
            "documents": [deepcopy(self._documents[d]) for d in selected],
            "units": [u for read in reads for u in read["units"]],
            "unread": [
                {
                    "document_id": r["document_id"],
                    "characters": r["unread"],
                    "selection": r["selection"],
                    "next_start": r["next_start"],
                }
                for r in reads
                if r["unread"]
            ],
            "unoffered_document_count": len(self._documents) - len(selected),
            "note": "Orientation is partial. Use search/read/context handles for material questions.",
        }

    def metadata(self, page_id: str) -> dict[str, Any]:
        candidates = [
            d
            for d, h in self._documents.items()
            if h["page_id"] == page_id and h["source_role"] == "primary"
        ]
        if not candidates:
            raise ValueError("No primary source metadata for requested page")
        values = []
        for doc in candidates:
            row = self._rows[doc]
            infobox = row.get("infobox") or {}
            kind = row.get("entity_type")
            observed = str(infobox.get("Type", infobox.get("type", ""))).strip().lower()
            instance_type = observed if observed in {"dungeon", "raid"} else None
            values.append(
                {
                    "id": page_id,
                    "kind": kind,
                    "name": row.get("name"),
                    "wiki_url": row["url"],
                    "parent_zone_id": row.get("parent_zone_id") or None,
                    "instance_type": instance_type,
                    "parent_continent": "Unknown",
                    "expansion_context": "retail",
                }
            )
        if any(value != values[0] for value in values[1:]):
            raise ValueError("ambiguous_source_metadata")
        return values[0]

    def _metadata_evidence_ids(self, page_id: str) -> list[str]:
        """Additional retained originals supporting host-observed metadata."""
        return []

    def registry_targets(self, page_id: str) -> dict[str, dict[str, Any]]:
        """Expose requested pages and explicit ownership, without guessing cards.

        Auxiliary profile roles do not prove either entity type or local roster
        membership. Such actors remain available through ordinary sourced prose.
        """
        own = self.metadata(page_id)
        page_ids = {page_id}
        if own.get("parent_zone_id"):
            page_ids.add(own["parent_zone_id"])
        for row in self._rows.values():
            if row.get("parent_zone_id") == page_id and row.get("entity_type") == "instance":
                page_ids.add(row["entity_id"])
        result = {}
        for target_id in sorted(page_ids):
            try:
                metadata = self.metadata(target_id)
            except ValueError:
                # Unknown identity/ownership stays unavailable instead of
                # borrowing an unrelated profile's label or type.
                continue
            if metadata["kind"] not in {"zone", "instance"}:
                continue
            doc = next(
                d
                for d, h in self._documents.items()
                if h["page_id"] == target_id and h["source_role"] == "primary"
            )
            units = self.read(doc, selection=0, max_chars=2000)["units"]
            result[target_id] = {
                "id": target_id,
                "name": metadata["name"],
                "wiki_url": metadata["wiki_url"],
                "kind": metadata["kind"],
                "metadata": metadata,
                "parent_zone_id": metadata["parent_zone_id"],
                "instance_type": metadata["instance_type"],
                "evidence_ids": [
                    u["evidence_id"] for u in units if u["pointer_status"] == "resolved"
                ],
            }
            result[target_id]["metadata_evidence_ids"] = list(dict.fromkeys(
                result[target_id]["evidence_ids"] + self._metadata_evidence_ids(target_id)))
        return result

    def manifest(self) -> dict[str, Any]:
        return {
            "schema_version": "saved_source_view.v1",
            "view_digest": self.view_digest,
            "documents": deepcopy(self._documents),
            "unavailable": deepcopy(self._unavailable),
            "ambiguous_legacy_contexts": [
                {
                    "source_id": k[0],
                    "revision_id": k[1],
                    "capture_digest": k[2],
                    "document_ids": sorted(v),
                }
                for k, v in sorted(self._legacy.items())
                if len(v) > 1
            ],
        }
