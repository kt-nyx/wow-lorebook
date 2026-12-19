"""One shared pipeline for the grouped gazetteer and per-place decisions."""
from __future__ import annotations

import json
import time
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pipeline.aag import editor
from pipeline.aag.contracts import (
    AagCandidate,
    AagExecutionConfig,
    AagModel,
    AagOperation,
    AagReaderAssessmentV2,
    AagSafetyContext,
    AagTask,
    AagWebResult,
    checked_result_digest,
)
from pipeline.aag.gazetteer_checks import LOCAL, WEB, invoke, verify_op
from pipeline.aag.gazetteer_review import (
    POLICY,
    Facts,
    Patch,
    apply_patch,
    defects,
    fact_request,
    repair_request,
    repair_spans,
    restore,
    review_request,
    unresolved,
    validate,
)
from pipeline.aag.prompts import policy_sha256
from pipeline.aag.service import _save_exact, result_snapshot_path
from pipeline.ai.codex_web_client import GAZETTEER_CHECKER_PROFILE, GAZETTEER_READER_PROFILE
from pipeline.research.runtime import atomic_json, digest


class GazetteerRound(AagModel):
    number: int
    candidate_id: str
    candidate: AagCandidate
    safety_context_sha256: str
    reader: AagReaderAssessmentV2
    reader_operation: AagOperation
    factual: Facts
    checker_operation: AagOperation
    first_check: Facts | None = None
    first_operation: AagOperation | None = None
    patch: Patch | None = None
    patch_operation: AagOperation | None = None
    action: Literal["keep", "hold", "restore", "repair"] = "keep"


class GazetteerResult(AagWebResult):
    schema_version: Literal["aag_gazetteer_result.v1"] = "aag_gazetteer_result.v1"
    group: dict
    rounds: list[GazetteerRound]
    previous_result: str | None = None
    feedback: list[str]
    deferred: bool
    corrections: int
    followed_up: bool


def implementation_sha256():
    base = Path(__file__).parent
    return digest({name: sha256((base / (name + ".py")).read_bytes()).hexdigest()
                   for name in ("gazetteer", "gazetteer_review", "gazetteer_checks", "editor",
                                "gazetteer_clients", "contracts", "prompts", "service", "review",
                                "../ai/codex_web_client", "../ai/codex_research_client")})


def groups_for(members: list[dict]) -> list[list[dict]]:
    ids = {m["id"] for m in members}
    if not ids or len(ids) != len(members) or len({m["slug"] for m in members}) != len(ids):
        raise ValueError("Select unique gazetteer identities and slugs")
    groups = {}
    for m in members:
        key = m["parent_zone_id"] if m["parent_zone_id"] in ids else m["id"]
        groups.setdefault(key, []).append(m)
    for group in groups.values():
        group.sort(key=lambda m: (m["kind"] != "outdoor", m["id"]))
        editor.preview_group(group)
    return list(groups.values())


def _prefix(member_id, previous=None):
    return "gc-" + digest([member_id, previous])[:20]


def _protect(ledger, run_id, key):
    ledger.protect(run_id, key + "-reader", 1, tokens_per_call=LOCAL)
    ledger.protect(run_id, key + "-checker", 1, tokens_per_call=WEB)


def protect_groups(ledger, run_id, groups):
    if not groups or groups != groups_for([m for group in groups for m in group]):
        raise ValueError("Invalid or split gazetteer group")
    ledger.protect(run_id, "author", sum(len(g) + 1 for g in groups), tokens_per_call=WEB)
    for g in groups:
        for member in g:
            _protect(ledger, run_id, _prefix(member["id"]) + "-0")


def _eligible(safety):
    depiction = safety.origin.get("checked_depiction") or {}
    return (safety.status == "resolved" and bool((safety.local_opening or "").strip())
            and not safety.unresolved and safety.origin.get("kind") == "checked_guide_basis"
            and depiction.get("status") == "supported"
            and depiction.get("local_situation") == safety.local_opening
            and digest(depiction) == safety.origin.get("checked_opening_sha256")
            and bool(safety.origin.get("checked_boundary_sha256")))


