"""Subscription guards cannot be reset by new runs or pretend tokens are dollars."""

import base64
import json
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import (
    BudgetExceeded,
    OutcomeUnknown,
    ResearchRuntimeError,
    atomic_json,
    digest,
)


def reserve(ledger: CodexCampaignLedger, run: str, operation: str, role: str = "research", tokens: int = 10):
    return ledger.reserve(run, operation, operation, role, input_tokens=tokens,
                          output_tokens=10, metadata={"billing_mode": "codex_subscription"})


def test_campaign_guards_and_usage_survive_reattachment_and_child_runs(tmp_path: Path) -> None:
    path = tmp_path / "subscription.json"
    ledger = CodexCampaignLedger(path, "campaign", max_calls=2, max_tokens=100)
    ledger.attach_run("one", max_calls=2, max_tokens=100)
    reserve(ledger, "one", "a")
    ledger.mark_dispatched("one", "a")
    ledger.settle("one", "a", input_tokens=10, output_tokens=5, cached_tokens=4)
    second = CodexCampaignLedger(path, "campaign", max_calls=2, max_tokens=100)
    second.attach_run("two", max_calls=2, max_tokens=100)
    reserve(second, "two", "b")
    with pytest.raises(BudgetExceeded):
        reserve(second, "two", "c")
    with pytest.raises(ResearchRuntimeError, match="guards changed"):
        CodexCampaignLedger(path, "campaign", max_calls=3, max_tokens=100)
    summary = second.summary()
    assert summary["charged_or_reserved_calls"] == 2
    assert summary["reported_or_reserved_tokens"] == 35
    assert summary["actual_credit_charge"] is None
    assert not any("usd" in key or "dollar" in key for key in summary)


def test_explicit_campaign_increase_preserves_usage_runs_protections_and_operation_history(tmp_path: Path) -> None:
    path = tmp_path / "campaign.json"
    ledger = CodexCampaignLedger(path, "campaign", max_calls=3, max_tokens=100)
    ledger.attach_run("one", max_calls=3, max_tokens=100)
    ledger.protect("one", "review", 1, tokens_per_call=20)
    reserve(ledger, "one", "completed")
    ledger.mark_dispatched("one", "completed")
    ledger.settle("one", "completed", input_tokens=12, output_tokens=7, cached_tokens=3)
    reserve(ledger, "one", "reserved")
    ledger.close_run("one", "incomplete")
    before = json.loads(path.read_text())
    ledger.increase_campaign_limits(max_calls=6, max_tokens=200,
                                    authorization_reason="Owner authorized more evaluation work")
    after = json.loads(path.read_text())
    amendments = after.pop("campaign_limit_amendments")
    assert len(amendments) == 1
    amendment = amendments[0]
    assert amendment["previous"] == {"max_calls": 3, "max_tokens": 100}
    assert amendment["increased"] == {"max_calls": 6, "max_tokens": 200}
    assert amendment["authorization_reason"] == "Owner authorized more evaluation work"
    assert datetime.fromisoformat(amendment["amended_at_utc"]).utcoffset() == timedelta(0)
    assert after == {**before, "max_calls": 6, "max_tokens": 200}
    summary = ledger.summary()
    assert summary["charged_or_reserved_calls"] == 2
    assert summary["reported_or_reserved_tokens"] == 39  # Reported 19 plus reserved 20.
    assert summary["campaign_limit_amendments"] == amendments
    with pytest.raises(ResearchRuntimeError, match="guards changed"):
        CodexCampaignLedger(path, "campaign", max_calls=3, max_tokens=100)
    reopened = CodexCampaignLedger(path, "campaign", max_calls=6, max_tokens=200)
    reopened.increase_campaign_limits(max_calls=6, max_tokens=240, authorization_reason="Owner approved token-only increase")
    second = reopened.summary()
    assert second["operations"] == summary["operations"] and second["runs"] == summary["runs"]
    assert len(second["campaign_limit_amendments"]) == 2
    assert second["campaign_limit_amendments"][0] == amendments[0]
    assert second["campaign_limit_amendments"][1]["previous"] == amendment["increased"]


