"""One At-a-Glance operation shared by full guides and isolated experiments.

The section result is deliberately separate from whole-guide approval. Saved
research skips research calls explicitly, never silently substitutes for live
discovery, and still uses the same writer and independent section reviews.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pipeline.research.guide_aag_inputs import LoadedAagSeed, source_snapshot
from pipeline.research.runtime import ResearchRuntimeError, digest

LEGACY_AAG_STAGE_PROFILE = "descriptive_aag_stage.v1"
AAG_STAGE_PROFILE = "descriptive_aag_stage.v2"
PLACE_AAG_STAGE_PROFILE = "descriptive_aag_stage.v3"


@dataclass(frozen=True)
class AagStageResult:
    seed: LoadedAagSeed
    package: Any
    brief: Any | None
    caption: Any | None
    review: Any | None
    report: dict[str, Any]

    @property
    def ready(self) -> bool:
        return self.caption is not None and self.caption.ready and self.review is not None and self.review.source_safe


def aag_stage_enabled(run: Any) -> bool:
    """New normal runs opt in; historical replay keeps its frozen profile."""
    return run.manifest["frozen"].get("aag_stage_profile") in {
        PLACE_AAG_STAGE_PROFILE, AAG_STAGE_PROFILE, LEGACY_AAG_STAGE_PROFILE}


def _turns(run: Any, page: str, role: str, name: str, requested: int) -> int:
    remaining = int(run.remaining_before_phase(f"{page}-{role}", f"{page}-{name}"))
    if remaining < 1:
        raise ResearchRuntimeError(f"AAG {role} allowance exhausted before {name}")
    return min(requested, remaining)


def _run_at_a_glance_v1(run: Any, basis: Any, *, seed: LoadedAagSeed,
        checked_package: Any = None, stop_after_research: bool = False,
        reconsider_research: bool = False, research_feedback: Sequence[str] = ()) -> AagStageResult:
    """Run identical stage code regardless of whether a guide body is requested."""
    from pipeline.research.guide_aag_caption import draft_aag_caption
    from pipeline.research.guide_aag_contracts import build_aag_writer_brief
    from pipeline.research.guide_aag_research import research_aag_package
    from pipeline.research.guide_aag_review import review_at_a_glance
    from pipeline.research.guide_descriptive import _frame

    if _frame(basis) != _frame(seed.basis):
        raise ValueError("AAG stage basis differs from the frozen source-ready seed")
    if reconsider_research:
        if checked_package is None or not research_feedback or any(not text.strip() for text in research_feedback):
            raise ValueError("AAG research reconsideration requires an exact checked package and explicit focused feedback")
    elif research_feedback:
        raise ValueError("Research feedback requires explicit research reconsideration")
    qualified_roots = dict(getattr(run, "qualified_artifact_roots", {}))
    if checked_package is not None:
        for origin in checked_package.origins:
            qualified_roots[origin.run_id] = seed.root.identity_path
    if checked_package is None or reconsider_research:
        qualified_roots[run.run_id] = run.directory
    run.qualified_artifact_roots = qualified_roots
    page, prefix = basis.metadata.id, f"editorial/{basis.metadata.id}/aag"
    package = checked_package
    mode = ("saved_research_reconsideration" if reconsider_research else "pinned_saved_research" if package is not None else
        "saved_source_seed_discovery" if seed.value["schema_version"] == "aag_historical_source_seed.v1" else "normal_discovery")
    settings = {"schema_version": "aag_resolved_settings.v1", "profile": LEGACY_AAG_STAGE_PROFILE,
        "seed_sha256": seed.seed_sha256, "input_mode": mode,
        "model": run.client.model, "reasoning_effort": run.client.reasoning_effort,
        "service_tier": run.client.service_tier, "max_input_tokens": run.client.max_input_tokens,
        "max_output_tokens": min(run.config.max_output_tokens, run.client.max_output_tokens)}
    if package is None or reconsider_research:
        research_prefix = "guide-aag-research-reconsider-1" if reconsider_research else "guide-aag-research"
        research_turns = _turns(run, page, "research", research_prefix, run.config.targeted_research_turns)
        check_turns = _turns(run, page, "boundary", research_prefix + "-check", run.config.boundary_check_turns)
        settings["research_max_turns"] = research_turns
        settings["research_check_max_turns"] = check_turns
        settings["research_feedback"] = list(research_feedback)
        settings["prior_package_sha256"] = checked_package.package_sha256 if reconsider_research else None
        package = research_aag_package(run, basis, accepted_originals=seed.accepted_originals,
            seed_sha256=seed.seed_sha256, max_turns=research_turns, check_max_turns=check_turns,
            phase_prefix=research_prefix, prior_package=checked_package if reconsider_research else None,
            feedback=research_feedback, semantic_version=2)
    elif package.seed_sha256 != seed.seed_sha256:
        raise ValueError("Pinned AAG package belongs to a different source seed")
    run.save(prefix + "-research-package.json", package.model_dump(mode="json"))
    brief = build_aag_writer_brief(package, library=run.library) if package.ready else None
    if brief is not None:
        run.save(prefix + "-writer-brief.json", brief.model_dump(mode="json"))
    snapshot = source_snapshot(run)
    run.save(prefix + "-research-source-snapshot.json", snapshot)
    transport = {"schema_version": "aag_checked_package_transport.v1", "producer_root": str(run.directory.resolve()),
        "research_producer_root": str(seed.root.identity_path) if checked_package is not None and not reconsider_research else str(run.directory.resolve()),
        "seed_path": str(seed.path.resolve()), "source_snapshot_path": prefix + "-research-source-snapshot.json",
        "store_path": str(run.sources.store.root.resolve()), "package": package.model_dump(mode="json"),
        "brief": brief.model_dump(mode="json") if brief is not None else None}
    run.save(prefix + "-checked-package.json", transport)
    report = {"schema_version": "aag_section_result.v1", "section": "at-a-glance", "page_id": page,
        "profile": LEGACY_AAG_STAGE_PROFILE, "input_mode": mode, "seed_sha256": seed.seed_sha256,
        "prior_package_sha256": checked_package.package_sha256 if reconsider_research else None,
        "research_feedback": list(research_feedback), "research_reconsideration_attempts": int(reconsider_research),
        "package_sha256": package.package_sha256, "brief_sha256": brief.brief_sha256 if brief is not None else None,
        "research_package": prefix + "-research-package.json", "writer_brief": prefix + "-writer-brief.json" if brief else None,
        "checked_package": prefix + "-checked-package.json", "caption": None, "review": None,
        "status": "research-ready" if package.ready else "source-gap", "complete": False,
        "section_pass": False, "whole_guide_approval": False, "human_approval": False}
    if brief is None or stop_after_research:
        run.save(prefix + "-resolved-settings.json", settings)
        run.save(prefix + "-section-result.json", report)
        return AagStageResult(seed, package, brief, None, None, report)
    writer_turns = _turns(run, page, "writer", "guide-aag-caption", 2)
    settings["writer_max_turns"] = writer_turns
    caption = draft_aag_caption(run, package=package, brief=brief, max_turns=writer_turns)
    run.save(prefix + "-prepared-caption.json", caption.model_dump(mode="json"))
    report["caption"] = prefix + "-prepared-caption.json"
    report["status"] = "caption-generated" if caption.ready else "source-gap"
    review = None
    if caption.ready:
        review_turns = _turns(run, page, "review", "aag-review-source", run.config.review_check_turns)
        settings["review_max_turns"] = review_turns
        review = review_at_a_glance(run, caption=caption, package=package, brief=brief, max_turns=review_turns)
        run.save(prefix + "-section-review.json", review.model_dump(mode="json"))
        report.update(review=prefix + "-section-review.json", status={"pass": "section-pass",
            "revise": "quality-revise", "blocked": "source-gap"}[review.status], section_pass=review.passed,
            complete=review.passed)
    text = caption.result.text or ""
    run.save_exact(prefix + "-readable.txt", (text + "\n").encode("utf-8"))
    run.save(prefix + "-resolved-settings.json", settings)
    run.save(prefix + "-section-result.json", report)
    return AagStageResult(seed, package, brief, caption, review, report)


def _correction_request(package: Any, caption: Any, review: Any) -> tuple[str, list[str]] | None:
    """Route an observed defect, never an expected pilot answer or taste alone."""
    if not package.ready:
        feedback = [g.explanation for g in package.writer_gaps if g.material]
        return "research", feedback or ["No approved usable descriptive selection remains; establish an honest applicable basis."]
    if caption is None:
        return None
    if not caption.ready:
        material = [g.explanation for g in caption.result.writer_gaps if g.material]
        return ("research", material) if material else ("writing", [
            "Use the available approved descriptive material for an honest compact caption; retain a concrete evidence gap if none is possible."])
    if review is None or review.passed:
        return None
    gates = [g for g in review.source_review.payload.gates if g.state != "pass"]
    owner = "research" if any(getattr(g, "correction_owner", None) == "research" for g in gates) else "writing"
    feedback = [g.correction or g.explanation for g in gates]
    style = review.style_review.payload
    if style.description_focus.state != "pass":
        feedback.append(style.description_focus.correction or style.description_focus.explanation)
    for score in (style.descriptive_impression, style.flow_economy):
        if score.score < 4:
            feedback.append(score.explanation)
    excluded = getattr(package, "excluded_selected_keys", ())
    if review.source_safe and style.descriptive_impression.score < 4 and excluded:
        owner = "research"
        feedback.append("Some explicitly selected descriptive material was excluded by the source check. "
            "Reassess whether narrowing or reselecting safe, useful material can address the weak descriptive impression. "
            "Preserve the exact safety rejection; do not restore unsafe claims or require the lost feature.")
        decisions = {decision.note_key: decision for decision in package.assessment.decisions}
        feedback.extend(decisions[key].model_dump_json() for key in excluded
            if decisions[key].decision == "reject")
    return owner, feedback


def _run_at_a_glance_v2(run: Any, basis: Any, *, seed: LoadedAagSeed,
        checked_package: Any = None, stop_after_research: bool = False,
        reconsider_research: bool = False, research_feedback: Sequence[str] = ()) -> AagStageResult:
    """A visible initial attempt and at most one owned replacement, shared by callers."""
    if run.manifest["frozen"].get("aag_stage_profile") != AAG_STAGE_PROFILE:
        return _run_at_a_glance_v1(run, basis, seed=seed, checked_package=checked_package,
            stop_after_research=stop_after_research, reconsider_research=reconsider_research,
            research_feedback=research_feedback)
    from pipeline.research.guide_aag_caption import draft_aag_caption
    from pipeline.research.guide_aag_contracts import build_aag_writer_brief
    from pipeline.research.guide_aag_research import (
        research_aag_package,
        research_package_correction_used,
    )
    from pipeline.research.guide_aag_review import review_at_a_glance
    from pipeline.research.guide_descriptive import _frame

    if _frame(basis) != _frame(seed.basis):
        raise ValueError("AAG stage basis differs from the frozen source-ready seed")
    if reconsider_research and (checked_package is None or not research_feedback or any(not s.strip() for s in research_feedback)):
        raise ValueError("AAG research reconsideration requires an exact checked package and explicit focused feedback")
    if not reconsider_research and research_feedback:
        raise ValueError("Research feedback requires explicit research reconsideration")
    roots = dict(getattr(run, "qualified_artifact_roots", {}))
    roots[run.run_id] = run.directory
    if checked_package is not None:
        if checked_package.seed_sha256 != seed.seed_sha256:
            raise ValueError("Pinned AAG package belongs to a different source seed")
        for origin in checked_package.origins:
            roots.setdefault(origin.run_id, seed.root.identity_path)
    run.qualified_artifact_roots = roots
    consumed = bool(getattr(run, "aag_import_correction_used", False))
    if checked_package is not None:
        from pipeline.research.guide_correction_inputs import _Root

        origin = checked_package.origins[0]
        consumed |= research_package_correction_used(checked_package, library=run.library,
            root=_Root(origin.run_id, roots[origin.run_id]))
    if reconsider_research and consumed:
        raise ValueError("AAG imported attempt already consumed its one correction")
    page, prefix = basis.metadata.id, f"editorial/{basis.metadata.id}/aag"
    style_advisory = bool(getattr(run, "aag_style_review_advisory", False))
    mode = ("saved_research_reconsideration" if reconsider_research else "pinned_saved_research" if checked_package is not None else
        "saved_source_seed_discovery" if seed.value["schema_version"] == "aag_historical_source_seed.v1" else "normal_discovery")
    settings = {"schema_version": "aag_resolved_settings.v2", "profile": AAG_STAGE_PROFILE,
        "seed_sha256": seed.seed_sha256, "input_mode": mode, "model": run.client.model,
        "reasoning_effort": run.client.reasoning_effort, "service_tier": run.client.service_tier,
        "max_input_tokens": run.client.max_input_tokens,
        "max_output_tokens": min(run.config.max_output_tokens, run.client.max_output_tokens),
        "style_review_advisory": style_advisory, "attempts": []}
    attempts: list[dict[str, Any]] = []
    package, brief, caption, review = checked_package, None, None, None
    replacement_owner = "research" if reconsider_research else None
    feedback = list(research_feedback)
    consumed |= reconsider_research
    for index in range(2):
        attempt_prefix = prefix + f"-attempt-{index}"
        research_phase = (f"guide-aag-reconsider-{index}-research" if reconsider_research else
            f"guide-aag-attempt-{index}-research")
        writer_phase = f"guide-aag-attempt-{index}-caption"
        review_phase = f"aag-attempt-{index}-review"
        limits: dict[str, Any] = {"attempt": index}
        prior_caption = caption
        if package is None or replacement_owner == "research":
            research_turns = _turns(run, page, "research", research_phase, run.config.targeted_research_turns)
            check_turns = _turns(run, page, "boundary", research_phase + "-check", run.config.boundary_check_turns)
            limits.update(research_max_turns=research_turns, research_check_max_turns=check_turns)
            package = research_aag_package(run, basis, accepted_originals=seed.accepted_originals,
                seed_sha256=seed.seed_sha256, max_turns=research_turns, check_max_turns=check_turns,
                phase_prefix=research_phase, prior_package=package if replacement_owner == "research" else None,
                feedback=feedback if replacement_owner == "research" else (), semantic_version=3,
                image_assets=getattr(run, "aag_image_assets", getattr(package, "image_assets", ())),
                image_applicabilities=getattr(run, "aag_image_applicabilities", getattr(package, "image_applicabilities", ())))
        brief = build_aag_writer_brief(package, library=run.library) if package.ready else None
        caption, review = None, None
        run.save(attempt_prefix + "-research-package.json", package.model_dump(mode="json"))
        if brief is not None:
            run.save(attempt_prefix + "-writer-brief.json", brief.model_dump(mode="json"))
        if brief is not None and not stop_after_research:
            writer_turns = _turns(run, page, "writer", writer_phase, 2)
            limits["writer_max_turns"] = writer_turns
            kwargs = {"previous": prior_caption, "feedback": feedback} if replacement_owner == "writing" else {}
            caption = draft_aag_caption(run, package=package, brief=brief, max_turns=writer_turns,
                phase_prefix=writer_phase, **kwargs)
            run.save(attempt_prefix + "-prepared-caption.json", caption.model_dump(mode="json"))
            run.save_exact(attempt_prefix + "-readable.txt", ((caption.result.text or "") + "\n").encode("utf-8"))
            if caption.ready:
                turns = _turns(run, page, "review", review_phase + "-source", run.config.review_check_turns)
                limits["review_max_turns"] = turns
                review = review_at_a_glance(run, caption=caption, package=package, brief=brief,
                    max_turns=turns, name_prefix=review_phase)
                run.save(attempt_prefix + "-section-review.json", review.model_dump(mode="json"))
        settings["attempts"].append(limits)
        row = {"attempt": index, "owner": replacement_owner, "feedback": feedback,
            "package_sha256": package.package_sha256, "brief_sha256": brief.brief_sha256 if brief else None,
            "caption_component_sha256": caption.component_sha256 if caption else None,
            "review_sha256": review.review_sha256 if review else None,
            "research_package": attempt_prefix + "-research-package.json",
            "writer_brief": attempt_prefix + "-writer-brief.json" if brief else None,
            "caption": attempt_prefix + "-prepared-caption.json" if caption else None,
            "review": attempt_prefix + "-section-review.json" if review else None}
        attempts.append(row)
        run.save(attempt_prefix + "-result.json", row)
        attempt_lineage = {"schema_version": "aag_correction_lineage.v1", "used": int(consumed),
            "owner": ("writer" if replacement_owner == "writing" else replacement_owner or
                (getattr(run, "aag_import_correction_owner", None) or "research")) if consumed else None,
            "attempts": list(attempts), "package_sha256": package.package_sha256,
            "brief_sha256": brief.brief_sha256 if brief else None}
        attempt_lineage_path = attempt_prefix + "-correction-lineage.json"
        run.save(attempt_lineage_path, attempt_lineage)
        attempt_snapshot = attempt_prefix + "-research-source-snapshot.json"
        run.save(attempt_snapshot, source_snapshot(run))
        run.save(attempt_prefix + "-checked-package.json", {
            "schema_version": "aag_checked_package_transport.v1", "producer_root": str(run.directory.resolve()),
            "research_producer_root": str(roots[package.origins[0].run_id]), "seed_path": str(seed.path.resolve()),
            "source_snapshot_path": attempt_snapshot, "store_path": str(run.sources.store.root.resolve()),
            "package": package.model_dump(mode="json"), "brief": brief.model_dump(mode="json") if brief else None,
            "correction_lineage": {"attempt_record_path": attempt_lineage_path,
                "attempt_record_sha256": digest(attempt_lineage)}})
        decision = None if stop_after_research else _correction_request(package, caption, review)
        if style_advisory and review is not None and review.source_safe:
            decision = None  # Keep the visible quality finding; source defects still route normally.
        if decision is None or consumed or index == 1:
            break
        replacement_owner, feedback = decision
        consumed = True
    snapshot_path = prefix + "-research-source-snapshot.json"
    run.save(snapshot_path, source_snapshot(run))
    lineage = {"schema_version": "aag_correction_lineage.v1", "used": int(consumed),
        "owner": ("writer" if replacement_owner == "writing" else replacement_owner or
            (getattr(run, "aag_import_correction_owner", None) or "research")) if consumed else None, "attempts": attempts,
        "package_sha256": package.package_sha256, "brief_sha256": brief.brief_sha256 if brief else None}
    lineage_path = prefix + "-correction-lineage.json"
    run.save(lineage_path, lineage)
    transport = {"schema_version": "aag_checked_package_transport.v1", "producer_root": str(run.directory.resolve()),
        "research_producer_root": str(roots[package.origins[0].run_id]), "seed_path": str(seed.path.resolve()),
        "source_snapshot_path": snapshot_path, "store_path": str(run.sources.store.root.resolve()),
        "package": package.model_dump(mode="json"), "brief": brief.model_dump(mode="json") if brief else None,
        "correction_lineage": {"attempt_record_path": lineage_path, "attempt_record_sha256": digest(lineage)}}
    # Canonical aliases are explicitly the final attempt. Immutable attempt files
    # and unique native phase paths above retain every predecessor and its grades.
    run.save(prefix + "-research-package.json", package.model_dump(mode="json"))
    if brief:
        run.save(prefix + "-writer-brief.json", brief.model_dump(mode="json"))
    if caption:
        run.save(prefix + "-prepared-caption.json", caption.model_dump(mode="json"))
        run.save_exact(prefix + "-readable.txt", ((caption.result.text or "") + "\n").encode("utf-8"))
    if review:
        run.save(prefix + "-section-review.json", review.model_dump(mode="json"))
    run.save(prefix + "-checked-package.json", transport)
    status = ("research-ready" if package.ready else "source-gap") if stop_after_research else (
        {"pass": "section-pass", "revise": "quality-revise", "blocked": "source-gap"}[review.status] if review else "source-gap")
    report = {"schema_version": "aag_section_result.v2", "section": "at-a-glance", "page_id": page,
        "profile": AAG_STAGE_PROFILE, "input_mode": mode, "seed_sha256": seed.seed_sha256,
        "prior_package_sha256": checked_package.package_sha256 if checked_package else None,
        "research_feedback": list(research_feedback), "research_reconsideration_attempts": int(reconsider_research),
        "package_sha256": package.package_sha256, "brief_sha256": brief.brief_sha256 if brief else None,
        "research_package": prefix + "-research-package.json", "writer_brief": prefix + "-writer-brief.json" if brief else None,
        "checked_package": prefix + "-checked-package.json", "caption": prefix + "-prepared-caption.json" if caption else None,
        "review": prefix + "-section-review.json" if review else None,
        "attempts": attempts, "correction_used": consumed, "correction_lineage": lineage_path,
        "style_review_advisory": style_advisory,
        "unresolved_correction": _correction_request(package, caption, review) if not stop_after_research else None,
        "status": status, "complete": bool(review and review.passed), "section_pass": bool(review and review.passed),
        "source_safe": bool(review and review.source_safe), "preview_available": bool(caption and caption.result.text),
        "whole_guide_approval": False, "human_approval": False}
    run.save(prefix + "-resolved-settings.json", settings)
    run.save(prefix + "-section-result.json", report)
    return AagStageResult(seed, package, brief, caption, review, report)


def _place_correction_request(package: Any, caption: Any, review: Any) -> tuple[str, list[str]] | None:
    """Use the new explicit research/description judgments, not score proxies."""
    if not package.ready:
        feedback = [g.explanation for g in package.writer_gaps if g.material]
        return "research", feedback or ["Establish a supported descriptive understanding of this place."]
    if not getattr(package, "adequate", False):
        return "research", [package.assessment.adequacy_reason]
    if caption is None:
        return None
    if not caption.ready:
        gaps = [g.explanation for g in caption.result.writer_gaps if g.material]
        return ("research", gaps) if gaps else ("writing", [
            "Express the approved place understanding as a brief supported description."])
    if review is None or review.passed:
        return None
    source = review.source_review.payload
    defects = [gate for gate in source.gates if gate.state != "pass"]
    adequacy = source.descriptive_adequacy
    if adequacy.state != "pass":
        defects.append(adequacy)
    owner = "research" if any(d.correction_owner == "research" for d in defects) else "writing"
    feedback = [d.correction or d.explanation for d in defects]
    style = review.style_review.payload
    if style.description_focus.state != "pass":
        feedback.append(style.description_focus.correction or style.description_focus.explanation)
    for score in (style.descriptive_impression, style.flow_economy):
        if score.score < 4:
            feedback.append(score.explanation)
    return owner, feedback or ["Improve the actual picture conveyed by the caption using its approved understanding."]


def _run_place_at_a_glance(run: Any, basis: Any, *, seed: LoadedAagSeed,
        checked_package: Any = None, stop_after_research: bool = False,
        reconsider_research: bool = False, research_feedback: Sequence[str] = ()) -> AagStageResult:
    """A reusable place account, followed by at most two owned replacements."""
    from pipeline.research.guide_aag_caption import draft_aag_caption
    from pipeline.research.guide_aag_contracts import build_aag_writer_brief
    from pipeline.research.guide_aag_research import research_aag_package
    from pipeline.research.guide_aag_review import review_at_a_glance
    from pipeline.research.guide_descriptive import _frame

    if _frame(basis) != _frame(seed.basis):
        raise ValueError("AAG stage basis differs from the frozen source-ready seed")
    if checked_package is not None and checked_package.schema_version != "descriptive_research_package.v4":
        raise ValueError("Historical checked AAG research requires its historical stage profile; "
            "use its authenticated source seed to perform new place research.")
    if reconsider_research and (checked_package is None or not research_feedback
            or any(not text.strip() for text in research_feedback)):
        raise ValueError("AAG research reconsideration requires an exact checked package and explicit focused feedback")
    if not reconsider_research and research_feedback:
        raise ValueError("Research feedback requires explicit research reconsideration")
    count = getattr(run, "aag_import_replacements_used", 0)
    owners = list(getattr(run, "aag_import_replacement_owners", ()))
    previous_attempt = getattr(run, "aag_import_lineage_binding", None)
    if (type(count) is not int or not 0 <= count <= 2 or len(owners) != count
            or any(owner not in {"research", "writing"} for owner in owners)):
        raise ValueError("AAG imported replacement count is invalid")
    if reconsider_research and count == 2:
        raise ValueError("AAG imported attempt already consumed its two replacements")
    roots = dict(getattr(run, "qualified_artifact_roots", {}))
    roots[run.run_id] = run.directory
    if checked_package is not None:
        if checked_package.seed_sha256 != seed.seed_sha256:
            raise ValueError("Pinned AAG package belongs to a different source seed")
        for origin in checked_package.origins:
            roots.setdefault(origin.run_id, seed.root.identity_path)
    run.qualified_artifact_roots = roots
    page, prefix = basis.metadata.id, f"editorial/{basis.metadata.id}/aag"
    mode = ("saved_research_reconsideration" if reconsider_research else
        "pinned_saved_research" if checked_package is not None else
        "saved_source_seed_discovery" if seed.value["schema_version"] == "aag_historical_source_seed.v1"
        else "normal_discovery")
    settings = {"schema_version": "aag_resolved_settings.v3", "profile": PLACE_AAG_STAGE_PROFILE,
        "seed_sha256": seed.seed_sha256, "input_mode": mode, "model": run.client.model,
        "reasoning_effort": run.client.reasoning_effort, "service_tier": run.client.service_tier,
        "max_input_tokens": run.client.max_input_tokens,
        "max_output_tokens": min(run.config.max_output_tokens, run.client.max_output_tokens), "attempts": []}
    package, brief, caption, review = checked_package, None, None, None
    attempts: list[dict[str, Any]] = []
    owner = "research" if reconsider_research else None
    feedback = list(research_feedback)
    if owner:
        count += 1
        owners.append(owner)
    # Three local attempts suffice even when the imported component has already
    # used repairs. The durable counter, rather than this loop index, is the cap.
    for index in range(3):
        attempt_prefix = prefix + f"-attempt-{index}"
        research_phase = f"guide-aag-place-attempt-{index}-research"
        writer_phase = f"guide-aag-place-attempt-{index}-caption"
        review_phase = f"aag-place-attempt-{index}-review"
        limits = {"attempt": index}
        prior_caption = caption
        if package is None or owner == "research":
            research_turns = _turns(run, page, "research", research_phase, run.config.targeted_research_turns)
            check_turns = _turns(run, page, "boundary", research_phase + "-check", run.config.boundary_check_turns)
            limits.update(research_max_turns=research_turns, research_check_max_turns=check_turns)
            # Accepted originals authenticate the private safety frame. The new
            # research function does not inject them into its descriptive role.
            package = research_aag_package(run, basis, accepted_originals=seed.accepted_originals,
                seed_sha256=seed.seed_sha256, max_turns=research_turns, check_max_turns=check_turns,
                phase_prefix=research_phase, prior_package=package if owner == "research" else None,
                feedback=feedback if owner == "research" else (), semantic_version=4,
                image_assets=getattr(run, "aag_image_assets", getattr(package, "image_assets", ())),
                image_applicabilities=getattr(run, "aag_image_applicabilities", getattr(package, "image_applicabilities", ())))
        brief = build_aag_writer_brief(package, library=run.library) if package.ready else None
        caption, review = None, None
        run.save(attempt_prefix + "-research-package.json", package.model_dump(mode="json"))
        if brief is not None:
            run.save(attempt_prefix + "-writer-brief.json", brief.model_dump(mode="json"))
        # Export this accepted research boundary before any downstream model
        # call. A writer/review interruption must not require researching again.
        checkpoint = attempt_prefix + "-source-ready"
        checkpoint_row = {"attempt": index, "owner": owner, "feedback": list(feedback),
            "replacements_used": count, "package_sha256": package.package_sha256,
            "brief_sha256": brief.brief_sha256 if brief else None,
            "caption_component_sha256": None, "review_sha256": None,
            "research_package": attempt_prefix + "-research-package.json",
            "writer_brief": attempt_prefix + "-writer-brief.json" if brief else None,
            "caption": None, "review": None}
        checkpoint_lineage = {"schema_version": "aag_correction_lineage.v2", "replacements_used": count,
            "replacement_owners": list(owners), "current_owner": owner, "previous_attempt": previous_attempt,
            "attempts": [*attempts, checkpoint_row], "package_sha256": package.package_sha256,
            "brief_sha256": brief.brief_sha256 if brief else None}
        checkpoint_lineage_path = checkpoint + "-correction-lineage.json"
        checkpoint_snapshot_path = checkpoint + "-research-source-snapshot.json"
        run.save(checkpoint_lineage_path, checkpoint_lineage)
        run.save(checkpoint_snapshot_path, source_snapshot(run))
        run.save(checkpoint + "-checked-package.json", {
            "schema_version": "aag_checked_package_transport.v1", "producer_root": str(run.directory.resolve()),
            "research_producer_root": str(roots[package.origins[0].run_id]), "seed_path": str(seed.path.resolve()),
            "source_snapshot_path": checkpoint_snapshot_path, "store_path": str(run.sources.store.root.resolve()),
            "package": package.model_dump(mode="json"), "brief": brief.model_dump(mode="json") if brief else None,
            "correction_lineage": {"attempt_record_path": checkpoint_lineage_path,
                "attempt_record_sha256": digest(checkpoint_lineage)}})
        if brief is not None and not stop_after_research:
            turns = _turns(run, page, "writer", writer_phase, 2)
            limits["writer_max_turns"] = turns
            guidance = {"previous": prior_caption, "feedback": feedback} if owner == "writing" else {}
            caption = draft_aag_caption(run, package=package, brief=brief, max_turns=turns,
                phase_prefix=writer_phase, **guidance)
            run.save(attempt_prefix + "-prepared-caption.json", caption.model_dump(mode="json"))
            run.save_exact(attempt_prefix + "-readable.txt", ((caption.result.text or "") + "\n").encode("utf-8"))
            if caption.ready:
                turns = _turns(run, page, "review", review_phase + "-style", run.config.review_check_turns)
                limits["review_max_turns"] = turns
                review = review_at_a_glance(run, caption=caption, package=package, brief=brief,
                    max_turns=turns, name_prefix=review_phase)
                run.save(attempt_prefix + "-section-review.json", review.model_dump(mode="json"))
        settings["attempts"].append(limits)
        row = {"attempt": index, "owner": owner, "feedback": list(feedback),
            "replacements_used": count, "package_sha256": package.package_sha256,
            "brief_sha256": brief.brief_sha256 if brief else None,
            "caption_component_sha256": caption.component_sha256 if caption else None,
            "review_sha256": review.review_sha256 if review else None,
            "research_package": attempt_prefix + "-research-package.json",
            "writer_brief": attempt_prefix + "-writer-brief.json" if brief else None,
            "caption": attempt_prefix + "-prepared-caption.json" if caption else None,
            "review": attempt_prefix + "-section-review.json" if review else None}
        attempts.append(row)
        run.save(attempt_prefix + "-result.json", row)
        lineage = {"schema_version": "aag_correction_lineage.v2", "replacements_used": count,
            "replacement_owners": list(owners), "current_owner": owner, "previous_attempt": previous_attempt,
            "attempts": list(attempts), "package_sha256": package.package_sha256,
            "brief_sha256": brief.brief_sha256 if brief else None}
        lineage_path = attempt_prefix + "-correction-lineage.json"
        run.save(lineage_path, lineage)
        snapshot_path = attempt_prefix + "-research-source-snapshot.json"
        run.save(snapshot_path, source_snapshot(run))
        transport = {"schema_version": "aag_checked_package_transport.v1",
            "producer_root": str(run.directory.resolve()), "research_producer_root": str(roots[package.origins[0].run_id]),
            "seed_path": str(seed.path.resolve()), "source_snapshot_path": snapshot_path,
            "store_path": str(run.sources.store.root.resolve()), "package": package.model_dump(mode="json"),
            "brief": brief.model_dump(mode="json") if brief else None,
            "correction_lineage": {"attempt_record_path": lineage_path, "attempt_record_sha256": digest(lineage)}}
        run.save(attempt_prefix + "-checked-package.json", transport)
        previous_attempt = {"producer_root": str(run.directory.resolve()),
            "attempt_record_path": lineage_path, "attempt_record_sha256": digest(lineage)}
        decision = None if stop_after_research else _place_correction_request(package, caption, review)
        if decision is None or count == 2:
            break
        owner, feedback = decision
        count += 1
        owners.append(owner)
    # Final aliases identify the retained attempt; all predecessors stay named.
    run.save(prefix + "-research-package.json", package.model_dump(mode="json"))
    if brief:
        run.save(prefix + "-writer-brief.json", brief.model_dump(mode="json"))
    if caption:
        run.save(prefix + "-prepared-caption.json", caption.model_dump(mode="json"))
        run.save_exact(prefix + "-readable.txt", ((caption.result.text or "") + "\n").encode("utf-8"))
    if review:
        run.save(prefix + "-section-review.json", review.model_dump(mode="json"))
    run.save(prefix + "-correction-lineage.json", lineage)
    run.save(prefix + "-checked-package.json", transport)
    adequate = bool(package.ready and getattr(package, "adequate", False))
    passed = bool(adequate and review and review.passed)
    status = ("research-ready" if adequate else "research-limited" if package.ready else "source-gap") if stop_after_research else (
        "section-pass" if passed else "quality-revise" if review and review.source_safe else "source-gap")
    report = {"schema_version": "aag_section_result.v3", "section": "at-a-glance", "page_id": page,
        "profile": PLACE_AAG_STAGE_PROFILE, "input_mode": mode, "seed_sha256": seed.seed_sha256,
        "prior_package_sha256": checked_package.package_sha256 if checked_package else None,
        "research_feedback": list(research_feedback), "research_reconsideration_attempts": int(reconsider_research),
        "package_sha256": package.package_sha256, "brief_sha256": brief.brief_sha256 if brief else None,
        "research_package": prefix + "-research-package.json", "writer_brief": prefix + "-writer-brief.json" if brief else None,
        "checked_package": prefix + "-checked-package.json", "caption": prefix + "-prepared-caption.json" if caption else None,
        "review": prefix + "-section-review.json" if review else None, "attempts": attempts,
        "replacements_used": count, "replacement_owners": list(owners), "correction_lineage": lineage_path,
        "unresolved_correction": _place_correction_request(package, caption, review) if not stop_after_research else None,
        "research_adequate": adequate, "status": status, "complete": passed, "section_pass": passed,
        "source_safe": bool(review and review.source_safe), "preview_available": bool(caption and caption.result.text),
        "whole_guide_approval": False, "human_approval": False}
    run.save(prefix + "-resolved-settings.json", settings)
    run.save(prefix + "-section-result.json", report)
    return AagStageResult(seed, package, brief, caption, review, report)


def run_at_a_glance(run: Any, basis: Any, *, seed: LoadedAagSeed,
        checked_package: Any = None, stop_after_research: bool = False,
        reconsider_research: bool = False, research_feedback: Sequence[str] = ()) -> AagStageResult:
    """Dispatch by the frozen stage profile; never upgrade historical semantics."""
    if (checked_package is not None and checked_package.schema_version == "descriptive_research_package.v4"
            and run.manifest["frozen"].get("aag_stage_profile") != PLACE_AAG_STAGE_PROFILE):
        raise ValueError("Place research packages require descriptive_aag_stage.v3")
    function = (_run_place_at_a_glance if run.manifest["frozen"].get("aag_stage_profile")
        == PLACE_AAG_STAGE_PROFILE else _run_at_a_glance_v2)
    return function(run, basis, seed=seed, checked_package=checked_package,
        stop_after_research=stop_after_research, reconsider_research=reconsider_research,
        research_feedback=research_feedback)


def validate_aag_for_assembly(prepared: AagStageResult, *, basis: Any, library: Any,
        run: Any = None, current_originals: Any = None) -> None:
    """Reject changed local identity/frame; unrelated entry decisions may evolve."""
    from pipeline.research.guide_aag_caption import validate_aag_caption
    from pipeline.research.guide_aag_contracts import validate_aag_brief, validate_aag_package
    from pipeline.research.guide_aag_review import validate_prepared_aag_review
    from pipeline.research.guide_descriptive import _frame

    if not prepared.ready or prepared.brief is None:
        raise ValueError("AAG has not passed its source and local-spoiler check")
    validate_aag_package(prepared.package, library=library)
    validate_aag_brief(prepared.brief, package=prepared.package, library=library)
    validate_aag_caption(prepared.caption, package=prepared.package, brief=prepared.brief, library=library)
    validate_prepared_aag_review(prepared.review, caption=prepared.caption,
        package=prepared.package, brief=prepared.brief, library=library)
    current, prior = _frame(basis), prepared.package.frame
    # Entry dispositions can add publication constraints without changing the
    # depiction. They require a source-only review, never silent invalidation or
    # rewriting of the writer's already recorded input.
    static = ("subject", "checked_opening", "entry_situation", "entry_basis_evidence_ids")
    if any(current.get(key) != prior.get(key) for key in static):
        raise ValueError("AAG local depiction changed after its source-ready stage")
    old_constraints = prior.get("constraints", [])
    if current.get("constraints", []) != old_constraints:
        if run is None or current_originals is None:
            raise ValueError("AAG safety constraints changed; an explicit source-only compatibility review is required")
        from pipeline.research.guide_aag_review import review_at_a_glance_source
        page = basis.metadata.id
        name = "aag-assembly-" + digest(current)[:12]
        check = review_at_a_glance_source(run, caption=prepared.caption, package=prepared.package,
            brief=prepared.brief, max_turns=_turns(run, page, "review", name + "-source", run.config.review_check_turns),
            name_prefix=name, current_frame=current, current_originals=current_originals,
            **({"reader_review": prepared.review.style_review}
                if prepared.package.schema_version == "descriptive_research_package.v4" else {}))
        run.save(f"editorial/{page}/{name}-compatibility-review.json", check.model_dump(mode="json"))
        if not check.source_safe:
            raise ValueError("AAG does not satisfy the current local source/spoiler restrictions")
