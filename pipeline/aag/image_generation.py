"""Image-only AAG execution behind the shared AAG entry point.

Private collection proof is never a writer dossier. Completed role operations
are saved before the next role, and exact accepted image bytes bind every round.
"""
from __future__ import annotations

import json
import time
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pipeline.aag.contracts import (
    AagAdjudication,
    AagCandidate,
    AagImageExecutionConfig,
    AagImageSelection,
    AagOperation,
    AagRound,
    AagSafetyContext,
    AagTask,
    AagWebResult,
    checked_result_digest,
    fact_assessment_type,
    native_schema,
    reader_assessment_type,
)
from pipeline.aag.image_contracts import FrozenImagePack
from pipeline.aag.prompts import IMAGE_PURPOSE_POLICY, policy_record, policy_sha256
from pipeline.aag.review import assessment_passes, findings, reader_request, validate_assessment
from pipeline.research.runtime import (
    BudgetExceeded,
    OutcomeUnknown,
    ResearchRuntimeError,
    atomic_json,
    digest,
    run_lock,
    safe_id,
)


class AagImageResult(AagWebResult):
    schema_version: Literal["aag_image_result.v1"] = "aag_image_result.v1"
    execution_config: AagImageExecutionConfig
    image_selection: AagImageSelection
    image_pack: FrozenImagePack
    image_pack_sha256: str
    adjudication_feedback: dict[str, str] = {}


def image_implementation_sha256() -> str:
    root = Path(__file__).parent
    names = ("contracts.py", "prompts.py", "author.py", "review.py", "service.py",
             "image_generation.py", "image_contracts.py", "image_collection.py", "image_workflow.py",
             "image_presentation.py", "execution.py", "compatibility.py", "guide_adapter.py", "guide_return.py")
    from pipeline.ai import codex_image_inputs, codex_web_client
    return digest({**{name: sha256((root / name).read_bytes()).hexdigest() for name in names},
                   "direct_client": sha256(Path(codex_web_client.__file__).read_bytes()).hexdigest(),
                   "image_inputs": sha256(Path(codex_image_inputs.__file__).read_bytes()).hexdigest()})


def _pack_attachments(pack: FrozenImagePack, base_dir: Path | None = None) -> list[dict[str, Any]]:
    from pipeline.aag.image_collection import pack_attachments
    return pack_attachments(pack, base_dir=base_dir)


def retain_pack_evidence(pack: FrozenImagePack, destination: Path, *, base_dir: Path | None = None) -> None:
    """Archive only this pack's referenced evidence, never a writable junction."""
    source = Path(base_dir or pack.root_dir).resolve()
    destination = Path(destination).resolve()
    paths = {item.path for item in [*pack.originals, *pack.inspection_views, *pack.images]}
    paths.update(item.acquisition_path for item in pack.originals)
    paths.update(item.body_path for item in pack.pages if item.body_path)
    for operation in pack.stage_operations:
        receipt = (source / operation.receipt_path).resolve()
        if not receipt.is_relative_to(source):
            raise ValueError("Pack operation outside its evidence root")
        paths.update(path.relative_to(source).as_posix() for path in receipt.parent.rglob("*") if path.is_file() and not path.name.endswith(".lock"))
    for relative in sorted(paths):
        original = (source / relative).resolve()
        target = (destination / relative).resolve()
        if not original.is_relative_to(source) or not target.is_relative_to(destination):
            raise ValueError("Pack evidence path escapes its root")
        data = original.read_bytes()
        if target.exists() and target.read_bytes() != data:
            raise ValueError("Archived image evidence changed")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)


def _retained_pack_root(result: AagImageResult, base_dir: Path | None = None) -> Path:
    root = Path(base_dir or result.run_dir) / "image-evidence"
    return root if root.is_dir() else Path(result.image_pack.root_dir)


def image_author_request(task: AagTask, pack: FrozenImagePack, *,
                         correction: dict[str, Any] | None = None,
                         base_dir: Path | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "identity": {"name": task.subject.name, "internal_kind": task.subject.kind,
                     "target_client": "Retail", "target_scope": "persistent setting at the local story opening"},
        "references": [{"id": f"image-{index:02d}", "kind": image.source_kind,
                         "use_scope": image.use_scope} for index, image in enumerate(pack.images, 1)],
    }
    if correction is not None:
        payload["correction"] = correction
    return {"instructions": policy_record(IMAGE_PURPOSE_POLICY)["author"], "payload": payload,
            "output_schema": native_schema(AagCandidate), "input_images": _pack_attachments(pack, base_dir)}


