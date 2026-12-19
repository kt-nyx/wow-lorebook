from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from research_fakes import ScriptedCodex

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_maps import MapResolution
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    adjudicate_stories,
    observe_quests,
    story_family_id,
    story_invitations,
    validate_story_decisions,
)
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.stage import ResearchConfiguration, _prepare


def quest_library(tmp_path: Path, rows: list[dict[str, Any]] | None = None) -> tuple[CaptureLibrary, list[str]]:
    rows = rows or [
        {"id": 101, "title": "The First Call", "side": "Both", "previous": "None"},
        {"id": 102, "title": "The Second Vigil", "side": "Both", "previous": "[[The First Call]]"},
        {"id": 103, "title": "Across the River", "side": "Alliance", "previous": "None"},
        {"id": 104, "title": "A Separate Trouble", "side": "Horde", "previous": "[[The Second Vigil]]"},
    ]
    store, caps = CaptureStore(tmp_path / "objects"), []
    for index, row in enumerate(rows):
        fields = {"id": row["id"], "start": "[[Warden Lysa]] {{Co|35|62|Western Plaguelands}}",
                  "description": "The town's account establishes the initial appeal and the danger to its old records.",
                  **{key: value for key, value in row.items() if key not in {"title", "id"}}}
        source = "{{Questbox\n" + "\n".join(f"|{key}={value}" for key, value in fields.items()) + "\n}}"
        raw = store.put_raw(source.encode())
        cap = normalize_wikitext(source, identity=SourceIdentity(wiki_id="warcraft-en", page_id=1000 + index,
            canonical_title=row["title"], canonical_url="https://warcraft.wiki.gg/wiki/" + row["title"].replace(" ", "_"),
            revision_id=2000 + index), raw_object_hash=raw)
        store.put_capture(cap)
        caps.append(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=tuple(cap.digest for cap in caps)))
    offered = []
    for doc, cap in library._captures.items():
        for field in cap.fields:
            if field.text:
                result = library.read(doc, selection=f"field:{field.id}")
                offered.extend(unit["evidence_id"] for unit in result["units"])
    return library, offered


def payload_for(quests: list, *, members: list[str] | None = None) -> dict:
    by_id = {quest.key: quest for quest in quests}
    members = members or [quest.key for quest in quests]
    anchor = by_id[members[0]]
    evidence = anchor.field_evidence["description"]
    return {"groups": [{"key": "records", "identity_anchor_quest_key": anchor.key,
        "member_quest_keys": members, "disposition": "major", "significance_reason": "The old records shape the town's enduring purpose.",
        "evidence_ids": evidence, "joins": [], "entries": [{"route_key": "shared-main", "quest_key": anchor.key,
            "kind": "principal", "faction": anchor.faction, "principal_evidence_ids": evidence,
            "reason": "The original account establishes this opening independently of graph order.",
            "title": "The Town's Forgotten Records", "call_to_action": "Lend the town's wardens your aid.",
            "safe_surface_evidence_ids": evidence}], "gaps": []}],
        "omissions": [{"quest_key": quest.key, "reason": "A separate smaller concern.", "evidence_ids": quest.evidence_ids}
                      for quest in quests if quest.key not in members], "pair_decisions": [], "source_gaps": []}


def test_original_quest_ids_factions_and_and_or_are_retained(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [
        {"id": 10, "title": "A Call", "previous": "[[A]] and [[B]]", "next": "[[C]] or [[D]]"},
        {"id": 11, "title": "A Call (Alliance)", "side": "Alliance", "previous": "[[A]], [[B]]"},
        {"id": 12, "title": "A Call (Horde)", "side": "Horde", "breadcrumb": "[[A Far Away Call]]"},
    ])
    quests = observe_quests(library, offered)
    assert [quest.quest_id for quest in quests] == [10, 11, 12]
    assert quests[0].faction == "unknown" and quests[0].faction_evidence_ids == []
    assert [relation.mode for relation in quests[0].relations] == ["all_of", "any_of"]
    assert quests[1].relations[0].mode == "unknown"
    assert quests[2].relations[0].direction == "breadcrumb"
    assert all(relation.provenance == "observed_field" for quest in quests for relation in quest.relations)


