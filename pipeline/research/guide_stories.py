"""Source-observed quest structure, semantic story decisions and proven entries.

Graph connectivity is a research aid, not an editorial rule. A model considers
the actual accounts and can merge disconnected threads or split connected ones.
The host checks identities and proof access; independent review must still judge
whether a story is major, its opening is correct, and its invitation is safe.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection
from hashlib import sha256
from typing import Annotated, Any, Literal, cast
from urllib.parse import quote, urljoin

from pydantic import Field, field_validator, model_validator

from pipeline.contracts.guide_v2 import ID, RichText, StoryInvitation, WikiURL
from pipeline.discovery.quest_record import _all_links, _link_mode
from pipeline.research.guide_entry_scope import EntryScopeApplication, EntryScopeOwner
from pipeline.research.guide_inventory import _links_in_excerpt, _url
from pipeline.research.guide_maps import MapResolution, OpeningContactProof, _records
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.guide_quest_offers import QuestOfferVariant, validate_offer_variant
from pipeline.research.library import SourceLibrary
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest
from pipeline.research.wire import compact_source_records


class QuestRelation(EditorialModel):
    direction: Literal["previous", "next", "breadcrumb", "mirror"]
    targets: list[Text]
    mode: Literal["unknown", "single", "any_of", "all_of"]
    evidence_ids: list[Text]
    raw_value: str = ""
    provenance: Literal["observed_field"] = "observed_field"


class QuestObservation(EditorialModel):
    key: ID
    quest_id: Annotated[int, Field(gt=0)] | None
    observed_quest_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list)
    title: Text
    wiki_url: WikiURL
    document_id: Text
    evidence_ids: list[Text]
    faction: Literal["alliance", "horde", "shared", "unknown"]
    faction_evidence_ids: list[Text]
    headings: list[Text]
    relations: list[QuestRelation]
    giver_text: str | None
    giver_evidence_ids: list[Text]
    field_evidence: dict[str, list[Text]]
    gaps: list[Text]
    entry_gaps: list[Text] = Field(default_factory=list)
    entry_issues: list[QuestEntryIssue] = Field(default_factory=list)
    offer_variants: list[QuestOfferVariant] = Field(default_factory=list)


class QuestEntryIssue(EditorialModel):
    code: Literal["identity", "giver", "faction", "partial", "predecessor"]
    evidence_ids: list[Text]
    reason: Text


def observe_quests(library: SourceLibrary, offered_evidence_ids: Collection[str], *,
                   offer_variants: Collection[QuestOfferVariant] = (),
                   prior_quests: Collection[QuestObservation] = ()) -> list[QuestObservation]:
    """Normalize only complete, actually offered original quest fields.

    Reuse the legacy pure link/conjunction parsers, never its faction defaults,
    size-based graph splitting, significance scores or keyword anchor picker.
    Absent fields and ambiguous conjunctions remain unknown.
    """
    if referenced_evidence(*prior_quests) - set(offered_evidence_ids):
        raise ValueError("Continued quest observations are missing prior original evidence")
    for previous in prior_quests:
        for earlier in previous.offer_variants:
            candidates = [variant for variant in offer_variants if variant.id == earlier.id]
            if (len(candidates) != 1 or any(getattr(candidates[0], name) != getattr(earlier, name)
                    for name in ("document_id", "quest_id", "anchor_arguments", "capture_digest", "raw_sha256"))
                    or set(earlier.evidence_ids) - set(candidates[0].evidence_ids)):
                raise ValueError("Continued quest observations dropped or changed a prior offer binding")
    # Qualification/context passages may share the research pool without being
    # citable quest fields. Strict admission still applies to every such field.
    field_ids = [eid for eid in sorted(offered_evidence_ids)
                 if (row := library.record(eid)).get("field_id") is not None
                 and row.get("field_group", "").strip().casefold() in {"questbox", "quest box", "infobox quest"}]
    records = _records(library, field_ids, offered_evidence_ids)
    documents: dict[str, list[dict]] = {}
    for record in records.values():
        if record.get("field_group", "").strip().casefold() in {"questbox", "quest box", "infobox quest"}:
            documents.setdefault(record["document_id"], []).append(record)
    observations = []
    for doc, rows in documents.items():
        fields: dict[str, list[dict]] = {}
        gaps, entry_gaps, entry_issues = [], [], []
        by_field: dict[str, list[dict]] = {}
        for row in rows:
            by_field.setdefault(row["field_id"], []).append(row)
        for field_rows in by_field.values():
            row = field_rows[0]
            # Partial field values cannot silently become complete prerequisites.
            unit = getattr(library, "_field_units", {}).get(doc, {}).get(row.get("field_id"))
            complete = [row for row in field_rows if unit is not None and row["start"] == 0 and row["end"] == len(unit["text"])]
            if not complete:
                gaps.append("An offered quest field is partial; reread its complete value")
                if row["field_name"].strip().casefold() in {"previous", "prev", "prerequisites", "side", "faction", "id", "questid", "quest id", "start", "giver", "questgiver", "quest giver", "requirements", "requires", "race", "races", "class", "classes"}:
                    entry_gaps.append("An initial-entry prerequisite/identity/eligibility field is only partially read")
                    entry_issues.append(QuestEntryIssue(code="partial", evidence_ids=[row["evidence_id"]],
                                                        reason=entry_gaps[-1]))
                continue
            row = complete[0]
            fields.setdefault(row["field_name"].strip().casefold(), []).append(row)
        header = library.documents[doc]
        ids = {int(value) for name in ("id", "quest id", "questid") for row in fields.get(name, [])
               if re.fullmatch(r"\s*\d+(?:\s*,\s*\d+)*\s*", row["text"])
               for value in row["text"].split(",") if int(value) > 0}
        quest_id = next(iter(ids)) if len(ids) == 1 else None
        if len(ids) > 1:
            gaps.append("Multiple original quest IDs lack a unique ID-to-route mapping")
            entry_gaps.append(gaps[-1])
            entry_issues.append(QuestEntryIssue(code="identity", evidence_ids=[row["evidence_id"]
                for name in ("id", "quest id", "questid") for row in fields.get(name, [])], reason=gaps[-1]))
        faction_values = set()
        faction_rows = fields.get("side", []) + fields.get("faction", [])
        for row in faction_rows:
            value = re.sub(r"[{}\[\]]", "", row["text"]).strip().casefold()
            faction_values.add({"alliance": "alliance", "horde": "horde", "both": "shared", "shared": "shared",
                                "alliance and horde": "shared", "alliance/horde": "shared", "neutral": "shared"}.get(value, "unknown"))
        faction = next(iter(faction_values)) if len(faction_values) == 1 else "unknown"
        if faction == "unknown":
            gaps.append("Faction eligibility absent, conflicting or unrecognized; not assumed shared")
            entry_gaps.append(gaps[-1])
            entry_issues.append(QuestEntryIssue(code="faction", evidence_ids=[row["evidence_id"]
                for row in faction_rows], reason=gaps[-1]))
        relations = []
        for field, direction in [("previous", "previous"), ("prev", "previous"), ("next", "next"),
                                 ("breadcrumb", "breadcrumb"), ("breadcrumbs", "breadcrumb"), ("mirror", "mirror"),
                                 ("other-faction", "mirror")]:
            for row in fields.get(field, []):
                targets = _all_links(row["text"])
                relations.append(QuestRelation(direction=cast(Literal["previous", "next", "breadcrumb", "mirror"], direction), targets=[urljoin(header["url"],
                    "/wiki/" + quote(title.replace(" ", "_"), safe="/:")) for title in targets],
                    mode=_link_mode(row["text"], targets), evidence_ids=[row["evidence_id"]], raw_value=row["text"]))
                if len(targets) > 1 and relations[-1].mode == "unknown":
                    gaps.append("A multi-quest relationship has no explicit AND/OR semantics")
                    if direction == "previous":
                        entry_gaps.append(gaps[-1])
                        entry_issues.append(QuestEntryIssue(code="predecessor", evidence_ids=[row["evidence_id"]],
                                                           reason=gaps[-1]))
                if direction == "previous" and not targets and row["text"].strip().casefold() not in {"", "none", "n/a", "-", "—"}:
                    gaps.append("A nonempty original predecessor remains unexpanded or unresolved")
                    entry_gaps.append(gaps[-1])
                    entry_issues.append(QuestEntryIssue(code="predecessor", evidence_ids=[row["evidence_id"]],
                                                       reason=gaps[-1]))
                elif direction != "previous" and not targets and row["text"].strip().casefold() not in {"", "none", "n/a", "-", "—"}:
                    gaps.append(f"An original {direction} reference has no parsed canonical destination; its literal value remains available")
        starters = fields.get("start", []) + fields.get("giver", [])
        if len({row["text"] for row in starters}) > 1:
            gaps.append("Conflicting entry giver fields")
            entry_gaps.append(gaps[-1])
            entry_issues.append(QuestEntryIssue(code="giver", evidence_ids=[row["evidence_id"] for row in starters],
                                               reason=gaps[-1]))
        key = f"quest-{quest_id}" if quest_id else "quest-url-" + sha256(header["url"].encode()).hexdigest()[:16]
        observations.append(QuestObservation(key=key, quest_id=quest_id, title=header["name"], wiki_url=header["url"],
            observed_quest_ids=sorted(ids),
            document_id=doc, evidence_ids=[row["evidence_id"] for row in rows], faction=cast(Literal["alliance", "horde", "shared", "unknown"], faction),
            faction_evidence_ids=[row["evidence_id"] for row in faction_rows] if faction != "unknown" else [],
            headings=list(dict.fromkeys(h for row in rows for h in row.get("headings", []))), relations=relations,
            giver_text=starters[0]["text"] if starters and len({row["text"] for row in starters}) == 1 else None,
            giver_evidence_ids=[row["evidence_id"] for row in starters],
            field_evidence={name: [row["evidence_id"] for row in values] for name, values in fields.items()},
            gaps=gaps, entry_gaps=entry_gaps, entry_issues=entry_issues,
            offer_variants=sorted([variant for variant in offer_variants if variant.document_id == doc
                            and set(variant.evidence_ids).issubset(offered_evidence_ids)], key=lambda variant: variant.id)))
        observation = observations[-1]
        id_fields = {row["field_id"]: row for name in ("id", "quest id", "questid") for row in fields.get(name, [])}
        for variant in observation.offer_variants:
            if not ids or variant.quest_id in ids:
                continue
            # A delivered candidate can expose an original disagreement even
            # when its giver/faction is still unresolved. Never rewrite the ID.
            dependencies = [library.record(eid) for eid in variant.evidence_ids]
            covered = set()
            for dependency in dependencies:
                original_field = id_fields.get(dependency.get("field_id"))
                if (original_field is not None and dependency["document_id"] == doc
                        and all(dependency.get(key) == original_field.get(key) for key in ("start", "end", "text"))):
                    covered.add(dependency["field_id"])
            anchor = variant.anchor_arguments.get("quest_evidence_id")
            if not set(id_fields).issubset(covered) or anchor not in variant.evidence_ids:
                continue
            reason = "A delivered external offer identity disagrees with this source's original Questbox ID claim"
            observation.gaps.append(reason)
            observation.entry_gaps.append(reason)
            observation.entry_issues.append(QuestEntryIssue(code="identity", evidence_ids=variant.evidence_ids, reason=reason))
            break
    prior_by_doc: dict[str, str] = {}
    prior_keys: set[str] = set()
    for previous in prior_quests:
        if previous.document_id in prior_by_doc or previous.key in prior_keys:
            raise ValueError("Prior quest observations repeat a document or source key")
        prior_by_doc[previous.document_id] = previous.key
        prior_keys.add(previous.key)
    if set(prior_by_doc) - set(documents):
        raise ValueError("A prior quest source is missing from the continued observation pool")
    by_key: dict[str, list[QuestObservation]] = {}
    for observation in observations:
        by_key.setdefault(observation.key, []).append(observation)
    collisions = {key: group for key, group in by_key.items() if len(group) > 1}
    for observation in observations:
        source_key = observation.key
        if observation.document_id in prior_by_doc:
            observation.key = prior_by_doc[observation.document_id]
        elif source_key in collisions or source_key in prior_keys:
            observation.key = source_key + "-source-" + sha256(observation.document_id.encode()).hexdigest()[:16]
        if source_key in collisions:
            reason = "Distinct retained source documents share this quest identity; their current identity must be qualified separately"
            proof = sorted({eid for other in collisions[source_key] for eid in other.evidence_ids})
            observation.gaps.append(reason)
            observation.entry_gaps.append(reason)
            observation.entry_issues.append(QuestEntryIssue(code="identity", evidence_ids=proof, reason=reason))
    if len({quest.key for quest in observations}) != len(observations):
        raise ValueError("Source-specific quest keys collide with retained observation bindings")
    return sorted(observations, key=lambda quest: quest.key)


class StoryJoin(EditorialModel):
    left: ID
    right: ID
    provenance: Literal["observed_chain", "semantic_interpretation"]
    evidence_ids: Annotated[list[Text], Field(min_length=1)]
    reason: Text


class EntryPrerequisite(EditorialModel):
    target_url: WikiURL
    disposition: Literal["optional_breadcrumb", "nonblocking", "mandatory", "unresolved"]
    story_relation: Literal["same_story", "external", "access_only", "unknown"] = Field(default="unknown", description=(
        "For a mandatory condition, distinguish an earlier meaningful step of this story from unrelated required work. "
        "access_only is reserved for the exact separately verified item-acquisition offer, never a generic bypass."
    ))
    evidence_ids: Annotated[list[Text], Field(min_length=1)]
    reason: Text


class ItemAccessAnchor(EditorialModel):
    """An original-backed item introduction obtained through another offer."""
    kind: Literal["item_acquisition"] = "item_acquisition"
    acquisition_quest_key: ID = Field(description=(
        "Actual observed offer through which the opening item is acquired, distinct from the narrative quest_key. "
        "It need not be a member of the selected plot. It must have unambiguous original fields and eligibility; "
        "selecting a separate acquisition offer variant is not supported here. Without an original-backed physical "
        "acquisition offer, keep access unresolved."
    ))
    item_document_id: Text
    item_name: Text
    evidence_ids: Annotated[list[Text], Field(min_length=1)]
    scope_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    prerequisite_dispositions: list[EntryPrerequisite] = Field(default_factory=list)
    reason: Text


class DirectedItemStartProof(EditorialModel):
    """Positive acquisition→narrative←starter edges, never item-title aliases."""

    relation: Literal["obtaining_item_starts_narrative"]
    item_id: Annotated[int, Field(gt=0)]
    narrative_quest_id: Annotated[int, Field(gt=0)]
    narrative_identity_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    item_identity_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    item_start_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    acquisition_relation_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    reason: Text = Field(description=(
        "Judge the complete acquisition original as a positive statement of obtaining the item that starts this exact narrative. "
        "A shared mob, similar title, reward/turn-in mention or unrelated quest link is insufficient. "
        "Do not infer that another item page is an alias, that this is the exclusive acquisition route, or that accepting this offer is mandatory."))


class DirectedItemAccessAnchor(ItemAccessAnchor):
    kind: Literal["item_acquisition_by_narrative_start"] = "item_acquisition_by_narrative_start"  # type: ignore[assignment]
    directed_start_proof: DirectedItemStartProof = Field(description=(
        "Use only the positive acquisition→same narrative←starter alternative. The narrative Start must bind the exact canonical item; "
        "literal itemid/name/qbegin and the item-to-narrative original remain required. The acquisition original must actually state "
        "obtaining that item starts the same observed narrative. Default item links are not aliases, and this does not infer exclusivity or mandatory acceptance. "
        "If an identity/start/relation original was not delivered, keep the route unresolved and ask the source owner for that exact original field or passage."))


class OpeningContactAnchor(EditorialModel):
    """A complete item/self-starting opening explicitly directs this first meeting."""

    introduction_kind: Literal["item", "self_start"]
    contact_name: Text
    contact_document_id: Text
    depiction_key: ID
    introduction_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    objective_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    description_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    identity_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    faction_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    frame_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    safe_surface_evidence_ids: Annotated[list[Text], Field(min_length=1)]
    meeting_order: Literal["initial_meeting", "intervening_activity", "ambiguous"] = Field(description=(
        "Source-backed semantic decision from the complete original objectives and description: initial_meeting only "
        "when the opening directly instructs this meeting with no activity before it. Clearly ordered later activity "
        "after that first meeting is allowed. Multiple alternative contacts or ambiguous ordering stay unresolved."
    ))
    reason: Text


class StoryEntry(EditorialModel):
    route_key: ID = Field(description=(
        "Unique candidate-entry key within this story group, including principal, optional_breadcrumb, "
        "later_join and unresolved entries. Different candidates must have different keys even when "
        "they belong to the same story, faction or progression route."
    ))
    quest_key: ID = Field(description="The first meaningful narrative offer; an item introduction keeps its own identity, not its courier's offer ID.")
    kind: Literal["principal", "optional_breadcrumb", "later_join", "unresolved"]
    faction: Literal["alliance", "horde", "shared", "unknown"]
    faction_evidence_ids: list[Text] = Field(default_factory=list)
    giver_name: Text | None = Field(default=None, description=(
        "The actual direct giver or, for item access, the acquisition offer's contact. Never the item name, "
        "narrative author or recipient. An opening_contact route retains this acquisition identity privately "
        "but omits the public giver label; its separately proved recipient is not a giver."
    ))
    prerequisite_dispositions: list[EntryPrerequisite] = Field(default_factory=list)
    principal_evidence_ids: list[Text]
    reason: Text
    title: Text
    call_to_action: Text
    safe_surface_evidence_ids: list[Text]
    offer_variant_id: Text | None = None
    access_anchor: Annotated[ItemAccessAnchor | DirectedItemAccessAnchor, Field(discriminator="kind")] | None = None
    opening_contact: OpeningContactAnchor | None = None
    variant_requirement_dispositions: list[VariantRequirementDisposition] = Field(default_factory=list, description=(
        "For a selected offer variant, one row per substantive requirement field in this quest's OWN merged Wiki observation: "
        "Previous/prev and requirements/requires/race/races/class/classes only. Previous sentinels are blank, "
        "None, N/A, - and em dash; literal restriction fields additionally treat All and Any as empty. Use [] when none remain. "
        "Do not add provider fields, level, faction or other metadata. Provider originals may support a row's evidence_ids, "
        "but are not its source_evidence_id."
    ))

    @field_validator("access_anchor", mode="before")
    @classmethod
    def legacy_item_access_kind(cls, value: Any) -> Any:
        """Retain the old item-acquisition default when reading historical JSON."""
        if isinstance(value, dict) and "kind" not in value:
            return {"kind": "item_acquisition", **value}
        return value

    @property
    def key(self) -> str:
        """Explicit route alias for the shared local semantic-reference check."""
        return self.route_key


class VariantRequirementDisposition(EditorialModel):
    source_evidence_id: Text = Field(description=(
        "Exact evidence ID of the substantive OWN Wiki Previous or requirements/race/class field being scoped, "
        "as listed in this quest observation's relations/field_evidence. Not a provider field, level or faction ID; "
        "omit blank/sentinel fields rather than creating a row for them."
    ))
    applicability: Literal["applies", "not_applicable", "nonblocking", "unresolved"]
    evidence_ids: Annotated[list[Text], Field(min_length=1)]
    reason: Text


def selected_offer_variant(quest: QuestObservation, entry: StoryEntry) -> QuestOfferVariant | None:
    if entry.offer_variant_id is None:
        return None
    matches = [variant for variant in quest.offer_variants if variant.id == entry.offer_variant_id]
    if len(matches) != 1 or matches[0].status != "qualified":
        raise ValueError("Selected principal offer has no unique qualified source binding")
    if matches[0].document_id != quest.document_id:
        raise ValueError("Selected principal offer belongs to another observed source document")
    return matches[0]


def _entry_scope_fields(scopes: Collection[EntryScopeApplication], *, owner: EntryScopeOwner,
                        quest: QuestObservation, entry: StoryEntry, library: Any, offered: Collection[str],
                        group: StoryGroup | None = None, questions: Collection[Question] = ()) -> set[str]:
    fields = []
    for scope in scopes:
        if scope.matches(entry):
            fields.append(scope.apply(owner, entry=entry, quest=quest, group=group, library=library,
                                      offered_evidence_ids=offered, questions=questions))
    if len(fields) != len(set(fields)):
        raise ValueError("Entry scope repeats an original requirement")
    return set(fields)


def _variant_predecessors(quest: QuestObservation, entry: StoryEntry, library: Any,
                          offered: Collection[str], *, entry_scopes: Collection[EntryScopeApplication] = ()) -> set[str]:
    """Disposition the merged source's own requirements, never inbound Next links."""
    previous = [relation for relation in quest.relations if relation.direction == "previous"
                and relation.raw_value.strip().casefold() not in {"", "none", "n/a", "-", "—"}]
    required_fields = {eid for relation in previous for eid in relation.evidence_ids}
    required_fields.update(eid for name in ("requirements", "requires", "race", "races", "class", "classes")
        for eid in quest.field_evidence.get(name, [])
        if library.record(eid)["text"].strip().casefold() not in {"", "none", "all", "any", "n/a", "-", "—"})
    scopes = {item.source_evidence_id: item for item in entry.variant_requirement_dispositions}
    if len(scopes) != len(entry.variant_requirement_dispositions) or set(scopes) != required_fields:
        duplicates = sorted(eid for eid, count in Counter(item.source_evidence_id for item in entry.variant_requirement_dispositions).items()
                            if count > 1)
        raise ValueError("Selected variant needs explicit applicability dispositions for its original merged requirements: "
            f"route={entry.route_key}; expected_source_evidence_ids={sorted(required_fields)!r}; "
            f"missing_source_evidence_ids={sorted(required_fields - set(scopes))!r}; "
            f"unexpected_source_evidence_ids={sorted(set(scopes) - required_fields)!r}; duplicate_source_evidence_ids={duplicates!r}")
    scoped = _entry_scope_fields(entry_scopes, owner="prerequisite_applicability", quest=quest,
                                 entry=entry, library=library, offered=offered)
    targets = set()
    for eid, scope in scopes.items():
        if (scope.applicability == "unresolved" and eid not in scoped) or eid not in scope.evidence_ids:
            raise ValueError("A potentially mandatory original requirement remains unresolved")
        _records(library, scope.evidence_ids, offered)
        if eid in scoped:
            continue  # The literal requirement remains unknown and retained.
        if scope.applicability != "applies":
            continue
        relations = [relation for relation in previous if eid in relation.evidence_ids]
        if not relations:
            raise ValueError("An applicable literal restriction needs positive nonblocking/eligibility proof")
        for relation in relations:
            if not relation.targets or relation.mode == "unknown":
                raise ValueError("Applicable original predecessor semantics remain unresolved")
            targets.update(relation.targets)
    return targets


