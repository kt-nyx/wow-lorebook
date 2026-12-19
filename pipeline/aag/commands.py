"""Fresh AAG-only entry point; the full guide calls the same shared service."""

from __future__ import annotations

import json
import os
import time
from hashlib import sha256
from pathlib import Path

import typer

from pipeline.aag.author import author_request
from pipeline.aag.contracts import AagExecutionConfig, AagSafetyContext, AagTask, AagTrialSelection
from pipeline.aag.retirement import LEGACY_AAG_RETIRED
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, digest, run_lock, safe_id

_GAZETTEER_RUN = "aag_gazetteer_section.v1"


def _read_task(path: Path) -> AagTask:
    return AagTask.model_validate_json(path.read_bytes())


def _existing_ledger(campaign: str) -> CodexCampaignLedger:
    from pipeline.common.run_context import _default_artifacts_runs_dir
    from pipeline.research.codex_runtime import CodexCampaignLedger

    path = _default_artifacts_runs_dir().parent / "codex" / "campaigns" / f"{safe_id(campaign)}.json"
    if not path.is_file():
        raise ValueError("Choose an existing --budget-id; fresh AAG does not create or reset campaigns")
    saved = json.loads(path.read_bytes())
    return CodexCampaignLedger(path, campaign, max_calls=saved["max_calls"],
        max_tokens=saved["max_tokens"], require_existing=True)


def _legacy_task(seed_path: Path) -> tuple[AagTask, AagSafetyContext]:
    from pipeline.aag.guide_adapter import build_aag_task
    from pipeline.research.guide_aag_inputs import load_aag_seed

    seed = load_aag_seed(seed_path)
    return build_aag_task(seed.basis)


