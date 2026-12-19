"""Separate subscription execution guards; token/call units are not credit billing.

The small JSON ledger is protected by an OS-owned lock and atomic replacement.
It is deliberately separate from the API dollar ledger. Explicit reconciliation
only acknowledges narrowly proven failures; it never retries an execution.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pipeline.research.runtime import (
    BudgetExceeded,
    OutcomeUnknown,
    ResearchRuntimeError,
    atomic_json,
    digest,
    run_lock,
    safe_id,
)


def _count(value: int, label: str, *, positive: bool = False) -> int:
    if type(value) is not int or value < int(positive):
        raise ValueError(f"{label} must be a {'positive' if positive else 'nonnegative'} integer")
    return value


def schema_rejection_receipt_proof(run_id: str, operation_id: str, run_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Authenticate the existing exact four-event provider rejection, read-only."""
    folder = Path(run_dir) / "model-operations" / safe_id(operation_id)
    try:
        raw_request = (folder / "codex-request.json").read_bytes()
        raw_dispatch = (folder / "codex-dispatch.json").read_bytes()
        raw_receipt = (folder / "codex-response-receipt.json").read_bytes()
        request, dispatch, receipt = (json.loads(raw) for raw in (raw_request, raw_dispatch, raw_receipt))
        stdout = base64.b64decode(receipt["stdout_base64"], validate=True)
        stderr = base64.b64decode(receipt["stderr_base64"], validate=True)
        events = [json.loads(line) for line in stdout.decode("utf-8").splitlines()]
        if (len(events) != 4
                or [event.get("type") for event in events]
                != ["thread.started", "turn.started", "error", "turn.failed"]
                or set(events[0]) != {"type", "thread_id"}
                or not isinstance(events[0]["thread_id"], str) or not events[0]["thread_id"].strip()
                or set(events[1]) != {"type"} or set(events[2]) != {"type", "message"}
                or set(events[3]) != {"type", "error"} or set(events[3]["error"]) != {"message"}):
            raise ValueError("Unexpected native event sequence")
        provider_error = json.loads(events[2]["message"])
        repeated_error = json.loads(events[3]["error"]["message"])
        detail = provider_error["error"]
        if (provider_error != repeated_error or set(provider_error) != {"type", "error", "status"}
                or provider_error["type"] != "error" or type(provider_error["status"]) is not int
                or provider_error["status"] != 400
                or set(detail) != {"message", "type", "param", "code"}
                or detail["type"] != "invalid_request_error" or detail["param"] != "text.format.schema"
                or detail["code"] != "invalid_json_schema"
                or not isinstance(detail["message"], str) or not detail["message"].strip()
                or stderr != b"" or receipt["final_base64"] is not None
                or receipt["final_sha256"] is not None or receipt["redacted"] is not False
                or type(receipt["returncode"]) is not int or receipt["returncode"] != 1
                or sha256(stdout).hexdigest() != receipt["stdout_sha256"]
                or sha256(stderr).hexdigest() != receipt["stderr_sha256"]):
            raise ValueError("Unexpected provider rejection or acknowledgement")
        fingerprint = digest(request)
        if (request["run_id"] != run_id or request["operation_id"] != operation_id
                or receipt["request_fingerprint"] != fingerprint
                or dispatch["request_fingerprint"] != fingerprint
                or receipt["dispatched_at"] != dispatch["dispatched_at"]
                or not dispatch["argv"] or dispatch["argv"][0] != request["execution"]["executable"]):
            raise ValueError("Acknowledgement does not bind the original dispatch")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ResearchRuntimeError("Receipt does not prove the exact provider schema rejection") from exc
    proof = {
        "request_sha256": sha256(raw_request).hexdigest(),
        "dispatch_sha256": sha256(raw_dispatch).hexdigest(),
        "receipt_sha256": sha256(raw_receipt).hexdigest(),
        "request_fingerprint": fingerprint,
    }
    return proof, request