def image_checker_request(task: AagTask, safety: AagSafetyContext, pack: FrozenImagePack,
                          candidate: AagCandidate, *, base_dir: Path | None = None) -> dict[str, Any]:
    # Asset download URLs can contain expiring signatures. Their real exact
    # association stays in the bound pack, not credential-like native text.
    originals = {item.id: item for item in pack.originals}
    candidates = {item.id: item for item in pack.candidates}
    selected = [(image, originals[image.original_id], candidates[originals[image.original_id].candidate_id])
                for image in pack.images]
    selected_pages = {item.source_page_id for _, _, item in selected}
    selected_originals = {item.id for _, item, _ in selected}
    source_context = {}
    evidence_root = Path(base_dir or pack.root_dir).resolve()
    operations = {item.operation_id: item for item in pack.stage_operations}
    for image, original, _candidate in selected:
        inspection = next((item for item in pack.inspections if item.original_id == original.id
            and item.decision.status == "accepted" and item.decision.safe_for_writer), None)
        if inspection is None:
            raise ValueError("Selected image lacks its accepted inspection producer")
        operation = operations[inspection.operation_id]
        receipt = (evidence_root / operation.receipt_path).resolve()
        if not receipt.is_relative_to(evidence_root):
            raise ValueError("Inspection producer is outside the retained evidence root")
        request = json.loads((receipt.parent / "codex-request.json").read_bytes())
        row = next((item for item in request.get("payload", {}).get("image_inputs", [])
                    if item.get("inspection_id") == inspection.inspected_image_id), None)
        # Retain exactly what this image's real producer received. Re-running
        # a newer HTML parser must not change an archived checker assignment.
        if row is not None and "nearby_source_context" in row:
            source_context[image.id] = row["nearby_source_context"]
    proof = {
        "pack_sha256": pack.pack_sha256,
        "target_state": pack.target_state.model_dump(mode="json"),
        "selection": pack.selection.model_dump(mode="json"),
        "set_review": pack.review.model_dump(mode="json"),
        "inspections": [item.model_dump(mode="json") for item in pack.inspections
                        if item.original_id in selected_originals],
        "source_pages": [{"id": page.id, "url": page.final_url,
                          "body_sha256": page.body_sha256, "status": page.status}
                         for page in pack.pages if page.id in selected_pages],
        "source_associations": [{"attachment_id": f"image-{index:02d}", "image_id": image.id,
                                 "prepared_sha256": image.bytes_sha256, "original_id": original.id,
                                 "original_sha256": original.bytes_sha256, "candidate_id": item.id,
                                 "source_page_id": item.source_page_id, "source_page_url": item.source_page_url,
                                 "occurrence": item.occurrence, "caption": item.caption,
                                 "heading": item.heading, "crop_box": list(image.crop_box) if image.crop_box is not None else None,
                                 "source_kind": image.source_kind, "use_scope": image.use_scope,
                                 **({"nearby_source_context": source_context[image.id]} if image.id in source_context else {})}
                                for index, (image, original, item) in enumerate(selected, 1)],
    }
    return {"instructions": policy_record(IMAGE_PURPOSE_POLICY)["checker"],
            "payload": {"task": task.model_dump(mode="json"), "safety_context": safety.model_dump(mode="json"),
                        "candidate": candidate.model_dump(mode="json"), "image_pack_proof": proof},
            "output_schema": native_schema(fact_assessment_type(IMAGE_PURPOSE_POLICY)),
            "input_images": _pack_attachments(pack, base_dir)}


def image_correction(previous: AagRound, owner_feedback: list[str] | None = None) -> dict[str, Any]:
    public = findings(previous.reader, role="reader", candidate_id=previous.candidate_id) if previous.reader else []
    private = findings(previous.factual, role="checker", candidate_id=previous.candidate_id) if previous.factual else []
    rejected = {item.finding_id for item in previous.adjudications if item.decision == "reject"}
    public = [item for item in public if item["id"] not in rejected]
    private = [item for item in private if item["id"] not in rejected]
    boundaries = {
        "factual_support": "Remove or narrow this claim to supported pictured scenery and basic identity.",
        "depiction_scope": "Remove or narrow this claim to the accepted Retail depiction.",
        "representative_scope": "Do not make this local detail define more of the place than the accepted pictures support.",
        "local_spoilers": "Remove this quoted revelation; do not replace it with another identity or outcome claim.",
        "in_world": "Use in-world descriptive wording without game-system exposition.",
    }
    # Do not forward private explanations/required_constraint/source_accounts.
    # The exact offending words are already public; fixed constraints reveal no
    # replacement lore even if a checker accidentally states it in its report.
    safe_sources = [{"criterion": item["criterion"], "visible_quote": item["visible_quote"],
                     "required_constraint": boundaries[item["criterion"]]} for item in private]
    return {"previous_text": previous.candidate.text,
            "reader_findings": [{"criterion": item["criterion"], "visible_quote": item["visible_quote"],
                                 "required_change": item.get("required_change")} for item in public],
            "source_constraints": safe_sources, "owner_feedback": list(owner_feedback or [])}


