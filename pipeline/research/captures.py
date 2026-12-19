"""Retain exact source bytes and immutable, context-preserving source records.

Page identity, article revision, normalized material and acquisition are separate:
two captures may describe one revision, while repeated acquisitions can reuse one
capture. All paths below are owned by full SHA-256 digests, never source titles.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipeline.contracts.models import SourcePointer
from pipeline.generate.saved_evidence import SavedEvidence, content_digest
from pipeline.research.historical_verification import (
    observe_cached_historical_read,
    observe_historical_read,
)

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, Field(min_length=1)]
Nonnegative = Annotated[int, Field(ge=0)]
Positive = Annotated[int, Field(gt=0)]


def canonical_bytes(value: Any) -> bytes:
    """Version-one canonical JSON: exact Unicode, sorted keys, no whitespace."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


class CaptureModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SourceIdentity(CaptureModel):
    wiki_id: Text
    language: Text = "en"
    page_id: Positive | None
    canonical_title: Text
    canonical_url: Text
    revision_id: Positive | None
    revision_timestamp: str | None = None
    revision_sha1: str | None = None
    aliases: tuple[str, ...] = ()
    legacy_source_id: str | None = None
    legacy_revision_id: str | None = None

    @model_validator(mode="after")
    def identity_available(self) -> Self:
        if self.page_id is None and not self.legacy_source_id:
            raise ValueError("Unknown page identity requires a preserved historical source ID")
        if self.revision_id is None and not self.legacy_revision_id:
            raise ValueError("Unknown revision requires a preserved historical revision ID")
        return self

    @property
    def source_id(self) -> str:
        return (
            f"mw:{self.wiki_id}:{self.page_id}"
            if self.page_id is not None
            else str(self.legacy_source_id)
        )

    @property
    def revision_key(self) -> str:
        return f"mw:{self.revision_id}" if self.revision_id else str(self.legacy_revision_id)


class ContextOrigin(CaptureModel):
    """A retained raw body plus a JSON, DOM, XML or literal-text location."""

    raw_sha256: Digest
    locator_kind: Literal["json", "dom", "xml", "wikitext", "legacy_json"]
    locator: Text
    start: Nonnegative | None = None
    stop: Nonnegative | None = None
    normalized_field: str | None = None
    normalized_start: Nonnegative | None = None
    normalized_stop: Nonnegative | None = None
    normalized_sha256: Digest | None = None
    parser_version: str | None = None

    @model_validator(mode="after")
    def valid_spans(self) -> Self:
        for start, stop in ((self.start, self.stop), (self.normalized_start, self.normalized_stop)):
            if (start is None) != (stop is None) or (
                start is not None and stop is not None and stop < start
            ):
                raise ValueError("Origin ranges require ordered start and stop together")
        return self


class SourceRange(CaptureModel):
    target_kind: Literal["block", "field", "context", "heading", "reference", "page"]
    target_id: Text
    start: Nonnegative | None = None
    stop: Nonnegative | None = None

    @model_validator(mode="after")
    def valid_span(self) -> Self:
        if (self.start is None) != (self.stop is None) or (
            self.start is not None and self.stop is not None and self.stop < self.start
        ):
            raise ValueError("Scope ranges require ordered start and stop together")
        return self


class HeadingRecord(CaptureModel):
    id: Text
    parent_id: str | None
    level: Positive
    text: str
    anchor: str | None = None
    order: Nonnegative
    origins: tuple[ContextOrigin, ...] = ()


class LinkRecord(CaptureModel):
    anchor_text: str
    href: str
    target_title: str | None = None
    fragment: str | None = None
    revision_id: int | None = None
    kind: Literal["inline", "navigation", "encounter", "transclusion", "reference", "unknown"] = (
        "unknown"
    )
    start: Nonnegative | None = None
    stop: Nonnegative | None = None
    origins: tuple[ContextOrigin, ...] = ()
    canonical_source_id: str | None = None