class StoryGroup(EditorialModel):
    key: ID
    identity_anchor_quest_key: ID
    member_quest_keys: Annotated[list[ID], Field(min_length=1)]
    disposition: Literal["major", "supporting", "unresolved"]
    significance_reason: Text = Field(description=(
        "Explain this account's source-backed narrative importance within the requested guide. For a major story, "
        "identify the substantial local development, defining concern, or personal, social or cultural significance "
        "that makes the account important to understanding this place or its people. A notable location, relevant "
        "theme or useful daily work alone is insufficient."
    ))
    evidence_ids: Annotated[list[Text], Field(min_length=1)]
    joins: list[StoryJoin]
    entries: list[StoryEntry]
    gaps: list[Text]


class StoryOmission(EditorialModel):
    quest_key: ID
    reason: Text
    evidence_ids: Annotated[list[Text], Field(min_length=1)]


class StoryPairDecision(EditorialModel):
    left: ID
    right: ID
    decision: Literal["merge", "split", "keep_separate"]
    reason: Text = Field(description=(
        "For an ambiguous account boundary, compare the overarching account and supporting-branch alternative. "
        "Different immediate tasks are not enough to prove separate stories. Address source-backed causal handoffs "
        "and the strongest case for a substantial independent personal/social/cultural account."))
    evidence_ids: Annotated[list[Text], Field(min_length=1)]