def test_connected_split_disconnected_merge_and_same_hub_separation(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path)
    quests = observe_quests(library, offered)
    payload = payload_for(quests, members=["quest-101", "quest-102", "quest-103"])
    payload["groups"][0]["joins"] = [
        {"left": "quest-101", "right": "quest-102", "provenance": "observed_chain", "reason": "Direct sequel.",
         "evidence_ids": quests[1].relations[0].evidence_ids},
        {"left": "quest-102", "right": "quest-103", "provenance": "semantic_interpretation", "reason": "The remote archive carries the same stolen records.",
         "evidence_ids": quests[2].field_evidence["description"]},
    ]
    payload["pair_decisions"] = [
        {"left": "quest-101", "right": "quest-103", "decision": "merge", "reason": "Disconnected but shared central account.",
         "evidence_ids": quests[0].field_evidence["description"]},
        {"left": "quest-102", "right": "quest-104", "decision": "split", "reason": "Direct travel handoff, different story.",
         "evidence_ids": quests[3].field_evidence["description"]},
    ]
    validate_story_decisions(StoryDecisionPayload.model_validate(payload), quests=quests, library=library, offered_evidence_ids=offered)
    payload["groups"][0]["joins"][1]["provenance"] = "observed_chain"
    with pytest.raises(ValueError, match="relabeled"):
        validate_story_decisions(StoryDecisionPayload.model_validate(payload), quests=quests, library=library, offered_evidence_ids=offered)


def test_no_length_cap_or_lowest_id_anchor_and_stable_family_identity(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [{"id": index, "title": f"Stage {index}", "side": "Both"} for index in range(1, 41)])
    quests = observe_quests(library, offered)
    payload = payload_for(quests)
    payload["groups"][0]["identity_anchor_quest_key"] = "quest-35"
    payload["groups"][0]["entries"][0]["quest_key"] = "quest-35"
    validate_story_decisions(StoryDecisionPayload.model_validate(payload), quests=quests, library=library, offered_evidence_ids=offered)
    anchor = next(quest for quest in quests if quest.key == "quest-35")
    assert story_family_id("zone-grove", anchor) == story_family_id("zone-grove", anchor.model_copy())
    assert len(payload["groups"][0]["member_quest_keys"]) == 40


@pytest.mark.parametrize("fault", ["unknown-faction", "false-shared", "giver-only", "unread", "duplicate", "missing"])
def test_principal_and_coverage_proofs_cannot_be_guessed(tmp_path: Path, fault: str) -> None:
    library, offered = quest_library(tmp_path)
    quests = observe_quests(library, offered)
    data = payload_for(quests)
    entry = data["groups"][0]["entries"][0]
    if fault == "unknown-faction":
        quests[0].faction = "unknown"
    elif fault == "false-shared":
        quests[0].faction = "alliance"
    elif fault == "giver-only":
        entry["principal_evidence_ids"] = quests[0].giver_evidence_ids
    elif fault == "unread":
        entry["principal_evidence_ids"] = ["ev-unread"]
    elif fault == "duplicate":
        data["groups"][0]["member_quest_keys"].append(quests[0].key)
    else:
        data["groups"][0]["member_quest_keys"].pop()
    with pytest.raises(ValueError):
        validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library, offered_evidence_ids=offered)


def test_optional_breadcrumb_and_later_join_do_not_become_public_cards(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path)
    quests = observe_quests(library, offered)
    data = payload_for(quests)
    entry = data["groups"][0]["entries"][0]
    data["groups"][0]["entries"].extend([{**entry, "route_key": "outside", "kind": "optional_breadcrumb"},
                                        {**entry, "route_key": "late", "kind": "later_join"}])
    payload = StoryDecisionPayload.model_validate(data)
    validate_story_decisions(payload, quests=quests, library=library, offered_evidence_ids=offered)
    variant = story_family_id("zone-grove", quests[0]) + "-shared-main"
    resolution = MapResolution(status="resolved", target={"ui_map_id": 22, "x": .35, "y": .62,
        "destination_id": "warden-camp", "quest_id": 101}, gaps=[], catalog_build="12.1.5.70961",
        catalog_sha256="a" * 64, evidence_ids=quests[0].evidence_ids, faction="shared", giver_name="Warden Lysa")
    resolution.entry_document_id = quests[0].document_id
    resolution.entry_wiki_url = quests[0].wiki_url
    cards, gaps = story_invitations(payload, zone_id="zone-grove", quests=quests, maps={variant: resolution})
    assert len(cards) == 1 and not gaps and cards[0].map_target.ui_map_id == 22
    cards, gaps = story_invitations(payload, zone_id="zone-grove", quests=quests, maps={})
    assert not cards and "map destination unavailable" in gaps[0]
    wrong = resolution.model_copy(update={"faction": "horde"})
    assert not story_invitations(payload, zone_id="zone-grove", quests=quests, maps={variant: wrong})[0]
    wrong = resolution.model_copy(deep=True)
    wrong.target.quest_id = None
    wrong.entry_document_id = quests[1].document_id
    wrong.entry_wiki_url = quests[1].wiki_url
    assert not story_invitations(payload, zone_id="zone-grove", quests=quests, maps={variant: wrong})[0]


