"""CLI entrypoint for staged lore pipeline commands."""

import json
from contextlib import ExitStack
from pathlib import Path

import typer

from pipeline.aag.commands import export_aag_task, research_section
from pipeline.aag.guide_return import correct_guide_aag
from pipeline.ai.config import load_ai_settings
from pipeline.common.io import read_json, write_json
from pipeline.common.linguistics import describe
from pipeline.common.request_capture import capture_requests
from pipeline.common.run_context import (
    RunArtifactsExistError,
    _default_artifacts_runs_dir,
    create_run_context,
    ensure_run_context,
    record_stage_reexecution,
)
from pipeline.evaluation.commands import app as guide_review_app
from pipeline.orchestrator.flow import run_pipeline_flow
from pipeline.orchestrator.stages import (
    run_addon_bundle_stage,
    run_coalesce_stage,
    run_discovery_enrich_stage,
    run_discovery_stage,
    run_draft_stage,
    run_glossary_terms_stage,
    run_ingest_stage,
    run_linker_stage,
    run_traverse_stage,
    run_validate_stage,
)
from pipeline.research.commands import (
    research_codex_preview,
    research_continue_entries,
    research_correct,
    research_preview,
    research_resume,
)
from pipeline.research.runtime import ResearchRuntimeError

app = typer.Typer(help="Lorebook pipeline CLI.")
app.add_typer(guide_review_app, name="guide-review")


@app.callback()
def cli() -> None:
    """CLI command group."""


def _research_root(identifier: str) -> Path | None:
    candidate = Path(identifier)
    root = candidate.resolve() if candidate.is_dir() else _default_artifacts_runs_dir() / identifier
    explicit = root.name.startswith("research-codex-") or any((root / name).is_file() for name in
                   ("research-report.json", "guide-report.json", "authoring-receipt.json", "artifact-map.json", "catalog-request.json",
                    "run-manifest.json", "bundle_approval.json"))
    for name in ("run-manifest.json", "bundle/manifest.json", "bundle_approval.json", "authoring-receipt.json", "artifact-map.json"):
        path = root / name
        if not path.is_file():
            continue
        value = read_json(path)
        if not isinstance(value, dict):
            raise ValueError("Cannot identify the existing bundle/run authoring route")
        route, schema = value.get("route"), value.get("schema_version")
        if route in {"research-preview", "research-guide-v2"} or schema in {"bundle_approval.v3", "bundle_approval.v4", "guide_bundle.v2", "guide_artifact_map.v1"} or (isinstance(schema, str) and schema.startswith(("research_", "AuthoringReceipt", "ResearchArtifactMap"))):
            explicit = True
        elif route not in (None, "outline-preview"):
            raise ValueError("Unknown existing bundle/run authoring route")
    return root if explicit else None