@pytest.mark.parametrize("calls,tokens,reason", [
    (2, 200, "Authorized"), (6, 99, "Authorized"), (3, 100, "Authorized"),
    (6, 200, ""), (6, 200, "  \n"), (6, 200, None),
    (True, 200, "Authorized"), (6, 0, "Authorized"),
])
def test_invalid_campaign_amendment_never_changes_ledger(tmp_path: Path, calls, tokens, reason):
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "campaign", max_calls=3, max_tokens=100)
    before = ledger.path.read_bytes()
    with pytest.raises(ValueError):
        ledger.increase_campaign_limits(max_calls=calls, max_tokens=tokens, authorization_reason=reason)
    assert ledger.path.read_bytes() == before


@pytest.mark.parametrize("condition", ["active", "dispatched", "outcome_unknown", "blocked"])
def test_campaign_amendment_cannot_unblock_or_bypass_an_active_or_uncertain_run(tmp_path: Path, condition: str):
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "campaign", max_calls=3, max_tokens=100)
    ledger.attach_run("one", max_calls=3, max_tokens=100)
    reserve(ledger, "one", "a")
    if condition != "active":
        ledger.close_run("one", "incomplete")
        # Persisted uncertainty may survive a crash or an earlier version.
        # Production guards must reject it even without an active run.
        with ledger._transaction() as data:
            if condition == "blocked":
                data["blocked"] = "Codex execution outcome unknown"
            else:
                data["operations"]["one/a"]["status"] = condition
    before = ledger.path.read_bytes()
    with pytest.raises(ResearchRuntimeError, match="requires no active"):
        ledger.increase_campaign_limits(max_calls=6, max_tokens=200, authorization_reason="Authorized increase")
    assert ledger.path.read_bytes() == before


def test_review_floors_are_shared_and_terminal_close_releases_without_reopening(tmp_path: Path) -> None:
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=3, max_tokens=100)
    ledger.attach_run("one", max_calls=3, max_tokens=100)
    ledger.protect("one", "review", 2, tokens_per_call=20)
    ledger.protect("one", "review", 2, tokens_per_call=20)
    reserve(ledger, "one", "a")
    with pytest.raises(BudgetExceeded):
        reserve(ledger, "one", "b")
    ledger.close_run("one", "superseded")
    ledger.protect("one", "review", 2, tokens_per_call=20)
    assert ledger.summary()["runs"]["one"]["protected_calls"]["review"]["remaining"] == 0
    ledger.attach_run("two", max_calls=3, max_tokens=100)
    reserve(ledger, "two", "b")
    ledger.attach_run("one", max_calls=3, max_tokens=100)
    with pytest.raises(ResearchRuntimeError, match="closed"):
        reserve(ledger, "one", "c")
    assert reserve(ledger, "one", "a")["id"] == "a"  # Exact saved operation remains readable.


def test_dispatched_unknown_blocks_campaign_and_cannot_be_closed_or_retried(tmp_path: Path) -> None:
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=4, max_tokens=100)
    ledger.attach_run("one", max_calls=4, max_tokens=100)
    reserve(ledger, "one", "a")
    ledger.mark_dispatched("one", "a")
    with pytest.raises(OutcomeUnknown):
        ledger.mark_dispatched("one", "a")
    ledger.stop("one", "a", "Codex execution outcome unknown", unknown=True)
    ledger.attach_run("two", max_calls=4, max_tokens=100)
    with pytest.raises(OutcomeUnknown):
        reserve(ledger, "two", "b")
    with pytest.raises(OutcomeUnknown):
        ledger.close_run("one")
    assert ledger.summary()["reported_or_reserved_tokens"] == 20
    # A durable completed response may later settle its original operation; no new dispatch.
    ledger.settle("one", "a", input_tokens=10, output_tokens=3)
    assert ledger.summary()["blocked"] is None
    assert ledger.summary()["reported_or_reserved_tokens"] == 13


