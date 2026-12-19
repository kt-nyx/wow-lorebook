"""Bounded research-and-writing service shared by both AAG entry points.

Acknowledged operations, candidates and checks are saved before later work.
An interrupted checker therefore never requires repeating completed authoring.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any, TypeVar, cast

from pydantic import ValidationError

from pipeline.aag.author import author_request
from pipeline.aag.contracts import (
    AagAdjudication,
    AagCandidate,
    AagExecutionConfig,
    AagFactAssessmentV2,
    AagModel,
    AagOperation,
    AagParentBinding,
    AagReaderAssessmentV2,
    AagRound,
    AagSafetyContext,
    AagState,
    AagTask,
    AagTrialSelection,
    AagWebResult,
    Role,
    checked_result_digest,
    fact_assessment_type,
    reader_assessment_type,
)
from pipeline.aag.prompts import policy_profile_for_sha256, policy_sha256, requires_no_web_author
from pipeline.aag.review import (
    adjudicator_request,
    assessment_passes,
    checker_request,
    findings,
    reader_request,
    validate_assessment,
)
from pipeline.research.runtime import (
    BudgetExceeded,
    OutcomeUnknown,
    ResearchRuntimeError,
    atomic_json,
    digest,
    run_lock,
    safe_id,
)

T = TypeVar("T", bound=AagModel)
_STATE_VERSION = "aag_web_execution_state.v1"


class AagTerminalFailure(ResearchRuntimeError):
    """An acknowledged failure exhausted its allowed repair or violated isolation."""


def implementation_sha256() -> str:
    folder = Path(__file__).parent
    return digest({name: sha256((folder / name).read_bytes()).hexdigest() for name in
                   ("contracts.py", "prompts.py", "author.py", "review.py", "service.py")})


def _save_exact(path: Path, value: Any) -> None:
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ResearchRuntimeError(f"Saved AAG artifact changed: {path}")
    else:
        atomic_json(path, value)


def result_snapshot_path(result: AagWebResult, run_dir: Path | None = None) -> Path:
    return Path(run_dir or result.run_dir) / "snapshots" / f"result-{result.result_sha256}.json"


def _profile(client: Any) -> dict[str, Any]:
    return cast(dict[str, Any], client.execution_record())


def trial_selection_for_result(result: AagWebResult) -> AagTrialSelection | None:
    """Read explicit execution opt-in, with purpose bound by the exact saved task."""
    if result.schema_version in {"aag_image_result.v1", "aag_gazetteer_result.v1"}:
        return None
    return _validate_trial_profile(result.task, result.client_profiles["web"])


def _validate_trial_profile(task: AagTask, web_profile: dict[str, Any],
        selection: AagTrialSelection | None = None, *, require_selection: bool = False) -> AagTrialSelection | None:
    trial_id = web_profile.get("trial_profile")
    trial_execution = web_profile.get("profile") == "aag_web_execution.v2"
    if trial_id is not None or trial_execution:
        from pipeline.ai.codex_web_client import SOURCE_URL_SANITATION
        if (trial_id != "aag_editorial_alignment_trial.v1" or not trial_execution
                or web_profile.get("source_url_sanitation") != SOURCE_URL_SANITATION):
            raise ValueError("AAG trial identifier, web execution profile and sanitation rule disagree")
        recorded = AagTrialSelection.model_validate({"purpose_policy": task.purpose_policy})
        if require_selection and selection is None:
            raise ValueError("AAG trial execution requires an explicit frozen selector")
        if selection is not None and selection != recorded:
            raise ValueError("AAG trial selector and task policy/profile disagree")
        return recorded
    if selection is not None or task.purpose_policy in {"aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14"}:
        raise ValueError("AAG V2-family/trial selection requires the qualified trial web profile")
    return None


def _operation_receipt(operation: AagOperation, result: AagWebResult, base_dir: Path | None) -> Path:
    path = Path(operation.receipt_path)
    original = Path(result.run_dir)
    if base_dir is not None:
        if path.is_absolute():
            try:
                path = Path(base_dir) / path.relative_to(original)
            except ValueError as exc:
                raise ValueError("AAG receipt is outside its producing task directory") from exc
        else:
            path = Path(base_dir) / path
    elif not path.is_absolute():
        path = original / path
    return path


def _row_passes(row: AagRound) -> bool:
    if row.candidate.text is None or row.reader is None or row.factual is None:
        return False
    return (assessment_passes(row.reader, role="reader", candidate_id=row.candidate_id,
                             adjudications=row.adjudications)
            and assessment_passes(row.factual, role="checker", candidate_id=row.candidate_id,
                                  adjudications=row.adjudications))


def _all_findings(row: AagRound) -> list[dict[str, Any]]:
    value = []
    for role, assessment in (("reader", row.reader), ("checker", row.factual)):
        if assessment is not None:
            value.extend(findings(assessment, role=role, candidate_id=row.candidate_id))
    rejected = {item.finding_id for item in row.adjudications if item.decision == "reject"}
    return [item for item in value if item["id"] not in rejected]


def _validate_initial_draft(candidate: AagCandidate) -> None:
    if candidate.source_account:
        raise ValueError("A fresh non-browsing initial draft must have an empty source_account")


def verify_aag_result(result: AagWebResult, *, base_dir: Path | None = None,
        verify_native: bool = True) -> None:
    """Verify exact native producers and host bindings without new web access."""
    if result.schema_version == "aag_gazetteer_result.v1":
        from pipeline.aag.gazetteer import verify_result
        return verify_result(result, base_dir=base_dir, verify_native=verify_native)
    if result.schema_version == "aag_image_result.v1":
        from pipeline.aag.image_generation import verify_image_result
        return verify_image_result(result, base_dir=base_dir, verify_native=verify_native)
    result.safety_context.check_task(result.task)
    if result.task_sha256 != result.task.task_sha256 or result.safety_context_sha256 != result.safety_context.context_sha256:
        raise ValueError("AAG task/safety binding changed")
    if result.result_sha256 != checked_result_digest(result):
        raise ValueError("AAG result digest changed")
    if policy_profile_for_sha256(result.policy_sha256) != result.task.purpose_policy:
        raise ValueError("AAG task and recorded instruction policy differ")
    trial_selection_for_result(result)
    no_web_author = requires_no_web_author(result.task.purpose_policy)
    if no_web_author:
        author_profile = result.client_profiles.get("author")
        if (not isinstance(author_profile, dict) or author_profile.get("allow_web") is not False
                or author_profile != result.client_profiles.get("reader")):
            raise ValueError("Draft-first AAG needs the frozen restricted author profile")
    elif "author" in result.client_profiles:
        raise ValueError("An ordinary AAG result cannot change its historical author role binding")
    if len(result.executions_started) != len(set(result.executions_started)):
        raise ValueError("AAG operation lifetime identities are duplicated")
    if len(result.executions_started) > result.execution_config.max_executions:
        raise ValueError("AAG execution ceiling exceeded")
    if len(result.rounds) > result.execution_config.max_corrections + 1:
        raise ValueError("AAG content-correction ceiling exceeded")
    if any(count not in {0, 1} for count in result.protocol_repairs.values()):
        raise ValueError("AAG protocol repair ceiling exceeded")
    if result.deadline <= result.started_at:
        raise ValueError("AAG deadline is not a finite positive opportunity")
    if result.latest_candidate_id != (result.rounds[-1].candidate_id if result.rounds else None):
        raise ValueError("AAG latest attempt does not match preserved candidates")
    if result.initial_parent is not None:
        parent = _load_parent_binding(result.initial_parent, result.task)
        if parent.campaign_id != result.campaign_id:
            raise ValueError("A fresh saved-AAG return must retain its parent's campaign")
        if parent.task_execution_id == result.task_execution_id or parent.run_id == result.run_id:
            raise ValueError("An explicit fresh return must have a new logged execution/run identity")
    for owner_return in result.owner_returns:
        if owner_return.id != digest({"result": owner_return.result_sha256, "feedback": owner_return.feedback}):
            raise ValueError("AAG owner-return identity changed")
        if owner_return.round < len(result.rounds):
            if result.rounds[owner_return.round].owner_feedback != owner_return.feedback:
                raise ValueError("AAG correction does not preserve the exact owner's findings")
        elif result.state == "ready":
            raise ValueError("AAG ready flag ignores an unfinished owner correction")

    def verify_op(operation: AagOperation, request: dict[str, Any], value: AagModel) -> None:
        request = _protocol_request(request, operation.protocol_feedback)
        if operation.operation_id not in result.executions_started:
            raise ValueError("AAG operation is not in the lifetime execution record")
        if (operation.payload_sha256 != digest(request["payload"])
                or operation.instructions_sha256 != digest(request["instructions"])
                or operation.output_schema_sha256 != digest(request["output_schema"])
                or operation.value_sha256 != digest(value.model_dump(mode="json"))):
            raise ValueError("AAG operation no longer matches the actual role request/result")
        if not verify_native:
            return
        from pipeline.ai.codex_web_client import verify_saved_web_session
        receipt_path = _operation_receipt(operation, result, base_dir)
        if sha256(receipt_path.read_bytes()).hexdigest() != operation.receipt_sha256:
            raise ValueError("AAG native receipt bytes changed")
        native = verify_saved_web_session(receipt_path,
                                         expected_request_fingerprint=operation.request_fingerprint)
        saved_request = json.loads((receipt_path.parent / "codex-request.json").read_bytes())
        if any(saved_request.get(key) != request[key] for key in ("instructions", "payload", "output_schema")):
            raise ValueError("AAG native request differs from its exact role assignment")
        if (native.value != value.model_dump(mode="json") or native.usage != operation.usage
                or list(native.source_events) != operation.source_events
                or saved_request["run_id"] != result.run_id
                or saved_request["operation_id"] != operation.operation_id):
            raise ValueError("AAG saved native result binding changed")
        profile_key = "author" if no_web_author and operation.role == "author" else (
            "reader" if operation.role == "reader" else "web")
        if saved_request["execution"] != result.client_profiles[profile_key]:
            raise ValueError("AAG native profile differs from the frozen client")

    previous: AagRound | None = None
    verified = None
    for index, row in enumerate(result.rounds):
        if row.number != index or row.safety_context_sha256 != result.safety_context_sha256:
            raise ValueError("AAG round lineage or safety identity changed")
        if no_web_author:
            if row.author_operation.role != "author" or row.author_operation.source_events:
                raise ValueError("Draft-first author must have no native source events")
            if index == 0 and result.initial_parent is None:
                _validate_initial_draft(row.candidate)
        correction = (_correction(previous, owner_feedback=row.owner_feedback) if previous is not None
                      else _initial_correction(result.initial_parent, result.task))
        verify_op(row.author_operation, author_request(result.task, correction=correction), row.candidate)
        if row.reader is not None:
            if type(row.reader) is not reader_assessment_type(result.task.purpose_policy):
                raise ValueError("AAG reader schema and task policy disagree")
            validate_assessment(row.reader, row.candidate)
            if row.reader_operation is None:
                raise ValueError("AAG reader has no native producer")
            verify_op(row.reader_operation, reader_request(result.task, row.candidate), row.reader)
        if row.factual is not None:
            if type(row.factual) is not fact_assessment_type(result.task.purpose_policy):
                raise ValueError("AAG checker schema and task policy disagree")
            validate_assessment(row.factual, row.candidate)
            request = checker_request(result.task, result.safety_context, row.candidate,
                                      source_events=row.author_operation.source_events)
            if row.checker_operation is None or row.checker_input_sha256 != digest(request["payload"]):
                raise ValueError("AAG factual check lacks its exact native/safety request")
            verify_op(row.checker_operation, request, row.factual)
        if len(row.adjudications) != len(row.adjudication_operations):
            raise ValueError("AAG adjudication lacks its native producer")
        for adjudication, operation in zip(row.adjudications, row.adjudication_operations, strict=True):
            matching = next((item for item in _findings_before_adjudication(row)
                             if item["id"] == adjudication.finding_id), None)
            if matching is None:
                raise ValueError("AAG adjudication does not target this exact candidate")
            dispute = _dispute_for_row(row, previous, matching)
            if dispute is None:
                raise ValueError("AAG adjudication has no preserved precise dispute")
            verify_op(operation, adjudicator_request(result.task, result.safety_context,
                                                     row.candidate, matching, dispute), adjudication)
        if _row_passes(row):
            verified = row.candidate_id
        previous = row
    if result.last_verified_candidate_id != verified:
        raise ValueError("AAG last verified candidate identity changed")
    if result.state == "ready" and (not result.rounds or not _row_passes(result.rounds[-1])):
        raise ValueError("AAG ready flag is not established by the exact independent checks")


def load_aag_result(path: Path, *, verify: bool = True, base_dir: Path | None = None) -> AagWebResult:
    path = Path(path)
    if path.is_dir():
        path = path / "aag-result.json"
    value = parse_aag_result(json.loads(path.read_bytes()))
    inferred = path.parent.parent if path.parent.name == "snapshots" else path.parent
    verify_aag_result(value, base_dir=base_dir or inferred, verify_native=verify)
    return value


def parse_aag_result(value: dict[str, Any]) -> AagWebResult:
    """Load a tagged result without changing historical v1 serialization."""
    if value.get("schema_version") == "aag_gazetteer_result.v1":
        from pipeline.aag.gazetteer import GazetteerResult
        return GazetteerResult.model_validate(value)
    if value.get("schema_version") == "aag_image_result.v1":
        from pipeline.aag.image_generation import AagImageResult
        return AagImageResult.model_validate(value)
    return AagWebResult.model_validate(value)


def _correction(previous: AagRound | None, *, owner_feedback: Sequence[str] = ()) -> dict[str, Any] | None:
    if previous is None:
        return None
    value: dict[str, Any] = {"previous_candidate": previous.candidate.model_dump(mode="json"),
            "findings": _all_findings(previous),
            "source_accounts": {"author": [item.model_dump(mode="json") for item in previous.candidate.source_account],
                                "checker": [item.model_dump(mode="json") for item in previous.factual.source_account]
                                if previous.factual is not None else []}}
    if isinstance(previous.reader, AagReaderAssessmentV2) or isinstance(previous.factual, AagFactAssessmentV2):
        value["previous_candidate_id"] = previous.candidate_id
        value["reader_purpose_findings"] = [item for item in value["findings"] if item["role"] == "reader"]
        value["source_constraints"] = [item for item in value["findings"] if item["role"] == "checker"]
        value.pop("findings")
    if owner_feedback:
        value["owner_feedback"] = list(owner_feedback)
    return value


def _protocol_request(request: dict[str, Any], feedback: str | None) -> dict[str, Any]:
    if feedback is None:
        return request
    return {**request, "payload": {**request["payload"], "protocol_repair": {
        "error": feedback, "instruction": "Return the requested schema and satisfy the stated validation rule; do not change substantive judgments merely to pass."}}}


def _load_parent_binding(binding: AagParentBinding, task: AagTask) -> AagWebResult:
    parent = load_aag_result(Path(binding.result_path))
    if (parent.result_sha256 != binding.result_sha256 or parent.task_execution_id != binding.task_execution_id
            or parent.run_id != binding.run_id or parent.campaign_id != binding.campaign_id
            or parent.task.subject.id != task.subject.id or parent.task.depiction.id != task.depiction.id
            or parent.latest_round is None or parent.text is None):
        raise ValueError("Fresh AAG return parent does not match its exact authenticated place/candidate")
    v2_parent = parent.task.purpose_policy in {"aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14"} or any(
        isinstance(row.reader, AagReaderAssessmentV2) or isinstance(row.factual, AagFactAssessmentV2)
        for row in parent.rounds)
    if task.purpose_policy in {"aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14"} or v2_parent:
        if (parent.task.purpose_policy != task.purpose_policy
                or trial_selection_for_result(parent) != AagTrialSelection.model_validate({"purpose_policy": task.purpose_policy})):
            raise ValueError("V2-family parent correction requires the same policy and exact trial selection; cross-policy trials start fresh")
    return parent


def _initial_correction(binding: AagParentBinding | None, task: AagTask) -> dict[str, Any] | None:
    if binding is None:
        return None
    parent = _load_parent_binding(binding, task)
    value = _correction(parent.latest_round, owner_feedback=binding.feedback)
    assert value is not None
    value["origin"] = binding.model_dump(mode="json")
    return value


def _findings_before_adjudication(row: AagRound) -> list[dict[str, Any]]:
    return [item for role, assessment in (("reader", row.reader), ("checker", row.factual))
            if assessment is not None for item in findings(assessment, role=role, candidate_id=row.candidate_id)]


def _dispute_for_row(row: AagRound, previous: AagRound | None, finding: dict[str, Any]) -> dict[str, Any] | None:
    for dispute in row.candidate.disputed_findings:
        if dispute.finding_id == finding["id"]:
            return dispute.model_dump(mode="json")
        if previous is not None and previous.candidate.text == row.candidate.text:
            prior = next((item for item in _findings_before_adjudication(previous)
                          if item["id"] == dispute.finding_id), None)
            if prior is not None and (prior["role"], prior["criterion"]) == (finding["role"], finding["criterion"]):
                return dispute.model_dump(mode="json")
    return None


def generate_aag(task: AagTask, safety_context: AagSafetyContext | None = None, *,
        web_client: Any, reader_client: Any, ledger: Any, run_id: str, run_dir: Path,
        task_execution_id: str | None = None, config: AagExecutionConfig | None = None,
        deadline: float | None = None, correction_feedback: Sequence[str] = (),
        correction_from_result_sha256: str | None = None,
        initial_correction_from_result: AagWebResult | Path | None = None,
        trial_selection: AagTrialSelection | None = None,
        image_selection: Any = None, image_pack: Any = None,
        image_writer_client: Any = None, defer_corrections: bool = False,
        image_pack_base_dir: Path | None = None,
        adjudication_feedback: dict[str, str] | None = None) -> AagWebResult:
    """Create or continue one bounded task; callers attach the existing ledger run.

    Reopening the same directory preserves every lifetime limit. Different
    prompts, settings or inputs require a separately named experiment.
    """
    if task.purpose_policy == "aag_gazetteer.v1":
        raise ValueError("Writer C requires explicit group preparation and check_member")
    if image_selection is not None or image_pack is not None or image_writer_client is not None:
        if trial_selection is not None or image_selection is None or image_pack is None or image_writer_client is None:
            raise ValueError("Image AAG needs its selector, accepted pack and writer; editorial trials are separate")
        from pipeline.aag.image_generation import generate_image_aag
        return generate_image_aag(task, safety_context, web_client=web_client, reader_client=reader_client,
            image_writer_client=image_writer_client, image_selection=image_selection, image_pack=image_pack,
            ledger=ledger, run_id=run_id, run_dir=run_dir, task_execution_id=task_execution_id,
            config=config, deadline=deadline, defer_corrections=defer_corrections,
            correction_feedback=list(correction_feedback), correction_from_result_sha256=correction_from_result_sha256,
            initial_correction_from_result=initial_correction_from_result, image_pack_base_dir=image_pack_base_dir,
            adjudication_feedback=adjudication_feedback)
    if task.purpose_policy == "aag_image_author.v1":
        raise ValueError("The image policy requires explicit image-mode inputs")
    task = AagTask.model_validate(task)
    no_web_author = requires_no_web_author(task.purpose_policy)
    safety = safety_context or AagSafetyContext.minimal_for(task)
    safety.check_task(task)
    config = config or AagExecutionConfig()
    run_dir, run_id = Path(run_dir).resolve(), safe_id(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    identifier = safe_id(task_execution_id or f"aag-{task.task_sha256[:12]}-{digest(run_id)[:8]}")
    profiles = {"web": _profile(web_client), "reader": _profile(reader_client)}
    if trial_selection is not None:
        trial_selection = AagTrialSelection.model_validate(trial_selection)
    _validate_trial_profile(task, profiles["web"], trial_selection, require_selection=True)
    if getattr(web_client, "allow_web", True) is not True or getattr(reader_client, "allow_web", False) is not False:
        raise ValueError("AAG needs separate web-enabled and restricted reader clients")
    if getattr(web_client, "ledger", ledger) is not ledger or getattr(reader_client, "ledger", ledger) is not ledger:
        raise ValueError("AAG clients must share the caller's accounting ledger")
    if no_web_author:
        if profiles["reader"].get("allow_web") is not False:
            raise ValueError("Draft-first AAG needs a restricted author execution profile")
        profiles["author"] = profiles["reader"]
    author_reservation = config.reader_reservation_tokens if no_web_author else config.web_reservation_tokens
    parent_binding = None
    checkpoint = run_dir / "aag-execution.json"
    if initial_correction_from_result is not None:
        parent = (load_aag_result(initial_correction_from_result) if isinstance(initial_correction_from_result, Path)
                  else initial_correction_from_result)
        verify_aag_result(parent)
        if parent.campaign_id != ledger.campaign_id:
            raise ValueError("A fresh saved-AAG return must retain its parent's campaign")
        if not correction_feedback or any(not item.strip() for item in correction_feedback):
            raise ValueError("A fresh saved-AAG return requires focused feedback")
        parent_binding = AagParentBinding(result_path=str(result_snapshot_path(parent).resolve()),
            result_sha256=parent.result_sha256, task_execution_id=parent.task_execution_id,
            run_id=parent.run_id, campaign_id=parent.campaign_id, feedback=list(correction_feedback))
        _load_parent_binding(parent_binding, task)
        if parent.run_id == run_id or parent.task_execution_id == identifier:
            raise ValueError("A fresh saved-AAG return needs a separately logged run/execution")
    elif checkpoint.exists():
        original_binding = json.loads(checkpoint.read_bytes())["identity"].get("initial_parent")
        if original_binding is not None:
            parent_binding = AagParentBinding.model_validate(original_binding)
            _load_parent_binding(parent_binding, task)
    now = time.time()
    identity = {"schema_version": _STATE_VERSION, "task": task.model_dump(mode="json"),
                "safety_context": safety.model_dump(mode="json"), "run_id": run_id,
                "task_execution_id": identifier, "run_dir": str(run_dir), "campaign_id": ledger.campaign_id,
                "config": config.model_dump(mode="json"), "client_profiles": profiles,
                "policy_sha256": policy_sha256(task.purpose_policy), "implementation_sha256": implementation_sha256()}
    if trial_selection is not None:
        identity["trial_selection"] = trial_selection.model_dump(mode="json")
    if parent_binding is not None:
        identity["initial_parent"] = parent_binding.model_dump(mode="json")
    with run_lock(run_dir / "aag-task-ownership"):
        _save_exact(run_dir / "aag-task.json", task.model_dump(mode="json"))
        _save_exact(run_dir / "aag-safety-context.json", safety.model_dump(mode="json"))
        if checkpoint.exists():
            state = json.loads(checkpoint.read_bytes())
            if state["identity"] != identity:
                raise ResearchRuntimeError("AAG inputs, policies, code or client settings changed; start a new experiment")
            if deadline is not None and deadline < state["deadline"]:
                raise ResearchRuntimeError("An existing AAG deadline cannot be changed through continuation")
        else:
            state = {"identity": identity, "started_at": now,
                     "deadline": min(now + config.deadline_seconds, deadline) if deadline is not None else now + config.deadline_seconds,
                     "rounds": [], "executions_started": [], "protocol_repairs": {},
                     "pending": {}, "protocol_feedback": {}, "adjudications_used": 0,
                     "owner_returns": [], "forced_rounds": {}}
            atomic_json(checkpoint, state)

        def save_state() -> None:
            atomic_json(checkpoint, state)

        if correction_feedback and parent_binding is None:
            if not state["rounds"] or any(not item.strip() for item in correction_feedback):
                raise ValueError("An owner return needs an exact existing candidate and nonempty focused feedback")
            prior_path = run_dir / "aag-result.json"
            prior_result = load_aag_result(prior_path)
            source_hash = correction_from_result_sha256 or prior_result.result_sha256
            return_id = digest({"result": source_hash, "feedback": list(correction_feedback)})
            if not any(item["id"] == return_id for item in state["owner_returns"]):
                if source_hash != prior_result.result_sha256:
                    raise ValueError("An owner return must target the exact latest saved result")
                number = len(state["rounds"])
                state["owner_returns"].append({"id": return_id, "result_sha256": source_hash,
                                              "feedback": list(correction_feedback), "round": number})
                state["forced_rounds"][str(number)] = list(correction_feedback)
                save_state()

        def spend() -> int:
            total = 0
            for operation_id in state["executions_started"]:
                entry = ledger.operation(run_id, operation_id)
                if entry is not None:
                    total += ((entry.get("input_tokens") or 0) + (entry.get("output_tokens") or 0)
                              if entry.get("input_tokens") is not None else entry["reserved_tokens"])
            return total

        def role_key(number: int, role: str) -> str:
            return safe_id(f"{identifier}-r{number}-{role}")

        def admit_round(number: int) -> None:
            if time.time() >= state["deadline"]:
                raise BudgetExceeded("AAG absolute deadline reached")
            if spend() + author_reservation + config.web_reservation_tokens + config.reader_reservation_tokens > config.max_reported_or_reserved_tokens:
                raise BudgetExceeded("AAG remaining opportunity cannot admit a complete checked round")
            ledger.protect(run_id, role_key(number, "checker"), 1,
                           tokens_per_call=config.web_reservation_tokens)
            ledger.protect(run_id, role_key(number, "reader"), 1,
                           tokens_per_call=config.reader_reservation_tokens)

        def invoke(number: int, role: Role, request: dict[str, Any], model: type[T],
                validator: Callable[[T], None] | None = None) -> tuple[T, AagOperation]:
            phase = role_key(number, role)
            while True:
                operation_id = state["pending"].get(phase, phase)
                protocol_feedback = state.get("protocol_feedback", {}).get(phase)
                effective_request = _protocol_request(request, protocol_feedback)
                cached_path = run_dir / "accepted-operations" / f"{operation_id}.json"
                if cached_path.exists():
                    cached = json.loads(cached_path.read_bytes())
                    value = model.model_validate(cached["value"])
                    operation = AagOperation.model_validate(cached["operation"])
                    if validator is not None:
                        validator(value)
                    return value, operation
                native_receipt = run_dir / "model-operations" / operation_id / "codex-response-receipt.json"
                if time.time() >= state["deadline"] and not native_receipt.is_file():
                    raise BudgetExceeded("AAG absolute deadline reached")
                reservation = (config.reader_reservation_tokens if role == "reader" else
                               author_reservation if role == "author" else config.web_reservation_tokens)
                if operation_id not in state["executions_started"]:
                    if len(state["executions_started"]) >= config.max_executions:
                        raise BudgetExceeded("AAG execution ceiling reached")
                    if spend() + reservation > config.max_reported_or_reserved_tokens:
                        raise BudgetExceeded("AAG token opportunity reached")
                    state["executions_started"].append(operation_id)
                    state["pending"][phase] = operation_id
                    save_state()
                client = reader_client if role == "reader" or (role == "author" and no_web_author) else web_client
                native = None
                try:
                    native = client.run_json(run_id=run_id, operation_id=operation_id,
                                             role=phase, run_dir=run_dir, deadline=state["deadline"],
                                             timeout_seconds=config.session_timeout_seconds,
                                             reservation_tokens=reservation, **effective_request)
                    value = model.model_validate(native.value)
                    if validator is not None:
                        validator(value)
                    operation = AagOperation(operation_id=operation_id, role=role,
                        request_fingerprint=native.request_fingerprint, receipt_path=str(native.receipt_path.resolve()),
                        receipt_sha256=sha256(native.receipt_path.read_bytes()).hexdigest(),
                        payload_sha256=digest(effective_request["payload"]), instructions_sha256=digest(effective_request["instructions"]),
                        output_schema_sha256=digest(effective_request["output_schema"]), value_sha256=digest(value.model_dump(mode="json")),
                        usage=native.usage, source_events=list(native.source_events), protocol_feedback=protocol_feedback)
                    _save_exact(cached_path, {"value": value.model_dump(mode="json"), "operation": operation.model_dump(mode="json")})
                    return value, operation
                except Exception as exc:
                    acknowledged_invalid = (native is not None and isinstance(exc, (ValidationError, ValueError))) or getattr(exc, "repairable", False)
                    if not acknowledged_invalid:
                        if getattr(exc, "usage", None) is not None:
                            raise AagTerminalFailure(str(exc)) from exc
                        raise
                    # Valid negative/null judgments never enter this branch.
                    if role == "adjudicator" or state["protocol_repairs"].get(role, 0) >= 1:
                        raise AagTerminalFailure(f"AAG {role} exhausted its acknowledged protocol repair: {exc}") from exc
                    state["protocol_repairs"][role] = 1
                    state["pending"][phase] = phase + "-repair"
                    state.setdefault("protocol_feedback", {})[phase] = str(exc)[:2000]
                    save_state()
                    continue

        def persist_row(row: AagRound) -> None:
            if row.number < len(state["rounds"]):
                state["rounds"][row.number] = row.model_dump(mode="json")
            else:
                state["rounds"].append(row.model_dump(mode="json"))
            _save_exact(run_dir / "snapshots" / f"round-{row.number}-{digest(row.model_dump(mode='json'))}.json",
                        row.model_dump(mode="json"))
            save_state()

        def finish(status: AagState, failure: str | None = None) -> AagWebResult:
            rows = [AagRound.model_validate(item) for item in state["rounds"]]
            verified = next((row.candidate_id for row in reversed(rows) if _row_passes(row)), None)
            result = AagWebResult(task=task, safety_context=safety, task_sha256=task.task_sha256,
                safety_context_sha256=safety.context_sha256, task_execution_id=identifier, run_id=run_id,
                campaign_id=ledger.campaign_id,
                run_dir=str(run_dir), execution_config=config, client_profiles=profiles,
                policy_sha256=identity["policy_sha256"], implementation_sha256=identity["implementation_sha256"],
                started_at=state["started_at"], deadline=state["deadline"], state=status,
                rounds=rows, latest_candidate_id=rows[-1].candidate_id if rows else None,
                last_verified_candidate_id=verified, executions_started=state["executions_started"],
                protocol_repairs=state["protocol_repairs"], adjudications_used=state["adjudications_used"],
                owner_returns=state["owner_returns"], failure=failure, result_sha256="0" * 64,
                initial_parent=parent_binding)
            result = result.model_copy(update={"result_sha256": checked_result_digest(result)})
            verify_aag_result(result, verify_native=False)
            _save_exact(result_snapshot_path(result, run_dir), result.model_dump(mode="json"))
            atomic_json(run_dir / "aag-result.json", result.model_dump(mode="json"))
            state["last_state"] = status
            save_state()
            return result

        try:
            if state.get("terminal_failure_reason"):
                return finish("execution_failed", state["terminal_failure_reason"])
            for number in range(config.max_corrections + 1):
                previous = AagRound.model_validate(state["rounds"][number - 1]) if number else None
                if number >= len(state["rounds"]):
                    phase = role_key(number, "author")
                    pending_id = state["pending"].get(phase, phase)
                    pending_receipt = run_dir / "model-operations" / pending_id / "codex-response-receipt.json"
                    if not pending_receipt.is_file():
                        admit_round(number)
                    owner_feedback = state["forced_rounds"].get(str(number), [])
                    correction = (_correction(previous, owner_feedback=owner_feedback) if previous is not None
                                  else _initial_correction(parent_binding, task))
                    candidate, operation = invoke(number, "author", author_request(task, correction=correction), AagCandidate,
                        _validate_initial_draft if no_web_author and number == 0 and parent_binding is None else None)
                    row = AagRound(candidate_id=f"candidate-{number}", number=number, candidate=candidate,
                                   author_operation=operation, safety_context_sha256=safety.context_sha256,
                                   owner_feedback=owner_feedback)
                    persist_row(row)
                else:
                    row = AagRound.model_validate(state["rounds"][number])
                if row.candidate.text is None:
                    return finish("blocked", "; ".join(row.candidate.uncertainties))
                if row.reader is None:
                    reader, operation = invoke(number, "reader", reader_request(task, row.candidate),
                                                reader_assessment_type(task.purpose_policy), lambda item: validate_assessment(item, row.candidate))
                    row = row.model_copy(update={"reader": reader, "reader_operation": operation})
                    persist_row(row)
                if row.factual is None:
                    request = checker_request(task, safety, row.candidate, source_events=row.author_operation.source_events)
                    factual, operation = invoke(number, "checker", request, fact_assessment_type(task.purpose_policy),
                                                 lambda item: validate_assessment(item, row.candidate))
                    row = row.model_copy(update={"factual": factual, "checker_operation": operation,
                                                 "checker_input_sha256": digest(request["payload"])})
                    persist_row(row)
                if not _row_passes(row) and not state["adjudications_used"]:
                    for finding in _all_findings(row):
                        dispute = _dispute_for_row(row, previous, finding)
                        if dispute is None:
                            continue
                        adjudication, operation = invoke(number, "adjudicator",
                            adjudicator_request(task, safety, row.candidate, finding, dispute), AagAdjudication)
                        if adjudication.finding_id != finding["id"]:
                            raise ValueError("Adjudication targets a different finding")
                        state["adjudications_used"] = 1
                        row = row.model_copy(update={"adjudications": [*row.adjudications, adjudication],
                            "adjudication_operations": [*row.adjudication_operations, operation]})
                        persist_row(row)
                        break
                if _row_passes(row):
                    if str(number + 1) in state["forced_rounds"]:
                        continue
                    return finish("ready")
            return finish("needs_revision", "Material findings remain after the bounded correction rounds")
        except OutcomeUnknown as exc:
            return finish("interrupted_unknown", str(exc))
        except BudgetExceeded as exc:
            return finish("needs_revision" if state["rounds"] else "blocked", str(exc))
        except AagTerminalFailure as exc:
            state["terminal_failure_reason"] = str(exc)
            save_state()
            return finish("execution_failed", str(exc))
        except (ResearchRuntimeError, ValueError, OSError) as exc:
            return finish("execution_failed", str(exc))
        finally:
            # Only release task-owned holds which have no dispatched/unknown op.
            for number in range(config.max_corrections + 1):
                for role in ("reader", "checker"):
                    if state.get("last_state") in {"execution_failed", "interrupted_unknown"} and not state.get("terminal_failure_reason"):
                        continue
                    try:
                        ledger.release_protection(run_id, role_key(number, role),
                                                  reason="AAG invocation ended; unused scoped check capacity")
                    except (ResearchRuntimeError, ValueError):
                        # In-flight/unknown reservations must remain protected.
                        pass
