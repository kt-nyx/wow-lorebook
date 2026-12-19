"""Explicit development assessments through the existing native execution guards.

The immutable manifest says what will be assessed. Private packets and attempts
retain the actual questions and answers; returned summaries contain statuses and
references only. This service never creates campaigns or changes guide approval.
"""

from __future__ import annotations

import base64
import json
import random
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, Field, field_validator

from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.ai.config import AISettings
from pipeline.ai.json_client import CodexJSONSession
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.ai.turns import ModelTurn, ResearchResponseError, _check_completed
from pipeline.evaluation import packets, rubric
from pipeline.evaluation.models import (
    CaseRecord,
    ReviewModel,
    ReviewResult,
    ViewSnapshot,
    record_digest,
)
from pipeline.evaluation.native_wire import decode_native_response
from pipeline.evaluation.quote_catalog import CitationCatalog, CitationRole, build_citation_catalog
from pipeline.evaluation.response_schema import build_response_schema
from pipeline.evaluation.store import CaseStore, create_only, validate_roots
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.models import schema_for_model
from pipeline.research.runtime import (
    OutcomeUnknown,
    ResearchRuntimeError,
    RunState,
    atomic_json,
    canonical_bytes,
    run_lock,
    safe_id,
)


class ReviewExecutionConfig(ReviewModel):
    """Frozen local opportunity limits; these are not subscription credit costs."""

    evaluation_id: str
    max_calls: int = Field(default=160, gt=0)
    max_tokens: int = Field(default=24_000_000, gt=0)
    deadline_seconds: int = Field(default=7200, gt=0)
    max_input_tokens: int = Field(default=256_000, gt=0)
    max_output_tokens: int = Field(default=32768, gt=0)
    timeout_seconds: int = Field(default=1800, gt=0)
    model: str = "gpt-6.2-sol"
    reasoning_effort: str = "medium"
    max_corrections: int = Field(default=1, ge=0, le=1)
    allow_revealed: bool = False
    pair_seed: int = 0

    @field_validator("evaluation_id")
    @classmethod
    def valid_identity(cls, value: str) -> str:
        safe_id("review-" + value)
        return value


def _read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("Execution record must be an object")
    return value


def _publish(path: Path, value: Any) -> None:
    create_only(path, canonical_bytes(value))


def _selector(view: ViewSnapshot) -> str:
    return f"{view.origin}/{view.variant_id}/{view.key}"


def _select_views(case: CaseRecord, requested: Sequence[str] | None,
                  allow_revealed: bool) -> list[ViewSnapshot]:
    if requested is None:
        return [view for view in case.views if view.context.disclosure == "concealed"]
    selected: list[ViewSnapshot] = []
    for key in requested:
        matches = [view for view in case.views if key in {view.key, _selector(view)}]
        if len(matches) != 1:
            raise ValueError("View selection is missing or ambiguous; use origin/variant/key")
        view = matches[0]
        if view.context.disclosure != "concealed" and not allow_revealed:
            raise ValueError("Revealed assessment requires allow_revealed=True")
        if view in selected:
            raise ValueError("Duplicate view selection")
        selected.append(view)
    return selected


def _code_fingerprint() -> str:
    paths = [Path(__file__), Path(packets.__file__), Path(rubric.__file__)]
    # Freeze the code that supplies envelopes, schema conversion and transport,
    # including dirty source bytes rather than merely a Git revision.
    root = Path(__file__).resolve().parents[1]
    paths.extend(root / name for name in (
        "evaluation/models.py", "evaluation/store.py", "ai/json_client.py",
        "ai/codex_research_client.py", "research/models.py", "research/runtime.py",
        "research/codex_runtime.py", "research/guide_review.py",
        "evaluation/response_schema.py", "evaluation/criteria.py",
        "evaluation/native_wire.py", "evaluation/policy.py",
        "evaluation/quote_catalog.py", "ai/research_tokens.py",
    ))
    return record_digest({path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
                          for path in paths})


