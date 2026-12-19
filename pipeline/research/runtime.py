"""Durable run guards and exact records for Codex research previews.

Subscription call/token accounting lives in codex_runtime; historical API dollar
ledgers remain untouched artifacts and are no longer executable provider routes.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast


class ResearchRuntimeError(RuntimeError):
    """A persisted run cannot safely advance."""


class BudgetExceeded(ResearchRuntimeError):
    """A fixed campaign/run allowance or protected review reserve was reached."""


class OutcomeUnknown(ResearchRuntimeError):
    """A dispatched operation has uncertain outcome/cost; do not repeat it."""


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest(value: Any) -> str:
    return sha256(canonical_bytes(value)).hexdigest()


def atomic_bytes(path: Path, data: bytes) -> None:
    """Replace a small record only after its complete bytes reach the filesystem."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".pending-", delete=False) as stream:
            temporary = stream.name
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows readers and scanners can briefly hold a destination without
        # delete sharing. Retry the same completed file, never the model call
        # or a non-atomic write; persistent access errors still propagate.
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 4:
                    raise
                time.sleep(0.05 * (2 ** attempt))
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def atomic_json(path: Path, value: Any) -> None:
    atomic_bytes(path, canonical_bytes(value) + b"\n")


def safe_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", value):
        raise ValueError("Invalid research operation/run identifier")
    return value


@contextmanager
def run_lock(run_dir: Path) -> Iterator[None]:
    """One OS-owned local lock; process death releases it without a stale timer."""
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / ".research.lock").open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                portable_lock = cast(Any, fcntl)
                portable_lock.flock(stream.fileno(), portable_lock.LOCK_EX | portable_lock.LOCK_NB)
        except OSError as exc:
            raise ResearchRuntimeError("Research run is already owned by another process") from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                portable_lock = cast(Any, fcntl)
                portable_lock.flock(stream.fileno(), portable_lock.LOCK_UN)


class RunState:
    """Original deadline, configuration and lifetime counters survive process restarts.

    Callers hold ``run_lock`` while changing state or advancing orchestration.
    Counting the same logical operation again is harmless after a saved response.
    """

    def __init__(
        self,
        run_dir: Path,
        configuration: Mapping[str, Any],
        limits: Mapping[str, int],
        *,
        deadline_seconds: int = 1800,
        absolute_deadline_unix: float | None = None,
    ) -> None:
        self.path = run_dir / "runtime-state.json"
        config_hash = digest(dict(configuration))
        frozen_limits = dict(limits)
        if deadline_seconds <= 0 or any(
            type(v) is not int or v < 0 for v in frozen_limits.values()
        ):
            raise ValueError("Deadline and lifetime limits must be positive/nonnegative")
        if absolute_deadline_unix is not None and (
            type(absolute_deadline_unix) not in {int, float}
            or not math.isfinite(absolute_deadline_unix)
            or absolute_deadline_unix <= 0
            or absolute_deadline_unix > time.time() + deadline_seconds
        ):
            raise ValueError("An absolute deadline must fit the original finite lifetime")
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if (
                self.data["configuration_hash"] != config_hash
                or self.data["limits"] != frozen_limits
                or self.data["deadline_seconds"] != deadline_seconds
                or (absolute_deadline_unix is not None and self.data["deadline"] != absolute_deadline_unix)
            ):
                raise ResearchRuntimeError(
                    "Resume settings/limits changed; create a linked new attempt"
                )
        else:
            self.data = {
                "schema_version": "research_runtime.v1",
                "configuration_hash": config_hash,
                "limits": frozen_limits,
                "deadline_seconds": deadline_seconds,
                "deadline": absolute_deadline_unix if absolute_deadline_unix is not None else time.time() + deadline_seconds,
                "counters": {},
                "counted_operations": {},
                "state": "created",
            }
            atomic_json(self.path, self.data)

    def consume(self, counter: str, operation_id: str) -> None:
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        if time.time() >= self.data["deadline"]:
            raise ResearchRuntimeError("Original research deadline reached")
        if counter not in self.data["limits"]:
            raise ResearchRuntimeError(f"No lifetime allowance configured for {counter}")
        counted = self.data["counted_operations"].setdefault(counter, [])
        if operation_id in counted:
            return
        value = self.data["counters"].get(counter, 0) + 1
        if value > self.data["limits"][counter]:
            raise ResearchRuntimeError(f"Lifetime allowance reached for {counter}")
        self.data["counters"][counter] = value
        counted.append(operation_id)
        atomic_json(self.path, self.data)

    def transition(self, state: str) -> None:
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        self.data["state"] = state
        atomic_json(self.path, self.data)
