"""Confined, read-only relocation of explicitly inventoried research archives.

Recorded paths retain their historical meaning. Only physical reads move.
This mode is for catalog evidence verification, never live execution.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from pipeline.research.runtime import digest


@dataclass(frozen=True)
class ArchiveRootMapping:
    page_id: str
    root_id: str
    original_root: Path
    copied_root: str
    files: Mapping[str, str]
    manifest_path: str | None = None
    manifest_raw_sha256: str | None = None
    run_id: str | None = None
    frozen_digest: str | None = None


_SEAL = object()


@dataclass(frozen=True)
class ArchiveInputRoot:
    root_id: str
    original_root: Path


@dataclass
class ArchiveReadInventory:
    """Actual reads during ordinary, unchanged original-archive validation."""
    page_id: str
    roots: tuple[ArchiveInputRoot, ...]
    scratch_root: Path
    files: dict[Path, dict[str, str]]
    aliases: set[tuple[str, Path]]

    def record(self, path: Path, raw: bytes) -> None:
        selected = path.resolve()
        if selected.is_relative_to(self.scratch_root):
            return
        candidates = [root.original_root for root in self.roots if selected.is_relative_to(root.original_root)]
        if not candidates:
            raise ValueError("archive_collection_original_root_unmapped")
        original = max(candidates, key=lambda value: len(value.parts))
        relative = selected.relative_to(original).as_posix()
        expected = sha256(raw).hexdigest()
        previous = self.files.setdefault(original, {}).setdefault(relative, expected)
        if previous != expected:
            raise ValueError("archive_collection_original_changed")


_COLLECTOR: ContextVar[ArchiveReadInventory | None] = ContextVar("catalog_original_read_inventory", default=None)


@contextmanager
def collect_archive_reads(page_id: str, roots: Sequence[ArchiveInputRoot], *, scratch_root: Path
                          ) -> Iterator[ArchiveReadInventory]:
    """Inventory authenticated reader IO; this never supplies relocated reads."""
    if _ACTIVE.get() is not None or _COLLECTOR.get() is not None:
        raise ValueError("archive_collection_nested_mode_forbidden")
    scratch = Path(scratch_root).resolve()
    selected = tuple(ArchiveInputRoot(root.root_id, Path(root.original_root).resolve()) for root in roots)
    if not selected or any(not Path(root.original_root).is_absolute() for root in roots):
        raise ValueError("archive_collection_roots_missing")
    if any(scratch.is_relative_to(root.original_root) or root.original_root.is_relative_to(scratch) for root in selected):
        raise ValueError("archive_collection_scratch_overlaps_inputs")
    if scratch.exists() and (not scratch.is_dir() or any(scratch.iterdir())):
        raise ValueError("archive_collection_scratch_must_be_new")
    inventory = ArchiveReadInventory(page_id, selected, scratch, {}, set())
    token = _COLLECTOR.set(inventory)
    try:
        yield inventory
    finally:
        _COLLECTOR.reset(token)


@dataclass(frozen=True)
class _ReadScope:
    context: VerifiedArchiveReadContext
    page_id: str
    scratch_root: Path


_ACTIVE: ContextVar[_ReadScope | None] = ContextVar("catalog_archive_read_scope", default=None)


def _lexical_absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.path.normpath(os.fspath(path))))


def archive_identity_path(path: Path) -> Path:
    """Keep recorded absolute identity independent of the old filesystem."""
    return _lexical_absolute(path) if _ACTIVE.get() is not None else Path(path).resolve()


def _relative(value: str) -> str:
    if (not value or "\\" in value or ":" in value or PurePosixPath(value).is_absolute()
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError("archive_read_relative_path_invalid")
    return value


def _confined(root: Path, relative: str) -> Path:
    path = (root / _relative(relative)).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("archive_read_copy_path_escape")
    return path


@dataclass(frozen=True)
class VerifiedArchiveReadContext:
    package_root: Path
    roots: tuple[ArchiveRootMapping, ...]
    _seal: object

    @contextmanager
    def reading(self, page_id: str, *, scratch_root: Path) -> Iterator[None]:
        if self._seal is not _SEAL or not any(root.page_id == page_id for root in self.roots):
            raise ValueError("archive_read_scope_unselected")
        if _COLLECTOR.get() is not None:
            raise ValueError("archive_read_collection_modes_mixed")
        scratch = Path(scratch_root).resolve()
        if (scratch.is_relative_to(self.package_root) or self.package_root.is_relative_to(scratch)
                or any(scratch.is_relative_to(root.original_root) or root.original_root.is_relative_to(scratch)
                       for root in self.roots)):
            raise ValueError("archive_read_scratch_overlaps_frozen_inputs")
        active = _ACTIVE.get()
        if active is not None and (active.context is not self or active.page_id != page_id):
            raise ValueError("archive_read_nested_scope_changed")
        if active is None and scratch.exists() and (not scratch.is_dir() or any(scratch.iterdir())):
            raise ValueError("archive_read_scratch_must_be_new")
        token = _ACTIVE.set(_ReadScope(self, page_id, scratch))
        try:
            yield
        finally:
            _ACTIVE.reset(token)


def verify_archive_read_context(package_root: Path, roots: tuple[ArchiveRootMapping, ...]) -> VerifiedArchiveReadContext:
    """Verify inventories, immutable manifests and confined copies before use."""
    package = Path(package_root).resolve()
    verified: list[ArchiveRootMapping] = []
    identities: dict[tuple[str, Path], tuple[Path, dict[str, str]]] = {}
    aliases: set[tuple[str, str, Path]] = set()
    for root in roots:
        original = Path(root.original_root)
        if not original.is_absolute() or not root.page_id or not root.root_id:
            raise ValueError("archive_read_original_identity_invalid")
        original = _lexical_absolute(original)
        copied = _confined(package, root.copied_root)
        files = dict(root.files)
        key = root.page_id, root.root_id, original
        if key in aliases:
            raise ValueError("archive_read_duplicate_scoped_alias")
        aliases.add(key)
        identity = root.page_id, original
        if identity in identities and identities[identity] != (copied, files):
            raise ValueError("archive_read_original_identity_conflict")
        identities[identity] = copied, files
        for relative, expected in files.items():
            path = _confined(copied, relative)
            if sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("archive_read_inventory_hash_mismatch")
        if (root.manifest_path is None) != (root.manifest_raw_sha256 is None):
            raise ValueError("archive_read_manifest_identity_incomplete")
        if root.manifest_path is not None:
            if files.get(root.manifest_path) != root.manifest_raw_sha256:
                raise ValueError("archive_read_manifest_not_in_inventory")
            manifest = json.loads(_confined(copied, root.manifest_path).read_bytes())
            members = manifest.get("artifacts", manifest.get("files"))
            if not isinstance(members, dict) or any(files.get(name) != value for name, value in members.items()):
                raise ValueError("archive_read_manifest_closure_missing")
            frozen = manifest.get("frozen", {})
            if manifest.get("schema_version") == "research_run.v1" and (
                    root.run_id is None or root.frozen_digest is None or digest(frozen) != manifest.get("frozen_digest")):
                raise ValueError("archive_read_original_frozen_mismatch")
            if root.run_id is not None and frozen.get("run_id") != root.run_id:
                raise ValueError("archive_read_original_run_mismatch")
            if root.frozen_digest is not None and manifest.get("frozen_digest") != root.frozen_digest:
                raise ValueError("archive_read_original_frozen_mismatch")
        elif root.run_id is not None or root.frozen_digest is not None or any(
                name in files for name in ("run-manifest.json", "checkpoint-manifest.json")):
            raise ValueError("archive_read_manifest_identity_required")
        verified.append(ArchiveRootMapping(root.page_id, root.root_id, original, root.copied_root,
            MappingProxyType(files), root.manifest_path, root.manifest_raw_sha256, root.run_id, root.frozen_digest))
    if not verified:
        raise ValueError("archive_read_empty_inventory")
    return VerifiedArchiveReadContext(package, tuple(verified), _SEAL)


def verification_scratch_root() -> Path | None:
    """Reuse the existing read operation's host-chosen scratch boundary."""
    scope, collector = _ACTIVE.get(), _COLLECTOR.get()
    return scope.scratch_root if scope is not None else collector.scratch_root if collector is not None else None