def _operation(run_id: str, item: dict[str, Any], attempt: int) -> str:
    return "eval-" + record_digest({"run": run_id, "item": item, "attempt": attempt})[:48]


def _inventory(store: CaseStore, identities: Sequence[str], requested: Sequence[str] | None,
               config: ReviewExecutionConfig) -> tuple[dict[str, CaseRecord], list[dict[str, Any]]]:
    cases: dict[str, CaseRecord] = {}
    rows: list[dict[str, Any]] = []
    for identity in identities:
        path = store._record_path("cases", identity)
        raw_hash = sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        try:
            case = store.get_case(identity)
        except (OSError, ValueError, KeyError, TypeError):
            rows.append({"case_id": identity, "case_sha256": None,
                         "record_sha256": raw_hash, "error_code": "case_unavailable", "views": []})
            continue
        cases[identity] = case
        selected = _select_views(case, requested, config.allow_revealed) if case.completion.manuscript == "present" else []
        error = ("manuscript_unavailable" if case.completion.manuscript != "present"
                 else "no_selected_view" if not selected else None)
        rows.append({"case_id": identity, "case_sha256": case.digest, "record_sha256": raw_hash, "error_code": error,
                     "views": [{"selector": _selector(view), "sha256": view.display_sha256,
                                "markdown_sha256": view.markdown_sha256} for view in selected]})
    return cases, rows


def _plan(rows: list[dict[str, Any]], cases: dict[str, CaseRecord], pair: tuple[str, str] | None,
          swap_order: bool, seed: int) -> list[dict[str, Any]]:
    if pair is not None:
        if len(pair) != 2 or pair[0] == pair[1] or any(key not in cases for key in pair):
            raise ValueError("Pair evaluation requires two distinct available cases")
        if any(row["error_code"] or len(row["views"]) != 1 for row in rows):
            raise ValueError("Pair evaluation requires exactly one present selected view per case")
        order = list(pair)
        random.Random(seed).shuffle(order)
        mapping = {row["case_id"]: row["views"][0]["selector"] for row in rows}
        return [{"case_id": pair[0], "view": mapping[pair[0]], "role": "pairwise",
                 "pair": order if index == 0 else list(reversed(order)),
                 "pair_views": mapping, "order": index}
                for index in range(2 if swap_order else 1)]
    plan: list[dict[str, Any]] = []
    for row in rows:
        identity = row["case_id"]
        if row["error_code"]:
            # Missing/unparseable rows stay in the frozen inventory. They have
            # no pretend view or model operation.
            continue
        plan.append({"case_id": identity, "view": None, "role": "source_intent"})
        for view in row["views"]:
            plan.extend({"case_id": identity, "view": view["selector"], "role": role}
                        for role in ("newcomer", "source_assessor"))
    return plan


def _find_view(case: CaseRecord, selector: str | None) -> ViewSnapshot | None:
    return next((view for view in case.views if _selector(view) == selector), None)


