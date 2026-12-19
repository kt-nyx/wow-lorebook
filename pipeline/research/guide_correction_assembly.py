"""Freeze bounded correction rights and reproduce their whole-draft assembly.

Native/owner authentication belongs to the caller. These pure helpers still
recheck exact policy, question, selected structure and proof/link relationships.
They perform no saving, dispatch, acquisition, accounting or approval.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, cast

from pydantic import TypeAdapter

from pipeline.addon.guide_v2 import validate_guide
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    AuthorDraftPayload,
    AuthorFieldEvidence,
    BoundAuthorProse,
    GuideSelection,
    LinkRepairPayload,
    LoreLinkOccurrence,
    PreparedDraft,
    PreparedGuidePlan,
    WriterGap,
    _evidence,
    _lore_label_witnesses,
    _validate_bound,
    authored_fields,
    bind_author_prose,
    finalize_bound_links,
    frozen_url_fields,
    prepare_unlinked_draft,
)
from pipeline.research.guide_correction_authoring import (
    AuthorizedCardEdit,
    GuideCorrectionAuthoringReceipt,
    _path_for,
    _stable_field,
    prepare_structural_delta,
    reindex_authoring_metadata,
)
from pipeline.research.guide_correction_output import (
    AddedCharacterOutput,
    AddedLandmarkOutput,
    AddedStoryInvitationOutput,
    AuthoredFieldUpdate,
    AuthorizedCardEditV2,
    AuthorizedGapAllowance,
    AuthorizedGapUpdate,
    ChangedCardOutput,
    CollectionName,
    CorrectionOutputV1,
    EffectiveLinkDerivationV1,
    GuideStructuralDeltaV2,
    StableFieldEvidence,
    StableLoreLink,
    TargetedAuthoringPolicyV2,
    UpdatedCardOutput,
)
from pipeline.research.guide_entries import GuideEntries
from pipeline.research.guide_stories import entry_dependency_quests, story_family_id
from pipeline.research.library import SourceLibrary
from pipeline.research.models import Question
from pipeline.research.runtime import digest

_COLLECTIONS: tuple[CollectionName, ...] = ("landmarks", "story_invitations", "characters")


class TargetedCorrectionProblem(ValueError):
    def __init__(self, code: str, *, required_owner: str) -> None:
        super().__init__(code)
        self.code, self.required_owner = code, required_owner


def _dump(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value.model_dump(mode="json"))


def _entries_hash(entries: GuideEntries) -> str:
    value = TypeAdapter(GuideEntries).dump_python(entries, mode="json")
    for key in ("offered_evidence_ids", "offered_documents"):
        value[key] = sorted(value[key])
    return digest(value)


def _relations(entries: GuideEntries, selection: GuideSelection, *, declared_groups_only: bool = False
        ) -> dict[tuple[CollectionName, str], set[str]]:
    """Use actual card/quest/group/access identities, never prose or indices."""
    result: dict[tuple[CollectionName, str], set[str]] = {}
    quests = {quest.key: quest for quest in entries.quests}
    for collection in _COLLECTIONS:
        for card in getattr(selection, collection):
            keys = set() if declared_groups_only else {card.id}
            if collection == "story_invitations":
                if not declared_groups_only:
                    keys.update({card.entry_ref, card.entry_variant_id, card.story_family_id})
                for group in entries.story_decisions.groups if entries.story_decisions else ():
                    anchor = quests.get(group.identity_anchor_quest_key)
                    if anchor is None or story_family_id(selection.page_id, anchor) != card.story_family_id:
                        continue
                    for entry in group.entries:
                        route = card.story_family_id + "-" + entry.route_key
                        resolution = entries.map_resolutions.get(route)
                        if (entry.quest_key != card.entry_ref or resolution is None
                                or resolution.target != card.map_target or resolution.faction != card.faction):
                            continue
                        keys.add(group.key)
                        if not declared_groups_only:
                            keys.update({entry.route_key, route})
                            keys.update(quest.key for quest in entry_dependency_quests(entry, entries.quests))
            result[collection, card.id] = keys
    return result


def freeze_structural_delta(
    *, policy: TargetedAuthoringPolicyV2, prior_draft: AuthorDraftPayload,
    parent_selection: GuideSelection, selection: GuideSelection,
    edits: Collection[AuthorizedCardEdit | AuthorizedCardEditV2],
    owner_questions: Collection[Question], parent_entries: GuideEntries, entries: GuideEntries,
) -> GuideStructuralDeltaV2:
    policy = TargetedAuthoringPolicyV2.model_validate(_dump(policy))
    prior_draft = AuthorDraftPayload.model_validate(_dump(prior_draft))
    if (policy.prior_draft_sha256 != digest(_dump(prior_draft))
            or policy.parent_selection_sha256 != digest(_dump(parent_selection))):
        raise ValueError("Targeted policy names a stale protected draft or parent selection")
    rows = [AuthorizedCardEditV2.model_validate(_dump(edit)) for edit in edits]
    legacy = [AuthorizedCardEdit.model_validate(_dump(edit)) for edit in rows]
    if rows:
        prepare_structural_delta(prior_draft, parent_selection=parent_selection, selection=selection, edits=legacy)
    else:
        # A warning-only response has no card-writing slot. Verify the whole
        # selected structure explicitly without manufacturing a V1 card edit.
        before = parent_selection.model_dump(mode="json", exclude={"inventory_complete", "inventory_gaps"})
        after = selection.model_dump(mode="json", exclude={"inventory_complete", "inventory_gaps"})
        for collection in _COLLECTIONS:
            before[collection] = sorted(before[collection], key=lambda item: item["id"])
            after[collection] = sorted(after[collection], key=lambda item: item["id"])
        if before != after:
            raise TargetedCorrectionProblem("Warning-only correction changed unauthorized selected structure", required_owner=policy.owner)
    before_relations, after_relations = _relations(parent_entries, parent_selection), _relations(entries, selection)
    order: dict[Any, list[str]] = {}
    for collection in _COLLECTIONS:
        old = [card.id for card in getattr(prior_draft.page, collection, [])]
        selected = [card.id for card in getattr(selection, collection)]
        order[collection] = [card for card in old if card in selected] + [card for card in selected if card not in old]
    for edit in rows:
        relation = (before_relations if edit.action == "removed" else after_relations).get((edit.collection, edit.card_id), set())
        permissions = [p for p in policy.card_permissions if p.collection == edit.collection and edit.action in p.actions
            and p.owner_key in relation and (edit.action == "added" or not p.existing_card_ids or edit.card_id in p.existing_card_ids)]
        if not permissions or (edit.action == "updated" and not any(
                set(edit.allowed_authored_suffixes) <= set(p.allowed_authored_suffixes) for p in permissions)):
            raise TargetedCorrectionProblem("Card edit is outside its exact owning policy", required_owner=policy.owner)
    questions = {question.key: question for question in owner_questions}
    gaps = {gap.key: gap for gap in prior_draft.writer_gaps}
    if len(questions) != len(tuple(owner_questions)) or len(gaps) != len(prior_draft.writer_gaps):
        raise ValueError("Targeted correction requires unique owner questions and old gap keys")
    allowances = []
    for permission in policy.gap_permissions:
        gap, question = gaps.get(permission.prior_gap_key), questions.get(permission.question_key)
        if gap is None or question is None or digest(_dump(gap)) != permission.prior_gap_sha256:
            raise TargetedCorrectionProblem("Gap permission has a missing or stale exact old row/question", required_owner=policy.owner)
        candidates = [(key, keys & set(question.affected_keys)) for key, keys in after_relations.items()
            if key[0] == permission.collection and keys & set(question.affected_keys)
            and any(p.collection == key[0] and p.owner_key in keys for p in policy.card_permissions)]
        if not candidates:
            raise TargetedCorrectionProblem("Gap ownership is missing or ambiguous across affected cards", required_owner=policy.owner)
        if len(candidates) > 1:
            # Dependencies can connect unrelated stories. Only an actual
            # declared group can own this shared, nonrelocating section note.
            groups = _relations(entries, selection, declared_groups_only=True)
            common = set.intersection(*(groups[key] for key, _ in candidates))
            if permission.allow_relocation or gap.field_path != "/" + permission.collection or not common:
                raise TargetedCorrectionProblem("Gap ownership is ambiguous for relocation or an indexed warning", required_owner=policy.owner)
            card_ids = [card for card in order[permission.collection] if (permission.collection, card) in {key for key, _ in candidates}]
            allowances.append(AuthorizedGapAllowance(prior_gap_key=gap.key, prior_gap_sha256=digest(_dump(gap)),
                question_key=question.key, question_sha256=digest(_dump(question)), collection=permission.collection,
                card_id=None, card_ids=card_ids, field_suffix="", field_path=gap.field_path, relation_keys=sorted(common)))
            continue
        (collection, card_id), keys = candidates[0]
        old_key = _stable_field(prior_draft.page, gap.field_path)
        if old_key[0] and old_key[:2] != (collection, card_id):
            related = before_relations.get(cast(tuple[CollectionName, str], old_key[:2]), set()) & set(question.affected_keys)
            if old_key[1] in order[old_key[0]] or not permission.allow_relocation or not related:
                raise TargetedCorrectionProblem("Indexed warning differs from its owning affected card", required_owner=policy.owner)
        suffix = old_key[2] if old_key[:2] == (collection, card_id) else ""
        if permission.allow_relocation:
            path = f"/{collection}/{order[collection].index(card_id)}" + ("/" + suffix if suffix else "")
        elif old_key[0]:
            if old_key[1] not in order[old_key[0]]:
                raise TargetedCorrectionProblem("Removed card leaves an owned warning without a surviving location", required_owner=policy.owner)
            path = f"/{old_key[0]}/{order[old_key[0]].index(old_key[1])}" + ("/" + old_key[2] if old_key[2] else "")
        else:
            path = gap.field_path
        allowances.append(AuthorizedGapAllowance(prior_gap_key=gap.key, prior_gap_sha256=digest(_dump(gap)),
            question_key=question.key, question_sha256=digest(_dump(question)), collection=collection,
            card_id=card_id, card_ids=[card_id], field_suffix=suffix, field_path=path, relation_keys=sorted(keys)))
    # The generic reindexer drops records whose card was removed. That is fine
    # for card prose metadata, but never implicit permission to delete a warning.
    allowed_gap_keys = {row.prior_gap_key for row in allowances}
    for gap in prior_draft.writer_gaps:
        key = _stable_field(prior_draft.page, gap.field_path)
        if key[0] and key[1] not in order[key[0]] and gap.key not in allowed_gap_keys:
            raise TargetedCorrectionProblem("Removed card would orphan an unrelated warning", required_owner=policy.owner)
    return GuideStructuralDeltaV2(policy_sha256=digest(_dump(policy)), prior_draft_sha256=digest(_dump(prior_draft)),
        parent_selection_sha256=digest(_dump(parent_selection)), successor_selection_sha256=digest(_dump(selection)),
        parent_entries_sha256=_entries_hash(parent_entries), successor_entries_sha256=_entries_hash(entries),
        edits=rows, assembly_order=order, gap_allowances=allowances)


@dataclass(frozen=True)
class TargetedAssemblyResult:
    draft: AuthorDraftPayload
    bound: BoundAuthorProse
    prepared: PreparedDraft
    path_map: dict[str, str]
    effective_lore_links: tuple[LoreLinkOccurrence, ...]
    effective_link_derivation: EffectiveLinkDerivationV1
    structural_delta_sha256: str
    correction_output_sha256: str


def _set_leaf(value: dict[str, Any], suffix: str, text: str) -> None:
    keys = suffix.split("/")
    for key in keys[:-1]:
        value = value.setdefault(key, {})
    value[keys[-1]] = text


def _required_path(page: Any, key: tuple[str, str, str]) -> str:
    path = _path_for(page, key)
    if path is None:
        raise ValueError("Correction metadata names a missing final card")
    return path


def _card_structure(old: Any, spec: Any, collection: str) -> dict[str, Any]:
    value = _dump(old)
    structure = _dump(spec)
    if collection != "characters":
        value.update(structure)
        return value
    for identity, portrait in (("default_identity", "default"), ("revealed_identity", "revealed")):
        part = structure.pop(identity)
        if part is None:
            value[portrait] = None
        else:
            part.pop("approved_names", None)
            value[portrait] = {**(value.get(portrait) or {}), **part}
    value.update(structure)
    return value


def _old_effective(
    prior: BoundAuthorProse, prepared: PreparedDraft, repair: LinkRepairPayload | None,
    derivation: EffectiveLinkDerivationV1 | GuideCorrectionAuthoringReceipt | None, library: SourceLibrary,
) -> list[LoreLinkOccurrence]:
    if (prepared.bound_prose_sha256 != prior.bound_prose_sha256 or prepared.draft_sha256 != prior.original_draft_sha256):
        raise ValueError("Retained prepared manuscript belongs to another bound draft")
    if derivation is None:
        if repair is not None and repair.bound_prose_sha256 != prior.bound_prose_sha256:
            raise ValueError("Retained repair belongs to another original bound manuscript")
        proposals = repair.lore_links if repair is not None else prior.draft.lore_links
    else:
        if derivation.successor_bound_prose_sha256 != prior.bound_prose_sha256 or prepared.link_assembly is None:
            raise ValueError("Retained effective derivation belongs to another current bound manuscript")
        proposals = prepared.link_assembly.original_proposals
        if isinstance(derivation, EffectiveLinkDerivationV1):
            if (derivation.successor_raw_proposals_sha256 != digest([_dump(row) for row in prior.draft.lore_links])
                    or derivation.effective_proposals_sha256 != digest([_dump(row) for row in proposals])
                    or (repair is not None and derivation.retained_repair_sha256 != digest(_dump(repair)))):
                raise ValueError("Retained host effective proposals changed")
        elif (derivation.successor_raw_link_intentions_sha256 != digest([_dump(row) for row in prior.draft.lore_links])
                or derivation.compiled_link_proposals_sha256 != prepared.link_proposals_sha256
                or derivation.retained_link_repair_sha256 != (digest(_dump(repair)) if repair else None)
                or (repair is not None and repair.bound_prose_sha256 != derivation.original_bound_prose_sha256)):
            raise ValueError("Retained binding-only effective repair lineage changed")
    try:
        reproduced = finalize_bound_links(prior, list(proposals), library=library)
    except ValueError:
        if prepared.status != "links_pending" or repair is not None or derivation is not None:
            raise
        if prepared.page != prior.draft.page:
            raise ValueError("Pending retained manuscript differs from its plain bound page") from None
    else:
        if reproduced != prepared:
            raise ValueError("Retained effective proposals do not reproduce the exact old prepared manuscript")
    return [row.model_copy(deep=True) for row in proposals]


HOST_STRUCTURAL_SOURCE_POLICY = "qualified_host_structural_original_closure.v1"


def _host_structural_source_packet(packet: dict[str, Any], *, library: Any,
        required_ids: set[str], qualified_records: Mapping[str, dict[str, Any]]) -> tuple[dict[str, Any], set[str]]:
    """Bind precisely the host's retained/metadata proof and attached context.

    These originals came from qualified owners, not a new writer. Never fill
    this closure from global cached reads or the rest of an optional handoff.
    """
    from pipeline.research.guide_delivery import packet_original_records, validate_original_records
    from pipeline.research.guide_research import select_guide_sources
    from pipeline.research.packets import _with_context

    if required_ids - qualified_records.keys():
        raise ValueError("Host structural source closure lacks qualified original bytes")
    validate_original_records(library, qualified_records)
    closure = _with_context(qualified_records, required_ids)
    marker = packet.get("host_structural_source_closure", {})
    if marker.get("policy") != HOST_STRUCTURAL_SOURCE_POLICY:
        raise ValueError("Host structural source projection requires its explicit origin")
    expected = {"policy": HOST_STRUCTURAL_SOURCE_POLICY, "required_evidence_ids": sorted(required_ids),
        "context_evidence_ids": sorted(closure - required_ids)}
    if marker != {"policy": HOST_STRUCTURAL_SOURCE_POLICY} and marker != expected:
        raise ValueError("Host structural source closure changed its qualified roots or context")
    result = deepcopy(packet)
    recipe = packet.get("source_selection", {})
    result.update(select_guide_sources(library, offered_evidence_ids=closure, required_evidence_ids=closure,
        max_chars=recipe.get("source_max_chars", 40000), max_records=recipe.get("source_max_records", 1024)))
    # The previous selector's audit describes its old model-oriented handoff,
    # not this compiler's source partition. Keep actual model receipts intact.
    result.pop("owner_input_handoff", None)
    result["host_structural_source_closure"] = expected
    if set(packet_original_records(result)) != closure:
        raise ValueError("Host structural packet differs from its exact declared source closure")
    return result, closure


def assemble_correction_output(
    output: CorrectionOutputV1, *, policy: TargetedAuthoringPolicyV2, delta: GuideStructuralDeltaV2,
    prior_bound: BoundAuthorProse, prior_prepared: PreparedDraft, retained_link_repair: LinkRepairPayload | None,
    parent_selection: GuideSelection, selection: GuideSelection, prepared_plan: PreparedGuidePlan,
    owner_questions: Collection[Question], parent_entries: GuideEntries, entries: GuideEntries, library: SourceLibrary,
    fresh_offered_evidence_ids: Collection[str], retained_authorized_evidence_ids: Collection[str],
    lore_targets: list[ApprovedLoreTarget], source_packet: dict[str, Any],
    host_source_records: Mapping[str, dict[str, Any]] | None = None,
    retained_link_derivation: EffectiveLinkDerivationV1 | GuideCorrectionAuthoringReceipt | None = None,
) -> TargetedAssemblyResult:
    _validate_bound(prior_bound, library)
    if prior_bound.selection_sha256 != digest(_dump(parent_selection)):
        raise ValueError("Targeted correction parent selection differs from protected bound manuscript")
    expected = freeze_structural_delta(policy=policy, prior_draft=prior_bound.draft,
        parent_selection=parent_selection, selection=selection, edits=delta.edits,
        owner_questions=owner_questions, parent_entries=parent_entries, entries=entries)
    if delta != expected:
        raise ValueError("Targeted correction frozen allowance changed")
    output = CorrectionOutputV1.model_validate(_dump(output))
    if (output.prior_draft_sha256 != delta.prior_draft_sha256
            or output.structural_delta_sha256 != digest(_dump(delta))):
        raise ValueError("Correction output names a stale protected draft or structural delta")
    prior = prior_bound.draft
    effective = _old_effective(prior_bound, prior_prepared, retained_link_repair, retained_link_derivation, library)
    edits_by_key = {(edit.collection, edit.card_id): edit for edit in delta.edits}
    expected_outputs = {key: edit for key, edit in edits_by_key.items()
                        if edit.action == "added" or (edit.action == "updated" and edit.allowed_authored_suffixes)}
    outputs = {(row.collection, row.card_id): row for row in output.card_outputs}
    if len(outputs) != len(output.card_outputs) or outputs.keys() != expected_outputs.keys():
        raise ValueError("Correction output contains missing, extra or duplicate cards")
    data = deepcopy(_dump(prior.page))
    for collection in _COLLECTIONS:
        old_cards = {card.id: card for card in getattr(prior.page, collection, [])}
        specs = {card.id: card for card in getattr(selection, collection)}
        cards = []
        for card_id in delta.assembly_order[collection]:
            item, edit = outputs.get((collection, card_id)), edits_by_key.get((collection, card_id))
            if edit is not None and edit.action == "added":
                if isinstance(item, UpdatedCardOutput) or item is None or item.card.id != card_id:
                    raise ValueError("An added card requires its exact typed card output")
                value = _dump(item.card)
            else:
                value = _card_structure(old_cards[card_id], specs[card_id], collection) if edit is not None else _dump(old_cards[card_id])
                if edit is not None and edit.allowed_authored_suffixes:
                    if not isinstance(item, UpdatedCardOutput):
                        raise ValueError("An updated card accepts only its authorized authored fields")
                    fields = {row.field_suffix: row.value for row in item.authored_fields}
                    if len(fields) != len(item.authored_fields) or set(fields) != set(edit.allowed_authored_suffixes):
                        raise ValueError("Updated card has missing, duplicate or off-target authored fields")
                    for suffix, text in fields.items():
                        _set_leaf(value, suffix, text)
            cards.append(value)
        if collection in data:
            data[collection] = cards
    page = validate_guide(data)
    before_fields = {_stable_field(prior.page, path): text for path, text in authored_fields(prior.page).items()}
    after_fields = {_stable_field(page, path): text for path, text in authored_fields(page).items()}
    for field_key in before_fields.keys() | after_fields.keys():
        edit = edits_by_key.get(cast(tuple[CollectionName, str], field_key[:2]))
        is_permitted = edit is not None and (edit.action in {"added", "removed"} or field_key[2] in edit.allowed_authored_suffixes)
        if not is_permitted and before_fields.get(field_key) != after_fields.get(field_key):
            raise ValueError("Host assembly changed an untouched authored field: " + str(field_key))
    reindexed = reindex_authoring_metadata(prior, page)
    touched: set[tuple[str, str, str]] = set()
    all_fields = authored_fields(page)
    url_fields = frozen_url_fields(page)
    old_urls = {_stable_field(prior.page, path): value for path, value in frozen_url_fields(prior.page).items()}
    new_urls = {_stable_field(page, path): value for path, value in url_fields.items()}
    touched.update(key for key in old_urls.keys() | new_urls.keys() if old_urls.get(key) != new_urls.get(key))
    new_evidence: list[AuthorFieldEvidence] = []
    new_links: list[LoreLinkOccurrence] = []
    by_target = {target.id: target for target in lore_targets}
    for key, item in outputs.items():
        edit = expected_outputs[key]
        suffixes = ({_stable_field(page, path)[2] for path in all_fields if _stable_field(page, path)[:2] == key}
                    if edit.action == "added" else set(edit.allowed_authored_suffixes))
        touched.update((*key, suffix) for suffix in suffixes)
        proofs = {row.field_suffix: row for row in item.field_evidence}
        permitted = suffixes | {_stable_field(page, path)[2] for path, value in url_fields.items()
            if _stable_field(page, path)[:2] == key and (edit.action == "added" or old_urls.get((*key, _stable_field(page, path)[2])) != value)}
        if (len(proofs) != len(item.field_evidence) or not suffixes <= proofs.keys() or proofs.keys() - permitted):
            raise ValueError("Changed card proof must cover exactly its owned authored fields")
        for proof_row in item.field_evidence:
            _evidence(library, proof_row.evidence_ids, fresh_offered_evidence_ids)
            path = _required_path(page, (*key, proof_row.field_suffix))
            new_evidence.append(AuthorFieldEvidence(field_path=path, evidence_ids=proof_row.evidence_ids))
            touched.add((*key, proof_row.field_suffix))
        for link_row in item.lore_links:
            if link_row.field_suffix not in suffixes:
                raise ValueError("Changed link is outside its authorized authored field")
            _evidence(library, link_row.context_evidence_ids, fresh_offered_evidence_ids)
            target = by_target.get(link_row.target_id)
            if target is not None:
                # Full compilation judges the phrase. Before unioning old IDs,
                # establish that this chosen target's original proofs were fresh.
                _lore_label_witnesses([target], library=library, offered_evidence_ids=fresh_offered_evidence_ids)
            new_links.append(LoreLinkOccurrence(field_path=_required_path(page, (*key, link_row.field_suffix)),
                **link_row.model_dump(mode="json", exclude={"field_suffix"})))
        if len({row.model_dump_json() for row in item.lore_links}) != len(item.lore_links):
            raise ValueError("Changed card repeats an identical link intention")
    def kept(rows: Collection[Any]) -> list[Any]:
        return [row for row in rows if _stable_field(page, row.field_path) not in touched]
    evidence = kept(reindexed.field_evidence) + new_evidence
    raw_links = kept(reindexed.lore_links) + new_links
    allowances = {row.prior_gap_key: row for row in delta.gap_allowances}
    updates = {row.gap_key: row for row in output.gap_updates}
    if len(updates) != len(output.gap_updates) or updates.keys() != allowances.keys():
        raise ValueError("Correction output has missing, extra or duplicate owned gap updates")
    old_gaps = {gap.key: gap for gap in reindexed.writer_gaps}
    gaps = []
    for warning in prior.writer_gaps:
        update = updates.get(warning.key)
        if update is None:
            if warning.key not in old_gaps:
                raise TargetedCorrectionProblem("A removed card orphaned its old warning", required_owner=policy.owner)
            gaps.append(old_gaps[warning.key])
        else:
            allowance = allowances[warning.key]
            if (update.collection, update.card_id, update.field_suffix) != (
                    allowance.collection, allowance.card_id, allowance.field_suffix):
                raise ValueError("Gap update names another owning card or field")
            _evidence(library, update.evidence_ids, fresh_offered_evidence_ids)
            gaps.append(WriterGap(key=warning.key, material=warning.material, field_path=allowance.field_path,
                explanation=update.explanation, evidence_ids=update.evidence_ids))
    draft = AuthorDraftPayload(page=page, field_evidence=evidence, lore_links=raw_links, writer_gaps=gaps)
    # Retained metadata remains under authenticated retained authority. Fresh
    # rows above were checked before this union can make their IDs available.
    for row in (*kept(reindexed.field_evidence), *kept(reindexed.lore_links),
                *(gap for gap in reindexed.writer_gaps if gap.key not in updates)):
        _evidence(library, getattr(row, "evidence_ids", getattr(row, "context_evidence_ids", [])), retained_authorized_evidence_ids)
    offered = set(retained_authorized_evidence_ids) | set(fresh_offered_evidence_ids)
    if host_source_records is not None:
        if fresh_offered_evidence_ids or output.card_outputs or output.gap_updates:
            raise ValueError("Host structural source closure cannot acquire native writer work")
        source_packet, offered = _host_structural_source_packet(source_packet, library=library,
            required_ids=offered, qualified_records=host_source_records)
    bound = bind_author_prose(draft, prepared_plan=prepared_plan, selection=selection, library=library,
        offered_evidence_ids=offered, lore_targets=lore_targets, source_packet=source_packet)
    effective_links: list[LoreLinkOccurrence] = []
    preserved = []
    for row in effective:
        stable_key = _stable_field(prior.page, row.field_path)
        effective_path = _path_for(page, stable_key)
        if effective_path is not None and stable_key not in touched:
            old_target = next((target for target in prior_bound.lore_targets if target.id == row.target_id), None)
            new_target = by_target.get(row.target_id)
            if old_target is None or new_target is None or old_target.wiki_url != new_target.wiki_url:
                raise ValueError("Preserved effective link changed its original target identity")
            effective_links.append(row.model_copy(update={"field_path": effective_path}, deep=True))
            preserved.append(stable_key)
    effective_links += new_links
    try:
        prepared = finalize_bound_links(bound, effective_links, library=library)
    except ValueError as error:
        prepared = prepare_unlinked_draft(bound, str(error))
    derivation = EffectiveLinkDerivationV1(original_bound_prose_sha256=prior_bound.bound_prose_sha256,
        original_raw_proposals_sha256=digest([_dump(row) for row in prior.lore_links]),
        retained_repair_sha256=digest(_dump(retained_link_repair)) if retained_link_repair else None,
        retained_derivation_sha256=digest(_dump(retained_link_derivation)) if retained_link_derivation else None,
        original_effective_proposals_sha256=digest([_dump(row) for row in effective]),
        successor_bound_prose_sha256=bound.bound_prose_sha256,
        successor_raw_proposals_sha256=digest([_dump(row) for row in raw_links]),
        effective_proposals_sha256=digest([_dump(row) for row in effective_links]),
        path_map=reindexed.path_map, preserved_fields=preserved)
    return TargetedAssemblyResult(draft, bound, prepared, reindexed.path_map, tuple(effective_links), derivation,
        digest(_dump(delta)), digest(_dump(output)))


def extract_correction_output(
    candidate: AuthorDraftPayload, *, prior_draft: AuthorDraftPayload, delta: GuideStructuralDeltaV2,
) -> CorrectionOutputV1:
    """Extract allowed stable IDs from an authenticated old whole-page response.

    This does not authenticate the candidate or accept unrelated old-field drift.
    The returned response must still pass ordinary current assembly and delivery.
    """
    candidate = AuthorDraftPayload.model_validate(_dump(candidate))
    if digest(_dump(prior_draft)) != delta.prior_draft_sha256:
        raise ValueError("Candidate extraction names a stale protected manuscript")
    cards: list[ChangedCardOutput] = []
    for edit in delta.edits:
        if edit.action == "removed":
            continue
        matches = [card for card in getattr(candidate.page, edit.collection) if card.id == edit.card_id]
        if len(matches) != 1:
            raise ValueError("Saved candidate lacks its one exact permitted card")
        evidence = [StableFieldEvidence(field_suffix=_stable_field(candidate.page, row.field_path)[2],
            evidence_ids=row.evidence_ids) for row in candidate.field_evidence
            if _stable_field(candidate.page, row.field_path)[:2] == (edit.collection, edit.card_id)]
        links = [StableLoreLink(field_suffix=_stable_field(candidate.page, row.field_path)[2],
            **row.model_dump(mode="json", exclude={"field_path"})) for row in candidate.lore_links
            if _stable_field(candidate.page, row.field_path)[:2] == (edit.collection, edit.card_id)]
        if edit.action == "added":
            model = {"landmarks": AddedLandmarkOutput, "story_invitations": AddedStoryInvitationOutput,
                     "characters": AddedCharacterOutput}[edit.collection]
            cards.append(model(card_id=edit.card_id, card=matches[0], field_evidence=evidence, lore_links=links))
        else:
            fields = {_stable_field(candidate.page, path)[2]: text for path, text in authored_fields(candidate.page).items()
                      if _stable_field(candidate.page, path)[:2] == (edit.collection, edit.card_id)}
            before_urls = {_stable_field(prior_draft.page, path): value for path, value in frozen_url_fields(prior_draft.page).items()}
            metadata_suffixes = set(edit.allowed_authored_suffixes) | {
                _stable_field(candidate.page, path)[2] for path, value in frozen_url_fields(candidate.page).items()
                if _stable_field(candidate.page, path)[:2] == (edit.collection, edit.card_id)
                and before_urls.get(_stable_field(candidate.page, path)) != value}
            cards.append(UpdatedCardOutput(collection=edit.collection, card_id=edit.card_id,
                authored_fields=[AuthoredFieldUpdate(field_suffix=suffix, value=fields[suffix]) for suffix in edit.allowed_authored_suffixes],
                field_evidence=[row for row in evidence if row.field_suffix in metadata_suffixes],
                lore_links=[row for row in links if row.field_suffix in edit.allowed_authored_suffixes]))
    gaps = []
    for allowance in delta.gap_allowances:
        matches = [gap for gap in candidate.writer_gaps if gap.key == allowance.prior_gap_key]
        if len(matches) != 1:
            raise ValueError("Saved candidate lacks its one exact permitted warning")
        old = next(gap for gap in prior_draft.writer_gaps if gap.key == allowance.prior_gap_key)
        gap = matches[0]
        if gap.material != old.material:
            raise ValueError("Saved candidate changed warning materiality")
        key = _stable_field(candidate.page, gap.field_path)
        if allowance.card_id is None and gap.field_path != allowance.field_path:
            raise ValueError("Saved candidate relocated a shared section warning to one card")
        if key[:2] != (allowance.collection, allowance.card_id) or key[2] != allowance.field_suffix:
            # An unrelocated old section note may be retained only at its exact old path.
            if gap.field_path != old.field_path or allowance.field_path != old.field_path:
                raise ValueError("Saved candidate warning names another owning card")
        gaps.append(AuthorizedGapUpdate(gap_key=gap.key, explanation=gap.explanation, evidence_ids=gap.evidence_ids,
            collection=allowance.collection, card_id=allowance.card_id, field_suffix=allowance.field_suffix))
    return CorrectionOutputV1(prior_draft_sha256=delta.prior_draft_sha256, structural_delta_sha256=digest(_dump(delta)),
        card_outputs=cards, gap_updates=gaps)
