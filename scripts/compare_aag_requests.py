"""Compare real pinned pilot inputs through the two shared-stage entrypoints.

This is a SCRIPTED HOST DIAGNOSTIC. It never invokes native Codex or a source
HTTP request. Saved sample-A terminal payloads supply deterministic responses;
captured final model requests, including every visible field, are compared
without normalization. This says nothing about editorial quality by itself.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import httpx  # noqa: E402
from research_fakes import ScriptedCodex  # noqa: E402

from pipeline.ai.research_tokens import CodexTokenEstimate  # noqa: E402
from pipeline.research.codex_runtime import CodexCampaignLedger  # noqa: E402
from pipeline.research.guide_aag_commands import run_aag_section  # noqa: E402
from pipeline.research.guide_aag_inputs import (  # noqa: E402
    AagPinnedInputs,
    load_aag_pinned_inputs,
    prepare_seed_source,
    restore_seed_session,
)
from pipeline.research.guide_workflow import run_source_ready_at_a_glance  # noqa: E402
from pipeline.research.runtime import atomic_json, digest  # noqa: E402
from pipeline.research.stage import ResearchConfiguration, _prepare  # noqa: E402

CLASSIFICATION = "scripted host diagnostic; no native model/source calls; no guide or quality approval"


class PinnedProvider:
    """Return the same recorded terminal bytes while recording actual requests."""
    def __init__(self, caption: dict[str, Any], review: dict[str, Any]) -> None:
        self.payloads = {"submit_guide_caption": caption,
            "submit_aag_source_review": review["source_review"]["payload"],
            "submit_aag_style_review": review["style_review"]["payload"]}
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: Any) -> Any:
        body = json.loads(request.content)
        self.requests.append(body)
        names = {tool["name"] for tool in body["tools"]}
        if len(names) != 1 or not names.issubset(self.payloads):
            raise AssertionError("Pinned comparison attempted research, source tools or an unrelated guide phase")
        terminal = next(iter(names))
        return httpx.Response(200, json={"id": f"scripted-aag-{len(self.requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal,
                "arguments": json.dumps(self.payloads[terminal]), "call_id": f"scripted-call-{len(self.requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})


def _capture(pinned: AagPinnedInputs, caption: dict[str, Any], review: dict[str, Any],
        directory: Path, *, full: bool) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError("Request comparison needs new diagnostic directories")
    config = ResearchConfiguration.from_record(pinned.seed.value["content"]["configuration"])
    provider = PinnedProvider(caption, review)
    ledger = CodexCampaignLedger(directory.parent / (directory.name + "-scripted-ledger.json"),
        "aag-request-fixture", max_calls=config.codex_run_max_calls, max_tokens=config.codex_run_max_tokens)
    client = ScriptedCodex(ledger, provider)
    recorded = pinned.seed.value["content"]["client"]
    for key in ("model", "reasoning_effort", "service_tier", "max_input_tokens", "max_output_tokens"):
        setattr(client, key, recorded[key])
    client.input_counter = CodexTokenEstimate(client.model)
    run_id = "research-codex-aag-fixture-" + directory.name
    if full:
        source = prepare_seed_source(pinned.seed, directory.parent / (directory.name + "-source-input"))
        from pipeline.research.guide_quality_policy import GUIDE_QUALITY_POLICY
        run = _prepare(source, directory, client, ledger, run_id, config, False,
            quality_contract=GUIDE_QUALITY_POLICY)
        try:
            restore_seed_session(run, pinned.seed)
            remaining = pinned.seed.value["content"]["remaining_role_limits"]
            for key, limit in run.state.data["limits"].items():
                if key in remaining:
                    run.state.data["counters"][key] = limit - min(limit, remaining[key])
            atomic_json(run.state.path, run.state.data)
            # This is the real full hook's explicit pinned-transport branch. It
            # verifies compatibility and imports only proof; no export monkeypatch,
            # fake owner, body/planner or claimed native basis run is involved.
            result = run_source_ready_at_a_glance(run, pinned.seed.basis, checked_package=pinned)
            report = result.report
        finally:
            run.sources.close()
    else:
        report = run_aag_section(pinned.seed, directory, client=client, ledger=ledger,
            run_id=run_id, config=config, checked_package=pinned.package)
    atomic_json(directory / "scripted-fixture-classification.json", {
        "classification": CLASSIFICATION, "route": "full-ready-hook" if full else "isolated-section",
        "native_model_calls": 0, "source_http_calls": 0, "quality_approval": False})
    atomic_json(directory / "final-requests.json", provider.requests)
    return provider.requests, report


def compare_pinned_case(pinned: AagPinnedInputs, caption: dict[str, Any], review: dict[str, Any],
        directory: Path) -> dict[str, Any]:
    """Reusable after authenticating one sample-A transport."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    full, full_report = _capture(pinned, caption, review, directory / "full", full=True)
    isolated, isolated_report = _capture(pinned, caption, review, directory / "isolated", full=False)
    mismatches = [index for index in range(max(len(full), len(isolated)))
        if index >= len(full) or index >= len(isolated) or full[index] != isolated[index]]
    complete = len(full) == len(isolated) == 3 and not mismatches
    report = {"schema_version": "aag_request_parity_diagnostic.v1", "classification": CLASSIFICATION,
        "page_id": pinned.package.page_id, "package_sha256": pinned.package.package_sha256,
        "seed_sha256": pinned.seed.seed_sha256, "brief_sha256": pinned.brief.brief_sha256,
        "exact_requests_equal": complete, "normalized_fields": [], "mismatched_request_indices": mismatches,
        "full_request_sha256": [digest(body) for body in full], "isolated_request_sha256": [digest(body) for body in isolated],
        "full_status": full_report["status"], "isolated_status": isolated_report["status"],
        "native_model_calls": 0, "source_http_calls": 0, "quality_approval": False}
    atomic_json(directory / "comparison.json", report)
    return report


def compare_cohort(cohort_path: Path, output: Path) -> dict[str, Any]:
    cohort = json.loads(Path(cohort_path).read_bytes())
    rows = cohort.get("samples", cohort.get("pages", []))
    cases = []
    for row in rows:
        if row.get("sample", "A").casefold() != "a":
            continue
        page = row["page_id"]
        run_dir = Path(row.get("run_dir", row.get("sample_a", "")))
        prefix = run_dir / "editorial" / page
        try:
            pinned = load_aag_pinned_inputs(prefix / "aag-checked-package.json")
            caption = json.loads((prefix / "aag-prepared-caption.json").read_bytes())["result"]
            review = json.loads((prefix / "aag-section-review.json").read_bytes())
            cases.append(compare_pinned_case(pinned, caption, review, output / page))
        except (ValueError, OSError, KeyError) as exc:
            cases.append({"page_id": page, "exact_requests_equal": False, "status": "not_evaluable",
                "reason": str(exc), "classification": CLASSIFICATION})
    result = {"schema_version": "aag_cohort_request_parity.v1", "classification": CLASSIFICATION,
        "cohort": str(Path(cohort_path).resolve()), "cases": cases,
        "complete": bool(cases) and all(case["exact_requests_equal"] for case in cases),
        "native_model_calls": 0, "source_http_calls": 0, "quality_approval": False}
    atomic_json(output / "cohort-comparison.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare_cohort(args.cohort, args.output)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["complete"] else 1)


if __name__ == "__main__":
    main()