class AnnotationRecord(CaptureModel):
    kind: Text
    value: str
    origins: tuple[ContextOrigin, ...] = ()


class TablePosition(CaptureModel):
    table_id: Text
    row: Nonnegative
    column: Nonnegative
    rowspan: Positive = 1
    colspan: Positive = 1
    header_context_ids: tuple[str, ...] = ()


class BlockRecord(CaptureModel):
    id: Text
    index: Nonnegative
    kind: Text
    section_id: str | None = None
    text: str
    links: tuple[LinkRecord, ...] = ()
    annotations: tuple[AnnotationRecord, ...] = ()
    table: TablePosition | None = None
    list_id: str | None = None
    list_depth: Nonnegative | None = None
    origins: tuple[ContextOrigin, ...] = ()


class FieldRecord(CaptureModel):
    id: Text
    group: Text
    name: Text
    text: str
    origins: tuple[ContextOrigin, ...] = ()


class CategoryRecord(CaptureModel):
    value: str
    provenance: Literal["captured_render", "current_query", "literal_wikitext", "legacy_snapshot"]
    origins: tuple[ContextOrigin, ...] = ()


class VersionMarker(CaptureModel):
    id: Text
    value: str
    scope: tuple[SourceRange, ...] = ()
    origins: tuple[ContextOrigin, ...] = ()


class ReferenceRecord(CaptureModel):
    id: Text
    label: str
    text: str
    targets: tuple[str, ...] = ()
    origins: tuple[ContextOrigin, ...] = ()


class ContextRecord(CaptureModel):
    id: Text
    kind: Literal[
        "heading",
        "notice",
        "tab",
        "edition",
        "quest_phase",
        "speaker",
        "table_caption",
        "table_header",
        "source_reference",
        "template",
        "list",
        "legacy_section",
        "other",
    ]
    text: str
    origins: tuple[ContextOrigin, ...] = ()
    scope: tuple[SourceRange, ...] = ()


class ContextEdge(CaptureModel):
    subject: SourceRange
    context_id: Text
    relation: Literal["applies", "citation", "header", "caption", "member", "derived"] = "applies"
    origins: tuple[ContextOrigin, ...] = ()