def assess(task, safety, draft, edit, call, *, previous=None, feedback=(), defer=False,
           reserve=None):
    """Replay and live checks use identical decision rules, including revision limits."""
    safety.check_task(task)
    used = previous.corrections if previous else 0
    followed = previous.followed_up if previous else False
    text = previous.text if previous else edit["description"]
    seen = {text}
    rows = []
    while True:
        i = len(rows)
        if reserve:
            reserve(i)
        reader, rop = call(i, "reader", review_request(task, text), AagReaderAssessmentV2, text)
        def check(followup=None):
            request = fact_request(task, safety, text, draft, edit, followup=followup,
                                   feedback=list(feedback) if not i else [])
            return call(i, "follow" if followup else "checker", request, Facts, text)
        facts, fop = check()
        row = GazetteerRound(number=i, candidate=AagCandidate(text=text),
            candidate_id=digest([task.task_sha256, safety.context_sha256, text, i]),
            reader=reader, reader_operation=rop, factual=facts, checker_operation=fop,
            safety_context_sha256=safety.context_sha256)
        if unresolved(facts) and not followed and not defer:
            updated, uop = check(facts)
            followed = True
            row = row.model_copy(update=dict(first_check=facts, first_operation=fop,
                                             factual=updated, checker_operation=uop))
            facts = updated
        rows.append(row)
        problems = defects(reader, facts)
        if unresolved(facts) or any(c.state == "not_evaluable" for _, c in reader.criteria):
            reason = "Material evidence or reading judgment unresolved"
            break
        if not problems:
            if _eligible(safety):
                return rows, "ready", None, used, followed
            reason = "Checked local story opening required"
            break
        if defer or used >= 2:
            reason = "Correction deferred" if defer else "Automatic correction limit reached"
            break
        if reserve:
            reserve(i + 1)
        used += 1
        restored = restore(draft["description"], text, problems) if used == 1 else None
        if restored and restored not in seen:
            revised = restored
            rows[-1] = row.model_copy(update={"action": "restore"})
        else:
            try:
                problems = repair_spans(text, problems)
            except ValueError as exc:
                reason = str(exc)
                break
            patch, op = call(i, "repair", repair_request(text, problems), Patch, text)
            rows[-1] = row.model_copy(update={"patch": patch, "patch_operation": op, "action": "repair"})
            try:
                revised = apply_patch(text, problems, patch)
            except ValueError as exc:
                reason = str(exc)
                break
        if revised in seen:
            reason = "Repair repeated an earlier candidate"
            break
        text = revised
        seen.add(text)
    rows[-1] = rows[-1].model_copy(update={"action": "hold"})
    return rows, "needs_revision" if problems else "blocked", reason, used, followed


def _check_scope(group, task, run_id, campaign_id, previous, parent, feedback):
    page = task.subject.id
    draft = group["drafts"][page]
    if (task.purpose_policy != POLICY or task.depiction.id != "persistent-retail-opening"
            or task.depiction.status != "confirmed" or draft["name"] != task.subject.name
            or group["campaign_id"] != campaign_id):
        raise ValueError("C caption must match the selected subject, version and campaign")
    if previous is None:
        if group["run_id"] != run_id or parent or feedback:
            raise ValueError("C continuation needs a verified predecessor")
    elif (previous.group != group or previous.task != task or previous.campaign_id != campaign_id
          or parent and (parent.run_id != previous.run_id or parent.result_sha256 != previous.result_sha256
                         or parent.campaign_id != campaign_id or parent.feedback != list(feedback)
                         or parent.task_execution_id != previous.task_execution_id)):
        raise ValueError("C correction must keep the exact predecessor")


def _role(name):
    return "checker" if name in ("checker", "follow") else "reader"


def _ops(rows):
    return [op for row in rows for op in (row.reader_operation, row.first_operation,
            row.checker_operation, row.patch_operation) if op]


def _executions(rows):
    return [key for op in _ops(rows) for key in (
        [op.operation_id.removesuffix("-format"), op.operation_id] if op.protocol_feedback else [op.operation_id])]


def _identity(task, safety, group, previous, feedback, profiles, deadline, run_id):
    return dict(task=task.task_sha256, context=safety.context_sha256, group=group["group_sha256"],
                previous=previous, feedback=list(feedback), profiles=profiles,
                deadline=deadline, run_id=run_id, policy=policy_sha256(POLICY))


