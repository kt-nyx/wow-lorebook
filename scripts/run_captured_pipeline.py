"""Run an independently bounded authoring preview and capture source requests."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from hashlib import sha256
from pathlib import Path

from dotenv import load_dotenv

from pipeline.ai.config import load_ai_settings
from pipeline.common.io import write_json
from pipeline.common.request_capture import capture_requests, request_stage
from pipeline.common.run_context import ensure_run_context
from pipeline.orchestrator.flow import run_pipeline_flow
from pipeline.orchestrator.stages import (
    run_discovery_stage,
    run_ingest_stage,
    run_traverse_seed_stage,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--source-limit", type=int)
    parser.add_argument("--model-limit", type=int)
    parser.add_argument("--research-source", type=Path, help="Use the native research route over an explicit saved source directory.")
    parser.add_argument("--research-live-sources", action="store_true", help="Permit bounded research wiki acquisition beyond the saved input.")
    parser.add_argument(
        "--publication-format", choices=("legacy-v1", "guide-v2"),
        help="Research output format; defaults to guide-v2. Legacy-v1 is archive-only. Requires --research-source.",
    )
    parser.add_argument(
        "--judge-model", help="Independent outline review model, defaults to the author model."
    )
    parser.add_argument("--replay-sources", type=Path)
    parser.add_argument("--sources-only", action="store_true", help="Stop after seed traversal.")
    parser.add_argument("--outline", action="store_true", help="Run the shared-outline preview.")
    parser.add_argument(
        "--env-file", type=Path, help="Load settings from an existing environment file."
    )
    parser.add_argument("--revision", help="Pinned Git revision for a source archive.")
    return parser


def _pipeline_fingerprint() -> str:
    """Identify actual code and local rule data, including changes above the Git revision."""
    runner = Path(__file__).resolve()
    repo = runner.parents[1]
    suffixes = {".py", ".json", ".yaml", ".yml", ".txt"}
    files = (path for path in (repo / "pipeline").rglob("*") if path.suffix in suffixes)
    digest = sha256()
    for path in sorted([runner, *files]):
        digest.update(path.relative_to(repo).as_posix().encode("utf-8") + b"\0")
        digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main() -> None:
    parser = _parser()
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.run_id):
        parser.error("--run-id must be a simple name")
    if args.env_file is not None:
        load_dotenv(args.env_file)
    if args.research_live_sources and args.research_source is None:
        parser.error("research-live-sources requires research-source")
    if args.publication_format is not None and args.research_source is None:
        parser.error("publication-format requires research-source")
    if (args.outline and args.research_source is None) or args.publication_format == "legacy-v1":
        from pipeline.aag.retirement import LEGACY_AAG_RETIRED

        parser.error(LEGACY_AAG_RETIRED)
    if args.research_source is not None:
        from pipeline.research.stage import ResearchConfiguration

        if (args.manifest is not None or args.source_limit is not None or args.model_limit is not None
                or args.judge_model is not None or args.replay_sources is not None or args.sources_only
                or args.outline or args.revision is not None):
            parser.error("research-source uses its own native accounting/source journals; legacy capture flags and limits cannot be combined. Use research-preview for explicit research caps.")
        result = run_pipeline_flow(run_id=args.run_id, research_source=args.research_source,
                                   retries_per_stage=0, release_gate=False,
                                   research_config=ResearchConfiguration(max_output_tokens=10000, deadline_seconds=5400,
                                                                         live_sources=args.research_live_sources,
                                                                         publication_format=args.publication_format or "guide-v2"))
        print(json.dumps({"run_id": result["run_id"], "route": result["route"],
                          "complete": result["validate"]["passed"], "release_certified": False,
                          "report": result["validate"]["validation_report_path"],
                          "bundle": result["addon_bundle_path"]}))
        if not result["validate"]["passed"]:
            raise SystemExit(1)
        return
    if args.manifest is None or args.source_limit is None or args.model_limit is None:
        parser.error("legacy capture requires --manifest, --source-limit and --model-limit")
    if min(args.source_limit, args.model_limit) < 0:
        parser.error("request limits must be nonnegative")
    revision = (
        args.revision or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    )
    manifest = args.manifest.read_bytes()
    context = ensure_run_context(args.run_id)
    # Refuse to replace a manifest or archive in an existing run.
    with (context.root_dir / "source_manifest.json").open("xb") as manifest_file:
        manifest_file.write(manifest)

    settings = load_ai_settings()
    capture_dir = context.reports_dir / "request_capture"
    with capture_requests(
        capture_dir,
        source_limit=args.source_limit,
        model_limit=args.model_limit,
        replay_from=args.replay_sources,
    ):
        write_json(
            capture_dir / "run.json",
            {
                "revision": revision,
                "pipeline_sha256": _pipeline_fingerprint(),
                "manifest_sha256": sha256(manifest).hexdigest(),
                "sources_only": args.sources_only,
                "outline_preview": args.outline,
                "authoring_backend": "codex_subscription",
                "authoring_model": settings.model,
                "reasoning_effort": settings.reasoning_effort,
                "fact_check_model": args.judge_model or settings.model,
            },
        )
        if args.sources_only:
            with request_stage("ingest"):
                ingested = run_ingest_stage(context)
            with request_stage("discovery"):
                run_discovery_stage(context, ingested["source_manifest_path"])
            with request_stage("traverse_seed"):
                run_traverse_seed_stage(context, include_related_instances=args.outline)
        else:
            result = run_pipeline_flow(
                run_id=context.run_id,
                fact_check_profile="strict",
                fact_check_llm_model=args.judge_model or settings.model,
                retries_per_stage=0,
                release_gate=False,
                verbose=True,
                outline_preview=args.outline,
            )
            print(f"run_id={context.run_id} preview_passed={result['validate']['passed']}")


if __name__ == "__main__":
    main()
