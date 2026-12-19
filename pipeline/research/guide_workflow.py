"""Coordinate the explicit complete-guide preview without changing legacy runs.

Research, entry selection and a chapter plan precede the whole-page writer.
Every saved manuscript is reviewable even if its checks fail. A preview never
implies owner approval, publication, or live-client qualification.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from pydantic import TypeAdapter

from pipeline.addon.guide_v2 import GuideInput, format_guide, project_guide
from pipeline.contracts.guide_v2 import InstanceGuideV2, ViewContext, ZoneGuideV2
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    AuthorDraftPayload,
    GuideSelection,
    Mode,
    PlanProposal,
    PreparedDraft,
    _evidence,
    bind_author_prose,
    cast_field_proofs,
    finalize_bound_links,
    finalize_guide_plan,
    finalize_link_repair,
    link_repair_phase,
    plan_phase,
    prepare_unlinked_draft,
    validate_prose_revision,
    write_phase,
)
from pipeline.research.guide_authoring_artifacts import (
    current_progress,
    native_producer,
    progress_row,
    qualify_output,
    record_partial_output,
    record_review,
    record_saved_output,
    record_stage_failure,
)
from pipeline.research.guide_cast import CharacterFieldProof, validate_cast_publication
from pipeline.research.guide_entries import GuideEntries
from pipeline.research.guide_entry_scope import EntryClaimScopeDecision
from pipeline.research.guide_inventory import _links_in_excerpt
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.guide_prose_repair import (
    prose_revision_fields,
    prose_revision_findings,
    repair_prose_sources,
)
from pipeline.research.guide_research import (
    GuideBasis,
    guide_publication_scope_packet,
    select_guide_sources,
)
from pipeline.research.guide_stories import effective_entry_scope_questions, story_invitations
from pipeline.research.models import Question
from pipeline.research.packets import referenced_evidence
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import (
    ResearchRuntimeError,
    atomic_bytes,
    atomic_json,
    canonical_bytes,
    digest,
    run_lock,
    safe_id,
)
from pipeline.research.wire import expand_source_records


def guide_page_metadata(library: Any, page_id: str) -> PageMetadata:
    """Keep inferred subtype as a lead until current original proof qualifies it.

    The historical library API can derive a single type from any retained
    infobox. That does not establish that the field is current or was read.
    Guide-v2 independently resolves the icon type from offered source context.
    """
    return replace(PageMetadata(**library.metadata(page_id)), instance_type=None)


def authoring_basis_with_entry_dispositions(
    basis: GuideBasis, final_questions: list[Question], *, library: Any, offered_evidence_ids: set[str],
    entries: GuideEntries | None = None, selection: GuideSelection | None = None,
) -> GuideBasis:
    """Give the writer final entry answers without changing checked history/time.

    Earlier research remains intact. Only questions assigned to entry research
    take their final selection dispositions; every original obligation and proof
    survives. The writer and source editor receive the same copied brief.
    """
    deferred = basis.research.questions_for_phase("entries")
    if not deferred and not (entries is not None and entries.entry_scope_applications):
        return basis
    validate_question_continuity(final_questions, deferred)
    final = {question.key: question for question in final_questions}
    for prior in deferred:
        current = final[prior.key]
        if current.status == "resolved":
            if not current.evidence_ids:
                raise ValueError("Resolved entry question requires original evidence: " + current.key)
            _evidence(library, current.evidence_ids, offered_evidence_ids)
    scoped = qualified_entry_publication_scope(basis, final_questions, entries=entries,
        selection=selection, library=library, offered_evidence_ids=offered_evidence_ids)
    scoped_keys = {item["retained_question"]["key"] for item in scoped}
    brief = basis.brief.model_copy(deep=True)
    deferred_keys = {question.key for question in deferred}
    brief.open_questions = [
        final[question.key].model_copy(deep=True) if question.key in deferred_keys else question.model_copy(deep=True)
        for question in basis.brief.open_questions
    ]
    resolved_entry_omissions = {link.omission_subject for link in basis.research.omission_links
        if basis.research.omission_phase(link.omission_subject) == "entries"
        and all(final[key].status == "resolved" or key in scoped_keys for key in link.question_keys)}
    brief.omissions = [item for item in brief.omissions if not (item.essential and item.subject in resolved_entry_omissions)]
    source_packet = dict(basis.source_packet)
    # A prior effective packet is not permission for the current selected page.
    source_packet.pop("publication_scope", None)
    current_scope = guide_publication_scope_packet(basis, offered_evidence_ids=offered_evidence_ids)
    if scoped:
        current_scope = {
            **current_scope,
            "entry_claim_scope_decisions": scoped,
            "entry_scope_note": "Only the qualified public opening is approved. The retained question remains unanswered; "
                "do not assert its prerequisite conjunction or personal readiness. Other entry/map uncertainties remain blocking.",
        }
    if current_scope:
        source_packet["publication_scope"] = current_scope
    return replace(basis, brief=brief, source_packet=source_packet)


def qualified_entry_publication_scope(
    basis: GuideBasis, final_questions: list[Question], *, entries: GuideEntries | None,
    selection: GuideSelection | None, library: Any, offered_evidence_ids: set[str],
) -> list[dict[str, Any]]:
    """Carry an independently scoped opening only after its actual card qualifies.

    An unanswered readiness rule does not become a factual answer. Re-run the
    normal invitation guards and require its exact map-backed card in both the
    entry result and frozen selection before narrowing a linked writing duty.
    """
    if entries is None or not entries.entry_scope_applications:
        return []
    if selection is None or selection.page_id != basis.metadata.id:
        raise ValueError("Entry publication scope requires the actual frozen page selection")
    if entries.story_decisions is None:
        raise ValueError("Entry publication scope requires its retained story decision")
    scoped = effective_entry_scope_questions(entries.entry_scope_applications, owner="selection",
        payload=entries.story_decisions, quests=entries.quests, library=library,
        offered_evidence_ids=offered_evidence_ids, questions=final_questions)
    cards, _ = story_invitations(entries.story_decisions, zone_id=basis.metadata.id, quests=list(entries.quests),
        maps=entries.map_resolutions, entry_scopes=entries.entry_scope_applications, library=library,
        offered_evidence_ids=offered_evidence_ids)
    from pipeline.research.guide_authoring import StorySpec

    final = {question.key: question for question in final_questions}
    result = []
    for application in entries.entry_scope_applications:
        question = application.question
        if question.key not in scoped:
            continue
        if final.get(question.key) != question:
            raise ValueError("Entry publication scope must retain its exact original question")
        packet = application.inputs.packet()
        matching = [card for card in cards if card.entry_ref == packet["quest"]["key"]
                    and card.faction == packet["claim"]["faction"]
                    and card.title == packet["claim"]["title"]
                    and card.call_to_action.text == packet["claim"]["call_to_action"]]
        if len(matching) != 1:
            continue  # A missing/uncertain map never gains authority from this receipt.
        card = matching[0]
        spec = StorySpec.model_validate(card.model_dump(mode="json", exclude={"title", "call_to_action"}))
        if card not in entries.story_cards or spec not in selection.story_invitations:
            continue
        decision = EntryClaimScopeDecision.model_validate_json(application.decision_json)
        linked = {link.omission_subject for link in basis.research.omission_links if question.key in link.question_keys}
        result.append({
            "decision": decision.model_dump(mode="json"),
            "retained_question": question.model_dump(mode="json"),
            "excluded_precision": decision.retained_precision,
            "supported_public_opening": decision.claim.model_dump(mode="json"),
            "original_linked_omissions": [item.model_dump(mode="json") for item in basis.research.brief.omissions
                                           if item.subject in linked],
            "input_sha256": application.inputs.revision_sha256,
            "decision_sha256": digest(decision.model_dump(mode="json")),
            "qualified_card_sha256": digest(card.model_dump(mode="json")),
            "selection_sha256": digest(selection.model_dump(mode="json")),
        })
    return result


def _packet_evidence(packet: dict[str, Any]) -> set[str]:
    rows = packet.get("source_records", [])
    if isinstance(rows, dict):
        rows = expand_source_records(rows)
    return {row["evidence_id"] for row in rows}


def observed_lore_targets(library: Any, evidence_ids: set[str]) -> list[ApprovedLoreTarget]:
    """Make destinations from exact original proofs, never context-only labels."""
    found: dict[str, dict[str, set[str]]] = {}
    for eid in sorted(evidence_ids):
        record = library.record(eid)
        # Research context can help interpret a source without being citable.
        # Only proofs the strict link compiler accepts may contribute targets
        # or aliases; one unused context record must not poison the catalog.
        try:
            _evidence(library, [eid], evidence_ids)
        except ValueError:
            continue
        header = library.documents[record["document_id"]]
        links = [{"url": header["url"], "text": header["name"]}, *_links_in_excerpt(library, record)]
        for link in links:
            url = link.get("url")
            label = link.get("text", link.get("anchor_text", ""))
            if not url or not label:
                continue
            title = unquote(urlsplit(url).path.removeprefix("/wiki/"))
            if ":" in title and title.split(":", 1)[0].casefold() in {
                "template", "category", "file", "image", "help", "user", "talk", "warcraft wiki", "module", "mediawiki",
            }:
                continue
            try:
                ApprovedLoreTarget(id="candidate", wiki_url=url, evidence_ids=[eid])
            except ValueError:
                continue
            entry = found.setdefault(url, {"ids": set(), "labels": set()})
            entry["ids"].add(eid)
            entry["labels"].add(label)
    return [ApprovedLoreTarget(id="lore-" + sha256(url.encode()).hexdigest()[:16], wiki_url=url,
                evidence_ids=sorted(value["ids"]), labels=sorted(value["labels"]))
            for url, value in sorted(found.items())]


def _save_guide_views(run: Any, prepared: PreparedDraft, *, revision: int, unlinked: bool,
                      saved_paths: list[str]) -> dict[str, Any]:
    """Save exact JSON and six separately scoped readable projections.

    Only the generic deliberately revealed filenames link opt-in character
    content. The normal handoff uses the concealed views exclusively.
    """
    page = prepared.page
    page_id = page.zone_id if isinstance(page, ZoneGuideV2) else page.instance_id
    root = f"guides/{page_id}/revision-{revision}"
    if unlinked:
        root += "/unlinked"
    output = root + "/page.json"
    run.save(output, page.model_dump(mode="json"))
    saved_paths.append(output)
    views: dict[str, dict[str, str]] = {}
    for faction in ("Alliance", "Horde", "unknown"):
        for disclosure in ("concealed", "revealed"):
            key = faction.casefold() + "-" + disclosure
            context = ViewContext.model_validate({"faction": faction, "disclosure": disclosure})
            projected = project_guide(page, context)
            relative = root + "/views/" + key
            run.save(relative + ".json", projected)
            saved_paths.append(relative + ".json")
            rendered = format_guide(page, context)
            # Use the same immutable artifact path discipline as run.save.
            path = run.directory / (relative + ".md")
            encoded = rendered.encode("utf-8")
            if path.exists() and path.read_bytes() != encoded:
                raise ValueError("Saved readable view changed")
            atomic_bytes(path, encoded)
            run.manifest["artifacts"][relative + ".md"] = sha256(encoded).hexdigest()
            saved_paths.append(relative + ".md")
            views[key] = {"json": relative + ".json", "formatted": relative + ".md",
                          "sha256": digest(projected)}
    run.save(root + "/prepared-draft.json", prepared.model_dump(mode="json"))
    saved_paths.append(root + "/prepared-draft.json")
    artifacts = {"page": output, "views": views, "page_sha256": prepared.page_sha256,
                 "prepared_draft": root + "/prepared-draft.json"}
    if run.manifest.get("frozen", {}).get("run_id"):
        saved = record_saved_output(run, artifacts, page_id=page_id, revision_key=str(revision))
        artifacts["saved_output"] = saved.model_dump(mode="json")
    return artifacts


def save_guide_views(run: Any, prepared: PreparedDraft, *, revision: int, unlinked: bool = False) -> dict[str, Any]:
    saved_paths: list[str] = []
    try:
        return _save_guide_views(run, prepared, revision=revision, unlinked=unlinked, saved_paths=saved_paths)
    except (OSError, ResearchRuntimeError, ValueError):
        if saved_paths and run.manifest.get("frozen", {}).get("run_id"):
            page_id = getattr(prepared.page, "zone_id", getattr(prepared.page, "instance_id", None))
            assert isinstance(page_id, str)
            record_partial_output(run, page_id=page_id, paths=saved_paths)
        raise


def _guide_review_capacity(run: Any, page_id: str, revision: int, view_count: int) -> tuple[int, int]:
    """Recover this review's replayed calls, reserving one per distinct check."""
    role = f"{page_id}-review"
    prefix = f"{page_id}-guide-review-{revision}"
    remaining = run.remaining_before_phase(role, prefix + "-source")
    remaining += sum(run.phase_attempts(role, f"{prefix}-reader-{index}") for index in range(view_count))
    return int(remaining), 1 + view_count