def verify_schema_reconciliation(data: Mapping[str, Any], run_id: str, operation_id: str, run_dir: Path) -> dict[str, Any]:
    """Read an acknowledged rejection without refunding or completing its call."""
    proof, request = schema_rejection_receipt_proof(run_id, operation_id, run_dir)
    key = f"{safe_id(run_id)}/{safe_id(operation_id)}"
    operation = data.get("operations", {}).get(key)
    if (not isinstance(operation, dict) or operation.get("status") != "schema_rejected"
            or operation.get("run") != run_id or operation.get("id") != operation_id
            or operation.get("fingerprint") != proof["request_fingerprint"]
            or operation.get("role") != request.get("role")
            or operation.get("metadata", {}).get("execution") != request["execution"]
            or any(operation.get(name) is not None for name in ("input_tokens", "output_tokens", "cached_tokens"))
            or type(operation.get("reserved_tokens")) is not int or operation["reserved_tokens"] < 0):
        raise ResearchRuntimeError("No matching fully charged schema-rejected operation")
    expected = {**proof, "reason": "Verified native provider structured-output schema rejection",
        "attempted_invocation_still_counted": True, "retained_reserved_tokens": operation["reserved_tokens"],
        "reported_usage": "unavailable"}
    if data.get("schema_reconciliations", {}).get(key) != expected:
        raise ResearchRuntimeError("Known schema rejection acknowledgement changed")
    return expected


