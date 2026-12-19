"""Bounded authoring requests and a saved-source replay boundary."""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path
from time import perf_counter
from typing import Any, Literal

import httpx

from pipeline.common.io import write_json

RequestKind = Literal["source", "model"]


class RequestLimitReached(RuntimeError):
    """The configured number of transport attempts has been used."""


class SourceReplayMiss(RuntimeError):
    """The replay has no result for this source request."""


_active: RequestCapture | None = None
_active_guard = threading.Lock()


class RequestCapture:
    """One pipeline invocation, shared by its worker threads."""

    def __init__(
        self, folder: Path, *, source_limit: int, model_limit: int, replay_from: Path | None
    ) -> None:
        if min(source_limit, model_limit) < 0:
            raise ValueError("request limits must be nonnegative")
        self.folder = folder
        self.limits: dict[RequestKind, int] = {"source": source_limit, "model": model_limit}
        self.attempts: dict[RequestKind, int] = {"source": 0, "model": 0}
        self.denied: dict[RequestKind, int] = {"source": 0, "model": 0}
        self.model_tokens = {"input": 0, "output": 0, "responses_reporting_usage": 0}
        self.stage_model_tokens: dict[str, dict[str, int]] = {}
        self.codex_operations: list[dict[str, Any]] = []
        self._codex_usage_ids: set[str] = set()
        self.missing_sources: dict[str, str] = {}
        self.replay_from = replay_from
        self._lock = threading.Lock()
        self._started = perf_counter()
        self._stage = "run"
        self.stage_attempts: dict[str, dict[RequestKind, int]] = {}
        self._replay: dict[str, deque[dict[str, Any]]] = {}
        if replay_from is not None:
            with replay_from.open(encoding="utf-8") as rows:
                for line in rows:
                    record = json.loads(line)
                    self._replay.setdefault(record["request_id"], deque()).append(record)
        folder.mkdir(parents=True, exist_ok=False)

    def _claim_attempt(self, kind: RequestKind) -> str:
        with self._lock:
            if self.attempts[kind] >= self.limits[kind]:
                self.denied[kind] += 1
                raise RequestLimitReached(f"{kind} request limit reached ({self.limits[kind]})")
            self.attempts[kind] += 1
            self.stage_attempts.setdefault(self._stage, {"source": 0, "model": 0})[kind] += 1
            return self._stage

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Label synchronous stages whose worker threads finish before their caller."""
        with self._lock:
            previous = self._stage
            self._stage = name
        try:
            yield
        finally:
            with self._lock:
                self._stage = previous

    def _append(self, record: dict[str, Any]) -> None:
        with (
            self._lock,
            (self.folder / "sources.jsonl").open("a", encoding="utf-8", newline="\n") as records,
        ):
            records.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _replayed_source(self, url: str, request_id: str, description: str) -> httpx.Response:
        with self._lock:
            records = self._replay.get(request_id)
            if not records:
                self.missing_sources[request_id] = description
                raise SourceReplayMiss(f"source replay is missing {description} ({request_id})")
            # A completed lookup remains available for subsequent identical requests.
            record = records.popleft() if len(records) > 1 else records[0]
        request = httpx.Request("GET", url)
        failure = record.get("transport_failure")
        if failure:
            exception = httpx.TimeoutException if failure == "timeout" else httpx.ConnectError
            raise exception("recorded source transport failure", request=request)
        return httpx.Response(record["status"], text=record["text"], request=request)

    def source(self, url: str, request: Callable[[], httpx.Response]) -> httpx.Response:
        self._claim_attempt("source")
        parsed = httpx.URL(url)
        request_id = sha256(str(parsed).encode("utf-8")).hexdigest()
        description = f"{parsed.host}{parsed.path}"
        if parsed.host in {"warcraft.wiki.gg", "wowpedia.fandom.com"}:
            wiki_parameters = {
                key: parsed.params[key]
                for key in ("action", "page", "oldid", "titles")
                if key in parsed.params
            }
            if wiki_parameters:
                description += f" {wiki_parameters}"
        if self.replay_from is not None:
            return self._replayed_source(url, request_id, description)
        # Record the path for diagnosis without saving query credentials or HTTP headers.
        record: dict[str, Any] = {
            "request_id": request_id,
            "source": description,
        }
        try:
            response = request()
        except httpx.RequestError as exc:
            record["transport_failure"] = (
                "timeout" if isinstance(exc, httpx.TimeoutException) else "request_error"
            )
            self._append(record)
            raise
        record.update(status=response.status_code, text=response.text)
        self._append(record)
        return response

    def model(self, request: Callable[[], httpx.Response]) -> httpx.Response:
        stage = self._claim_attempt("model")
        response = request()
        if response.is_success:
            try:
                body = response.json()
            except ValueError:
                return response
            usage = body.get("usage") if isinstance(body, dict) else None
            if isinstance(usage, dict):
                input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
                output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
                if isinstance(input_tokens, int) and isinstance(output_tokens, int):
                    with self._lock:
                        stage_tokens = self.stage_model_tokens.setdefault(
                            stage, dict.fromkeys(self.model_tokens, 0)
                        )
                        for counters in (self.model_tokens, stage_tokens):
                            counters["input"] += input_tokens
                            counters["output"] += output_tokens
                            counters["responses_reporting_usage"] += 1
        return response

    def claim_codex_attempt(self, operation_id: str) -> str:
        """Apply the existing model cap before a direct Codex invocation."""
        stage = self._claim_attempt("model")
        with self._lock:
            self.codex_operations.append({"operation_id": operation_id, "stage": stage,
                                          "backend": "codex_subscription", "usage_known": False})
        return stage

    def record_codex_turn(self, operation_id: str, turn: Any, *, stage: str, run_dir: Path) -> None:
        """Count reported usage directly; replays never consume it again."""
        if turn.replayed:
            return
        usage = turn.usage
        with self._lock:
            if operation_id in self._codex_usage_ids:
                return
            self._codex_usage_ids.add(operation_id)
            for record in reversed(self.codex_operations):
                if record["operation_id"] == operation_id:
                    record.update(usage_known=True, requested_model=turn.payload.get("model"),
                                  reported_input_tokens=usage["input_tokens"],
                                  reported_output_tokens=usage["output_tokens"],
                                  receipt=str(run_dir / "model-operations" / operation_id / "codex-response-receipt.json"))
                    break
            stage_tokens = self.stage_model_tokens.setdefault(stage, dict.fromkeys(self.model_tokens, 0))
            for counters in (self.model_tokens, stage_tokens):
                counters["input"] += usage["input_tokens"]
                counters["output"] += usage["output_tokens"]
                counters["responses_reporting_usage"] += 1

    def write_report(self) -> None:
        source_archive = self.replay_from or (self.folder / "sources.jsonl")
        source_archive_sha256 = None
        if source_archive.is_file():
            with source_archive.open("rb") as capture_file:
                source_archive_sha256 = file_digest(capture_file, "sha256").hexdigest()
        write_json(
            self.folder / "requests.json",
            {
                "limits": self.limits,
                "attempts": self.attempts,
                "stage_attempts": self.stage_attempts,
                "denied": self.denied,
                "elapsed_seconds": round(perf_counter() - self._started, 3),
                "model_tokens": self.model_tokens,
                "stage_model_tokens": self.stage_model_tokens,
                "codex_operations": self.codex_operations,
                "actual_credit_charge": None,
                "replay_from": str(self.replay_from) if self.replay_from else None,
                "source_archive_sha256": source_archive_sha256,
                "missing_sources": dict(sorted(self.missing_sources.items())),
            },
        )


@contextmanager
def capture_requests(
    folder: Path, *, source_limit: int, model_limit: int, replay_from: Path | None = None
) -> Iterator[RequestCapture]:
    """Activate captured requests for one run in this process, including worker threads."""
    global _active
    with _active_guard:
        if _active is not None:
            raise RuntimeError("another request capture is active in this process")
        capture = RequestCapture(
            folder, source_limit=source_limit, model_limit=model_limit, replay_from=replay_from
        )
        _active = capture
    try:
        yield capture
    finally:
        with _active_guard:
            _active = None
        capture.write_report()


def issue_request(
    kind: RequestKind, url: str, request: Callable[[], httpx.Response]
) -> httpx.Response:
    capture = _active
    if capture is None:
        return request()
    if kind == "source":
        return capture.source(url, request)
    return capture.model(request)


def source_limit_reached() -> bool:
    capture = _active
    return capture is not None and capture.attempts["source"] >= capture.limits["source"]


def active_capture() -> RequestCapture | None:
    """Return this process's deliberately thread-shared request accounting."""
    return _active


@contextmanager
def request_stage(name: str) -> Iterator[None]:
    capture = _active
    if capture is None:
        yield
    else:
        with capture.stage(name):
            yield