def _interrupted_execution(tmp_path: Path, *, max_calls: int = 1200, max_tokens: int = 40_000_000):
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=max_calls, max_tokens=max_tokens)
    ledger.attach_run("one", max_calls=min(60, max_calls), max_tokens=min(1_500_000, max_tokens))
    ledger.protect("one", "review", 1, tokens_per_call=100)
    ledger.reserve("one", "a", "interrupted-request", "research", input_tokens=98_774,
                   output_tokens=18_000, metadata={"execution": {"model": "test"}, "original": True})
    ledger.mark_dispatched("one", "a")
    ledger.stop("one", "a", "Codex execution outcome unknown", unknown=True)
    return ledger


def test_authorized_abandonment_preserves_full_accounting_and_history(tmp_path: Path) -> None:
    ledger = _interrupted_execution(tmp_path)
    with ledger._transaction() as data:
        data["local_reconciliations"] = {"older/operation": {"preserved": True}}
        data["schema_reconciliations"] = {"older/other": {"preserved": True}}
        data["campaign_limit_amendments"] = [{"authorization_reason": "Earlier authorization"}]
        data["unknown_execution_abandonments"] = [{"operation_key": "older/unknown"}]
    before = json.loads(ledger.path.read_text())
    before_summary = ledger.summary()
    ledger.abandon_unknown_execution("one", "a", expected_fingerprint="interrupted-request",
                                    authorization_reason="  Owner authorized a separately logged replacement run  ")
    after = json.loads(ledger.path.read_text())
    audit = after["unknown_execution_abandonments"][-1]
    assert audit["operation_key"] == "one/a" and audit["request_fingerprint"] == "interrupted-request"
    assert audit["previous_status"] == "outcome_unknown" and audit["new_status"] == "abandoned_unknown"
    assert audit["authorization_reason"] == "Owner authorized a separately logged replacement run"
    assert datetime.fromisoformat(audit["abandoned_at_utc"]).utcoffset() == timedelta(0)
    assert audit["attempted_invocation_still_counted"] is True
    assert audit["retained_reserved_tokens"] == 116_774 and audit["reported_usage"] == "unavailable"
    expected = json.loads(json.dumps(before))
    expected["operations"]["one/a"]["status"] = "abandoned_unknown"
    expected["blocked"] = None
    expected["unknown_execution_abandonments"].append(audit)
    assert after == expected
    summary = ledger.summary()
    assert summary["unknown_execution_abandonments"] == after["unknown_execution_abandonments"]
    assert summary["charged_or_reserved_calls"] == before_summary["charged_or_reserved_calls"] == 1
    assert summary["reported_or_reserved_tokens"] == before_summary["reported_or_reserved_tokens"] == 116_774
    assert all(summary["operations"][0][name] is None for name in ("input_tokens", "output_tokens", "cached_tokens"))
    assert summary["runs"]["one"]["status"] == "active"


@pytest.mark.parametrize("fingerprint,reason", [
    ("another-request", "Owner authorized replacement"), (None, "Owner authorized replacement"),
    ("interrupted-request", ""), ("interrupted-request", " \n"), ("interrupted-request", None),
])
def test_abandonment_requires_exact_fingerprint_and_explicit_authorization(tmp_path: Path, fingerprint, reason) -> None:
    ledger = _interrupted_execution(tmp_path)
    before = ledger.path.read_bytes()
    with pytest.raises((ResearchRuntimeError, ValueError)):
        ledger.abandon_unknown_execution("one", "a", expected_fingerprint=fingerprint, authorization_reason=reason)
    assert ledger.path.read_bytes() == before


@pytest.mark.parametrize("status,reported_input", [
    ("reserved", None), ("dispatched", None), ("completed", 10),
    ("schema_rejected", None), ("local_config_rejected", 0), ("abandoned_unknown", None),
    ("outcome_unknown", 10),
])
def test_abandonment_only_retires_an_unsettled_unknown_operation(tmp_path: Path, status: str, reported_input) -> None:
    ledger = _interrupted_execution(tmp_path)
    with ledger._transaction() as data:
        data["operations"]["one/a"].update(status=status, input_tokens=reported_input)
    before = ledger.path.read_bytes()
    with pytest.raises(ResearchRuntimeError, match="Only an unsettled outcome_unknown"):
        ledger.abandon_unknown_execution("one", "a", expected_fingerprint="interrupted-request",
                                        authorization_reason="Owner authorized replacement")
    assert ledger.path.read_bytes() == before


