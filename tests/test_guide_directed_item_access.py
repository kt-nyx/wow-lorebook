"""Exact positive item-start edges avoid any default-title alias assumption."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_stories import payload_for
from test_guide_story_access import bind, validate

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_stories import StoryDecisionPayload, observe_quests
from pipeline.research.normalization import normalize_wikitext


def case(
    tmp_path,
    *,
    item_id=9001,
    qbegin="Harbor Appeal",
    start="Sealed Instructions (starter)",
    relation="A patrol guard drops [[Sealed Instructions]], which begins [[Harbor Appeal]].",
    heading="Notes",
    side="Alliance",
    retained_provider=False,
):
    texts = [
        (
            "Harbor Appeal",
            "{{Questbox|id=101|side=Alliance|name=Harbor Appeal|category=Harbor March|start=[["
            + start
            + "]]|previous=[[Courier Notice]]|description=The archivist asks for help preserving the harbor records.}}",
        ),
        (
            "Courier Notice",
            "{{Questbox|id=102|side="
            + side
            + "|name=Courier Notice|category=Harbor March|start=[[Courier Mira]] {{co|35|62|Harbor March}}|previous=None|description=Help patrol the harbor.}}\n=="
            + heading
            + "==\n"
            + relation,
        ),
        (
            "Sealed Instructions (starter)",
            "{{For|the quest item|Sealed Instructions}}\n{{#data:Itemtip|name=Sealed Instructions|itemid="
            + str(item_id)
            + "|qbegin="
            + qbegin
            + "}}\n\nThis item starts [[Harbor Appeal]].",
        ),
    ]
    if retained_provider:
        texts.append(("Retained provider original", "The original provider supplies an offer and an actual contact."))
    store = CaptureStore(tmp_path / "objects")
    captures = []
    for index, (title, raw) in enumerate(texts):
        capture = normalize_wikitext(
            raw,
            identity=SourceIdentity(
                wiki_id="warcraft-en",
                page_id=700 + index,
                revision_id=800 + index,
                canonical_title=title,
                canonical_url=("https://www.wowhead.com/quest=90909/retained-provider-original"
                    if title == "Retained provider original" else "https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")),
            ),
            raw_object_hash=store.put_raw(raw.encode()),
        )
        store.put_capture(capture)
        captures.append(capture.digest)
    library = CaptureLibrary(store, SourceView(capture_digests=tuple(captures)))
    offered = set()
    for doc, cap in library._captures.items():
        offered.update(unit["evidence_id"] for unit in library.read(doc, max_chars=10000)["units"])
        for field in cap.fields:
            if field.text:
                offered.update(
                    unit["evidence_id"]
                    for unit in library.read(doc, selection="field:" + field.id)["units"]
                )
    quests = observe_quests(library, offered)
    narrative = next(q for q in quests if q.quest_id == 101)
    access = next(q for q in quests if q.quest_id == 102)
    item_doc = next(
        doc
        for doc, meta in library.documents.items()
        if meta["name"] == "Sealed Instructions (starter)"
    )
    item_ids = [eid for eid in offered if library.record(eid)["document_id"] == item_doc]
    relation_ids = [
        eid
        for eid in offered
        if library.record(eid)["document_id"] == access.document_id
        and heading in library.record(eid).get("headings", [])
        and not library.record(eid).get("field_id")
    ]
    proof = dict(
        relation="obtaining_item_starts_narrative",
        item_id=9001,
        narrative_quest_id=101,
        narrative_identity_evidence_ids=narrative.field_evidence["id"],
        item_identity_evidence_ids=item_ids,
        item_start_evidence_ids=item_ids,
        acquisition_relation_evidence_ids=relation_ids,
        reason="The complete acquisition original positively describes obtaining the item starting this exact narrative. Its default item link is not an alias assertion.",
    )
    raw = payload_for(quests, members=[narrative.key])
    entry = raw["groups"][0]["entries"][0]
    source_proof = [
        *narrative.giver_evidence_ids,
        *narrative.field_evidence["previous"],
        *access.field_evidence["description"],
        *item_ids,
        *relation_ids,
    ]
    entry.update(
        giver_name="Courier Mira",
        faction="alliance",
        faction_evidence_ids=narrative.faction_evidence_ids,
        prerequisite_dispositions=[
            dict(
                target_url=str(access.wiki_url),
                disposition="mandatory",
                story_relation="access_only",
                evidence_ids=source_proof,
                reason="Only the actual narrative Previous field establishes this retained acquisition condition.",
            )
        ],
        access_anchor=dict(
            kind="item_acquisition_by_narrative_start",
            acquisition_quest_key=access.key,
            item_document_id=item_doc,
            item_name="Sealed Instructions",
            evidence_ids=source_proof,
            scope_evidence_ids=source_proof,
            prerequisite_dispositions=[],
            directed_start_proof=proof,
            reason="A positive directed original chain, with no item-title equivalence or exclusive-route claim.",
        ),
    )
    return SimpleNamespace(
        library=library,
        offered=offered,
        quests=quests,
        narrative=narrative,
        access=access,
        item_doc=item_doc,
        payload=StoryDecisionPayload.model_validate(raw),
        contact_zone="Harbor March",
    )


def test_positive_direction_chain_preserves_actual_identity_access_and_map(tmp_path):
    current = case(tmp_path)
    before = deepcopy(current.payload.model_dump(mode="json"))
    validate(current)
    result = bind(current)
    assert result.status == "resolved" and result.target.quest_id == 102
    assert result.story_access["item_access"]["directed_start_proof"]["item_id"] == 9001
    assert result.story_access["narrative_quest_key"] == "quest-101"
    assert current.payload.model_dump(mode="json") == before
    # The old backlink-only variant remains a separate, stricter historical contract.
    legacy = deepcopy(before)
    anchor = legacy["groups"][0]["entries"][0]["access_anchor"]
    anchor["kind"] = "item_acquisition"
    anchor.pop("directed_start_proof")
    with pytest.raises(ValueError, match="original acquisition evidence"):
        validate(current, payload=StoryDecisionPayload.model_validate(legacy))


@pytest.mark.parametrize(
    "defect",
    [
        "item-id",
        "narrative-id",
        "qbegin",
        "unrelated-quest",
        "wrong-start",
        "cropped",
        "unread",
        "history",
        "wrong-faction",
    ],
)
def test_directed_item_access_refuses_changed_or_incomplete_positive_edges(tmp_path, defect):
    kwargs = {
        "item-id": {"item_id": 9002},
        "qbegin": {"qbegin": "Another Appeal"},
        "unrelated-quest": {
            "relation": "The guard drops [[Sealed Instructions]] during [[Other Concern]]."
        },
        "wrong-start": {"start": "Sealed Instructions"},
        "history": {"heading": "History"},
        "wrong-faction": {"side": "Horde"},
    }.get(defect, {})
    current = case(tmp_path, **kwargs)
    anchor = current.payload.groups[0].entries[0].access_anchor
    if defect == "narrative-id":
        anchor.directed_start_proof.narrative_quest_id = 999
    elif defect == "unread":
        current.offered.remove(anchor.directed_start_proof.acquisition_relation_evidence_ids[0])
    elif defect == "cropped":
        original = current.library.record(
            anchor.directed_start_proof.acquisition_relation_evidence_ids[0]
        )
        cropped = current.library.read(
            current.access.document_id, selection=original["block_id"], max_chars=20
        )["units"][0]
        current.offered.add(cropped["evidence_id"])
        anchor.directed_start_proof.acquisition_relation_evidence_ids = [cropped["evidence_id"]]
    with pytest.raises(ValueError):
        validate(current)


def test_dependency_handoff_forwards_only_delivered_exact_item_identity_and_start(tmp_path):
    from pipeline.research.guide_entries import item_start_dependency_evidence
    from pipeline.research.guide_stories import _offered_item_fields

    current = case(tmp_path)
    result = item_start_dependency_evidence(current.library, current.quests, current.offered)
    assert result and result <= current.offered
    item_rows = [current.library.record(eid) for eid in result]
    assert {row["document_id"] for row in item_rows} == {current.item_doc}
    fields = _offered_item_fields(current.library, current.item_doc, item_rows)
    assert fields["id"] == {"9001"}
    assert any("This item starts" in row["text"] for row in item_rows)
    # A drop description by itself cannot silently deliver the unread item fields.
    none = {eid for eid in current.offered if current.library.record(eid)["document_id"] != current.item_doc}
    assert not item_start_dependency_evidence(current.library, current.quests, none)


def test_dependency_handoff_requires_exact_start_destination(tmp_path):
    from pipeline.research.guide_entries import item_start_dependency_evidence

    current = case(tmp_path, start="Sealed Instructions")
    # Shared titles do not make the default item article its starter disambiguation.
    assert not item_start_dependency_evidence(current.library, current.quests, current.offered)


def test_legacy_untagged_access_parses_without_relaxing_directed_or_native_schema(tmp_path):
    from jsonschema import Draft202012Validator

    from pipeline.research.guide_stories import (
        DirectedItemAccessAnchor,
        ItemAccessAnchor,
        StoryEntry,
    )
    from pipeline.research.models import schema_for_model

    current = case(tmp_path)
    directed = current.payload.groups[0].entries[0].model_dump(mode="json")
    old = deepcopy(directed)
    old["access_anchor"].pop("kind")
    old["access_anchor"].pop("directed_start_proof")
    untouched = deepcopy(old)
    restored = StoryEntry.model_validate_json(json.dumps(old))
    assert type(restored.access_anchor) is ItemAccessAnchor
    assert restored.access_anchor.kind == "item_acquisition"
    expected = {**old["access_anchor"], "kind": "item_acquisition"}
    assert restored.access_anchor.model_dump(mode="json") == expected
    assert old == untouched
    assert isinstance(StoryEntry.model_validate_json(json.dumps(directed)).access_anchor, DirectedItemAccessAnchor)
    for bad in (deepcopy(directed), deepcopy(old)):
        if "directed_start_proof" in bad["access_anchor"]:
            bad["access_anchor"].pop("kind")
        else:
            bad["access_anchor"]["kind"] = "unknown_kind"
        with pytest.raises(ValueError):
            StoryEntry.model_validate_json(json.dumps(bad))
    schema = schema_for_model(StoryEntry)
    for name in ("ItemAccessAnchor", "DirectedItemAccessAnchor"):
        assert "kind" in schema["$defs"][name]["required"]
    assert Draft202012Validator(schema).is_valid(restored.model_dump(mode="json"))
    assert not Draft202012Validator(schema).is_valid(old)


@pytest.mark.parametrize("quests", [[], [SimpleNamespace(giver_evidence_ids=[])]])
def test_dependency_handoff_with_no_targets_does_not_scan_unrelated_sources(quests):
    from pipeline.research.guide_entries import item_start_dependency_evidence

    class Reader:
        def record(self, _):
            raise AssertionError("No target can use this unrelated original")

    assert item_start_dependency_evidence(Reader(), quests, {"unrelated-original"}) == set()


def test_dependency_handoff_preserves_mixed_provider_authority_and_strict_public_links(tmp_path):
    from pipeline.research.guide_entries import item_start_dependency_evidence
    from pipeline.research.guide_inventory import _url
    from pipeline.research.guide_stories import _offered_item_fields

    current = case(tmp_path, retained_provider=True)
    providers = {eid: deepcopy(current.library.record(eid)) for eid in current.offered
        if current.library.record(eid)["url"].startswith("https://www.wowhead.com/")}
    assert providers
    required = item_start_dependency_evidence(current.library, current.quests, current.offered)
    assert required and required <= current.offered and not required.intersection(providers)
    item_rows = [current.library.record(eid) for eid in required]
    fields = _offered_item_fields(current.library, current.item_doc, item_rows)
    assert fields["id"] == {"9001"} and fields["qbegin"] == {"Harbor Appeal"}
    assert any("This item starts" in row["text"] for row in item_rows)
    assert providers == {eid: current.library.record(eid) for eid in providers}
    with pytest.raises(ValueError, match="observed approved wiki article"):
        _url(next(iter(providers.values()))["url"])
    validate(current)
    assert bind(current).status == "resolved"