def _research_status(root: Path) -> dict:
    from pipeline.addon.approval import bundle_fingerprint, verify_bundle_approval
    from pipeline.addon.authoring_receipt import (
        propose_research_artifact_map,
        verify_authoring_receipt,
        verify_research_artifact_map,
    )
    from pipeline.addon.package_runtime import runtime_review_fingerprint

    if (root / "reports/outline_report.json").exists():
        raise ValueError("Research and outline authoring markers conflict")
    manifest_path = root / "run-manifest.json"
    code_identity = {}
    if manifest_path.is_file():
        from pipeline.research.results import read_manifest, read_research_result
        from pipeline.research.stage import recorded_code_identity

        code_identity = recorded_code_identity(read_manifest(root)["frozen"])
        saved = read_research_result(root)
        if saved.route != "research-preview":
            return {**code_identity, "route": saved.route, "output": str(root), "complete": saved.complete,
                    "status": saved.status, "release_certified": False, "report": str(saved.report_path),
                    "pages": saved.pages, "catalog_blockers": saved.report.get("catalog_blockers", []),
                    "human_approval": False, "publication": "pending"}
    receipt = root / "authoring-receipt.json"
    if receipt.is_file():
        checked = verify_authoring_receipt(receipt)
        if checked.schema_version == "AuthoringReceipt.v2":
            bundle = root / checked.bundle_path if checked.bundle_path is not None else None
            approval = root / "bundle_approval.json"
            approved = False
            if approval.is_file():
                if bundle is None:
                    raise ValueError("An inspection without a bundle cannot have release approval")
                verify_bundle_approval(bundle, approval)
                approved = True
            return {**code_identity, "route": checked.route, "operation": checked.operation,
                "output": str(bundle) if bundle is not None else None, "bundle": str(bundle) if bundle is not None else None,
                "complete": checked.complete, "catalog_state": "qualified" if checked.complete else "incomplete",
                "release_certified": approved, "human_approval": approved, "publication": "approved" if approved else "pending",
                "actual_client": checked.actual_client, "report": str(receipt), "issues": checked.issues,
                "pages": {key: value.model_dump(mode="json") for key, value in checked.pages.items()},
                "sha256": checked.bundle_sha256, "runtime_sha256": checked.runtime_sha256}
        bundle, complete, report = root / checked.bundle_path, checked.complete, receipt
    else:
        public_manifest = root / "bundle/manifest.json"
        if (root / "catalog-request.json").is_file() or (public_manifest.is_file()
                and read_json(public_manifest).get("schema_version") == "guide_bundle.v2"):
            raise ValueError("Guide catalog status requires its exact authoring receipt; prepare it with research-review")
        checked_run = verify_research_artifact_map(root, propose_research_artifact_map(root))
        bundle, complete, report = root / "bundle", checked_run.complete, root / "research-report.json"
    approval = root / "bundle_approval.json"
    approved = False
    if approval.is_file():
        verify_bundle_approval(bundle, approval)
        approved = True
    return {**code_identity, "route": "research-preview", "output": str(bundle), "complete": complete,
            "release_certified": approved, "report": str(report), "sha256": bundle_fingerprint(bundle),
            "runtime_sha256": runtime_review_fingerprint(bundle)}


@app.command()
def health(
    json_output: bool = typer.Option(default=False, help="Emit JSON status output."),
) -> None:
    """Return a simple status for bootstrap verification."""
    settings = load_ai_settings()
    ai_health = settings.as_health_payload()
    payload = {"status": "ok", "ai": ai_health}
    if json_output:
        typer.echo(json.dumps(payload))
        return
    typer.echo(
        "ok "
        f"provider={ai_health['provider']} "
        f"provider_ready={ai_health['provider_ready']} "
        f"model={ai_health['model']} "
        f"google_ready={ai_health['google_ready']}"
    )


def _echo_run(context_run_id: str, stage: str) -> None:
    typer.echo(f"run_id={context_run_id} stage={stage}")


def _normalized_fact_check_profile(value: str) -> str:
    return value.strip().lower()


def _parse_fact_check_profile(value: str) -> str:
    normalized = _normalized_fact_check_profile(value)
    if normalized not in {"off", "warn", "strict"}:
        raise typer.BadParameter(
            "fact-check profile must be one of: off, warn, strict (case-insensitive)."
        )
    return normalized


@app.command()
def ingest(run_id: str | None = typer.Option(default=None, help="Existing run id.")) -> None:
    """Run ingest stage (fetch + normalize)."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "ingest")
    run_ingest_stage(context)
    _echo_run(context.run_id, "ingest")


@app.command()
def discovery(run_id: str = typer.Option(..., help="Existing run id.")) -> None:
    """Run deterministic discovery artifact stage."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "discovery")
    source_manifest_path = context.stage_dir("ingest") / "source_manifest.json"
    outputs = run_discovery_stage(context, source_manifest_path)
    typer.echo(f"run_id={context.run_id} stage=discovery outputs={len(outputs)}")


@app.command()
def traverse(run_id: str = typer.Option(..., help="Existing run id.")) -> None:
    """Fetch auxiliary wiki pages from discovery targets."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "traverse_seed")
    outputs = run_traverse_stage(context)
    typer.echo(f"run_id={context.run_id} stage=traverse outputs={len(outputs)}")


@app.command(name="discovery-enrich")
def discovery_enrich(run_id: str = typer.Option(..., help="Existing run id.")) -> None:
    """Rebuild discovery graphs, decisions, and evidence after traversal."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "discovery_enrich")
    source_manifest_path = context.stage_dir("ingest") / "source_manifest.json"
    outputs = run_discovery_enrich_stage(context, source_manifest_path)
    typer.echo(f"run_id={context.run_id} stage=discovery_enrich outputs={len(outputs)}")