@pytest.mark.parametrize("other_status,block", [
    ("dispatched", "Codex execution outcome unknown"),
    ("outcome_unknown", "Codex execution outcome unknown"),
    (None, "reported tokens exceeded local reservation"),
    (None, "Codex failed; reported usage is unavailable"),
])
def test_abandonment_preserves_other_uncertainty_and_unrelated_stop(tmp_path: Path, other_status, block: str) -> None:
    ledger = _interrupted_execution(tmp_path)
    with ledger._transaction() as data:
        data["blocked"] = block
        if other_status is not None:
            data["operations"]["one/other"] = {**data["operations"]["one/a"], "id": "other", "status": other_status}
    ledger.abandon_unknown_execution("one", "a", expected_fingerprint="interrupted-request",
                                    authorization_reason="Owner authorized replacement")
    assert ledger.summary()["blocked"] == block
    ledger.attach_run("two", max_calls=60, max_tokens=1_500_000)
    with pytest.raises(OutcomeUnknown):
        reserve(ledger, "two", "b")
    if other_status is not None:
        assert ledger.operation("one", "other")["status"] == other_status
        with pytest.raises(OutcomeUnknown):
            ledger.close_run("one", "superseded")


def test_separate_run_requires_explicit_recovery_and_keeps_ordinary_guards(tmp_path: Path) -> None:
    ledger = _interrupted_execution(tmp_path, max_calls=2, max_tokens=130_000)
    ledger.attach_run("two", max_calls=1, max_tokens=100_000)
    with pytest.raises(OutcomeUnknown):
        reserve(ledger, "two", "b")
    with pytest.raises(OutcomeUnknown):
        ledger.close_run("one", "superseded")
    ledger.abandon_unknown_execution("one", "a", expected_fingerprint="interrupted-request",
                                    authorization_reason="Owner authorized separately logged run two")
    before = ledger.path.read_bytes()
    with pytest.raises(OutcomeUnknown):
        ledger.mark_dispatched("one", "a")
    with pytest.raises(ResearchRuntimeError, match="Cannot settle an abandoned"):
        ledger.settle("one", "a", input_tokens=10, output_tokens=5)
    with pytest.raises(ResearchRuntimeError, match="Cannot change an abandoned"):
        ledger.stop("one", "a", "Codex execution outcome unknown", unknown=True)
    with pytest.raises(ResearchRuntimeError, match="Only an unsettled outcome_unknown"):
        ledger.abandon_unknown_execution("one", "a", expected_fingerprint="interrupted-request",
                                        authorization_reason="Repeat authorization")
    assert ledger.path.read_bytes() == before
    ledger.close_run("one", "superseded")
    with pytest.raises(BudgetExceeded):
        reserve(ledger, "two", "too-large", tokens=14_000)
    reserve(ledger, "two", "b")
    with pytest.raises(BudgetExceeded):
        reserve(ledger, "two", "c")
    summary = ledger.summary()
    assert (summary["max_calls"], summary["max_tokens"]) == (2, 130_000)
    assert summary["charged_or_reserved_calls"] == 2 and summary["reported_or_reserved_tokens"] == 116_794
    assert summary["runs"]["one"]["status"] == "superseded"
    assert ledger.operation("one", "a")["status"] == "abandoned_unknown"