class StoryDecisionPayload(EditorialModel):
    groups: list[StoryGroup]
    omissions: list[StoryOmission]
    pair_decisions: list[StoryPairDecision]
    source_gaps: list[Question]
    research_notes: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_groups(self) -> StoryDecisionPayload:
        if len({group.key for group in self.groups}) != len(self.groups):
            raise ValueError("Duplicate story group key")
        return self


def entry_access_quest(entry: StoryEntry, quests: Collection[QuestObservation]) -> QuestObservation:
    """The physical offer may acquire the item that contains the story opening."""
    key = entry.access_anchor.acquisition_quest_key if entry.access_anchor else entry.quest_key
    matches = [quest for quest in quests if quest.key == key]
    if len(matches) != 1:
        raise ValueError("Story access requires one observed acquisition offer")
    return matches[0]


def _original_destinations(library: SourceLibrary, row: dict[str, Any]) -> set[str]:
    """Only literal field links or links wholly inside an exact original excerpt."""
    urls = [link["url"] for link in _links_in_excerpt(library, row)]
    if row.get("field_id"):
        urls.extend(urljoin(row["url"], "/wiki/" + quote(title.replace(" ", "_"), safe="/:"))
                    for title in _all_links(row["text"]))
    result = set()
    for url in urls:
        try:
            result.add(_url(url)[0])
        except ValueError:
            continue
    return result


def _validate_prerequisites(dispositions: Collection[EntryPrerequisite], *, quest: QuestObservation,
                            required_previous: Collection[str], entry: StoryEntry, group: StoryGroup,
                            quests: Collection[QuestObservation], library: SourceLibrary,
                            offered: Collection[str], acquisition: QuestObservation | None = None,
                            entry_scopes: Collection[EntryScopeApplication] = ()) -> None:
    scopes = {str(item.target_url): item for item in dispositions}
    if len(scopes) != len(dispositions):
        raise ValueError("Duplicate entry prerequisite disposition")
    scoped = _entry_scope_fields(entry_scopes, owner="access", quest=quest, entry=entry, group=group,
                                 library=library, offered=offered)
    scoped_targets = {target for relation in quest.relations if set(relation.evidence_ids) & scoped
                      for target in relation.targets}
    if (set(required_previous) - set(scopes)
            or any(item.disposition == "unresolved" and str(item.target_url) not in scoped_targets for item in dispositions)):
        raise ValueError("A principal entry still has an unresolved preceding requirement or breadcrumb")
    lookup: dict[str, list[QuestObservation]] = {}
    for value in quests:
        lookup.setdefault(str(value.wiki_url), []).append(value)
    for key, condition in scopes.items():
        proof = _records(library, condition.evidence_ids, offered)
        if condition.disposition != "mandatory":
            continue
        if condition.story_relation == "same_story":
            raise ValueError("A mandatory same-story predecessor requires tracing the narrative opening earlier")
        targets = lookup.get(key, [])
        if len(targets) > 1:
            raise ValueError("A mandatory condition has multiple retained source identities; resolve its source scope")
        target = targets[0] if targets else None
        if target is None or condition.story_relation == "unknown":
            raise ValueError("A mandatory condition needs an observed account and resolved story relationship")
        if target.faction not in {entry.faction, "shared"} or target.faction == "unknown":
            raise ValueError("A mandatory access condition has unknown or incompatible faction eligibility")
        if not any(row["document_id"] == quest.document_id
                   and _url(condition.target_url)[0] in _original_destinations(library, row) for row in proof.values()):
            raise ValueError("A mandatory condition lacks its own offer's original requirement proof")
        if condition.story_relation == "access_only":
            if acquisition is None or target.key != acquisition.key:
                raise ValueError("access_only must name the exact verified item-acquisition offer")
        elif condition.story_relation == "external":
            if target.key in group.member_quest_keys:
                raise ValueError("A same-story member cannot be relabeled an unrelated mandatory condition")
            if not any(row["document_id"] == target.document_id and (
                row.get("field_name", "").casefold() == "description"
                or any(str(heading).casefold() in {"description", "objectives", "details"}
                       for heading in row.get("headings", []))) for row in proof.values()):
                available = [eid for eid in offered if (row := library.record(eid))["document_id"] == target.document_id
                    and (row.get("field_name", "").casefold() == "description"
                        or any(str(heading).casefold() in {"description", "objectives", "details"}
                            for heading in row.get("headings", [])))]
                raise ValueError("An unrelated mandatory condition needs its original narrative account; "
                    f"group={group.key}; route={entry.route_key}; quest={quest.key}; prerequisite={key}; "
                    f"expected_document={target.document_id}; cited_documents={sorted({row['document_id'] for row in proof.values()})}; "
                    f"already_delivered_narrative_evidence={sorted(available)}. "
                    "Cite a delivered Description/Objectives/Details original on that observed prerequisite document "
                    "in prerequisite_dispositions.evidence_ids; another document's account cannot replace it.")
        else:
            raise ValueError("A mandatory condition's story relationship remains unresolved")