@app.command()
def addon_bundle(run_id: str = typer.Option(..., help="Existing run id.")) -> None:
    """Build addon-ingestible data bundle from drafts."""
    try:
        research = _research_root(run_id)
        if research is not None:
            result = _research_status(research)
            typer.echo(json.dumps({"run_id": run_id, **result}))
            if not result["complete"]:
                raise typer.Exit(code=1)
            return
    except (ValueError, OSError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    context = ensure_run_context(run_id)
    if (context.reports_dir / "outline_report.json").is_file():
        from pipeline.addon.approval import bundle_fingerprint
        from pipeline.addon.package_runtime import runtime_review_fingerprint

        output = context.root_dir / "build" / "outline-preview"
        if not output.is_dir():
            raise typer.BadParameter("The outline preview is unavailable. Replay the sources into a fresh run.")
        typer.echo(
            f"run_id={context.run_id} output={output} sha256={bundle_fingerprint(output)} "
            f"runtime_sha256={runtime_review_fingerprint(output)}"
        )
        return
    record_stage_reexecution(context, "addon_bundle")
    output_root = run_addon_bundle_stage(context)
    typer.echo(f"run_id={context.run_id} stage=addon_bundle output={output_root}")


@app.command()
def coalesce(
    run_id: str = typer.Option(..., help="Existing run id."),
    max_entity_concurrency: int = typer.Option(
        default=4,
        min=2,
        max=6,
        help="Per-stage entity concurrency (default 4, tunable 2-6).",
    ),
) -> None:
    """Run coalesce stage using ingest output (writes fact packs directly, S6)."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "coalesce")
    source_manifest_path = context.stage_dir("ingest") / "source_manifest.json"
    fact_pack_paths = run_coalesce_stage(
        context,
        source_manifest_path,
        max_entity_concurrency=max_entity_concurrency,
    )
    typer.echo(f"run_id={context.run_id} stage=coalesce outputs={len(fact_pack_paths)}")


@app.command()
def draft(
    run_id: str = typer.Option(..., help="Existing run id."),
    max_entity_concurrency: int = typer.Option(
        default=4,
        min=2,
        max=6,
        help="Per-stage entity concurrency (default 4, tunable 2-6).",
    ),
) -> None:
    """Run draft stage from extracted fact packs."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "draft")
    extract_dir = context.data_dir / "extracted"
    fact_pack_paths = sorted(extract_dir.glob("*.json"))
    outputs = run_draft_stage(
        context,
        fact_pack_paths,
        max_entity_concurrency=max_entity_concurrency,
    )
    typer.echo(f"run_id={context.run_id} stage=draft outputs={len(outputs)}")


@app.command(name="debug-linguistics")
def debug_linguistics(
    text: str = typer.Argument(..., help="Text sample to analyze."),
) -> None:
    """Print the NLP wrapper's analysis (sentences, token features, tense profile).

    Reviewer diagnostics for tense/parse disagreements — see pipeline/common/linguistics.py.
    """
    typer.echo(describe(text))


@app.command(name="glossary-terms")
def glossary_terms_stage(
    run_id: str = typer.Option(..., help="Existing run id."),
) -> None:
    """Build run-scoped glossary terms from drafts and discovery artifacts."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "glossary_terms")
    output = run_glossary_terms_stage(context)
    typer.echo(f"run_id={context.run_id} stage=glossary_terms output={output}")


@app.command(name="link")
def link_stage(
    run_id: str = typer.Option(..., help="Existing run id."),
    max_entity_concurrency: int = typer.Option(
        default=4,
        min=2,
        max=6,
        help="Per-stage entity concurrency (default 4, tunable 2-6).",
    ),
) -> None:
    """Run glossary linker first pass."""
    context = ensure_run_context(run_id)
    record_stage_reexecution(context, "glossary_terms")
    record_stage_reexecution(context, "linker")
    run_glossary_terms_stage(context)
    draft_paths = sorted((context.data_dir / "drafts").glob("*/*.json"))
    output = run_linker_stage(
        context,
        draft_paths,
        max_entity_concurrency=max_entity_concurrency,
    )
    typer.echo(f"run_id={context.run_id} stage=linker output={output}")


@app.command()
def validate(
    run_id: str = typer.Option(..., help="Existing run id."),
    fact_check_profile: str = typer.Option(
        default="warn",
        help="Fact-check profile (off|warn|strict).",
    ),
    fact_check_web_search: bool = typer.Option(
        default=False,
        help="Enable Google web search evidence retrieval for fact-check.",
    ),
    fact_check_max_web_results: int = typer.Option(
        default=3,
        min=1,
        max=10,
        help="Max Google Custom Search hits per claim.",
    ),
    fact_check_enable_llm: bool = typer.Option(
        default=True,
        help=(
            "Enable Codex adjudication for unresolved claims. "
            "warn/strict profiles require LLM unless --no-llm-fact-check is set."
        ),
    ),
    no_llm_fact_check: bool = typer.Option(
        default=False,
        help="Disable LLM fact-check adjudication even for warn/strict profiles.",
    ),
    fact_check_llm_model: str = typer.Option(
        default="gpt-6.2-sol",
        help="Codex model used for claim adjudication.",
    ),
    max_entity_concurrency: int = typer.Option(
        default=4,
        min=2,
        max=6,
        help="Per-stage entity concurrency (default 4, tunable 2-6).",
    ),
    release_gate: bool = typer.Option(
        False,
        "--release-gate",
        help="Apply release-gate validation severity (pointer caps and unresolved overrides hard-fail).",
    ),
) -> None:
    """Run validation stage over generated drafts."""
    try:
        research = _research_root(run_id)
        if research is not None:
            result = _research_status(research)
            typer.echo(json.dumps({"run_id": run_id, **result}))
            if not result["complete"] or (release_gate and not result["release_certified"]):
                raise typer.Exit(code=1)
            return
    except (ValueError, OSError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    normalized_profile = _parse_fact_check_profile(fact_check_profile)
    if (
        normalized_profile in {"warn", "strict"}
        and fact_check_enable_llm is False
        and not no_llm_fact_check
    ):
        raise typer.BadParameter(
            "warn/strict requires LLM adjudication by default; "
            "set --no-llm-fact-check for explicit local/dev override"
        )
    context = ensure_run_context(run_id)
    outline_report = context.reports_dir / "outline_report.json"
    if outline_report.is_file():
        from pipeline.addon.approval import verify_bundle_approval

        receipt = context.reports_dir / "bundle_approval.json"
        approved = False
        if receipt.is_file():
            try:
                verify_bundle_approval(context.root_dir / "build" / "outline-preview", receipt)
            except ValueError as exc:
                raise typer.BadParameter(str(exc)) from exc
            approved = True
        typer.echo(f"run_id={run_id} report={outline_report} release_certified={approved}")
        if release_gate and not approved:
            raise typer.Exit(code=1)
        return
    record_stage_reexecution(context, "validate")
    draft_paths = sorted((context.data_dir / "drafts").glob("*/*.json"))
    linker_report_path = context.stage_dir("linker") / "linker_qa_report.json"
    result = run_validate_stage(
        context,
        draft_paths,
        linker_report_path=linker_report_path if linker_report_path.exists() else None,
        fact_check_profile=normalized_profile,
        fact_check_web_search=fact_check_web_search,
        fact_check_max_web_results=fact_check_max_web_results,
        fact_check_enable_llm=fact_check_enable_llm,
        no_llm_fact_check=no_llm_fact_check,
        fact_check_llm_model=fact_check_llm_model,
        max_entity_concurrency=max_entity_concurrency,
        release_gate=release_gate,
    )
    typer.echo(
        f"run_id={context.run_id} stage=validate passed={result['passed']} "
        f"release_certified={result['release_certified']} "
        f"profile={normalized_profile} release_gate={release_gate}"
    )


@app.command(name="run")
def run_all(
    run_id: str | None = typer.Option(default=None, help="Optional run id."),
    fact_check_profile: str = typer.Option(
        default="warn",
        help="Fact-check profile (off|warn|strict).",
    ),
    fact_check_web_search: bool = typer.Option(
        default=False,
        help="Enable Google web search evidence retrieval for fact-check.",
    ),
    fact_check_max_web_results: int = typer.Option(
        default=3,
        min=1,
        max=10,
        help="Max Google Custom Search hits per claim.",
    ),
    fact_check_enable_llm: bool = typer.Option(
        default=True,
        help=(
            "Enable Codex adjudication for unresolved claims. "
            "warn/strict profiles require LLM unless --no-llm-fact-check is set."
        ),
    ),
    no_llm_fact_check: bool = typer.Option(
        default=False,
        help="Disable LLM fact-check adjudication even for warn/strict profiles.",
    ),
    fact_check_llm_model: str = typer.Option(
        default="gpt-6.2-sol",
        help="Codex model used for claim adjudication.",
    ),
    max_entity_concurrency: int = typer.Option(
        default=4,
        min=2,
        max=6,
        help="Per-stage entity concurrency (default 4, tunable 2-6).",
    ),
    retries_per_stage: int = typer.Option(default=1, min=0, help="Retries per stage."),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Print each pipeline stage start/finish to stderr (helps during long LLM calls).",
    ),
    retail_only: bool = typer.Option(
        True,
        help="Enable retail-only filtering policy in discovery/classification stages.",
    ),
    instance_variant_policy: str = typer.Option(
        "option_a",
        help="Instance variant split policy selector (currently supports: option_a).",
    ),
    release_gate: bool = typer.Option(
        False,
        "--release-gate",
        help="Apply release-gate validation severity (pointer caps and unresolved overrides hard-fail).",
    ),
    force_new_suffix: bool = typer.Option(
        False,
        "--force-new-suffix",
        help=(
            "If the run id already has stage artifacts, auto-suffix a fresh run id "
            "(-2, -3, ...) instead of failing. Runs are immutable; there is no overwrite."
        ),
    ),
    outline: bool = typer.Option(False, "--outline", help="Build a source-backed outline preview."),
    research_source: Path | None = typer.Option(None, "--research-source", help="Explicit saved research input directory; skips legacy authoring stages."),
    research_live_sources: bool = typer.Option(False, "--research-live-sources", help="Permit bounded wiki discovery beyond the saved research input."),
    source_limit: int = typer.Option(350, min=1, help="Source request cap for an outline preview."),
    model_limit: int = typer.Option(40, min=1, help="Model request cap for an outline preview."),
) -> None:
    """Run ingest->validate orchestration flow."""
    if research_source is not None and outline:
        raise typer.BadParameter("Choose research-source or outline authoring, not both")
    if outline:
        from pipeline.aag.retirement import LEGACY_AAG_RETIRED

        raise typer.BadParameter(LEGACY_AAG_RETIRED)
    if research_live_sources and research_source is None:
        raise typer.BadParameter("research-live-sources requires research-source")
    if research_source is not None and (source_limit != 350 or model_limit != 40):
        raise typer.BadParameter("Outline request limits do not govern native research; use research-preview for explicit research caps")
    normalized_profile = _parse_fact_check_profile(fact_check_profile)
    if outline and (release_gate or no_llm_fact_check or fact_check_web_search or not fact_check_enable_llm):
        raise typer.BadParameter("Outline previews use exact-source model verification and separate approval")
    if (
        normalized_profile in {"warn", "strict"}
        and fact_check_enable_llm is False
        and not no_llm_fact_check
    ):
        raise typer.BadParameter(
            "warn/strict requires LLM adjudication by default; "
            "set --no-llm-fact-check for explicit local/dev override"
        )
    try:
        from pipeline.research.stage import ResearchConfiguration

        with ExitStack() as limits:
            if outline:
                context = create_run_context(run_id, force_new_suffix=force_new_suffix)
                run_id = context.run_id
                limits.enter_context(capture_requests(context.reports_dir / "request_capture",
                                                      source_limit=source_limit, model_limit=model_limit))
            result = run_pipeline_flow(
                run_id=run_id,
                fact_check_profile=normalized_profile,
                fact_check_web_search=fact_check_web_search,
                fact_check_max_web_results=fact_check_max_web_results,
                fact_check_enable_llm=fact_check_enable_llm,
                no_llm_fact_check=no_llm_fact_check,
                fact_check_llm_model=fact_check_llm_model,
                max_entity_concurrency=max_entity_concurrency,
                retries_per_stage=retries_per_stage,
                verbose=verbose,
                release_gate=release_gate,
                force_new_suffix=force_new_suffix,
                outline_preview=outline,
                research_source=research_source,
                research_config=(ResearchConfiguration(publication_format="guide-v2", max_output_tokens=10000, deadline_seconds=5400,
                                                        live_sources=research_live_sources)
                                 if research_source is not None else None),
            )
    except RunArtifactsExistError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    except (ValueError, OSError, ResearchRuntimeError) as exc:
        if research_source is None:
            raise
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"run_id={result['run_id']} validate_passed={result['validate']['passed']} "
        f"release_certified={result['validate']['release_certified']} "
        f"profile={result['validate'].get('fact_check_profile', normalized_profile)} release_gate={release_gate} retail_only={retail_only} "
        f"instance_variant_policy={instance_variant_policy}"
    )
    if outline:
        from pipeline.addon.approval import bundle_fingerprint
        from pipeline.addon.package_runtime import runtime_review_fingerprint

        preview = Path(result["addon_bundle_path"])
        typer.echo(
            f"preview={preview} sha256={bundle_fingerprint(preview)} "
            f"runtime_sha256={runtime_review_fingerprint(preview)}"
        )
    if research_source is not None and not result["validate"]["passed"]:
        raise typer.Exit(code=1)


@app.command(name="outline-preview")
def outline_preview(
    source_run: str = typer.Option(..., help="Run whose saved sources will be reused."),
    run_id: str | None = typer.Option(None, help="Fresh preview run ID."),
    model_limit: int = typer.Option(14, min=1),
    judge_model: str | None = typer.Option(None, help="Defaults to the configured model."),
) -> None:
    """Retired generation route; saved outline archives remain inspectable."""
    from pipeline.aag.retirement import LEGACY_AAG_RETIRED

    raise typer.BadParameter(LEGACY_AAG_RETIRED)


@app.command(name="outline-approve")
def outline_approve(
    run_id: str = typer.Option(...), reviewer: str = typer.Option(...),
    reviewed_sha256: str = typer.Option(...), editorial_review: Path = typer.Option(...),
) -> None:
    """Record editorial approval for the exact outline preview that was checked."""
    from pipeline.addon.approval import approve_outline_bundle

    run = ensure_run_context(run_id)
    try:
        receipt = approve_outline_bundle(
            run,
            run.root_dir / "build" / "outline-preview",
            reviewer=reviewer,
            reviewed_sha256=reviewed_sha256,
            editorial_review=editorial_review,
        )
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(receipt)


app.command(name="research-preview")(research_preview)
app.command(name="research-section")(research_section)
app.command(name="aag-export-task")(export_aag_task)
app.command(name="aag-correct-guide")(correct_guide_aag)
app.command(name="research-codex-preview")(research_codex_preview)
app.command(name="research-resume")(research_resume)
app.command(name="research-correct")(research_correct)
app.command(name="research-continue-entries")(research_continue_entries)


@app.command(name="research-browse")
def research_browse(
    authoring_receipt: Path = typer.Option(..., help="Guide-v2 catalog receipt selecting the exact local page files."),
    output: Path = typer.Option(..., help="New standalone inspection directory, outside the catalog and runtime bundle."),
) -> None:
    """Export browsable guide text without changing reviewed files or approval."""
    from pipeline.addon.guide_browse import export_catalog_browse

    try:
        result = export_catalog_browse(authoring_receipt, output)
    except (ValueError, OSError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, indent=2))


@app.command(name="research-review")
def research_review(
    source_run: Path | None = typer.Option(None, help="Existing research run; mutually exclusive with --catalog-request."),
    review_dir: Path = typer.Option(..., help="New directory for copied sources, guides and pending human review."),
    artifact_map: Path | None = typer.Option(None, help="Legacy research map only; unavailable for guide-v2 catalogs."),
    catalog_request: Path | None = typer.Option(None, help="Frozen explicit guide-v2 page/root catalog request."),
) -> None:
    """Prepare and verify an offline review package without generation or approval."""
    from hashlib import sha256

    from pipeline.addon.approval import guide_editorial_review_template
    from pipeline.addon.authoring_receipt import (
        AuthoringReceipt,
        prepare_research_review,
        verify_authoring_receipt,
    )

    try:
        if (source_run is None) == (catalog_request is None):
            raise ValueError("Choose exactly one of --source-run or --catalog-request")
        guide_route = catalog_request is not None
        if source_run is not None:
            manifest = read_json(source_run / "run-manifest.json")
            guide_route = manifest.get("frozen", {}).get("configuration", {}).get("publication_format") == "guide-v2"
        if guide_route:
            if artifact_map is not None:
                raise ValueError("--artifact-map belongs only to the legacy review route")
            from pipeline.addon.guide_catalog import (
                GuideCatalogRequestV1,
                guide_catalog_request_from_run,
                prepare_guide_catalog,
            )

            request: Path | GuideCatalogRequestV1
            if catalog_request is not None:
                request = catalog_request
            else:
                assert source_run is not None
                request = guide_catalog_request_from_run(source_run)
            receipt_path = prepare_guide_catalog(request, review_dir)
        else:
            assert source_run is not None
            receipt_path = prepare_research_review(source_run, review_dir, artifact_map=artifact_map)
        receipt = verify_authoring_receipt(receipt_path)
        pending = receipt_path.parent / "editorial-review.pending.json"
        if isinstance(receipt, AuthoringReceipt):
            template = {
            "bundle_sha256": receipt.bundle_sha256, "runtime_sha256": receipt.runtime_sha256,
            "authoring_receipt_sha256": sha256(receipt_path.read_bytes()).hexdigest(),
            "pages": {page: dict.fromkeys(("story_coverage", "grounding", "timeline", "spoiler_safety",
                                            "in_world_voice", "readability"), "pending")
                      for page in receipt.expected_pages},
            "note": "Pending human review. This is not approval.",
            }
        else:
            template = guide_editorial_review_template(receipt_path)
        if pending.exists() and read_json(pending) != template:
            raise ValueError("Existing pending human review has different contents")
        if not pending.exists():
            write_json(pending, template)
    except (ValueError, OSError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps({"receipt": str(receipt_path),
                           "route": receipt.route, "operation": "guide_catalog" if receipt.schema_version == "AuthoringReceipt.v2" else "research_review",
                           "bundle": str(receipt_path.parent / receipt.bundle_path) if receipt.bundle_path is not None else None,
                           "complete": receipt.complete, "issues": receipt.issues, "pending_review": str(pending),
                           "human_approval": False}, indent=2))
    if not receipt.complete:
        raise typer.Exit(code=1)


@app.command(name="research-approve")
def research_approve(
    review_dir: Path = typer.Option(..., help="Prepared offline review package."),
    reviewer: str = typer.Option(..., help="Person who reviewed every expected guide."),
    reviewed_sha256: str = typer.Option(..., help="Exact bundle fingerprint reviewed."),
    editorial_review: Path = typer.Option(..., help="Written human checks bound to the authoring receipt and renderer."),
) -> None:
    """Record explicit human review; pending templates and partial guides cannot release."""
    from pipeline.addon.approval import approve_guide_bundle, approve_research_bundle
    from pipeline.addon.authoring_receipt import AuthoringReceipt, verify_authoring_receipt

    try:
        receipt = verify_authoring_receipt(review_dir / "authoring-receipt.json")
        if receipt.bundle_path is None:
            raise ValueError("An inspection with no runtime bundle cannot be approved")
        approve = approve_research_bundle if isinstance(receipt, AuthoringReceipt) else approve_guide_bundle
        approval = approve(review_dir, review_dir / receipt.bundle_path, reviewer=reviewer,
                                            reviewed_sha256=reviewed_sha256, editorial_review=editorial_review)
    except (ValueError, OSError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(str(approval))


def main() -> None:
    """Script entrypoint used by `lorebook-pipeline`."""
    app()


if __name__ == "__main__":
    main()