def guide_authoring_required_sources(basis: GuideBasis, extra_packet: dict[str, Any]) -> set[str]:
    """Name the originals needed by this authoring handoff, not a model's reading."""
    return referenced_evidence(basis.brief, basis.boundary, extra_packet,
        basis.source_packet.get("publication_scope", {}))


def guide_planning_packet(
    basis: GuideBasis, *, library: Any, original_sources: dict[str, Any],
    extra_packet: dict[str, Any], publication_evidence_ids: set[str],
    effective_public_obligations: Any = None,
) -> tuple[dict[str, Any], set[str], set[str]]:
    """Build the real chapter-planner input from explicitly supplied originals.

    Source admission happens before this pure assembly. Keeping it callable
    lets offline qualification exercise the same consumer as normal writing.
    """
    public_brief = basis.brief if effective_public_obligations is None else effective_public_obligations.public_brief
    public_boundary = basis.boundary if effective_public_obligations is None else effective_public_obligations.public_boundary
    packet = {"subject": asdict(basis.metadata), "brief": public_brief.model_dump(mode="json"),
        "independent_boundary": public_boundary.model_dump(mode="json"), **extra_packet, **original_sources}
    if effective_public_obligations is not None:
        packet["effective_public_obligations"] = effective_public_obligations.packet()
    publication_scope = {**basis.source_packet.get("publication_scope", {}),
        **guide_publication_scope_packet(basis, offered_evidence_ids=publication_evidence_ids)}
    if publication_scope:
        packet["publication_scope"] = publication_scope
    packet["approved_lore_targets"] = [target.model_dump(mode="json")
        for target in observed_lore_targets(library, _packet_evidence(packet))]
    essential, accounts = guide_chapter_account_keys(basis, effective_public_obligations=effective_public_obligations)
    packet["required_chapter_account_keys"] = sorted(essential)
    packet["allowed_chapter_account_keys"] = sorted(accounts)
    return packet, essential, accounts


def guide_chapter_account_keys(basis: GuideBasis, *, effective_public_obligations: Any = None) -> tuple[set[str], set[str]]:
    """Route History obligations without turning current facts into chapters.

    Essential information still belongs to the complete guide. A present-only
    or identity-only account is not therefore mandatory History. Unspecified
    placement remains conservative, and independently retained public history
    stays required even when the brief did not assign a matching account.
    The full brief and boundary remain in the planner and source-editor inputs.
    """
    if effective_public_obligations is not None:
        if effective_public_obligations.page_id != basis.metadata.id:
            raise ValueError("Public chapter obligations belong to another guide")
        return set(effective_public_obligations.history_account_keys), set(effective_public_obligations.allowed_account_keys)
    accounts = {account.key for account in basis.brief.accounts}
    essential = {account.key for account in basis.brief.accounts if account.essential
        and (not account.preferred_slots or "history" in account.preferred_slots)}
    safe_history = {item.key for item in basis.boundary.safe_material_to_retain
        if item.essential and item.kind == "public_history"}
    # Retain the previously allowed opening context for a voluntary short bridge;
    # only its automatic placement in mandatory History was incorrect.
    accounts |= {item.key for item in basis.boundary.safe_material_to_retain
        if item.essential and item.kind in {"public_history", "entry_condition"}}
    essential |= safe_history
    return essential, accounts


def public_lore_targets(library: Any, packet: dict[str, Any]) -> list[ApprovedLoreTarget]:
    from pipeline.research.guide_inventory import _url, packet_withheld_public_link_keys

    offered = _packet_evidence(packet)
    blocked = packet_withheld_public_link_keys(packet, library=library, offered_evidence_ids=offered)
    return [target for target in observed_lore_targets(library, offered)
        if not blocked or _url(target.wiki_url)[0] not in blocked]


def guide_writer_packet(
    planning_packet: dict[str, Any], *, library: Any, original_sources: dict[str, Any],
) -> tuple[dict[str, Any], list[ApprovedLoreTarget]]:
    """Supply planner citations as originals, then rebuild the writer's link set."""
    packet = {**planning_packet, **original_sources}
    targets = public_lore_targets(library, packet)
    packet["approved_lore_targets"] = [target.model_dump(mode="json") for target in targets]
    return packet, targets


def writer_assignment_packet(assignment: Any, *, library: Any,
                             original_sources: dict[str, Any]) -> tuple[dict[str, Any], list[ApprovedLoreTarget]]:
    """Build writing from its typed meaning, never the whole planning archive."""
    return guide_writer_packet(assignment.packet(), library=library, original_sources=original_sources)


def validate_authoring_owner_inputs(
    owner_inputs: Any, basis: GuideBasis, selection: GuideSelection, *,
    library: Any, extra_packet: dict[str, Any] | None,
) -> set[str]:
    """Bind authoring/preservation consumers to the exact qualified decisions."""
    from pipeline.research.guide_owner_inputs import authoring_basis_frame

    owner_inputs.validate()
    if owner_inputs.selection != selection or owner_inputs.selection_proposal is None:
        raise ValueError("Authoring selection differs from its verified owner state")
    offered = set(owner_inputs.authorized_original_ids)
    expected_basis = authoring_basis_with_entry_dispositions(owner_inputs.basis,
        owner_inputs.selection_proposal.questions, library=library,
        offered_evidence_ids=offered, entries=owner_inputs.entries, selection=selection)
    if authoring_basis_frame(expected_basis) != authoring_basis_frame(basis):
        raise ValueError("Authoring basis differs from its qualified entry dispositions")
    entries = owner_inputs.entries
    protected_context = {
        "candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
        "selection_proposal": owner_inputs.selection_proposal.model_dump(mode="json"),
        "independent_cast": entries.cast.model_dump(mode="json") if entries.cast else None,
        "story_decisions": entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None,
        "qualified_story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
        "map_resolutions": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()},
    }
    from pipeline.research.guide_role_views import MARKER, verify_role_decision_slot

    for key, value in protected_context.items():
        if key in {"candidate_inventory", "independent_cast"} and value is not None and MARKER in (extra_packet or {}):
            verify_role_decision_slot(extra_packet or {}, (key,), value)
        elif (extra_packet or {}).get(key) != value:
            raise ValueError("Authoring context differs from its verified owner decisions")
    if set((extra_packet or {}).get("child_type_evidence_ids", ())) - offered:
        raise ValueError("Authoring child metadata lacks qualified source authority")
    return offered


def history_revision_scope(
    checkpoint: Any, *, basis: GuideBasis, selection: GuideSelection,
    owner_inputs: Any, planning_inputs: Any, depiction_key: str, library: Any,
) -> tuple[AuthorDraftPayload, frozenset[str], list[Any]]:
    """Authorize style edits from an authenticated manuscript, not invented findings.

    The owner explicitly requests a History revision. Existing qualified inputs
    remain the factual authority; all other prose, metadata and accepted links
    are protected. This grants no content or publication approval.
    """
    from pipeline.research.guide_owner_inputs import VerifiedGuideReviewInputs

    if not isinstance(checkpoint, VerifiedGuideReviewInputs):
        raise ValueError("History style revision requires a qualified manuscript checkpoint")
    checkpoint.validate(basis=basis, selection=selection, depiction_key=depiction_key, library=library)
    if (owner_inputs is None or planning_inputs is None
            or owner_inputs.snapshot_sha256 != checkpoint.owner_inputs.snapshot_sha256
            or planning_inputs._digest != checkpoint.planning_inputs._digest):
        raise ValueError("History style revision differs from its exact owner/planning inputs")
    prior = AuthorDraftPayload.model_validate(checkpoint.raw_author_payload.model_dump(mode="json"))
    allowed = frozenset(f"/history_sections/{index}/body/text"
                        for index, _ in enumerate(prior.page.history_sections))
    assembly = checkpoint.prepared_draft.link_assembly
    effective = list(assembly.assembled_proposals) if assembly is not None else []
    if assembly is None and checkpoint.prepared_draft.page.references:
        raise ValueError("History style revision lacks its accepted effective link inventory")
    return prior, allowed, effective


def validate_history_revision_links(
    draft: AuthorDraftPayload, *, prior: AuthorDraftPayload, allowed_fields: frozenset[str],
    effective_links: list[Any],
) -> None:
    """The style request cannot change old accepted links or unrelated gap notes."""
    def unchanged_links(rows: Any) -> list[bytes]:
        return sorted(canonical_bytes(row.model_dump(mode="json")) for row in rows
                      if row.field_path not in allowed_fields)

    if unchanged_links(draft.lore_links) != unchanged_links(effective_links):
        raise ValueError("History style revision changed an untouched accepted lore link")
    def unchanged_gaps(rows: Any) -> list[bytes]:
        return sorted(canonical_bytes(row.model_dump(mode="json")) for row in rows
                      if row.field_path not in allowed_fields)
    if unchanged_gaps(draft.writer_gaps) != unchanged_gaps(prior.writer_gaps):
        raise ValueError("History style revision changed an untouched writer gap")


def validate_history_revision_display(prepared: PreparedDraft, *, prior: PreparedDraft) -> None:
    """Unchanged sections retain their actual linked text and destinations."""
    before, after = prior.page.model_dump(mode="json"), prepared.page.model_dump(mode="json")
    for value in (before, after):
        value.pop("history_sections")
        value.pop("references")
    if before != after:
        raise ValueError("History style revision changed a displayed field outside History")

    def used(value: Any) -> set[str]:
        if isinstance(value, dict):
            found = {value["reference_id"]} if isinstance(value.get("reference_id"), str) else set()
            return found | set().union(*(used(child) for child in value.values()))
        if isinstance(value, list):
            return set().union(*(used(child) for child in value)) if value else set()
        return set()
    ids = used(before)
    refs_before = {row.id: row.model_dump(mode="json") for row in prior.page.references if row.id in ids}
    refs_after = {row.id: row.model_dump(mode="json") for row in prepared.page.references if row.id in ids}
    if refs_before != refs_after:
        raise ValueError("History style revision changed an untouched displayed reference")


