"""Image-mode options for the same research-section command/service."""
from __future__ import annotations

import json
from pathlib import Path

import typer

from pipeline.aag.contracts import (
    AagImageExecutionConfig,
    AagImageSelection,
    AagSafetyContext,
    AagTask,
)
from pipeline.aag.image_contracts import FrozenImagePack
from pipeline.aag.prompts import IMAGE_PURPOSE_POLICY
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, safe_id


def research_image_section(*, section: str, subject_file: Path | None, safety_context_file: Path | None,
        from_aag_run: Path | None, output: Path | None, run_id: str | None, budget_id: str | None,
        model: str | None, reasoning_effort: str | None, execution_settings_from: Path | None,
        image_pack_file: Path | None, image_selection_file: Path | None,
        inspect_only: bool, defer_corrections: bool) -> None:
    from pipeline.aag.commands import _existing_ledger
    from pipeline.aag.execution import (
        build_image_aag_clients,
        image_settings_from_profiles,
        inspect_client_settings,
        load_execution_settings,
    )
    from pipeline.aag.image_generation import image_author_request
    from pipeline.aag.service import generate_aag
    from pipeline.ai.config import load_ai_settings
    from pipeline.common.run_context import build_run_id
    try:
        if section != "at-a-glance" or (subject_file is None) == (from_aag_run is None):
            raise ValueError("Choose an AAG subject file or exact image-mode continuation")
        checkpoint = None
        pack = FrozenImagePack.model_validate_json(image_pack_file.read_bytes()) if image_pack_file else None
        selection = AagImageSelection.model_validate_json(image_selection_file.read_bytes()) if image_selection_file else AagImageSelection()
        config = AagImageExecutionConfig()
        settings = load_ai_settings()
        if from_aag_run is not None:
            if any(value is not None for value in (safety_context_file, execution_settings_from, image_pack_file, image_selection_file)):
                raise ValueError("Image continuation preserves its evidence, safety and settings")
            directory = from_aag_run if from_aag_run.is_dir() else from_aag_run.parent
            checkpoint = json.loads((directory / "aag-execution.json").read_bytes())
            identity = checkpoint["identity"]
            if identity["schema_version"] != "aag_image_execution_state.v1":
                raise ValueError("Choose an image AAG continuation")
            selection = AagImageSelection.model_validate(identity["image_selection"])
            task = AagTask.model_validate(identity["task"])
            safety = AagSafetyContext.model_validate(identity["safety_context"])
            config = AagImageExecutionConfig.model_validate(identity["config"])
            pack = FrozenImagePack.model_validate_json((directory / "image-pack.json").read_bytes())
            identifier = identity["run_id"]
            campaign = identity["campaign_id"]
            if (run_id is not None and run_id != identifier) or (budget_id is not None and budget_id != campaign) or (output is not None and output.resolve() != directory.resolve()):
                raise ValueError("Exact image continuation preserves campaign, run and directory")
            options = image_settings_from_profiles(identity["client_profiles"])
        else:
            task = AagTask.model_validate_json(subject_file.read_bytes()).model_copy(update={"purpose_policy": IMAGE_PURPOSE_POLICY})
            safety = AagSafetyContext.model_validate_json(safety_context_file.read_bytes()) if safety_context_file else AagSafetyContext.minimal_for(task)
            identifier = safe_id(run_id or f"research-codex-aag-image-{build_run_id()}")
            directory = output or Path("artifacts/runs") / identifier
            campaign = budget_id
            options = {"executable": settings.codex_executable, "model": model or settings.model,
                       "reasoning_effort": reasoning_effort or settings.reasoning_effort,
                       "max_input_tokens": 60_000, "max_output_tokens": 10_000,
                       "session_timeout_seconds": config.session_timeout_seconds}
            if execution_settings_from is not None:
                copied = load_execution_settings(execution_settings_from)
                if copied.pop("image_selection", None) != selection or "trial_selection" in copied:
                    raise ValueError("Image mode settings copy requires the same explicit image profile")
                options = copied
            if (directory / "aag-execution.json").exists() and not inspect_only:
                raise ValueError("Existing image AAG: use exact --from-aag-run continuation")
        if model is not None and model != options["model"] or reasoning_effort is not None and reasoning_effort != options["reasoning_effort"]:
            raise ValueError("Model changes require fresh explicitly selected image work")
        safety.check_task(task)
        if inspect_only:
            from pipeline.aag.image_contracts import ImageCollectionLimits
            payload = {"mode": "image_aag_inspection", "task": task.model_dump(mode="json"),
                       "image_selection": selection.model_dump(mode="json"),
                       "execution_settings": inspect_client_settings({**options, "image_selection": selection}),
                       "author_request": image_author_request(task, pack) if pack else None,
                       "collection": "accepted pack supplied" if pack else "identity-only source collection before authoring",
                       "collection_limits": ImageCollectionLimits().model_dump(mode="json") if pack is None else None,
                       "caption_limits": config.model_dump(mode="json"), "model_dispatched": False}
            typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        if not settings.enabled or not campaign:
            raise ValueError("Image AAG requires enabled Codex subscription and an existing --budget-id")
        ledger = _existing_ledger(campaign)
        if checkpoint is None:
            # Distinct image run includes collection; old v1's 13-call task is unchanged.
            ledger.attach_run(identifier, max_calls=config.max_executions + (8 if pack is None else 0),
                              max_tokens=min(12_000_000, ledger.summary()["max_tokens"]))
        checker, reader, writer = build_image_aag_clients(ledger, **options)
        if pack is None:
            from pipeline.aag.image_workflow import collect_image_pack
            from pipeline.ai.codex_web_client import (
                TRIAL_PROFILE,
                TRIAL_WEB_EXECUTION_PROFILE,
                CodexWebClient,
            )
            discovery = CodexWebClient(ledger, **{key: value for key, value in options.items() if key != "session_timeout_seconds"},
                timeout_seconds=config.session_timeout_seconds, allow_web=True,
                execution_profile=TRIAL_WEB_EXECUTION_PROFILE, trial_profile=TRIAL_PROFILE)
            pack = collect_image_pack(task, safety, discovery_client=discovery, image_client=writer, selection_client=reader,
                ledger=ledger, run_id=identifier, run_dir=directory / "collection")
        result = generate_aag(task, safety, web_client=checker, reader_client=reader, image_writer_client=writer,
            image_selection=selection, image_pack=pack, ledger=ledger, run_id=identifier, run_dir=directory,
            task_execution_id=checkpoint["identity"]["task_execution_id"] if checkpoint else None,
            config=config, defer_corrections=defer_corrections)
        report = {"mode": "image_aag", "run_id": identifier, "page_id": task.subject.id,
                  "state": result.state, "text": result.text, "image_pack_sha256": pack.pack_sha256,
                  "result_json": str((directory / "aag-result.json").resolve()), "complete": result.ready,
                  "whole_guide_approval": False, "failure": result.failure}
        atomic_json(directory / "section-report.json", report)
        atomic_json(directory / "aag-public.json", {"schema_version": "aag_public_section_preview.v1",
            "page_id": task.subject.id, "name": task.subject.name,
            "at_a_glance": {"text": result.text, "segments": []} if result.text else None,
            "section_state": result.state, "result_sha256": result.result_sha256,
            "whole_guide_approval": False, "human_approval": False})
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
        if not result.ready:
            raise typer.Exit(code=1)
    except (OSError, ValueError, KeyError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
