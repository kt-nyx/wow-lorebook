"""Correct a saved fresh AAG while preserving the exact compiled guide body.

This narrow return produces an unapproved preview. The old guide's native/body
proof is replayed; the changed caption receives its own new research and checks.
The result does not inherit the old whole-guide review or publication status.
"""
from __future__ import annotations

import json
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

import typer

from pipeline.aag.contracts import AagSafetyContext, AagWebResult
from pipeline.aag.guide_adapter import (
    AagWebComponent,
    result_trial_selection,
    validate_web_component,
    web_component_hash,
    web_field_binding,
)
from pipeline.aag.service import parse_aag_result
from pipeline.addon.guide_v2 import format_guide, project_guide, validate_guide
from pipeline.contracts.guide_v2 import ViewContext
from pipeline.research.guide_authoring_artifacts import (
    GuideAuthoringArtifactsV2,
    HostCompositionProducerWeb,
    read_model,
    validate_authoring_artifacts,
)
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.runtime import (
    ResearchRuntimeError,
    atomic_bytes,
    canonical_bytes,
    digest,
    safe_id,
)


@dataclass(frozen=True)
class SavedWebGuide:
    roots: dict[str, Path]
    authoring: GuideArtifactBinding
    record: GuideAuthoringArtifactsV2
    prepared: Any
    component: AagWebComponent


def load_saved_web_guide(guide_run: Path, authoring_file: str, *,
        artifact_roots: dict[str, Path] | None = None) -> SavedWebGuide:
    """Require an explicitly selected manifested output, never guess 'latest'."""
    directory = Path(guide_run).resolve()
    manifest = json.loads((directory / "run-manifest.json").read_bytes())
    root_id = "owner-" + manifest["frozen"]["run_id"]
    roots = {key: Path(value).resolve() for key, value in (artifact_roots or {}).items()}
    if root_id in roots and roots[root_id] != directory:
        raise ValueError("The selected guide root conflicts with its recorded identity")
    roots[root_id] = directory
    root = _Root(root_id, directory)
    _, reference = root.read(authoring_file, manifested=True)
    record = read_model(reference, roots, GuideAuthoringArtifactsV2)
    if not isinstance(record.producer, HostCompositionProducerWeb):
        raise ValueError("This command corrects saved fresh web AAG guides only")
    if record.link_state != "compiled":
        raise ValueError("Caption-only return requires the exact compiled body and effective links")
    prepared = validate_authoring_artifacts(record, roots)
    component = read_model(record.producer.prepared_caption, roots, AagWebComponent)
    validate_web_component(component, root=roots[record.producer.prepared_caption.root_id])
    if (prepared.page.at_a_glance.text != component.result.text
            or prepared.page.at_a_glance.segments or prepared.link_assembly is None):
        raise ValueError("The saved page differs from its checked plain-text fresh caption")
    return SavedWebGuide(roots, reference, record, prepared, component)


def _write_exact(path: Path, value: Any, *, verify_only: bool = False) -> str:
    raw = value if isinstance(value, bytes) else canonical_bytes(value) + b"\n"
    if path.exists() and path.read_bytes() != raw:
        raise ValueError(f"Refusing to overwrite a different saved return artifact: {path}")
    if verify_only and not path.is_file():
        raise ValueError(f"Saved return artifact is missing: {path}")
    if not path.exists():
        atomic_bytes(path, raw)
    return sha256(raw).hexdigest()


def _body_links(saved: SavedWebGuide) -> list[dict[str, Any]]:
    return [row.model_dump(mode="json")
        for row in saved.prepared.link_assembly.assembled_proposals
        if row.field_path != "/at_a_glance/text"]


def _updated_page(saved: SavedWebGuide, component: AagWebComponent) -> Any:
    if (component.assignment != saved.component.assignment
            or component.web_result["task"] != saved.component.web_result["task"]
            or component.web_result["safety_context"] != saved.component.assignment.safety_context):
        raise ValueError("A saved-guide return must keep its exact checked task and full safety context")
    value = saved.prepared.page.model_dump(mode="json")
    value["at_a_glance"] = {"text": component.result.text, "segments": []}
    page = validate_guide(value)
    before, after = saved.prepared.page.model_dump(mode="json"), page.model_dump(mode="json")
    before.pop("at_a_glance")
    after.pop("at_a_glance")
    if before != after:
        raise ValueError("A caption return changed another public field, reference or navigation")
    return page