def export_aag_task(
    from_seed: Path = typer.Option(..., help="Historical source seed; only identity and private safety are exported."),
    output: Path = typer.Option(..., help="New task JSON; safety context is written alongside it."),
) -> None:
    """Export minimal new inputs offline, without old notes or native setup."""
    try:
        task, safety = _legacy_task(from_seed)
        safety_path = output.with_name(output.stem + "-safety-context.json")
        for path, value in ((output, task.model_dump(mode="json")),
                            (safety_path, safety.model_dump(mode="json"))):
            if path.exists() and json.loads(path.read_bytes()) != value:
                raise ValueError(f"Refusing to overwrite different exported input: {path}")
        atomic_json(output, task.model_dump(mode="json"))
        atomic_json(safety_path, safety.model_dump(mode="json"))
        typer.echo(json.dumps({"task": str(output.resolve()), "safety_context": str(safety_path.resolve()),
            "origin": "legacy_identity_only_export", "old_research_imported": False,
            "model_dispatched": False}, indent=2))
    except (OSError, ValueError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc


def _gazetteer_section(*, selection_file: Path | None, safety_file: Path | None, from_run: Path | None,
        output: Path | None, run_id: str | None, campaign: str | None, ledger_path: Path | None,
        inspect_only: bool, defer_corrections: bool) -> None:
    """Keep the complete selection and private openings frozen across a standalone run."""
    from pipeline.aag import editor, gazetteer, gazetteer_guide
    from pipeline.aag.prompts import policy_sha256
    from pipeline.common.run_context import _default_artifacts_runs_dir, build_run_id

    saved = None
    if from_run is not None:
        directory = (from_run if from_run.is_dir() else from_run.parent).resolve()
        record = json.loads((directory / "aag-execution.json").read_bytes())
        saved = record["identity"]
        if digest(saved) != record["identity_sha256"] or saved["directory"] != str(directory):
            raise ValueError("Gazetteer execution identity or directory changed")
        if (safety_file is not None or run_id not in (None, saved["run_id"])
                or campaign not in (None, saved["campaign_id"])
                or output is not None and output.resolve() != directory
                or ledger_path is not None and str(ledger_path.resolve()) != saved["ledger_path"]):
            raise ValueError("An exact continuation keeps its original context, campaign, run ID and directory")
        identifier, campaign = saved["run_id"], saved["campaign_id"]
        ledger_path = Path(saved["ledger_path"])
        selection = gazetteer_guide.validate_selection(saved["selection"])
        if selection_file and gazetteer_guide.validate_selection(json.loads(selection_file.read_bytes())) != selection:
            raise ValueError("An exact continuation keeps its original Gazetteer selection")
        contexts = saved["contexts"]
    else:
        assert selection_file is not None
        selection = gazetteer_guide.validate_selection(json.loads(selection_file.read_bytes()))
        contexts = json.loads(safety_file.read_bytes()) if safety_file else None
        identifier = safe_id(run_id or f"research-codex-aag-gazetteer-{build_run_id()}")
        directory = (output or _default_artifacts_runs_dir() / identifier).resolve()

    tasks = {m["id"]: gazetteer_guide.build_task(m, selection["evidence"][m["id"]]) for m in selection["members"]}
    if contexts is None and safety_file is None and saved is None:
        contexts = {key: AagSafetyContext.minimal_for(task).model_dump(mode="json") for key, task in tasks.items()}
    if not isinstance(contexts, dict) or set(contexts) != set(tasks):
        raise ValueError("Map each selected page ID to its private safety context")
    safety = {key: AagSafetyContext.model_validate(value) for key, value in contexts.items()}
    for key, task in tasks.items():
        safety[key].check_task(task)
    groups = gazetteer.groups_for(selection["members"])
    previews = [editor.preview_group(group) for group in groups]
    diagnostic = [key for key, ctx in safety.items() if not gazetteer._eligible(ctx)]
    policy = policy_sha256(gazetteer_guide.POLICY)
    implementation = gazetteer.implementation_sha256()
    if saved and (saved["policy_sha256"] != policy or saved["implementation_sha256"] != implementation):
        raise ValueError("Gazetteer policy or implementation changed during continuation")
    if inspect_only:
        typer.echo(json.dumps({"mode": "gazetteer_inspection", "groups": previews, "policy_sha256": policy,
            "diagnostic_only": diagnostic, "model_dispatched": False, "whole_guide_approval": False},
            ensure_ascii=False, indent=2))
        return

    from pipeline.aag.gazetteer_clients import build_clients
    from pipeline.aag.service import _save_exact, result_snapshot_path
    from pipeline.ai.config import load_ai_settings

    if not ledger_path:
        raise ValueError("Choose an existing --campaign-ledger for live Gazetteer execution")
    path = ledger_path.resolve(strict=True)
    if not load_ai_settings().enabled:
        raise ValueError("Codex inference is disabled")
    with run_lock(path.with_name(path.name + ".aag-comparison-owner")), run_lock(directory):
        if saved is None and any(item.name != ".research.lock" for item in directory.iterdir()):
            raise ValueError("Choose an empty output directory or use --from-aag-run")
        if saved is not None and json.loads((directory / "aag-execution.json").read_bytes()) != record:
            raise ValueError("Gazetteer execution changed before continuation")
        state = json.loads(path.read_bytes())
        ledger = CodexCampaignLedger(path, campaign or state["campaign_id"], max_calls=state["max_calls"],
            max_tokens=state["max_tokens"], require_existing=True)
        if (state["blocked"] or any(op["status"] in {"reserved", "dispatched", "outcome_unknown"}
                and op["run"] != identifier for op in state["operations"].values())
                or any(r["status"] == "active" and key != identifier for key, r in state["runs"].items())):
            raise ResearchRuntimeError("Gazetteer campaign is blocked or has another unresolved execution")
        existing = state["runs"].get(identifier)
        if saved is None and existing is not None:
            raise ValueError("Existing campaign run ID. Use --from-aag-run for an exact continuation")
        if saved and (not existing or existing["status"] != "active" or any(
                existing[k] != v for k, v in saved["limits"].items())):
            raise ValueError("Gazetteer continuation requires its original active run and limits")
        config = AagExecutionConfig()
        limits = saved["limits"] if saved else {
            "max_calls": min(state["max_calls"], config.max_executions * len(tasks) + len(groups)),
            "max_tokens": min(state["max_tokens"], config.max_reported_or_reserved_tokens * len(tasks)
                              + editor.RESERVATION * len(groups))}
        deadline = saved["deadline"] if saved else time.time() + config.deadline_seconds * len(tasks)
        if time.time() >= deadline:
            raise ResearchRuntimeError("Gazetteer run deadline expired")
        clients = build_clients(ledger)
        identity = {"schema_version": _GAZETTEER_RUN, "directory": str(directory), "selection": selection,
            "contexts": contexts, "run_id": identifier, "campaign_id": ledger.campaign_id,
            "ledger_path": str(path), "deadline": deadline, "limits": limits, "policy_sha256": policy,
            "implementation_sha256": implementation,
            "client_profiles": {name: client.execution_record() for name, client in clients.items()}}
        if saved is not None:
            if saved != identity:
                raise ValueError("Gazetteer continuation settings changed")
        else:
            ledger.attach_run(identifier, **limits)
            atomic_json(directory / "aag-execution.json", {"identity": identity, "identity_sha256": digest(identity)})
        gazetteer.protect_groups(ledger, identifier, groups)
        rows = []
        for members in groups:
            root = directory / "editorial" / "aag-gazetteer" / digest(members)
            gazetteer_guide.ensure_open(root)
            group = editor.prepare_group(members, client=clients["creative"], run_dir=root, run_id=identifier,
                deadline=deadline)
            for member in members:
                key = member["id"]
                result = gazetteer.check_member(tasks[key], safety[key], group=group, clients=clients,
                    ledger=ledger, run_id=identifier, run_dir=root, deadline=deadline,
                    defer_corrections=defer_corrections)
                rows.append({"page_id": key, "draft": group["drafts"][key]["description"],
                    "edit": group["edits"][key]["description"], "text": result.text, "state": result.state,
                    "ready": result.ready, "failure": result.failure, "result_sha256": result.result_sha256,
                    "group_json": str(root / "group.json"), "result_json": str(result_snapshot_path(result, root))})
        complete = all(row["ready"] for row in rows)
        report = {"schema_version": "aag_gazetteer_section_report.v1", "run_id": identifier,
            "campaign_id": ledger.campaign_id, "rows": rows, "complete": complete, "diagnostic_only": diagnostic,
            "defer_corrections": defer_corrections, "whole_guide_approval": False, "human_approval": False}
        _save_exact(directory / "snapshots" / f"section-report-{digest(report)}.json", report)
        atomic_json(directory / "section-report.json", report)
        if complete:
            ledger.close_run(identifier, "complete")
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
    if not complete:
        raise typer.Exit(code=1)


def research_section(
    section: str = typer.Option(..., help="Only at-a-glance is supported."),
    subject_file: Path | None = typer.Option(None, help="Minimal fresh AAG task JSON."),
    safety_context_file: Path | None = typer.Option(None, help="Private safety context. For Gazetteer, map each page ID to its context."),
    from_aag_run: Path | None = typer.Option(None, help="Resume this new-family task directory without resetting its limits."),
    output: Path | None = typer.Option(None, help="New output directory; exact continuation keeps the original directory."),
    run_id: str | None = typer.Option(None),
    budget_id: str | None = typer.Option(None, help="An existing shared Codex campaign; never implicitly created."),
    model: str | None = typer.Option(None),
    reasoning_effort: str | None = typer.Option(None),
    execution_settings_from: Path | None = typer.Option(None,
        help="Copy only host client settings from an existing aag-execution.json; never its research or counters."),
    trial_selection_file: Path | None = typer.Option(None,
        help="Explicit frozen AAG editorial trial selector JSON; must match the task and copied settings."),
    inspect_only: bool = typer.Option(False, help="Show exact author input without native setup, model calls or ledger writes."),
    from_seed: Path | None = typer.Option(None, help="Retired generation input; use aag-export-task for an identity-only conversion."),
    from_brief: Path | None = typer.Option(None, help="Retired checked-note input; never forwarded to the fresh author."),
    image_pack_file: Path | None = typer.Option(None, help="Accepted image pack; explicit image-only AAG mode."),
    image_selection_file: Path | None = typer.Option(None, help="Explicit image selector; collect from identity if no accepted pack is supplied."),
    defer_corrections: bool = typer.Option(False, help="Save initial image or Gazetteer checks before bounded corrections."),
    gazetteer_selection_file: Path | None = typer.Option(None,
        help="Frozen qualified subjects for Writer C and Editor C. Replaces --subject-file."),
    campaign_ledger: Path | None = typer.Option(None, help="Existing authoritative Codex campaign ledger for Gazetteer."),
) -> None:
    """Research and write a place portrait using the normal fresh AAG service."""
    try:
        image_requested = isinstance(image_pack_file, Path) or isinstance(image_selection_file, Path)
        recorded = None
        if isinstance(from_aag_run, Path):
            folder = from_aag_run if from_aag_run.is_dir() else from_aag_run.parent
            recorded = json.loads((folder / "aag-execution.json").read_bytes())["identity"].get("schema_version")
            image_requested = image_requested or recorded == "aag_image_execution_state.v1"
        if isinstance(gazetteer_selection_file, Path) or recorded == _GAZETTEER_RUN:
            if section != "at-a-glance":
                raise ValueError("Only --section at-a-glance is supported")
            if image_requested or any(value is not None for value in (subject_file, trial_selection_file, from_seed,
                    from_brief, execution_settings_from)) or (from_aag_run is not None and recorded != _GAZETTEER_RUN):
                raise ValueError("Gazetteer selection cannot be mixed with other AAG inputs or settings")
            if model not in (None, "gpt-6.2-sol") or reasoning_effort not in (None, "high"):
                raise ValueError("Gazetteer uses gpt-6.2-sol with high reasoning")
            return _gazetteer_section(selection_file=gazetteer_selection_file, safety_file=safety_context_file,
                from_run=from_aag_run, output=output, run_id=run_id, campaign=budget_id, ledger_path=campaign_ledger,
                inspect_only=inspect_only, defer_corrections=defer_corrections)
        if isinstance(campaign_ledger, Path):
            raise ValueError("--campaign-ledger requires a Gazetteer selection or continuation")
        if image_requested:
            if trial_selection_file is not None or from_seed is not None or from_brief is not None:
                raise ValueError("Image selection is separate from editorial trials and retired inputs")
            from pipeline.aag.image_commands import research_image_section
            return research_image_section(section=section, subject_file=subject_file, safety_context_file=safety_context_file,
                from_aag_run=from_aag_run, output=output, run_id=run_id, budget_id=budget_id, model=model,
                reasoning_effort=reasoning_effort, execution_settings_from=execution_settings_from,
                image_pack_file=image_pack_file if isinstance(image_pack_file, Path) else None,
                image_selection_file=image_selection_file if isinstance(image_selection_file, Path) else None,
                inspect_only=inspect_only, defer_corrections=defer_corrections is True)
        if section != "at-a-glance":
            raise ValueError("Only --section at-a-glance is supported")
        if from_seed is not None or from_brief is not None:
            if (not inspect_only or from_seed is None or from_brief is not None or subject_file
                    or from_aag_run or execution_settings_from is not None or trial_selection_file is not None):
                raise ValueError(LEGACY_AAG_RETIRED)
            task, safety = _legacy_task(from_seed)
            typer.echo(json.dumps({"mode": "legacy_identity_only_inspection", "author_request": author_request(task),
                "safety_context": safety.model_dump(mode="json"), "model_dispatched": False,
                "old_research_imported": False}, ensure_ascii=False, indent=2))
            return
        if (subject_file is None) == (from_aag_run is None):
            raise ValueError("Choose exactly one of --subject-file and --from-aag-run")
        if safety_context_file is not None and from_aag_run is not None:
            raise ValueError("A continuation keeps its recorded safety context")
        if execution_settings_from is not None and from_aag_run is not None:
            raise ValueError("A continuation keeps its own recorded execution settings")

        trial_selection = (AagTrialSelection.model_validate_json(trial_selection_file.read_bytes())
            if trial_selection_file is not None else None)
        checkpoint = None
        if from_aag_run is not None:
            directory = from_aag_run if from_aag_run.is_dir() else from_aag_run.parent
            checkpoint = json.loads((directory / "aag-execution.json").read_bytes())
            identity = checkpoint["identity"]
            recorded_trial = (AagTrialSelection.model_validate(identity["trial_selection"])
                if identity.get("trial_selection") is not None else None)
            if trial_selection is not None and trial_selection != recorded_trial:
                raise ValueError("An exact continuation keeps its original AAG trial selection")
            trial_selection = recorded_trial
            task = AagTask.model_validate(identity["task"])
            safety = AagSafetyContext.model_validate(identity["safety_context"])
            config = AagExecutionConfig.model_validate(identity["config"])
            identifier = identity["run_id"]
            if run_id is not None and run_id != identifier:
                raise ValueError("An exact continuation keeps its original run ID")
            if output is not None and output.resolve() != directory.resolve():
                raise ValueError("An exact continuation keeps its original output directory")
            recorded_campaign = identity.get("campaign_id")
            if budget_id and recorded_campaign and budget_id != recorded_campaign:
                raise ValueError("An exact continuation keeps its original campaign")
            campaign = recorded_campaign or budget_id
        else:
            assert subject_file is not None
            task = _read_task(subject_file)
            safety = (AagSafetyContext.model_validate_json(safety_context_file.read_bytes())
                if safety_context_file else AagSafetyContext.minimal_for(task))
            config = AagExecutionConfig()
            from pipeline.common.run_context import _default_artifacts_runs_dir, build_run_id

            identifier = safe_id(run_id or f"research-codex-aag-web-{build_run_id()}")
            directory = output or _default_artifacts_runs_dir() / identifier
            campaign = budget_id or os.getenv("LOREBOOK_CODEX_CAMPAIGN_ID")
            if (directory / "aag-execution.json").exists() and not inspect_only:
                raise ValueError("Existing AAG task: use --from-aag-run for explicit continuation")
        safety.check_task(task)
        if task.purpose_policy == "aag_gazetteer.v1":
            raise ValueError("Gazetteer tasks require --gazetteer-selection-file with qualified group inputs")
        from pipeline.aag.execution import (
            client_settings_from_profiles,
            inspect_client_settings,
            load_execution_settings,
        )
        from pipeline.ai.config import load_ai_settings

        settings = None
        settings_origin = None
        if execution_settings_from is not None:
            options = load_execution_settings(execution_settings_from)
            settings_origin = {"path": str(execution_settings_from.resolve()),
                "sha256": sha256(execution_settings_from.read_bytes()).hexdigest(),
                "copied": "client settings only"}
            config = config.model_copy(update={"session_timeout_seconds": options["session_timeout_seconds"]})
        elif checkpoint is not None:
            options = client_settings_from_profiles(checkpoint["identity"]["client_profiles"],
                trial_selection=trial_selection)
        else:
            # Configuration loading is read-only; provider_ready/authentication
            # probes and client construction remain strictly after inspect-only.
            settings = load_ai_settings()
            options = {"executable": settings.codex_executable, "model": model or settings.model,
                "reasoning_effort": reasoning_effort or settings.reasoning_effort,
                "max_input_tokens": 48_000, "max_output_tokens": 10_000,
                "session_timeout_seconds": config.session_timeout_seconds}
        copied_trial = options.get("trial_selection")
        if copied_trial is not None:
            copied_trial = AagTrialSelection.model_validate(copied_trial)
        if execution_settings_from is not None:
            if trial_selection is not None and trial_selection != copied_trial:
                raise ValueError("AAG trial selection differs from copied execution settings")
            trial_selection = copied_trial
        if trial_selection is not None:
            if task.purpose_policy != trial_selection.purpose_policy:
                raise ValueError("AAG task policy and trial selection disagree")
            options["trial_selection"] = trial_selection
        elif task.purpose_policy in {"aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14"}:
            raise ValueError("The editorial trial policy requires an explicit matching trial selection")
        if execution_settings_from is not None or checkpoint is not None:
            if model is not None and model != options["model"]:
                raise ValueError("Model changes require a new experiment without copied execution settings")
            if reasoning_effort is not None and reasoning_effort != options["reasoning_effort"]:
                raise ValueError("Reasoning changes require a new experiment without copied execution settings")
        if inspect_only:
            typer.echo(json.dumps({"mode": "fresh_web_continuation_inspection" if checkpoint else "fresh_web_discovery_inspection",
                "author_request": author_request(task), "safety_context": safety.model_dump(mode="json"),
                "execution_settings": inspect_client_settings(options), "execution_settings_from": settings_origin,
                "limits": config.model_dump(mode="json"), "model_dispatched": False,
                "whole_guide_approval": False, "checkpoint_authentication": "performed before live continuation" if checkpoint else None},
                ensure_ascii=False, indent=2))
            return
        if not campaign:
            raise ValueError("Specify an existing --budget-id for live AAG execution")
        ledger = _existing_ledger(campaign)

        from pipeline.aag.execution import build_direct_aag_clients
        from pipeline.aag.service import generate_aag

        settings = settings or load_ai_settings()
        if not settings.enabled:
            raise ValueError("Codex inference is disabled")
        web, reader = build_direct_aag_clients(ledger, **options)
        campaign_limits = json.loads(ledger.path.read_bytes())
        if checkpoint is None:
            ledger.attach_run(identifier, max_calls=config.max_executions,
                max_tokens=min(config.max_reported_or_reserved_tokens, campaign_limits["max_tokens"]))
        elif identifier not in campaign_limits["runs"]:
            raise ValueError("The continuation's existing ledger run is missing; it cannot be recreated")
        result = generate_aag(task, safety, web_client=web, reader_client=reader, ledger=ledger,
            run_id=identifier, run_dir=directory, config=config,
            task_execution_id=checkpoint["identity"]["task_execution_id"] if checkpoint else None,
            **({"trial_selection": trial_selection} if trial_selection is not None else {}))
        report = {"schema_version": "aag_web_section_report.v1", "mode": "fresh_web_discovery" if not checkpoint else "fresh_web_continuation",
            "run_id": identifier, "page_id": task.subject.id, "state": result.state,
            "text": result.text, "result_json": str((directory / "aag-result.json").resolve()),
            "complete": result.ready, "whole_guide_approval": False, "human_approval": False,
            "execution_settings": inspect_client_settings(options), "execution_settings_from": settings_origin,
            "ledger_run_lifecycle": "owned_standalone" if checkpoint is None else "preserved_existing_run",
            "campaign_id": campaign, "failure": result.failure}
        atomic_json(directory / "aag-public.json", {
            "schema_version": "aag_public_section_preview.v1", "page_id": task.subject.id,
            "name": task.subject.name, "at_a_glance": {"text": result.text, "segments": []} if result.text else None,
            "section_state": result.state, "result_sha256": result.result_sha256,
            "whole_guide_approval": False, "human_approval": False})
        report["public_json"] = str((directory / "aag-public.json").resolve())
        atomic_json(directory / "section-report.json", report)
        if checkpoint is None and result.ready and not ledger.summary().get("blocked"):
            ledger.close_run(identifier, "complete")
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
        if not result.ready:
            raise typer.Exit(code=1)
    except (OSError, ValueError, KeyError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