def active_archive_read_context() -> VerifiedArchiveReadContext | None:
    scope = _ACTIVE.get()
    return scope.context if scope else None


def require_archive_read_page(page_id: str) -> None:
    scope, collector = _ACTIVE.get(), _COLLECTOR.get()
    if (scope is not None and scope.page_id != page_id) or (collector is not None and collector.page_id != page_id):
        raise ValueError("archive_read_page_scope_changed")


def require_archive_read_scratch(path: Path) -> None:
    scope, collector = _ACTIVE.get(), _COLLECTOR.get()
    scratch = scope.scratch_root if scope is not None else collector.scratch_root if collector is not None else None
    if scratch is not None and not Path(path).resolve().is_relative_to(scratch):
        raise ValueError("archive_read_qualification_output_outside_scratch")


def validate_archive_root_alias(root_id: str, path: Path) -> None:
    from pipeline.research.historical_verification import observe_historical_alias

    observe_historical_alias(root_id, path)
    """Resolve aliases only together with their declared original producer root."""
    scope, collector = _ACTIVE.get(), _COLLECTOR.get()
    if scope is not None:
        original = archive_identity_path(path)
        if original.is_relative_to(scope.scratch_root):
            return
        if not any(root.page_id == scope.page_id and root.root_id == root_id and root.original_root == original
                   for root in scope.context.roots):
            raise ValueError("archive_read_root_alias_unmapped")
    elif collector is not None:
        original = Path(path).resolve()
        if original.is_relative_to(collector.scratch_root):
            return
        if not any(root.original_root == original for root in collector.roots):
            raise ValueError("archive_collection_original_root_unmapped")
        collector.aliases.add((root_id, original))


