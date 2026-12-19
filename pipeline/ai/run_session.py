"""Bind ordinary pipeline calls to one durable, thread-shared Codex run.

An invocation belongs to its real product run and shared campaign; helpers never
create a fresh allowance for each completion. Historical API ledgers are separate.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any, Concatenate

from pipeline.common.run_context import RunContext, _default_artifacts_runs_dir
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import safe_id


def campaign_ledger(campaign_id: str | None = None) -> CodexCampaignLedger:
    """Open a fixed campaign without changing its stored limits or prior usage."""
    identifier = safe_id(campaign_id or (os.getenv("LOREBOOK_CODEX_CAMPAIGN_ID") or "lorebook"))
    folder = _default_artifacts_runs_dir().parent / "codex" / "campaigns"
    return CodexCampaignLedger(
        folder / f"{identifier}.json",
        identifier,
        max_calls=int(os.getenv("LOREBOOK_CODEX_MAX_CALLS", "1200")),
        max_tokens=int(os.getenv("LOREBOOK_CODEX_MAX_TOKENS", "40000000")),
    )


def close_existing_codex_run(context: RunContext, *, complete: bool) -> bool:
    """Close only this completed whole flow's already attached ordinary run.

    Individual stage invocations deliberately stay unfinished so the next stage
    can reuse their run. A deterministic flow must not create a campaign merely
    to close it. Recorded limits, usage and uncertain-operation guards remain the
    ledger's authority; current environment limits are not an amendment request.
    """
    identifier = safe_id(os.getenv("LOREBOOK_CODEX_CAMPAIGN_ID") or "lorebook")
    path = _default_artifacts_runs_dir().parent / "codex" / "campaigns" / f"{identifier}.json"
    if not path.is_file():
        return False
    recorded = json.loads(path.read_text(encoding="utf-8"))
    if context.run_id not in recorded["runs"]:
        return False
    ledger = CodexCampaignLedger(path, identifier, max_calls=recorded["max_calls"],
                                 max_tokens=recorded["max_tokens"], require_existing=True)
    ledger.close_run(context.run_id, "complete" if complete else "incomplete")
    return True


@contextmanager
def codex_run_session(context: RunContext) -> Iterator[Any]:
    """Reuse the current run's session, including inside its worker threads."""
    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.ai.config import load_ai_settings
    from pipeline.ai.json_client import CodexJSONSession, active_json_session, bind_json_session
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.common.request_capture import active_capture

    settings = load_ai_settings()
    if not settings.enabled:
        yield None
        return
    current = active_json_session()
    run_dir = context.root_dir / "codex"
    if current is not None:
        if current.run_id != context.run_id or current.run_dir.resolve() != run_dir.resolve():
            raise RuntimeError("A different Codex run is already active in this process")
        yield current
        return
    # Deterministic/offline paths remain usable without a login or native build.
    # Callers that require inference still reject unavailable provider readiness.
    if not settings.provider_ready:
        yield None
        return
    ledger = campaign_ledger()
    ledger.attach_run(
        context.run_id,
        max_calls=int(os.getenv("LOREBOOK_CODEX_RUN_MAX_CALLS", "100")),
        max_tokens=int(os.getenv("LOREBOOK_CODEX_RUN_MAX_TOKENS", "3000000")),
    )
    client = CodexResearchClient(
        ledger,
        executable=settings.codex_executable,
        model=settings.model,
        reasoning_effort=settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model),
    )
    admitted: dict[str, tuple[Any, str]] = {}

    def before_dispatch(operation_id: str) -> None:
        capture = active_capture()
        if capture is not None:
            admitted[operation_id] = (capture, capture.claim_codex_attempt(operation_id))

    def on_turn(operation_id: str, turn: Any) -> None:
        if operation_id in admitted and not turn.replayed:
            capture, stage = admitted.pop(operation_id)
            capture.record_codex_turn(operation_id, turn, stage=stage, run_dir=run_dir)

    session = CodexJSONSession(
        client,
        run_id=context.run_id,
        run_dir=run_dir,
        before_dispatch=before_dispatch,
        on_turn=on_turn,
    )
    with bind_json_session(session):
        yield session


def with_codex_run[**P, T](
    function: Callable[Concatenate[RunContext, P], T],
) -> Callable[Concatenate[RunContext, P], T]:
    """Cover CLI, Prefect and direct stage entry points with the same binding."""

    @wraps(function)
    def bound(context: RunContext, *args: P.args, **kwargs: P.kwargs) -> T:
        with codex_run_session(context):
            return function(context, *args, **kwargs)

    return bound
