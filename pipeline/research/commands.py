"""Opt-in research previews using normal Codex subscription authentication."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Literal, cast

import typer
from pydantic import ValidationError

from pipeline.ai.config import load_ai_settings
from pipeline.common.run_context import _default_artifacts_runs_dir, build_run_id
from pipeline.research.results import ResearchExecutionResult
from pipeline.research.runtime import ResearchRuntimeError, safe_id
from pipeline.research.service import (
    execute_guide_correction,
    execute_research,
    load_research_resume,
)


def _announce(result: ResearchExecutionResult, identifier: str, output: Path) -> None:
    typer.echo(json.dumps({"run_id": identifier, "backend": "codex_subscription", "output": str(output),
                           "route": result.route, "complete": result.complete, "status": result.status,
                           "operation": result.report.get("operation", result.route),
                           "pages": {page: {key: row.get(key) for key in (
                               "page", "review", "manuscript_available", "saved_candidate_available",
                               "saved_candidate", "selected_output", "partial_artifacts", "output_progress",
                               "complete", "status", "review_pending", "failing_stage", "error_code")}
                               for page, row in result.pages.items()},
                           "report": str(result.report_path),
                           "accounting": "calls and reported tokens; actual credits unavailable"}, indent=2))
    if not result.complete:
        raise typer.Exit(code=1)


def research_preview(
    source_run: str = typer.Option(..., help="Saved source run ID or directory with legacy snapshots or capture-input.json."),
    budget_id: str | None = typer.Option(None, help="Shared Codex campaign; defaults to LOREBOOK_CODEX_CAMPAIGN_ID."),
    run_id: str | None = typer.Option(None, help="Fresh research-codex- ID, or exact ID to resume."),
    model: str | None = typer.Option(None, help="Explicit Codex subscription model; no API fallback."),
    reasoning_effort: str | None = typer.Option(None),
    codex_executable: Path | None = typer.Option(None, help="Qualified native Codex executable."),
    request_timeout_seconds: int | None = typer.Option(None, min=1, help="Per-call timeout, clamped to the original run deadline."),
    campaign_max_calls: int = typer.Option(1200, min=1),
    campaign_max_tokens: int = typer.Option(40000000, min=1),
    run_max_calls: int = typer.Option(100, min=1),
    run_max_tokens: int = typer.Option(3000000, min=1),
    max_output_tokens: int = typer.Option(10000, min=1, help="Requested/checked guard; native enforcement is recorded."),
    max_input_tokens: int = typer.Option(48000, min=1, help="Full request ceiling, frozen for exact resume."),
    publication_format: str = typer.Option("guide-v2", help="Publication route: guide-v2. Legacy-v1 is archive-only."),
    coordinate_provider: str = typer.Option("none", help="Explicit metadata source: none or live-wowhead (live guide-v2 only)."),
    deadline_seconds: int = typer.Option(5400, min=1),
    research_turns: int = typer.Option(24, min=2, help="Shared lifetime research decisions per page, including corrections."),
    boundary_turns: int = typer.Option(8, min=1, help="Shared lifetime independent timeline/spoiler-check decisions per page."),
    writer_turns: int = typer.Option(4, min=1),
    review_turns: int = typer.Option(8, min=1),
    initial_research_turns: int = typer.Option(10, min=1),
    targeted_research_turns: int = typer.Option(6, min=1, help="Maximum decisions in one targeted source investigation; shares the lifetime research allowance."),
    boundary_check_turns: int = typer.Option(4, min=1),
    review_check_turns: int = typer.Option(4, min=1),
    orientation_chars: int = typer.Option(12000, min=1, max=16000),
    read_chars: int = typer.Option(6000, min=1, max=16000),
    research_input_target: int = typer.Option(36000, min=1),
    editorial_input_target: int = typer.Option(40000, min=1),
    max_revisits: int = typer.Option(2, min=0, max=2),
    guide_revision_limit: int = typer.Option(1, min=0, max=3),
    author_variant: str = typer.Option("combined", help="combined: reconcile and write in one author response (default); separate: explicit comparison/backout; integrated: legacy history-reuse diagnostic."),
    resume: bool = typer.Option(False),
    compare_direct: bool = typer.Option(False),
    live_sources: bool = typer.Option(False, help="Permit bounded standard wiki acquisition beyond saved sources."),
    acquisition_mode: str = typer.Option("revision_wikitext", help="Frozen source format: revision_wikitext or rendered_html; no fallback."),
    source_max_actions: int = typer.Option(200, min=1),
    source_max_attempts: int = typer.Option(50, min=1),
    aag_trial_selection_file: Path | None = typer.Option(None,
        help="Explicit frozen AAG editorial trial selector JSON; ordinary guides keep their existing policy."),
    aag_image_selection_file: Path | None = typer.Option(None,
        help="Explicit image AAG selector JSON; collect representative Retail images and use the shared image writer."),
    aag_gazetteer_selection_file: Path | None = typer.Option(None,
        help="Qualified Retail subjects and links for Writer C and Editor C without images."),
    campaign_ledger: Path | None = typer.Option(None,
        help="The existing shared campaign file for a Gazetteer full guide."),
    from_gazetteer_section: Path | None = typer.Option(None,
        help="Reuse complete groups from this standalone Gazetteer output directory."),
) -> None:
    """Preview using Codex subscription/credits, with source and editorial checks."""
    from pipeline.research.stage import ResearchConfiguration

    try:
        if publication_format == "legacy-v1":
            from pipeline.aag.retirement import reject_legacy_aag_generation

            reject_legacy_aag_generation()
        identifier = safe_id(run_id or f"research-codex-{build_run_id()}")
        if not identifier.startswith("research-codex-"):
            raise ValueError("Codex run IDs must begin research-codex- to distinguish historical API records")
        root = _default_artifacts_runs_dir()
        candidate = Path(source_run)
        if not candidate.is_dir():
            candidate = root / safe_id(source_run)
        if not candidate.is_dir():
            raise ValueError("The selected saved source run does not exist")
        output = root / identifier
        if output.resolve() == candidate.resolve():
            raise ValueError("Choose an output different from the source run")
        if resume and run_id is None:
            raise ValueError("Provide the original Codex run ID to resume")
        settings = load_ai_settings()
        settings = replace(settings, codex_executable=codex_executable or settings.codex_executable,
                           request_timeout_seconds=request_timeout_seconds if request_timeout_seconds is not None else settings.request_timeout_seconds)
        if not resume and not settings.provider_ready:
            raise ValueError("Codex is disabled or normal ChatGPT sign-in/qualified native executable is unavailable")
        campaign = safe_id(budget_id or (os.getenv("LOREBOOK_CODEX_CAMPAIGN_ID") or "lorebook"))
        config = ResearchConfiguration(codex_run_max_calls=run_max_calls, codex_run_max_tokens=run_max_tokens,
                                       max_output_tokens=max_output_tokens, max_input_tokens=max_input_tokens,
                                       publication_format=cast(Literal["legacy-v1", "guide-v2"], publication_format),
                                       coordinate_provider=cast(Literal["none", "live-wowhead"], coordinate_provider),
                                       deadline_seconds=deadline_seconds,
                                       research_turns=research_turns, boundary_turns=boundary_turns,
                                       writer_turns=writer_turns, review_turns=review_turns,
                                       initial_research_turns=initial_research_turns,
                                       targeted_research_turns=targeted_research_turns,
                                       boundary_check_turns=boundary_check_turns, review_check_turns=review_check_turns,
                                       orientation_chars=orientation_chars, read_chars=read_chars,
                                       research_input_target=research_input_target,
                                       editorial_input_target=editorial_input_target, max_revisits=max_revisits,
                                       guide_revision_limit=guide_revision_limit,
                                       author_variant=cast(Literal["combined", "separate", "integrated"], author_variant),
                                       compare_direct=compare_direct, live_sources=live_sources,
                                       acquisition_mode=cast(Literal["revision_wikitext", "rendered_html"], acquisition_mode),
                                       source_max_actions=source_max_actions, source_max_attempts=source_max_attempts)
        extra: dict[str, Any] = {}
        if isinstance(campaign_ledger, Path) and not isinstance(aag_gazetteer_selection_file, Path):
            raise ValueError("--campaign-ledger requires --aag-gazetteer-selection-file")
        if isinstance(from_gazetteer_section, Path) and not isinstance(aag_gazetteer_selection_file, Path):
            raise ValueError("--from-gazetteer-section requires --aag-gazetteer-selection-file")
        if isinstance(aag_gazetteer_selection_file, Path):
            if isinstance(aag_trial_selection_file, Path) or isinstance(aag_image_selection_file, Path):
                raise ValueError("Choose only one AAG selection")
            from pipeline.research.stage import AagGazetteerResearchConfiguration

            config = AagGazetteerResearchConfiguration(**asdict(config),
                aag_gazetteer_selection=json.loads(aag_gazetteer_selection_file.read_bytes()))
            if not isinstance(campaign_ledger, Path):
                raise ValueError("Choose an existing --campaign-ledger for Gazetteer execution")
            extra["campaign_ledger"] = campaign_ledger.resolve(strict=True)
            state = json.loads(extra["campaign_ledger"].read_bytes())
            campaign = safe_id(budget_id or state["campaign_id"])
            if campaign != state["campaign_id"]:
                raise ValueError("Gazetteer campaign file does not match --budget-id")
            campaign_max_calls, campaign_max_tokens = state["max_calls"], state["max_tokens"]
            if isinstance(from_gazetteer_section, Path):
                from pipeline.aag.gazetteer_guide import section_reference
                from pipeline.research.stage import ImportedGazetteerResearchConfiguration

                reference = section_reference(from_gazetteer_section)
                config = ImportedGazetteerResearchConfiguration(**asdict(config), aag_gazetteer_section=reference)
        elif isinstance(aag_image_selection_file, Path):
            if aag_trial_selection_file is not None:
                raise ValueError("Select image AAG or an editorial trial, not both")
            from pipeline.research.stage import AagImageResearchConfiguration

            config = AagImageResearchConfiguration(**asdict(config),
                aag_image_selection=json.loads(aag_image_selection_file.read_bytes()))
        elif aag_trial_selection_file is not None:
            from pipeline.research.stage import AagTrialResearchConfiguration

            config = AagTrialResearchConfiguration(**asdict(config),
                aag_trial_selection=json.loads(aag_trial_selection_file.read_bytes()))
        report = execute_research(
            candidate, output, run_id=identifier, settings=settings, campaign_id=campaign,
            campaign_root=root.parent / "codex" / "campaigns", config=config,
            campaign_max_calls=campaign_max_calls, campaign_max_tokens=campaign_max_tokens,
            model=model, reasoning_effort=reasoning_effort, resume=resume, **extra,
        )
    except (ValueError, OSError, KeyError, TypeError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _announce(report, identifier, output)


# Compatibility command name, with exactly the same sole backend.
research_codex_preview = research_preview


def research_resume(run_id: str = typer.Argument(..., help="Exact saved research-codex- run ID.")) -> None:
    """Continue an unchanged run using its recorded model, source and budget settings."""
    try:
        identifier = safe_id(run_id)
        root = _default_artifacts_runs_dir()
        campaign_root = root.parent / "codex" / "campaigns"
        saved = load_research_resume(root / identifier, campaign_root)
        settings = replace(load_ai_settings(), model=saved.model, reasoning_effort=saved.reasoning_effort,
                           codex_executable=saved.executable, request_timeout_seconds=saved.timeout_seconds)
        result = execute_research(
            saved.source_run, root / identifier, run_id=identifier, settings=settings,
            campaign_id=saved.campaign_id, campaign_root=campaign_root, config=saved.config,
            campaign_max_calls=saved.campaign_max_calls, campaign_max_tokens=saved.campaign_max_tokens,
            model=saved.model, reasoning_effort=saved.reasoning_effort, resume=True,
        )
    except (ValueError, OSError, KeyError, TypeError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(f"Cannot load saved resume settings: {exc}") from exc
    _announce(result, identifier, root / identifier)


def research_continue_entries(
    request: Path = typer.Option(..., help="Exact reviewed instance entry-prefix continuation request."),
    parent_root: Path = typer.Option(..., help="Terminal ordinary parent with accepted entry-sources and no accepted roster."),
    seed_root: Path = typer.Option(..., help="Separate immutable prefix import seed; never the parent directory."),
    campaign_root: Path = typer.Option(..., help="Existing Codex campaign directory; retains the original shared allocation."),
    predecessor_root: Path | None = typer.Option(None, help="Exact terminal prefix child required by a reviewed v2 retry."),
) -> None:
    """Continue one verified instance prefix at a new native roster, with full reviews."""
    from pipeline.research.guide_entry_prefix_service import (
        EntryPrefixContinuationRequest,
        EntryPrefixRetryRequest,
        execute_entry_prefix_continuation,
    )

    try:
        raw = json.loads(request.read_bytes())
        selected = (EntryPrefixRetryRequest if raw.get("schema_version") == "guide_entry_prefix_request.v2"
            else EntryPrefixContinuationRequest).model_validate(raw)
        result = execute_entry_prefix_continuation(request, parent_root, seed_root,
            settings=load_ai_settings(), campaign_root=campaign_root, predecessor_root=predecessor_root)
    except ValidationError as exc:
        raise typer.BadParameter("Invalid entry-prefix request JSON; inspect the local request") from exc
    except (ValueError, OSError, KeyError, TypeError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _announce(result, selected.execution.child_run_id, Path(selected.execution.output_path))


def _named_lineage_roots(path: Path | None) -> dict[str, Path] | None:
    if path is None:
        return None

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Named lineage roots contain a duplicate ID")
            value[key] = item
        return value

    value = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or not key.strip() or not isinstance(item, str) or not Path(item).is_absolute()
        for key, item in value.items()
    ):
        raise ValueError("Lineage roots JSON must map explicit names to absolute directory paths")
    return {key: Path(item) for key, item in value.items()}


def research_correct(
    request: Path = typer.Option(..., help="Exact GuideCorrectionRequest JSON; reuse it for the same child resume."),
    parent_root: Path = typer.Option(..., help="Explicit retained parent archive directory."),
    seed_root: Path = typer.Option(..., help="Explicit immutable imported-source seed directory."),
    campaign_root: Path = typer.Option(..., help="Existing campaign directory; no new allocation is inferred."),
    lineage_roots: Path | None = typer.Option(None, help="JSON file mapping selected lineage root names to absolute paths."),
    implementation_retest: Path | None = typer.Option(None, help="Explicit independently reviewed implementation-retest authority; never an automatic retry."),
    development_cycle: Path | None = typer.Option(None, help="Explicit one-use authority for the user-authorized handoff repair cycle; never an automatic retry."),
    authorized_continuation: Path | None = typer.Option(None, help="Exact independently reviewed one-use continuation authority; never an automatic retry."),
    owner_input_bundle: Path | None = typer.Option(None, help="Explicit verified owner-input export for a historical parent; grants no execution authority."),
) -> None:
    """Run or exactly resume one explicit linked guide correction."""
    from pipeline.research.guide_correction_contracts import parse_correction_request_json

    try:
        selected = parse_correction_request_json(request.read_bytes())
        roots = _named_lineage_roots(lineage_roots)
        options: dict[str, Any] = {}
        if implementation_retest is not None:
            options["implementation_retest"] = implementation_retest
        if development_cycle is not None:
            options["development_cycle"] = development_cycle
        if authorized_continuation is not None:
            options["authorized_continuation"] = authorized_continuation
        if owner_input_bundle is not None:
            options["owner_input_bundle"] = owner_input_bundle
        result = execute_guide_correction(request, parent_root, seed_root, settings=load_ai_settings(),
                                          campaign_root=campaign_root, lineage_roots=roots, **options)
    except ValidationError as exc:
        raise typer.BadParameter("Invalid correction request JSON; inspect the local request file") from exc
    except (ValueError, OSError, KeyError, TypeError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    _announce(result, selected.execution.child_run_id, Path(selected.execution.output_path))
