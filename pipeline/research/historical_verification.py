"""Private reuse of closed historical proof, only inside one receiving operation.

This remembers qualified objects, never serialized approval or mutable run state.
The ordinary readers supply the complete byte closure; every reuse rechecks it.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from hashlib import sha256
from pathlib import Path
from typing import Any


def _lexical(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


@dataclass
class _Closure:
    files: dict[Path, tuple[Path, str]] = field(default_factory=dict)
    aliases: set[tuple[str, Path, Path]] = field(default_factory=set)

    def record(self, path: Path, raw: bytes) -> None:
        lexical = _lexical(path)
        value = (lexical.resolve(), sha256(raw).hexdigest())
        if self.files.setdefault(lexical, value) != value:
            raise ValueError("Historical verification input changed during qualification")

    def validate(self) -> None:
        from pipeline.research.archive_read_context import (
            archive_read_bytes,
            validate_archive_root_alias,
        )

        for root_id, lexical, physical in self.aliases:
            if lexical.resolve() != physical:
                raise ValueError("Historical verification root target changed")
            validate_archive_root_alias(root_id, lexical)
        for lexical, (physical, expected) in self.files.items():
            if lexical.resolve() != physical or sha256(archive_read_bytes(lexical)).hexdigest() != expected:
                raise ValueError("Historical verification input bytes changed")


@dataclass
class _Operation:
    entries: dict[str, tuple[Any, _Closure, str]] = field(default_factory=dict)
    in_flight: set[str] = field(default_factory=set)
    excluded_roots: set[Path] = field(default_factory=set)
    hits: int = 0
    misses: int = 0


def _includes_current_output(closure: _Closure, holder: _Operation) -> bool:
    return any(lexical.is_relative_to(root) or physical.is_relative_to(root)
        for lexical, (physical, _) in closure.files.items() for root in holder.excluded_roots)


_OPERATION: ContextVar[_Operation | None] = ContextVar("historical_verification_operation", default=None)
_READS: ContextVar[tuple[_Closure, ...]] = ContextVar("historical_verification_reads", default=())


def historical_verification_identity() -> object | None:
    """Opaque identity for direct same-operation proof handoffs, not a cache key."""
    return _OPERATION.get()


@contextmanager
def historical_verification_scope() -> Iterator[_Operation]:
    existing = _OPERATION.get()
    if existing is not None:
        yield existing
        return
    holder = _Operation()
    token = _OPERATION.set(holder)
    try:
        yield holder
    finally:
        holder.entries.clear()
        holder.in_flight.clear()
        _OPERATION.reset(token)


def historical_verification_operation(function: Any) -> Any:
    @wraps(function)
    def scoped(*args: Any, **kwargs: Any) -> Any:
        with historical_verification_scope():
            return function(*args, **kwargs)
    return scoped


def exclude_current_output(root: Path) -> None:
    holder = _OPERATION.get()
    if holder is not None:
        holder.excluded_roots.add(root.resolve())


def observe_historical_read(path: Path, raw: bytes) -> None:
    for closure in _READS.get():
        closure.record(path, raw)


def observe_cached_historical_read(path: Path, expected_sha256: str) -> None:
    """A store's parse/batch hit still contributes actual bytes to the closure."""
    if _READS.get():
        from pipeline.research.archive_read_context import archive_read_bytes

        raw = archive_read_bytes(path)
        if sha256(raw).hexdigest() != expected_sha256:
            raise ValueError("Historical verification cached object bytes changed")


def observe_historical_alias(root_id: str, path: Path) -> None:
    lexical = _lexical(path)
    for closure in _READS.get():
        closure.aliases.add((root_id, lexical, lexical.resolve()))


@contextmanager
def historical_read_closure(*, enabled: bool = True) -> Iterator[_Closure]:
    closure = _Closure()
    if not enabled:
        # An ineligible nested graph still contributes its ordinary reads to
        # any outer proof, but does not start a reusable collection of its own.
        yield closure
        return
    token = _READS.set((*_READS.get(), closure))
    try:
        yield closure
    finally:
        _READS.reset(token)


def retained_verification_key(record: Any, *, roots: Any, library: Any, parent: Any) -> str | None:
    from pipeline.research.archive_read_context import (
        archive_is_file,
        archive_read_bytes,
        require_live_archive_access,
    )
    from pipeline.research.runtime import digest
    from pipeline.research.stage import _code_fingerprints, _code_profile

    holder = _OPERATION.get()
    if holder is None or parent.path.resolve() in holder.excluded_roots:
        return None
    try:
        require_live_archive_access()
    except ValueError:
        # Relocated archive and archive-inventory modes keep their own ordinary
        # readers. Their distinct permission is never used as live trust.
        return None
    runtime = parent.path / "runtime-state.json"
    if "guide-report.json" not in parent.files or not archive_is_file(runtime):
        return None
    state = json.loads(archive_read_bytes(runtime))
    if (state.get("state") not in {"incomplete", "preview_ready", "complete", "awaiting_source_review", "blocked"}
            or state.get("configuration_hash") != parent.manifest.get("frozen_digest")):
        return None
    return digest({"purpose": "qualified_retained_protected_authoring.v1", "mode": "live",
        "record": dict(record), "source_view": library.view_digest,
        "roots": {key: [str(_lexical(Path(path))), str(Path(path).resolve())] for key, path in roots.items()},
        "code_profile": _code_profile(), "code": _code_fingerprints(),
        "holder_code": sha256(Path(__file__).read_bytes()).hexdigest()})


def retained_verification_get(key: str | None) -> Any:
    holder = _OPERATION.get()
    if holder is None or key is None:
        return None
    if key in holder.in_flight:
        raise ValueError("Cyclic retained historical verification")
    entry = holder.entries.get(key)
    if entry is None:
        holder.misses += 1
        return None
    context, closure, graph_snapshot = entry
    if _includes_current_output(closure, holder):
        return None
    closure.validate()
    context.validate()
    if context.historical_graph_snapshot() != graph_snapshot:
        raise ValueError("Historical verification graph snapshot changed")
    holder.hits += 1
    return context


@contextmanager
def retained_verification_build(key: str | None) -> Iterator[None]:
    holder = _OPERATION.get()
    if holder is None or key is None:
        yield
        return
    if key in holder.in_flight:
        raise ValueError("Cyclic retained historical verification")
    holder.in_flight.add(key)
    try:
        yield
    finally:
        holder.in_flight.remove(key)


def retain_verified_context(key: str | None, context: Any, closure: _Closure) -> None:
    holder = _OPERATION.get()
    if holder is not None and key is not None:
        # Registration happens only after normal reconstruction, its sealed
        # validation and exact marker comparison have all returned successfully.
        context.validate()
        if not closure.files:
            raise ValueError("Historical verification lacks its authenticated input closure")
        if _includes_current_output(closure, holder):
            return
        holder.entries[key] = (context, closure, context.historical_graph_snapshot())