class _Evaluation:
    def __init__(self, store: CaseStore, run_dir: Path, manifest: dict[str, Any],
                 state: RunState, ledger: CodexCampaignLedger, client: CodexResearchClient,
                 settings: AISettings, config: ReviewExecutionConfig) -> None:
        self.store, self.run_dir, self.manifest = store, run_dir, manifest
        self.state, self.ledger, self.config = state, ledger, config
        self.settings = settings
        self.turns: dict[str, ModelTurn] = {}
        self.session = CodexJSONSession(client, run_id=manifest["run_id"], run_dir=run_dir,
                                        runtime_state=state, on_turn=self.turns.__setitem__)
        self.stopped = False

    def _repairable(self, operation: str) -> bool:
        turn = self.turns.get(operation)
        row = self.ledger.operation(self.manifest["run_id"], operation)
        if turn is None or row is None or row["status"] != "completed":
            return False
        try:
            _check_completed(turn)
        except ResearchResponseError:
            # The native adapter deliberately maps acknowledged invalid output
            # to a failed synthetic turn. Only these exact content failures are
            # repairable; access, guards, tools and acknowledgement mismatches
            # remain execution stops even when usage was reported.
            if turn.payload.get("error", {}).get("message") not in {
                "Codex action violates the exact enabled host function schema",
                "Codex final message is not a JSON object",
                "Codex completed without a final structured message",
            }:
                return False
        return (all(type(row.get(key)) is int and row[key] >= 0 for key in ("input_tokens", "output_tokens"))
                and self.ledger.summary()["blocked"] is None
                and time.time() < self.state.data["deadline"]
                and (self.run_dir / "model-operations" / operation / "codex-response-receipt.json").is_file())

    def _complete(self, operation: str, request: dict[str, Any]) -> dict[str, Any]:
        return self.session.complete(
            settings=self.settings, system_prompt=request["system_prompt"],
            user_prompt=canonical_bytes(request["packet"]).decode("utf-8"),
            response_json_schema=request["response_json_schema"],
            response_schema_name="review_" + request["role"], operation_id=operation,
        )

    def assess(self, item: dict[str, Any], case: CaseRecord, packet: dict[str, Any],
               *, view: ViewSnapshot | None, validate: Callable[[Any], ReviewModel],
               unavailable: str | None = None) -> ReviewResult:
        role = item["role"]
        citations = build_citation_catalog(cast(CitationRole, role), case, view) if role != "pairwise" else None
        catalog_hash = citations.digest if citations else None
        if self.manifest["binding"]["planned_catalog_hashes"].get(record_digest(item)) != catalog_hash:
            raise ResearchRuntimeError("Planned evaluation citation catalog changed")
        schema = build_response_schema(role, case, view, citations=citations)
        if self.manifest["binding"]["planned_schema_hashes"].get(record_digest(item)) != record_digest(schema):
            raise ResearchRuntimeError("Planned evaluation response schema changed")
        base: dict[str, Any] = {"system_prompt": packets.ROLE_INSTRUCTIONS[role], "packet": packet,
                "response_json_schema": schema, "role": role, "citation_catalog_sha256": catalog_hash}
        request = base
        result_id = self.manifest["run_id"] + "-" + record_digest(item)[:40]
        status, error, payload, operation, receipt_ref = "not_evaluated", unavailable, None, None, None
        if self.stopped:
            error = "evaluation_stopped"
        if error is None:
            if citations is not None and packet.get("citation_catalog") != citations.packet():
                raise ResearchRuntimeError("Evaluation packet citation catalog changed")
            for attempt in range(self.config.max_corrections + 1):
                operation = _operation(self.manifest["run_id"], item, attempt)
                request_path = self.run_dir / "packets" / f"{operation}.json"
                _publish(request_path, request)
                attempt_path = self.run_dir / "attempts" / f"{operation}.json"
                if attempt_path.exists():
                    record = _read(attempt_path)
                    if record["input_sha256"] != record_digest(request):
                        raise ResearchRuntimeError("Saved evaluation attempt input changed")
                    if record["status"] in {"completed", "invalid"}:
                        charged = self.ledger.operation(self.manifest["run_id"], operation)
                        receipt = self.run_dir / "model-operations" / operation / "codex-response-receipt.json"
                        if charged is None or charged["status"] != "completed" or not receipt.is_file():
                            raise ResearchRuntimeError("Saved evaluation attempt lost its original acknowledged operation")
                        # Reuse the transport's exact request/receipt verifier;
                        # acknowledged replay never dispatches or consumes time.
                        try:
                            replay = self._complete(operation, request)
                        except ResearchResponseError as exc:
                            if record["status"] != "invalid" or str(exc) != record["error"]:
                                raise ResearchRuntimeError("Saved evaluation acknowledgement changed") from exc
                        else:
                            if replay != record["response"]:
                                raise ResearchRuntimeError("Saved evaluation response changed")
                else:
                    raw: dict[str, Any] | None = None
                    try:
                        raw = self._complete(operation, request)
                        validate(decode_native_response(role, raw, citations=citations))
                        record = {"status": "completed", "response": raw, "error": None,
                                  "repairable": False}
                    except (ValueError, ResearchRuntimeError) as exc:
                        acknowledged = self._repairable(operation)
                        is_content = isinstance(exc, (ValueError, ResearchResponseError))
                        unknown = isinstance(exc, OutcomeUnknown)
                        record = {"status": "invalid" if acknowledged and is_content else
                                  "uncertain" if unknown else "stopped",
                                  "response": raw, "error": str(exc),
                                  "retained_turn": self.turns[operation].payload if operation in self.turns else None,
                                  "repairable": acknowledged and is_content}
                    record.update(operation_id=operation, input_sha256=record_digest(request))
                    if record["status"] == "invalid" and record.get("response") is None:
                        receipt_path = self.run_dir / "model-operations" / operation / "codex-response-receipt.json"
                        final = _read(receipt_path).get("final_base64")
                        record["retained_answer"] = base64.b64decode(final, validate=True).decode("utf-8") if final else None
                    _publish(attempt_path, record)
                receipt = self.run_dir / "model-operations" / operation / "codex-response-receipt.json"
                if receipt.is_file():
                    receipt_ref = self.store.artifact_ref("collection", receipt)
                if record["status"] == "completed":
                    payload = validate(decode_native_response(role, record["response"], citations=citations)).model_dump(mode="json")
                    status, error = "completed", None
                    break
                if record["status"] in {"stopped", "uncertain"}:
                    status, error = record["status"], "outcome_unknown" if record["status"] == "uncertain" else "execution_stopped"
                    self.stopped = True
                    break
                status, error = "failed", "invalid_response"
                if not record["repairable"] or attempt == self.config.max_corrections:
                    break
                # A correction retains only this role's original authorized
                # packet, answer and host errors. No new role knowledge enters.
                request = {**base, "packet": {
                    "original_packet": base["packet"],
                    "previous_response": record["response"] if record.get("response") is not None
                    else record.get("retained_answer", record.get("retained_turn")),
                    "validation_errors": record["error"],
                    "corrects_attempt_sha256": record_digest(record),
                }}
        related = {key: self.manifest["binding"]["case_hashes"][key]
                   for key in item.get("pair", []) if key != case.case_id}
        result = ReviewResult.model_validate(dict(
            result_id=result_id, case_id=case.case_id, case_sha256=case.digest,
            view_key=view.key if view else None, view_sha256=view.display_sha256 if view else None,
            view_variant_id=view.variant_id if view else None, view_origin=view.origin if view else None,
            role=role, rubric_sha256=rubric.RUBRIC_SHA256,
            build_sha256=self.manifest["binding"]["build_sha256"], input_sha256=record_digest(request),
            evaluator=self.config.model + "/" + self.config.reasoning_effort,
            created_at=self.manifest["created_at"], execution_status=status,
            operation_id=operation, receipt_ref=receipt_ref, payload=payload,
            finding_ids=tuple(finding["id"] for finding in (payload or {}).get("findings", [])),
            error_code=error, related_case_sha256=related,
        ))
        self.store.put_result(result)
        return result


