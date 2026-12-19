"""Scripted Codex decisions for host semantics; no native or network execution.

The real native bridge has separate process/receipt tests. These fixtures keep
the source, projection, review, lifetime and campaign checks in the whole route.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from pipeline.ai.codex_research_client import CODEX_MODEL, CodexResearchClient
from pipeline.ai.turns import ModelTurn, ResearchResponseError
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import (
    ResearchRuntimeError,
    RunState,
    atomic_json,
    canonical_bytes,
    digest,
)


@pytest.fixture(autouse=True)
def archived_legacy_research(monkeypatch):
    """Build historical receipts with scripted transports, never enable live v1.

    Only archival fixture modules explicitly import this fixture. Public route
    retirement tests do not import it, and service/native dispatch guards remain
    active. Keeping this seam lets old archive verification stay covered.
    """
    from pipeline.research import stage

    monkeypatch.setattr(stage, "reject_legacy_aag_generation", lambda: None)


class ScriptedCodex(CodexResearchClient):
    def __init__(self, ledger: CodexCampaignLedger, provider: Any) -> None:
        self.ledger, self.provider = ledger, provider
        self.model, self.reasoning_effort = CODEX_MODEL, "medium"
        self.service_tier, self.endpoint = "codex_subscription", "codex-exec://chatgpt"
        self.max_input_tokens, self.max_output_tokens = 48000, 10000
        self.input_counter = lambda body: 1000
        self.sender = lambda url, **kwargs: provider(httpx.Request("POST", url, content=kwargs["content"]))

    def execution_record(self) -> dict[str, Any]:
        return {"accounting": "codex_subscription", "scripted_test": True}

    def perform_model_turn(self, body: dict[str, Any], *, operation_id: str, run_id: str,
                           run_dir: Path, role: str, state: RunState | None = None) -> ModelTurn:
        previous = self.ledger.operation(run_id, operation_id)
        fingerprint = digest(body)
        path = Path(run_dir) / "scripted" / operation_id / "response.json"
        if previous is not None and previous["fingerprint"] != fingerprint:
            raise ResearchRuntimeError("Scripted request changed")
        if previous and path.exists():
            return ModelTurn(json.loads(path.read_text(encoding="utf-8")), body["text"]["format"]["schema"], replayed=True)
        estimate = self.input_counter(body)
        self.ledger.reserve(run_id, operation_id, fingerprint, role,
                            input_tokens=estimate, output_tokens=body["max_output_tokens"], metadata={"scripted": True})
        if state is not None:
            state.consume(role, operation_id)
        self.ledger.mark_dispatched(run_id, operation_id)
        response = self.sender("https://test.invalid/host-turn", content=canonical_bytes(body))
        if response.status_code != 200:
            self.ledger.stop(run_id, operation_id, "Scripted Codex rejection", unknown=True)
            raise ResearchRuntimeError(f"Scripted Codex rejected: {response.status_code}")
        payload = response.json()
        payload["synthetic_responses_mapping"] = True
        payload["model"] = self.model
        atomic_json(path, payload)
        usage = payload["usage"]
        self.ledger.settle(run_id, operation_id, input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"])
        turn = ModelTurn(payload, body["text"]["format"]["schema"])
        if turn.status != "completed":
            raise ResearchResponseError("Scripted turn incomplete", turn)
        return turn
