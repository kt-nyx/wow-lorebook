"""One same-evidence writing diagnostic inside an existing research allowance."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
from typing import TYPE_CHECKING, Any, cast

from pipeline.common.page_catalog import PageLink
from pipeline.research import prompts
from pipeline.research.models import (
    BoundaryCheckPayload,
    EditorialDraftPayload,
    PageBriefPayload,
    SourceReviewPayload,
    compute_completeness,
    validate_review_submission,
    validate_source_review,
)
from pipeline.research.packets import editor_review_view, referenced_evidence
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import ResearchRuntimeError, atomic_bytes, digest

if TYPE_CHECKING:
    from pipeline.research.stage import _Run

_DIRECT_WRITE = """Write the whole guide directly from the supplied original passages,
registered metadata and independent boundary. No author's brief or prior conversation
is provided. Choose the substantial explanations yourself. Explain the place's identity,
current actors/means/motives/stakes and the safe public history that shaped them. Keep
scoped early roles while withholding specifically later outcomes. Avoid generic rosters,
repetition and unsupported motives. Follow the common in-world prose policy.

Use the supplied page_slots: exactly one identity and one present, plus useful optional
history/activity/cards. A history unit needs a visible title; identity/present titles are
null. Prose units (identity, present, history, activity) must have target_ref_or_null=null;
the subject page ID is not a card target. Card names come from supplied registered targets; uncertain card types remain in
legal prose. Cite only the exact supplied evidence handles. Every unit's account_keys
must be [] because no author account IDs are available. Set writer_gaps=[]; do not invent
IDs for missing accounts. A fresh editor will independently assess the resulting guide.
"""


def _costs(run: _Run, page_id: str) -> dict[str, Any]:
    """Separate reuse of paid research from the direct writer's standalone cost."""
    groups = {
        "shared_source_research": {f"{page_id}-research"},
        "shared_boundary": {f"{page_id}-boundary"},
        "main_writing": {f"{page_id}-writer"},
        "main_review": {f"{page_id}-review"},
        "direct_writing": {f"{page_id}-direct-writer"},
        "direct_review": {f"{page_id}-direct-review"},
    }
    summary = run.ledger.summary()
    operations = summary["operations"]
    result: dict[str, Any] = {}
    for name, roles in groups.items():
        selected = [op for op in operations if op["run"] == run.run_id and op["role"] in roles]
        result[name] = {
            "calls": len(selected),
            "input_tokens": sum(op.get("input_tokens") or 0 for op in selected),
            "output_tokens": sum(op.get("output_tokens") or 0 for op in selected),
            "cached_tokens": sum(op.get("cached_tokens") or 0 for op in selected),
            "unsettled_reserved_tokens": sum(op["reserved_tokens"] for op in selected if op.get("input_tokens") is None),
            "operation_ids": [op["id"] for op in selected],
        }
    result["saved_capture_acquisition"] = {
        "status": "not_measured_in_this_run",
        "reason": "Existing captured sources were reused; their historical acquisition cost is not invented.",
    }
    result["cost_basis"] = (
        "Codex subscription usage. Reported tokens and calls; actual credit debits are unavailable."
    )
    result["shared_run_id"] = run.run_id
    result["new_allowance_created"] = False
    return result


def _initial_main(run: _Run, page_id: str) -> dict[str, Any]:
    """Reference the comparable first draft/editor result separately from repair."""
    result: dict[str, Any] = {"status": "unavailable", "complete": None}
    for name in ("projection-0", "review-0"):
        relative = f"editorial/{page_id}/{name}.json"
        path = run.directory / relative
        if not path.is_file():
            continue
        raw = path.read_bytes()
        fingerprint = sha256(raw).hexdigest()
        if run.manifest["artifacts"].get(relative) != fingerprint:
            raise ResearchRuntimeError("Main initial comparison artifact changed")
        artifact = json.loads(raw)
        result[name] = {"path": relative, "sha256": fingerprint}
        if name == "projection-0":
            result.update(
                status="available",
                complete=artifact.get("complete"),
                blockers=artifact.get("blockers", []),
                display_digest=artifact.get("display_digest"),
            )
        else:
            result["initial_review_disposition"] = artifact.get("payload", {}).get("disposition")
    return result