def save_guide_return_preview(saved: SavedWebGuide, result: AagWebResult, *, output: Path,
        _verify_only: bool = False) -> dict[str, Any]:
    """Bind a checked replacement to the old native body, including repaired links."""
    from pipeline.aag.service import result_snapshot_path, verify_aag_result

    output = Path(output).resolve()
    child = output / "aag"
    verify_aag_result(result, base_dir=child)
    if not result.ready:
        raise ValueError("A caption requiring revision cannot be installed in a guide preview")
    parent = parse_aag_result(saved.component.web_result)
    if result.campaign_id != parent.campaign_id:
        raise ValueError("Saved-guide correction must preserve its shared campaign accounting")
    if (result.initial_parent is None or result.initial_parent.result_sha256 != parent.result_sha256
            or result.initial_parent.task_execution_id != parent.task_execution_id
            or result.initial_parent.run_id != parent.run_id or not result.initial_parent.feedback):
        raise ValueError("Saved-guide correction lacks its exact authenticated parent and focused feedback")
    snapshot = result_snapshot_path(result, child)
    component = AagWebComponent(assignment=saved.component.assignment, web_result=result.model_dump(mode="json"),
        result_path=snapshot.relative_to(output).as_posix(), result_raw_sha256=sha256(snapshot.read_bytes()).hexdigest(),
        result_base_dir="aag", component_sha256="0" * 64)
    component.component_sha256 = web_component_hash(component)
    validate_web_component(component, root=output)
    page = _updated_page(saved, component)
    def save(relative: str, value: Any) -> str:
        return _write_exact(output / relative, value, verify_only=_verify_only)

    files = {"aag-component.json": save("aag-component.json", component.model_dump(mode="json")),
             "page.json": save("page.json", page.model_dump(mode="json"))}
    for faction in ("Alliance", "Horde", "unknown"):
        for disclosure in ("concealed", "revealed"):
            context = ViewContext(faction=faction, disclosure=disclosure)
            projected = project_guide(page, context)
            prior_projection = project_guide(saved.prepared.page, context)
            if {k: v for k, v in projected.items() if k != "at_a_glance"} != {
                    k: v for k, v in prior_projection.items() if k != "at_a_glance"}:
                raise ValueError("A caption return changed an unrelated displayed field or reference")
            key = f"views/{faction.casefold()}-{disclosure}"
            files[key + ".json"] = save(key + ".json", projected)
            files[key + ".md"] = save(key + ".md", format_guide(page, context).encode("utf-8"))
    receipt = {"schema_version": "aag_web_guide_return.v1",
        "parent_authoring": saved.authoring.model_dump(mode="json"),
        "artifact_roots": {key: str(path) for key, path in saved.roots.items()},
        "parent_component_sha256": saved.component.component_sha256,
        "parent_result_sha256": parent.result_sha256,
        "parent_page_sha256": saved.prepared.page_sha256,
        "retained_body": saved.record.producer.prepared_body.model_dump(mode="json"),
        "retained_effective_body_links_sha256": digest(_body_links(saved)),
        "field_binding": web_field_binding(component), "page_sha256": digest(page.model_dump(mode="json")),
        "files": files, "aag_checks_complete": True, "whole_guide_approval": False,
        "human_approval": False, "publication_approval": False, "whole_guide_review_pending": True}
    save("guide-return.json", receipt)
    return receipt


def verify_guide_return(output: Path) -> dict[str, Any]:
    """Cold replay: authenticate old body and new native checks, then exact diff."""
    output = Path(output).resolve()
    receipt = json.loads((output / "guide-return.json").read_bytes())
    if not isinstance(receipt, dict):
        raise ValueError("Saved guide return receipt must be an object")
    reference = GuideArtifactBinding.model_validate(receipt["parent_authoring"])
    roots = {key: Path(value) for key, value in receipt["artifact_roots"].items()}
    saved = load_saved_web_guide(roots[reference.root_id], reference.path, artifact_roots=roots)
    if saved.authoring != reference:
        raise ValueError("The return's parent authoring identity changed")
    component = AagWebComponent.model_validate_json((output / "aag-component.json").read_bytes())
    validate_web_component(component, root=output)
    # Re-saving uses exact immutable bytes and recomputes every retained/output
    # binding; it does no browsing and never trusts a self-asserted pass flag.
    expected = save_guide_return_preview(saved, parse_aag_result(component.web_result),
        output=output, _verify_only=True)
    if receipt != expected:
        raise ValueError("The saved caption return differs from its authenticated composition")
    return receipt