def test_fingerprints_settlement_and_reported_overrun_are_not_mutable(tmp_path: Path) -> None:
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=4, max_tokens=100)
    ledger.attach_run("one", max_calls=4, max_tokens=100)
    reserve(ledger, "one", "a")
    with pytest.raises(ResearchRuntimeError, match="another request"):
        ledger.reserve("one", "a", "changed", "research", input_tokens=1, output_tokens=1, metadata={})
    ledger.mark_dispatched("one", "a")
    ledger.settle("one", "a", input_tokens=15, output_tokens=15)
    ledger.settle("one", "a", input_tokens=15, output_tokens=15)
    with pytest.raises(ResearchRuntimeError, match="usage changed"):
        ledger.settle("one", "a", input_tokens=16, output_tokens=15)
    assert ledger.summary()["blocked"] == "reported tokens exceeded local reservation"
    with pytest.raises(OutcomeUnknown):
        reserve(ledger, "one", "b")


def test_protected_reviewer_calls_are_consumed_once_not_replenished(tmp_path: Path) -> None:
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=3, max_tokens=100)
    ledger.attach_run("one", max_calls=3, max_tokens=100)
    ledger.protect("one", "review", 2, tokens_per_call=20)
    reserve(ledger, "one", "r", "review")
    reserve(ledger, "one", "r", "review")
    ledger.protect("one", "review", 2, tokens_per_call=20)
    assert ledger.summary()["runs"]["one"]["protected_calls"]["review"]["remaining"] == 1
    with pytest.raises(ResearchRuntimeError, match="allowance changed"):
        ledger.protect("one", "review", 3, tokens_per_call=20)


@pytest.mark.parametrize("value", [True, -1, 1.5])
def test_invalid_guard_units_are_rejected(tmp_path: Path, value) -> None:
    with pytest.raises(ValueError):
        CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=value)


def test_review_token_floor_survives_research_spending_and_current_review_call(tmp_path: Path) -> None:
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=5, max_tokens=100)
    ledger.attach_run("one", max_calls=5, max_tokens=100)
    ledger.protect("one", "review", 2, tokens_per_call=20)
    with pytest.raises(BudgetExceeded):
        reserve(ledger, "one", "too-large", tokens=51)
    reserve(ledger, "one", "research", tokens=40)
    ledger.mark_dispatched("one", "research")
    ledger.settle("one", "research", input_tokens=40, output_tokens=10)
    reserve(ledger, "one", "review-a", "review")
    ledger.mark_dispatched("one", "review-a")
    ledger.settle("one", "review-a", input_tokens=10, output_tokens=5)
    with pytest.raises(BudgetExceeded):
        reserve(ledger, "one", "research-b")
    reserve(ledger, "one", "review-b", "review")
    assert ledger.summary()["reported_or_reserved_tokens"] == 85


def _local_rejection(tmp_path: Path, *, stdout: bytes = b"", stderr: bytes | None = None):
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=3, max_tokens=100)
    ledger.attach_run("one", max_calls=3, max_tokens=100)
    request = {"run_id": "one", "operation_id": "a", "execution": {
        "cli_version": "codex-cli 0.167.0",
        "executable_sha256": "edfdd48f8b458af0906e507b4cb05217b326c3d6e515e9f024e05e3b8d650f70"}}
    fingerprint = digest(request)
    ledger.reserve("one", "a", fingerprint, "research", input_tokens=10, output_tokens=10, metadata={})
    ledger.mark_dispatched("one", "a")
    ledger.stop("one", "a", "Codex failed; reported usage is unavailable", unknown=True)
    folder = tmp_path / "run/model-operations/a"
    atomic_json(folder / "codex-request.json", request)
    atomic_json(folder / "codex-dispatch.json", {"request_fingerprint": fingerprint, "argv": [
        "codex.exe", "-c", "model_providers.openai.request_max_retries=0", "-c", "model_providers.openai.stream_max_retries=0"]})
    error = stderr if stderr is not None else (
        b"Error loading config.toml: model_providers contains reserved built-in provider IDs: `openai`. "
        b"Built-in providers cannot be overridden. Rename your custom provider (for example, `openai-custom`).\n"
        b"in `model_providers`\n\n")
    atomic_json(folder / "codex-response-receipt.json", {
        "request_fingerprint": fingerprint, "returncode": 1, "redacted": False,
        "stdout_base64": base64.b64encode(stdout).decode(), "stdout_sha256": sha256(stdout).hexdigest(),
        "stderr_base64": base64.b64encode(error).decode(), "stderr_sha256": sha256(error).hexdigest(),
        "final_base64": None, "final_sha256": None,
    })
    return ledger