class SourceCaptureV1(CaptureModel):
    schema_version: Literal["source_capture.v1"] = "source_capture.v1"
    identity: SourceIdentity
    acquisition_format: Literal["rendered_html", "revision_wikitext", "legacy_snapshot"]
    parser_version: Text
    normalization_version: Text = "source_normalization.v1"
    content_status: Literal["complete", "partial", "legacy_context_loss"]
    context_warnings: tuple[str, ...] = ()
    missing_capabilities: tuple[str, ...] = ()
    headings: tuple[HeadingRecord, ...] = ()
    blocks: tuple[BlockRecord, ...] = ()
    fields: tuple[FieldRecord, ...] = ()
    categories: tuple[CategoryRecord, ...] = ()
    version_markers: tuple[VersionMarker, ...] = ()
    references: tuple[ReferenceRecord, ...] = ()
    contexts: tuple[ContextRecord, ...] = ()
    context_edges: tuple[ContextEdge, ...] = ()
    raw_object_refs: tuple[Digest, ...]

    @model_validator(mode="after")
    def consistent_coordinates(self) -> Self:
        if not self.raw_object_refs or len(set(self.raw_object_refs)) != len(self.raw_object_refs):
            raise ValueError("Capture requires unique retained raw objects")
        for group in (
            self.headings,
            self.blocks,
            self.fields,
            self.references,
            self.contexts,
            self.version_markers,
        ):
            if len({item.id for item in group}) != len(group):
                raise ValueError("Capture IDs must be unique within each coordinate namespace")
        if len({b.index for b in self.blocks}) != len(self.blocks):
            raise ValueError("Block indices must be unique")
        headings = {item.id: item for item in self.headings}
        for heading in self.headings:
            seen = {heading.id}
            parent = heading.parent_id
            while parent is not None:
                if parent not in headings or parent in seen:
                    raise ValueError("Heading ancestry must be present and acyclic")
                seen.add(parent)
                parent = headings[parent].parent_id
        for block in self.blocks:
            if block.section_id is not None and block.section_id not in headings:
                raise ValueError("Block section must identify an existing heading")
            for link in block.links:
                if (link.start is None) != (link.stop is None) or (
                    link.start is not None
                    and link.stop is not None
                    and not 0 <= link.start <= link.stop <= len(block.text)
                ):
                    raise ValueError("Link span must belong to its original block")
        contexts = {item.id for item in self.contexts}
        table_headers = {item.id for item in self.contexts if item.kind == "table_header"}
        for block in self.blocks:
            if block.table and not set(block.table.header_context_ids).issubset(table_headers):
                raise ValueError("Table header must identify an existing table-header context")
        for edge in self.context_edges:
            if edge.context_id not in contexts:
                raise ValueError("Context edge target is unavailable")
            self._validate_range(edge.subject)
        scoped_records: tuple[ContextRecord | VersionMarker, ...] = (
            self.contexts + self.version_markers
        )
        for item in scoped_records:
            for scope in item.scope:
                self._validate_range(scope)

        # Origins in every nested record must identify actual retained material.
        def check_origins(value: Any) -> None:
            if isinstance(value, dict):
                if "raw_sha256" in value and value["raw_sha256"] not in self.raw_object_refs:
                    raise ValueError("Origin raw object is not retained by this capture")
                for child in value.values():
                    check_origins(child)
            elif isinstance(value, list):
                for child in value:
                    check_origins(child)

        check_origins(self.model_dump(mode="json"))
        return self

    def _validate_range(self, scope: SourceRange) -> None:
        if scope.target_kind == "page":
            if scope.target_id != "page" or scope.start is not None:
                raise ValueError("Page scope uses the whole-page identifier")
            return
        groups: dict[
            str,
            tuple[BlockRecord | FieldRecord | ContextRecord | HeadingRecord | ReferenceRecord, ...],
        ] = {
            "block": self.blocks,
            "field": self.fields,
            "context": self.contexts,
            "heading": self.headings,
            "reference": self.references,
        }
        record = next((r for r in groups[scope.target_kind] if r.id == scope.target_id), None)
        if record is None:
            raise ValueError("Context scope coordinate is unavailable")
        if scope.stop is not None and scope.stop > len(record.text):
            raise ValueError("Context scope exceeds original normalized text")

    @property
    def digest(self) -> str:
        return sha256(canonical_bytes(self)).hexdigest()


class LegacyResolverEntry(CaptureModel):
    resolver_kind: Literal["legacy_saved_evidence_v1"] = "legacy_saved_evidence_v1"
    source_id: Text
    revision_id: Text
    locator_capture_digest: Digest
    original_file_sha256: Digest
    row_index: Nonnegative
    wrapper_sha256: Digest
    capture_digest: Digest
    canonical_alias: str | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return self.source_id, self.revision_id, self.locator_capture_digest


class SourceView(CaptureModel):
    schema_version: Literal["source_view.v1"] = "source_view.v1"
    capture_digests: tuple[Digest, ...]
    parser_policy_version: Text = "source_reader.v1"
    interpretation_policy_version: Text = "source_interpretation.v1"
    legacy_resolvers: tuple[LegacyResolverEntry, ...] = ()

    @model_validator(mode="after")
    def frozen_membership(self) -> Self:
        if len(set(self.capture_digests)) != len(self.capture_digests):
            raise ValueError("Source view capture membership must be unique")
        keys: set[tuple[str, str, str]] = set()
        for entry in self.legacy_resolvers:
            if entry.key in keys:
                raise ValueError("Source view must explicitly select one legacy wrapper per key")
            if entry.capture_digest not in self.capture_digests:
                raise ValueError("Legacy resolver must select a capture in this view")
            keys.add(entry.key)
        return self

    @property
    def digest(self) -> str:
        return sha256(canonical_bytes(self)).hexdigest()