def correct_guide_aag(
    guide_run: Path = typer.Option(..., help="Existing saved fresh full-guide archive; never modified."),
    authoring_file: str = typer.Option(..., help="Exact manifested relative path to guide_authoring_artifacts.v2."),
    feedback: str = typer.Option(..., help="Concrete correction requested for this exact caption."),
    output: Path = typer.Option(..., help="Separate directory for the new bounded task and unapproved preview."),
    budget_id: str | None = typer.Option(None, help="The existing campaign recorded by the original AAG."),
    run_id: str | None = typer.Option(None),
    artifact_roots_file: Path | None = typer.Option(None, help="Optional JSON mapping of explicit retained root IDs to paths."),
    inspect_only: bool = typer.Option(False, help="Cold-check and show exact task/context/feedback without authentication or dispatch."),
) -> None:
    """Start a bounded caption correction; save an unapproved guide preview."""
    try:
        if not feedback.strip():
            raise ValueError("Provide a concrete nonempty caption correction")
        roots = json.loads(artifact_roots_file.read_bytes()) if artifact_roots_file else {}
        saved = load_saved_web_guide(guide_run, authoring_file, artifact_roots=roots)
        parent = parse_aag_result(saved.component.web_result)
        trial_selection = result_trial_selection(parent)
        # A saved unchanged caption may have a later independently checked
        # safety revision. The new author/checker task uses that current context,
        # while its parent result remains immutable in the correction lineage.
        safety = AagSafetyContext.model_validate(saved.component.assignment.safety_context)
        prior_round = parent.latest_round
        if prior_round is None:
            raise ValueError("Saved guide correction requires its actual prior candidate")
        output = output.resolve()
        if any(output.is_relative_to(path) or path.is_relative_to(output) for path in saved.roots.values()):
            raise ValueError("The new output directory must be separate from every retained input archive")
        if inspect_only:
            typer.echo(json.dumps({"mode": "saved_fresh_aag_return_inspection",
                "task": parent.task.model_dump(mode="json"), "safety_context": safety.model_dump(mode="json"),
                "prior_candidate": prior_round.candidate.model_dump(mode="json"),
                "parent_result_sha256": parent.result_sha256, "feedback": feedback,
                "campaign_id": parent.campaign_id, "model_dispatched": False,
                "whole_guide_approval": False}, ensure_ascii=False, indent=2))
            return
        if budget_id is not None and budget_id != parent.campaign_id:
            raise ValueError("A saved-guide return keeps the original shared campaign")
        from pipeline.aag.commands import _existing_ledger
        from pipeline.aag.contracts import AagExecutionConfig
        from pipeline.aag.execution import build_direct_aag_clients
        from pipeline.aag.service import generate_aag
        from pipeline.ai.config import load_ai_settings
        from pipeline.common.run_context import build_run_id

        intent_path = output / "guide-return-intent.json"
        original_intent = json.loads(intent_path.read_bytes()) if intent_path.is_file() else None
        identifier = safe_id(run_id or (original_intent or {}).get("run_id")
            or f"research-codex-aag-return-{build_run_id()}")
        is_image = parent.schema_version == "aag_image_result.v1"
        is_gazetteer = parent.schema_version == "aag_gazetteer_result.v1"
        if is_gazetteer:
            config = AagExecutionConfig(web_reservation_tokens=2_500_000,
                max_reported_or_reserved_tokens=32_500_000)
        elif is_image:
            from pipeline.aag.contracts import AagImageExecutionConfig
            config = AagImageExecutionConfig()
        else:
            config = AagExecutionConfig()
        intent = {"schema_version": "aag_web_guide_return_intent.v1", "run_id": identifier,
            "execution_mode": "new_bounded_owner_return",
            "parent_authoring": saved.authoring.model_dump(mode="json"),
            "parent_result_sha256": parent.result_sha256, "feedback": feedback,
            "campaign_id": parent.campaign_id, "execution_config": config.model_dump(mode="json")}
        if is_gazetteer:
            import time

            intent["group_sha256"] = parent.group["group_sha256"]
            intent["deadline"] = (original_intent or {}).get("deadline", time.time() + config.deadline_seconds)
        if trial_selection is not None:
            intent["trial_selection"] = trial_selection.model_dump(mode="json")
        if original_intent is None and output.exists() and any(output.iterdir()):
            raise ValueError("Choose an empty output directory for a new saved-guide correction")
        if original_intent is not None and original_intent != intent:
            raise ValueError("An exact saved-guide correction resume keeps its original inputs, feedback and limits")
        settings = load_ai_settings()
        if not settings.enabled:
            raise ValueError("Codex inference is disabled")
        with ExitStack() as campaign:
            if is_gazetteer:
                from pipeline.aag.gazetteer_guide import campaign_owner
                from pipeline.research.codex_runtime import CodexCampaignLedger

                path = Path(parent.group["ledger_path"]).resolve(strict=True)
                campaign.enter_context(campaign_owner(path, identifier, resume=original_intent is not None))
                state = json.loads(path.read_bytes())
                ledger = CodexCampaignLedger(path, parent.campaign_id, max_calls=state["max_calls"],
                    max_tokens=state["max_tokens"], require_existing=True)
            else:
                ledger = _existing_ledger(parent.campaign_id)
            if any(ledger.operation(parent.run_id, operation) is None for operation in parent.executions_started):
                raise ValueError("The shared campaign no longer contains the original AAG usage")
            from pipeline.aag.execution import client_settings_from_profiles

            if is_gazetteer:
                options = {}
            elif is_image:
                from pipeline.aag.execution import image_settings_from_profiles
                options = image_settings_from_profiles(parent.client_profiles)
            elif trial_selection is not None:
                options = client_settings_from_profiles(parent.client_profiles, trial_selection=trial_selection)
            else:
                profile = parent.client_profiles["web"]
                options = {"model": profile["requested_model"], "reasoning_effort": profile["reasoning_effort"],
                    "max_input_tokens": profile["max_input_tokens"], "max_output_tokens": profile["max_output_tokens"]}
            options["executable"] = settings.codex_executable
            image_options = {}
            if is_image:
                from pipeline.aag.execution import build_image_aag_clients
                web, reader, writer = build_image_aag_clients(ledger, **options)
                from pipeline.aag.image_generation import _retained_pack_root
                parent_base = saved.roots[saved.record.producer.prepared_caption.root_id] / saved.component.result_base_dir
                image_options = {"image_selection": parent.image_selection, "image_pack": parent.image_pack,
                    "image_writer_client": writer, "image_pack_base_dir": _retained_pack_root(parent, parent_base)}
            elif not is_gazetteer:
                web, reader = build_direct_aag_clients(ledger, **options)
            _write_exact(intent_path, intent)
            ledger.attach_run(identifier, max_calls=config.max_executions,
                max_tokens=min(config.max_reported_or_reserved_tokens, ledger.summary()["max_tokens"]))
            prior_path = saved.roots[saved.record.producer.prepared_caption.root_id] / saved.component.result_path
            if is_gazetteer:
                from pipeline.aag.gazetteer_guide import correct_saved_member

                parent_base = saved.roots[saved.record.producer.prepared_caption.root_id] / saved.component.result_base_dir
                result = correct_saved_member(parent, safety, prior_path=prior_path, parent_base=parent_base,
                    ledger=ledger, run_id=identifier, run_dir=output / "aag", deadline=intent["deadline"], feedback=feedback)
            else:
                result = generate_aag(parent.task, safety, web_client=web, reader_client=reader,
                    ledger=ledger, run_id=identifier, run_dir=output / "aag", config=config,
                    correction_feedback=[feedback], initial_correction_from_result=prior_path,
                    **({"trial_selection": trial_selection} if trial_selection is not None else {}), **image_options)
            if result.ready:
                save_guide_return_preview(saved, result, output=output)
                verify_guide_return(output)
                if not ledger.summary().get("blocked"):
                    ledger.close_run(identifier, "complete")
        report = {"schema_version": "aag_web_guide_return_report.v1", "run_id": identifier,
            "execution_mode": "new_bounded_owner_return",
            "aag_state": result.state, "aag_checks_complete": result.ready,
            "preview_available": result.ready, "page": str(output / "page.json") if result.ready else None,
            "result": str(output / "aag" / (f"aag-result-{parent.task.subject.id}.json"
                if is_gazetteer else "aag-result.json")), "failure": result.failure,
            "whole_guide_review_pending": True, "whole_guide_approval": False, "human_approval": False,
            "publication_approval": False, "campaign_id": parent.campaign_id}
        # This report is a mutable progress view; immutable intent/result/return
        # proof above preserve exact completed work across explicit resumes.
        from pipeline.research.runtime import atomic_json
        atomic_json(output / "section-report.json", report)
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
        if not result.ready:
            raise typer.Exit(code=1)
    except (OSError, ValueError, KeyError, ResearchRuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
