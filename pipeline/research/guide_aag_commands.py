"""Archived section runner for offline comparisons and replay fixtures."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pipeline.research.runtime import (
    BudgetExceeded,
    ResearchRuntimeError,
    atomic_json,
    run_lock,
)


def run_aag_section(seed: Any, output: Path, *, client: Any, ledger: Any, run_id: str,
        config: Any, checked_package: Any = None, stop_after_research: bool = False,
        reconsider_research: bool = False, research_feedback: Sequence[str] = (),
        visual_inputs: Any = None) -> dict[str, Any]:
    """The isolated adapter does input/accounting only; generation is shared."""
    from pipeline.research.guide_aag_inputs import prepare_seed_source, restore_seed_session
    from pipeline.research.guide_aag_stage import run_at_a_glance
    from pipeline.research.guide_aag_visual_inputs import (
        apply_aag_visual_inputs,
        restore_aag_visual_package,
    )
    from pipeline.research.stage import _prepare

    if reconsider_research and (checked_package is None or not research_feedback):
        raise ValueError("Research reconsideration requires a checked package and explicit feedback")
    if not reconsider_research and research_feedback:
        raise ValueError("Research feedback requires explicit research reconsideration")
    if visual_inputs is not None and checked_package is not None and not reconsider_research:
        raise ValueError("Changed visual sources require research, not fixed-research writing")
    source = prepare_seed_source(seed, output.parent / (output.name + "-source-input"))
    with run_lock(output / "stage-ownership"):
        run = _prepare(source, output, client, ledger, run_id, config, False,
            section_scope="at-a-glance", section_page_id=seed.basis.metadata.id)
        try:
            restore_seed_session(run, seed)
            if checked_package is not None:
                restore_aag_visual_package(run, seed, checked_package)
            if visual_inputs is not None:
                apply_aag_visual_inputs(run, seed, visual_inputs)
            # Share the original page's *remaining* role allowance, rather than
            # gaining fresh writer/research turns through the isolated adapter.
            remaining = seed.value["content"]["remaining_role_limits"]
            counters = {key: limit - min(limit, remaining.get(key, 0))
                for key, limit in run.state.data["limits"].items()}
            run.state.data["counters"] = counters
            atomic_json(run.state.path, run.state.data)
            run.save("aag-invocation.json", {"schema_version": "aag_section_invocation.v1",
                "seed_sha256": seed.seed_sha256, "seed_path": str(seed.path),
                "section": "at-a-glance", "page_id": seed.basis.metadata.id,
                "remaining_role_limits": remaining, "baseline_counters": counters,
                "research_feedback": list(research_feedback),
                "input_mode": "saved_research_reconsideration" if reconsider_research else "pinned_saved_research" if checked_package is not None else "saved_source_seed_discovery"})
            run.state.transition("researching")
            result = run_at_a_glance(run, seed.basis, seed=seed, checked_package=checked_package,
                stop_after_research=stop_after_research, reconsider_research=reconsider_research,
                research_feedback=research_feedback)
            report = {**result.report, "run_id": run_id, "route": "research-section",
                "source_seed": str(seed.path), "accounting": "separately logged Codex calls and reported tokens"}
            run.save("section-report.json", report)
            run.state.transition("complete" if result.report["complete"] or stop_after_research and result.package.ready else "incomplete")
            return report
        except (ValueError, OSError, ResearchRuntimeError) as exc:
            status = ("interrupted-unknown" if ledger.summary().get("blocked") else
                "budget-stop" if isinstance(exc, BudgetExceeded) or "allowance exhausted" in str(exc) else "protocol-failure")
            report = {"schema_version": "aag_section_failure.v1", "section": "at-a-glance",
                "run_id": run_id, "page_id": seed.basis.metadata.id, "status": status,
                "error": str(exc), "complete": False, "whole_guide_approval": False, "human_approval": False}
            run.save("section-report.json", report)
            run.state.transition("incomplete")
            return report
        finally:
            run.sources.close()