class CodexCampaignLedger:
    """Durable caps on Codex executions and reported-or-reserved tokens.

    A CLI execution may involve internal provider activity that is not individually
    exposed. These caps are local guards, never a promise about billed credits.
    """

    accounting = "codex_subscription"

    def __init__(
        self, path: Path, campaign_id: str, *, max_calls: int = 300,
        max_tokens: int = 10_000_000, require_existing: bool = False,
    ) -> None:
        self.path = Path(path)
        self.campaign_id = safe_id(campaign_id)
        _count(max_calls, "Campaign calls", positive=True)
        _count(max_tokens, "Campaign tokens", positive=True)
        with run_lock(self.path.with_name(self.path.name + ".lock")):
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if (data.get("schema_version") != "codex_subscription_ledger.v1"
                        or data.get("campaign_id") != self.campaign_id
                        or data.get("max_calls") != max_calls or data.get("max_tokens") != max_tokens):
                    raise ResearchRuntimeError("Codex campaign identity or fixed guards changed")
            else:
                if require_existing:
                    raise ResearchRuntimeError("Existing Codex campaign ledger is missing")
                atomic_json(self.path, {
                    "schema_version": "codex_subscription_ledger.v1",
                    "accounting": self.accounting, "campaign_id": self.campaign_id,
                    "max_calls": max_calls, "max_tokens": max_tokens,
                    "blocked": None, "runs": {}, "operations": {},
                })

    @contextmanager
    def _transaction(self) -> Iterator[dict[str, Any]]:
        with run_lock(self.path.with_name(self.path.name + ".lock")):
            data = json.loads(self.path.read_text(encoding="utf-8"))
            yield data
            atomic_json(self.path, data)

    @staticmethod
    def _key(run_id: str, operation_id: str) -> str:
        return f"{safe_id(run_id)}/{safe_id(operation_id)}"

    @staticmethod
    def _totals(data: dict[str, Any], run_id: str | None = None) -> tuple[int, int]:
        operations = [op for op in data["operations"].values() if run_id is None or op["run"] == run_id]
        return len(operations), sum(
            op["reserved_tokens"] if op["input_tokens"] is None else op["input_tokens"] + op["output_tokens"]
            for op in operations
        )

    def bind_shared_allocation(self, parent_manifest_sha256: str, *, ancestor_run_id: str,
                               members: list[str], max_calls: int, max_tokens: int,
                               active_child_run_id: str | None = None) -> None:
        """Opt in authenticated linked runs to one original run's finite pool.

        The entry-prefix service qualifies ancestry before calling this host-only
        method. Registration adds members, never rewrites usage or old run caps.
        """
        if not re.fullmatch(r"[a-f0-9]{64}", parent_manifest_sha256):
            raise ValueError("Shared allocation requires its exact parent manifest hash")
        _count(max_calls, "Shared calls", positive=True)
        _count(max_tokens, "Shared tokens", positive=True)
        selected = {safe_id(member) for member in members} | {safe_id(ancestor_run_id)}
        with self._transaction() as data:
            ancestor = data["runs"].get(ancestor_run_id)
            if ancestor is None or (ancestor["max_calls"], ancestor["max_tokens"]) != (max_calls, max_tokens):
                raise ResearchRuntimeError("Shared allocation differs from the original run guards")
            groups = data.setdefault("shared_allocations", {})
            previous = groups.get(parent_manifest_sha256)
            identity = {"ancestor_run_id": ancestor_run_id, "max_calls": max_calls, "max_tokens": max_tokens}
            if previous is not None and any(previous[key] != value for key, value in identity.items()):
                raise ResearchRuntimeError("Shared allocation identity changed")
            if any(selected & set(group["members"]) for key, group in groups.items() if key != parent_manifest_sha256):
                raise ResearchRuntimeError("A linked run already belongs to another shared allocation")
            selected |= set(previous["members"]) if previous is not None else set()
            active_child = previous.get("admitted_run_id") if previous is not None else None
            if active_child_run_id is not None:
                safe_id(active_child_run_id)
                if active_child is not None and active_child != active_child_run_id and (
                        active_child not in data["runs"] or data["runs"][active_child]["status"] == "active"):
                    raise ResearchRuntimeError("Original shared allocation already has an unfinished child")
                active_child = active_child_run_id
            used, tokens = self._member_totals(data, selected)
            if used > max_calls or tokens > max_tokens:
                raise BudgetExceeded("Existing linked usage exceeds its original shared allocation")
            groups[parent_manifest_sha256] = {**identity, "members": sorted(selected),
                **({"admitted_run_id": active_child} if active_child is not None else {})}

    @staticmethod
    def _member_totals(data: dict[str, Any], members: set[str]) -> tuple[int, int]:
        counts = [CodexCampaignLedger._totals(data, member) for member in members]
        return sum(row[0] for row in counts), sum(row[1] for row in counts)

    def join_shared_allocation(self, run_id: str, parent_manifest_sha256: str, *,
                               authenticated_parent_run_id: str | None = None) -> bool:
        """An authenticated correction joins an already opted-in root only."""
        safe_id(run_id)
        with self._transaction() as data:
            groups = data.get("shared_allocations", {})
            group = groups.get(parent_manifest_sha256)
            group_key = parent_manifest_sha256
            if group is None and authenticated_parent_run_id is not None:
                safe_id(authenticated_parent_run_id)
                matches = [(key, item) for key, item in groups.items()
                    if authenticated_parent_run_id in item["members"]]
                if len(matches) > 1:
                    raise ResearchRuntimeError("Authenticated parent belongs to conflicting shared allocations")
                if matches:
                    group_key, group = matches[0]
            if group is None:
                return False
            if any(run_id in other["members"] for key, other in groups.items() if key != group_key):
                raise ResearchRuntimeError("Correction belongs to another shared allocation")
            active = group.get("admitted_run_id")
            if active is not None and active != run_id and (
                    active not in data["runs"] or data["runs"][active]["status"] == "active"):
                raise ResearchRuntimeError("Original shared allocation already has an unfinished child")
            group["members"] = sorted(set(group["members"]) | {run_id})
            group["admitted_run_id"] = run_id
            return True

    @staticmethod
    def _check_shared_allocation(data: dict[str, Any], run_id: str, *, calls: int, tokens: int,
                                 exclude_role: str | None = None) -> None:
        for group in data.get("shared_allocations", {}).values():
            members = set(group["members"])
            if run_id not in members:
                continue
            used_calls, used_tokens = CodexCampaignLedger._member_totals(data, members)
            held_calls = held_tokens = 0
            for member in members:
                for role, protection in data["runs"].get(member, {}).get("protected_calls", {}).items():
                    if member == run_id and role == exclude_role:
                        continue
                    held_calls += protection["remaining"]
                    held_tokens += protection["remaining"] * protection["tokens_per_call"]
            if used_calls + held_calls + calls > group["max_calls"] or used_tokens + held_tokens + tokens > group["max_tokens"]:
                raise BudgetExceeded("Codex original shared allocation call-token guard reached")

    def increase_campaign_limits(self, *, max_calls: int, max_tokens: int, authorization_reason: str) -> None:
        """Explicitly raise campaign guards between runs, without resetting usage.

        This is an authorized amendment, never automatic budget recovery. Every
        run, operation, reservation and failure record stays intact. Reopening
        the ledger still requires the exact newly recorded limits.
        """
        _count(max_calls, "Campaign calls", positive=True)
        _count(max_tokens, "Campaign tokens", positive=True)
        if not isinstance(authorization_reason, str) or not authorization_reason.strip():
            raise ValueError("A nonblank authorization reason is required to increase campaign limits")
        with self._transaction() as data:
            previous = {"max_calls": data["max_calls"], "max_tokens": data["max_tokens"]}
            increased = {"max_calls": max_calls, "max_tokens": max_tokens}
            if (max_calls < previous["max_calls"] or max_tokens < previous["max_tokens"]
                    or increased == previous):
                raise ValueError("Campaign limits must increase monotonically without decreasing either guard")
            if (data["blocked"] is not None
                    or any(run["status"] == "active" for run in data["runs"].values())
                    or any(operation["status"] in {"dispatched", "outcome_unknown"}
                           for operation in data["operations"].values())):
                raise ResearchRuntimeError("Campaign limit amendment requires no active runs, blocked state or uncertain executions")
            data["max_calls"], data["max_tokens"] = max_calls, max_tokens
            data.setdefault("campaign_limit_amendments", []).append({
                "previous": previous, "increased": increased,
                "amended_at_utc": datetime.now(UTC).isoformat(),
                "authorization_reason": authorization_reason.strip(),
            })

    def attach_run(self, run_id: str, *, max_calls: int = 60, max_tokens: int = 1_500_000) -> None:
        safe_id(run_id)
        _count(max_calls, "Run calls", positive=True)
        _count(max_tokens, "Run tokens", positive=True)
        with self._transaction() as data:
            if max_calls > data["max_calls"] or max_tokens > data["max_tokens"]:
                raise BudgetExceeded("A Codex run cannot increase the campaign guard")
            previous = data["runs"].get(run_id)
            if previous is not None:
                if previous["max_calls"] != max_calls or previous["max_tokens"] != max_tokens:
                    raise ResearchRuntimeError("Codex run guards changed")
                return
            data["runs"][run_id] = {"max_calls": max_calls, "max_tokens": max_tokens,
                                    "status": "active", "protected_calls": {}}

    def protect(self, run_id: str, role: str, calls: int, *, tokens_per_call: int = 58_000) -> None:
        _count(calls, "Protected calls")
        _count(tokens_per_call, "Protected tokens per call", positive=True)
        with self._transaction() as data:
            run = data["runs"].get(run_id)
            if run is None:
                raise ResearchRuntimeError("Attach an active Codex run before protecting review calls")
            previous = run["protected_calls"].get(role)
            if previous is not None:
                if previous["original"] != calls or previous["tokens_per_call"] != tokens_per_call:
                    raise ResearchRuntimeError("Protected Codex role allowance changed")
                return
            if run["status"] != "active":
                raise ResearchRuntimeError("New protected allowances require an active Codex run")
            used, used_tokens = self._totals(data, run_id)
            held = sum(item["remaining"] for item in run["protected_calls"].values())
            held_tokens = sum(item["remaining"] * item["tokens_per_call"] for item in run["protected_calls"].values())
            campaign_used, campaign_tokens = self._totals(data)
            campaign_held = sum(item["remaining"] for row in data["runs"].values()
                                for item in row["protected_calls"].values())
            campaign_held_tokens = sum(item["remaining"] * item["tokens_per_call"] for row in data["runs"].values()
                                       for item in row["protected_calls"].values())
            if (used + held + calls > run["max_calls"] or campaign_used + campaign_held + calls > data["max_calls"]
                    or used_tokens + held_tokens + calls * tokens_per_call > run["max_tokens"]
                    or campaign_tokens + campaign_held_tokens + calls * tokens_per_call > data["max_tokens"]):
                raise BudgetExceeded("Codex independent review call protection does not fit")
            self._check_shared_allocation(data, run_id, calls=calls, tokens=calls * tokens_per_call)
            run["protected_calls"][role] = {"original": calls, "remaining": calls, "tokens_per_call": tokens_per_call}

    def release_protection(self, run_id: str, role: str, *, reason: str) -> None:
        """Release definitively unused role slots without closing a parent run.

        Original allowances and every operation remain unchanged. In particular,
        this cannot refund a dispatched/unknown invocation or replenish a role.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Releasing protected calls requires a reason")
        with self._transaction() as data:
            run = data["runs"].get(run_id)
            if run is None:
                raise ResearchRuntimeError("No Codex run owns this protection")
            protected = run["protected_calls"].get(role)
            if protected is None:
                raise ResearchRuntimeError("No matching protected Codex role")
            if any(op["run"] == run_id and op["role"] == role
                   and op["status"] in {"dispatched", "outcome_unknown"}
                   for op in data["operations"].values()):
                raise OutcomeUnknown("Cannot release protection for an active or unknown role")
            remaining = protected["remaining"]
            if not remaining:
                return
            protected["remaining"] = 0
            data.setdefault("protection_releases", []).append({
                "run": run_id, "role": role, "released_calls": remaining,
                "original_calls": protected["original"], "tokens_per_call": protected["tokens_per_call"],
                "reason": reason.strip(), "released_at_utc": datetime.now(UTC).isoformat(),
            })

    def operation(self, run_id: str, operation_id: str) -> dict[str, Any] | None:
        with self._transaction() as data:
            operation = data["operations"].get(self._key(run_id, operation_id))
            return dict(operation) if operation is not None else None

    def reserve(
        self, run_id: str, operation_id: str, fingerprint: str, role: str, *,
        input_tokens: int, output_tokens: int, metadata: Mapping[str, Any],
    ) -> dict[str, Any]:
        key = self._key(run_id, operation_id)
        tokens = _count(input_tokens, "Input estimate") + _count(output_tokens, "Output guard")
        with self._transaction() as data:
            existing = data["operations"].get(key)
            if existing is not None:
                if existing["fingerprint"] != fingerprint or existing["role"] != role:
                    raise ResearchRuntimeError("Codex operation ID binds another request or role")
                return dict(existing)
            run = data["runs"].get(run_id)
            if run is None or run["status"] != "active":
                raise ResearchRuntimeError("Codex run is missing or closed")
            if data["blocked"]:
                raise OutcomeUnknown(f"Codex campaign stopped: {data['blocked']}")
            if any(op["status"] in {"dispatched", "outcome_unknown"} for op in data["operations"].values()):
                raise OutcomeUnknown("A Codex execution is in flight or has an unknown outcome")
            campaign_calls, campaign_tokens = self._totals(data)
            run_calls, run_tokens = self._totals(data, run_id)
            run_held = sum(item["remaining"] for name, item in run["protected_calls"].items() if name != role)
            campaign_held = sum(item["remaining"] for identifier, row in data["runs"].items()
                                for name, item in row["protected_calls"].items()
                                if identifier != run_id or name != role)
            run_held_tokens = sum(item["remaining"] * item["tokens_per_call"]
                                  for name, item in run["protected_calls"].items() if name != role)
            campaign_held_tokens = sum(item["remaining"] * item["tokens_per_call"]
                                       for identifier, row in data["runs"].items()
                                       for name, item in row["protected_calls"].items()
                                       if identifier != run_id or name != role)
            protected = run["protected_calls"].get(role)
            # A role consumes one protected call slot, not all of its future
            # protected token capacity, when making its current reservation.
            own_future_tokens = (max(0, protected["remaining"] - 1) * protected["tokens_per_call"]
                                 if protected is not None else 0)
            own_future_calls = max(0, protected["remaining"] - 1) if protected is not None else 0
            if (campaign_calls + campaign_held + 1 > data["max_calls"]
                    or run_calls + run_held + own_future_calls + 1 > run["max_calls"]
                    or campaign_calls + campaign_held + own_future_calls + 1 > data["max_calls"]
                    or campaign_tokens + campaign_held_tokens + own_future_tokens + tokens > data["max_tokens"]
                    or run_tokens + run_held_tokens + own_future_tokens + tokens > run["max_tokens"]):
                raise BudgetExceeded("Codex campaign/run call-token guard reached")
            self._check_shared_allocation(data, run_id, calls=own_future_calls + 1,
                tokens=own_future_tokens + tokens, exclude_role=role)
            if protected is not None and protected["remaining"]:
                protected["remaining"] -= 1
            operation = {"run": run_id, "id": operation_id, "fingerprint": fingerprint,
                         "role": role, "status": "reserved", "reserved_tokens": tokens,
                         "input_tokens": None, "output_tokens": None, "cached_tokens": None,
                         "metadata": dict(metadata)}
            data["operations"][key] = operation
            return dict(operation)

    def mark_dispatched(self, run_id: str, operation_id: str) -> None:
        with self._transaction() as data:
            run = data["runs"].get(run_id)
            operation = data["operations"].get(self._key(run_id, operation_id))
            if (data["blocked"] or run is None or run["status"] != "active"
                    or any(op["status"] in {"dispatched", "outcome_unknown"} for op in data["operations"].values())):
                raise OutcomeUnknown("Codex campaign is stopped or has an uncertain execution")
            if operation is None or operation["status"] != "reserved":
                raise OutcomeUnknown("Codex execution was already dispatched; replay its receipt")
            operation["status"] = "dispatched"

    def settle(
        self, run_id: str, operation_id: str, *, input_tokens: int, output_tokens: int,
        cached_tokens: int = 0, status: str = "completed",
    ) -> None:
        _count(input_tokens, "Reported input")
        _count(output_tokens, "Reported output")
        _count(cached_tokens, "Reported cached input")
        if cached_tokens > input_tokens:
            raise ValueError("Cached input exceeds reported total input")
        with self._transaction() as data:
            operation = data["operations"].get(self._key(run_id, operation_id))
            if operation is None:
                raise ResearchRuntimeError("Cannot settle an unreserved Codex execution")
            if operation["status"] == "abandoned_unknown":
                raise ResearchRuntimeError("Cannot settle an abandoned unknown Codex execution")
            reported = (input_tokens, output_tokens, cached_tokens)
            if operation["input_tokens"] is not None:
                if reported != (operation["input_tokens"], operation["output_tokens"], operation["cached_tokens"]):
                    raise ResearchRuntimeError("Codex usage changed after settlement")
                return
            operation.update(input_tokens=input_tokens, output_tokens=output_tokens,
                             cached_tokens=cached_tokens, status=status)
            if input_tokens + output_tokens > operation["reserved_tokens"]:
                data["blocked"] = "reported tokens exceeded local reservation"
            elif not any(op["status"] in {"dispatched", "outcome_unknown"} for op in data["operations"].values()):
                if data["blocked"] == "Codex execution outcome unknown":
                    data["blocked"] = None

    def stop(self, run_id: str, operation_id: str, reason: str, *, unknown: bool) -> None:
        with self._transaction() as data:
            operation = data["operations"].get(self._key(run_id, operation_id))
            if operation is not None and operation["status"] == "abandoned_unknown":
                raise ResearchRuntimeError("Cannot change an abandoned unknown Codex execution")
            data["blocked"] = reason
            if unknown and operation is not None and operation["input_tokens"] is None:
                operation["status"] = "outcome_unknown"

    def abandon_unknown_execution(
        self, run_id: str, operation_id: str, *, expected_fingerprint: str,
        authorization_reason: str,
    ) -> None:
        """Manually retire one uncertain execution while retaining its full charge.

        Authorization permits separately logged work to continue; it does not
        establish what the interrupted execution did or how many tokens it used.
        The original operation can never be dispatched or settled after this.
        """
        if not isinstance(authorization_reason, str) or not authorization_reason.strip():
            raise ValueError("A nonblank authorization reason is required to abandon an unknown execution")
        key = self._key(run_id, operation_id)
        with self._transaction() as data:
            operation = data["operations"].get(key)
            if operation is None or operation["fingerprint"] != expected_fingerprint:
                raise ResearchRuntimeError("No matching fingerprint for the unknown Codex execution")
            if (operation["status"] != "outcome_unknown"
                    or any(operation[name] is not None for name in ("input_tokens", "output_tokens", "cached_tokens"))):
                raise ResearchRuntimeError("Only an unsettled outcome_unknown execution can be abandoned")
            previous_status = operation["status"]
            operation["status"] = "abandoned_unknown"
            data.setdefault("unknown_execution_abandonments", []).append({
                "operation_key": key, "request_fingerprint": expected_fingerprint,
                "previous_status": previous_status, "new_status": operation["status"],
                "abandoned_at_utc": datetime.now(UTC).isoformat(),
                "authorization_reason": authorization_reason.strip(),
                "attempted_invocation_still_counted": True,
                "retained_reserved_tokens": operation["reserved_tokens"],
                "reported_usage": "unavailable",
            })
            if (data["blocked"] == "Codex execution outcome unknown"
                    and not any(op["status"] in {"dispatched", "outcome_unknown"}
                                for op in data["operations"].values())):
                data["blocked"] = None

    def close_run(self, run_id: str, status: Literal["complete", "incomplete", "superseded"] = "incomplete") -> None:
        if status not in {"complete", "incomplete", "superseded"}:
            raise ValueError("Invalid Codex terminal run state")
        with self._transaction() as data:
            run = data["runs"].get(run_id)
            if run is None:
                raise ResearchRuntimeError("No Codex run to close")
            if any(op["run"] == run_id and op["status"] in {"dispatched", "outcome_unknown"}
                   for op in data["operations"].values()):
                raise OutcomeUnknown("An uncertain Codex execution prevents closing its run")
            if run["status"] != "active" and run["status"] != status:
                raise ResearchRuntimeError("Codex terminal run status changed")
            run["status"] = status
            for item in run["protected_calls"].values():
                item["remaining"] = 0

    def reconcile_local_config_rejection(self, run_id: str, operation_id: str, run_dir: Path) -> None:
        """Recognize the observed pre-inference native config-loader rejection.

        This is not a general way to clear failed or uncertain executions. The
        original request/dispatch/acknowledgement must prove this exact local
        failure. The attempted invocation remains counted; only its unused token
        reservation is reconciled to zero. All evidence and fixed caps survive.
        """
        key = self._key(run_id, operation_id)
        folder = Path(run_dir) / "model-operations" / safe_id(operation_id)
        request = json.loads((folder / "codex-request.json").read_text(encoding="utf-8"))
        dispatch = json.loads((folder / "codex-dispatch.json").read_text(encoding="utf-8"))
        receipt_path = folder / "codex-response-receipt.json"
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        stdout = base64.b64decode(receipt["stdout_base64"], validate=True)
        stderr = base64.b64decode(receipt["stderr_base64"], validate=True)
        expected_error = (
            b"Error loading config.toml: model_providers contains reserved built-in provider IDs: `openai`. "
            b"Built-in providers cannot be overridden. Rename your custom provider (for example, `openai-custom`).\n"
            b"in `model_providers`"
        )
        if (stdout != b"" or stderr.strip() != expected_error
                or receipt.get("final_base64") is not None or receipt.get("final_sha256") is not None
                or receipt.get("redacted") is not False
                or type(receipt.get("returncode")) is not int or receipt["returncode"] == 0
                or sha256(stdout).hexdigest() != receipt.get("stdout_sha256")
                or sha256(stderr).hexdigest() != receipt.get("stderr_sha256")
                or not {"model_providers.openai.request_max_retries=0", "model_providers.openai.stream_max_retries=0"}
                    .issubset(dispatch.get("argv", []))):
            raise ResearchRuntimeError("Receipt does not prove the exact local pre-inference config rejection")
        fingerprint = digest(request)
        if (request.get("run_id") != run_id or request.get("operation_id") != operation_id
                or receipt.get("request_fingerprint") != fingerprint
                or dispatch.get("request_fingerprint") != fingerprint
                or request.get("execution", {}).get("cli_version") != "codex-cli 0.167.0"
                or request.get("execution", {}).get("executable_sha256")
                    != "edfdd48f8b458af0906e507b4cb05217b326c3d6e515e9f024e05e3b8d650f70"):
            raise ResearchRuntimeError("Local rejection proof does not bind the original execution")
        receipt_hash = sha256(receipt_path.read_bytes()).hexdigest()
        with self._transaction() as data:
            operation = data["operations"].get(key)
            if operation is None or operation["fingerprint"] != fingerprint:
                raise ResearchRuntimeError("No matching reserved Codex operation to reconcile")
            prior = data.setdefault("local_reconciliations", {}).get(key)
            if prior is not None:
                if prior["receipt_sha256"] != receipt_hash:
                    raise ResearchRuntimeError("Known local rejection acknowledgement changed")
                return
            if (operation["status"] not in {"dispatched", "outcome_unknown"}
                    or operation["input_tokens"] is not None):
                raise ResearchRuntimeError("Only this unsettled local rejection can be reconciled")
            operation.update(status="local_config_rejected", input_tokens=0, output_tokens=0, cached_tokens=0)
            data["local_reconciliations"][key] = {
                "reason": "Verified native reserved-builtin config rejection before inference",
                "receipt_sha256": receipt_hash, "request_fingerprint": fingerprint,
                "released_reserved_tokens": operation["reserved_tokens"],
                "attempted_invocation_still_counted": True,
            }
            if (data["blocked"] == "Codex failed; reported usage is unavailable"
                    and not any(op["status"] in {"dispatched", "outcome_unknown"}
                                for op in data["operations"].values())):
                data["blocked"] = None

    def reconcile_schema_rejection(self, run_id: str, operation_id: str, run_dir: Path) -> None:
        """Acknowledge the exact native structured-output schema rejection.

        This only recognizes the observed four-event provider rejection, not an
        interrupted execution or a general provider failure. Reported usage is
        unavailable, so its call and entire token reservation remain charged to
        the local guards. A corrected request must use a new operation ID.
        """
        key = self._key(run_id, operation_id)
        proof, request = schema_rejection_receipt_proof(run_id, operation_id, run_dir)
        fingerprint = proof["request_fingerprint"]
        with self._transaction() as data:
            operation = data["operations"].get(key)
            if (operation is None or operation["fingerprint"] != fingerprint
                    or operation["role"] != request.get("role")
                    or operation["metadata"].get("execution") != request["execution"]):
                raise ResearchRuntimeError("No matching reserved Codex operation to reconcile")
            prior = data.setdefault("schema_reconciliations", {}).get(key)
            if prior is not None:
                if any(prior.get(name) != value for name, value in proof.items()):
                    raise ResearchRuntimeError("Known schema rejection acknowledgement changed")
                return
            if (operation["status"] not in {"dispatched", "outcome_unknown"}
                    or any(operation[name] is not None for name in ("input_tokens", "output_tokens", "cached_tokens"))):
                raise ResearchRuntimeError("Only an unsettled schema rejection can be reconciled")
            operation["status"] = "schema_rejected"
            data["schema_reconciliations"][key] = {
                **proof, "reason": "Verified native provider structured-output schema rejection",
                "attempted_invocation_still_counted": True,
                "retained_reserved_tokens": operation["reserved_tokens"],
                "reported_usage": "unavailable",
            }
            if (data["blocked"] == "Codex failed; reported usage is unavailable"
                    and not any(op["status"] in {"dispatched", "outcome_unknown"}
                                for op in data["operations"].values())):
                data["blocked"] = None

    def summary(self) -> dict[str, Any]:
        with self._transaction() as data:
            calls, tokens = self._totals(data)
            return {"accounting": self.accounting, "campaign_id": self.campaign_id,
                    "max_calls": data["max_calls"], "max_tokens": data["max_tokens"],
                    "charged_or_reserved_calls": calls, "reported_or_reserved_tokens": tokens,
                    "blocked": data["blocked"], "actual_credit_charge": None,
                    "cost_basis": "Codex CLI usage and local call/token guards; actual subscription credits are not reported",
                    "protected_token_basis": "remaining protected calls times frozen per-call token reservation",
                    "local_reconciliations": data.get("local_reconciliations", {}),
                    "schema_reconciliations": data.get("schema_reconciliations", {}),
                    "unknown_execution_abandonments": data.get("unknown_execution_abandonments", []),
                    "campaign_limit_amendments": data.get("campaign_limit_amendments", []),
                    "runs": data["runs"], "operations": list(data["operations"].values())}