def run_direct_comparison(
    run: _Run,
    *,
    metadata: PageMetadata,
    writer_packet: dict[str, Any],
    brief: PageBriefPayload,
    boundary: BoundaryCheckPayload,
    targets: dict[str, dict[str, Any]],
    evidence_ids: set[str],
    main_page: dict[str, Any],
    main_complete: bool,
    brief_artifact_relative: str | None = None,
) -> dict[str, Any]:
    """Write once and freshly review, without promoting the main route.

    The caller must freeze comparison roles/limits and protect review funds in
    this same run before research starts. This function never attaches a run,
    creates a ledger, imports a prior charge or changes an allowance.
    """
    # Local import avoids an import cycle when stage invokes this optional arm.
    from pipeline.research.stage import (
        _error,
        _format_projection,
        _offered,
        _packet_with_sources,
    )

    page_id = metadata.id
    prefix = f"comparisons/{page_id}"
    brief_relative = brief_artifact_relative or f"editorial/{page_id}/reconciled-brief.json"
    if brief_relative not in run.manifest["artifacts"]:
        raise ResearchRuntimeError("Comparison brief must be a retained run artifact")
    brief_path = run.directory / brief_relative
    brief_bytes = brief_path.read_bytes()
    brief_hash = sha256(brief_bytes).hexdigest()
    if run.manifest["artifacts"][brief_relative] != brief_hash:
        raise ResearchRuntimeError("Comparison brief artifact changed")
    brief_artifact = json.loads(brief_bytes)
    brief_payload = brief_artifact["payload"]
    if brief_payload.get("brief", brief_payload) != brief.model_dump(mode="json"):
        raise ResearchRuntimeError("Comparison brief differs from its retained artifact")
    brief_header = brief_artifact["header"]["input_hashes"]
    if brief_header["source_view"] != run.library.view_digest or brief_header[
        "boundary_check"
    ] != digest(boundary.model_dump(mode="json")):
        raise ResearchRuntimeError("Comparison brief source/boundary binding is not current")
    if writer_packet.get("brief") != brief.model_dump(mode="json"):
        raise ResearchRuntimeError("Comparison brief differs from the actual main writer packet")
    roles = (f"{page_id}-direct-writer", f"{page_id}-direct-review")
    if any(role not in run.state.data["limits"] for role in roles):
        raise ResearchRuntimeError("Direct comparison roles must be frozen before the run starts")
    packet = deepcopy(writer_packet)
    packet.pop("brief", None)
    if any(
        key in packet
        for key in (
            "history",
            "author_history",
            "research_notes",
            "provisional_notes",
            "previous_draft",
            "source_review",
        )
    ):
        raise ResearchRuntimeError(
            "Direct writer packet contains author history outside the removed brief"
        )
    offered, _, _ = _offered(packet)
    if not offered.issubset(evidence_ids):
        raise ResearchRuntimeError(
            "Direct packet contains evidence outside the saved main writer view"
        )
    saved_writer = run.directory / f"editorial/{page_id}/writer-packet.json"
    if saved_writer.is_file():
        original = json.loads(saved_writer.read_text(encoding="utf-8"))
        if original["packet_digest"] != digest(writer_packet):
            raise ResearchRuntimeError(
                "Direct comparison does not match the frozen main writer packet"
            )
    run.save(
        f"{prefix}/writer-packet.json",
        {
            "packet": packet,
            "packet_digest": digest(packet),
            "main_writer_packet_digest": digest(writer_packet),
            "removed_keys": ["brief"],
            "prior_author_history": False,
            "offered_evidence_ids": sorted(offered),
            "source_view_digest": run.library.view_digest,
        },
    )
    result: dict[str, Any] = {
        "schema_version": "research_direct_comparison.v1",
        "backend": run.manifest.get("frozen", {}).get("client", {}).get("backend", "codex_subscription"),
        "page_id": page_id,
        "diagnostic_only": True,
        "human_approval": False,
        "comparison_kind": "same-source-packet writing/editing; not discovery transfer",
        "main_complete": main_complete,
        "brief_artifact": {"path": brief_relative, "sha256": brief_hash},
        "main_initial": _initial_main(run, page_id),
        "matched_authoring_comparison": "Main initial draft/editor versus direct initial draft/editor; inspect the referenced pages and evidence, not complete flags alone.",
        "main_final_comparison": "Descriptive final outcome only: main may include repairs unavailable to this direct diagnostic. Final complete flags do not isolate authoring/planning benefit.",
        "main_page_digest": digest(main_page),
        "writer_packet_digest": digest(packet),
        "main_writer_packet_digest": digest(writer_packet),
        "source_view_digest": run.library.view_digest,
        "limits": {
            "direct_writer_turns": 2,
            "direct_editor_turns": run.config.review_turns,
            "direct_repairs": 0,
            "main_repair_ceiling": run.config.max_revisits,
        },
        "comparison_limit": "Initial direct draft plus fresh editor; no direct repair loop. Main-route repairs and reviewer source extensions are reported separately.",
        "offered_evidence_ids": sorted(offered),
        "status": "incomplete",
        "complete": False,
        "blockers": [],
    }
    try:
        draft_phase = run.phase(
            page_id,
            "direct-draft",
            roles[0],
            EditorialDraftPayload,
            _DIRECT_WRITE,
            packet,
            terminal="submit_draft",
            max_turns=2,
            source_tools=False,
            prior_history=None,
        )
        draft = cast(EditorialDraftPayload, draft_phase.payload)
        if any(unit.account_keys for unit in draft.units) or draft.writer_gaps:
            raise ValueError(
                "Direct draft must use empty account keys and gaps; no author account IDs were offered"
            )
        run.save(f"{prefix}/draft.json", draft.model_dump(mode="json"))
        projection = run.project(metadata, draft, draft_phase.offered, targets)
        run.save(f"{prefix}/draft-page.json", projection.page)
        run.save(
            f"{prefix}/projection.json",
            {
                "display": projection.display,
                "text_units": [asdict(text) for text in projection.text_units],
                "unit_to_projection": projection.unit_to_projection,
            },
        )
        formatted = _format_projection(projection.display).encode()
        formatted_path = run.directory / prefix / "formatted.md"
        if formatted_path.is_file() and formatted_path.read_bytes() != formatted:
            raise ResearchRuntimeError("Saved direct formatted projection changed")
        atomic_bytes(formatted_path, formatted)
        run.manifest["artifacts"][f"{prefix}/formatted.md"] = sha256(formatted).hexdigest()
        result.update(
            draft_digest=digest(draft.model_dump(mode="json")),
            page=f"{prefix}/draft-page.json",
            projection=f"{prefix}/projection.json",
            formatted=f"{prefix}/formatted.md",
        )
        editor_view = editor_review_view(
            subject=packet["subject"], brief=brief, boundary=boundary, draft=draft,
            text_units=projection.text_units, registry_targets=packet.get("registry_targets"))
        review_packet = {
            **_packet_with_sources({**packet, **editor_view}, run.library, draft_phase.offered,
                                   required_ids=referenced_evidence(draft, editor_view)),
            "draft_accounts": [
                {"key": unit.key, "slot": unit.slot, "account_keys": []} for unit in draft.units
            ],
        }
        review_phase = run.phase(
            page_id,
            "direct-review",
            roles[1],
            SourceReviewPayload,
            prompts.REVIEW,
            review_packet,
            terminal="submit_review",
            max_turns=min(3, run.config.review_turns),
            source_tools=True,
            prior_history=None,
            invalid_terminal_extra_turns=1 if run.config.review_turns > 3 else 0,
            semantic_validator=lambda value, offered: validate_review_submission(
                cast(SourceReviewPayload, value), text_units=projection.text_units,
                brief=brief, boundary=boundary, evidence_ids=offered),
        )
        review = cast(SourceReviewPayload, review_phase.payload)
        assessment = validate_source_review(
            review,
            text_units=projection.text_units,
            brief=brief,
            boundary=boundary,
            evidence_ids=review_phase.offered,
        )
        checked = None
        if not assessment.blockers:
            reviewed: dict[str, list[str]] = {text.id: [] for text in projection.text_units}
            for assertion in review.assertions:
                reviewed[assertion.text_unit_id].extend(assertion.evidence_ids)
            checked = run.project(metadata, draft, review_phase.offered, targets, reviewed)
            if digest(checked.display) != digest(projection.display):
                raise ValueError("Direct final evidence overlay changed the reviewed display")
        expected_links = {
            link for link in run.catalog.required_internal_links if link.zone_id == page_id
        }
        observed_links = {
            PageLink(page_id, link["target_id"])
            for link in (checked or projection).display.get("instance_links", [])
            if "target_id" in link
        }
        frozen = run.integrity_current()
        brief_current = sha256(brief_path.read_bytes()).hexdigest() == brief_hash
        outcome = compute_completeness(
            brief=brief,
            boundary=boundary,
            draft=draft,
            review=review,
            text_units=projection.text_units,
            evidence_ids=review_phase.offered,
            boundary_current=frozen
            and brief_current
            and brief_header["source_view"] == run.library.view_digest,
            boundary_reconciled=brief_current
            and brief_header["boundary_check"] == digest(boundary.model_dump(mode="json")),
            host_checks_passed=bool(checked) and expected_links == observed_links and frozen,
            prior_evidence_ids=evidence_ids,
        )
        final = checked or projection
        run.save(f"{prefix}/page.json", final.page)
        run.save(f"{prefix}/review.json", review.model_dump(mode="json"))
        result.update(
            status="diagnostic_ready" if outcome.complete else "incomplete",
            complete=outcome.complete,
            blockers=list(outcome.blockers),
            draft_digest=digest(draft.model_dump(mode="json")),
            review_digest=digest(review.model_dump(mode="json")),
            page_digest=digest(final.page),
            projection_digest=digest(final.display),
            reviewer_offered_evidence_ids=sorted(review_phase.offered),
            reviewer_additional_evidence_ids=sorted(review_phase.offered - offered),
            page=f"{prefix}/page.json",
            projection=f"{prefix}/projection.json",
            formatted=f"{prefix}/formatted.md",
            review=f"{prefix}/review.json",
        )
    except (ValueError, ResearchRuntimeError) as exc:
        result["blockers"] = [_error(exc)]
    result["costs"] = _costs(run, page_id)
    run.save(f"{prefix}/comparison.json", result)
    return result
