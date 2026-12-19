"""Check an unchanged description against a materially changed private context.

The original result and its checks stay immutable. This artifact is a new,
checker-only operation, charged to the same task's lifetime opportunity.
"""

from __future__ import annotations

import json
import time
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from pipeline.aag.contracts import (
    SHA,
    AagModel,
    AagOperation,
    AagSafetyContext,
    AagWebResult,
    FactAssessment,
    fact_assessment_type,
)
from pipeline.aag.review import assessment_passes, checker_request, validate_assessment
from pipeline.aag.service import _protocol_request, _save_exact, verify_aag_result
from pipeline.research.runtime import (
    BudgetExceeded,
    ResearchRuntimeError,
    atomic_json,
    digest,
    run_lock,
    safe_id,
)


class AagSafetyCompatibility(AagModel):
    schema_version: Literal["aag_web_safety_compatibility.v1"] = "aag_web_safety_compatibility.v1"
    base_result_sha256: SHA
    task_sha256: SHA
    candidate_sha256: SHA
    previous_safety_context_sha256: SHA
    safety_context: AagSafetyContext
    assessment: FactAssessment
    operation: AagOperation
    task_execution_id: str
    run_id: str
    campaign_id: str
    deadline: float
    executions_started: list[str]
    ready: bool
    compatibility_sha256: SHA


def _compatibility_digest(value: AagSafetyCompatibility) -> str:
    return digest(value.model_dump(mode="json", exclude={"compatibility_sha256"}))


def _request(result: AagWebResult, context: AagSafetyContext, *, base_dir: Path | None = None) -> dict[str, Any]:
    row = result.latest_round
    if row is None:
        raise ValueError("Safety compatibility needs an existing actual candidate")
    if result.schema_version == "aag_image_result.v1":
        from pipeline.aag.image_generation import _retained_pack_root, image_checker_request
        request = image_checker_request(result.task, context, result.image_pack, row.candidate,
            base_dir=_retained_pack_root(result, base_dir))
    else:
        request = checker_request(result.task, context, row.candidate,
                                  source_events=row.author_operation.source_events)
    request["payload"]["compatibility_check"] = {
        "base_result_sha256": result.result_sha256,
        "candidate_sha256": row.candidate.candidate_sha256,
        "purpose": "Recheck this unchanged description under the supplied new local context; do not reauthor it."}
    return request


def verify_aag_compatibility(value: AagSafetyCompatibility, result: AagWebResult, *,
        base_dir: Path | None = None, verify_native: bool = True) -> None:
    value.safety_context.check_task(result.task)
    verify_aag_result(result, base_dir=base_dir, verify_native=verify_native)
    row = result.latest_round
    if (not result.ready or row is None or value.base_result_sha256 != result.result_sha256
            or value.task_sha256 != result.task_sha256
            or value.candidate_sha256 != row.candidate.candidate_sha256
            or value.previous_safety_context_sha256 != result.safety_context_sha256
            or value.task_execution_id != result.task_execution_id or value.run_id != result.run_id
            or value.campaign_id != result.campaign_id or value.deadline != result.deadline
            or len(value.executions_started) > result.execution_config.max_executions
            or len(set(value.executions_started)) != len(value.executions_started)
            or value.operation.operation_id not in value.executions_started
            or value.compatibility_sha256 != _compatibility_digest(value)):
        raise ValueError("AAG compatibility binding changed")
    validate_assessment(value.assessment, row.candidate)
    if not isinstance(value.assessment, fact_assessment_type(result.task.purpose_policy)):
        raise ValueError("AAG compatibility assessment version disagrees with its purpose policy")
    passed = assessment_passes(value.assessment, role="checker", candidate_id=row.candidate_id)
    if value.ready != passed:
        raise ValueError("AAG compatibility ready flag disagrees with its independent judgment")
    request = _protocol_request(_request(result, value.safety_context, base_dir=base_dir), value.operation.protocol_feedback)
    operation = value.operation
    if (operation.role != "checker" or operation.payload_sha256 != digest(request["payload"])
            or operation.instructions_sha256 != digest(request["instructions"])
            or operation.output_schema_sha256 != digest(request["output_schema"])
            or operation.value_sha256 != digest(value.assessment.model_dump(mode="json"))):
        raise ValueError("AAG compatibility check does not match its actual new context")
    if not verify_native:
        return
    from pipeline.ai.codex_web_client import verify_saved_web_session
    receipt = Path(operation.receipt_path)
    if base_dir is not None:
        receipt = Path(base_dir) / receipt.relative_to(Path(result.run_dir))
    if sha256(receipt.read_bytes()).hexdigest() != operation.receipt_sha256:
        raise ValueError("AAG compatibility native receipt changed")
    native = verify_saved_web_session(receipt, expected_request_fingerprint=operation.request_fingerprint)
    if result.schema_version == "aag_image_result.v1":
        delivery = getattr(native, "image_delivery", None)
        if not delivery:
            raise ValueError("Image compatibility checker lacks actual image delivery")
        record = delivery.model_dump(mode="json") if hasattr(delivery, "model_dump") else delivery
        if [item["bytes_sha256"] for item in record["attachments"]] != [item.bytes_sha256 for item in result.image_pack.images]:
            raise ValueError("Image compatibility checker received different pictures")
    saved = json.loads((receipt.parent / "codex-request.json").read_bytes())
    if (any(saved.get(key) != request[key] for key in ("instructions", "payload", "output_schema"))
            or saved["run_id"] != result.run_id or saved["operation_id"] != operation.operation_id
            or saved["execution"] != result.client_profiles["web"]
            or native.value != value.assessment.model_dump(mode="json")
            or native.usage != operation.usage or list(native.source_events) != operation.source_events):
        raise ValueError("AAG compatibility native producer differs from its assigned check")