def _passes(row: AagRound) -> bool:
    return bool(row.candidate.text and row.reader and row.factual
                and assessment_passes(row.reader, role="reader", candidate_id=row.candidate_id, adjudications=row.adjudications)
                and assessment_passes(row.factual, role="checker", candidate_id=row.candidate_id, adjudications=row.adjudications))


def _row_findings(row: AagRound) -> list[dict[str, Any]]:
    return [item for role, assessment in (("reader", row.reader), ("checker", row.factual))
            if assessment is not None for item in findings(assessment, role=role, candidate_id=row.candidate_id)]


def image_adjudicator_request(task: AagTask, safety: AagSafetyContext, pack: FrozenImagePack,
        row: AagRound, finding_id: str, reason: str, *, base_dir: Path | None = None) -> dict[str, Any]:
    finding = next((item for item in _row_findings(row) if item["id"] == finding_id), None)
    if finding is None:
        raise ValueError("Image adjudication must target an actual finding on this candidate")
    request = image_checker_request(task, safety, pack, row.candidate, base_dir=base_dir)
    request["instructions"] = policy_record(IMAGE_PURPOSE_POLICY)["adjudicator"] + (
        "\nPrivately judge this exact disputed finding against the actual attached accepted images, "
        "private collection proof, local safety and product purpose. Do not rewrite the caption. "
        "A reader finding must be judged from the actual words without filling gaps from pictures. "
        "Reject only with positive support for the criterion; preserve uncertainty when unresolved.")
    request["payload"].update(finding=finding, dispute={"private_evidence_or_product_reason": reason})
    request["output_schema"] = native_schema(AagAdjudication)
    return request


def _save_exact(path: Path, value: Any) -> None:
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ResearchRuntimeError(f"Saved image AAG artifact changed: {path}")
    else:
        atomic_json(path, value)


def _resolve_receipt(operation: AagOperation, result: AagImageResult, base_dir: Path | None) -> Path:
    path = Path(operation.receipt_path)
    if base_dir is not None:
        if path.is_absolute():
            try:
                path = Path(base_dir) / path.relative_to(Path(result.run_dir))
            except ValueError as exc:
                raise ValueError("Image AAG receipt outside its run") from exc
        else:
            path = Path(base_dir) / path
    return path