def test_actual_phase_interface_invokes_validated_semantic_decision(tmp_path: Path) -> None:
    library, _ = quest_library(tmp_path)
    directory = tmp_path / "input"
    directory.mkdir()
    primary = library.source_view.capture_digests[0]
    (directory / "capture-input.json").write_text(json.dumps({"schema_version": "capture_research_input.v1",
        "store_path": "../objects", "source_view_ref": library.source_view.digest,
        "bindings": {primary: {"project_page_id": "zone-grove", "entity_type": "zone", "source_role": "primary"}},
        "requested_pages": [{"entity_id": "zone-grove", "entity_type": "zone", "primary_capture_digest": primary}]}), encoding="utf-8")
    calls = []
    expected = None

    def provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        assert [tool["name"] for tool in body["tools"]] == ["submit_story_decisions"]
        packet = json.loads(body["input"][-1]["content"])
        assert isinstance(packet["source_records"], dict)
        return httpx.Response(200, json={"id": "story-turn", "status": "completed", "output": [{"type": "function_call",
            "name": "submit_story_decisions", "arguments": expected.model_dump_json(), "call_id": "story-call"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "story-fixture")
    run = _prepare(directory, tmp_path / "run", ScriptedCodex(ledger, provider), ledger, "story-run",
                   ResearchConfiguration(publication_format="guide-v2"), False)
    units = []
    for doc in run.library.documents:
        result = run.sources.execute("inspect_quest_fields", {"document_id": doc, "start": 0, "limit": 20, "max_chars": 6000},
            operation_id="bulk-" + doc, role="zone-grove-research", documents={doc}, references=set())
        units.extend(result["units"])
    quests = observe_quests(run.library, [unit["evidence_id"] for unit in units])
    expected = StoryDecisionPayload.model_validate(payload_for(quests))
    from pipeline.research.models import Question
    expected.source_gaps.append(Question(key="optional-road-name", question="What older name did this road have?",
        affected_keys=["shared-main"], material=False, next_discriminating_source_or_null="Regional historical maps",
        status="open", evidence_ids=[], resolution_or_null=None))
    assert adjudicate_stories(run, "zone-grove", quests=quests, source_packet={"source_records": units}) == expected
    assert adjudicate_stories(run, "zone-grove", quests=quests, source_packet={"source_records": units}) == expected
    assert len(calls) == 1
    assert run.state.data["counters"]["zone-grove-research"] == 1
    run.sources.close()


def test_partial_original_field_never_becomes_complete_chain(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path)
    quest = observe_quests(library, offered)[1]
    full = library.record(quest.relations[0].evidence_ids[0])
    short = library.read(full["document_id"], selection=f"field:{full['field_id']}", max_chars=3)
    updated = [eid for eid in offered if eid != full["evidence_id"]] + [short["units"][0]["evidence_id"]]
    partial = next(quest for quest in observe_quests(library, updated) if quest.key == "quest-102")
    assert not partial.relations and any("partial" in gap for gap in partial.gaps)
    repaired = next(quest for quest in observe_quests(library, updated + [full["evidence_id"]]) if quest.key == "quest-102")
    assert repaired.relations and not any("partial" in gap for gap in repaired.gaps)


def test_unexpanded_predecessor_is_not_silently_no_prerequisite(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Call", "side": "Both", "previous": "{{q|Earlier Step}}"}])
    quests = observe_quests(library, offered)
    assert quests[0].relations[0].targets == [] and quests[0].entry_gaps
    with pytest.raises(ValueError, match="unresolved"):
        validate_story_decisions(StoryDecisionPayload.model_validate(payload_for(quests)), quests=quests,
                                  library=library, offered_evidence_ids=offered)


def test_multiple_source_ids_remain_ambiguous_without_route_mapping(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [{"id": "101, 102", "title": "A Call", "side": "Both"}])
    quest = observe_quests(library, offered)[0]
    assert quest.quest_id is None and quest.observed_quest_ids == [101, 102] and quest.entry_gaps


def test_preceding_reference_requires_explicit_optional_or_nonblocking_proof(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Call", "side": "Both", "previous": "[[A Distant Call]]"}])
    quests = observe_quests(library, offered)
    data = payload_for(quests)
    with pytest.raises(ValueError, match="preceding"):
        validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library, offered_evidence_ids=offered)
    data["groups"][0]["entries"][0]["prerequisite_dispositions"] = [{"target_url": quests[0].relations[0].targets[0],
        "disposition": "optional_breadcrumb", "evidence_ids": quests[0].field_evidence["description"],
        "reason": "The original account independently establishes the distant message as optional."}]
    validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library, offered_evidence_ids=offered)


def test_explicit_neutral_quest_eligibility_and_optional_unknowns_do_not_restore_defaults(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Call", "faction": "Neutral",
        "next": "{{q|Later Step}}", "other-faction": "A Call (Horde)"}])
    quests = observe_quests(library, offered)
    assert quests[0].faction == "shared" and quests[0].gaps and not quests[0].entry_gaps
    validate_story_decisions(StoryDecisionPayload.model_validate(payload_for(quests)), quests=quests, library=library, offered_evidence_ids=offered)


def test_story_questions_are_scoped_and_context_notes_are_not_blockers(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path)
    quests = observe_quests(library, offered)
    data = payload_for(quests)
    data["research_notes"] = ["The older catastrophe is safe historical context; the later outcome remains protected."]
    data["source_gaps"] = [{"key": "inventory-coverage", "question": "Which other major stories belong in the full inventory?",
        "affected_keys": ["zone-grove"], "material": True, "next_discriminating_source_or_null": "Remaining source-backed regional storyline accounts",
        "status": "open", "evidence_ids": [], "resolution_or_null": None}]
    payload = StoryDecisionPayload.model_validate(data)
    validate_story_decisions(payload, quests=quests, library=library, offered_evidence_ids=offered, subject_page_id="zone-grove")
    variant = story_family_id("zone-grove", quests[0]) + "-shared-main"
    resolution = MapResolution(status="resolved", target={"ui_map_id": 22, "x": .35, "y": .62,
        "destination_id": "warden-camp", "quest_id": 101}, gaps=[], catalog_build="12.1.5.70961",
        catalog_sha256="a" * 64, evidence_ids=quests[0].evidence_ids, faction="shared", giver_name="Warden Lysa",
        entry_document_id=quests[0].document_id, entry_wiki_url=quests[0].wiki_url)
    cards, gaps = story_invitations(payload, zone_id="zone-grove", quests=quests, maps={variant: resolution})
    assert len(cards) == 1 and len(gaps) == 1 and "older catastrophe" not in " ".join(gaps)
    payload.source_gaps[0].material = False
    payload.groups[0].gaps = [payload.source_gaps[0].question]
    cards, gaps = story_invitations(payload, zone_id="zone-grove", quests=quests, maps={variant: resolution})
    assert len(cards) == 1 and gaps == []
    payload.source_gaps[0].affected_keys = ["invented-route"]
    with pytest.raises(ValueError, match="exact affected"):
        validate_story_decisions(payload, quests=quests, library=library, offered_evidence_ids=offered, subject_page_id="zone-grove")


def test_question_cannot_use_a_route_alias_repeated_across_stories(tmp_path: Path) -> None:
    library, offered = quest_library(tmp_path)
    quests = observe_quests(library, offered)
    data = payload_for(quests, members=["quest-101"])
    other = dict(data["groups"][0])
    other.update(key="another-story", identity_anchor_quest_key="quest-102", member_quest_keys=["quest-102"], disposition="supporting")
    other["entries"] = [{**other["entries"][0], "quest_key": "quest-102", "kind": "later_join"}]
    data["groups"].append(other)
    data["omissions"] = [item for item in data["omissions"] if item["quest_key"] != "quest-102"]
    data["source_gaps"] = [{"key": "route-question", "question": "Which branch applies?", "affected_keys": ["shared-main"],
        "material": True, "next_discriminating_source_or_null": "The branch account", "status": "open", "evidence_ids": [], "resolution_or_null": None}]
    with pytest.raises(ValueError, match="ambiguous route alias"):
        validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library, offered_evidence_ids=offered)


def test_probe_focus_preserves_mixed_infobox_and_opening_account() -> None:
    import importlib.util
    from types import SimpleNamespace

    path = Path("artifacts/guide-implementation/stage3/story-probe/preflight03.py")
    spec = importlib.util.spec_from_file_location("story_preflight", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    library = SimpleNamespace(documents={"doc": {"name": "A Call"}})
    template = "{{Questbox|id=101|start=[[Warden Lysa]]}}"
    rows = [{"document_id": "doc", "evidence_id": "mixed", "kind": "paragraph", "block_index": 0,
             "text": template + "\nThe woodland is sick, and the wardens seek its cause."},
            {"document_id": "doc", "evidence_id": "duplicate", "kind": "paragraph", "block_index": 1,
             "text": template}]
    retained, omitted = module.focus_records(library, rows, "The Grove")
    assert retained == [rows[0]]
    assert omitted == {"raw-infobox-duplicates-original-fields": 1}