def history_only_review_findings(
    source_findings: Any, readers: Any, *, allowed_fields: frozenset[str], **context: Any,
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """Keep other review findings visible without silently widening style permission."""
    sources = []
    for finding in source_findings:
        mapped = prose_revision_fields(findings=[finding], reader_reviews=(), **context)
        if mapped and mapped <= allowed_fields:
            sources.append(finding)
    selected_readers = []
    for reader in readers:
        accepted = []
        for finding in reader.review.findings:
            one = replace(reader, review=reader.review.model_copy(update={"findings": [finding]}))
            mapped = prose_revision_fields(findings=(), reader_reviews=[one], **context)
            if mapped and mapped <= allowed_fields:
                accepted.append(finding)
        if accepted:
            selected_readers.append(replace(reader, review=reader.review.model_copy(update={"findings": accepted})))
    return tuple(sources), tuple(selected_readers)


def _component_attempt(run: Any, page_id: str, component: str, revision: int,
                       *, start: int = 0) -> tuple[str, int, dict[str, Any] | None]:
    """Advance only a known rejected terminal, keeping its original charge/history.

    Missing failure artifacts mean ordinary unfinished-operation replay. In
    particular, an interrupted or unknown native execution gets no new identity.
    """
    from pipeline.research.guide_owner_inputs import _current_root, authenticated_native_action

    root = _current_root(run)
    role = f"{page_id}-writer"
    base = f"guide-{component}-{revision}"
    terminal = "submit_guide_" + component
    attempt, recovery = start, None
    while True:
        name = base + (f"-attempt-{attempt}" if attempt else "")
        relative = f"editorial/{page_id}/{name}"
        if relative + ".json" in run.manifest["artifacts"] or relative + "-failed.json" not in run.manifest["artifacts"]:
            return name, attempt, recovery
        failure, binding = root.read(relative + "-failed.json", manifested=True)
        if (failure.get("stop_kind") not in {"phase_allowance", "invalid_terminals"}
                or failure.get("terminal") != terminal
                or failure.get("frozen_digest") != run.manifest["frozen_digest"]
                or failure.get("input_digest") != digest({"packet": failure.get("phase_packet"),
                    "prior_history": None, "authorized_registry_corrections": None})
                or not failure.get("last_terminal")):
            return name, attempt, recovery
        prefix = f"{page_id}-{name}-"
        operations = [operation for operation in run.state.data.get("counted_operations", {}).get(role, [])
            if operation.startswith(prefix) and operation[len(prefix):].isdigit()]
        # All actual calls must be settled, rather than inferring completion
        # merely from the last rejected submission in an earlier history prefix.
        if not operations or any((run.ledger.operation(run.run_id, operation) or {}).get("status") != "completed"
                                 for operation in operations):
            return name, attempt, recovery
        last = failure["last_terminal"]
        action, _ = authenticated_native_action(root, last["operation_id"], failure["history"])
        if (last["operation_id"] != operations[-1] or action["name"] != terminal
                or action["arguments"] != last["arguments"]):
            raise ResearchRuntimeError("Component recovery differs from its completed rejected native terminal")
        next_name = f"{base}-attempt-{attempt + 1}"
        next_prefix = f"editorial/{page_id}/{next_name}"
        started = (next_prefix + ".json" in run.manifest["artifacts"]
            or next_prefix + "-failed.json" in run.manifest["artifacts"]
            or run.phase_attempts(role, f"{page_id}-{next_name}") > 0)
        if not started and int(run.state.data["limits"][role]) <= int(run.state.data["counters"].get(role, 0)):
            raise ResearchRuntimeError("Writer allowance exhausted before component recovery")
        attempt += 1
        recovery = {"failed_phase": binding.model_dump(mode="json"), "last_error": failure["last_error"],
            "factual_authority": False, "original_allowance_retained": True}
        run.save(f"editorial/{page_id}/{base}-attempt-{attempt}-recovery.json", recovery)


def _compose_guide(
    run: Any, basis: GuideBasis, selection: GuideSelection, *, depiction_key: str,
    offered_evidence_ids: set[str] | None = None, mode: Mode = "complete_guide",
    extra_packet: dict[str, Any] | None = None, review: bool = True,
    cast: Any = None,
    character_metadata: list[CharacterFieldProof] | None = None,
    owner_inputs: Any = None,
    planning_inputs: Any = None,
    public_selection_feedback: Any = None,
    public_selection_max_pairs: int = 2,
    public_selection_receipt: Any = None,
    planning_turn_limit: int | None = None,
    planning_source_tools: bool | None = None,
    initial_prose_revision: Any = None,
    prose_revision_request: GuideInput | None = None,
    caption_return: Any = None,
    prepared_aag: Any = None,
    initial_history_revision: Any = None,
    history_revision_instruction: str | None = None,
    history_revision_guidance: Mapping[str, Any] | None = None,
    history_experiment_reference: GuideInput | None = None,
) -> dict[str, Any]:
    """Plan, write, save, then review an exact frozen selected-entry snapshot."""
    page_id = selection.page_id
    experiment = None
    if history_experiment_reference is not None:
        from pipeline.research.guide_history_experiment import history_experiment_guidance

        experiment = history_experiment_guidance(history_experiment_reference)
        if experiment["page_id"] != page_id:
            raise ValueError("History experiment requires the same guide identity")
        if initial_history_revision is not None:
            raise ValueError("History experiment cannot also request a half-length History revision")
    style_prior: AuthorDraftPayload | None = None
    history_scope: frozenset[str] | None = None
    history_prior_prepared: PreparedDraft | None = None
    effective_history_links: list[Any] = []
    prose_scope = None
    prose_return_scope = None
    owner_prose_record = None
    retained_caption_producer = None
    retained_body_producer = None
    if caption_return is not None:
        from pipeline.research.guide_caption import QualifiedCaptionReturn
        from pipeline.research.guide_owner_inputs import owner_producer_binding

        if (not isinstance(caption_return, QualifiedCaptionReturn) or planning_inputs is None
                or initial_prose_revision is not None or initial_history_revision is not None):
            raise ValueError("Caption return requires its qualified result and unchanged retained planning")
        caption_return.validate()
    if (initial_prose_revision is None) != (prose_revision_request is None):
        raise ValueError("Prose revision requires both its qualified manuscript and exact request")
    if initial_prose_revision is not None:
        from pipeline.research.guide_authoring_artifacts import artifact_roots
        from pipeline.research.guide_correction_contracts import (
            GuideProseCorrectionRequestV6,
            parse_correction_request_json,
            verify_artifact_binding,
        )

        prose_request = parse_correction_request_json(canonical_bytes(
            verify_artifact_binding(prose_revision_request, artifact_roots(run, owner_inputs)).value))
        from pipeline.research.guide_owner_prose import load_owner_prose_request, owner_prose_scope

        prose_return_scope = owner_prose_scope(prose_request)
        if prose_return_scope is None and isinstance(prose_request, GuideProseCorrectionRequestV6):
            prose_return_scope = prose_request.prose_scope
        if (prose_return_scope is None or initial_history_revision is not None
                or prose_request.parent_page_sha256 != initial_prose_revision.prepared_draft.page_sha256):
            raise ValueError("Prose revision changed its exact reviewed page or owner")
        style_prior, _, effective_history_links = history_revision_scope(initial_prose_revision,
            basis=basis, selection=selection, owner_inputs=owner_inputs, planning_inputs=planning_inputs,
            depiction_key=depiction_key, library=run.library)
        prose_scope = frozenset(prose_return_scope.body_fields)
        if owner_prose_scope(prose_request) is not None:
            owner_prose_record = load_owner_prose_request(prose_return_scope,
                roots=artifact_roots(run, owner_inputs), prior_draft=style_prior,
                prepared_draft=initial_prose_revision.prepared_draft, library=run.library,
                offered_evidence_ids=owner_inputs.authorized_original_ids)
    if initial_history_revision is not None:
        if not history_revision_instruction or not history_revision_instruction.strip():
            raise ValueError("History style revision requires the explicit owner instruction")
        style_prior, history_scope, effective_history_links = history_revision_scope(
            initial_history_revision, basis=basis, selection=selection, owner_inputs=owner_inputs,
            planning_inputs=planning_inputs, depiction_key=depiction_key, library=run.library)
        history_prior_prepared = initial_history_revision.prepared_draft
        guidance = dict(history_revision_guidance or {})
        if (guidance.get("page_id") != page_id or guidance.get("scope") != "history_only"
                or [item.get("chapter_id") for item in guidance.get("chapters", [])]
                != [chapter.id for chapter in style_prior.page.history_sections]):
            raise ValueError("History style guidance differs from its original page/chapter baseline")
    elif history_revision_instruction is not None or history_revision_guidance is not None:
        raise ValueError("History style guidance requires its qualified prior manuscript")
    run.guide_output_stage = "planning"
    if experiment is not None:
        run.save(f"editorial/{page_id}/history-experiment.json", experiment)
    offered = set(basis.offered_evidence_ids) | set(offered_evidence_ids or ())
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_owner_inputs import (
        handoff_sources,
        persist_current_owner_inputs,
        verified_current_planning_inputs,
    )

    current_originals: dict[str, dict[str, Any]] = {}
    from pipeline.aag.guide_adapter import web_aag_enabled
    from pipeline.research.guide_quality_policy import guide_quality_enabled

    fresh_web_aag = web_aag_enabled(run)
    # Turning optional polishing off cannot restore a whole-page AAG producer.
    quality = guide_quality_enabled(run) or fresh_web_aag
    if fresh_web_aag and caption_return is not None:
        raise ValueError("Fresh AAG corrections must return to the fresh AAG owner")
    if fresh_web_aag and prepared_aag is None and initial_prose_revision is None:
        prepared_aag = run_source_ready_at_a_glance(run, basis)
    if prepared_aag is not None and (not quality or caption_return is not None or initial_prose_revision is not None):
        raise ValueError("A source-ready AAG component requires ordinary selective guide composition")
    if initial_prose_revision is not None and not quality:
        raise ValueError("Scoped component revision requires its original quality composition")
    if public_selection_feedback is not None and (not quality or planning_inputs is not None):
        raise ValueError("Public selection feedback requires a fresh selective public-selection decision")
    if public_selection_receipt is not None and (not quality or planning_inputs is not None
            or public_selection_feedback is not None):
        raise ValueError("Accepted public selection reuse requires a fresh planner and verified current owner")
    effective = None
    public_producers = None
    retained_authoring = None
    retained_authoring_record = None
    if quality and (owner_inputs is None or mode != "complete_guide" or initial_history_revision is not None):
        raise ValueError("The selective guide contract requires complete verified owner inputs")
    if owner_inputs is not None:
        offered = validate_authoring_owner_inputs(owner_inputs, basis, selection,
            library=run.library, extra_packet=extra_packet)
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting

    rank_drafting = provisional_rank_drafting(owner_inputs, selection)
    if quality:
        from pipeline.research.guide_authoring_artifacts import artifact_roots
        from pipeline.research.guide_public_selection import run_public_selection
        from pipeline.research.guide_public_selection_io import (
            public_selection_assignment_from_owner,
            public_selection_context_from_owner,
            public_selection_producer_receipt,
            qualify_public_selection,
        )

        if planning_inputs is not None:
            planning_inputs.validate(basis=basis, selection=selection, depiction_key=depiction_key,
                library=run.library, required_account_keys=planning_inputs.required_account_keys,
                allowed_account_keys=planning_inputs.allowed_account_keys, mode=mode)
            owner_inputs = planning_inputs.owner_inputs
            from pipeline.research.guide_retained_authoring import planning_context

            accepted_context = planning_context(planning_inputs, library=run.library)
            effective = accepted_context.effective
            if accepted_context.kind == "retained":
                if owner_prose_record is None:
                    raise ValueError("Retained authoring reuse requires its exact admitted owner-prose request")
                retained_authoring = accepted_context.retained
                retained_authoring_record = accepted_context.record()
            else:
                public_producers = planning_inputs.public_selection_receipt
        elif public_selection_receipt is not None:
            public_producers = public_selection_receipt
        else:
            public_assignment = public_selection_assignment_from_owner(owner_inputs, basis=basis,
                selection=selection, library=run.library)
            run.save(f"editorial/{page_id}/guide-public-selection-assignment.json", public_assignment.model_dump(mode="json"))
            public_selection, _, public_prefix = run_public_selection(run, assignment=public_assignment,
                max_turns=min(2, run.config.targeted_research_turns), initial_feedback=public_selection_feedback,
                max_pairs=public_selection_max_pairs,
                current_selection_context=public_selection_context_from_owner(owner_inputs, selection=selection))
            public_producers = public_selection_producer_receipt(run, assignment=public_assignment,
                selection_result=public_selection, phase_prefix=public_prefix)
        if retained_authoring_record is not None:
            run.save(f"editorial/{page_id}/guide-retained-authoring-context.json", retained_authoring_record)
        else:
            run.save(f"editorial/{page_id}/guide-public-selection-producers.json", public_producers.model_dump(mode="json"))
        if effective is None:
            effective = qualify_public_selection(public_producers, owner=owner_inputs, basis=basis,
                selection=selection, library=run.library, roots=artifact_roots(run, owner_inputs)).effective

    def public_context_packet() -> dict[str, Any]:
        if retained_authoring_record is not None:
            return {"retained_authoring_context": retained_authoring_record}
        return {"public_selection_producers": public_producers.model_dump(mode="json")}

    def supplied_sources(required_ids: set[str]) -> dict[str, Any]:
        if owner_inputs is not None:
            return handoff_sources(owner_inputs, current_originals, required_ids,
                max_chars=run.config.editorial_input_target, max_records=1024, library=run.library)
        # Compatibility for explicitly isolated callers/core-prose diagnostics.
        # Normal and admitted correction entry points supply verified owners.
        return select_guide_sources(run.library, offered_evidence_ids=offered,
            required_evidence_ids=required_ids, max_chars=run.config.editorial_input_target, max_records=1024)

    essential, accounts = guide_chapter_account_keys(basis, effective_public_obligations=effective)

    def plan_arguments() -> dict[str, Any]:
        if not quality:
            return {}
        from pipeline.research.guide_authoring import owner_question_maps

        origin, current = owner_question_maps(basis, owner_inputs)
        from pipeline.research.guide_question_dependencies import (
            accepted_roster_question_assessments,
        )

        return {"effective_public_obligations": effective, "origin_questions": origin, "current_questions": current,
            "owner_inputs": owner_inputs, "rank_drafting_context": rank_drafting.packet() if rank_drafting is not None else None,
            "accepted_question_assessments": accepted_roster_question_assessments(owner_inputs)}

    def decode_plan(value: Any) -> Any:
        if quality:
            from pipeline.research.guide_authoring import decode_plan_proposal

            return decode_plan_proposal(value.model_dump(mode="json"))
        return PlanProposal.model_validate(value.model_dump(mode="json"))

    def validate_plan(payload: Any, ids: set[str]) -> None:
        finalize_guide_plan(decode_plan(payload),
            selection=selection, depiction_key=depiction_key, library=run.library,
            offered_evidence_ids=ids, required_account_keys=essential, allowed_account_keys=accounts, mode=mode,
            **plan_arguments())

    if planning_inputs is not None:
        if owner_inputs is None:
            raise ValueError("Retained planning requires verified current owner inputs")
        planning_inputs.validate(basis=basis, selection=selection, depiction_key=depiction_key,
            library=run.library, required_account_keys=essential, allowed_account_keys=accounts, mode=mode)
        plan_proposal, plan = planning_inputs.proposal, planning_inputs.plan
        owner_inputs = planning_inputs.owner_inputs
        current_originals = merge_original_records(planning_inputs.original_records)
        planner_ids = set(current_originals)
        run.save(f"editorial/{page_id}/guide-planning-reuse.json", {
            "schema_version": "guide_planning_reuse.v1", "native_answer_created": False,
            "producer": planning_inputs.producer.model_dump(mode="json"),
            "prepared_plan": planning_inputs.prepared_plan_binding.model_dump(mode="json"),
            "proposal_sha256": digest(plan_proposal.model_dump(mode="json")), "plan_sha256": plan.plan_sha256})
    else:
        required = guide_authoring_required_sources(basis, extra_packet or {})
        if mode == "core_prose_diagnostic":
            required |= offered  # Preserve the exact previous diagnostic source set.
        packet, _, _ = guide_planning_packet(basis, library=run.library,
            original_sources=supplied_sources(required), extra_packet=extra_packet or {}, publication_evidence_ids=offered,
            effective_public_obligations=effective)
        if quality:
            packet.update(public_context_packet())
            if rank_drafting is not None:
                packet["provisional_rank_drafting"] = rank_drafting.packet()
        if experiment is not None:
            packet = {**packet, "history_experiment": experiment}
        planned = plan_phase(run, selection=selection, depiction_key=depiction_key, packet=packet,
            max_turns=min(planning_turn_limit if planning_turn_limit is not None else 4,
                4, run.config.targeted_research_turns), mode=mode,
            allow_source_tools=(mode != "core_prose_diagnostic" if planning_source_tools is None else planning_source_tools),
            semantic_validator=validate_plan,
            **({"effective_public_obligations": effective, "owner_questions": plan_arguments()["current_questions"],
                "origin_questions": plan_arguments()["origin_questions"]}
               if quality else {}))
        plan_proposal = decode_plan(planned.payload)
        planner_records = phase_original_records(planned) if owner_inputs is not None else {}
        planner_ids = set(planner_records) if owner_inputs is not None else set(planned.offered)
        current_originals = merge_original_records(current_originals, planner_records)
        plan = finalize_guide_plan(plan_proposal, selection=selection, depiction_key=depiction_key, library=run.library,
            offered_evidence_ids=planner_ids, required_account_keys=essential, allowed_account_keys=accounts, mode=mode,
            **plan_arguments())
        run.save(f"editorial/{page_id}/prepared-guide-plan.json", plan.model_dump(mode="json"))
        if owner_inputs is not None:
            planning_inputs = verified_current_planning_inputs(run, owner_inputs, planned, plan,
                basis=basis, depiction_key=depiction_key)
            owner_inputs = planning_inputs.owner_inputs
            current_originals = merge_original_records(planning_inputs.original_records)
    offered |= planner_ids
    if owner_inputs is not None:
        from pipeline.research.guide_writer_context import build_writer_assignment

        owner_state_path = (persist_current_owner_inputs(run, owner_inputs, depiction_key=depiction_key)
            if caption_return is None else None)
        assignment = build_writer_assignment(basis, selection, owner_inputs.entries, owner_inputs.selection_proposal,
            plan_proposal=plan_proposal, prepared_plan=plan, publication_scope={
                **basis.source_packet.get("publication_scope", {}),
                **guide_publication_scope_packet(basis, offered_evidence_ids=offered)},
            **({"projection_version": "v2", "effective_public_obligations": effective} if quality else {}))
        required = set(assignment.required_original_ids)
        if owner_prose_record is not None:
            required |= owner_prose_record.evidence_ids
        if style_prior is not None:
            # Copying an old field/proof or accepted link still requires delivery
            # of its actual original, not a nominal permission in the old draft.
            required |= referenced_evidence(style_prior)
            required |= referenced_evidence(effective_history_links)
            targets = {row.target_id for row in effective_history_links}
            required |= {eid for target in (initial_history_revision or initial_prose_revision).bound_prose.lore_targets
                         if target.id in targets for eid in target.evidence_ids}
        run.save(f"editorial/{page_id}/guide-writer-assignment.json", {
            "schema_version": "guide_writer_assignment.v1", "context": assignment.context.model_dump(mode="json"),
            "required_original_ids": sorted(required), "owner_snapshot_sha256": owner_inputs.snapshot_sha256,
            "owner_input_state_path": owner_state_path,
            "plan_sha256": plan.plan_sha256})
        packet, lore_targets = writer_assignment_packet(assignment, library=run.library,
            original_sources=supplied_sources(required))
        if quality:
            packet.update(public_context_packet())
            packet["checked_source_frame"] = {"depiction_key": depiction_key,
                "checked_opening_sha256": digest(basis.brief.depiction.model_dump(mode="json")),
                "checked_boundary_sha256": digest(basis.boundary.model_dump(mode="json"))}
    else:
        # Isolated legacy/core-prose callers keep their established packet.
        sources = supplied_sources(required | referenced_evidence(plan_proposal))
        packet, lore_targets = guide_writer_packet(packet, library=run.library, original_sources=sources)

    if experiment is not None:
        packet = {**packet, "history_experiment": experiment}

    revision_prior: AuthorDraftPayload | None = style_prior
    revision_fields: frozenset[str] = history_scope or prose_scope or frozenset()
    if initial_prose_revision is not None:
        prior_for_writer = revision_prior.model_copy(deep=True)
        prior_for_writer.lore_links = effective_history_links
        roots = artifact_roots(run, owner_inputs)
        packet = {**packet, "prior_manuscript": prior_for_writer.model_dump(mode="json"),
            "allowed_prose_fields": sorted(prose_scope)}
        if owner_prose_record is not None:
            from pipeline.research.guide_owner_prose import owner_prose_writer_packet

            packet.update({"prose_revision": {"schema_version": "guide_owner_prose_revision.v1",
                "request": prose_revision_request.model_dump(mode="json"),
                "scope": prose_return_scope.model_dump(mode="json")},
                "owner_prose_requests": owner_prose_writer_packet(owner_prose_record)})
        else:
            prior_review = verify_artifact_binding(prose_return_scope.review, roots).value
            packet.update({"prose_revision": {"schema_version": "guide_prose_revision.v1",
                "request": prose_revision_request.model_dump(mode="json"),
                "scope": prose_return_scope.model_dump(mode="json")},
                "prose_review_findings": [row for row in prior_review["source_review"]["findings"]
                    if row["key"] in prose_return_scope.finding_keys]})
    if initial_history_revision is not None:
        assert revision_prior is not None and history_scope is not None and history_prior_prepared is not None
        prior_for_writer = revision_prior.model_copy(deep=True)
        prior_for_writer.lore_links = effective_history_links
        request = {"kind": "owner_requested_history_style_revision", "instruction": history_revision_instruction,
            "allowed_prose_fields": sorted(history_scope),
            "prior_page_sha256": history_prior_prepared.page_sha256,
            "prior_author_payload_sha256": digest(revision_prior.model_dump(mode="json")),
            "accepted_plan_reused": True, "factual_approval": False,
            "guidance": dict(history_revision_guidance or {})}
        run.save(f"editorial/{page_id}/history-style-request.json", request)
        packet = {**packet, "prior_manuscript": prior_for_writer.model_dump(mode="json"),
            "allowed_prose_fields": sorted(history_scope), "history_style_revision": request,
            "retained_effective_lore_links": [row.model_dump(mode="json") for row in effective_history_links]}

    def validate_writer(payload: Any, ids: set[str]) -> None:
        candidate = bind_author_prose(AuthorDraftPayload.model_validate(payload.model_dump(mode="json")),
            prepared_plan=plan, selection=selection, library=run.library,
            offered_evidence_ids=ids, lore_targets=lore_targets, source_packet=packet)
        if revision_prior is not None:
            validate_prose_revision(candidate, prior_draft=revision_prior, allowed_fields=revision_fields)
            if history_scope is not None:
                validate_history_revision_links(candidate.draft, prior=revision_prior,
                    allowed_fields=history_scope, effective_links=effective_history_links)

    result: dict[str, Any] = {}
    current_state_path: str | None = None
    last_reviewed_result: dict[str, Any] | None = None
    prose_source_repairs: list[str] = []
    caption_assignment = prepared_caption = prepared_body = None
    caption_assignment_path = prepared_caption_path = prepared_body_path = None
    rewrite_caption = rewrite_body = True
    caption_failure: str | None = None
    if prepared_aag is not None:
        if getattr(prepared_aag, "schema_version", None) == "aag_web_component.v1":
            from pipeline.aag.guide_adapter import (
                ensure_web_component_for_basis,
                validate_web_component,
            )

            prepared_aag = ensure_web_component_for_basis(run, basis, prepared_aag)
            validate_web_component(prepared_aag, basis=basis, root=Path(run.directory))
        else:
            from pipeline.research.guide_aag_stage import validate_aag_for_assembly
            validate_aag_for_assembly(prepared_aag, basis=basis, library=run.library,
                run=run, current_originals=owner_inputs.source_records)
        caption_assignment, prepared_caption = prepared_aag.brief, prepared_aag.caption
        if getattr(prepared_aag, "schema_version", None) == "aag_web_component.v1":
            caption_assignment_path = prepared_caption_path = prepared_aag.component_path
        else:
            caption_assignment_path = f"editorial/{page_id}/aag-writer-brief.json"
            prepared_caption_path = f"editorial/{page_id}/aag-prepared-caption.json"
        rewrite_caption = False
    if caption_return is not None:
        caption_return.validate()
        retained_body_producer = caption_return.context.authoring.producer
        caption_assignment = caption_return.revised_assignment
        prepared_caption = caption_return.prepared_caption
        prepared_body = caption_return.retained_body
        caption_assignment_path = caption_return.receipt.revised_assignment["path"]
        prepared_caption_path = caption_return.receipt.prepared_caption["path"]
        prepared_body_path = retained_body_producer.prepared_body.path
        rewrite_caption = rewrite_body = False
    if initial_prose_revision is not None:
        from pipeline.research.guide_authoring_artifacts import (
            GuideAuthoringArtifactsV1,
            GuideAuthoringArtifactsV2,
            read_model,
        )
        from pipeline.research.guide_caption import CaptionAssignment, PreparedCaption

        prior_authoring = read_model(prose_return_scope.authoring, roots,
            GuideAuthoringArtifactsV1 if owner_prose_record is not None else GuideAuthoringArtifactsV2)
        if owner_prose_record is not None:
            from pipeline.research.guide_owner_prose import owner_prose_component_source

            prior_authoring = owner_prose_component_source(prior_authoring, roots)
        retained_caption_producer = prior_authoring.producer
        caption_assignment = read_model(retained_caption_producer.caption_assignment, roots, CaptionAssignment)
        prepared_caption = read_model(retained_caption_producer.prepared_caption, roots, PreparedCaption)
        rewrite_caption = False
    if quality and initial_prose_revision is None and caption_return is None and prepared_aag is None:
        from pipeline.research.guide_descriptive import research_caption_observations

        run.guide_output_stage = "caption_research"
        try:
            descriptive = research_caption_observations(run, basis,
                accepted_originals=owner_inputs.source_records,
                max_turns=run.config.targeted_research_turns)
            caption_assignment = descriptive.assignment
            if caption_assignment is None:
                caption_failure = "; ".join(gap.explanation for gap in descriptive.writer_gaps)
            else:
                caption_assignment_path = f"editorial/{page_id}/guide-caption-assignment-0.json"
                run.save(caption_assignment_path, caption_assignment.model_dump(mode="json"))
        except (ResearchRuntimeError, ValueError, OSError) as exc:
            caption_failure = str(exc)
            run.save(f"editorial/{page_id}/guide-caption-research-stop.json", {"error": str(exc)})
    for revision in range(1 if initial_prose_revision is not None or caption_return is not None else 1 + run.config.guide_revision_limit):
        run.guide_output_stage = "writer"
        writer_remaining = run.remaining_before_phase(f"{page_id}-writer",
            f"{page_id}-guide-body-{revision}" if quality else f"{page_id}-guide-draft-{revision}")
        if writer_remaining < 1 and caption_return is None and (not quality or rewrite_body):
            if result:
                result["blockers"].append("Writer allowance exhausted before another substantive revision")
                break
            raise ResearchRuntimeError("Writer allowance exhausted before manuscript generation")
        try:
            if quality:
                from pipeline.research.guide_body import assemble_guide, body_phase, finalize_body
                from pipeline.research.guide_caption import (
                    CAPTION_DESCRIPTION_VIEW,
                    caption_phase,
                    finalize_caption,
                )

                if rewrite_caption and caption_assignment is not None:
                    caption_key = str(revision)
                    try:
                        caption_attempt = 0
                        while True:
                            caption_name, caption_attempt, _ = _component_attempt(run, page_id, "caption", revision,
                                start=caption_attempt)
                            caption_key = caption_name.removeprefix("guide-caption-")
                            caption_preexisting = f"editorial/{page_id}/{caption_name}.json" in run.manifest["artifacts"]
                            caption_remaining = run.remaining_before_phase(f"{page_id}-writer", f"{page_id}-{caption_name}")
                            caption_phase_result = caption_phase(run, assignment=caption_assignment,
                                max_turns=min(2, caption_remaining), name=caption_name, packet_view=CAPTION_DESCRIPTION_VIEW)
                            prepared_caption = finalize_caption(caption_phase_result, assignment=caption_assignment,
                                library=run.library, packet_view=CAPTION_DESCRIPTION_VIEW)
                            prepared_caption_path = f"editorial/{page_id}/guide-prepared-caption-{caption_key}.json"
                            run.save(prepared_caption_path, prepared_caption.model_dump(mode="json"))
                            if prepared_caption.ready or not caption_preexisting:
                                break
                            # A completed material source gap is accepted as a
                            # gap, not permission to ask the writer again. Return
                            # it through source research and its independent check.
                            from pipeline.research.guide_correction_inputs import _completed_phase
                            from pipeline.research.guide_owner_inputs import (
                                _current_root,
                                verify_native_producer,
                            )

                            caption_root = _current_root(run)
                            prior_caption = _completed_phase(caption_root, caption_phase_result.artifact_path)
                            verify_native_producer(caption_root, prior_caption)
                            writer_role = f"{page_id}-writer"
                            next_caption = f"guide-caption-{revision}-attempt-{caption_attempt + 1}"
                            # Completed source returns/captions still replay when
                            # the final accepted call consumed the last slot.
                            next_started = (f"editorial/{page_id}/{next_caption}.json" in run.manifest["artifacts"]
                                or run.phase_attempts(writer_role, f"{page_id}-{next_caption}") > 0)
                            if (not next_started and int(run.state.data["limits"][writer_role])
                                    <= int(run.state.data["counters"].get(writer_role, 0))):
                                raise ResearchRuntimeError("Writer allowance exhausted before caption source return")
                            caption_attempt += 1
                            caption_key = f"{revision}-attempt-{caption_attempt}"
                            revised_description = research_caption_observations(run, basis,
                                accepted_originals=merge_original_records(owner_inputs.source_records,
                                    phase_original_records(caption_phase_result)),
                                max_turns=run.config.targeted_research_turns,
                                phase_prefix=f"guide-caption-observations-{caption_key}",
                                correction_request={"field_path": "/at_a_glance/text",
                                    "writer_gaps": [gap.model_dump(mode="json") for gap in prepared_caption.result.writer_gaps]},
                                correction_originals={})
                            caption_assignment = revised_description.assignment
                            if caption_assignment is None:
                                caption_failure = "; ".join(gap.explanation for gap in revised_description.writer_gaps)
                                break
                            caption_assignment_path = f"editorial/{page_id}/guide-caption-assignment-{caption_key}.json"
                            run.save(caption_assignment_path, caption_assignment.model_dump(mode="json"))
                        if caption_assignment is not None:
                            caption_failure = None if prepared_caption.ready else "; ".join(
                                gap.explanation for gap in prepared_caption.result.writer_gaps)
                    except (ResearchRuntimeError, ValueError, OSError) as exc:
                        caption_failure = str(exc)
                        stop_path = f"editorial/{page_id}/guide-caption-stop-{caption_key}.json"
                        stop = {"error": str(exc)}
                        if stop_path in run.manifest["artifacts"]:
                            from pipeline.research.guide_owner_inputs import _current_root

                            if _current_root(run).read(stop_path, manifested=True)[0] != stop:
                                stop_path = stop_path.removesuffix(".json") + "-" + digest(stop)[:12] + ".json"
                        run.save(stop_path, stop)
                if rewrite_body:
                    def validate_body_revision(payload: Any, ids: set[str]) -> None:
                        if revision_prior is None:
                            return
                        # Compare against the actual accepted caption, never a
                        # placeholder or prose invented by the body producer.
                        value = payload.model_dump(mode="json")
                        value.pop("schema_version", None)
                        value["page"]["at_a_glance"] = {"text": prepared_caption.result.text, "segments": []}
                        value["field_evidence"].extend(row.model_dump(mode="json") for row in prepared_caption.field_evidence)
                        value["lore_links"].extend(row.model_dump(mode="json") for row in prepared_caption.result.lore_links)
                        value["writer_gaps"].extend(row.model_dump(mode="json") for row in prepared_caption.result.writer_gaps)
                        draft_value = AuthorDraftPayload.model_validate(value)
                        candidate = bind_author_prose(draft_value, prepared_plan=plan,
                            selection=selection, library=run.library,
                            offered_evidence_ids=ids | {row["evidence_id"] for row in caption_assignment.source_records},
                            lore_targets=[*lore_targets, *caption_assignment.approved_lore_targets], source_packet=packet,
                            **({"retained_requirements": retained_authoring.requirements_for(draft_value, prose_request)}
                               if retained_authoring is not None else {}),
                            **({"aag_caption": prepared_caption} if getattr(prepared_caption, "schema_version", None) == "aag_web_component.v1"
                               or (getattr(prepared_caption, "schema_version", None) in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"}
                                   and prepared_caption.brief.visual_observations) else {}))
                        validate_prose_revision(candidate, prior_draft=revision_prior, allowed_fields=revision_fields)
                        if prose_scope is not None:
                            validate_history_revision_links(candidate.draft, prior=revision_prior,
                                allowed_fields=prose_scope, effective_links=effective_history_links)

                    body_name, _, body_recovery = _component_attempt(run, page_id, "body", revision)
                    body_key = body_name.removeprefix("guide-body-")
                    writer_remaining = run.remaining_before_phase(f"{page_id}-writer", f"{page_id}-{body_name}")
                    body_packet = packet if body_recovery is None else {**packet, "component_recovery": body_recovery}
                    phase = body_phase(run, selection=selection, prepared_plan=plan, packet=body_packet,
                        max_turns=min(prose_return_scope.max_writer_turns if owner_prose_record is not None else 2,
                            writer_remaining), name=body_name, semantic_validator=validate_body_revision)
                    prepared_body = finalize_body(phase, selection=selection, plan=plan, library=run.library,
                        lore_targets=lore_targets)
                    prepared_body_path = f"editorial/{page_id}/guide-prepared-body-{body_key}.json"
                    run.save(prepared_body_path, prepared_body.model_dump(mode="json"))
                if prepared_body is None or prepared_caption is None or not prepared_caption.ready or caption_failure:
                    result = {"status": "incomplete", "complete": False, "human_approval": False,
                        "blockers": [caption_failure or "Guide components are not both ready"],
                        "partial_body": prepared_body_path,
                        "partial_caption": prepared_caption_path,
                        "review_pending": True, "mode": mode}
                    break
                composed_targets = {target.id: target for target in [*prepared_body.lore_targets,
                    *caption_assignment.approved_lore_targets]}
                bound, composition = assemble_guide(prepared_body, prepared_caption,
                    assignment=caption_assignment, selection=selection, plan=plan, library=run.library,
                    lore_targets=list(composed_targets.values()), source_packet=packet,
                    **({"retained_context": retained_authoring, "prose_request": prose_request}
                       if retained_authoring is not None else {}),
                    **({"caption_return": caption_return, "caption_return_binding":
                        owner_producer_binding(run, "correction/caption-return.json")}
                        if caption_return is not None else {}))
                draft = bound.draft
                if revision_prior is not None:
                    validate_prose_revision(bound, prior_draft=revision_prior, allowed_fields=revision_fields)
                    if prose_scope is not None:
                        validate_history_revision_links(bound.draft, prior=revision_prior,
                            allowed_fields=prose_scope, effective_links=effective_history_links)
                run.save(f"editorial/{page_id}/guide-composition-{revision}.json", composition.model_dump(mode="json"))
                run.save(f"editorial/{page_id}/guide-draft-{revision}.json", {
                    "schema_version": "guide_host_composed_draft.v1", "payload": draft.model_dump(mode="json")})
                writer_records = merge_original_records(prepared_body.original_records,
                    {row["evidence_id"]: row for row in caption_assignment.source_records})
                writer_ids = set(writer_records)
            else:
                phase = write_phase(run, selection=selection, prepared_plan=plan, packet=packet,
                    max_turns=min(2, writer_remaining), name=f"guide-draft-{revision}",
                    semantic_validator=validate_writer)
                writer_records = phase_original_records(phase) if owner_inputs is not None else {}
                writer_ids = set(writer_records) if owner_inputs is not None else set(phase.offered)
                draft = AuthorDraftPayload.model_validate(phase.payload.model_dump(mode="json"))
                bound = bind_author_prose(draft, prepared_plan=plan, selection=selection, library=run.library,
                    offered_evidence_ids=writer_ids, lore_targets=lore_targets, source_packet=packet)
        except (ResearchRuntimeError, ValueError, OSError) as exc:
            if last_reviewed_result is None:
                raise
            result = {**last_reviewed_result, "status": "incomplete", "writer_error": type(exc).__name__,
                      "blockers": list(dict.fromkeys([*last_reviewed_result["blockers"], str(exc)]))}
            run.save(f"editorial/{page_id}/guide-editorial-stop-{revision}.json",
                {"revision": revision, "guide_revision_limit": run.config.guide_revision_limit,
                 "page": result["page"], "review": result["review"], "reason": str(exc)})
            if current_progress(run, page_id).saved_outputs:
                result = record_stage_failure(run, page_id, "writer", exc, result)
            break
        current_originals = merge_original_records(current_originals, writer_records)
        offered |= writer_ids
        run.guide_output_stage = "writer_binding"
        run.save(f"editorial/{page_id}/guide-bound-prose-{revision}.json", bound.model_dump(mode="json"))
        run.guide_output_stage = "link_compilation"
        try:
            prepared = finalize_bound_links(bound, draft.lore_links, library=run.library)
        except ValueError as link_error:
            if caption_return is not None:
                raise ResearchRuntimeError("New caption links failed compilation; retained body and page remain unchanged") from link_error
            prepared = prepare_unlinked_draft(bound, str(link_error))
            save_guide_views(run, prepared, revision=revision, unlinked=True)
            try:
                remaining = run.remaining_before_phase(f"{page_id}-writer", f"{page_id}-guide-links-{revision}")
                if remaining < 1:
                    raise ResearchRuntimeError("Writer allowance exhausted; unlinked manuscript retained")
                repaired = link_repair_phase(run, bound=bound, error=str(link_error), max_turns=min(2, remaining),
                                             name=f"guide-links-{revision}")
                prepared = finalize_link_repair(bound, repaired.payload, library=run.library)
            except (ResearchRuntimeError, ValueError) as repair_error:
                run.save(f"editorial/{page_id}/guide-link-repair-stop-{revision}.json",
                         {"error": str(repair_error), "bound_prose_sha256": bound.bound_prose_sha256})
        run.guide_output_stage = "saving_manuscript"
        if caption_return is not None and prepared.status != "links_pending":
            from pipeline.research.guide_caption import (
                validate_caption_return_display,
                validate_caption_return_links,
            )

            validate_caption_return_links(prepared.link_assembly.assembled_proposals, caption_return)
            validate_caption_return_display(prepared, caption_return)
        if history_prior_prepared is not None and prepared.status != "links_pending":
            validate_history_revision_display(prepared, prior=history_prior_prepared)
        artifacts = save_guide_views(run, prepared, revision=revision,
                                    unlinked=prepared.status == "links_pending")
        result = {"status": prepared.status, "complete": False, "human_approval": False,
                  "blockers": [*(effective.blockers if quality else basis.blockers), *prepared.gaps], **artifacts,
                  "review_pending": review, "mode": mode}
        authoring_ref = None
        if owner_inputs is not None:
            from pipeline.research.guide_correction_contracts import GuideArtifactBinding
            from pipeline.research.guide_owner_inputs import owner_producer_binding

            if quality:
                from pipeline.research.guide_authoring_artifacts import (
                    GuideAuthoringArtifactsV2,
                    make_composition_producer,
                )

                producer = make_composition_producer(run,
                    caption_assignment_path=caption_assignment_path,
                    prepared_caption_path=prepared_caption_path,
                    prepared_body_path=prepared_body_path,
                    composition_receipt_path=f"editorial/{page_id}/guide-composition-{revision}.json",
                    assembled_draft_path=f"editorial/{page_id}/guide-draft-{revision}.json",
                    **({"retained_caption": retained_caption_producer, "owner": owner_inputs}
                        if retained_caption_producer is not None else
                        {"retained_body": retained_body_producer, "owner": owner_inputs}
                        if retained_body_producer is not None else {}))
                authoring_model = GuideAuthoringArtifactsV2
                draft_binding = producer.assembled_draft
            else:
                producer = native_producer(run, phase)
                authoring_model = GuideAuthoringArtifactsV1
                draft_binding = producer.phase
            authored = authoring_model(page_id=page_id, depiction_key=depiction_key,
                revision_key=str(revision), producer=producer,
                selection=owner_producer_binding(run, f"editorial/{page_id}/guide-selection.json"),
                plan_proposal=getattr(planning_inputs, "producer", None) or owner_producer_binding(run, planned.artifact_path),
                prepared_plan=getattr(planning_inputs, "prepared_plan_binding", None) or owner_producer_binding(run,
                    f"editorial/{page_id}/prepared-guide-plan.json"), draft=draft_binding,
                bound_prose=owner_producer_binding(run, f"editorial/{page_id}/guide-bound-prose-{revision}.json"),
                saved_output=GuideArtifactBinding.model_validate(artifacts["saved_output"]),
                link_state="pending" if prepared.status == "links_pending" else "compiled",
                effective_links=owner_producer_binding(run, f"editorial/{page_id}/guide-links-{revision}.json")
                    if f"editorial/{page_id}/guide-links-{revision}.json" in run.manifest["artifacts"]
                    else None if quality else draft_binding)
            run.guide_output_stage = "authoring_qualification"
            authoring_ref = qualify_output(run, authored, owner=owner_inputs)
            run.guide_output_stage = "owner_persistence"
            current_state_path = persist_current_owner_inputs(run, owner_inputs, depiction_key=depiction_key,
                authoring_artifacts=authored, authoring_reference=authoring_ref, current_state_path=current_state_path)
            result.update(owner_input_state=current_state_path)
            result = progress_row(run, page_id, result)
        if cast is not None and cast.pending_rank_coverage:
            result["cast_coverage_approval_pending"] = True
        if prose_source_repairs:
            result.update(prose_source_repairs=list(prose_source_repairs), prose_source_repair=prose_source_repairs[-1])
        if not review:
            if result.get("cast_coverage_approval_pending"):
                result.update(status="review_pending", review_pending=True)
            break
        from pipeline.research.guide_review import guide_review_views, review_guide

        run.guide_output_stage = "review"
        try:
            view_count = len(guide_review_views(prepared.page))
            review_remaining, minimum_checks = _guide_review_capacity(run, page_id, revision, view_count)
            if review_remaining < minimum_checks:
                raise ResearchRuntimeError("Review allowance cannot cover a complete source-and-view check")
            checked = review_guide(run, prepared_draft=prepared, selection=selection, prepared_plan=plan,
                basis=basis if owner_inputs is not None or mode == "core_prose_diagnostic" else replace(basis,
                    source_packet={key: packet[key] for key in ("source_records", "source_selection", "publication_scope") if key in packet}),
                cast=cast, story_context=extra_packet,
                **({"bound_prose": bound, "plan_proposal": plan_proposal,
                    "entries": owner_inputs.entries if owner_inputs is not None else None,
                    "selection_proposal": owner_inputs.selection_proposal if owner_inputs is not None else None,
                    "owner_inputs": owner_inputs, "current_delivery_records": current_originals}
                   if owner_inputs is not None or mode == "core_prose_diagnostic" else {}),
                max_turns=min(run.config.review_check_turns, review_remaining // minimum_checks),
                phase_prefix=f"guide-review-{revision}",
                **({"aag_caption": prepared_caption} if (getattr(bound, "source_packet", {}).get("aag_visual_component")
                    or getattr(bound, "source_packet", {}).get("aag_web_component")) else {}),
                **({"effective_public_obligations": effective} if quality else {}))
        except (ResearchRuntimeError, ValueError, OSError) as exc:
            if last_reviewed_result is not None:
                result = {**last_reviewed_result, "unreviewed_page": artifacts["page"]}
            result.update(status="incomplete", review_pending=last_reviewed_result is None,
                          blockers=list(dict.fromkeys([*result["blockers"], str(exc)])), review_error=type(exc).__name__)
            if current_progress(run, page_id).saved_outputs:
                result = record_stage_failure(run, page_id, "review", exc, result)
            break
        run.guide_output_stage = "review_persistence"
        run.save(f"editorial/{page_id}/guide-review-result-{revision}.json",
                 TypeAdapter(type(checked)).dump_python(checked, mode="json"))
        if authoring_ref is not None:
            reviewed_ref = record_review(run, authoring=authoring_ref,
                review_path=f"editorial/{page_id}/guide-review-result-{revision}.json", page_id=page_id, owner=owner_inputs)
            current_state_path = persist_current_owner_inputs(run, owner_inputs, depiction_key=depiction_key,
                authoring_reference=authoring_ref, review_artifacts=reviewed_ref, current_state_path=current_state_path)
            result["owner_input_state"] = current_state_path
            result = progress_row(run, page_id, result)
        elif artifacts.get("saved_output") is not None:
            from pipeline.research.guide_correction_contracts import GuideArtifactBinding

            # Explicit diagnostics can complete review before their producer is
            # qualified for inherited authoring. Preserve that exact review;
            # the absent authoring reference still grants no capability.
            record_review(run, authoring=None, saved_output=GuideArtifactBinding.model_validate(artifacts["saved_output"]),
                review_path=f"editorial/{page_id}/guide-review-result-{revision}.json", page_id=page_id)
            result = progress_row(run, page_id, result)
        result.update(review_pending=False, review=f"editorial/{page_id}/guide-review-result-{revision}.json",
                      blockers=list(dict.fromkeys([*(effective.blockers if quality else basis.blockers), *checked.gaps])),
                      source_disposition=checked.source_review.disposition,
                      reader_dispositions=[item.review.disposition for item in checked.reader_reviews])
        if cast is not None and cast.pending_rank_coverage:
            result["cast_coverage_approval_pending"] = bool(checked.rank_coverage_gaps)
            if checked.rank_coverage_gaps:
                result["status"] = "incomplete"
        if rank_drafting is not None:
            # A reviewable manuscript is not a discharged selection obligation.
            # Existing explicit rank reconciliation still owns that transition.
            result.update(status="incomplete", blockers=list(dict.fromkeys([
                *result["blockers"], *selection.inventory_gaps])))
        last_reviewed_result = {**result, "blockers": list(result["blockers"])}
        if owner_inputs is not None:
            current_originals = merge_original_records(current_originals, {eid: {
                key: value for key, value in run.library.record(eid).items() if key != "pointer"}
                for eid in checked.offered_evidence_ids})
        section_ready = (prepared_aag is None or (prepared_aag.ready if fresh_web_aag
            else prepared_aag.review.passed))
        if not section_ready:
            result["blockers"] = list(dict.fromkeys([*result["blockers"], "At-a-Glance section quality review requires revision"]))
        if (checked.passed and (not effective.blockers if quality else basis.ready) and rank_drafting is None
                and section_ready):
            run.guide_output_stage = "publication_checks"
            if cast is not None:
                if not isinstance(prepared.page, InstanceGuideV2):
                    raise ValueError("A frozen instance cast cannot certify a zone guide")
                check = validate_cast_publication(prepared.page, cast,
                    field_proofs=cast_field_proofs(draft, metadata_proofs=character_metadata or ()),
                    library=run.library, offered_evidence_ids=offered | set(checked.offered_evidence_ids),
                    offered_documents={run.library.record(eid)["document_id"] for eid in offered | set(checked.offered_evidence_ids)},
                    semantic_review=checked.cast_semantic_review)
                result["cast_validation"] = "passed" if check.disposition == "pass" else "failed"
                run.save(f"editorial/{page_id}/guide-cast-publication-{revision}.json", check.model_dump(mode="json"))
                if check.disposition != "pass":
                    result.update(status="incomplete", blockers=[*result["blockers"], *check.gaps])
                    break
            result.update(status="preview_ready", complete=True)
            break
        if caption_return is not None:
            break  # One owned caption attempt never authorizes source/body repair.
        content_defects = (checked.source_review.disposition != "pass"
                           or any(item.review.disposition != "pass" for item in checked.reader_reviews))
        if prepared.status == "links_pending" and not content_defects:
            break  # Failed metadata alone does not justify a new manuscript.
        if not content_defects or revision == run.config.guide_revision_limit:
            break

        def stop_editorial(reason: str) -> None:
            run.save(f"editorial/{page_id}/guide-editorial-stop-{revision}.json",
                {"revision": revision, "guide_revision_limit": run.config.guide_revision_limit,
                 "page": result["page"], "review": result["review"], "reason": reason})
            result.update(status="incomplete", blockers=list(dict.fromkeys([*result["blockers"], reason])))

        prose_findings, prose_readers, mapping_gaps = prose_revision_findings(draft=draft, plan=plan,
            prepared_draft=prepared, findings=checked.source_review.findings,
            reader_reviews=checked.reader_reviews, review_views=checked.views)
        if history_scope is not None:
            prose_findings, prose_readers = history_only_review_findings(prose_findings, prose_readers,
                allowed_fields=history_scope, draft=draft, plan=plan, prepared_draft=prepared,
                review_views=checked.views)
        if mapping_gaps:
            stop_editorial("; ".join(mapping_gaps))
            break
        if not prose_findings and not prose_readers:
            stop_editorial("No safely mapped existing-prose findings remain; frozen structural gaps cannot be rewritten")
            break
        revision_fields = prose_revision_fields(draft=draft, plan=plan, prepared_draft=prepared,
            findings=prose_findings, reader_reviews=prose_readers, review_views=checked.views)
        if history_scope is not None:
            revision_fields &= history_scope
        next_revision = revision + 1
        if quality:
            rewrite_caption = "/at_a_glance/text" in revision_fields
            rewrite_body = bool(revision_fields - {"/at_a_glance/text"})
            if rewrite_caption and prepared_aag is not None:
                if fresh_web_aag:
                    from pipeline.aag.guide_adapter import run_aag_for_basis

                    caption_findings = [*prose_findings,
                        *(finding for reader in prose_readers for finding in reader.review.findings)]
                    gazetteer = prepared_aag.web_result.get("schema_version") == "aag_gazetteer_result.v1"
                    caption_feedback = [
                        (f"Check only the caption part of this {finding.severity} concern independently. "
                         f"{finding.explanation}") if gazetteer else finding.model_dump_json()
                        for finding in caption_findings
                        if any((target.field_or_null or target.key).startswith("/at_a_glance")
                            for target in finding.targets)]
                    revised = run_aag_for_basis(run, basis, correction_feedback=caption_feedback,
                        prior_component=prepared_aag)
                    retained = dict(getattr(run, "prepared_aag_stages", {}))
                    retained[page_id] = revised
                    run.prepared_aag_stages = retained
                    if not revised.ready:
                        stop_editorial("Fresh At-a-Glance correction remains incomplete; its actual result is retained")
                        break
                    prepared_aag = prepared_caption = revised
                    caption_assignment = revised.assignment
                    caption_assignment_path = prepared_caption_path = revised.component_path
                    rewrite_caption = False
                else:
                    stop_editorial("At-a-Glance requires a separately logged shared-stage revision; body correction cannot replace its accepted descriptive research")
                    break
        next_writer = f"guide-body-{next_revision}" if quality and rewrite_body else (
            f"guide-caption-{next_revision}" if quality else f"guide-draft-{next_revision}")
        if (not quality or rewrite_body or rewrite_caption) and run.remaining_before_phase(f"{page_id}-writer", f"{page_id}-{next_writer}") < 1:
            stop_editorial("Writer allowance exhausted before another substantive revision")
            break
        remaining_review, required_checks = _guide_review_capacity(run, page_id, next_revision,
            len(checked.views))
        if remaining_review < required_checks:
            stop_editorial("Review allowance cannot cover another complete source-and-view check")
            break
        offered |= set(checked.offered_evidence_ids)
        required |= referenced_evidence(draft, checked.source_review)
        findings = [*prose_findings, *(finding for reader in prose_readers for finding in reader.review.findings)]
        if fresh_web_aag:
            # The web owner has already handled AAG-specific research/writing.
            # Sending those findings to wiki body repair would reintroduce the
            # retired discovery contract and repeat unchanged research.
            findings = [finding for finding in findings if not (finding.targets and all(
                (target.field_or_null or target.key).startswith("/at_a_glance") for target in finding.targets))]
        replacement_caption_assignment = None
        if any(finding.severity == "material" and finding.requested_action == "retrieve" for finding in findings):
            repair = repair_prose_sources(run, basis=basis, selection=selection, plan=plan, draft=draft,
                findings=prose_findings, offered_evidence_ids=offered,
                prepared_draft=prepared, reader_reviews=prose_readers, review_views=checked.views,
                phase_name=f"guide-prose-sources-{revision}")
            if repair.phase_path is not None:
                prose_source_repairs.append(repair.phase_path)
                result["prose_source_repair"] = repair.phase_path
                result["prose_source_repairs"] = list(prose_source_repairs)
            if repair.blocked or repair.gaps:
                stop_editorial("; ".join(repair.gaps) or "Prose-source repair remains blocked")
                break
            # Preserve the whole earlier writer packet and deliver actual repair
            # originals, not just a researcher's summary of the missing bridge.
            required |= _packet_evidence(packet) | set(repair.offered_evidence_ids)
            offered |= set(repair.offered_evidence_ids)
            packet["prose_source_repair"] = repair.payload.model_dump(mode="json") if repair.payload is not None else None
            caption_requests = [finding for finding in findings if finding.severity == "material"
                and finding.requested_action == "retrieve" and any(
                    (target.field_or_null or target.key).startswith("/at_a_glance") for target in finding.targets)]
            if quality and caption_requests and not fresh_web_aag:
                from pipeline.research.guide_correction_inputs import _completed_phase
                from pipeline.research.guide_descriptive import research_caption_observations
                from pipeline.research.guide_owner_inputs import (
                    _current_root,
                    verify_native_producer,
                )

                if repair.phase_path is None:
                    stop_editorial("Caption source return lacks its actual original-delivery producer")
                    break
                source_root = _current_root(run)
                source_return = _completed_phase(source_root, repair.phase_path)
                verify_native_producer(source_root, source_return)
                returned_records = phase_original_records(source_return)
                current_originals = merge_original_records(current_originals, returned_records)
                revised_description = research_caption_observations(run, basis,
                    accepted_originals=merge_original_records(owner_inputs.source_records, current_originals),
                    max_turns=run.config.targeted_research_turns,
                    phase_prefix=f"guide-caption-observations-repair-{revision}",
                    correction_request={"field_path": "/at_a_glance/text",
                        "findings": [finding.model_dump(mode="json") for finding in caption_requests]},
                    correction_originals=returned_records)
                if revised_description.assignment is None:
                    stop_editorial("; ".join(gap.explanation for gap in revised_description.writer_gaps)
                        or "Caption descriptive source return remains unqualified")
                    break
                replacement_caption_assignment = revised_description.assignment
        packet.update(select_guide_sources(run.library, offered_evidence_ids=offered,
            required_evidence_ids=required | referenced_evidence(plan_proposal),
            max_chars=run.config.editorial_input_target, max_records=1024))
        lore_targets = public_lore_targets(run.library, packet)
        packet["approved_lore_targets"] = [target.model_dump(mode="json") for target in lore_targets]
        # Return the whole page, but authorize only the exact reviewed prose
        # corrections. Unfixable selection/source gaps remain blockers.
        revision_prior = draft.model_copy(deep=True)
        prior_packet = draft.model_dump(mode="json")
        allowed_fields = revision_fields
        if quality:
            from pipeline.research.guide_caption import revise_caption_assignment

            if rewrite_caption:
                caption_feedback = [item.model_dump_json() for item in findings if any(
                    (target.field_or_null or target.key).startswith("/at_a_glance") for target in item.targets)]
                caption_assignment = replacement_caption_assignment or revise_caption_assignment(
                    prepared_caption, assignment=caption_assignment, library=run.library, feedback=caption_feedback)
                caption_assignment_path = f"editorial/{page_id}/guide-caption-assignment-{next_revision}.json"
                run.save(caption_assignment_path, caption_assignment.model_dump(mode="json"))
            # The body never receives a prior caption or permission to edit it.
            prior_packet["page"].pop("at_a_glance", None)
            for key in ("field_evidence", "writer_gaps", "lore_links"):
                prior_packet[key] = [row for row in prior_packet[key] if row["field_path"] != "/at_a_glance/text"]
            allowed_fields = revision_fields - {"/at_a_glance/text"}
        packet = {**packet, "prior_manuscript": prior_packet,
                  "allowed_prose_fields": sorted(allowed_fields),
                  "source_corrections": {"findings": [item.model_dump(mode="json") for item in prose_findings]},
                  "reader_corrections": [{"view_keys": list(item.view_keys),
                      "display_sha256": item.display_sha256,
                      "findings": [finding.model_dump(mode="json") for finding in item.review.findings]}
                      for item in prose_readers]}
    return result


def compose_guide(run: Any, basis: GuideBasis, selection: GuideSelection, **kwargs: Any) -> dict[str, Any]:
    """Retain exact saved work across the demonstrated stage failure boundaries."""
    try:
        return _compose_guide(run, basis, selection, **kwargs)
    except (ResearchRuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
        progress = current_progress(run, selection.page_id)
        if not progress.saved_outputs and not progress.partial_artifacts:
            raise
        return record_stage_failure(run, selection.page_id, getattr(run, "guide_output_stage", "authoring"), exc)


def run_source_ready_at_a_glance(run: Any, basis: GuideBasis, *, checked_package: Any = None,
        reconsider_research: bool = False, research_feedback: Any = (), visual_input: Any = None) -> Any:
    """The single full-guide hook: accepted frame, before any public entry work."""
    from pipeline.aag.guide_adapter import (
        ensure_web_component_for_basis,
        frozen_trial_selection,
        run_aag_for_basis,
        web_aag_enabled,
    )

    if web_aag_enabled(run):
        if checked_package is not None or reconsider_research or research_feedback or visual_input is not None:
            raise ValueError("Fresh web AAG does not accept retired source packages, notes or visual-input modes")
        cached = getattr(run, "prepared_aag_stages", {}).get(basis.metadata.id)
        if cached is not None:
            return ensure_web_component_for_basis(run, basis, cached)
        selection = frozen_trial_selection(run)
        result = (run_aag_for_basis(run, basis, trial_selection=selection)
            if selection is not None else run_aag_for_basis(run, basis))
        retained = dict(getattr(run, "prepared_aag_stages", {}))
        retained[basis.metadata.id] = result
        run.prepared_aag_stages = retained
        record_partial_output(run, page_id=basis.metadata.id, paths=[result.component_path])
        return result
    from pipeline.research.guide_aag_inputs import (
        AagPinnedInputs,
        admit_full_aag_pin,
        export_aag_seed,
        load_aag_pinned_inputs,
    )
    from pipeline.research.guide_aag_stage import aag_stage_enabled, run_at_a_glance
    if not aag_stage_enabled(run):
        if checked_package is not None or visual_input is not None:
            raise ValueError("Historical guide profiles cannot import a new AAG package")
        return None
    cached = getattr(run, "prepared_aag_stages", {}).get(basis.metadata.id)
    if reconsider_research and (checked_package is None or not research_feedback):
        raise ValueError("Research reconsideration requires a checked package and explicit focused feedback")
    if not reconsider_research and research_feedback:
        raise ValueError("Research feedback requires explicit research reconsideration")
    if cached is not None and checked_package is None and not reconsider_research:
        if visual_input is not None:
            raise ValueError("Changed visual sources require a fresh AAG attempt, not a cached component")
        from pipeline.research.guide_descriptive import _frame
        if _frame(cached.seed.basis) != _frame(basis):
            raise ValueError("Retained AAG belongs to a different source-ready frame")
        return cached
    package = None
    if checked_package is not None:
        pinned = load_aag_pinned_inputs(checked_package, reconsider_research=reconsider_research) if isinstance(checked_package, (str, Path)) else checked_package
        if not isinstance(pinned, AagPinnedInputs):
            raise ValueError("Full AAG pinned mode requires an authenticated checked-package transport")
        admit_full_aag_pin(run, basis, pinned, reconsider_research=reconsider_research)
        seed, package = pinned.seed, pinned.package
        run.save(f"editorial/{basis.metadata.id}/aag-pinned-inputs.json", {
            "schema_version": "aag_full_pin.v1", "seed_path": str(seed.path), "seed_sha256": seed.seed_sha256,
            "package_sha256": package.package_sha256, "research_producer_root": str(seed.root.identity_path),
            "reconsider_research": reconsider_research, "research_feedback": list(research_feedback),
            "factual_approval": False, "whole_guide_approval": False})
    else:
        seed = export_aag_seed(run, basis)
    from pipeline.research.guide_aag_visual_inputs import (
        AagVisualInputs,
        apply_aag_visual_inputs,
        load_aag_visual_inputs,
        restore_aag_visual_package,
    )
    if package is not None:
        restore_aag_visual_package(run, seed, package)
    if visual_input is not None:
        if package is not None and not reconsider_research:
            raise ValueError("Changed visual sources require research, not fixed-research writing")
        visual = visual_input if isinstance(visual_input, AagVisualInputs) else load_aag_visual_inputs(Path(visual_input), seed=seed)
        apply_aag_visual_inputs(run, seed, visual)
    try:
        result = run_at_a_glance(run, basis, seed=seed, checked_package=package,
            reconsider_research=reconsider_research, research_feedback=research_feedback)
        retained = dict(getattr(run, "prepared_aag_stages", {}))
        retained[basis.metadata.id] = result
        run.prepared_aag_stages = retained
        return result
    finally:
        # A completed section remains visible when unrelated later entry work
        # stops. This records partial artifacts, never a whole saved guide.
        record_partial_output(run, page_id=basis.metadata.id, paths=[
            f"editorial/{basis.metadata.id}/aag-{name}.json" for name in (
                "source-seed", "research-package", "writer-brief", "prepared-caption", "section-review", "section-result")])


def _research_page_basis(run: Any, page: Any, config: Any) -> tuple[GuideBasis, str, str]:
    from pipeline.research.guide_research import research_guide_basis
    from pipeline.research.stage import _fit_initial_primer

    representation = "requested-" + page.id
    depiction = "persistent-retail-opening"
    targets = run.library.registry_targets(page.id)
    packet = {"subject": asdict(page), "registry_targets": targets,
        "representation_candidates": [{"representation_ref": representation,
            "request": "Establish the persistent Retail incarnation and its initial local story situation independently."}],
        "required_internal_links": [asdict(link) for link in run.catalog.required_internal_links if link.zone_id == page.id]}
    packet = _fit_initial_primer(run, page.id, packet)
    basis = research_guide_basis(run, page, initial_packet=packet, depiction_key=depiction,
        representation_refs=[representation],
        reserved_research_turns=min(40, max(6, config.research_turns // 2)))
    run.save(f"editorial/{page.id}/guide-basis-summary.json", {
        "ready": basis.ready, "blockers": basis.blockers,
        "brief": basis.brief.model_dump(mode="json"),
        "boundary": basis.boundary.model_dump(mode="json"),
        "inventory": basis.inventory.model_dump(mode="json"), "phase_paths": basis.phase_paths})
    return basis, depiction, representation


def run_aag_basis_only(source_run: Path, run_dir: Path, *, page_id: str, client: Any,
        ledger: Any, run_id: str, config: Any, resume: bool = False) -> dict[str, Any]:
    """Research one local opening without giving the researcher a proposed caption."""
    from pipeline.aag.gazetteer_guide import POLICY
    from pipeline.aag.guide_adapter import build_aag_task
    from pipeline.research.stage import _prepare

    safe_id(run_id)
    with run_lock(run_dir / "stage-ownership"):
        run = _prepare(source_run, run_dir, client, ledger, run_id, config, resume,
            section_scope="aag-basis", section_page_id=page_id)
        try:
            run.state.transition("researching")
            page = guide_page_metadata(run.library, page_id)
            basis, _, _ = _research_page_basis(run, page, config)
            if not basis.ready:
                run.state.transition("incomplete")
                raise ValueError(f"Unresolved guide opening for {page_id}: {basis.blockers}")
            task, safety = build_aag_task(basis, purpose_policy=POLICY)
            run.save("basis-task.json", task.model_dump(mode="json"))
            contexts = {page_id: safety.model_dump(mode="json")}
            run.save("safety-contexts.json", contexts)
            run.state.transition("basis_ready")
            return contexts
        finally:
            run.sources.close()


def run_guide_preview(source_run: Path, run_dir: Path, *, client: Any, ledger: Any,
                      run_id: str, config: Any, resume: bool = False,
                      quality_contract: str | None = None,
                      aag_packages: Mapping[str, Any] | None = None,
                      aag_reconsiderations: Mapping[str, Any] | None = None,
                      aag_visual_inputs: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Explicit v2 entry point; no automatic acceptance or legacy fallback."""
    from pipeline.research.guide_entries import (
        character_metadata_proofs,
        research_guide_entries,
        resolve_child_metadata,
        selection_phase,
    )
    from pipeline.research.guide_maps import MapCatalog
    from pipeline.research.stage import _prepare

    safe_id(run_id)
    if config.publication_format != "guide-v2":
        raise ValueError("The guide workflow requires the explicit guide-v2 route")
    map_root = Path(__file__).resolve().parents[1] / "data/maps"
    maps = MapCatalog.load(map_root / "catalog-12.1.5.70961.json", map_root / "UiMap-12.1.5.70961.csv")
    with run_lock(run_dir / "stage-ownership"):
        run = _prepare(source_run, run_dir, client, ledger, run_id, config, resume,
                       quality_contract=quality_contract)
        run.state.transition("researching")
        pages: dict[str, Any] = {}
        report: dict[str, Any] = {"schema_version": "guide_preview_report.v3", "route": "research-guide-preview",
            "operation": "guide_generation", "catalog_state": "not_assembled",
            "run_id": run_id, "complete": False, "human_approval": False, "pages": pages,
            "frozen_digest": run.manifest["frozen_digest"], "backend": "codex_subscription"}
        metadata = {page.entity_id: guide_page_metadata(run.library, page.entity_id) for page in run.catalog.pages}
        try:
            gazetteer = run.manifest["frozen"].get("aag_gazetteer_selection") is not None
            if gazetteer:
                from pipeline.aag.gazetteer_guide import check_children, mark_held_pages, preflight

                preflight(run, metadata)
            for expected in run.catalog.pages:
                page = metadata[expected.entity_id]
                if ledger.summary()["blocked"]:
                    pages[page.id] = {"status": "incomplete", "complete": False,
                                      "blockers": ["Shared native campaign is blocked; no new dispatch attempted"]}
                    continue
                try:
                    if page.kind != expected.entity_type or page.parent_zone_id != expected.parent_zone_id:
                        raise ValueError("Requested type/parent differs from source metadata")
                    basis, depiction, representation = _research_page_basis(run, page, config)
                    if not basis.ready:
                        pages[page.id] = {"status": "incomplete", "complete": False, "blockers": list(basis.blockers)}
                        continue
                    prepared_aag = run_source_ready_at_a_glance(run, basis,
                        checked_package=(aag_packages or {}).get(page.id),
                        reconsider_research=page.id in (aag_reconsiderations or {}),
                        research_feedback=(aag_reconsiderations or {}).get(page.id, ()),
                        visual_input=(aag_visual_inputs or {}).get(page.id))
                    if prepared_aag is not None:
                        pages[page.id] = {"status": "partial_section", "complete": False, "human_approval": False,
                            "partial_sections": {"at-a-glance": prepared_aag.report}}
                    children = [child for child in metadata.values() if child.parent_zone_id == page.id]
                    entries = research_guide_entries(run, basis, depiction_key=depiction,
                        representation_refs=[representation], map_catalog=maps, child_guides=children)
                    child_types = resolve_child_metadata(children, entries=entries, library=run.library)
                    children, entries = list(child_types.child_guides), child_types.entries
                    run.save(f"editorial/{page.id}/guide-child-metadata.json", {
                        "child_guides": [asdict(child) for child in children],
                        "evidence_ids": sorted(child_types.evidence_ids), "gaps": child_types.gaps})
                    if gazetteer:
                        check_children(run, page.id, children)
                    run.save(f"editorial/{page.id}/guide-entries.json", TypeAdapter(type(entries)).dump_python(entries, mode="json"))
                    from pipeline.research.guide_owner_inputs import (
                        persist_current_owner_inputs,
                        verified_current_owner_inputs,
                    )

                    owned_inputs = verified_current_owner_inputs(run, basis, entries)
                    persist_current_owner_inputs(run, owned_inputs, depiction_key=depiction)
                    selected = selection_phase(run, basis, entries, child_guides=children, owner_inputs=owned_inputs)
                    selection = selected.selection
                    run.save(f"editorial/{page.id}/guide-selection.json", selection.model_dump(mode="json"))
                    persist_current_owner_inputs(run, selected.owner_inputs, depiction_key=depiction)
                    authoring_basis = authoring_basis_with_entry_dispositions(
                        basis, selected.proposal.questions, library=run.library,
                        offered_evidence_ids=set(selected.owner_inputs.authorized_original_ids), entries=entries, selection=selection)
                    authoring_basis_path = f"editorial/{page.id}/guide-authoring-basis.json"
                    cleared_omissions = {item.subject for item in basis.brief.omissions} - {
                        item.subject for item in authoring_basis.brief.omissions}
                    publication_scope = {**authoring_basis.source_packet.get("publication_scope", {}),
                        **guide_publication_scope_packet(authoring_basis,
                            offered_evidence_ids=selected.owner_inputs.authorized_original_ids)}
                    run.save(authoring_basis_path, {
                        "schema_version": "guide_authoring_basis.v2",
                        **({"publication_scope": publication_scope} if publication_scope else {}),
                        "brief": authoring_basis.brief.model_dump(mode="json"),
                        "prior_brief_sha256": digest(basis.brief.model_dump(mode="json")),
                        "entry_selection_phase": selected.phase_path,
                        "entry_selection_payload_sha256": digest(selected.proposal.model_dump(mode="json")),
                        "question_routes": [item.model_dump(mode="json") for item in basis.research.question_routes],
                        "omission_links": [item.model_dump(mode="json") for item in basis.research.omission_links],
                        "resolved_entry_omission_subjects": sorted(cleared_omissions),
                        "resolved_entry_omission_question_keys": [item.model_dump(mode="json")
                            for item in basis.research.omission_links if item.omission_subject in cleared_omissions],
                    })
                    extras = {"candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
                        "selection_proposal": selected.proposal.model_dump(mode="json"),
                        "child_type_evidence_ids": sorted(child_types.evidence_ids),
                        "independent_cast": entries.cast.model_dump(mode="json") if entries.cast else None,
                        "story_decisions": entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None,
                        "qualified_story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
                        "map_resolutions": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()}}
                    pages[page.id] = compose_guide(run, authoring_basis, selection, depiction_key=depiction,
                        offered_evidence_ids=set(selected.offered_evidence_ids), extra_packet=extras, cast=entries.cast,
                        character_metadata=character_metadata_proofs(selection, entries), owner_inputs=selected.owner_inputs,
                        prepared_aag=prepared_aag)
                    if prepared_aag is not None:
                        current_aag = getattr(run, "prepared_aag_stages", {}).get(page.id, prepared_aag)
                        pages[page.id]["section_results"] = {"at-a-glance": current_aag.report}
                    pages[page.id]["authoring_basis"] = authoring_basis_path
                    if pages[page.id].get("owner_input_state"):
                        persist_current_owner_inputs(run, selected.owner_inputs, depiction_key=depiction,
                            current_state_path=pages[page.id]["owner_input_state"])
                except (ResearchRuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                    pages[page.id] = record_stage_failure(run, page.id, "guide_generation", exc, pages.get(page.id))
                finally:
                    if gazetteer:
                        mark_held_pages(run, pages)
                    atomic_json(run.directory / "guide-report.json", report)
            complete = bool(pages) and all(row.get("complete") is True for row in pages.values())
            report.update(status="preview_ready" if complete else "incomplete", complete=complete,
                          source_view_digest=run.library.view_digest)
            atomic_json(run.directory / "guide-report.json", report)
            run.state.transition(report["status"])
        finally:
            run.sources.close()
        return report