def _nonblocking_item_access_predecessors(quest: QuestObservation,
                                         dispositions: Collection[EntryPrerequisite]) -> bool:
    """Discharge only typed conjunction gaps whose every target is nonblocking.

    The original relation and observation remain unchanged. Its AND/OR mode is
    immaterial only after an explicit source-backed decision covers every
    target; all other entry issues retain their ordinary blocking behavior.
    """
    if not quest.entry_issues or len(quest.entry_issues) != len(quest.entry_gaps):
        return False  # Legacy/untyped gaps cannot acquire an inferred meaning.
    conditions = {str(item.target_url): item for item in dispositions}
    if len(conditions) != len(dispositions):
        return False
    for issue in quest.entry_issues:
        if issue.code != "predecessor" or not issue.evidence_ids:
            return False
        relations = [relation for relation in quest.relations
                     if relation.direction == "previous"
                     and set(relation.evidence_ids) == set(issue.evidence_ids)]
        if (len(relations) != 1 or relations[0].mode != "unknown"
                or len(set(relations[0].targets)) < 2):
            return False
        for target in relations[0].targets:
            condition = conditions.get(target)
            if (condition is None or condition.disposition not in {"optional_breadcrumb", "nonblocking"}
                    or not set(issue.evidence_ids).issubset(condition.evidence_ids)):
                return False
    return True



def _offered_item_fields(library: SourceLibrary, document_id: str, rows: Collection[dict[str, Any]]) -> dict[str, set[str]]:
    """Literal fields inside an actually delivered whole item identity original."""
    result: dict[str, set[str]] = {"id": set(), "name": set(), "qbegin": set()}
    capture = getattr(library, "_captures", {}).get(document_id)
    if capture is None:
        return result
    units = getattr(library, "_field_units", {}).get(document_id, {})
    for field in capture.fields:
        group, name = field.group.strip().casefold(), field.name.strip().casefold()
        key = ("id" if name in {"id", "itemid"} else name) if group in {"#data:itemtip", "itemtip", "itembox"} else (
            "id" if group == "elinks-item" and name == "1" else None)
        if key not in result:
            continue
        unit = units.get(field.id, {})
        if unit.get("parent_context_status") != "resolved":
            continue
        block = next((block for block in capture.blocks if block.id == unit.get("parent_block_id")), None)
        for row in rows:
            if row["document_id"] != document_id or row.get("phase"):
                continue
            whole_field = (row.get("field_id") == field.id and row.get("start") == 0
                and row.get("end") == len(field.text) and row["text"] == field.text)
            whole_block = (not row.get("field_id") and block is not None and row.get("block_id") == block.id
                and row.get("start") == 0 and row.get("end") == len(block.text) and row["text"] == block.text)
            if whole_field or whole_block:
                result[key].add(field.text.strip())
    return result


def _validate_directed_item_start(anchor: DirectedItemAccessAnchor, *, narrative: QuestObservation,
                                  acquisition: QuestObservation, library: SourceLibrary,
                                  rows: dict[str, dict[str, Any]]) -> None:
    proof = anchor.directed_start_proof
    item_rows = [rows[eid] for eid in proof.item_identity_evidence_ids]
    fields = _offered_item_fields(library, anchor.item_document_id, item_rows)
    if fields["id"] != {str(proof.item_id)} or anchor.item_name not in fields["name"]:
        raise ValueError("Directed item access needs the exact delivered numeric item/name identity; reread the original itemid/name fields")
    if (narrative.quest_id != proof.narrative_quest_id or not any(
            row["document_id"] == narrative.document_id and row.get("field_group", "").casefold() in {"questbox", "quest box", "infobox quest"}
            and row.get("field_name", "").strip().casefold() == "id" and row["text"].strip() == str(proof.narrative_quest_id)
            for row in (rows[eid] for eid in proof.narrative_identity_evidence_ids))):
        raise ValueError("Directed item access lost its exact observed narrative quest ID")
    narrative_url = _url(narrative.wiki_url)[0]
    if fields["qbegin"] != {narrative.title} or not any(
            row["document_id"] == anchor.item_document_id and narrative_url in _original_destinations(library, row)
            for row in (rows[eid] for eid in proof.item_start_evidence_ids)):
        raise ValueError("Directed item access needs the literal item qbegin and exact narrative destination, not a similar quest title")
    if not any(_url(library.documents[anchor.item_document_id]["url"])[0] in _original_destinations(library, rows[eid])
               for eid in narrative.giver_evidence_ids):
        raise ValueError("Directed item access needs the narrative's original Start→canonical starter item edge")
    positives = []
    capture = getattr(library, "_captures", {}).get(acquisition.document_id)
    for eid in proof.acquisition_relation_evidence_ids:
        row = rows[eid]
        block = next((block for block in capture.blocks if block.id == row.get("block_id")), None) if capture else None
        if (row["document_id"] != acquisition.document_id or block is None or row.get("field_id")
                or row.get("start") != 0 or row.get("end") != len(block.text) or row["text"] != block.text
                or row.get("phase") or {heading.strip().casefold() for heading in row.get("headings", [])}
                    & {"completion", "progress", "rewards", "history", "classic", "removed"}):
            raise ValueError("Directed item relation needs its complete current acquisition original, not a clipped or later reward/turn-in passage")
        positives.append(narrative_url in _original_destinations(library, row)
            and anchor.item_name.casefold() in row["text"].casefold())
    if not positives or not all(positives):
        raise ValueError("Acquisition original must explicitly connect obtaining this item to the exact narrative; a shared mob or item label is insufficient")


def _validate_item_access(entry: StoryEntry, *, group: StoryGroup, quests: Collection[QuestObservation],
                          library: SourceLibrary, offered: Collection[str]) -> QuestObservation:
    anchor = entry.access_anchor
    if anchor is None:
        return entry_access_quest(entry, quests)
    narrative = next(quest for quest in quests if quest.key == entry.quest_key)
    acquisition = entry_access_quest(entry, quests)
    if acquisition.key == narrative.key or entry.offer_variant_id is not None:
        raise ValueError("Item access must retain separate narrative and acquisition offer identities")
    if acquisition.entry_gaps and not _nonblocking_item_access_predecessors(
            acquisition, anchor.prerequisite_dispositions):
        raise ValueError("Item acquisition still has unresolved original offer fields or eligibility")
    if acquisition.faction not in {entry.faction, "shared"} or acquisition.faction == "unknown":
        raise ValueError("Item acquisition has unknown or incompatible faction eligibility")
    if not entry.giver_name or not any(entry.giver_name.casefold() in library.record(eid)["text"].casefold()
                                     for eid in acquisition.giver_evidence_ids):
        raise ValueError("Item access must identify the acquisition offer's actual contact")
    ids = {*anchor.evidence_ids, *anchor.scope_evidence_ids, *narrative.giver_evidence_ids}
    if isinstance(anchor, DirectedItemAccessAnchor):
        ids.update(referenced_evidence(anchor.directed_start_proof))
    rows = _records(library, ids, offered)
    item = library.documents.get(anchor.item_document_id)
    name = anchor.item_name.strip().casefold()
    literal_identity = (isinstance(anchor, DirectedItemAccessAnchor) and anchor.item_name in
        _offered_item_fields(library, anchor.item_document_id, rows.values())["name"])
    if item is None or (item["name"].strip().casefold() != name and not literal_identity and not any(
        row["document_id"] == anchor.item_document_id and row.get("field_name", "").casefold() == "name"
        and row["text"].strip().casefold() == name for row in rows.values()
    )):
        raise ValueError("Item access has no exact observed item identity")
    item_url = _url(item["url"])[0]
    if not any(item_url in _original_destinations(library, rows[eid]) for eid in narrative.giver_evidence_ids):
        raise ValueError("The narrative offer's original Start does not bind the selected item")
    if isinstance(anchor, DirectedItemAccessAnchor):
        _validate_directed_item_start(anchor, narrative=narrative, acquisition=acquisition, library=library, rows=rows)
    elif not any(row["document_id"] == anchor.item_document_id
                 and _url(acquisition.wiki_url)[0] in _original_destinations(library, row) for row in rows.values()):
        raise ValueError("Item access lacks original acquisition evidence connecting the item and contact offer")
    required_previous = {target for relation in acquisition.relations if relation.direction == "previous" for target in relation.targets}
    _validate_prerequisites(anchor.prerequisite_dispositions, quest=acquisition, required_previous=required_previous,
        entry=entry, group=group, quests=quests, library=library, offered=offered)
    return acquisition