def test_exact_pre_inference_loader_rejection_can_be_reconciled_without_resetting_guards(tmp_path: Path) -> None:
    ledger = _local_rejection(tmp_path)
    ledger.reconcile_local_config_rejection("one", "a", tmp_path / "run")
    ledger.reconcile_local_config_rejection("one", "a", tmp_path / "run")
    summary = ledger.summary()
    assert summary["blocked"] is None
    assert summary["charged_or_reserved_calls"] == 1
    assert summary["reported_or_reserved_tokens"] == 0
    assert summary["max_calls"] == 3 and summary["max_tokens"] == 100
    assert summary["operations"][0]["status"] == "local_config_rejected"
    assert summary["local_reconciliations"]["one/a"]["attempted_invocation_still_counted"]
    reserve(ledger, "one", "b")


@pytest.mark.parametrize("stdout,stderr", [
    (b'{"type":"turn.started"}\n', None), (b"", b"Request timed out"),
    (b"", b"credit_balance_exhausted"),
])
def test_unknown_or_provider_failure_cannot_be_reconciled_as_local_zero_usage(tmp_path: Path, stdout, stderr) -> None:
    ledger = _local_rejection(tmp_path, stdout=stdout, stderr=stderr)
    with pytest.raises(ResearchRuntimeError, match="does not prove"):
        ledger.reconcile_local_config_rejection("one", "a", tmp_path / "run")
    assert ledger.summary()["reported_or_reserved_tokens"] == 20
    assert ledger.summary()["blocked"]


def _schema_rejection(tmp_path: Path):
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "campaign", max_calls=3, max_tokens=100)
    ledger.attach_run("one", max_calls=3, max_tokens=100)
    execution = {"executable": "codex.exe", "cli_version": "test"}
    request = {"run_id": "one", "operation_id": "a", "execution": execution, "role": "writer"}
    fingerprint = digest(request)
    ledger.reserve("one", "a", fingerprint, "writer", input_tokens=10, output_tokens=10,
                   metadata={"execution": execution})
    ledger.mark_dispatched("one", "a")
    ledger.stop("one", "a", "Codex failed; reported usage is unavailable", unknown=True)
    folder = tmp_path / "run/model-operations/a"
    atomic_json(folder / "codex-request.json", request)
    atomic_json(folder / "codex-dispatch.json", {
        "argv": ["codex.exe", "exec", "--json"], "request_fingerprint": fingerprint,
        "dispatched_at": "2026-11-20T01:50:43+00:00",
    })
    error = json.dumps({"type": "error", "error": {
        "message": "Invalid schema: oneOf is not permitted when strict is true.",
        "type": "invalid_request_error", "param": "text.format.schema", "code": "invalid_json_schema",
    }, "status": 400})
    events = [{"type": "thread.started", "thread_id": "test-thread"}, {"type": "turn.started"},
              {"type": "error", "message": error}, {"type": "turn.failed", "error": {"message": error}}]
    stdout = ("\n".join(json.dumps(event) for event in events) + "\n").encode()
    receipt = {
        "request_fingerprint": fingerprint, "returncode": 1, "redacted": False,
        "stdout_base64": base64.b64encode(stdout).decode(), "stdout_sha256": sha256(stdout).hexdigest(),
        "stderr_base64": "", "stderr_sha256": sha256(b"").hexdigest(),
        "final_base64": None, "final_sha256": None, "dispatched_at": "2026-11-20T01:50:43+00:00",
    }
    atomic_json(folder / "codex-response-receipt.json", receipt)
    return ledger, folder, receipt, events


def _save_schema_events(folder: Path, receipt, events) -> None:
    stdout = ("\n".join(json.dumps(event) for event in events) + "\n").encode()
    receipt.update(stdout_base64=base64.b64encode(stdout).decode(), stdout_sha256=sha256(stdout).hexdigest())
    atomic_json(folder / "codex-response-receipt.json", receipt)