def verify_image_result(result: AagImageResult, *, base_dir: Path | None = None,
                        verify_native: bool = True) -> None:
    from pipeline.aag.image_collection import verify_frozen_pack
    from pipeline.ai.codex_web_client import (
        IMAGE_EXECUTION_PROFILE,
        IMAGE_WEB_EXECUTION_PROFILE,
        READER_EXECUTION_PROFILE,
    )
    result.safety_context.check_task(result.task)
    if result.task.purpose_policy != IMAGE_PURPOSE_POLICY or result.image_selection.purpose_policy != IMAGE_PURPOSE_POLICY:
        raise ValueError("Image AAG policy/selector mismatch")
    if (result.result_sha256 != checked_result_digest(result) or result.task_sha256 != result.task.task_sha256
            or result.safety_context_sha256 != result.safety_context.context_sha256
            or result.policy_sha256 != policy_sha256(IMAGE_PURPOSE_POLICY)
            or result.image_pack_sha256 != result.image_pack.pack_sha256):
        raise ValueError("Image AAG exact input/result binding changed")
    pack_root = _retained_pack_root(result, base_dir)
    verify_frozen_pack(result.image_pack, task=result.task, base_dir=pack_root, verify_native=verify_native)
    required = {"author": (IMAGE_EXECUTION_PROFILE, False), "web": (IMAGE_WEB_EXECUTION_PROFILE, True),
                "reader": (READER_EXECUTION_PROFILE, False)}
    for role, (profile, web) in required.items():
        value = result.client_profiles.get(role, {})
        if value.get("profile") != profile or value.get("allow_web") is not web:
            raise ValueError("Image AAG role capability changed")
    if len(set(result.executions_started)) != len(result.executions_started) or len(result.executions_started) > result.execution_config.max_executions:
        raise ValueError("Image AAG execution count changed")
    if len(result.rounds) > result.execution_config.max_corrections + 1 or result.deadline <= result.started_at:
        raise ValueError("Image AAG bounded opportunity changed")
    if result.latest_candidate_id != (result.rounds[-1].candidate_id if result.rounds else None):
        raise ValueError("Image AAG latest candidate mismatch")

    def verify_operation(operation: AagOperation, request: dict[str, Any], value: Any) -> None:
        if (operation.operation_id not in result.executions_started or operation.protocol_feedback is not None
                or operation.payload_sha256 != digest(request["payload"])
                or operation.instructions_sha256 != digest(request["instructions"])
                or operation.output_schema_sha256 != digest(request["output_schema"])
                or operation.value_sha256 != digest(value.model_dump(mode="json"))):
            raise ValueError("Image AAG request/result assignment changed")
        if not verify_native:
            return
        from pipeline.ai.codex_web_client import verify_saved_web_session
        receipt = _resolve_receipt(operation, result, base_dir)
        if sha256(receipt.read_bytes()).hexdigest() != operation.receipt_sha256:
            raise ValueError("Image AAG receipt changed")
        native = verify_saved_web_session(receipt, expected_request_fingerprint=operation.request_fingerprint)
        saved = json.loads((receipt.parent / "codex-request.json").read_bytes())
        if any(saved.get(key) != request[key] for key in ("instructions", "payload", "output_schema")):
            raise ValueError("Image AAG native request changed")
        profile = "author" if operation.role == "author" else "reader" if operation.role == "reader" else "web"
        if (saved["execution"] != result.client_profiles[profile] or saved["run_id"] != result.run_id
                or saved["operation_id"] != operation.operation_id or native.value != value.model_dump(mode="json")
                or native.usage != operation.usage or list(native.source_events) != operation.source_events):
            raise ValueError("Image AAG native producer binding changed")
        delivered = getattr(native, "image_delivery", None)
        if profile == "reader":
            if saved.get("input_images") or delivered:
                raise ValueError("Words-only reader received images")
        else:
            # The direct client cold verifier checks actual retained bytes and
            # delivery hashes. Bind that ordered list to this exact pack too.
            if not delivered:
                raise ValueError("Image AAG producer lacks actual image delivery")
            records = delivered.model_dump(mode="json") if hasattr(delivered, "model_dump") else delivered
            if [item["bytes_sha256"] for item in records["attachments"]] != [item.bytes_sha256 for item in result.image_pack.images]:
                raise ValueError("Writer/checker images differ from accepted pack")

    previous = None
    verified = None
    adjudication_count = 0
    for index, row in enumerate(result.rounds):
        if row.number != index or row.safety_context_sha256 != result.safety_context_sha256:
            raise ValueError("Image AAG round lineage changed")
        if row.candidate.source_account or row.author_operation.source_events or row.candidate.disputed_findings:
            raise ValueError("Image-only writer supplied forbidden source research")
        correction = image_correction(previous, row.owner_feedback) if previous is not None else None
        if index == 0 and result.initial_parent is not None:
            from pipeline.aag.service import load_aag_result
            parent = load_aag_result(Path(result.initial_parent.result_path))
            if not isinstance(parent, AagImageResult) or parent.image_pack_sha256 != result.image_pack_sha256:
                raise ValueError("Image owner return changed its accepted evidence")
            if parent.result_sha256 != result.initial_parent.result_sha256 or parent.campaign_id != result.campaign_id:
                raise ValueError("Image owner return parent changed")
            correction = image_correction(parent.latest_round, result.initial_parent.feedback)
        verify_operation(row.author_operation, image_author_request(result.task, result.image_pack, correction=correction, base_dir=pack_root), row.candidate)
        if row.reader is not None:
            if row.reader_operation is None or type(row.reader) is not reader_assessment_type(IMAGE_PURPOSE_POLICY):
                raise ValueError("Image reader producer/schema missing")
            validate_assessment(row.reader, row.candidate)
            verify_operation(row.reader_operation, reader_request(result.task, row.candidate), row.reader)
        if row.factual is not None:
            if row.checker_operation is None or type(row.factual) is not fact_assessment_type(IMAGE_PURPOSE_POLICY):
                raise ValueError("Image checker producer/schema missing")
            validate_assessment(row.factual, row.candidate)
            request = image_checker_request(result.task, result.safety_context, result.image_pack, row.candidate, base_dir=pack_root)
            if row.checker_input_sha256 != digest(request["payload"]):
                raise ValueError("Image factual input changed")
            verify_operation(row.checker_operation, request, row.factual)
        if len(row.adjudications) != len(row.adjudication_operations):
            raise ValueError("Image adjudication lacks its exact producer")
        for judgment, operation in zip(row.adjudications, row.adjudication_operations):
            adjudication_count += 1
            if adjudication_count > 1 or operation.role != "adjudicator" or judgment.finding_id not in result.adjudication_feedback:
                raise ValueError("Image adjudication allowance/target changed")
            request = image_adjudicator_request(result.task, result.safety_context, result.image_pack,
                row, judgment.finding_id, result.adjudication_feedback[judgment.finding_id], base_dir=pack_root)
            verify_operation(operation, request, judgment)
        if _passes(row):
            verified = row.candidate_id
        previous = row
    if result.last_verified_candidate_id != verified or (result.ready and (not result.rounds or not _passes(result.rounds[-1]))):
        raise ValueError("Image ready/verified state is not established")