_CAPTURE_MODEL_CACHE_MAX_ENTRIES = 32
_CAPTURE_MODEL_CACHE_MAX_BYTES = 32 * 1024 * 1024


class CaptureStore:
    """Small immutable file store. Reads verify both bytes and schema after restart."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self._raw_cache: dict[str, bytes] | None = None
        self._capture_cache: dict[str, SourceCaptureV1] | None = None
        self._row_cache: dict[str, list[dict[str, Any]]] | None = None
        self._validated_captures: OrderedDict[str, tuple[int, SourceCaptureV1]] = OrderedDict()
        self._validated_capture_bytes = 0

    @contextmanager
    def verification_batch(self) -> Iterator[None]:
        """Verify each immutable object once within one load, then forget it.

        A legacy view can select many rows from the same archived file. Parsing
        that entire archive for every row made real library loading quadratic.
        The next separate operation rechecks the files; this is no lasting cache.
        """
        outermost = self._raw_cache is None
        if outermost:
            self._raw_cache, self._capture_cache, self._row_cache = {}, {}, {}
        try:
            yield
        finally:
            if outermost:
                self._raw_cache = self._capture_cache = self._row_cache = None

    def _path(self, kind: str, digest: str, suffix: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Expected a full SHA-256 digest")
        return self.root / kind / digest[:2] / f"{digest}{suffix}"

    def _write(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError("Immutable object differs from its expected content")
            return
        descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Hard-link publication is atomic and refuses overwrite on Windows
            # and POSIX, unlike replace(). Both names are on the same volume.
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != data:
                    raise ValueError("Immutable object publication conflict") from None
        finally:
            Path(temporary).unlink(missing_ok=True)

    def put_raw(self, data: bytes, *, expected_sha256: str | None = None) -> str:
        digest = sha256(data).hexdigest()
        if expected_sha256 is not None and expected_sha256 != digest:
            raise ValueError("Raw object hash mismatch")
        self._write(self._path("raw", digest, ".bin"), data)
        if self._raw_cache is not None:
            self._raw_cache[digest] = data
        return digest

    def get_raw(self, digest: str) -> bytes:
        if self._raw_cache is not None and digest in self._raw_cache:
            observe_cached_historical_read(self._path("raw", digest, ".bin"), digest)
            return self._raw_cache[digest]
        path = self._path("raw", digest, ".bin")
        data = path.read_bytes()
        observe_historical_read(path, data)
        if sha256(data).hexdigest() != digest:
            raise ValueError("Retained raw object hash mismatch")
        if self._raw_cache is not None:
            self._raw_cache[digest] = data
        return data

    def put_capture(self, capture: SourceCaptureV1) -> str:
        capture = SourceCaptureV1.model_validate_json(canonical_bytes(capture))
        for digest in capture.raw_object_refs:
            self.get_raw(digest)
        self._write(self._path("captures", capture.digest, ".json"), canonical_bytes(capture))
        if self._capture_cache is not None:
            self._capture_cache[capture.digest] = capture
        return capture.digest

    def get_capture(self, digest: str) -> SourceCaptureV1:
        capture = self._read_capture(digest)
        # Preserve explicit batches' established shared-object cadence. Ordinary
        # callers always receive a defensive copy of the private validated model.
        return capture if self._capture_cache is not None else capture.model_copy(deep=True)

    def _read_capture(self, digest: str) -> SourceCaptureV1:
        """Internal read-only lookup; never expose or mutate the returned model.

        Resolution only returns strings, so it need not deep-copy an entire
        article for each span. All existing file/hash/raw-object checks and
        bounded cache behavior remain here, shared with the public getter.
        """
        if self._capture_cache is not None and digest in self._capture_cache:
            capture = self._capture_cache[digest]
            observe_cached_historical_read(self._path("captures", digest, ".json"), digest)
            for raw in capture.raw_object_refs:
                self.get_raw(raw)
            return self._capture_cache[digest]
        path = self._path("captures", digest, ".json")
        data = path.read_bytes()
        observe_historical_read(path, data)
        ordinary = self._capture_cache is None
        if ordinary and sha256(data).hexdigest() != digest:
            raise ValueError("Retained capture hash mismatch")
        cached = self._validated_captures.get(digest) if ordinary else None
        if cached is None:
            capture = SourceCaptureV1.model_validate_json(data)
            if capture.digest != digest or data != canonical_bytes(capture):
                raise ValueError("Retained capture hash mismatch")
        else:
            capture = cached[1]
        for raw in capture.raw_object_refs:
            self.get_raw(raw)
        if self._capture_cache is not None:
            # Keep explicit batches separate: their exposed models and read
            # cadence must never populate or share the ordinary private cache.
            self._capture_cache[digest] = capture
            return capture
        if cached is not None:
            self._validated_captures.move_to_end(digest)
        elif len(data) <= _CAPTURE_MODEL_CACHE_MAX_BYTES:
            while self._validated_captures and (len(self._validated_captures) >= _CAPTURE_MODEL_CACHE_MAX_ENTRIES
                    or self._validated_capture_bytes + len(data) > _CAPTURE_MODEL_CACHE_MAX_BYTES):
                _, (size, _) = self._validated_captures.popitem(last=False)
                self._validated_capture_bytes -= size
            self._validated_captures[digest] = (len(data), capture)
            self._validated_capture_bytes += len(data)
        return capture

    def capture_digests(self) -> tuple[str, ...]:
        return tuple(sorted(p.stem for p in (self.root / "captures").glob("*/*.json")))

    def put_view(self, view: SourceView) -> str:
        with self.verification_batch():
            view = SourceView.model_validate_json(canonical_bytes(view))
            for digest in view.capture_digests:
                self.get_capture(digest)
            for entry in view.legacy_resolvers:
                self._verify_legacy_entry(entry)
            self._write(self._path("views", view.digest, ".json"), canonical_bytes(view))
            return view.digest

    def get_view(self, digest: str) -> SourceView:
        with self.verification_batch():
            path = self._path("views", digest, ".json")
            data = path.read_bytes()
            observe_historical_read(path, data)
            view = SourceView.model_validate_json(data)
            if view.digest != digest or data != canonical_bytes(view):
                raise ValueError("Retained source view hash mismatch")
            for capture in view.capture_digests:
                self.get_capture(capture)
            for entry in view.legacy_resolvers:
                self._verify_legacy_entry(entry)
            return view

    def _verify_legacy_entry(self, entry: LegacyResolverEntry) -> dict[str, Any]:
        if self._row_cache is not None and entry.original_file_sha256 in self._row_cache:
            observe_cached_historical_read(self._path("raw", entry.original_file_sha256, ".bin"),
                entry.original_file_sha256)
            rows = self._row_cache[entry.original_file_sha256]
        else:
            rows = _legacy_rows(self.get_raw(entry.original_file_sha256))
            if self._row_cache is not None:
                self._row_cache[entry.original_file_sha256] = rows
        if entry.row_index >= len(rows):
            raise ValueError("Original legacy row is unavailable")
        row = rows[entry.row_index]
        if content_digest(row) != entry.wrapper_sha256:
            raise ValueError("Legacy wrapper hash mismatch")
        saved = SavedEvidence([row])
        if (
            not saved.captures
            or (str(row["source_id"]), str(row["revision_id"]), saved.captures[0].digest)
            != entry.key
        ):
            raise ValueError("Legacy pointer identity mismatch")
        capture = self._read_capture(entry.capture_digest)
        if capture.acquisition_format != "legacy_snapshot":
            raise ValueError("Legacy resolver must bind a legacy capture")
        wrapper = next((f.text for f in capture.fields if f.id == "legacy:original_wrapper"), None)
        if (
            wrapper != canonical_bytes(row).decode("utf-8")
            or entry.original_file_sha256 not in capture.raw_object_refs
            or capture.identity.legacy_source_id != entry.source_id
            or capture.identity.legacy_revision_id != entry.revision_id
        ):
            raise ValueError("Legacy resolver capture does not preserve its original wrapper")
        return row

    def resolve(self, pointer: SourcePointer, view: SourceView) -> str:
        match = re.fullmatch(
            r"capture:([a-f0-9]{64})/(block:\d+|field:.+):(\d+):(\d+)", pointer.locator
        )
        if match is None:
            raise ValueError("Expected a capture-owned evidence locator")
        digest, coordinate, left, right = match.groups()
        key = pointer.source_id, pointer.revision_id, digest
        selected = next((e for e in view.legacy_resolvers if e.key == key), None)
        if selected is not None:
            row = self._verify_legacy_entry(selected)
            return SavedEvidence([row]).resolve(pointer).text
        if digest not in view.capture_digests:
            raise ValueError("Evidence capture is not selected in this frozen source view")
        capture = self._read_capture(digest)
        if (capture.identity.source_id, capture.identity.revision_key) != key[:2]:
            raise ValueError("Evidence source or revision identity mismatch")
        if capture.acquisition_format == "legacy_snapshot":
            raise ValueError("Legacy evidence requires its original locator and selected resolver")
        if coordinate.startswith("block:"):
            index = int(coordinate.removeprefix("block:"))
            text = next((b.text for b in capture.blocks if b.index == index), None)
        else:
            text = next((f.text for f in capture.fields if f.id == coordinate[6:]), None)
        if text is None or not 0 <= int(left) < int(right) <= len(text):
            raise ValueError("Evidence span is outside its captured source")
        excerpt = text[int(left) : int(right)]
        if pointer.excerpt_hash != f"sha256:{sha256(excerpt.encode('utf-8')).hexdigest()}":
            raise ValueError("Evidence excerpt does not match its fingerprint")
        return excerpt


def _legacy_rows(data: bytes) -> list[dict[str, Any]]:
    text = data.decode("utf-8-sig")
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Legacy snapshots must contain object rows")
    return rows


class LegacyImport(CaptureModel):
    original_file_sha256: Digest
    entries: tuple[LegacyResolverEntry, ...]
    skipped_row_indices: tuple[int, ...] = ()

    def select(
        self, key: tuple[str, str, str], wrapper_sha256: str | None = None
    ) -> LegacyResolverEntry:
        candidates = [e for e in self.entries if e.key == key]
        if wrapper_sha256 is not None:
            candidates = [e for e in candidates if e.wrapper_sha256 == wrapper_sha256]
        if not candidates:
            raise ValueError("Legacy resolver selection is unavailable")
        if len({e.wrapper_sha256 for e in candidates}) != 1:
            raise ValueError("ambiguous_legacy_context: select an explicit wrapper hash")
        return min(candidates, key=lambda e: (e.original_file_sha256, e.row_index))


def import_legacy_file(path: str | Path, store: CaptureStore) -> LegacyImport:
    """Archive originals without modifying a historical file or its coordinates.

    Legacy captures additionally bind their historical file/row provenance. The
    same archived bytes reimport identically; differently archived originals may
    remain distinct even when their historical text-only locators are equal.
    Newly acquired HTTP times/headers belong only in acquisition receipts.
    """
    with store.verification_batch():
        return _import_legacy_file(path, store)


def _import_legacy_file(path: str | Path, store: CaptureStore) -> LegacyImport:
    data = Path(path).read_bytes()
    raw_sha = store.put_raw(data)
    entries: list[LegacyResolverEntry] = []
    skipped = []
    for index, row in enumerate(_legacy_rows(data)):
        saved = SavedEvidence([row])
        if not saved.captures:
            skipped.append(index)
            continue
        original = saved.captures[0]
        origin = ContextOrigin(
            raw_sha256=raw_sha, locator_kind="legacy_json", locator=f"$[{index}]"
        )
        blocks = tuple(
            BlockRecord(
                id=f"block:{i}",
                index=i,
                kind="legacy",
                text=block["text"],
                links=tuple(
                    LinkRecord(
                        anchor_text=str(link.get("anchor_text") or ""),
                        href=link["href"],
                        origins=(
                            origin.model_copy(
                                update={"locator": f"$[{index}].section_blocks[{i}].links[{j}]"}
                            ),
                        ),
                    )
                    for j, link in enumerate(block.get("links", []))
                    if isinstance(link, dict) and isinstance(link.get("href"), str)
                ),
                origins=(
                    origin.model_copy(update={"locator": f"$[{index}].section_blocks[{i}].text"}),
                ),
            )
            for i, block in enumerate(row.get("section_blocks", []))
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
        contexts = tuple(
            ContextRecord(
                id=f"legacy:{i}:{key}",
                kind="legacy_section",
                text=block[key],
                origins=(
                    origin.model_copy(update={"locator": f"$[{index}].section_blocks[{i}].{key}"}),
                ),
                scope=(SourceRange(target_kind="block", target_id=f"block:{i}"),),
            )
            for i, block in enumerate(row.get("section_blocks", []))
            if isinstance(block, dict) and isinstance(block.get("text"), str)
            for key in ("parent_section_role", "section_role")
            if isinstance(block.get(key), str) and block[key]
        )
        fields = tuple(
            FieldRecord(
                id=f"{group}:{name}",
                group=group,
                name=name,
                text=value,
                origins=(
                    origin.model_copy(
                        update={
                            "locator": f"$[{index}].{group}[{json.dumps(name, ensure_ascii=False)}]"
                        }
                    ),
                ),
            )
            for group in ("infobox", "quest_record")
            for name, value in (row.get(group) or {}).items()
            if isinstance(value, str)
        )
        categories = tuple(
            CategoryRecord(
                value=str(value),
                provenance="legacy_snapshot",
                origins=(origin.model_copy(update={"locator": f"$[{index}].categories[{i}]"}),),
            )
            for i, value in enumerate(row.get("categories", []) or [])
        )
        # Preserve the entire contextual wrapper in a typed field. Categories,
        # ownership and any future legacy metadata therefore affect the digest.
        fields += (
            FieldRecord(
                id="legacy:original_wrapper",
                group="legacy",
                name="original_wrapper",
                text=canonical_bytes(row).decode("utf-8"),
                origins=(origin,),
            ),
        )
        capture = SourceCaptureV1(
            identity=SourceIdentity(
                wiki_id="legacy_unknown",
                page_id=None,
                canonical_title=str(row.get("name") or row["source_id"]),
                canonical_url=str(row["url"]),
                revision_id=None,
                legacy_source_id=str(row["source_id"]),
                legacy_revision_id=str(row["revision_id"]),
            ),
            acquisition_format="legacy_snapshot",
            parser_version="legacy_import.v1",
            content_status="legacy_context_loss",
            context_warnings=(
                "Heading ancestry and template/tab/speaker scopes may be incomplete.",
            )
            + (() if row.get("parse_html") else ("Original rendered HTML is unavailable.",))
            + (
                ("Retained rendered HTML was truncated by the original capture.",)
                if row.get("parse_html_truncated")
                else ()
            ),
            missing_capabilities=("verified_canonical_identity", "complete_context_relations"),
            blocks=blocks,
            fields=fields,
            categories=categories,
            contexts=contexts,
            context_edges=tuple(
                ContextEdge(
                    subject=context.scope[0], context_id=context.id, origins=context.origins
                )
                for context in contexts
            ),
            raw_object_refs=(raw_sha,),
        )
        digest = store.put_capture(capture)
        entries.append(
            LegacyResolverEntry(
                source_id=str(row["source_id"]),
                revision_id=str(row["revision_id"]),
                locator_capture_digest=original.digest,
                original_file_sha256=raw_sha,
                row_index=index,
                wrapper_sha256=content_digest(row),
                capture_digest=digest,
            )
        )
    return LegacyImport(
        original_file_sha256=raw_sha, entries=tuple(entries), skipped_row_indices=tuple(skipped)
    )