def test_schema_rejection_acknowledges_failure_without_releasing_unknown_usage(tmp_path: Path) -> None:
    ledger, _, _, _ = _schema_rejection(tmp_path)
    before = ledger.summary()
    ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")
    ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")
    after = ledger.summary()
    assert after["blocked"] is None
    assert after["charged_or_reserved_calls"] == before["charged_or_reserved_calls"] == 1
    assert after["reported_or_reserved_tokens"] == before["reported_or_reserved_tokens"] == 20
    assert (after["max_calls"], after["max_tokens"]) == (3, 100)
    operation = after["operations"][0]
    assert operation["status"] == "schema_rejected"
    assert operation["input_tokens"] is operation["output_tokens"] is operation["cached_tokens"] is None
    proof = after["schema_reconciliations"]["one/a"]
    assert proof["retained_reserved_tokens"] == 20 and proof["reported_usage"] == "unavailable"
    reserve(ledger, "one", "b")
    ledger.close_run("one")


@pytest.mark.parametrize("mutation", [
    "extra_item", "extra_usage", "completed", "missing_event", "mismatched_errors",
    "wrong_code", "wrong_status", "wrong_type", "wrong_param", "malformed_provider", "embedded_usage",
    "stderr", "redacted", "final", "raw_hash", "wrong_fingerprint", "wrong_dispatch",
    "wrong_timestamp", "malformed_base64",
])
def test_other_native_outcomes_never_reconcile_as_schema_rejection(tmp_path: Path, mutation: str) -> None:
    ledger, folder, receipt, events = _schema_rejection(tmp_path)
    if mutation == "extra_item":
        events.insert(2, {"type": "item.completed", "item": {"text": "something"}})
    elif mutation == "extra_usage":
        events.append({"type": "turn.completed", "usage": {"input_tokens": 1}})
    elif mutation == "completed":
        events[-1] = {"type": "turn.completed"}
    elif mutation == "missing_event":
        events.pop(1)
    elif mutation == "mismatched_errors":
        events[-1]["error"]["message"] = "{}"
    elif mutation.startswith("wrong_") and mutation not in {"wrong_fingerprint", "wrong_dispatch", "wrong_timestamp"}:
        error = json.loads(events[2]["message"])
        field = mutation.removeprefix("wrong_")
        if field == "status":
            error["status"] = 429
        else:
            error["error"][field] = "other"
        events[2]["message"] = events[-1]["error"]["message"] = json.dumps(error)
    elif mutation == "malformed_provider":
        events[2]["message"] = events[-1]["error"]["message"] = "not JSON"
    elif mutation == "embedded_usage":
        events[2]["usage"] = {"input_tokens": 1}
    _save_schema_events(folder, receipt, events)
    if mutation == "stderr":
        receipt.update(stderr_base64=base64.b64encode(b"warning").decode(), stderr_sha256=sha256(b"warning").hexdigest())
    elif mutation == "redacted":
        receipt["redacted"] = True
    elif mutation == "final":
        receipt.update(final_base64="e30=", final_sha256=sha256(b"{}").hexdigest())
    elif mutation == "raw_hash":
        receipt["stdout_sha256"] = "0" * 64
    elif mutation == "wrong_fingerprint":
        receipt["request_fingerprint"] = "other"
    elif mutation == "wrong_timestamp":
        receipt["dispatched_at"] = "other"
    elif mutation == "malformed_base64":
        receipt["stdout_base64"] = "not base64"
    elif mutation == "wrong_dispatch":
        path = folder / "codex-dispatch.json"
        dispatch = json.loads(path.read_text())
        dispatch["request_fingerprint"] = "other"
        atomic_json(path, dispatch)
    atomic_json(folder / "codex-response-receipt.json", receipt)
    with pytest.raises(ResearchRuntimeError, match="does not prove"):
        ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")
    assert ledger.summary()["blocked"] == "Codex failed; reported usage is unavailable"
    assert ledger.operation("one", "a")["status"] == "outcome_unknown"