def check_aag_compatibility(result: AagWebResult, new_safety: AagSafetyContext, *,
        web_client: Any, ledger: Any, run_dir: Path | None = None) -> AagSafetyCompatibility:
    """Recheck facts/local safety only; preserve public reading and author work."""
    run_dir = Path(run_dir or result.run_dir).resolve()
    verify_aag_result(result, base_dir=run_dir)
    new_safety.check_task(result.task)
    if not result.ready or result.latest_round is None:
        raise ValueError("Only a verified existing description can receive a safety-only compatibility check")
    if new_safety.context_sha256 == result.safety_context_sha256:
        raise ValueError("An unchanged safety context does not need a new compatibility operation")
    if ledger.campaign_id != result.campaign_id or web_client.execution_record() != result.client_profiles["web"]:
        raise ValueError("Compatibility must retain the original task's campaign and web execution profile")
    if getattr(web_client, "ledger", ledger) is not ledger:
        raise ValueError("Compatibility web client must share its accounting owner")
    row = result.latest_round
    key = digest({"base": result.result_sha256, "context": new_safety.context_sha256})
    final_path = run_dir / "compatibility" / f"check-{key}.json"
    with run_lock(run_dir / "aag-task-ownership"):
        if final_path.exists():
            cached = AagSafetyCompatibility.model_validate_json(final_path.read_bytes())
            verify_aag_compatibility(cached, result, base_dir=run_dir)
            return cached
        checkpoint = run_dir / "aag-execution.json"
        state = json.loads(checkpoint.read_bytes())
        if (state["identity"]["task_execution_id"] != result.task_execution_id
                or state["identity"]["campaign_id"] != result.campaign_id
                or state["deadline"] != result.deadline):
            raise ValueError("Compatibility cannot obtain a new lifetime opportunity")
        latest = json.loads((run_dir / "aag-result.json").read_bytes())
        if latest["result_sha256"] != result.result_sha256:
            raise ValueError("Compatibility must target the exact latest AAG result")
        if state.get("terminal_failure_reason"):
            raise ResearchRuntimeError(state["terminal_failure_reason"])
        phase = safe_id(f"{result.task_execution_id}-cx-{key[:12]}-checker")
        request = _request(result, new_safety, base_dir=run_dir)
        terminal = False
        try:
            while True:
                operation_id = state["pending"].get(phase, phase)
                feedback = state.get("protocol_feedback", {}).get(phase)
                effective = _protocol_request(request, feedback)
                native_receipt = run_dir / "model-operations" / operation_id / "codex-response-receipt.json"
                replay = native_receipt.is_file()
                if not replay and time.time() >= result.deadline:
                    raise BudgetExceeded("AAG compatibility cannot refresh its original deadline")
                if operation_id not in state["executions_started"]:
                    if len(state["executions_started"]) >= result.execution_config.max_executions:
                        raise BudgetExceeded("AAG compatibility shares the existing execution ceiling")
                    used = 0
                    for identifier in state["executions_started"]:
                        entry = ledger.operation(result.run_id, identifier)
                        if entry is not None:
                            used += ((entry.get("input_tokens") or 0) + (entry.get("output_tokens") or 0)
                                     if entry.get("input_tokens") is not None else entry["reserved_tokens"])
                    if used + result.execution_config.web_reservation_tokens > result.execution_config.max_reported_or_reserved_tokens:
                        raise BudgetExceeded("AAG compatibility shares the existing token opportunity")
                    if not replay:
                        ledger.protect(result.run_id, phase, 1,
                                       tokens_per_call=result.execution_config.web_reservation_tokens)
                    state["executions_started"].append(operation_id)
                    state["pending"][phase] = operation_id
                    atomic_json(checkpoint, state)
                native = None
                try:
                    native = web_client.run_json(run_id=result.run_id, operation_id=operation_id,
                        role=phase, run_dir=run_dir, deadline=result.deadline,
                        timeout_seconds=result.execution_config.session_timeout_seconds,
                        reservation_tokens=result.execution_config.web_reservation_tokens, **effective)
                    assessment = fact_assessment_type(result.task.purpose_policy).model_validate(native.value)
                    validate_assessment(assessment, row.candidate)
                    operation = AagOperation(operation_id=operation_id, role="checker",
                        request_fingerprint=native.request_fingerprint, receipt_path=str(native.receipt_path.resolve()),
                        receipt_sha256=sha256(native.receipt_path.read_bytes()).hexdigest(),
                        payload_sha256=digest(effective["payload"]), instructions_sha256=digest(effective["instructions"]),
                        output_schema_sha256=digest(effective["output_schema"]),
                        value_sha256=digest(assessment.model_dump(mode="json")), usage=native.usage,
                        source_events=list(native.source_events), protocol_feedback=feedback)
                    value = AagSafetyCompatibility(base_result_sha256=result.result_sha256,
                        task_sha256=result.task_sha256, candidate_sha256=row.candidate.candidate_sha256,
                        previous_safety_context_sha256=result.safety_context_sha256, safety_context=new_safety,
                        assessment=assessment, operation=operation, task_execution_id=result.task_execution_id,
                        run_id=result.run_id, campaign_id=result.campaign_id, deadline=result.deadline,
                        executions_started=list(state["executions_started"]),
                        ready=assessment_passes(assessment, role="checker", candidate_id=row.candidate_id),
                        compatibility_sha256="0" * 64)
                    value = value.model_copy(update={"compatibility_sha256": _compatibility_digest(value)})
                    verify_aag_compatibility(value, result, base_dir=run_dir)
                    _save_exact(final_path, value.model_dump(mode="json"))
                    state.setdefault("compatibility_checks", []).append({"path": str(final_path),
                        "sha256": value.compatibility_sha256, "ready": value.ready})
                    atomic_json(checkpoint, state)
                    return value
                except Exception as exc:
                    repairable = (native is not None and isinstance(exc, (ValidationError, ValueError))) or getattr(exc, "repairable", False)
                    if not repairable:
                        terminal = getattr(exc, "usage", None) is not None
                        raise
                    if state["protocol_repairs"].get("checker", 0) >= 1:
                        terminal = True
                        state["terminal_failure_reason"] = f"Compatibility exhausted the task's checker protocol repair: {exc}"
                        atomic_json(checkpoint, state)
                        raise ResearchRuntimeError(state["terminal_failure_reason"]) from exc
                    state["protocol_repairs"]["checker"] = 1
                    state.setdefault("protocol_feedback", {})[phase] = str(exc)[:2000]
                    state["pending"][phase] = phase + "-repair"
                    atomic_json(checkpoint, state)
        finally:
            try:
                ledger.release_protection(result.run_id, phase,
                    reason="Safety-only AAG compatibility check completed or stopped")
            except (ResearchRuntimeError, ValueError):
                if terminal:
                    raise