def entry_dependency_quests(entry: StoryEntry, quests: Collection[QuestObservation]) -> list[QuestObservation]:
    """Forward source fields for both endpoints and their explicitly required gates."""
    selected = {entry.quest_key, entry_access_quest(entry, quests).key}
    conditions = [*entry.prerequisite_dispositions,
                  *(entry.access_anchor.prerequisite_dispositions if entry.access_anchor else [])]
    targets = {_url(item.target_url)[0] for item in conditions if item.disposition == "mandatory"}
    selected.update(quest.key for quest in quests if _url(quest.wiki_url)[0] in targets)
    return [quest for quest in quests if quest.key in selected]


def _complete_opening_part(library: SourceLibrary, document_id: str, evidence_ids: Collection[str],
                           offered: Collection[str], role: str) -> dict[str, dict[str, Any]]:
    """Require full same-role original fields and every block of their sections."""
    rows = _records(library, evidence_ids, offered)
    capture = getattr(library, "_captures", {}).get(document_id)
    if capture is None or not rows or any(row["document_id"] != document_id for row in rows.values()):
        raise ValueError("Opening contact requires complete original " + role + " from its narrative source")
    headings = {heading.id: heading for heading in capture.headings}
    roles = {role, role.removesuffix("s")}
    roots = [heading for heading in capture.headings if heading.text.strip().casefold() in roles]
    fields = [field for field in capture.fields if field.name.strip().casefold() in roles
        and field.group.strip().casefold() in {"questbox", "quest box", "infobox quest"}]

    def section_root(section_id: str | None) -> str | None:
        while section_id in headings:
            heading = headings[section_id]
            if heading.text.strip().casefold() in roles:
                return section_id
            section_id = heading.parent_id
        return None

    field_ids, block_ids = set(), set()
    for row in rows.values():
        if row.get("field_id"):
            unit = getattr(library, "_field_units", {}).get(document_id, {}).get(row["field_id"])
            if (row["field_id"] not in {field.id for field in fields} or unit is None
                    or row.get("start") != 0 or row.get("end") != len(unit["text"])):
                raise ValueError("Opening contact requires a full original " + role + " field")
            field_ids.add(row["field_id"])
        else:
            block = next((item for item in capture.blocks if item.id == row.get("block_id")), None)
            root = section_root(block.section_id) if block else None
            if (block is None or root is None or row.get("start") != 0
                    or row.get("end") != len(block.text)):
                raise ValueError("Opening contact requires full original " + role + " passages, not completion or excerpts")
            block_ids.add(block.id)
    # All alternatives stay visible to the semantic frame/order review. Selecting
    # one convenient role section or repeated literal field cannot hide another.
    if (field_ids != {field.id for field in fields} or any(block.id not in block_ids for block in capture.blocks
            if section_root(block.section_id) in {heading.id for heading in roots} and block.text.strip())):
        raise ValueError("Opening contact has incomplete original " + role + " field or section coverage")
    return rows


def validate_opening_contact(entry: StoryEntry, *, quests: Collection[QuestObservation], library: SourceLibrary,
                             offered_evidence_ids: Collection[str], depiction_key: str | None = None) -> OpeningContactProof:
    """Bind a declared initial meeting to complete originals; semantics still need source review."""
    anchor = entry.opening_contact
    if anchor is None or anchor.meeting_order != "initial_meeting":
        raise ValueError("Opening contact has activity before the meeting or unresolved first-contact ordering")
    if depiction_key is not None and anchor.depiction_key != depiction_key:
        raise ValueError("Opening contact belongs to a different depiction frame")
    narrative = next(quest for quest in quests if quest.key == entry.quest_key)
    if (entry.faction == "unknown" or narrative.faction == "unknown"
            or narrative.faction not in {entry.faction, "shared"}):
        raise ValueError("Opening contact has unknown or incompatible narrative faction eligibility")
    if entry.offer_variant_id is not None:
        raise ValueError("A separately merged opening-contact offer variant is not qualified")
    if anchor.introduction_kind == "item":
        if entry.access_anchor is None:
            raise ValueError("An item opening contact must retain its original acquisition chain")
    elif entry.access_anchor is not None or entry.giver_name is not None:
        raise ValueError("An explicitly self-starting introduction cannot invent a giver or item-acquisition route; "
            f"route={entry.route_key}; quest={entry.quest_key}; giver_name={entry.giver_name!r}; "
            f"access_anchor_present={entry.access_anchor is not None}. "
            "For introduction_kind='self_start', set giver_name=null and access_anchor=null. "
            "Keep the source-backed initial meeting in opening_contact; a preceding assignment's giver is not this introduction's giver.")
    objectives = _complete_opening_part(library, narrative.document_id, anchor.objective_evidence_ids,
        offered_evidence_ids, "objectives")
    description = _complete_opening_part(library, narrative.document_id, anchor.description_evidence_ids,
        offered_evidence_ids, "description")
    rows = _records(library, referenced_evidence(anchor), offered_evidence_ids)
    intro = [rows[eid] for eid in anchor.introduction_evidence_ids]
    if not any(row["document_id"] == narrative.document_id
            and row.get("field_name", "").casefold() in {"start", "giver", "questgiver", "quest giver"}
            and row["evidence_id"] in narrative.giver_evidence_ids for row in intro):
        raise ValueError("Opening contact lacks its own original item/self-starting introduction proof")
    contact = library.documents.get(anchor.contact_document_id)
    if (contact is None or contact["name"].casefold() != anchor.contact_name.casefold()
            or not any(rows[eid]["document_id"] == anchor.contact_document_id for eid in anchor.identity_evidence_ids)):
        raise ValueError("Opening contact lacks the exact retained NPC source identity")
    target_url = _url(contact["url"])[0]
    if not any(target_url in _original_destinations(library, row) for row in [*objectives.values(), *description.values()]):
        raise ValueError("The full original opening does not explicitly bind the selected contact destination")
    if not set(anchor.faction_evidence_ids) & set(narrative.faction_evidence_ids):
        raise ValueError("Opening-contact faction proof does not include its actual narrative offer's eligibility")
    if not any(rows[eid]["document_id"] in {narrative.document_id, anchor.contact_document_id}
               for eid in anchor.frame_evidence_ids):
        raise ValueError("Opening-contact frame proof belongs to unrelated sources")
    if not set(anchor.safe_surface_evidence_ids) & (set(objectives) | set(description)):
        raise ValueError("Opening-contact safety lacks original initial-meeting context")
    return OpeningContactProof(contact_name=anchor.contact_name, contact_document_id=anchor.contact_document_id,
        narrative_document_id=narrative.document_id, narrative_wiki_url=str(narrative.wiki_url),
        faction=entry.faction, depiction_key=anchor.depiction_key, evidence_ids=tuple(sorted(rows)))


def _story_access_binding(entry: StoryEntry, quests: Collection[QuestObservation], *,
                          entry_scopes: Collection[EntryScopeApplication] = ()) -> dict[str, Any] | None:
    scopes = [scope for scope in entry_scopes if scope.matches(entry)]
    if not scopes and entry.access_anchor is None and entry.opening_contact is None and not any(item.disposition == "mandatory" for item in entry.prerequisite_dispositions):
        return None
    narrative = next(quest for quest in quests if quest.key == entry.quest_key)
    acquisition = entry_access_quest(entry, quests)
    dependencies = entry_dependency_quests(entry, quests)
    variant = selected_offer_variant(acquisition, entry) if entry.access_anchor is None else None
    return {"policy": "narrative_physical_access.v1", "narrative_quest_key": narrative.key,
        "narrative_document_id": narrative.document_id, "narrative_wiki_url": narrative.wiki_url,
        "acquisition_quest_key": acquisition.key, "acquisition_document_id": acquisition.document_id,
        "acquisition_wiki_url": acquisition.wiki_url, "faction": entry.faction,
        "access_source_faction": variant.faction if variant else acquisition.faction,
        "destination_mode": "opening_contact" if entry.opening_contact else "giver",
        "contact_name": entry.opening_contact.contact_name if entry.opening_contact else entry.giver_name,
        "acquisition_giver_name": entry.giver_name,
        "opening_contact": entry.opening_contact.model_dump(mode="json") if entry.opening_contact else None,
        "item_access": entry.access_anchor.model_dump(mode="json") if entry.access_anchor else None,
        "narrative_conditions": [item.model_dump(mode="json") for item in entry.prerequisite_dispositions],
        **({"entry_claim_scope_sha256": [digest(scope.decision_json) for scope in scopes]} if scopes else {}),
        "entry_sha256": digest(entry.model_dump(mode="json")),
        "evidence_ids": sorted(referenced_evidence(entry, dependencies))}