def test_schema_reconciliation_cannot_clear_another_stop_or_uncertain_operation(tmp_path: Path) -> None:
    ledger, _, _, _ = _schema_rejection(tmp_path)
    with ledger._transaction() as data:
        data["blocked"] = "reported tokens exceeded local reservation"
    ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")
    assert ledger.summary()["blocked"] == "reported tokens exceeded local reservation"
    # Deliberately construct persisted conflicting uncertainty, without relaxing
    # reserve/dispatch guards in the production API.
    with ledger._transaction() as data:
        data["blocked"] = "Codex failed; reported usage is unavailable"
        data["operations"]["one/other"] = {**data["operations"]["one/a"], "id": "other", "status": "outcome_unknown"}
        data["operations"]["one/a"]["status"] = "outcome_unknown"
        del data["schema_reconciliations"]["one/a"]
    ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")
    assert ledger.summary()["blocked"] == "Codex failed; reported usage is unavailable"


@pytest.mark.parametrize("record", ["codex-request.json", "codex-dispatch.json", "codex-response-receipt.json"])
def test_schema_reconciliation_binds_original_raw_records_on_repeat(tmp_path: Path, record: str) -> None:
    ledger, folder, _, _ = _schema_rejection(tmp_path)
    ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")
    path = folder / record
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ResearchRuntimeError, match="acknowledgement changed"):
        ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")


def test_actual_saved_core02_schema_receipt_qualifies_without_touching_live_ledger(tmp_path: Path) -> None:
    run_dir = Path("artifacts/runs/research-codex-guide-core-wpl-school-02")
    operation_id = "zone-western-plaguelands-guide-draft-0-1"
    folder = run_dir / "model-operations" / operation_id
    if not folder.exists():
        pytest.skip("Local investigation receipt is not shipped as a test fixture")
    request = json.loads((folder / "codex-request.json").read_text(encoding="utf-8"))
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "offline-proof", max_calls=1, max_tokens=100_000)
    ledger.attach_run(request["run_id"], max_calls=1, max_tokens=100_000)
    ledger.reserve(request["run_id"], operation_id, digest(request), request["role"],
                   input_tokens=48_273, output_tokens=18_000, metadata={"execution": request["execution"]})
    ledger.mark_dispatched(request["run_id"], operation_id)
    ledger.stop(request["run_id"], operation_id, "Codex failed; reported usage is unavailable", unknown=True)
    ledger.reconcile_schema_rejection(request["run_id"], operation_id, run_dir)
    assert ledger.summary()["reported_or_reserved_tokens"] == 66_273
    assert ledger.summary()["blocked"] is None


def test_reconciled_schema_rejection_has_a_read_only_exact_full_charge_proof(tmp_path: Path) -> None:
    from copy import deepcopy

    from pipeline.research.codex_runtime import verify_schema_reconciliation

    ledger, _, _, _ = _schema_rejection(tmp_path)
    ledger.reconcile_schema_rejection("one", "a", tmp_path / "run")
    before = ledger.path.read_bytes()
    data = json.loads(before)
    proof = verify_schema_reconciliation(data, "one", "a", tmp_path / "run")
    assert proof == data["schema_reconciliations"]["one/a"]
    assert proof["retained_reserved_tokens"] == 20
    for defect in ("missing", "charge", "completed", "usage", "proof"):
        changed = deepcopy(data)
        if defect == "missing":
            changed["schema_reconciliations"].clear()
        elif defect == "charge":
            changed["operations"]["one/a"]["reserved_tokens"] = 0
        elif defect == "completed":
            changed["operations"]["one/a"]["status"] = "completed"
        elif defect == "usage":
            changed["operations"]["one/a"]["input_tokens"] = 0
        else:
            changed["schema_reconciliations"]["one/a"]["receipt_sha256"] = "0" * 64
        with pytest.raises(ResearchRuntimeError):
            verify_schema_reconciliation(changed, "one", "a", tmp_path / "run")
    assert ledger.path.read_bytes() == before