def generate_image_aag(task: AagTask, safety_context: AagSafetyContext | None = None, *,
                       web_client: Any, reader_client: Any, image_writer_client: Any,
                       image_selection: AagImageSelection, image_pack: FrozenImagePack,
                       ledger: Any, run_id: str, run_dir: Path, task_execution_id: str | None = None,
                       config: AagImageExecutionConfig | None = None, deadline: float | None = None,
                       defer_corrections: bool = False, correction_feedback: list[str] | None = None,
                       correction_from_result_sha256: str | None = None,
                       initial_correction_from_result: AagImageResult | Path | None = None,
                       image_pack_base_dir: Path | None = None,
                       adjudication_feedback: dict[str, str] | None = None) -> AagImageResult:
    from pipeline.aag.contracts import AagParentBinding
    from pipeline.aag.image_collection import verify_frozen_pack
    from pipeline.aag.service import result_snapshot_path
    from pipeline.ai.codex_web_client import (
        IMAGE_EXECUTION_PROFILE,
        IMAGE_WEB_EXECUTION_PROFILE,
        READER_EXECUTION_PROFILE,
    )
    task = AagTask.model_validate(task)
    selection = AagImageSelection.model_validate(image_selection)
    pack = FrozenImagePack.model_validate(image_pack)
    config = AagImageExecutionConfig.model_validate(config or {})
    safety = safety_context or AagSafetyContext.minimal_for(task)
    safety.check_task(task)
    if task.purpose_policy != selection.purpose_policy:
        raise ValueError("Image mode requires its explicit image-only policy")
    initial_pack_root = Path(image_pack_base_dir) if image_pack_base_dir else Path(pack.root_dir) if Path(pack.root_dir).is_dir() else Path(run_dir) / "image-evidence"
    verify_frozen_pack(pack, task=task, base_dir=initial_pack_root)
    profiles = {"web": web_client.execution_record(), "reader": reader_client.execution_record(), "author": image_writer_client.execution_record()}
    for key, client, profile, allow_web in (("web", web_client, IMAGE_WEB_EXECUTION_PROFILE, True),
                                           ("reader", reader_client, READER_EXECUTION_PROFILE, False),
                                           ("author", image_writer_client, IMAGE_EXECUTION_PROFILE, False)):
        if profiles[key].get("profile") != profile or profiles[key].get("allow_web") is not allow_web or getattr(client, "ledger", ledger) is not ledger:
            raise ValueError("Image AAG needs explicit role capabilities and shared accounting")
    run_id = safe_id(run_id)
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    pack_root = run_dir / "image-evidence"
    if initial_pack_root.is_dir():
        retain_pack_evidence(pack, pack_root, base_dir=initial_pack_root)
    verify_frozen_pack(pack, task=task, base_dir=pack_root)
    identifier = safe_id(task_execution_id or f"image-{task.task_sha256[:12]}-{digest(str(run_dir))[:8]}")
    checkpoint = run_dir / "aag-execution.json"
    if checkpoint.exists() and initial_correction_from_result is None:
        saved_parent = json.loads(checkpoint.read_bytes())["identity"].get("initial_parent")
        if saved_parent:
            initial_correction_from_result = Path(saved_parent["result_path"])
            correction_feedback = saved_parent["feedback"]
    parent = None
    parent_snapshot = None
    if initial_correction_from_result is not None:
        from pipeline.aag.service import load_aag_result
        if isinstance(initial_correction_from_result, Path):
            parent = load_aag_result(initial_correction_from_result)
            located = initial_correction_from_result.resolve()
            parent_base = located if located.is_dir() else located.parent.parent if located.parent.name == "snapshots" else located.parent
            parent_snapshot = result_snapshot_path(parent, parent_base)
        else:
            parent = initial_correction_from_result
            verify_image_result(parent)
            parent_snapshot = result_snapshot_path(parent)
        if (not correction_feedback or parent.image_pack_sha256 != pack.pack_sha256 or parent.campaign_id != ledger.campaign_id
                or parent.task != task or parent.task_execution_id == identifier):
            raise ValueError("Image owner return must preserve exact task/evidence/campaign and use a new identity")
    binding = AagParentBinding(result_path=str(parent_snapshot), result_sha256=parent.result_sha256,
        task_execution_id=parent.task_execution_id, run_id=parent.run_id, campaign_id=parent.campaign_id,
        feedback=correction_feedback) if parent is not None else None
    identity = {"schema_version": "aag_image_execution_state.v1", "task": task.model_dump(mode="json"),
                "safety_context": safety.model_dump(mode="json"), "image_selection": selection.model_dump(mode="json"),
                "image_pack_sha256": pack.pack_sha256, "run_id": run_id, "run_dir": str(run_dir),
                "task_execution_id": identifier, "campaign_id": ledger.campaign_id, "config": config.model_dump(mode="json"),
                "client_profiles": profiles, "policy_sha256": policy_sha256(IMAGE_PURPOSE_POLICY),
                "implementation_sha256": image_implementation_sha256(),
                "initial_parent": binding.model_dump(mode="json") if binding else None}
    with run_lock(run_dir / "aag-task-ownership"):
        if checkpoint.exists():
            state = json.loads(checkpoint.read_bytes())
            if state["identity"] != identity:
                raise ResearchRuntimeError("Image AAG inputs/code/profile changed; start explicit fresh work")
        else:
            now = time.time()
            state = {"identity": identity, "started_at": now, "deadline": min(now + config.deadline_seconds, deadline) if deadline else now + config.deadline_seconds,
                     "rounds": [], "executions_started": [], "owner_returns": [], "forced_rounds": {},
                     "pending": {}, "protocol_repairs": {}, "protocol_feedback": {}}
            atomic_json(checkpoint, state)
        if adjudication_feedback:
            if len(adjudication_feedback) != 1 or not all(isinstance(value, str) and value.strip() for value in adjudication_feedback.values()):
                raise ValueError("Image mode permits one explicit private adjudication reason")
            existing = state.get("adjudication_feedback", {})
            if existing and existing != adjudication_feedback:
                raise ValueError("Image adjudication opportunity is already assigned")
            actual = {item["id"] for value in state["rounds"] for item in _row_findings(AagRound.model_validate(value))}
            if not set(adjudication_feedback).issubset(actual):
                raise ValueError("Image adjudication needs an exact existing finding")
            state["adjudication_feedback"] = adjudication_feedback
            atomic_json(checkpoint, state)
        _save_exact(run_dir / "aag-task.json", task.model_dump(mode="json"))
        _save_exact(run_dir / "aag-safety-context.json", safety.model_dump(mode="json"))
        _save_exact(run_dir / "image-pack.json", pack.model_dump(mode="json"))
        if correction_feedback and parent is None:
            if not state["rounds"]:
                raise ValueError("Image owner feedback needs an exact prior candidate")
            prior = json.loads((run_dir / "aag-result.json").read_bytes())
            if correction_from_result_sha256 and correction_from_result_sha256 != prior["result_sha256"]:
                raise ValueError("Owner return targets a different image result")
            feedback_id = digest({"result": prior["result_sha256"], "feedback": correction_feedback})
            if not any(row["id"] == feedback_id for row in state["owner_returns"]):
                number = len(state["rounds"])
                if number > config.max_corrections:
                    raise BudgetExceeded("Image correction allowance exhausted")
                state["owner_returns"].append({"id": feedback_id, "result_sha256": prior["result_sha256"], "feedback": correction_feedback, "round": number})
                state["forced_rounds"][str(number)] = correction_feedback
                atomic_json(checkpoint, state)

        def spend() -> int:
            total = 0
            for operation_id in state["executions_started"]:
                entry = ledger.operation(run_id, operation_id)
                if entry is not None:
                    total += entry["reserved_tokens"] if entry.get("input_tokens") is None else entry["input_tokens"] + entry["output_tokens"]
            return total

        def save_row(row: AagRound) -> None:
            value = row.model_dump(mode="json")
            if row.number < len(state["rounds"]):
                state["rounds"][row.number] = value
            else:
                state["rounds"].append(value)
            _save_exact(run_dir / "snapshots" / f"round-{row.number}-{digest(value)}.json", value)
            atomic_json(checkpoint, state)

        def finish(status: str, failure: str | None = None) -> AagImageResult:
            rows = [AagRound.model_validate(value) for value in state["rounds"]]
            result = AagImageResult(task=task, safety_context=safety, task_sha256=task.task_sha256,
                safety_context_sha256=safety.context_sha256, task_execution_id=identifier, run_id=run_id,
                campaign_id=ledger.campaign_id, run_dir=str(run_dir), execution_config=config,
                client_profiles=profiles, policy_sha256=identity["policy_sha256"], implementation_sha256=identity["implementation_sha256"],
                started_at=state["started_at"], deadline=state["deadline"], state=status, rounds=rows,
                latest_candidate_id=rows[-1].candidate_id if rows else None,
                last_verified_candidate_id=next((row.candidate_id for row in reversed(rows) if _passes(row)), None),
                executions_started=state["executions_started"], protocol_repairs={}, owner_returns=state["owner_returns"],
                failure=failure, result_sha256="0" * 64, initial_parent=binding,
                image_selection=selection, image_pack=pack, image_pack_sha256=pack.pack_sha256,
                adjudication_feedback=state.get("adjudication_feedback", {}))
            result = result.model_copy(update={"result_sha256": checked_result_digest(result)})
            verify_image_result(result, verify_native=False)
            _save_exact(result_snapshot_path(result, run_dir), result.model_dump(mode="json"))
            atomic_json(run_dir / "aag-result.json", result.model_dump(mode="json"))
            state["last_state"] = status
            atomic_json(checkpoint, state)
            return result

        def invoke(number: int, role: str, request: dict[str, Any], model: Any) -> tuple[Any, AagOperation]:
            operation_id = safe_id(f"{identifier}-r{number}-{role}")
            accepted = run_dir / "accepted-operations" / f"{operation_id}.json"
            if accepted.exists():
                value = json.loads(accepted.read_bytes())
                return model.model_validate(value["value"]), AagOperation.model_validate(value["operation"])
            receipt = run_dir / "model-operations" / operation_id / "codex-response-receipt.json"
            if time.time() >= state["deadline"] and not receipt.exists():
                raise BudgetExceeded("Image AAG deadline reached")
            reservation = (config.web_reservation_tokens if role in {"checker", "adjudicator"} else
                max(config.reader_reservation_tokens, profiles["author"]["max_input_tokens"] + profiles["author"]["max_output_tokens"]) if role == "author"
                else config.reader_reservation_tokens)
            if operation_id not in state["executions_started"]:
                if len(state["executions_started"]) >= config.max_executions or spend() + reservation > config.max_reported_or_reserved_tokens:
                    raise BudgetExceeded("Image AAG execution/token allowance reached")
                state["executions_started"].append(operation_id)
                atomic_json(checkpoint, state)
            client = image_writer_client if role == "author" else reader_client if role == "reader" else web_client
            native = client.run_json(run_id=run_id, operation_id=operation_id, role=operation_id,
                run_dir=run_dir, deadline=state["deadline"], timeout_seconds=config.session_timeout_seconds,
                reservation_tokens=reservation, **request)
            value = model.model_validate(native.value)
            if role == "author":
                if value.source_account or value.disputed_findings or native.source_events:
                    raise ValueError("Image writer returned forbidden source research")
            elif role != "adjudicator":
                validate_assessment(value, AagRound.model_validate(state["rounds"][number]).candidate)
            operation = AagOperation(operation_id=operation_id, role=role,
                request_fingerprint=native.request_fingerprint, receipt_path=str(native.receipt_path.resolve()),
                receipt_sha256=sha256(native.receipt_path.read_bytes()).hexdigest(), payload_sha256=digest(request["payload"]),
                instructions_sha256=digest(request["instructions"]), output_schema_sha256=digest(request["output_schema"]),
                value_sha256=digest(value.model_dump(mode="json")), usage=native.usage, source_events=list(native.source_events))
            _save_exact(accepted, {"value": value.model_dump(mode="json"), "operation": operation.model_dump(mode="json")})
            return value, operation

        try:
            for number in range(config.max_corrections + 1):
                previous = AagRound.model_validate(state["rounds"][number - 1]) if number else None
                if number >= len(state["rounds"]):
                    if number and defer_corrections:
                        return finish("needs_revision", "Raw checks complete; correction deferred")
                    # Admit the entire checked round before paying for its author.
                    author_reservation = max(config.reader_reservation_tokens, profiles["author"]["max_input_tokens"] + profiles["author"]["max_output_tokens"])
                    if spend() + author_reservation + config.reader_reservation_tokens + config.web_reservation_tokens > config.max_reported_or_reserved_tokens:
                        raise BudgetExceeded("Cannot admit complete image checked round")
                    for role, tokens in (("reader", config.reader_reservation_tokens), ("checker", config.web_reservation_tokens)):
                        ledger.protect(run_id, safe_id(f"{identifier}-r{number}-{role}"), 1, tokens_per_call=tokens)
                    feedback = state["forced_rounds"].get(str(number), [])
                    correction = image_correction(previous, feedback) if previous is not None else image_correction(parent.latest_round, correction_feedback) if parent else None
                    candidate, operation = invoke(number, "author", image_author_request(task, pack, correction=correction, base_dir=pack_root), AagCandidate)
                    row = AagRound(candidate_id=f"candidate-{number}", number=number, candidate=candidate,
                        author_operation=operation, safety_context_sha256=safety.context_sha256, owner_feedback=feedback)
                    save_row(row)
                else:
                    row = AagRound.model_validate(state["rounds"][number])
                if row.candidate.text is None:
                    return finish("blocked", "; ".join(row.candidate.uncertainties))
                if row.reader is None:
                    assessment, operation = invoke(number, "reader", reader_request(task, row.candidate), reader_assessment_type(IMAGE_PURPOSE_POLICY))
                    row = row.model_copy(update={"reader": assessment, "reader_operation": operation})
                    save_row(row)
                if row.factual is None:
                    request = image_checker_request(task, safety, pack, row.candidate, base_dir=pack_root)
                    assessment, operation = invoke(number, "checker", request, fact_assessment_type(IMAGE_PURPOSE_POLICY))
                    row = row.model_copy(update={"factual": assessment, "checker_operation": operation, "checker_input_sha256": digest(request["payload"])})
                    save_row(row)
                for finding_id, reason in state.get("adjudication_feedback", {}).items():
                    if any(item["id"] == finding_id for item in _row_findings(row)) and not row.adjudications:
                        if any(value.get("adjudications") for value in state["rounds"]):
                            raise ValueError("Image lifetime adjudication allowance exhausted")
                        request = image_adjudicator_request(task, safety, pack, row, finding_id, reason, base_dir=pack_root)
                        judgment, operation = invoke(number, "adjudicator", request, AagAdjudication)
                        if judgment.finding_id != finding_id:
                            raise ValueError("Image adjudicator returned a different finding")
                        row = row.model_copy(update={"adjudications": [judgment], "adjudication_operations": [operation]})
                        save_row(row)
                if _passes(row) and str(number + 1) not in state["forced_rounds"]:
                    return finish("ready")
            return finish("needs_revision", "Material findings remain after bounded image corrections")
        except OutcomeUnknown as exc:
            return finish("interrupted_unknown", str(exc))
        except BudgetExceeded as exc:
            return finish("needs_revision" if state["rounds"] else "blocked", str(exc))
        except (ResearchRuntimeError, ValueError, OSError) as exc:
            return finish("execution_failed", str(exc))
        finally:
            for number in range(config.max_corrections + 1):
                for role in ("reader", "checker"):
                    if state.get("last_state") in {"execution_failed", "interrupted_unknown"}:
                        continue
                    try:
                        ledger.release_protection(run_id, safe_id(f"{identifier}-r{number}-{role}"), reason="Image AAG invocation stopped or completed")
                    except (ResearchRuntimeError, ValueError):
                        pass
