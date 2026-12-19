"""Explicit saved-guide review commands. Offline commands never load execution."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from functools import wraps
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, cast

import typer
from click import get_current_context
from click.core import ParameterSource

from pipeline.evaluation.models import AnnotationRecord, CollectionRecord, record_digest
from pipeline.evaluation.reporting import load_store, public_summary, selected_results, write_report
from pipeline.evaluation.store import CaseStore, create_only, validate_roots
from pipeline.research.captures import canonical_bytes

app = typer.Typer(
    help="Import and review explicitly selected saved guides; no publication approval."
)


def _json(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _safe_command[**Parameters, Return](
    function: Callable[Parameters, Return],
) -> Callable[Parameters, Return]:
    @wraps(function)
    def wrapped(*args: Parameters.args, **kwargs: Parameters.kwargs) -> Return:
        try:
            return function(*args, **kwargs)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            # Source paths, model notes and exception strings stay in restricted
            # files. A terminal's default output contains no such diagnostic.
            _json({"status": "error", "error_code": "review_command_failed"})
            raise typer.Exit(1) from None

    return wrapped


@app.command("import")
@_safe_command
def import_command(
    archive: Annotated[
        list[Path],
        typer.Option("--archive", help="Explicit archive directory; repeat for each input."),
    ],
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "saved-guides",
    report_path: Annotated[str, typer.Option("--report-path")] = "guide-report.json",
    predecessor_collection: Annotated[
        Path | None, typer.Option("--predecessor-collection", help="Explicit prior collection for predecessor case/hash bindings.")
    ] = None,
    predecessor_collection_id: Annotated[
        str, typer.Option("--predecessor-collection-id", help="Registered collection ID within the prior collection directory.")
    ] = "saved-guides",
) -> None:
    from pipeline.evaluation.importers import import_archives

    record = import_archives(
        archive, collection_dir, collection_id=collection_id, report_path=report_path,
        predecessor_root=predecessor_collection, predecessor_collection_id=predecessor_collection_id,
    )
    _json(
        {
            "status": "imported",
            "planned_cases": len(record.case_ids),
            "collection_path": str(collection_dir.resolve()),
        }
    )


@app.command("inspect")
@_safe_command
def inspect_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "saved-guides",
    evaluation_id: Annotated[str | None, typer.Option("--evaluation-id")] = None,
) -> None:
    store, collection = load_store(collection_dir, collection_id)
    summary = public_summary(store, collection, evaluation_id)
    # Inspection is statuses only; actual text is available in local reports.
    for row in summary["rows"]:
        row.pop("views")
    _json(summary)


@app.command("report")
@_safe_command
def report_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "saved-guides",
    evaluation_id: Annotated[str | None, typer.Option("--evaluation-id")] = None,
    private: Annotated[
        bool,
        typer.Option(
            "--private", help="Also write separately named restricted source-aware reports."
        ),
    ] = False,
) -> None:
    store, collection = load_store(collection_dir, collection_id)
    _json(
        {
            "status": "written",
            "paths": write_report(store, collection, evaluation_id=evaluation_id, private=private),
        }
    )


@app.command("compare")
@_safe_command
def compare_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    left_case: Annotated[str, typer.Option("--left-case")],
    right_case: Annotated[str, typer.Option("--right-case")],
    left_view: Annotated[str, typer.Option("--left-view")],
    right_view: Annotated[str, typer.Option("--right-view")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "saved-guides",
    seed: Annotated[int, typer.Option("--seed")] = 0,
) -> None:
    from pipeline.evaluation.comparisons import write_comparison

    store, collection = load_store(collection_dir, collection_id)
    if left_case == right_case or any(
        key not in collection.case_ids for key in (left_case, right_case)
    ):
        raise ValueError("Select two different collection cases")
    _json(
        write_comparison(
            store,
            store.get_case(left_case),
            store.get_case(right_case),
            left_view,
            right_view,
            seed=seed,
        )
    )


@app.command("adjudicate")
@_safe_command
def adjudicate_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    case_id: Annotated[str, typer.Option("--case-id")],
    result_id: Annotated[str, typer.Option("--result-id")],
    annotation_id: Annotated[str, typer.Option("--annotation-id")],
    author: Annotated[str, typer.Option("--author")],
    author_kind: Annotated[
        str, typer.Option("--author-kind", help="owner, editor, agent or other")
    ],
    decision: Annotated[
        str, typer.Option("--decision", help="upheld, narrowed, rejected or unresolved")
    ],
    reason: Annotated[str, typer.Option("--reason")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "saved-guides",
    finding_id: Annotated[str | None, typer.Option("--finding-id")] = None,
) -> None:
    store, collection = load_store(collection_dir, collection_id)
    if case_id not in collection.case_ids:
        raise ValueError("Case is outside collection")
    case, result = store.get_case(case_id), store.get_result(result_id)
    finding = (
        next(
            (
                item
                for item in (result.payload or {}).get("findings", [])
                if item.get("id") == finding_id
            ),
            None,
        )
        if finding_id
        else None
    )
    if finding_id and finding is None:
        raise ValueError("Finding unavailable")
    try:
        previous = store.get_annotation(annotation_id)
        created_at = previous.created_at
    except FileNotFoundError:
        created_at = datetime.now(UTC).isoformat()
    values = dict(
        annotation_id=annotation_id,
        case_id=case_id,
        case_sha256=case.digest,
        result_id=result_id,
        result_sha256=record_digest(result),
        finding_id=finding_id,
        author=author,
        author_kind=author_kind,
        decision=decision,
        reason=reason,
        created_at=created_at,
    )
    path = store.put_annotation(AnnotationRecord.model_validate(values))
    _json(
        {
            "status": "recorded",
            "path": str(path),
            "machine_grade_changed": False,
            "publication_authority": "none",
        }
    )


def _run(
    collection_dir: Path,
    collection_id: str,
    evaluation_id: str,
    campaign: Path,
    case: list[str],
    view: list[str],
    resume: bool,
    model: str,
    effort: str,
    max_calls: int,
    max_tokens: int,
    deadline_seconds: int,
    timeout_seconds: int,
    max_input_tokens: int,
    max_output_tokens: int,
    allow_revealed: bool,
    pair: tuple[str, str] | None = None,
    swap_order: bool = False,
    seed: int = 0,
) -> None:
    # Import execution only for the two commands that explicitly permit calls.
    from pipeline.evaluation.execution import ReviewExecutionConfig, execute_evaluation

    config = ReviewExecutionConfig(
        evaluation_id=evaluation_id,
        model=model,
        reasoning_effort=effort,
        max_calls=max_calls,
        max_tokens=max_tokens,
        deadline_seconds=deadline_seconds,
        timeout_seconds=timeout_seconds,
        max_input_tokens=max_input_tokens,
        max_output_tokens=max_output_tokens,
        allow_revealed=allow_revealed,
        pair_seed=seed,
    )
    store, _ = load_store(collection_dir, collection_id)
    run_dir = store._confined("collection", f"evaluations/{evaluation_id}")
    if resume:
        frozen = json.loads((run_dir / "evaluation-manifest.json").read_bytes())["binding"][
            "config"
        ]
        requested = config.model_dump()
        context = get_current_context()
        option_names = {"reasoning_effort": "effort", "pair_seed": "seed"}
        for key, value in requested.items():
            option = option_names.get(key, key)
            if context.get_parameter_source(option) == ParameterSource.COMMANDLINE:
                frozen[key] = value
        config = ReviewExecutionConfig.model_validate(frozen)
    summary = execute_evaluation(
        collection_dir,
        collection_id,
        run_dir,
        campaign,
        config=config,
        case_ids=case,
        views=view,
        resume=resume,
        pair=pair,
        swap_order=swap_order,
    )
    # Detailed per-case identities/pair mappings are restricted execution files.
    _json(
        {
            "status": summary["status"],
            "planned_cases": summary["planned_cases"],
            "planned_roles": summary["planned_roles"],
            "counts": summary["counts"],
            "run_path": str(run_dir),
        }
    )


@app.command("evaluate")
@_safe_command
def evaluate_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    evaluation_id: Annotated[str, typer.Option("--evaluation-id")],
    campaign: Annotated[Path, typer.Option("--campaign", help="Existing campaign ledger only.")],
    case: Annotated[list[str], typer.Option("--case", help="Explicit case ID; repeat as needed.")],
    view: Annotated[
        list[str], typer.Option("--view", help="Exact view selector; repeat as needed.")
    ],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "saved-guides",
    resume: Annotated[
        bool, typer.Option("--resume", help="Reuse original settings and deadline.")
    ] = False,
    model: Annotated[str, typer.Option("--model")] = "gpt-6.2-sol",
    effort: Annotated[str, typer.Option("--effort")] = "medium",
    max_calls: Annotated[int, typer.Option("--max-calls")] = 160,
    max_tokens: Annotated[int, typer.Option("--max-tokens")] = 24_000_000,
    deadline_seconds: Annotated[int, typer.Option("--deadline-seconds")] = 7200,
    timeout_seconds: Annotated[int, typer.Option("--timeout-seconds")] = 1800,
    max_input_tokens: Annotated[int, typer.Option("--max-input-tokens")] = 256_000,
    max_output_tokens: Annotated[int, typer.Option("--max-output-tokens")] = 32768,
    allow_revealed: Annotated[bool, typer.Option("--allow-revealed")] = False,
) -> None:
    _run(
        collection_dir,
        collection_id,
        evaluation_id,
        campaign,
        case,
        view,
        resume,
        model,
        effort,
        max_calls,
        max_tokens,
        deadline_seconds,
        timeout_seconds,
        max_input_tokens,
        max_output_tokens,
        allow_revealed,
    )


@app.command("evaluate-pair")
@_safe_command
def evaluate_pair_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    evaluation_id: Annotated[str, typer.Option("--evaluation-id")],
    campaign: Annotated[Path, typer.Option("--campaign")],
    left_case: Annotated[str, typer.Option("--left-case")],
    right_case: Annotated[str, typer.Option("--right-case")],
    view: Annotated[str, typer.Option("--view", help="One exact selector shared by both cases.")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "saved-guides",
    resume: Annotated[bool, typer.Option("--resume")] = False,
    swap_order: Annotated[bool, typer.Option("--swap-order")] = False,
    seed: Annotated[int, typer.Option("--seed")] = 0,
    model: Annotated[str, typer.Option("--model")] = "gpt-6.2-sol",
    effort: Annotated[str, typer.Option("--effort")] = "medium",
    max_calls: Annotated[int, typer.Option("--max-calls")] = 160,
    max_tokens: Annotated[int, typer.Option("--max-tokens")] = 24_000_000,
    deadline_seconds: Annotated[int, typer.Option("--deadline-seconds")] = 7200,
    timeout_seconds: Annotated[int, typer.Option("--timeout-seconds")] = 1800,
) -> None:
    _run(
        collection_dir,
        collection_id,
        evaluation_id,
        campaign,
        [left_case, right_case],
        [view],
        resume,
        model,
        effort,
        max_calls,
        max_tokens,
        deadline_seconds,
        timeout_seconds,
        256_000,
        32768,
        False,
        pair=(left_case, right_case),
        swap_order=swap_order,
        seed=seed,
    )


@app.command("calibration-import")
@_safe_command
def calibration_import_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "calibration",
    suite_dir: Annotated[Path | None, typer.Option("--suite-dir")] = None,
) -> None:
    from pipeline.evaluation.calibration import DEFAULT_SUITE, load_calibration_suite

    validate_roots(collection_dir, [suite_dir or DEFAULT_SUITE])
    cases, labels, hashes = load_calibration_suite(suite_dir or DEFAULT_SUITE)
    store = CaseStore(collection_dir)
    try:
        collection = store.get_collection(collection_id)
    except FileNotFoundError:
        collection = CollectionRecord(
            collection_id=collection_id,
            archives=(),
            case_ids=tuple(case.case_id for case in cases),
            frozen_inputs_sha256=record_digest(hashes),
            created_at=datetime.now(UTC).isoformat(),
        )
    if collection.frozen_inputs_sha256 != record_digest(hashes) or collection.case_ids != tuple(
        case.case_id for case in cases
    ):
        raise ValueError("Calibration inputs changed")
    store.put_collection(collection)
    for case in cases:
        store.put_case(case)
    for name, value in (("labels", labels), ("hashes", hashes)):
        create_only(
            store._confined("collection", f"restricted/calibration/{name}.json"),
            canonical_bytes(value),
        )
    _json({"status": "imported", "planned_cases": len(cases), "collection_path": str(store.root)})


@app.command("calibrate-score")
@_safe_command
def calibrate_score_command(
    collection_dir: Annotated[Path, typer.Option("--collection-dir")],
    evaluation_id: Annotated[str, typer.Option("--evaluation-id")],
    view: Annotated[str, typer.Option("--view", help="One exact evaluated view per case.")],
    collection_id: Annotated[str, typer.Option("--collection-id")] = "calibration",
) -> None:
    from pipeline.evaluation.calibration import (
        CalibrationLabels,
        CalibrationObservation,
        score_calibration,
    )

    store, collection = load_store(collection_dir, collection_id)
    labels = CalibrationLabels.model_validate_json(
        store._confined("collection", "restricted/calibration/labels.json").read_bytes()
    )
    manifest_bytes = store._confined(
        "collection", f"evaluations/{evaluation_id}/evaluation-manifest.json"
    ).read_bytes()
    manifest = json.loads(manifest_bytes)
    fingerprints = {
        name: sha256(
            store._confined("collection", f"restricted/calibration/{name}").read_bytes()
        ).hexdigest()
        for name in ("hashes.json", "labels.json")
    }
    if manifest["binding"].get("calibration_fingerprints") != fingerprints:
        raise ValueError(
            "Calibration labels were not frozen before this evaluation or have changed"
        )
    results = selected_results(store, collection, evaluation_id)
    observations = []
    annotation_hashes: dict[str, str] = {}
    for label in labels.labels:
        case = store.get_case(label.case_id)
        matches = [
            snapshot
            for snapshot in case.views
            if view in {snapshot.key, f"{snapshot.origin}/{snapshot.variant_id}/{snapshot.key}"}
        ]
        if len(matches) != 1:
            raise ValueError("Select exact calibration view")
        exact = matches[0]
        candidates = [
            (result, judgment)
            for result in results
            if result.case_id == label.case_id
            and result.case_sha256 == case.digest
            and result.view_sha256 == exact.display_sha256
            and result.view_key == exact.key
            and result.view_variant_id == exact.variant_id
            and result.view_origin == exact.origin
            and result.execution_status == "completed"
            for judgment in (result.payload or {}).get("criteria", [])
            if judgment.get("criterion") == label.criterion
        ]
        if len(candidates) > 1:
            raise ValueError("Ambiguous calibration judgments")
        result, judgment = candidates[0] if candidates else (None, None)
        materialities = (
            [
                finding.get("materiality")
                for finding in (result.payload or {}).get("findings", [])
                if finding.get("id") in judgment.get("finding_ids", [])
            ]
            if result and judgment
            else []
        )
        materiality = next(
            (
                kind
                for kind in ("material", "minor", "optional", "unverified")
                if kind in materialities
            ),
            None,
        )
        annotations = (
            tuple(
                item
                for item in store.list_annotations(result_id=result.result_id)
                if item.finding_id is None or item.finding_id in judgment.get("finding_ids", [])
            )
            if result and judgment
            else ()
        )
        annotation_hashes.update((item.annotation_id, record_digest(item)) for item in annotations)
        observations.append(
            CalibrationObservation(
                case_id=label.case_id,
                criterion=label.criterion,
                machine_state=judgment["state"] if judgment else None,
                machine_materiality=cast(
                    Literal["material", "minor", "optional", "unverified"] | None, materiality
                ),
                annotation_dispositions=[item.decision for item in annotations],
            )
        )
    score = score_calibration(labels, observations)
    scoped_score = {
        **score,
        "schema_version": "scoped_calibration_diagnostics.v1",
        "evaluation_binding": {
            "evaluation_id": evaluation_id,
            "run_id": manifest["run_id"],
            "manifest_sha256": sha256(manifest_bytes).hexdigest(),
            "view_selector": view,
            "results": [
                {"result_id": item.result_id, "sha256": record_digest(item)}
                for item in sorted(results, key=lambda item: item.result_id)
            ],
            "annotations": [
                {"annotation_id": identity, "sha256": fingerprint}
                for identity, fingerprint in sorted(annotation_hashes.items())
            ],
        },
    }
    path = store._confined(
        "collection",
        f"reports/restricted/calibration-scoped-{record_digest(scoped_score)[:24]}.json",
    )
    create_only(path, canonical_bytes(scoped_score))
    _json(
        {
            "status": "scored",
            "counts": score["counts"],
            "private_path": str(path),
            "label_author_kind": labels.author_kind,
        }
    )