def bind_story_access_map(resolution: MapResolution, *, entry: StoryEntry, group: StoryGroup,
                          quests: Collection[QuestObservation], library: SourceLibrary,
                          offered_evidence_ids: Collection[str],
                          entry_scopes: Collection[EntryScopeApplication] = ()) -> MapResolution:
    """Bind a strictly resolved physical offer back to the narrative and conditions."""
    binding = _story_access_binding(entry, quests, entry_scopes=entry_scopes)
    if binding is None or resolution.status != "resolved":
        return resolution
    if resolution.target is None:
        raise ValueError("A resolved physical access map needs a verified target")
    narrative = next(quest for quest in quests if quest.key == entry.quest_key)
    acquisition = (_validate_item_access(entry, group=group, quests=quests, library=library, offered=offered_evidence_ids)
                   if entry.access_anchor else narrative)
    variant = selected_offer_variant(narrative, entry) if entry.access_anchor is None else None
    required_previous = (_variant_predecessors(narrative, entry, library, offered_evidence_ids, entry_scopes=entry_scopes) if variant else
        {target for relation in narrative.relations if relation.direction == "previous" for target in relation.targets})
    _validate_prerequisites(entry.prerequisite_dispositions, quest=narrative, required_previous=required_previous,
        entry=entry, group=group, quests=quests, library=library, offered=offered_evidence_ids,
        acquisition=acquisition if entry.access_anchor else None, entry_scopes=entry_scopes)
    _records(library, binding["evidence_ids"], offered_evidence_ids)
    if entry.opening_contact is not None:
        validate_opening_contact(entry, quests=quests, library=library, offered_evidence_ids=offered_evidence_ids)
        if (resolution.entry_document_id != narrative.document_id or resolution.entry_wiki_url != narrative.wiki_url
                or resolution.target.quest_id is not None or resolution.giver_name is not None
                or resolution.contact_name != entry.opening_contact.contact_name or resolution.faction != entry.faction):
            raise ValueError("Opening-contact map differs from its narrative, directed contact or faction")
    elif (resolution.entry_document_id != acquisition.document_id or resolution.entry_wiki_url != acquisition.wiki_url
          or (resolution.target.quest_id is not None and resolution.target.quest_id != (variant.quest_id if variant else acquisition.quest_id))
          or (entry.giver_name is not None and resolution.giver_name != entry.giver_name)
          or resolution.faction != (acquisition.faction if entry.access_anchor else entry.faction)):
        raise ValueError("Physical access map differs from its verified acquisition offer, contact or faction")
    return resolution.model_copy(update={"faction": entry.faction, "story_access": binding,
        "evidence_ids": sorted(set(resolution.evidence_ids) | set(binding["evidence_ids"]))})


def story_family_id(zone_id: str, anchor: QuestObservation) -> str:
    return "story-" + sha256((zone_id + "\n" + anchor.key).encode()).hexdigest()[:20]


def _audience_views(faction: str) -> set[str]:
    return {"alliance", "horde"} if faction == "shared" else {faction}


def validate_story_decisions(payload: StoryDecisionPayload, *, quests: list[QuestObservation], library: SourceLibrary,
                             offered_evidence_ids: Collection[str], subject_page_id: str | None = None,
                             retained_questions: Collection[Question] = (), depiction_key: str | None = None,
                             entry_scopes: Collection[EntryScopeApplication] = ()) -> None:
    lookup = {quest.key: quest for quest in quests}
    member_to_group = {}
    verified_offers: dict[tuple[int, int | None], set[str]] = {}
    all_ids = []
    for group in payload.groups:
        if group.identity_anchor_quest_key not in group.member_quest_keys:
            raise ValueError("Story identity anchor must belong to that story")
        for key in group.member_quest_keys:
            if key not in lookup or key in member_to_group:
                raise ValueError("Unknown or multiply grouped quest identity")
            member_to_group[key] = group.key
        all_ids.extend(group.evidence_ids)
        for join in group.joins:
            if join.left == join.right or {join.left, join.right} - set(group.member_quest_keys):
                raise ValueError("Story join must connect two members of its story")
            all_ids.extend(join.evidence_ids)
            if join.provenance == "observed_chain":
                left, right = lookup[join.left], lookup[join.right]
                actual = [relation for quest, target in [(left, right), (right, left)] for relation in quest.relations
                          if relation.direction in {"previous", "next"} and target.wiki_url in relation.targets
                          and set(relation.evidence_ids).issubset(join.evidence_ids)]
                if not actual:
                    raise ValueError("A model-inferred relationship cannot be relabeled a direct source edge")
        seen_routes: dict[str, StoryEntry] = {}
        for entry in group.entries:
            if entry.quest_key not in group.member_quest_keys:
                raise ValueError("Entry quest must belong to its story group: "
                    f"group={group.key}; route={entry.route_key}; quest={entry.quest_key}; kind={entry.kind}")
            if entry.route_key in seen_routes:
                previous = seen_routes[entry.route_key]
                raise ValueError("Duplicate candidate-entry route key within story group: "
                    f"group={group.key}; route={entry.route_key}; "
                    f"first_quest={previous.quest_key}; first_kind={previous.kind}; "
                    f"duplicate_quest={entry.quest_key}; duplicate_kind={entry.kind}. "
                    "Use distinct route_key values for distinct candidates, including later joins; "
                    "their shared story membership does not require a shared key.")
            seen_routes[entry.route_key] = entry
            all_ids.extend([*entry.principal_evidence_ids, *entry.safe_surface_evidence_ids, *entry.faction_evidence_ids])
            if entry.kind != "principal":
                continue
            quest = lookup[entry.quest_key]
            variant = selected_offer_variant(quest, entry)
            if variant is not None:
                validate_offer_variant(library, variant, offered_evidence_ids, require_description=True)
                all_ids.extend(variant.evidence_ids)
                all_ids.extend(eid for scope in entry.variant_requirement_dispositions for eid in scope.evidence_ids)
                # Only these three ambiguities are answered by an exact source
                # binding. Partial originals and applicable requirements persist.
                if (any(issue.code == "partial" for issue in quest.entry_issues)
                        or (quest.entry_gaps and not quest.entry_issues)):
                    raise ValueError("A selected variant still has unresolved original field completeness")
                required_previous = _variant_predecessors(quest, entry, library, offered_evidence_ids, entry_scopes=entry_scopes)
                selected_faction = variant.faction
                if entry.giver_name != variant.giver_name:
                    raise ValueError("Selected principal giver differs from its verified offer variant")
            else:
                required_previous = {target for relation in quest.relations if relation.direction == "previous" for target in relation.targets}
                selected_faction = quest.faction
            if variant is None and quest.entry_gaps and not _nonblocking_item_access_predecessors(
                    quest, entry.prerequisite_dispositions):
                raise ValueError("A principal route still has unresolved original quest-field or identity gaps; "
                    f"group={group.key}; route={entry.route_key}; quest={quest.key}; document={quest.document_id}; "
                    f"entry_issues={[issue.model_dump(mode='json') for issue in quest.entry_issues]}; "
                    f"entry_gaps={quest.entry_gaps!r}. "
                    "Only typed predecessor-conjunction issues can be nonblocking when every exact target has an "
                    "optional_breadcrumb/nonblocking disposition citing that original relation. All other issues remain blocking.")
            acquisition = _validate_item_access(entry, group=group, quests=quests, library=library,
                offered=offered_evidence_ids) if entry.access_anchor else None
            _validate_prerequisites(entry.prerequisite_dispositions, quest=quest, required_previous=required_previous,
                entry=entry, group=group, quests=quests, library=library, offered=offered_evidence_ids,
                acquisition=acquisition, entry_scopes=entry_scopes)
            all_ids.extend(eid for item in entry.prerequisite_dispositions for eid in item.evidence_ids)
            all_ids.extend(referenced_evidence(entry.access_anchor))
            if entry.opening_contact is not None:
                validate_opening_contact(entry, quests=quests, library=library,
                    offered_evidence_ids=offered_evidence_ids, depiction_key=depiction_key)
                all_ids.extend(referenced_evidence(entry.opening_contact))
            if (entry.faction == "unknown" or selected_faction == "unknown"
                    or (entry.faction != selected_faction and selected_faction != "shared")
                    or (entry.faction != selected_faction and not entry.faction_evidence_ids)):
                raise ValueError("A principal route requires observed, consistent faction eligibility")
            _entry_scope_fields(entry_scopes, owner="story_source_gap", quest=quest, entry=entry, group=group,
                                library=library, offered=offered_evidence_ids,
                                questions=[*payload.source_gaps, *retained_questions])
            if variant is not None:
                views = _audience_views(entry.faction)
                prior_views = verified_offers.setdefault((variant.quest_id, variant.npc_id), set())
                if prior_views & views:
                    raise ValueError("Duplicate principal entries identify the same verified current offer and Start NPC in overlapping audience views")
                prior_views.update(views)
            if not entry.principal_evidence_ids or not entry.safe_surface_evidence_ids or not quest.giver_evidence_ids:
                raise ValueError("A principal route requires original opening, safe-surface and giver evidence")
            proof = _records(library, entry.principal_evidence_ids, offered_evidence_ids)
            if all(row.get("field_name", "").casefold() in {"id", "name", "start", "giver"} for row in proof.values()):
                raise ValueError("Giver/name/ID or graph-head identity alone cannot establish a principal story opening")
    for omission in payload.omissions:
        if omission.quest_key not in lookup or omission.quest_key in member_to_group:
            raise ValueError("Unknown or multiply accounted omitted quest")
        member_to_group[omission.quest_key] = "omitted"
        all_ids.extend(omission.evidence_ids)
    if set(member_to_group) != set(lookup):
        raise ValueError("Every observed quest needs a story disposition or explicit omission")
    for decision in payload.pair_decisions:
        if decision.left == decision.right or {decision.left, decision.right} - set(lookup):
            raise ValueError("Pair decision references unknown quest identities")
        together = member_to_group[decision.left] == member_to_group[decision.right] != "omitted"
        if together != (decision.decision == "merge"):
            raise ValueError("Semantic pair decision conflicts with final story grouping")
        all_ids.extend(decision.evidence_ids)
    allowed_question_targets = set(lookup) | {group.key for group in payload.groups}
    allowed_question_targets.update(entry.route_key for group in payload.groups for entry in group.entries)
    route_counts = Counter(entry.route_key for group in payload.groups for entry in group.entries)
    if subject_page_id:
        allowed_question_targets.add(subject_page_id)
    if len({question.key for question in payload.source_gaps}) != len(payload.source_gaps):
        raise ValueError("Duplicate story source question")
    retained = {question.key: question for question in retained_questions}
    for question in payload.source_gaps:
        if question.key in retained:
            # A newly split/renamed group must not erase the original question's
            # scope. This admits that exact retained issue, never a new target.
            validate_question_continuity([question], [retained[question.key]])
        else:
            if not question.affected_keys or set(question.affected_keys) - allowed_question_targets:
                raise ValueError("Story questions must name their exact affected inventory, group, quest or entry route")
            if any(route_counts[key] > 1 for key in question.affected_keys):
                raise ValueError("An ambiguous route alias cannot scope a question; use its specific quest/group key or distinct route label")
        all_ids.extend(question.evidence_ids)
    _records(library, all_ids, offered_evidence_ids)


