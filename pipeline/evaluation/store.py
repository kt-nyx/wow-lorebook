"""Small create-only review store with confined, byte-checked file references."""

from __future__ import annotations

import os
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import TypeVar

from pipeline.evaluation.models import (
    AnnotationRecord,
    ArchiveRoot,
    ArtifactRef,
    CaseRecord,
    CollectionRecord,
    ReviewModel,
    ReviewResult,
    Visibility,
    record_digest,
)
from pipeline.research.captures import canonical_bytes

Record = TypeVar("Record", bound=ReviewModel)


def validate_roots(output_root: str | Path, archive_paths: list[str | Path]) -> None:
    output = Path(output_root).resolve()
    for candidate in archive_paths:
        archive = Path(candidate).resolve()
        if output.is_relative_to(archive) or archive.is_relative_to(output):
            raise ValueError("Output collection and input archive must not overlap")


def create_only(path: Path, data: bytes) -> None:
    """Publish atomically without replacing an earlier record, even on races."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError("Create-only record differs from existing bytes")
        return
    descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError("Create-only record publication conflict") from None
    finally:
        Path(temporary).unlink(missing_ok=True)


class CaseStore:
    """All data is restricted by default. Public reporting uses a separate whitelist."""

    def __init__(self, output_root: str | Path, *, archives: list[ArchiveRoot] | tuple[ArchiveRoot, ...] = ()) -> None:
        validate_roots(output_root, [archive.path for archive in archives])
        self.root = Path(output_root).resolve()
        self.archives = tuple(archives)
        if len({archive.root_id for archive in archives}) != len(archives):
            raise ValueError("Duplicate archive root identity")
        if any(archive.root_id == "collection" for archive in archives):
            raise ValueError("Archive identity 'collection' is reserved")
        self.roots = {archive.root_id: Path(archive.path).resolve() for archive in archives}
        self.roots["collection"] = self.root

    def _confined(self, root_id: str, relative: str) -> Path:
        if root_id not in self.roots:
            raise ValueError("Unknown artifact root")
        # Validate even internal caller-supplied paths with the same contract.
        ArtifactRef(root_id=root_id, path=relative, sha256="0" * 64)
        root = self.roots[root_id]
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Artifact resolves outside its declared root")
        return path

    def artifact_ref(self, root_id: str, path: str | Path, *, visibility: Visibility = "restricted") -> ArtifactRef:
        root = self.roots.get(root_id)
        if root is None:
            raise ValueError("Unknown artifact root")
        candidate = Path(path)
        if candidate.is_absolute():
            try:
                relative = candidate.relative_to(root).as_posix()
            except ValueError:
                raise ValueError("Artifact path is outside its declared root") from None
        else:
            relative = candidate.as_posix()
        resolved = self._confined(root_id, relative)
        return ArtifactRef(root_id=root_id, path=relative,
                           sha256=sha256(resolved.read_bytes()).hexdigest(), visibility=visibility)

    def read_artifact(self, reference: ArtifactRef) -> bytes:
        data = self._confined(reference.root_id, reference.path).read_bytes()
        if sha256(data).hexdigest() != reference.sha256:
            raise ValueError("Artifact raw byte hash mismatch")
        return data

    def _record_path(self, group: str, identity: str) -> Path:
        name = sha256(identity.encode("utf-8")).hexdigest()
        return self._confined("collection", f"{group}/{name}.json")

    def _put(self, group: str, identity: str, record: ReviewModel) -> Path:
        # Revalidate to catch even caller-created model_copy updates/nested mutation.
        checked = type(record).model_validate_json(canonical_bytes(record))
        path = self._record_path(group, identity)
        create_only(path, canonical_bytes(checked))
        return path

    def _get(self, group: str, identity: str, model: type[Record]) -> Record:
        data = self._record_path(group, identity).read_bytes()
        record = model.model_validate_json(data)
        if data != canonical_bytes(record):
            raise ValueError("Stored record is not canonical")
        field = {"cases": "case_id", "collections": "collection_id", "results": "result_id", "annotations": "annotation_id"}[group]
        if getattr(record, field) != identity:
            raise ValueError("Stored record identity mismatch")
        return record

    def _list(self, group: str, model: type[Record], identity_field: str) -> tuple[Record, ...]:
        """Read canonical records deterministically; filenames never supply identity."""
        directory = self._confined("collection", group)
        records: list[Record] = []
        for path in sorted(directory.glob("*.json")):
            confined = self._confined("collection", path.relative_to(self.root).as_posix())
            record = model.model_validate_json(confined.read_bytes())
            identity = getattr(record, identity_field)
            if confined != self._record_path(group, identity):
                raise ValueError("Stored record filename identity mismatch")
            records.append(self._get(group, identity, model))
        return tuple(records)

    def put_collection(self, record: CollectionRecord) -> Path:
        if record.archives != self.archives:
            raise ValueError("Collection archive roots differ from this store")
        return self._put("collections", record.collection_id, record)

    def get_collection(self, collection_id: str) -> CollectionRecord:
        return self._get("collections", collection_id, CollectionRecord)

    def put_case(self, record: CaseRecord) -> Path:
        if record.archive_id not in self.roots and record.classification != "fictional_calibration":
            raise ValueError("Case archive is not registered")
        references = list(record.artifact_refs)
        references.extend(ref for ref in (record.report_ref, record.manifest_ref) if ref is not None)
        references.extend(item.artifact_ref for item in record.evidence if item.artifact_ref is not None)
        references.extend(item.artifact_ref for item in record.legacy_results if item.artifact_ref is not None)
        for reference in references:
            self.read_artifact(reference)
        return self._put("cases", record.case_id, record)

    def get_case(self, case_id: str) -> CaseRecord:
        return self._get("cases", case_id, CaseRecord)

    def collection_cases(self, collection_id: str) -> tuple[CaseRecord | None, ...]:
        """Keep absent detail records in the fixed denominator after interruption."""
        result: list[CaseRecord | None] = []
        for identity in self.get_collection(collection_id).case_ids:
            try:
                result.append(self.get_case(identity))
            except FileNotFoundError:
                result.append(None)
        return tuple(result)

    def put_result(self, record: ReviewResult) -> Path:
        case = self.get_case(record.case_id)
        if case.digest != record.case_sha256:
            raise ValueError("Result case binding mismatch")
        for identity, expected in record.related_case_sha256.items():
            if self.get_case(identity).digest != expected:
                raise ValueError("Result related case binding mismatch")
        if record.view_key is not None and not any(
            (view.key, view.display_sha256, view.variant_id, view.origin)
            == (record.view_key, record.view_sha256, record.view_variant_id, record.view_origin)
            for view in case.views
        ):
            raise ValueError("Result view binding mismatch")
        if record.receipt_ref is not None:
            self.read_artifact(record.receipt_ref)
        return self._put("results", record.result_id, record)

    def get_result(self, result_id: str) -> ReviewResult:
        return self._get("results", result_id, ReviewResult)

    def list_results(self, *, case_id: str | None = None) -> tuple[ReviewResult, ...]:
        return tuple(record for record in self._list("results", ReviewResult, "result_id")
                     if case_id is None or record.case_id == case_id)

    def put_annotation(self, record: AnnotationRecord) -> Path:
        case = self.get_case(record.case_id)
        result = self.get_result(record.result_id)
        if (case.digest != record.case_sha256 or result.case_id != case.case_id
                or result.case_sha256 != case.digest or record.result_sha256 != record_digest(result)):
            raise ValueError("Annotation case/result binding mismatch")
        if record.finding_id is not None and record.finding_id not in result.finding_ids:
            raise ValueError("Annotation finding is not present in its result")
        return self._put("annotations", record.annotation_id, record)

    def get_annotation(self, annotation_id: str) -> AnnotationRecord:
        return self._get("annotations", annotation_id, AnnotationRecord)

    def list_annotations(self, *, case_id: str | None = None,
                         result_id: str | None = None) -> tuple[AnnotationRecord, ...]:
        return tuple(record for record in self._list("annotations", AnnotationRecord, "annotation_id")
                     if (case_id is None or record.case_id == case_id)
                     and (result_id is None or record.result_id == result_id))
