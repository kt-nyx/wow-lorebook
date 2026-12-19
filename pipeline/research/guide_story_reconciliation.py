"""A bounded, source-free return to accepted story-group meaning.

Only explicitly authorized existing groups may become one stable surviving
account. All other decisions remain host-held; a supported decline stops once.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import Field

from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionContractProblem,
    GuideCorrectionRequest,
    GuideCorrectionRequestV4,
)
from pipeline.research.guide_entry_proposals import (
    EntryQuestionUpdate,
    current_story_baseline,
    validate_entry_question_updates,
)
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    StoryEntry,
    StoryGroup,
    StoryPairDecision,
    story_family_id,
)
from pipeline.research.models import (
    EditorialModel,
    Question,
    Text,
    validate_evidence_references,
    validate_reference_keys,
)
from pipeline.research.proposals import ProposalReconsiderationRequired
from pipeline.research.runtime import digest

KIND = "story_group_reconciliation"
GROUP_FIELDS = frozenset({"group_semantics", "entries", "member_quest_keys", "evidence_ids", "gaps", "joins"})


def reconciliation_groups(before: StoryDecisionPayload, request: GuideCorrectionRequest) -> frozenset[str]:
    allowed = {(row.target_key, row.field_name) for row in request.allowed_mutations}
    scope = frozenset(key for key, name in allowed if name == "group_semantics")
    groups = {group.key: group for group in before.groups}
    if (request.kind != KIND or request.owner != "entries" or request.schema_version not in
            {"guide_correction_request.v2", "guide_correction_request.v3", "guide_correction_request.v4"}
            or len(scope) < 2 or not scope <= groups.keys()):
        raise CorrectionContractProblem("story_reconciliation_scope_invalid")
    if any(not {(key, name) for name in GROUP_FIELDS} <= allowed for key in scope):
        raise CorrectionContractProblem("story_reconciliation_group_scope_incomplete")
    if not {(request.page_id, "pair_decisions"), (request.page_id, "research_notes")} <= allowed:
        raise CorrectionContractProblem("story_reconciliation_meaning_scope_incomplete")
    return scope


def validate_reconciliation_admission(request: GuideCorrectionRequest, snapshot: Any, roots: Mapping[str, Any]) -> set[tuple[str, str]]:
    """Derive the tiny protected-domain release from actual bound owner records."""
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV3,
        verify_artifact_binding,
    )

    if request.parent_page_sha256 is not None and not isinstance(request, GuideCorrectionRequestV3):
        raise CorrectionContractProblem("story_reconciliation_manuscript_requires_targeted_v3")
    roles = {row.role: row for row in request.inputs}
    if any(not roles[name].artifacts for name in ("quest_universe", "story_decisions")):
        raise CorrectionContractProblem("story_reconciliation_original_universe_missing")
    values = [verify_artifact_binding(ref, roots).value for ref in roles["story_decisions"].artifacts]
    stories = [StoryDecisionPayload.model_validate(value.get("payload", value)) for value in values]
    if not stories or any(story != stories[0] for story in stories):
        raise CorrectionContractProblem("story_reconciliation_ambiguous_owner")
    before = stories[0]
    scope = reconciliation_groups(before, request)
    groups = {group.key: group for group in before.groups}
    quest_values = [verify_artifact_binding(ref, roots).value for ref in roles["quest_universe"].artifacts]
    if not quest_values or any(value != quest_values[0] for value in quest_values):
        raise CorrectionContractProblem("story_reconciliation_ambiguous_quest_universe")
    quests = {row["key"]: row for row in quest_values[0]}
    maps = {story_family_id(request.page_id, SimpleNamespace(key=groups[key].identity_anchor_quest_key))
        + "-" + entry.route_key for key in scope for entry in groups[key].entries if entry.kind == "principal"}
    for key in scope:
        value = groups[key].model_dump(mode="json")
        expected = digest({name: value[name] for name in ("key", "identity_anchor_quest_key", "disposition", "significance_reason")})
        if snapshot.record_hashes.get((key, "group_semantics")) != expected:
            raise CorrectionContractProblem("story_reconciliation_owner_record_stale")
        if set(groups[key].member_quest_keys) - quests.keys():
            raise CorrectionContractProblem("story_reconciliation_owner_universe_mismatch")
    allowed = {(row.target_key, row.field_name) for row in request.allowed_mutations}
    legitimate = {(key, name) for key in scope for name in GROUP_FIELDS} | {
        (request.page_id, name) for name in ("pair_decisions", "research_notes", "questions", "gaps")}
    legitimate |= {(key, "map_resolutions") for key in maps if (key, "map_resolutions") in snapshot.record_hashes}
    if isinstance(request, GuideCorrectionRequestV4):
        routes = {(key, entry.route_key) for key in scope for entry in groups[key].entries}
        for permission in request.route_permissions:
            if ((permission.group_key, permission.route_key) not in routes
                    or permission.successor_group_key not in scope):
                raise CorrectionContractProblem("story_reconciliation_route_permission_outside_scope")
            family = story_family_id(request.page_id,
                SimpleNamespace(key=groups[permission.successor_group_key].identity_anchor_quest_key))
            legitimate.add((family + "-" + permission.successor_route_key, "map_resolutions"))
        planning = request.dependent_planning
        if planning is not None:
            proposals = [verify_artifact_binding(ref, roots).value for ref in roles["plan_proposal"].artifacts]
            if (not proposals or any(proposal != proposals[0] for proposal in proposals)
                    or digest(proposals[0].get("payload", proposals[0])) != planning.parent_proposal_sha256):
                raise CorrectionContractProblem("story_reconciliation_dependent_plan_stale")
            proposal = proposals[0].get("payload", proposals[0])
            for link in planning.question_links:
                if (link.blocker_text not in proposal.get("unresolved_questions", [])
                        or request.question_revisions.get(link.question_key) != link.question_sha256
                        or link.question_key not in request.affected_keys):
                    raise CorrectionContractProblem("story_reconciliation_dependent_question_link_stale")
    if allowed - legitimate:
        raise CorrectionContractProblem("story_reconciliation_mutation_outside_scope")
    if (request.page_id, "questions") in allowed and not set(request.affected_keys) & request.question_revisions.keys():
        raise CorrectionContractProblem("story_reconciliation_question_keys_required")
    if isinstance(request, GuideCorrectionRequestV3) and request.authoring_policy is not None:
        # This first mode can only retire obsolete cards. Every surviving
        # principal and its public prose are immutable; no writer rights arise.
        from pipeline.research.guide_authoring import GuideSelection

        if request.authoring_policy.gap_permissions and not isinstance(request, GuideCorrectionRequestV4):
            raise CorrectionContractProblem("story_reconciliation_warning_work_not_supported")
        selections = [GuideSelection.model_validate(verify_artifact_binding(ref, roots).value)
            for ref in roles["selection"].artifacts]
        if not selections or any(selection != selections[0] for selection in selections):
            raise CorrectionContractProblem("story_reconciliation_selection_owner_missing")
        for permission in request.authoring_policy.card_permissions:
            if isinstance(request, GuideCorrectionRequestV4):
                if permission.owner_key not in scope or permission.collection != "story_invitations":
                    raise CorrectionContractProblem("story_reconciliation_card_owner_mismatch")
                family = story_family_id(request.page_id,
                    SimpleNamespace(key=groups[permission.owner_key].identity_anchor_quest_key))
                owned_cards = {card.id for card in selections[0].story_invitations if card.story_family_id == family}
                if set(permission.existing_card_ids) - owned_cards:
                    raise CorrectionContractProblem("story_reconciliation_card_owner_mismatch")
                continue
            if (permission.owner_key not in scope or permission.collection != "story_invitations"
                    or permission.actions != ["removed"] or permission.allowed_authored_suffixes
                    or not permission.existing_card_ids):
                raise CorrectionContractProblem("story_reconciliation_only_scoped_card_retirement_allowed")
            family = story_family_id(request.page_id,
                SimpleNamespace(key=groups[permission.owner_key].identity_anchor_quest_key))
            owned_cards = {card.id for card in selections[0].story_invitations if card.story_family_id == family}
            if set(permission.existing_card_ids) - owned_cards:
                raise CorrectionContractProblem("story_reconciliation_card_owner_mismatch")
    return {(key, "group_semantics") for key in scope} | {
        (request.page_id, "pair_decisions"), (request.page_id, "research_notes")}


def _entry_change_problem(source_group: str, survivor: str, entry: Any, candidate: Any,
        request: GuideCorrectionRequest | None = None) -> str | None:
    for name in ("quest_key", "offer_variant_id", "giver_name", "faction", "faction_evidence_ids", "access_anchor", "opening_contact"):
        if getattr(candidate, name) != getattr(entry, name):
            return "story_reconciliation_offer_identity_changed"
    if isinstance(request, GuideCorrectionRequestV4):
        permissions = [p for p in request.route_permissions
            if (p.group_key, p.route_key, p.successor_group_key, p.successor_route_key)
            == (source_group, entry.route_key, survivor, candidate.route_key)]
        if permissions:
            if candidate.kind == "principal" and not permissions[0].allow_principal:
                return "story_reconciliation_principal_outside_scope"
            return None
    if source_group == survivor and entry.kind == "principal" and candidate != entry:
        return "story_reconciliation_survivor_principal_changed"
    if candidate.kind == "principal" and (source_group != survivor or candidate != entry):
        return "story_reconciliation_new_principal_not_supported"
    if source_group == survivor and candidate.route_key != entry.route_key:
        return "story_reconciliation_survivor_route_changed"
    return None


def validate_story_group_reconciliation(before: StoryDecisionPayload, after: StoryDecisionPayload, *,
        request: GuideCorrectionRequest, quests: Sequence[Any]) -> None:
    """Check one stable-survivor merge, not an arbitrary new partition."""
    scope = reconciliation_groups(before, request)
    old, new = {g.key: g for g in before.groups}, {g.key: g for g in after.groups}
    survivors = scope & new.keys()
    if len(new) != len(after.groups) or len(survivors) != 1 or new.keys() != old.keys() - scope | survivors:
        raise CorrectionContractProblem("story_reconciliation_group_retirement_invalid")
    survivor = next(iter(survivors))
    combined = new[survivor]
    if (combined.identity_anchor_quest_key != old[survivor].identity_anchor_quest_key
            or combined.disposition != old[survivor].disposition):
        raise CorrectionContractProblem("story_reconciliation_survivor_identity_changed")
    members = [q for key in scope for q in old[key].member_quest_keys]
    if len(combined.member_quest_keys) != len(set(members)) or set(combined.member_quest_keys) != set(members):
        raise CorrectionContractProblem("story_reconciliation_members_changed")
    expected_order = [g.key for g in before.groups if g.key not in scope or g.key == survivor]
    if [g.key for g in after.groups] != expected_order:
        raise CorrectionContractProblem("story_reconciliation_group_order_changed")
    if any(new[key] != group for key, group in old.items() if key not in scope) or before.omissions != after.omissions:
        raise CorrectionContractProblem("story_reconciliation_unaffected_owner_changed")
    # Every retained candidate is matched by actual quest/offer identity. Local
    # labels may change for moved nonprincipal records; no public family may.
    old_entries = [(key, e) for key in scope for e in old[key].entries]
    if len(combined.entries) != len(old_entries):
        raise CorrectionContractProblem("story_reconciliation_candidate_removed")
    remaining = list(combined.entries)
    # Match the most constrained survivor routes first, then preserve the full
    # multiplicity of moved observations. Quest/offer alone is not unique: a
    # principal and an optional breadcrumb can legitimately share that offer.
    for key, entry in sorted(old_entries, key=lambda item: (item[0] != survivor, item[1].kind != "principal")):
        candidates = [candidate for candidate in remaining
            if (candidate.quest_key, candidate.offer_variant_id) == (entry.quest_key, entry.offer_variant_id)]
        matches = [candidate for candidate in candidates if _entry_change_problem(key, survivor, entry, candidate, request) is None]
        if not matches:
            reason = (_entry_change_problem(key, survivor, entry, candidates[0], request) if candidates else None)
            raise CorrectionContractProblem(reason or "story_reconciliation_candidate_identity_missing")
        candidate = sorted(matches, key=lambda item: item.route_key)[0]
        remaining.remove(candidate)
    selected = set(members)
    untouched_old = [p for p in before.pair_decisions if not {p.left, p.right} & selected]
    untouched_new = [p for p in after.pair_decisions if not {p.left, p.right} & selected]
    if untouched_old != untouched_new:
        raise CorrectionContractProblem("story_reconciliation_unaffected_pair_changed")
    if before.research_notes != after.research_notes and (request.page_id, "research_notes") not in {
            (row.target_key, row.field_name) for row in request.allowed_mutations}:
        raise CorrectionContractProblem("story_reconciliation_notes_outside_scope")
    if before.source_gaps != after.source_gaps and (request.page_id, "questions") not in {
            (row.target_key, row.field_name) for row in request.allowed_mutations}:
        # A later accepted source owner can already supersede the immutable
        # story's older assessment. Project only that exact bound revision;
        # this is not permission for the native grouping owner to answer it.
        baseline = current_story_baseline(before, after.source_gaps, request=request)
        if baseline.source_gaps != after.source_gaps:
            raise CorrectionContractProblem("story_reconciliation_questions_outside_scope")
    validate_question_continuity(after.source_gaps, before.source_gaps)
    validate_entry_question_updates(after.source_gaps, request=request)
    accounted = [q for g in after.groups for q in g.member_quest_keys] + [row.quest_key for row in after.omissions]
    if len(accounted) != len(set(accounted)) or set(accounted) != {q.key for q in quests}:
        raise CorrectionContractProblem("story_reconciliation_quest_universe_changed")


class ReconciledEntryRoute(EditorialModel):
    group_key: Text
    route_key: Text
    successor_route_key: Text


class StoryGroupRevision(EditorialModel):
    group_key: Text
    expected_group_sha256: SHA256


class StoryGroupReconciliationProposal(EditorialModel):
    decision_context_sha256: SHA256
    base_revision_sha256: SHA256
    decision: Literal["merge", "retain"]
    expected_group_sha256: list[StoryGroupRevision]
    expected_pair_decisions_sha256: SHA256
    expected_research_notes_sha256: SHA256
    survivor_group_key: Text | None
    replacement_group: StoryGroup | None
    entry_routes: list[ReconciledEntryRoute]
    pair_decisions_or_null: list[StoryPairDecision] | None
    research_notes_or_null: list[Text] | None
    question_updates: list[EntryQuestionUpdate]
    reason: Text
    evidence_ids: list[Text] = Field(min_length=1)


class StoryGroupReconciliationAdapter:
    wire_model = StoryGroupReconciliationProposal

    def __init__(self, *, baseline: StoryDecisionPayload, request: GuideCorrectionRequest) -> None:
        self._baseline, self._request = baseline.model_dump(mode="json"), request
        self.scope = reconciliation_groups(baseline, request)
        self.context_sha256 = digest({"schema_version": "story_group_reconciliation_context.v1",
            "request_sha256": digest(request.model_dump(mode="json")), "baseline": self._baseline})
        self._last_state = self.initial_state()

    def initial_state(self) -> dict[str, Any]:
        return {"story_decisions": deepcopy(self._baseline), "declined": False, "reason": None}

    def assemble(self, state: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(state["story_decisions"])

    def apply(self, state: dict[str, Any], proposal: StoryGroupReconciliationProposal) -> dict[str, Any]:
        # Each command is a complete replacement over the immutable source
        # groups. The protocol's base revision still binds the current draft,
        # so a source-invalid first merge remains repairable after retirement.
        current = deepcopy(self._baseline)
        groups = {g["key"]: g for g in current["groups"]}
        expected = {row.group_key: row.expected_group_sha256 for row in proposal.expected_group_sha256}
        if (len(expected) != len(proposal.expected_group_sha256)
                or expected != {key: digest(groups[key]) for key in self.scope if key in groups}):
            raise ValueError("Story reconciliation has stale or duplicate group revisions")
        if (proposal.expected_pair_decisions_sha256 != digest(current["pair_decisions"])
                or proposal.expected_research_notes_sha256 != digest(current["research_notes"])):
            raise ValueError("Story reconciliation has stale pair or note revisions")
        if proposal.decision == "retain":
            if (proposal.survivor_group_key is not None or proposal.replacement_group is not None or proposal.entry_routes
                    or proposal.pair_decisions_or_null is not None or proposal.research_notes_or_null is not None
                    or proposal.question_updates):
                raise ValueError("A retained grouping cannot carry mutations")
            candidate = {"story_decisions": deepcopy(self._baseline), "declined": True, "reason": proposal.reason}
        else:
            if proposal.survivor_group_key not in self.scope or proposal.replacement_group is None:
                raise ValueError("Merge requires one authorized existing survivor")
            if proposal.replacement_group.key != proposal.survivor_group_key:
                raise ValueError("Merge cannot invent a surviving group key")
            routes = {(g, e["route_key"]): e for g in self.scope for e in groups[g]["entries"]}
            moves = {(m.group_key, m.route_key): m.successor_route_key for m in proposal.entry_routes}
            if len(moves) != len(proposal.entry_routes) or moves.keys() != routes.keys() or len(set(moves.values())) != len(moves):
                raise ValueError("Merge must map every source route exactly once")
            entries = {e.route_key: e for e in proposal.replacement_group.entries}
            if entries.keys() != set(moves.values()):
                raise ValueError("Merge route mapping changes a source candidate")
            for key, value in routes.items():
                original = StoryEntry.model_validate(value)
                if problem := _entry_change_problem(key[0], proposal.survivor_group_key, original, entries[moves[key]], self._request):
                    raise CorrectionContractProblem(problem)
            current["groups"] = [proposal.replacement_group.model_dump(mode="json") if g["key"] == proposal.survivor_group_key else g
                for g in current["groups"] if g["key"] not in self.scope or g["key"] == proposal.survivor_group_key]
            if proposal.pair_decisions_or_null is not None:
                current["pair_decisions"] = [p.model_dump(mode="json") for p in proposal.pair_decisions_or_null]
            if proposal.research_notes_or_null is not None:
                current["research_notes"] = list(proposal.research_notes_or_null)
            questions = {q["key"]: q for q in current["source_gaps"]}
            if proposal.question_updates and (self._request.page_id, "questions") not in {
                    (row.target_key, row.field_name) for row in self._request.allowed_mutations}:
                raise ValueError("Merge cannot update protected questions")
            for update in proposal.question_updates:
                previous = questions.get(update.question.key)
                if previous is None or digest(previous) != update.expected_question_sha256:
                    raise ValueError("Merge question update is stale or invents a question")
                validate_question_continuity([update.question], [Question.model_validate(previous)])
                questions[update.question.key] = update.question.model_dump(mode="json")
            current["source_gaps"] = list(questions.values())
            before = StoryDecisionPayload.model_validate(self._baseline)
            after = StoryDecisionPayload.model_validate(current)
            # Source-universe keys are already locked by the baseline; the real
            # owner also repeats its full observed-quest validation afterwards.
            keys = {q for g in before.groups for q in g.member_quest_keys} | {o.quest_key for o in before.omissions}
            validate_story_group_reconciliation(before, after, request=self._request,
                quests=[SimpleNamespace(key=key) for key in keys])
            candidate = {"story_decisions": current, "declined": False, "reason": proposal.reason}
        self._last_state = deepcopy(candidate)
        return candidate

    def validate_completed(self) -> None:
        if self._last_state["declined"]:
            raise ValueError("A declined reconciliation is not a completed owner decision")

    def validate_assembled_references(self, payload: StoryDecisionPayload, offered: set[str], refs: set[str]) -> None:
        if self._last_state["declined"]:
            raise ProposalReconsiderationRequired("Story grouping retained after source-backed reconsideration: " + self._last_state["reason"])
        # Commands are checked against their actual literal delivery by stage.
        # Immutable host-held siblings are checked against the baseline above.
        for group in payload.groups:
            if group.key in self.scope:
                validate_evidence_references(group, offered)
                validate_reference_keys(group, refs)
        validate_entry_question_updates(payload.source_gaps, request=self._request)

    def feedback(self, state: dict[str, Any]) -> dict[str, Any]:
        return {"proposal_schema": "story_group_reconciliation_proposal.v1", "editable_groups": [
            {"group": g, "expected_group_sha256": digest(g)} for g in self._baseline["groups"] if g["key"] in self.scope],
            "provisional_replacement": [g for g in state["story_decisions"]["groups"] if g["key"] in self.scope],
            "expected_pair_decisions_sha256": digest(self._baseline["pair_decisions"]),
            "expected_research_notes_sha256": digest(self._baseline["research_notes"]),
            "questions": [{"key": q["key"], "expected_question_sha256": digest(q)}
                for q in self._baseline["source_gaps"]],
            "instruction": "Compare the whole-account and independent-account alternatives using originals. A source-backed retain decision stops this correction without another repair turn; no desired merge or card count is prescribed."}


def reconciliation_selection_sections(context: Mapping[str, Any], *, roots: Mapping[str, Any],
        old_entries: Any, entries: Any, before: Mapping[str, Any] | None = None,
        after: Mapping[str, Any] | None = None) -> frozenset[str]:
    """Verify the exact owner return before retaining unrelated selector choices."""
    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import verify_native_producer
    from pipeline.research.runtime import canonical_bytes

    reference = GuideArtifactBinding.model_validate(context["story_group_reconciliation"])
    receipt = verify_artifact_binding(reference, roots).value
    root = _Root(reference.root_id, roots[reference.root_id])
    if root.read(reference.path, manifested=True)[1] != reference:
        raise ValueError("Story reconciliation selection receipt is not manifested")
    request = parse_correction_request_json(canonical_bytes(root.read("correction/request.json", manifested=True)[0]))
    lineage = root.manifest["frozen"].get("guide_correction_lineage", {})
    if (request.kind != KIND or receipt.get("schema_version") != "story_group_reconciliation.v1"
            or lineage.get("request_sha256") != digest(request.model_dump(mode="json"))
            or receipt.get("request_sha256") != digest(request.model_dump(mode="json"))
            or receipt.get("parent_entries") != context["predecessor"]["entries"]
            or receipt.get("source_discovery") is not False
            or receipt.get("before_story_sha256") != digest(old_entries.story_decisions.model_dump(mode="json"))
            or receipt.get("after_story_sha256") != digest(entries.story_decisions.model_dump(mode="json"))):
        raise ValueError("Story reconciliation selection proof changed")
    phase = _completed_phase(root, receipt["decision_phase"])
    verify_native_producer(root, phase)
    if phase.artifact["payload"] != entries.story_decisions.model_dump(mode="json"):
        raise ValueError("Story reconciliation selection lacks its exact native decision")
    if (old_entries.quests != entries.quests or old_entries.cast != entries.cast
            or old_entries.candidate_inventory != entries.candidate_inventory
            or old_entries.entry_scope_applications != entries.entry_scope_applications
            or old_entries.offered_evidence_ids != entries.offered_evidence_ids):
        raise ValueError("Story reconciliation changed protected selection facts")
    validate_story_group_reconciliation(old_entries.story_decisions, entries.story_decisions,
        request=request, quests=entries.quests)
    if before is not None and after is not None:
        fixed = set(before) - {"story_cards", "maps", "story_groups"}
        if set(before) != set(after) or any(before[key] != after[key] for key in fixed):
            raise ValueError("Story reconciliation changed an unrelated selector input")
    if isinstance(request, GuideCorrectionRequestV4):
        allowed = {(row.target_key, row.field_name) for row in request.allowed_mutations}
        changed_maps = {key for key in old_entries.map_resolutions.keys() | entries.map_resolutions.keys()
            if old_entries.map_resolutions.get(key) != entries.map_resolutions.get(key)}
        if any((key, "map_resolutions") not in allowed for key in changed_maps):
            raise ValueError("Story reconciliation changed an unauthorized map")
        scope = reconciliation_groups(old_entries.story_decisions, request)
        groups = {group.key: group for group in old_entries.story_decisions.groups}
        families = {story_family_id(request.page_id,
            SimpleNamespace(key=groups[key].identity_anchor_quest_key)): key for key in scope}
        old_cards = {card.id: card for card in old_entries.story_cards}
        new_cards = {card.id: card for card in entries.story_cards}
        for key in old_cards.keys() | new_cards.keys():
            old_card, new_card = old_cards.get(key), new_cards.get(key)
            if old_card == new_card:
                continue
            action = "added" if old_card is None else "removed" if new_card is None else "updated"
            card = new_card if new_card is not None else old_card
            owner = families.get(card.story_family_id)
            if request.authoring_policy is None and owner is not None and (request.parent_page_sha256 is None
                    or request.composition_return == "ordinary_quality_recomposition"):
                continue
            if not any(permission.owner_key == owner and permission.collection == "story_invitations"
                    and action in permission.actions
                    and (action == "added" or key in permission.existing_card_ids)
                    for permission in request.authoring_policy.card_permissions):
                raise ValueError("Story reconciliation changed an unauthorized public card")
        return frozenset({"story_invitations"})
    if not entries.map_resolutions.keys() <= old_entries.map_resolutions.keys() or any(
            old_entries.map_resolutions[key] != value for key, value in entries.map_resolutions.items()):
        raise ValueError("Story reconciliation changed a surviving map")
    removed = old_entries.map_resolutions.keys() - entries.map_resolutions.keys()
    allowed = {(row.target_key, row.field_name) for row in request.allowed_mutations}
    if any((key, "map_resolutions") not in allowed for key in removed):
        raise ValueError("Story reconciliation removed an unauthorized map")
    old_cards = {card.id: card for card in old_entries.story_cards}
    if any(card.id not in old_cards or old_cards[card.id] != card for card in entries.story_cards):
        raise ValueError("Story reconciliation changed an existing or invented a public card")
    return frozenset({"story_invitations"})
