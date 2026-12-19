"""Run research from Python without depending on command-line option objects.

The CLI and orchestration adapters share this entry point so they use the same
Codex authentication, lifetime campaign and per-run limits. It does not create a
legacy run context or rebuild the researcher's checked bundle.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from pipeline.aag.retirement import reject_legacy_aag_generation
from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.ai.config import AISettings
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.research.archive_read_context import require_live_archive_access
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.results import (
    ResearchExecutionResult,
    read_manifest,
    resolve_research_result,
)
from pipeline.research.runtime import ResearchRuntimeError, digest, safe_id
from pipeline.research.stage import ResearchConfiguration, run_research_preview


@dataclass(frozen=True)
class ResumeSettings:
    source_run: Path
    run_id: str
    campaign_id: str
    campaign_max_calls: int
    campaign_max_tokens: int
    config: ResearchConfiguration
    model: str
    reasoning_effort: str
    executable: Path
    timeout_seconds: int
    client_record: dict[str, Any]


def load_research_resume(run_dir: Path, campaign_root: Path) -> ResumeSettings:
    """Read and validate exact resume inputs before native setup or ledger writes."""
    require_live_archive_access()
    manifest = read_manifest(Path(run_dir))
    frozen = manifest["frozen"]
    if "guide_correction_lineage" in frozen:
        raise ValueError("Correction children resume through research-correct with the original request and parent, not research-resume")
    client = frozen["client"]
    if client.get("backend") != "codex_subscription":
        raise ValueError("Only recorded Codex subscription runs can resume")
    policy = client.get("execution", {}).get("request_policy")
    if policy is None:
        raise ValueError("saved_request_timeout_unrecorded: historical run is inspectable; exact resume unavailable")
    if (not isinstance(policy, dict) or set(policy) != {"schema_version", "request_timeout_seconds", "deadline_policy"}
            or policy.get("schema_version") != "native_request_policy.v1"
            or policy.get("deadline_policy") != "clamp_to_original_absolute_deadline"
            or type(policy.get("request_timeout_seconds")) is not int or policy["request_timeout_seconds"] <= 0):
        raise ValueError("Invalid saved native request policy")
    config = ResearchConfiguration.from_record(frozen["configuration"])
    if getattr(config, "aag_gazetteer_selection", None) is not None:
        from pipeline.research.stage import _gazetteer_code

        if (config.aag_gazetteer_selection != frozen.get("aag_gazetteer_selection")
                or frozen.get("aag_gazetteer_code") != _gazetteer_code()):
            raise ResearchRuntimeError("Saved Gazetteer selection or implementation changed")
    if frozen.get("section_scope") == "aag-basis":
        raise ValueError("Resume local opening research only through its basis-only entry point")
    identifier, campaign_id = safe_id(frozen["run_id"]), safe_id(frozen["campaign_id"])
    if Path(run_dir).name != identifier or not identifier.startswith("research-codex-"):
        raise ValueError("Saved run identity changed")
    state = json.loads((Path(run_dir) / "runtime-state.json").read_text(encoding="utf-8"))
    if (state.get("schema_version") != "research_runtime.v1" or state.get("configuration_hash") != digest(frozen)
            or state.get("deadline_seconds") != config.deadline_seconds):
        raise ValueError("Saved runtime configuration binding changed")
    if type(state.get("deadline")) not in {int, float} or state["deadline"] <= time.time():
        raise ResearchRuntimeError("Original research deadline reached")
    if state.get("state") in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise ResearchRuntimeError("Saved runtime is terminal; exact resume unavailable")
    ledger_path = (Path(frozen["aag_gazetteer_ledger"]) if getattr(config, "aag_gazetteer_selection", None)
        else Path(campaign_root) / f"{campaign_id}.json")
    campaign = json.loads(ledger_path.read_text(encoding="utf-8"))
    if campaign.get("schema_version") != "codex_subscription_ledger.v1" or campaign.get("campaign_id") != campaign_id:
        raise ValueError("Saved campaign identity changed")
    run = campaign.get("runs", {}).get(identifier)
    if not isinstance(run, dict) or run.get("status") != "active":
        raise ResearchRuntimeError("Saved campaign run is missing or terminal; exact resume unavailable")
    if run.get("max_calls") != config.codex_run_max_calls or run.get("max_tokens") != config.codex_run_max_tokens:
        raise ValueError("Saved run allowance changed")
    if campaign.get("blocked") or any(op.get("status") in {"dispatched", "outcome_unknown"}
                                     for op in campaign.get("operations", {}).values()):
        raise ResearchRuntimeError("Saved campaign has an uncertain execution; exact resume blocked")
    from pipeline.research import prompts
    from pipeline.research.stage import _code_fingerprints, _code_profile, _snapshot_path

    if frozen.get("code") != _code_fingerprints(_code_profile(frozen)) or frozen.get("prompts") != prompts.prompt_fingerprints():
        raise ResearchRuntimeError("Source/code/prompt/settings changed; create a fresh attempt")
    source = Path(frozen["source_run"])
    capture_input = source / "capture-input.json"
    if capture_input.is_file():
        from pipeline.research.captures import CaptureStore
        from pipeline.research.inputs import CaptureResearchInput

        request = CaptureResearchInput.model_validate_json(capture_input.read_bytes())
        store_path = Path(request.store_path)
        if not store_path.is_absolute():
            store_path = capture_input.parent / store_path
        CaptureStore(store_path).get_view(request.source_view_ref)
        # The identical input envelope and code bind this already manifested
        # derivation. Do not construct CaptureLibrary here: its constructor can
        # persist a view, whereas this restoration boundary is read-only.
        manifest_bytes = (Path(run_dir) / "source_manifest.json").read_bytes()
        snapshots = capture_input
    else:
        manifest_bytes = (source / "source_manifest.json").read_bytes()
        snapshots = _snapshot_path(source)
    if (sha256(manifest_bytes).hexdigest() != frozen.get("source_manifest_sha256")
            or sha256(snapshots.read_bytes()).hexdigest() != frozen.get("source_snapshots_sha256")
            or snapshots.name != frozen.get("source_snapshots_name")):
        raise ResearchRuntimeError("Saved source inputs changed; create a fresh attempt")
    from pipeline.common.page_catalog import build_page_catalog
    from pipeline.research.stage import _run_limits

    if state.get("limits") != _run_limits(build_page_catalog(json.loads(manifest_bytes)), config):
        raise ResearchRuntimeError("Saved runtime lifetime limits changed; create a fresh attempt")
    return ResumeSettings(Path(frozen["source_run"]), identifier, campaign_id,
                          campaign["max_calls"], campaign["max_tokens"], config,
                          client["model"], client["reasoning_effort"], Path(client["execution"]["executable"]),
                          policy["request_timeout_seconds"], client)


def execute_research(
    source_run: Path,
    run_dir: Path,
    *,
    run_id: str,
    settings: AISettings,
    campaign_id: str,
    campaign_root: Path,
    config: ResearchConfiguration = ResearchConfiguration(publication_format="guide-v2", max_output_tokens=10000, deadline_seconds=5400),
    campaign_max_calls: int = 1200,
    campaign_max_tokens: int = 40000000,
    model: str | None = None,
    reasoning_effort: str | None = None,
    resume: bool = False,
    campaign_ledger: Path | None = None,
) -> ResearchExecutionResult:
    """Execute one fresh or exactly resumed preview with the sole native backend.

    ``campaign_root`` contains the shared campaign JSON files. Run initialization
    belongs to the research stage: pre-creating legacy data/report directories
    would violate its fresh-output checks. Uncertain executions remain blocked;
    there is no retry or alternate inference provider here.
    """
    require_live_archive_access()
    if config.publication_format == "legacy-v1":
        reject_legacy_aag_generation()
    identifier = safe_id(run_id)
    campaign = safe_id(campaign_id)
    if not identifier.startswith("research-codex-"):
        raise ValueError("Codex run IDs must begin research-codex- to distinguish historical API records")
    source, output = Path(source_run), Path(run_dir)
    if not resume and (output / "run-manifest.json").is_file():
        if "guide_correction_lineage" in read_manifest(output)["frozen"]:
            raise ValueError("Correction children use research-correct with the original request and parent, not research-preview")
    saved = load_research_resume(output, campaign_root) if resume else None
    if saved is not None and (source.resolve() != saved.source_run.resolve() or identifier != saved.run_id
            or campaign != saved.campaign_id or config != saved.config
            or campaign_max_calls != saved.campaign_max_calls or campaign_max_tokens != saved.campaign_max_tokens
            or (model or settings.model) != saved.model
            or (reasoning_effort or settings.reasoning_effort) != saved.reasoning_effort
            or settings.codex_executable != saved.executable or settings.request_timeout_seconds != saved.timeout_seconds):
        raise ValueError("Saved resume settings changed; use the complete recorded profile")
    if not source.is_dir():
        raise ValueError("The selected saved source run does not exist")
    if source.resolve() == output.resolve():
        raise ValueError("Choose an output different from the source run")
    if not settings.provider_ready:
        raise ValueError("Codex is disabled or normal ChatGPT sign-in/qualified native executable is unavailable")
    gazetteer = getattr(config, "aag_gazetteer_selection", None) is not None
    ledger_path = Path(campaign_root) / f"{campaign}.json"
    if gazetteer:
        if saved is not None:
            recorded = Path(read_manifest(output)["frozen"]["aag_gazetteer_ledger"])
            if campaign_ledger and campaign_ledger.resolve(strict=True) != recorded:
                raise ValueError("Gazetteer continuation must retain its original campaign file")
            campaign_ledger = recorded
        if campaign_ledger is None:
            raise ValueError("Gazetteer guide requires an existing campaign file")
        ledger_path = campaign_ledger.resolve(strict=True)
    elif campaign_ledger is not None:
        raise ValueError("An explicit campaign file requires a Gazetteer guide")
    ledger = CodexCampaignLedger(
        ledger_path, campaign,
        max_calls=campaign_max_calls, max_tokens=campaign_max_tokens,
        require_existing=resume or gazetteer,
    )
    resolved_model = model or settings.model
    client = CodexResearchClient(
        ledger, executable=settings.codex_executable,
        model=resolved_model, reasoning_effort=reasoning_effort or settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds,
        max_input_tokens=config.max_input_tokens, max_output_tokens=config.max_output_tokens,
        input_counter=CodexTokenEstimate(resolved_model),
    )
    if saved is not None:
        from pipeline.research.stage import _settings

        if _settings(client) != saved.client_record:
            raise ResearchRuntimeError("Saved native execution profile changed; create a fresh attempt")
    from pipeline.research.guide_quality_policy import GUIDE_QUALITY_POLICY

    quality_contract = (read_manifest(output)["frozen"].get("guide_quality_policy") if resume
                        else GUIDE_QUALITY_POLICY if config.publication_format == "guide-v2" else None)
    if gazetteer:
        from pipeline.aag.gazetteer_guide import campaign_owner
    with (campaign_owner(ledger_path, identifier, resume=resume) if gazetteer else nullcontext()):
        report = run_research_preview(
            source, output, client=client, ledger=ledger, run_id=identifier,
            config=config, resume=resume, quality_contract=quality_contract,
        )
        result = resolve_research_result(output, report, publication_format=config.publication_format)
        if not ledger.summary()["blocked"]:
            ledger.close_run(identifier, "complete" if report["complete"] else "incomplete")
        return result


def execute_guide_correction(request_path: Path, parent_root: Path, seed_root: Path, *,
                             settings: AISettings, campaign_root: Path,
                             lineage_roots: Mapping[str, Path] | None = None,
                             implementation_retest: Path | None = None,
                             development_cycle: Path | None = None,
                             authorized_continuation: Path | None = None,
                             owner_input_bundle: Path | None = None) -> ResearchExecutionResult:
    """Explicit correction route; coordinator owns admission, profile and campaign checks."""
    from pipeline.research.guide_correction_contracts import parse_correction_request_json

    parse_correction_request_json(Path(request_path).read_bytes())
    from pipeline.research.guide_corrections import execute_guide_correction as coordinate

    options: dict[str, Any] = {}
    if implementation_retest is not None:
        options["implementation_retest"] = Path(implementation_retest)
    if development_cycle is not None:
        options["development_cycle"] = Path(development_cycle)
    if authorized_continuation is not None:
        options["authorized_continuation"] = Path(authorized_continuation)
    if owner_input_bundle is not None:
        options["owner_input_bundle"] = Path(owner_input_bundle)
    return coordinate(Path(request_path), Path(parent_root), Path(seed_root), settings=settings,
                      campaign_root=Path(campaign_root), lineage_roots=lineage_roots, **options)