def require_live_archive_access() -> None:
    if _ACTIVE.get() is not None or _COLLECTOR.get() is not None:
        raise ValueError("archive_read_context_forbidden_for_live_execution")


def _mapping(path: Path) -> tuple[_ReadScope, ArchiveRootMapping, str]:
    scope = _ACTIVE.get()
    if scope is None:
        raise ValueError("archive_read_context_not_active")
    selected = _lexical_absolute(path)
    if selected.is_relative_to(scope.context.package_root):
        selected = selected.resolve()
    candidates = []
    for root in scope.context.roots:
        if root.page_id != scope.page_id:
            continue
        for base in (root.original_root, _confined(scope.context.package_root, root.copied_root)):
            if selected.is_relative_to(base):
                candidates.append((len(base.parts), root, selected.relative_to(base).as_posix()))
    if not candidates:
        raise ValueError("archive_read_original_root_unmapped")
    _, root, relative = max(candidates, key=lambda row: row[0])
    return scope, root, relative


def archive_physical_path(path: Path) -> Path:
    """Route a known file/directory; callers still use recorded identity paths."""
    scope = _ACTIVE.get()
    selected = Path(path).resolve() if scope is None else _lexical_absolute(path)
    collector = _COLLECTOR.get()
    if collector is not None and selected.is_file():
        collector.record(selected, selected.read_bytes())
    if scope is None:
        return selected
    if selected.is_relative_to(scope.scratch_root):
        physical = selected.resolve()
        if not physical.is_relative_to(scope.scratch_root):
            raise ValueError("archive_read_scratch_path_escape")
        return physical
    scope, root, relative = _mapping(selected)
    copied = _confined(scope.context.package_root, root.copied_root)
    if relative == ".":
        return copied
    if relative not in root.files and not any(name.startswith(relative + "/") for name in root.files):
        raise ValueError("archive_read_file_uninventoried")
    return _confined(copied, relative)


def archive_read_bytes(path: Path) -> bytes:
    from pipeline.research.historical_verification import observe_historical_read

    scope = _ACTIVE.get()
    selected = Path(path).resolve() if scope is None else _lexical_absolute(path)
    if scope is None or selected.is_relative_to(scope.scratch_root):
        physical = archive_physical_path(selected) if scope is not None else selected
        raw = physical.read_bytes()
        collector = _COLLECTOR.get()
        if collector is not None:
            collector.record(selected, raw)
        observe_historical_read(selected, raw)
        return raw
    scope, root, relative = _mapping(selected)
    if relative not in root.files:
        raise ValueError("archive_read_file_uninventoried")
    raw = _confined(_confined(scope.context.package_root, root.copied_root), relative).read_bytes()
    if sha256(raw).hexdigest() != root.files[relative]:
        raise ValueError("archive_read_inventory_hash_mismatch")
    observe_historical_read(selected, raw)
    return raw


def archive_is_file(path: Path) -> bool:
    if _ACTIVE.get() is None:
        return Path(path).is_file()
    scope = _ACTIVE.get()
    assert scope is not None
    if _lexical_absolute(path).is_relative_to(scope.scratch_root):
        return archive_physical_path(path).is_file()
    _, root, relative = _mapping(path)
    return relative in root.files and archive_physical_path(path).is_file()


def archive_glob(directory: Path, pattern: str) -> list[Path]:
    """Return logical inventory paths, never discover undeclared copied files."""
    if _ACTIVE.get() is None:
        return list(Path(directory).glob(pattern))
    _, root, relative = _mapping(directory)
    prefix = "" if relative == "." else relative + "/"
    return [root.original_root / name for name in root.files if name.startswith(prefix)
            and (pattern == "**/*" or (PurePosixPath(name[len(prefix):]).match(pattern)
                and len(PurePosixPath(name[len(prefix):]).parts) == len(PurePosixPath(pattern).parts)))]