def check_member(task: AagTask, safety: AagSafetyContext, *, group, clients, ledger, run_id,
                 run_dir: Path, deadline: float, correction_feedback=(), prior_result=None,
                 initial_parent=None, defer_corrections=False) -> GazetteerResult:
    root = Path(run_dir).resolve()
    editor.verify_group(group, base_dir=root)
    if group["ledger_path"] != str(ledger.path.resolve()):
        raise ValueError("C review cannot change campaign ledger")
    if prior_result is None and deadline != group["deadline"]:
        raise ValueError("C review must retain the original group deadline")
    if prior_result:
        verify_result(prior_result, base_dir=root)
    _check_scope(group, task, run_id, ledger.campaign_id, prior_result, initial_parent, correction_feedback)
    page = task.subject.id
    previous = prior_result.result_sha256 if prior_result else None
    profiles = {role: clients[role].execution_record() for role in ("reader", "checker")}
    prefix = _prefix(page, previous)
    identifier = _identity(task, safety, group, previous, correction_feedback, profiles, deadline, run_id)
    state = root / "accepted-operations" / (prefix + "-intent.json")
    start = json.loads(state.read_bytes())["started"] if state.is_file() else time.time()
    code_hash = implementation_sha256()
    _save_exact(state, dict(started=start, identity=identifier, implementation=code_hash))

    def call(index, name, request, model, text):
        role = _role(name)
        key = f"{prefix}-{index}-{name}"
        try:
            return invoke(clients[role], root, run_id, deadline, key,
                          request, model, text, web=role == "checker")
        except Exception as exc:
            _save_exact(root / "failures" / (key + "-" + digest(str(exc))[:12] + ".json"),
                        {"operation_id": key, "type": type(exc).__name__, "state": "execution_failed"})
            raise

    rows, status, failure, used, followed = assess(task, safety, group["drafts"][page],
        group["edits"][page], call, previous=prior_result, feedback=correction_feedback,
        defer=defer_corrections, reserve=lambda i: _protect(ledger, run_id, f"{prefix}-{i}"))
    current = rows[-1].candidate_id
    executions = _executions(rows)
    result = GazetteerResult(task=task, task_sha256=task.task_sha256, safety_context=safety,
        safety_context_sha256=safety.context_sha256, group=group, task_execution_id=digest(identifier),
        campaign_id=ledger.campaign_id, run_id=run_id, run_dir=str(root), deadline=deadline, started_at=start,
        execution_config=AagExecutionConfig(web_reservation_tokens=WEB, max_reported_or_reserved_tokens=WEB*13,
            deadline_seconds=max(1, int(deadline-start))), client_profiles=profiles, policy_sha256=policy_sha256(POLICY),
        implementation_sha256=code_hash, state=status, rounds=rows, latest_candidate_id=current,
        last_verified_candidate_id=current if status == "ready" else None, failure=failure, corrections=used,
        previous_result=previous, initial_parent=initial_parent, followed_up=followed, feedback=list(correction_feedback),
        deferred=defer_corrections, executions_started=executions, result_sha256="0"*64,
        protocol_repairs={op.operation_id: 1 for op in _ops(rows) if op.protocol_feedback})
    result = result.model_copy(update={"result_sha256": checked_result_digest(result)})
    verify_result(result, base_dir=root)
    _save_exact(result_snapshot_path(result, root), result.model_dump(mode="json"))
    atomic_json(root / f"aag-result-{page}.json", result.model_dump(mode="json"))
    return result


def verify_result(result, *, base_dir=None, verify_native=True):
    """Recreate all exact requests and decisions, using only retained responses."""
    root = Path(base_dir or result.run_dir)
    task, safety = result.task, result.safety_context
    if (result.result_sha256 != checked_result_digest(result) or result.task_sha256 != task.task_sha256
            or result.safety_context_sha256 != safety.context_sha256 or result.policy_sha256 != policy_sha256(POLICY)
            or not result.rounds or len(result.rounds) > 3):
        raise ValueError("Changed C result, task, safety or policy")
    editor.verify_group(result.group, base_dir=root, verify_native=verify_native)
    previous = None
    if result.previous_result:
        if len(result.previous_result) != 64 or not all(c in "0123456789abcdef" for c in result.previous_result):
            raise ValueError("Invalid predecessor digest")
        path = root / "snapshots" / f"result-{result.previous_result}.json"
        previous = GazetteerResult.model_validate_json(path.read_bytes())
        if previous.result_sha256 != result.previous_result:
            raise ValueError("C predecessor mismatch")
        verify_result(previous, base_dir=root, verify_native=verify_native)
    _check_scope(result.group, task, result.run_id, result.campaign_id, previous,
                 result.initial_parent, result.feedback)
    identifier = _identity(task, safety, result.group, result.previous_result, result.feedback,
                           result.client_profiles, result.deadline, result.run_id)
    if result.task_execution_id != digest(identifier):
        raise ValueError("C execution identity mismatch")
    prefix = _prefix(result.page_id, result.previous_result)

    def replay(index, name, request, model, text):
        row = result.rounds[index]
        value, op = {"reader": (row.reader, row.reader_operation), "repair": (row.patch, row.patch_operation),
                     "checker": (row.first_check or row.factual, row.first_operation or row.checker_operation),
                     "follow": (row.factual, row.checker_operation)}[name]
        if not isinstance(value, model) or not op:
            raise ValueError("Missing C check")
        role = _role(name)
        validate(value, text)
        profile = result.client_profiles[role]
        expected = GAZETTEER_CHECKER_PROFILE if role == "checker" else GAZETTEER_READER_PROFILE
        if profile["profile"] != expected:
            raise ValueError("Expected qualified C assessment client")
        verify_op(op, request, value, root=root, profile=profile, run_id=result.run_id,
                  key=f"{prefix}-{index}-{name}", web=role == "checker", verify_native=verify_native,
                  deadline=result.deadline, ledger_path=result.group["ledger_path"])
        return value, op

    rows, state, reason, used, followed = assess(task, safety, result.group["drafts"][result.page_id],
        result.group["edits"][result.page_id], replay, previous=previous, feedback=result.feedback,
        defer=result.deferred)
    if (rows != result.rounds or state != result.state or reason != result.failure
            or used != result.corrections or followed != result.followed_up
            or result.latest_candidate_id != rows[-1].candidate_id
            or result.last_verified_candidate_id != (rows[-1].candidate_id if state == "ready" else None)
            or result.executions_started != _executions(rows)
            or result.protocol_repairs != {op.operation_id: 1 for op in _ops(rows) if op.protocol_feedback}
            or result.owner_returns or result.adjudications_used):
        raise ValueError("Recorded C caption or eligibility differs from replay")