STATIC_INVITATION_ACCESS_POLICY = """This is a static faction-filtered guide, not personal progress tracking. Write truthful conditional access without a universal-availability
promise, unlock walkthrough, later join presented as the beginning or exposure of protected names/presence through the map contact.
Do not demand proof of every possible availability condition when a principal opening is positively supported. Keep unresolved
mandatory predecessors, race/class restrictions or contradictory offer conditions material when they actually affect the proposed route.
"""


STORY_ACCOUNT_REASONING_POLICY = """
Compare whole accounts, not just the immediate activities of individual offers. An episode that earns trust, obtains cooperation,
follows a lead or hands the same inquiry onward may be a supporting part of that account even when its immediate task changes.
For meaningful ambiguous boundaries, consider the causal whole-account alternative and the strongest independent-account alternative
from original descriptions and outcomes. A meaningful humanitarian, personal, social or cultural account can still stand independently;
it need not change the whole region, create a permanent result, involve warfare or have a grand finale. Neither a bare progression link
nor a shared setting/theme decides the answer. Explain why the chosen boundary better serves understanding this place and its people.
An unread optional side offer alone does not establish a material completeness gap. A concrete original-backed lead to an important
missing account, an uncertain selected opening or an actual ambiguous account boundary can justify further material research.
"""

STORY_INSTRUCTION = """Determine the zone's major stories from the offered original sources and quest observations.
This is research, not the final manuscript: cover all relevant observations, without a prose word target or fixed story/card count.
Judge an account's narrative importance separately from the importance of its setting or activity. History, places and ordinary life
can enrich a guide without warranting their own major-story invitation. A major invitation leads into a coherent account substantially
important to understanding the place, its people or its culture; explain that significance from the originals. Personal, social and
cultural accounts need not involve warfare, zone-wide change or dramatic stakes. Do not manufacture importance or infer it from task
type, arc length, emotional tone or a desired card count.
Use story purpose, stakes, place-shaping developments and linked explanations; do not require faction warfare or any fixed theme.
Make actual semantic merge/split/keep-separate judgments, explaining meaningful ambiguous relationships in pair_decisions. A graph head,
same hub, shared villain, expansion, faction, level band or broad war theme is not a story boundary or proof of one story.
Connected steps can belong to different stories; disconnected subthreads can form one major story. Retain direct edges separately from
semantic joins. Do not split a long arc because of its length. Account for each observed quest once, or explain its omission.
Find principal narrative beginnings for each supported faction/route, distinguished from optional breadcrumbs, side branches and later joins.
Each entries item has a unique route_key within its group, including nonprincipal candidates. This key identifies that candidate,
not the shared story or progression route. Retain relevant later joins and breadcrumbs as research records with distinct keys;
only supported principal entries become public invitations. Distinct keys do not make later steps separate stories or invitations.
Principal means the first meaningful offer of this story, not an assertion of universal availability to every character at every
level or progression state. Require a positive introductory account and original offer/eligibility proof. A genuine beginning in a
neighboring region is eligible; do not omit relevant earlier story members solely because they occur elsewhere. Significance still
belongs to the requested guide, not every connected neighboring plot. An explicitly optional breadcrumb may precede the principal offer.
Read actual opening/prerequisite accounts: lowest IDs, first list items, title keywords and absent links prove no opening. Unknown faction
never means shared; same-name different-ID quests stay distinct. Missing prerequisites, template expansion, source proof or location data
remain explicit gaps. Give principal entries only with original opening/giver/eligibility proof; other candidates may stay unresolved.
For every observed preceding reference of a principal entry, provide prerequisite_dispositions with original proof. Keep known mandatory
conditions mandatory. story_relation=same_story requires tracing the meaningful narrative beginning earlier. external needs the original
unrelated account and must not relabel a member of this plot. Unknown/unexamined requirements cannot qualify a principal entry.
For each external mandatory condition, prerequisite_dispositions.evidence_ids must include its own requirement proof AND a delivered
Description/Objectives/Details original on the observed prerequisite quest's exact document_id. A related provider document or another
quest's account does not satisfy that narrative-document requirement. Use matching originals already delivered before requesting more.
Typed predecessor-conjunction issues alone may be nonblocking when every exact target has an explicit optional_breadcrumb/nonblocking
disposition citing that original predecessor field. Do not waive partial fields, identity, faction, mandatory or untyped gaps this way.
An item introduction may have access_anchor naming its actual item source and separate acquisition_quest_key. Prove the original
narrative Start-to-item identity, the item's acquisition through that offer, its actual contact and applicable scope/eligibility.
giver_name names that practical contact, not the item, its author or a later recipient. The acquisition offer need not belong to the plot.
Its own requirements belong in access_anchor.prerequisite_dispositions. access_only may name ONLY that exact source-bound acquisition
offer when it precedes the item introduction; it is still mandatory. Retain unrelated earlier gates separately rather than merging
their plots or searching for evidence that a documented gate can be skipped. No automatic alternative pickup is assumed.
An item route retains its original acquisition chain and genuine conditions. Select opening_contact BEFORE coordinate research when
an explicitly item/self-starting introduction directly instructs a meaningful initial
meeting: provide COMPLETE applicable original Objectives and Description, original introduction and exact linked NPC identity,
faction/frame/safe-surface proof and a semantic meeting_order decision. There must be no intervening activity BEFORE the meeting;
clearly ordered activity after that initial meeting is allowed. Multiple alternative first contacts or ambiguous order remain unresolved.
An End field, kill/collection target, completion dialogue or later presence is not opening proof. A missing Start field does not prove
self-starting behavior. Do not select this mode because the acquisition contact lacks coordinates. Keep author, acquisition giver and
recipient distinct: giver_name remains the real acquisition giver privately; the recipient uses opening_contact.contact_name and no
public giver label. Only independently qualified NPC location/mapper coordinates may locate that initial meeting; acquisition logistics
need no public pin for this mode. Other unsupported objects/mail/drop routes remain gaps; invent no mailbox or coordinate provider.
For introduction_kind=self_start there is no acquisition giver: giver_name and access_anchor must both be null. Retain genuine preceding
assignments as prerequisite_dispositions, and put the directly instructed initial contact in opening_contact.contact_name instead.
""" + STATIC_INVITATION_ACCESS_POLICY + """Propose brief in-world titles and invitations based on the safe opening premise; never print quest titles that reveal outcomes, gameplay
instructions, player/quest/boss terminology, later allegiance or the story's ending. A supported safe giver/location label is part of safety.
Evidence IDs refer only to originals actually supplied or read; structural leads are not lore proof. All semantic choices remain provisional
for independent review. No pilot zone answer list or prescribed number of groups applies."""

