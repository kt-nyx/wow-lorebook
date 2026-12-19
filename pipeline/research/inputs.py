"""Explicit requested pages over an immutable saved-capture view.

This is ordinary source input, not an editorial brief: it supplies identities,
ownership and source roles, with no selected story or disclosure judgments.
Legacy source-run directories remain the responsibility of their existing loader.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.common.page_catalog import PageCatalog, build_page_catalog
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import (
    CaptureModel,
    CaptureStore,
    Digest,
    SourceView,
    Text,
    canonical_bytes,
)

PageId = Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]


class RequestedCapturePage(CaptureModel):
    """One requested guide and its explicitly chosen primary source."""

    entity_id: PageId
    entity_type: Literal["zone", "instance"]
    parent_zone_id: PageId | None = None
    primary_capture_digest: Digest

    @model_validator(mode="after")
    def zone_has_no_parent(self) -> Self:
        if self.entity_type == "zone" and self.parent_zone_id is not None:
            raise ValueError("A requested zone cannot have a parent zone")
        return self


class CaptureResearchInput(CaptureModel):
    """A small JSON envelope; relative store paths resolve beside this file."""

    schema_version: Literal["capture_research_input.v1"]
    store_path: Text
    source_view_ref: Digest
    bindings: dict[Digest, CaptureBinding]
    requested_pages: Annotated[tuple[RequestedCapturePage, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_requests(self) -> Self:
        ids = [page.entity_id for page in self.requested_pages]
        if len(ids) != len(set(ids)):
            raise ValueError("Requested page IDs must be unique")
        return self


@dataclass(frozen=True)
class LoadedCaptureInput:
    request: CaptureResearchInput
    store: CaptureStore
    view: SourceView
    library: CaptureLibrary
    catalog: PageCatalog
    input_sha256: str

    def source_manifest(self) -> list[dict[str, Any]]:
        """Normal requested-page rows for the existing saved run manifest."""
        return [row for page in self.catalog.pages for row in page.source_rows]

    def provenance(self) -> dict[str, Any]:
        """Hashes bind the original envelope and the exact material it selected."""
        return {
            "schema_version": self.request.schema_version,
            "input_sha256": self.input_sha256,
            "request_digest": sha256(canonical_bytes(self.request)).hexdigest(),
            "source_view_ref": self.view.digest,
            "reader_view_digest": self.library.view_digest,
            "catalog_digest": sha256(canonical_bytes(self.source_manifest())).hexdigest(),
        }


def _catalog(request: CaptureResearchInput, view: SourceView, library: CaptureLibrary) -> PageCatalog:
    requested = {page.entity_id: page for page in request.requested_pages}
    for capture_digest, binding in request.bindings.items():
        if binding.source_role == "primary":
            page = requested.get(binding.project_page_id) if binding.project_page_id is not None else None
            if page is None or page.primary_capture_digest != capture_digest:
                raise ValueError("Primary source binding is not an explicit requested page source")
    rows = []
    for page in request.requested_pages:
        if page.primary_capture_digest not in view.capture_digests:
            raise ValueError("Requested primary capture is outside the selected source view")
        selected_binding = request.bindings.get(page.primary_capture_digest)
        if selected_binding != CaptureBinding(project_page_id=page.entity_id, entity_type=page.entity_type,
                                              source_role="primary", parent_zone_id=page.parent_zone_id):
            raise ValueError("Requested primary source binding conflicts with page type or ownership")
        # Reader metadata comes from the captured canonical identity and fields,
        # never from a title/URL guess or an evaluator's descriptive checklist.
        metadata = library.metadata(page.entity_id)
        header = next(header for header in library.documents.values()
                      if header["capture_digest"] == page.primary_capture_digest)
        rows.append({
            "entity_id": page.entity_id, "entity_type": page.entity_type,
            "parent_zone_id": page.parent_zone_id, "name": metadata["name"],
            "url": metadata["wiki_url"], "source_id": header["source_id"],
            "revision_id": header["revision_id"], "capture_digest": page.primary_capture_digest,
        })
    return build_page_catalog(rows)


def _copy_view(source: CaptureStore, destination: CaptureStore, view: SourceView) -> None:
    """Copy selected verified objects, without scanning/admitting other captures."""
    with source.verification_batch():
        for capture_digest in view.capture_digests:
            capture = source.get_capture(capture_digest)
            for raw_digest in capture.raw_object_refs:
                destination.put_raw(source.get_raw(raw_digest), expected_sha256=raw_digest)
            destination.put_capture(capture)
    destination.put_view(view)


def load_capture_input(path: str | Path, *, destination_store: str | Path | None = None) -> LoadedCaptureInput:
    """Verify normal raw-capture input, optionally retaining it in a run's store.

    No discovery, model or HTTP operation occurs. The existing SourceView and
    CaptureLibrary verify selected captures and raw objects before returning.
    An optional destination should be the run's ``sources/objects`` directory;
    SourceSession can then reopen it with ``base_view`` and ``bindings``.
    """
    path = Path(path).resolve()
    raw = path.read_bytes()
    request = CaptureResearchInput.model_validate_json(raw)
    store_path = Path(request.store_path)
    if not store_path.is_absolute():
        store_path = path.parent / store_path
    store = CaptureStore(store_path.resolve())
    view = store.get_view(request.source_view_ref)
    library = CaptureLibrary(store, view, bindings=request.bindings)
    catalog = _catalog(request, view, library)
    if destination_store is not None:
        destination = CaptureStore(Path(destination_store).resolve())
        if destination.root != store.root:
            _copy_view(store, destination, view)
            store = destination
            library = CaptureLibrary(store, view, bindings=request.bindings)
    return LoadedCaptureInput(request, store, view, library, catalog, sha256(raw).hexdigest())