def execute_evaluation(
    collection_dir: str | Path, collection_id: str, run_dir: str | Path,
    campaign_path: str | Path, *, config: ReviewExecutionConfig | None = None,
    case_ids: Sequence[str] | None = None, views: Sequence[str] | None = None,
    resume: bool = False, settings: AISettings | None = None,
    pair: tuple[str, str] | None = None, swap_order: bool = False,
) -> dict[str, Any]:
    """Assess frozen saved views, or explicitly judge a blind pair.

    ``run_dir`` is a proper descendant of the collection. Bare view keys select
    only a unique view; ``origin/variant/key`` disambiguates exact variants.
    Pair mode requires two case IDs and one view selector shared by both cases.
    ``settings``, if provided, overrides model, effort and timeout in ``config``.
    Resume with omitted config/settings reconstructs their frozen values.
    """
    root, run = Path(collection_dir).resolve(), Path(run_dir).resolve()
    if run == root or not run.is_relative_to(root):
        raise ValueError("Evaluation run directory must be inside the collection")
    collection = CaseStore(root).get_collection(collection_id)
    store = CaseStore(root, archives=collection.archives)
    validate_roots(run, [archive.path for archive in collection.archives])
    with run_lock(run / "evaluation-ownership"):
        manifest_path = run / "evaluation-manifest.json"
        runtime_path = run / "runtime-state.json"
        old = _read(manifest_path) if resume and manifest_path.is_file() else None
        if resume and (old is None or not runtime_path.is_file()):
            raise ResearchRuntimeError("Resume requires original evaluation manifest and runtime state")
        if not resume and (manifest_path.exists() or runtime_path.exists()):
            raise ResearchRuntimeError("Evaluation state already exists; select unchanged resume")
        if old is not None and old.get("schema_version") != "review_execution.v1":
            raise ResearchRuntimeError("Unsupported original evaluation manifest schema")
        if config is None:
            if old is None:
                raise ValueError("A fresh evaluation requires ReviewExecutionConfig")
            config = ReviewExecutionConfig.model_validate(old["binding"]["config"])
        if settings is None:
            executable = old["binding"]["settings"]["codex_executable"] if old else None
            settings = AISettings(model=config.model, reasoning_effort=config.reasoning_effort,
                                  request_timeout_seconds=config.timeout_seconds,
                                  codex_executable=Path(executable) if executable else None)
        else:
            config = ReviewExecutionConfig.model_validate({**config.model_dump(),
                "model": settings.model, "reasoning_effort": settings.reasoning_effort,
                "timeout_seconds": settings.request_timeout_seconds})
        if not settings.enabled or settings.provider != "codex_subscription":
            raise ResearchRuntimeError("Review requires enabled native Codex subscription execution")
        if old is not None:
            case_ids = case_ids if case_ids is not None else old["binding"]["selected_cases"]
            views = views if views is not None else old["binding"]["requested_views"]
            pair = pair if pair is not None else (tuple(old["binding"]["pair"]) if old["binding"]["pair"] else None)
            swap_order = swap_order or old["binding"]["swap_order"]
        selected = list(pair or (collection.case_ids if case_ids is None else case_ids))
        if not selected or len(set(selected)) != len(selected) or any(key not in collection.case_ids for key in selected):
            raise ValueError("Select distinct cases belonging to the frozen collection")
        if swap_order and pair is None:
            raise ValueError("Swapped order requires explicit pair mode")
        if pair is not None and (views is None or len(views) != 1):
            raise ValueError("Pair mode requires exactly one explicit view selector")
        cases, inventory = _inventory(store, selected, views, config)
        plan = _plan(inventory, cases, pair, swap_order, config.pair_seed)
        campaign_file = Path(campaign_path).resolve()
        recorded_campaign = _read(campaign_file)
        ledger = CodexCampaignLedger(campaign_file, recorded_campaign["campaign_id"],
            max_calls=recorded_campaign["max_calls"], max_tokens=recorded_campaign["max_tokens"],
            require_existing=True)
        run_id = "review-" + config.evaluation_id
        campaign = ledger.summary()
        ledger_run = campaign["runs"].get(run_id)
        if (resume and ledger_run is None) or (not resume and ledger_run is not None):
            raise ResearchRuntimeError("Evaluation ledger run is missing on resume or already exists for a fresh run")
        client = CodexResearchClient(ledger, executable=settings.codex_executable,
            model=config.model, reasoning_effort=config.reasoning_effort,
            max_input_tokens=config.max_input_tokens, max_output_tokens=config.max_output_tokens,
            timeout_seconds=config.timeout_seconds, input_counter=CodexTokenEstimate(config.model))
        profile = client.execution_record()
        calibration_paths = [root / "restricted" / "calibration" / name for name in ("hashes.json", "labels.json")]
        if any(path.exists() for path in calibration_paths) and not all(path.is_file() for path in calibration_paths):
            raise ResearchRuntimeError("Calibration requires both original label and fingerprint files")
        calibration = {path.name: sha256(path.read_bytes()).hexdigest()
                       for path in calibration_paths if path.is_file()}
        planned_catalogs: dict[str, CitationCatalog | None] = {
            record_digest(item): build_citation_catalog(cast(CitationRole, item["role"]), cases[item["case_id"]],
                _find_view(cases[item["case_id"]], item["view"])) if item["role"] != "pairwise" else None
            for item in plan
        }
        planned_schema_hashes = {
            record_digest(item): record_digest(build_response_schema(
                item["role"], cases[item["case_id"]], _find_view(cases[item["case_id"]], item["view"]),
                citations=planned_catalogs[record_digest(item)]))
            for item in plan
        }
        binding = {
            "collection_id": collection_id, "collection_sha256": record_digest(collection),
            "collection_path": str(root), "run_path": str(run), "selected_cases": selected,
            "requested_views": list(views) if views is not None else None,
            "pair": list(pair) if pair is not None else None, "swap_order": swap_order,
            "inventory": inventory, "plan": plan,
            "case_hashes": {key: case.digest for key, case in cases.items()},
            "config": config.model_dump(mode="json"), "execution_profile": profile,
            "settings": {"provider": settings.provider, "enabled": settings.enabled,
                         "codex_executable": profile.get("executable")},
            "campaign": {"path": str(campaign_file), "campaign_id": ledger.campaign_id,
                         "max_calls": campaign["max_calls"], "max_tokens": campaign["max_tokens"]},
            "rubric_sha256": rubric.RUBRIC_SHA256, "prompts_sha256": packets.PROMPTS_SHA256,
            "schemas_sha256": record_digest({key: schema_for_model(cast(type[BaseModel], value)) for key, value in rubric.ROLE_MODELS.items()}),
            "planned_schema_hashes": planned_schema_hashes,
            "planned_catalog_hashes": {key: catalog.digest if catalog else None for key, catalog in planned_catalogs.items()},
            "build_sha256": _code_fingerprint(),
            "calibration_fingerprints": calibration,
        }
        if old is not None and (old.get("binding") != binding or old.get("run_id") != run_id):
            raise ResearchRuntimeError("Evaluation inputs, settings, campaign or implementation changed")
        state = RunState(run, binding, {"json": config.max_calls}, deadline_seconds=config.deadline_seconds)
        if old is not None:
            if old["deadline"] != state.data["deadline"]:
                raise ResearchRuntimeError("Original evaluation deadline changed")
            manifest = old
        else:
            manifest = {"schema_version": "review_execution.v1", "run_id": run_id,
                        "created_at": datetime.now(UTC).isoformat(), "deadline": state.data["deadline"],
                        "binding": binding}
            _publish(manifest_path, manifest)
            ledger.attach_run(run_id, max_calls=config.max_calls, max_tokens=config.max_tokens)
        evaluator = _Evaluation(store, run, manifest, state, ledger, client, settings, config)
        results: list[ReviewResult] = []
        completed: dict[tuple[str, str | None, str], ReviewModel] = {}
        pair_payloads: list[rubric.PairwisePayload] = []
        for item in plan:
            validate: Callable[[Any], ReviewModel]
            case = cases[item["case_id"]]
            view = _find_view(case, item["view"])
            role = item["role"]
            intent = completed.get((case.case_id, None, "source_intent"))
            newcomer = completed.get((case.case_id, item["view"], "newcomer"))
            unavailable = None
            if role == "pairwise":
                a, b = (cases[key] for key in item["pair"])
                va = cast(ViewSnapshot, _find_view(a, item["pair_views"][a.case_id]))
                vb = cast(ViewSnapshot, _find_view(b, item["pair_views"][b.case_id]))
                packet = packets.build_blind_pair_packet(va, vb)
                validate = partial(rubric.validate_pairwise_payload, view_a=va, view_b=vb)
            elif role == "source_intent":
                packet = packets.build_source_intent_packet(case)
                unavailable = None if rubric.eligible_sources(case) else "verified_originals_unavailable"
                validate = partial(rubric.validate_role_payload, "source_intent", case=case)
            elif role == "newcomer":
                packet = packets.build_newcomer_packet(case, cast(ViewSnapshot, view))
                validate = partial(rubric.validate_role_payload, "newcomer", case=case, view=view)
            else:
                if intent is None or newcomer is None:
                    packet = {"role": role, "dependency_status": "unavailable"}
                    unavailable = "dependency_unavailable"
                else:
                    packet = packets.build_source_assessor_packet(case, cast(ViewSnapshot, view),
                        cast(rubric.SourceIntentPayload, intent), cast(rubric.NewcomerPayload, newcomer))
                validate = partial(rubric.validate_role_payload, "source_assessor", case=case, view=view,
                                   intent=cast(rubric.SourceIntentPayload, intent),
                                   newcomer=cast(rubric.NewcomerPayload, newcomer))
            result = evaluator.assess(item, case, packet, view=view, validate=validate, unavailable=unavailable)
            results.append(result)
            if result.execution_status == "completed":
                parsed = validate(result.payload)
                completed[(case.case_id, item["view"], role)] = parsed
                if role == "pairwise":
                    pair_payloads.append(cast(rubric.PairwisePayload, parsed))
        # A terminal ledger cannot be reopened by attach_run. On a stopped or
        # uncertain execution retain active/stopped authority and all receipts.
        if not evaluator.stopped and (ledger_run is None or ledger_run["status"] == "active"):
            ledger.close_run(run_id, "complete")
        counts = {status: sum(result.execution_status == status for result in results)
                  for status in ("completed", "not_evaluated", "failed", "stopped", "uncertain")}
        summary: dict[str, Any] = {
            "schema_version": "review_execution_summary.v1", "run_id": run_id,
            "status": "stopped" if evaluator.stopped else "completed",
            "planned_cases": len(inventory), "planned_roles": len(plan), "counts": counts,
            "planned_view_contexts": sum(len(row["views"]) for row in inventory),
            "distinct_displayed_texts": len({view["markdown_sha256"] for row in inventory for view in row["views"]}),
            "first_attempt_invalid_count": sum(
                _read(path)["status"] == "invalid" for item in plan
                if (path := run / "attempts" / f"{_operation(run_id, item, 0)}.json").is_file()),
            "corrected_role_count": sum(result.execution_status == "completed"
                and result.operation_id == _operation(run_id, item, 1)
                for item, result in zip(plan, results, strict=True)),
            "cases": [{"case_id": row["case_id"], "error_code": row["error_code"],
                       "completion": cases[row["case_id"]].completion.model_dump(mode="json") if row["case_id"] in cases else None,
                       "selected_views": len(row["views"])} for row in inventory],
            "results": [{"result_id": result.result_id, "case_id": result.case_id,
                         "view_key": result.view_key, "role": result.role,
                         "execution_status": result.execution_status, "error_code": result.error_code,
                         "path": store._record_path("results", result.result_id).relative_to(root).as_posix()}
                        for result in results],
            "publication": "not_assessed",
        }
        if pair is not None:
            consistency = rubric.swapped_pair_consistency(*pair_payloads) if len(pair_payloads) == 2 else None
            decisions = pair_payloads[0].decisions if pair_payloads else []
            summary["pairwise"] = {
                "comparison_scope": "descriptive_visible_text_preference",
                "preferences": {decision.criterion: (
                    "uncertain" if consistency is not None and consistency[decision.criterion] == "uncertain"
                    else plan[0]["pair"][0 if decision.preference == "A" else 1]
                    if decision.preference in {"A", "B"} else decision.preference) for decision in decisions},
                "swapped_consistency": consistency,
            }
        atomic_json(run / "evaluation-progress.json", summary)
        return summary