STORY_INSTRUCTION += """
source_gaps contains only structured unresolved questions or resolved questions with their actual proof/status. Give each an exact affected
inventory/group/quest/entry key, materiality and a next discriminating source. Use subject.id for whole-inventory coverage; that uncertainty
does not negate a separately supported selected entry. Successful chronology checks, safe historical context and scope reminders belong in
research_notes, not gaps. Group gaps likewise describe genuine remaining uncertainties, not successful safety findings.
Any material uncertainty must also appear in source_gaps as a structured Question with its exact scope and status.
Coordinate qualification follows this stage for supported principal entries; do not create a source gap merely because that map check
has not happened yet. When prior_source_questions are supplied after a bounded source followup, retain every question's exact key,
text, affected_keys, materiality and original evidence, updating its actual evidence-backed disposition. Reconsider the provisional
groups, entries and contextual gaps from the new originals; do not retain a missing-offer claim after its original offer is supplied.
context_source_questions contains other retained obligations. Update a relevant story question only with its same exact identity,
scope and original proof; unrelated landmark/child/card questions stay with their existing owner and need not appear in source_gaps.
Untyped group.gaps retain contextual limitations; their text alone does not determine whether publication is blocked.
A capture's global content_status=partial can mean unexpanded templates or missing rendered context. It does not mean every delivered
literal Questbox field is clipped. Use the quest observations' specific field/entry gaps and the original read coordinates. Fully read
fields remain usable original proof; uncertain template-generated relationships remain uncertain without discarding that usable text.
An offer_variants record binds one observed Wiki ID candidate to separate provider originals. It does not collapse the merged Wiki
field or approve a principal entry. Select offer_variant_id explicitly and read its FULL initial Description plus the Wiki context.
Source-specific quest keys can retain different original claims sharing a numeric ID. They are separate source observations, not proof
of separate tales or invitations. Do not merge by numeric ID or prefer whichever source appears first. Their identity entry issues
block ordinary principal entries; an exact qualified same-document offer may establish only its bound entry, leaving other source
claims and original ID disagreements intact. Report a scoped material source question when an important entry still needs proof.
Use a meaningful documented campaign mobilization or first story offer when its actual introductory account supports that role;
do not force an optional travel referral to be the only entry or claim an unverified alternative is available. Inbound referral Next
links do not establish this offer's mandatory Previous requirements. For a selected variant, variant_requirement_dispositions scopes
ONLY this quest observation's OWN merged Wiki Previous/prev and requirements/requires/race/races/class/classes fields.
Previous excludes blank, None, N/A, - and em dash; literal restriction fields additionally exclude All and Any (trim/case insensitive).
Give exactly one row per remaining field's original evidence ID, with applicability, positive original scope/eligibility proof and reason.
If no such fields remain, return variant_requirement_dispositions=[]. Never add provider field IDs, level, faction, ID, giver, Description
or other metadata to source_evidence_id. Provider originals may support a required row's evidence_ids when relevant, but are not themselves
the OWN Wiki requirement being scoped. Potentially mandatory contradictions remain material until disposed; do not
blanket-discard merged requirements. Identity binding alone resolves only the selected ID/giver/faction ambiguity. No proof of
universal availability is required. Newly raised irrelevant alternative-route questions are nonmaterial from the outset; preserve
every prior question's identity and materiality under the existing continuity rules.
"""


STORY_INSTRUCTION += STORY_ACCOUNT_REASONING_POLICY

def adjudicate_stories(run: Any, zone_id: str, *, quests: list[QuestObservation], source_packet: dict[str, Any],
                      phase_name: str = "guide-major-stories", max_turns: int = 4,
                      prior_questions: Collection[Question] = (),
                      context_questions: Collection[Question] = (),
                      entry_scopes: Collection[EntryScopeApplication] = ()) -> StoryDecisionPayload:
    """Real _Run.phase inference, with normal durable receipts/accounting/replay."""
    packet = {**source_packet, "quest_observations": [quest.model_dump(mode="json") for quest in quests]}
    if prior_questions:
        packet["prior_source_questions"] = [question.model_dump(mode="json") for question in prior_questions]
    if context_questions:
        packet["context_source_questions"] = [question.model_dump(mode="json") for question in context_questions]
    if prior_questions or context_questions:
        packet["prior_question_targets"] = [{"key": key} for key in sorted({key for question in [*prior_questions, *context_questions]
                                                                          for key in question.affected_keys})]
    if isinstance(packet.get("source_records"), list):
        packet["source_records"] = compact_source_records(packet["source_records"])

    def validate(payload: Any, offered: set[str]) -> None:
        validate_story_decisions(StoryDecisionPayload.model_validate(payload.model_dump()), quests=quests,
                                  library=run.library, offered_evidence_ids=offered, subject_page_id=zone_id,
                                  retained_questions=[*prior_questions, *context_questions],
                                  depiction_key=source_packet.get("depiction_key"), entry_scopes=entry_scopes)
        validate_question_continuity(payload.source_gaps, prior_questions)

    phase = run.phase(zone_id, phase_name, f"{zone_id}-research", StoryDecisionPayload, STORY_INSTRUCTION,
                      packet, terminal="submit_story_decisions", max_turns=max_turns,
                      source_tools=False, semantic_validator=validate)
    return StoryDecisionPayload.model_validate(phase.payload.model_dump())


def effective_entry_scope_questions(scopes: Collection[EntryScopeApplication], *, owner: EntryScopeOwner,
                                    payload: StoryDecisionPayload | None, quests: Collection[QuestObservation],
                                    library: Any, offered_evidence_ids: Collection[str],
                                    questions: Collection[Question]) -> set[str]:
    """Project exact readiness obligations; never edit original Question rows."""
    result = set()
    for scope in scopes:
        matches = [(group, entry) for group in payload.groups for entry in group.entries if scope.matches(entry)] if payload else []
        if len(matches) != 1:
            raise ValueError("Entry scope no longer identifies one retained entry")
        group, entry = matches[0]
        quest = next((quest for quest in quests if quest.key == entry.quest_key), None)
        if quest is None:
            raise ValueError("Entry scope lost its original quest observation")
        scope.apply(owner, entry=entry, quest=quest, group=group, library=library,
                    offered_evidence_ids=offered_evidence_ids, questions=questions)
        if scope.question.key in result:
            raise ValueError("Entry scope duplicates an inherited question")
        result.add(scope.question.key)
    return result


def story_invitations(payload: StoryDecisionPayload, *, zone_id: str, quests: list[QuestObservation],
                      maps: dict[str, MapResolution], include_source_questions: bool = True,
                      entry_scopes: Collection[EntryScopeApplication] = (), library: Any = None,
                      offered_evidence_ids: Collection[str] = ()) -> tuple[list[StoryInvitation], list[str]]:
    """Only supported principal variants become public cards; gaps stay private."""
    lookup = {quest.key: quest for quest in quests}
    scoped_questions = effective_entry_scope_questions(entry_scopes, owner="entry_completeness", payload=payload,
        quests=quests, library=library, offered_evidence_ids=offered_evidence_ids, questions=payload.source_gaps)
    invitations, gaps = [], [question.question for question in payload.source_gaps
                            if include_source_questions and question.material and question.status != "resolved"
                            and question.key not in scoped_questions]
    physical_offers: dict[tuple[Any, ...], list[tuple[str, set[str]]]] = {}
    for group in payload.groups:
        if group.disposition != "major":
            continue
        family = story_family_id(zone_id, lookup[group.identity_anchor_quest_key])
        for entry in group.entries:
            if entry.kind != "principal":
                continue
            lookup_key = family + "-" + entry.route_key
            variant = lookup_key
            resolution = maps.get(lookup_key)
            if resolution is None or resolution.target is None or resolution.status != "resolved":
                gaps.append(f"{variant}: verified initial map destination unavailable")
                continue
            access_quest = entry_access_quest(entry, quests)
            selected = selected_offer_variant(access_quest, entry)
            effective_id = selected.quest_id if selected else access_quest.quest_id
            if resolution.faction != entry.faction or (resolution.target.quest_id is not None
                                                       and resolution.target.quest_id != effective_id):
                gaps.append(f"{variant}: map target belongs to a different faction or quest entry")
                continue
            if (resolution.entry_document_id != access_quest.document_id
                    or resolution.entry_wiki_url != access_quest.wiki_url) and entry.opening_contact is None:
                gaps.append(f"{variant}: verified map belongs to a different quest source identity")
                continue
            if entry.opening_contact is not None and (
                resolution.entry_document_id != lookup[entry.quest_key].document_id
                or resolution.entry_wiki_url != lookup[entry.quest_key].wiki_url
                or resolution.target.quest_id is not None or resolution.giver_name is not None
                or resolution.contact_name != entry.opening_contact.contact_name
            ):
                gaps.append(f"{variant}: map is not the verified opening-contact destination")
                continue
            binding = _story_access_binding(entry, quests, entry_scopes=entry_scopes)
            if binding is not None and (resolution.story_access != binding
                    or set(binding["evidence_ids"]) - set(resolution.evidence_ids)):
                gaps.append(f"{variant}: narrative and physical access binding is missing or changed")
                continue
            if entry.opening_contact is None and entry.giver_name is not None and entry.giver_name != resolution.giver_name:
                gaps.append(f"{variant}: public giver label disagrees with the verified entry destination")
                continue
            # Editorial route labels can change; public identity follows the
            # actual principal quest, faction and canonical destination instead.
            variant = family + "-entry-" + sha256((lookup[entry.quest_key].key + "\n" + entry.faction
                                                   + "\n" + resolution.target.destination_id).encode()).hexdigest()[:16]
            if entry.faction == "unknown":
                gaps.append(f"{variant}: unknown faction")
                continue
            if re.search(r"\b(?:players?|quests?|boss(?:es)?|levels?|unlock)\b", entry.title + " " + entry.call_to_action, re.I):
                gaps.append(f"{variant}: public invitation contains gameplay terminology")
                continue
            invitations.append(StoryInvitation(id="invitation-" + variant.removeprefix("story-"), story_family_id=family,
                entry_variant_id=variant, title=entry.title, call_to_action=RichText(text=entry.call_to_action),
                faction=entry.faction, entry_ref=entry.quest_key, map_target=resolution.target,
                giver_name=None if entry.opening_contact else entry.giver_name))
            identity = effective_id if effective_id is not None else str(access_quest.wiki_url)
            physical = (identity, resolution.target.ui_map_id, resolution.target.x, resolution.target.y)
            physical_offers.setdefault(physical, []).append((invitations[-1].id, _audience_views(entry.faction)))
    duplicated = set()
    for offers in physical_offers.values():
        for index, (identifier, views) in enumerate(offers):
            if any(views & other_views for other_index, (_, other_views) in enumerate(offers) if index != other_index):
                duplicated.add(identifier)
    if duplicated:
        gaps.append("Duplicate verified current offers need corrected source/entry choices before invitation publication")
        invitations = [invitation for invitation in invitations if invitation.id not in duplicated]
    return invitations, gaps
