"""Exact generated JSON must survive the saved default/revealed handoff."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from pipeline.addon.guide_v2 import format_guide, project_guide, validate_guide
from pipeline.contracts.guide_v2 import ViewContext
from pipeline.research.guide_authoring import PreparedDraft
from pipeline.research.guide_workflow import save_guide_views
from pipeline.research.models import schema_for_model
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, digest


def _question_basis(tmp_path):
    from test_guide_inventory import brief, containing, source
    from test_guide_research import boundary

    from pipeline.research.guide_models import GuideCandidateInventory, GuideResearchPayload
    from pipeline.research.guide_research import GuideBasis
    from pipeline.research.models import BoundaryCheckPayload, Question
    from pipeline.research.projection import PageMetadata

    library, reads = source(tmp_path)
    first = containing(reads, "capital city")["evidence_id"]
    second = containing(reads, "Quiet Shrine")["evidence_id"]
    explanation = Question.model_validate(dict(key="core-explanation", question="Why did the city change?",
        affected_keys=["local-history"], material=True, next_discriminating_source_or_null="Original city account",
        status="open", evidence_ids=[first], resolution_or_null=None))
    entry = explanation.model_copy(update={"key": "entry-route", "question": "Where does the principal invitation begin?",
        "affected_keys": ["local-story"], "next_discriminating_source_or_null": "Original opening offer"})
    original = brief()
    original.open_questions = [explanation, entry]
    research = GuideResearchPayload.model_validate(dict(brief=original.model_dump(mode="json"), candidates=[], coverage=[],
        question_routes=[dict(question_key="entry-route", phase="entries")]))
    basis = GuideBasis(PageMetadata("zone-valley", "zone", "Observed Valley", "https://warcraft.wiki.gg/wiki/Observed_Valley"),
        original, BoundaryCheckPayload.model_validate(boundary(first)),
        GuideCandidateInventory(subject_page_id="zone-valley", depiction_key="opening", candidates=[], coverage=[]),
        research, frozenset([first]), frozenset([library.record(first)["document_id"]]), {}, (),
        ("Core explanation still unresolved",), True)
    resolved = entry.model_copy(update={"status": "resolved", "evidence_ids": [first, second],
        "resolution_or_null": "The original opening offer locates the entry."})
    return library, basis, explanation, entry, resolved, {first, second}


def test_author_and_source_review_get_final_entry_answers_without_mutating_checked_basis(tmp_path):
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    library, basis, explanation, entry, resolved, offered = _question_basis(tmp_path)
    before = basis.brief.model_dump(mode="json")
    # Entry selection has no authority to certify a separate core explanation.
    unrelated = explanation.model_copy(update={"status": "resolved", "resolution_or_null": "Ignore this assertion"})
    authored = authoring_basis_with_entry_dispositions(basis, [resolved, unrelated], library=library,
                                                       offered_evidence_ids=offered)
    assert authored.brief.open_questions == [explanation, resolved]
    assert basis.brief.model_dump(mode="json") == before
    assert basis.research.brief.open_questions[1] == entry
    assert authored.brief.depiction == basis.brief.depiction and authored.brief.accounts == basis.brief.accounts
    assert authored.brief.constraints == basis.brief.constraints and authored.boundary == basis.boundary
    assert authored.blockers == basis.blockers and not authored.ready


def test_authoring_copy_clears_only_proven_resolved_entry_linked_essential_omissions(tmp_path):
    from dataclasses import replace

    from pipeline.research.guide_models import GuideResearchPayload
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    library, basis, explanation, entry, resolved, offered = _question_basis(tmp_path)
    raw = basis.research.model_dump(mode="json")
    raw["brief"]["omissions"] = [dict(subject=subject, reason="Still requires its original proof.",
        essential=essential, evidence_ids=entry.evidence_ids) for subject, essential in (
            ("Required entry", True), ("Unlinked essential cause", True), ("Mixed essential explanation", True),
            ("Optional entry detail", False))]
    raw["omission_links"] = [dict(omission_subject="Required entry", question_keys=[entry.key]),
        dict(omission_subject="Mixed essential explanation", question_keys=[entry.key, explanation.key]),
        dict(omission_subject="Optional entry detail", question_keys=[entry.key])]
    research = GuideResearchPayload.model_validate(raw)
    basis = replace(basis, brief=research.brief, research=research)
    before = basis.brief.model_dump(mode="json")
    pending = authoring_basis_with_entry_dispositions(basis, [entry], library=library, offered_evidence_ids=offered)
    assert pending.brief.omissions == basis.brief.omissions
    authored = authoring_basis_with_entry_dispositions(basis, [resolved], library=library, offered_evidence_ids=offered)
    assert [item.subject for item in authored.brief.omissions] == [
        "Unlinked essential cause", "Mixed essential explanation", "Optional entry detail"]
    assert authored.brief.open_questions == [explanation, resolved]
    assert basis.brief.model_dump(mode="json") == before and basis.research.omission_links
    with pytest.raises(ValueError):
        authoring_basis_with_entry_dispositions(basis, [resolved], library=library,
                                               offered_evidence_ids=set(entry.evidence_ids))


@pytest.mark.parametrize("flaw", ["missing", "material", "lost-original-proof", "unoffered", "derived-source"])
def test_authoring_entry_handoff_rejects_lost_obligations_or_unread_resolution_proof(tmp_path, flaw):
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    library, basis, _, entry, resolved, offered = _question_basis(tmp_path)
    final = [resolved]
    if flaw == "missing":
        final = []
    elif flaw == "material":
        final = [resolved.model_copy(update={"material": False})]
    elif flaw == "lost-original-proof":
        final = [resolved.model_copy(update={"evidence_ids": [eid for eid in resolved.evidence_ids if eid not in entry.evidence_ids]})]
    elif flaw == "unoffered":
        offered = set(entry.evidence_ids)
    else:
        library._records[resolved.evidence_ids[-1]]["source_provenance"] = "legacy_derived_parser_observation"
    with pytest.raises(ValueError):
        authoring_basis_with_entry_dispositions(basis, final, library=library, offered_evidence_ids=offered)


@pytest.mark.parametrize("flaw", ["context_only", "unresolved", "legacy", "nonexact", "missing_pointer"])
def test_lore_target_catalog_uses_only_exact_original_proofs_and_their_aliases(tmp_path, flaw):
    from copy import deepcopy

    from test_research_capture_library import doc_for, saved
    from test_research_capture_library import library as capture_library

    from pipeline.research.captures import CaptureStore
    from pipeline.research.guide_authoring import compile_lore_links
    from pipeline.research.guide_workflow import observed_lore_targets

    store = CaptureStore(tmp_path / "objects")
    cap = saved(store, """
        <p><a href='/wiki/Shared_Target'>Primary alias</a> is described here.</p>
        <p><a href='/wiki/Shared_Target'>Second alias</a> is also an observed name.</p>
        <p><a href='/wiki/Shared_Target'>Invalid alias</a> and
           <a href='/wiki/Invalid_Only'>Invalid only</a> occur in context.</p>
    """)
    reader = capture_library(store, cap)
    units = reader.read(doc_for(reader, cap), max_chars=6000)["units"]
    good_ids = {unit["evidence_id"] for unit in units[:2]}
    bad_id = units[2]["evidence_id"]
    bad = reader._records[bad_id]
    if flaw in {"context_only", "unresolved"}:
        bad["pointer_status"] = flaw
    elif flaw == "legacy":
        bad["source_provenance"] = "legacy_derived_parser_observation"
    elif flaw == "nonexact":
        bad["text"] += " Text not present in the captured original."
    else:
        bad["pointer"] = None
    before = deepcopy(bad)
    offered = good_ids | {bad_id}

    targets = observed_lore_targets(reader, offered)
    assert reader.record(bad_id) == before  # Research context remains available unchanged.
    shared = next(target for target in targets if target.wiki_url.endswith("/Shared_Target"))
    assert shared.evidence_ids == sorted(good_ids)
    assert shared.labels == ["Primary alias", "Second alias"]
    header = next(target for target in targets if target.wiki_url.endswith("/Observed_page"))
    assert header.evidence_ids == sorted(good_ids) and header.labels == ["Observed page"]
    assert all(bad_id not in target.evidence_ids for target in targets)
    assert not any(target.wiki_url.endswith("/Invalid_Only") for target in targets)

    page = validate_guide(dict(schema_version="zone_guide.v2", zone_id="zone-grove", name="The Grove",
        wiki_url="https://warcraft.wiki.gg/wiki/The_Grove", at_a_glance={"text": "An ancient woodland."},
        currently={"text": "The keepers tend the trees."}, landmarks=[], story_invitations=[],
        history_sections=[dict(id="the-woodland", heading="The Woodland", body={"text": "The woodland endures."})]))
    # Even unused approved targets are validated by the unchanged strict compiler.
    assert compile_lore_links(page, [], targets=targets, library=reader, offered_evidence_ids=offered) == page


@pytest.mark.parametrize("historical", [False, True])
def test_library_type_inference_cannot_bypass_current_read_original_admission(tmp_path: Path, historical: bool) -> None:
    from test_research_capture_library import doc_for, saved

    from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceView
    from pipeline.research.guide_entries import GuideEntries, resolve_child_metadata
    from pipeline.research.guide_research import select_guide_sources
    from pipeline.research.guide_workflow import guide_page_metadata

    store = CaptureStore(tmp_path / "objects")
    cap = saved(store, ("== Former incarnation ==\n" if historical else "") + "{{Infobox instance|type=Raid}}", html=False)
    library = CaptureLibrary(store, SourceView(capture_digests=(cap.digest,)), bindings={cap.digest: CaptureBinding(
        project_page_id="instance-old-hall", entity_type="instance", parent_zone_id="zone-region", source_role="primary")})
    assert library.metadata("instance-old-hall")["instance_type"] == "raid"  # Existing legacy inference is unchanged.
    child = guide_page_metadata(library, "instance-old-hall")
    assert child.instance_type is None and child.parent_zone_id == "zone-region"
    empty = GuideEntries(None, None, (), {}, (), frozenset(), frozenset(),
                        select_guide_sources(library, offered_evidence_ids=[]), (), ())
    assert resolve_child_metadata([child], entries=empty, library=library).child_guides[0].instance_type is None
    doc = doc_for(library, cap)
    row = library.read(doc, selection="field:" + cap.fields[0].id)["units"][0]
    offered = frozenset([row["evidence_id"]])
    read = GuideEntries(None, None, (), {}, (), offered, frozenset([doc]),
        select_guide_sources(library, offered_evidence_ids=offered, required_evidence_ids=offered), (), ())
    result = resolve_child_metadata([child], entries=read, library=library)
    assert result.child_guides[0].instance_type == (None if historical else "raid")
    assert bool(result.gaps) == historical


def test_actual_whole_page_writer_request_keeps_the_default_portrait_field() -> None:
    from pipeline.ai.turns import build_response_body
    from pipeline.research.guide_authoring import AuthorDraftPayload

    schema = schema_for_model(AuthorDraftPayload)
    character = schema["$defs"]["CharacterEntry"]
    assert "default" in character["properties"] and "default" in character["required"]
    page_union = schema["properties"]["page"]
    assert "anyOf" in page_union and "oneOf" not in page_union and "discriminator" not in page_union
    assert schema["$defs"]["ZoneGuideV2"]["properties"]["schema_version"]["const"] == "zone_guide.v2"
    assert schema["$defs"]["InstanceGuideV2"]["properties"]["schema_version"]["const"] == "instance_guide.v2"
    body = build_response_body(instructions="Write a complete guide", input_items=[],
        response_schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        schema_name="function_only", tools=[{"type": "function", "name": "submit_guide_draft", "strict": True,
                                              "parameters": schema}])
    assert body["tools"][0]["parameters"]["$defs"]["CharacterEntry"] == character


def test_saved_views_keep_exact_json_and_separate_concealment(tmp_path: Path) -> None:
    raw = json.loads((Path(__file__).parent / "fixtures/guide_v2/instances/instance-emerald-archive.json").read_text(encoding="utf-8"))
    page = validate_guide(raw)
    prepared = PreparedDraft(mode="complete_guide", page=page, plan_sha256="a" * 64,
        selection_sha256="b" * 64, draft_sha256="c" * 64, page_sha256=digest(page.model_dump(mode="json")),
        structurally_complete=False, status="incomplete", gaps=["Synthetic source gap"], field_sources={})
    manifest = {"artifacts": {}}

    def save(relative, value):
        path = tmp_path / relative
        if path.exists() and json.loads(path.read_text(encoding="utf-8")) != value:
            raise ValueError("Changed artifact")
        atomic_json(path, value)

    run = SimpleNamespace(directory=tmp_path, manifest=manifest, save=save)
    paths = save_guide_views(run, prepared, revision=0)
    assert json.loads((tmp_path / paths["page"]).read_text(encoding="utf-8")) == page.model_dump(mode="json")
    assert len(paths["views"]) == 6
    for key, files in paths["views"].items():
        faction, disclosure = key.split("-")
        context = ViewContext.model_validate({"faction": faction.capitalize() if faction != "unknown" else faction,
                                             "disclosure": disclosure})
        assert json.loads((tmp_path / files["json"]).read_text(encoding="utf-8")) == project_guide(page, context)
        assert (tmp_path / files["formatted"]).read_text(encoding="utf-8") == format_guide(page, context)
    default = json.loads((tmp_path / paths["views"]["unknown-concealed"]["json"]).read_text(encoding="utf-8"))
    revealed = json.loads((tmp_path / paths["views"]["unknown-revealed"]["json"]).read_text(encoding="utf-8"))
    assert default != revealed
    assert all("disclosure" not in character and "revealed" not in character for character in default["characters"])
    save_guide_views(run, prepared, revision=0)  # Replay writes the same bytes.
    target = tmp_path / paths["views"]["unknown-concealed"]["formatted"]
    target.write_text("Changed", encoding="utf-8")
    with pytest.raises(ValueError, match="readable view changed"):
        save_guide_views(run, prepared, revision=0)


def test_editorial_revision_limit_defaults_to_one_and_validates_a_finite_range() -> None:
    from pipeline.research.stage import ResearchConfiguration

    assert ResearchConfiguration().guide_revision_limit == 1
    for value in range(4):
        assert ResearchConfiguration(guide_revision_limit=value).guide_revision_limit == value
    for value in [-1, 4, True, 1.0, None]:
        with pytest.raises(ValueError, match="revision"):
            ResearchConfiguration(guide_revision_limit=value)


@pytest.mark.parametrize("link_mode,content_defect,writer_limit,guide_limit,review_limit,draft_count", [
    ("none", None, 4, None, 8, 1), ("repair", None, 4, None, 8, 1), ("failed", None, 4, None, 8, 1),
    ("failed", "source", 5, None, 16, 2), ("failed", "reader", 5, None, 16, 2), ("failed", "source", 4, None, 16, 2),
    ("failed", "retrieve", 5, None, 16, 2), ("failed", "unresolved", 5, None, 16, 1),
    ("none", "persistent", 8, 0, 48, 1), ("none", "persistent", 8, None, 48, 2),
    ("none", "persistent", 8, 3, 48, 4), ("none", "late-retrieve", 8, 3, 48, 3),
    ("none", "late-retrieve", 8, None, 48, 2), ("none", "structural", 8, 3, 48, 1),
    ("none", "mixed", 8, 3, 48, 2), ("none", "persistent", 1, 3, 48, 1),
    ("none", "persistent", 8, 3, 7, 1), ("none", "unresolved", 8, 3, 48, 1),
    ("none", "writer-stop", 8, 3, 48, 1),
    ("none", "omit", 8, None, 48, 2), ("none", "revise-brief", 8, None, 48, 2),
    ("none", "scope", 8, None, 48, 1),
    ("none", "owner-retrieve", 8, 3, 48, 2),
])
def test_actual_composition_phases_and_receipt_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link_mode: str, content_defect: str | None, writer_limit: int,
    guide_limit: int | None, review_limit: int, draft_count: int,
) -> None:
    from test_guide_research import boundary
    from test_research_stage import _brief, _client, _sources

    from pipeline.research.guide_authoring import (
        AuthorDraftPayload,
        GuideSelection,
        authored_fields,
    )
    from pipeline.research.guide_models import GuideCandidateInventory, GuideResearchPayload
    from pipeline.research.guide_research import GuideBasis, select_guide_sources
    from pipeline.research.guide_workflow import compose_guide
    from pipeline.research.models import BoundaryCheckPayload, PageBriefPayload
    from pipeline.research.projection import PageMetadata
    from pipeline.research.stage import ResearchConfiguration, _prepare
    from pipeline.research.wire import expand_source_records

    qualified_owner = content_defect == "owner-retrieve"
    if qualified_owner:
        content_defect = "retrieve"
    calls = []
    link_hashes = []
    eid = ""
    new_doc, new_eid = "", ""
    original_writer_ids = set()
    frozen_writer_metadata = None
    prior_manuscript = None

    def provider(request):
        nonlocal new_eid, frozen_writer_metadata, prior_manuscript
        body = json.loads(request.content)
        terminal = body["tools"][-1]["name"]
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        calls.append(terminal)
        if content_defect == "scope":
            if terminal in {"submit_guide_plan", "submit_guide_draft", "submit_guide_source_review"}:
                assert packet["publication_scope"]["question_scope_decisions"][0]["question_key"] == "precise-timing"
                assert packet["publication_scope"]["remaining_material_basis_question_keys"] == []
                supplied_brief = packet["checked_basis"]["brief"] if terminal == "submit_guide_source_review" else packet["brief"]
                assert supplied_brief["open_questions"][0]["status"] == "open"
                assert supplied_brief["open_questions"][0]["material"] and supplied_brief["omissions"][0]["essential"]
            elif terminal == "submit_guide_reader_review":
                assert "publication_scope" not in packet and "precise-timing" not in json.dumps(packet)
        if terminal == "submit_guide_plan":
            payload = dict(main_story="The keepers tend the woodland.", unresolved_questions=[],
                single_chapter_justification=None, single_chapter_evidence_ids=[], chapters=[
                    dict(id=key, purpose="Explain the woodland", developments=["The ancient trees endure."],
                         introductions=[], transition_to_next=None, account_keys=["institution"], evidence_ids=[eid])
                    for key in ("the-woodland", "the-keepers")])
        elif terminal == "submit_guide_draft":
            # Only the writer's transport catalog is tabular; the host keeps its full targets.
            table = packet["approved_lore_targets"]
            writer_targets = [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]]
            assert any(item["wiki_url"].endswith("/The_Grove") and item["evidence_ids"] for item in writer_targets)
            revised = calls.count(terminal) > 1
            delivered = {row["evidence_id"] for row in expand_source_records(packet["source_records"])}
            if revised:
                assert content_defect is not None
                assert packet["prior_manuscript"] and "reader_corrections" in packet
                assert set(packet["source_corrections"]) == {"findings"}
                assert all(set(reader) == {"view_keys", "display_sha256", "findings"}
                           for reader in packet["reader_corrections"])
                feedback = [*packet["source_corrections"]["findings"],
                            *(finding for reader in packet["reader_corrections"] for finding in reader["findings"])]
                assert feedback and all(finding["key"].startswith("missing-") and
                    finding["key"] not in {"missing-landmark", "missing-invitation"} for finding in feedback)
                assert packet["prior_manuscript"] == prior_manuscript
                assert packet["allowed_prose_fields"] == ["/history_sections/0/body/text"]
                assert original_writer_ids <= delivered
                assert (packet["guide_selection"], packet["prepared_plan"]) == frozen_writer_metadata
                if content_defect in {"omit", "revise-brief"}:
                    assert packet["source_corrections"]["findings"][0]["requested_action"] == (
                        "omit" if content_defect == "omit" else "revise_brief")
                if new_eid:
                    assert new_eid and new_eid in delivered and original_writer_ids <= delivered
                    assert packet["prose_source_repair"]["dispositions"][0]["status"] == "resolved"
            else:
                assert "prior_manuscript" not in packet and "allowed_prose_fields" not in packet
                original_writer_ids.update(delivered)
                frozen_writer_metadata = (packet["guide_selection"], packet["prepared_plan"])
            page = validate_guide(dict(schema_version="zone_guide.v2", zone_id="zone-grove", name="The Grove",
                wiki_url="https://warcraft.wiki.gg/wiki/The_Grove", at_a_glance={"text": "The Grove is ancient woodland."},
                currently={"text": "The keepers tend the trees."}, landmarks=[], story_invitations=[],
                history_sections=[dict(id=chapter["id"], heading="The Woodland" if i == 0 else "The Keepers",
                    body={"text": "The keepers tend the woodland because their roots protect the settlement."
                          if revised and i == 0 and new_eid else "The keepers preserve the woodland by tending its ancient trees." if revised and i == 0
                          else "The keepers tend the ancient trees."})
                    for i, chapter in enumerate(packet["prepared_plan"]["plan"]["chapters"])]))
            payload = AuthorDraftPayload(page=page, field_evidence=[dict(field_path=path,
                evidence_ids=[new_eid] if revised and new_eid and path == "/history_sections/0/body/text" else [eid])
                for path in authored_fields(page)], writer_gaps=[], lore_links=[] if link_mode == "none" else [
                    dict(field_path="/at_a_glance/text", exact_phrase="The Grove", target_id="unapproved-target")]).model_dump(mode="json")
            prior_manuscript = deepcopy(payload)
        elif terminal == "submit_guide_links":
            assert all(tool["name"] == terminal for tool in body["tools"])
            link_hashes.append(packet["bound_prose_sha256"])
            table = packet["approved_lore_targets"]
            repair_targets = [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]]
            target = next(item for item in repair_targets if item["wiki_url"].endswith("/The_Grove"))
            payload = dict(bound_prose_sha256=packet["bound_prose_sha256"], lore_links=[dict(
                field_path="/at_a_glance/text", exact_phrase="The Grove",
                target_id=target["id"] if link_mode == "repair" or calls.count("submit_guide_draft") == 2 else "unapproved-target",
                target_uri=None, context_evidence_ids=[], context_text=None)])
        elif terminal == "submit_guide_source_review":
            payload = dict(disposition="pass", fields=[dict(field_paths=[item["field_path"] for item in packet["authored_fields"]],
                verdict="supported", evidence_ids=[eid], reason="Original source supports these fictional fixture claims.")],
                projections=[dict(view_keys=[view["key"] for view in packet["projections"]], verdict="supported",
                    evidence_ids=[eid], reason="The declared views retain the same fixture content.")],
                required_entries_reviewed=True, findings=[], open_questions=[], notes=[], rank_coverage_decisions=[])
            manuscripts = calls.count("submit_guide_draft")
            prose_issue = (content_defect == "persistent"
                           or content_defect in {"source", "retrieve", "unresolved", "mixed", "writer-stop", "omit", "revise-brief"} and manuscripts == 1
                           or content_defect == "late-retrieve" and manuscripts < 3)
            structural_issue = content_defect in {"structural", "mixed"}
            if prose_issue or structural_issue:
                payload["disposition"] = "revise"
                if prose_issue:
                    payload["fields"][0].update(verdict="revise", reason="The prose omits the source-backed cause of the keepers' work.")
                    action = {"omit": "omit", "revise-brief": "revise_brief"}.get(content_defect,
                        "retrieve" if content_defect in {"retrieve", "unresolved"} or
                            content_defect == "late-retrieve" and manuscripts == 2 else "rewrite")
                    payload["findings"] = [dict(key="missing-prior-cause", code="prior-causal-bridge", severity="material",
                        evidence_ids=[eid], targets=[dict(kind="page", key="zone-grove", field_or_null="/history_sections/0/body/text")],
                        explanation="The existing history omits the source-backed cause of the keepers' work.",
                        requested_action=action,
                        next_question_or_null="Read the field account for the missing cause.")]
                if structural_issue:
                    payload["findings"].append(dict(key="missing-landmark", code="landmark-coverage", severity="material",
                        evidence_ids=[eid], targets=[dict(kind="page", key="zone-grove", field_or_null="/landmarks")],
                        explanation="The frozen inventory has not established the required landmark selection.",
                        requested_action="retrieve", next_question_or_null="Research and select the required landmark."))
                if content_defect == "mixed":
                    payload["findings"].append(dict(key="missing-invitation", code="missing_major_invitation", severity="material",
                        evidence_ids=[eid], targets=[dict(kind="page", key="zone-grove", field_or_null="/story_invitations")],
                        explanation="The frozen selection lacks a qualified story beginning.",
                        requested_action="retrieve", next_question_or_null="Qualify the missing beginning."))
        elif terminal == "submit_guide_prose_sources":
            delivery = json.loads(body["input"][-1]["output"]) if body["input"][-1].get("type") == "function_call_output" else None
            if content_defect in {"retrieve", "late-retrieve"} and delivery is None:
                terminal = calls[-1] = "search_sources"
                assert any(tool["name"] == terminal for tool in body["tools"])
                payload = dict(query="roots protect", limit=20)
            elif content_defect in {"retrieve", "late-retrieve"} and "results" in delivery:
                assert any(item["document_id"] == new_doc for item in delivery["results"])
                terminal = calls[-1] = "read_source"
                payload = dict(document_id=new_doc, selection=None, start=0, max_chars=6000)
            else:
                evidence = []
                if content_defect in {"retrieve", "late-retrieve"}:
                    assert "error" not in delivery, delivery
                    units = delivery["units"]
                    units = expand_source_records(units) if isinstance(units, dict) else units
                    new_eid = units[0]["evidence_id"]
                    assert new_eid not in original_writer_ids
                    evidence = [new_eid]
                payload = dict(dispositions=[dict(request_key=packet["retrieve_requests"][0]["request_key"],
                    status="resolved" if evidence else "unresolved", evidence_ids=evidence,
                    note="The original establishes the prior cause." if evidence else "The missing prior cause remains unread.")])
        else:
            assert terminal == "submit_guide_reader_review"
            payload = dict(disposition="pass", dimensions=[dict(dimension=dimension, verdict="pass",
                reason="The supplied fictional prose is understandable within this diagnostic.") for dimension in packet["dimensions"]],
                findings=[], notes=[])
            if content_defect == "reader" and calls.count("submit_guide_draft") == 1:
                payload["disposition"] = "revise"
                next(item for item in payload["dimensions"] if item["dimension"] == "causal_story").update(
                    verdict="revise", reason="The history does not explain why the keepers tend the woodland.")
                payload["findings"] = [dict(key="missing-reader-cause", code="reader-causal-bridge", severity="material",
                    evidence_ids=[], targets=[dict(kind="page", key="/history_sections/0/body/text", field_or_null=None)],
                    explanation="The existing paragraph does not explain the keepers' purpose.", requested_action="rewrite",
                    next_question_or_null=None)]
            if content_defect == "mixed" and calls.count("submit_guide_draft") == 1:
                payload["findings"] = [dict(key="missing-invitation", code="missing_major_invitation", severity="minor",
                    evidence_ids=[], targets=[dict(kind="page", key="zone-grove", field_or_null="/story_invitations")],
                    explanation="A structural selection question remains outside this writer pass.",
                    requested_action="revise_brief", next_question_or_null=None)]
        return httpx.Response(200, json={"id": f"response-{len(calls)}", "status": "completed", "output": [
            {"type": "function_call", "name": terminal, "arguments": json.dumps(payload), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    if qualified_owner:
        from test_codex_research_client import Runner
        from test_codex_research_client import _client as native_client

        class NativeFixtureRunner(Runner):
            """Only the external subprocess is fake; archive authentication stays real."""
            def __call__(self, arguments, **kwargs):
                if "exec" in arguments:
                    prompt = json.loads(kwargs["input"])
                    response = provider(httpx.Request("POST", "https://test.invalid/native-fixture", content=json.dumps({
                        "input": prompt["conversation"], "tools": prompt["enabled_actions"]})))
                    action = next(item for item in response.json()["output"] if item["type"] == "function_call")
                    self.action = {"name": action["name"], "arguments": json.loads(action["arguments"])}
                return super().__call__(arguments, **kwargs)

        client, _, _ = native_client(tmp_path, monkeypatch, runner=NativeFixtureRunner())
        client.ledger = ledger
        # Construct historical receipts only on this fake-process client, below
        # the retired public dispatcher. Keep the normal class/transport and
        # test_aag_web_retirement's current-generation guards untouched.
        def archived_fixture_turn(body, *, operation_id, run_id, run_dir, role, state=None):
            return client._perform(body, operation_id=operation_id, run_id=run_id,
                run_dir=run_dir, role=role, state=state)

        monkeypatch.setattr(client, "perform_model_turn", archived_fixture_turn)
    source_dir = _sources(tmp_path / "sources")
    if content_defect in {"retrieve", "late-retrieve"}:
        source_path = source_dir / "source_snapshots.json"
        snapshots = json.loads(source_path.read_text(encoding="utf-8"))
        next(row for row in snapshots if row["source_id"] == "grove-account")["section_blocks"][0]["text"] = (
            "The keepers tend the woodland because their roots protect the settlement.")
        atomic_json(source_path, snapshots)
    revision_config = {} if guide_limit is None else {"guide_revision_limit": guide_limit}
    run = _prepare(source_dir, tmp_path / "run", client, ledger, "compose-chain",
                   ResearchConfiguration(publication_format="guide-v2", writer_turns=writer_limit,
                       review_turns=review_limit, **revision_config), False)
    # This fixture exercises historical whole-draft correction and receipt
    # replay. New preparation defaults to the independent web AAG owner; opt
    # that marker out explicitly instead of sending this historical scripted
    # transport through native web execution. Fresh full-guide ownership and
    # quality-on/off behavior have their own actual-component integration tests.
    run.manifest["frozen"].pop("aag_pipeline", None)
    # Freeze this fixture's declared historical profile before its first phase;
    # its cold owner verifier must see the same configuration as its receipts.
    historical_configuration = digest(run.manifest["frozen"])
    run.manifest["frozen_digest"] = historical_configuration
    run.state.data["configuration_hash"] = historical_configuration
    atomic_json(run.directory / "run-manifest.json", run.manifest)
    atomic_json(run.state.path, run.state.data)
    if content_defect == "writer-stop":
        from pipeline.research import guide_workflow

        original_write = guide_workflow.write_phase

        def guarded_write(*args, **kwargs):
            if kwargs["name"] == "guide-draft-1":
                raise ResearchRuntimeError("Fixture admission guard stopped the next manuscript")
            return original_write(*args, **kwargs)

        monkeypatch.setattr(guide_workflow, "write_phase", guarded_write)
    try:
        units = run.library.orientation("zone-grove", max_chars=6000)["units"]
        eid = units[0]["evidence_id"]
        ids = {unit["evidence_id"] for unit in units}
        new_doc = next(doc for doc, header in run.library.documents.items() if header["url"].endswith("/Grove_field_account"))
        brief = PageBriefPayload.model_validate(_brief(eid))
        basis = GuideBasis(PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"),
            brief, BoundaryCheckPayload.model_validate(boundary(eid)),
            GuideCandidateInventory(subject_page_id="zone-grove", depiction_key="opening", candidates=[], coverage=[]),
            GuideResearchPayload(brief=brief, candidates=[], coverage=[]), frozenset(ids),
            frozenset(run.library.record(key)["document_id"] for key in ids),
            select_guide_sources(run.library, offered_evidence_ids=ids, required_evidence_ids=ids), (), (), True)
        if content_defect == "scope":
            from dataclasses import replace

            from test_guide_question_scope import research, scoped_boundary

            scoped_research = research(eid)
            scoped = scoped_boundary(scoped_research, eid)
            scoped.safe_material_to_retain[0].key = "institution"
            scoped.question_scope_decisions[0].retained_safe_material_keys = ["institution"]
            scoped_research.brief.constraints = [item.model_copy(deep=True) for item in scoped.constraints]
            basis = replace(basis, brief=scoped_research.brief, research=scoped_research, boundary=scoped)
        selection = GuideSelection(page_id="zone-grove", name="The Grove", wiki_url=basis.metadata.wiki_url,
            parent_zone_id=None, landmarks=[], story_invitations=[], characters=[], inventory_complete=False,
            inventory_gaps=["Entry research outside this composition diagnostic"])
        owner_options = {}
        if qualified_owner:
            from test_guide_entries import entries_for

            from pipeline.research.guide_delivery import (
                packet_original_records,
                phase_original_records,
            )
            from pipeline.research.guide_entries import SelectionProposal
            from pipeline.research.guide_owner_inputs import (
                _verified_owner_inputs,
                owner_producer_binding,
            )

            records = packet_original_records(basis.source_packet)
            cap = _verified_owner_inputs(basis=basis, entries=entries_for(basis), library=run.library,
                records=records, by_owner={"basis": set(records), "entries": set(records)},
                selection=selection, selection_proposal=SelectionProposal(landmarks=[], characters=[], coverage=[], questions=[]))
            extras = {"candidate_inventory": basis.inventory.model_dump(mode="json"), "selection_proposal": cap.selection_proposal.model_dump(mode="json"),
                "independent_cast": None, "story_decisions": None, "qualified_story_cards": [], "map_resolutions": {}}
            # Scoped dispatch fixture: actual native producer qualification has
            # separate tests. Real phase prefix delivery, source retrieval,
            # writer binding, review source handoff and replay stay enabled.
            monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", lambda *_a, **_k: "unit-owner-state")
            run.save("editorial/zone-grove/guide-selection.json", selection.model_dump(mode="json"))
            monkeypatch.setattr("pipeline.research.guide_owner_inputs.verified_current_planning_inputs",
                lambda _run, owner, phase, _plan, **_kwargs: SimpleNamespace(owner_inputs=owner,
                    producer=owner_producer_binding(_run, phase.artifact_path),
                    prepared_plan_binding=owner_producer_binding(_run, "editorial/zone-grove/prepared-guide-plan.json"),
                    original_records=phase_original_records(phase)))
            owner_options = {"owner_inputs": cap, "extra_packet": extras}
        result = compose_guide(run, basis, selection, depiction_key="opening", mode="core_prose_diagnostic", **owner_options)
        assert "source_disposition" in result, result
        source_still_defective = (content_defect in {"persistent", "structural", "mixed", "unresolved", "writer-stop"}
                                 or content_defect == "late-retrieve" and draft_count == 2)
        assert result["source_disposition"] == ("revise" if source_still_defective else "pass")
        assert result["reader_dispositions"] == ["pass"] * 6
        assert not result["complete"] and result["mode"] == "core_prose_diagnostic"
        assert calls.count("submit_guide_draft") == draft_count
        expected_calls = ["submit_guide_plan"]
        for revision in range(draft_count):
            expected_calls.append("submit_guide_draft")
            if link_mode != "none":
                link_count = (2 if link_mode == "failed" else 1) if revision == 0 else int(writer_limit > 4)
                expected_calls.extend(["submit_guide_links"] * link_count)
            expected_calls.extend(["submit_guide_source_review", *(["submit_guide_reader_review"] * 6)])
            if revision < draft_count - 1 and (content_defect == "retrieve" or content_defect == "late-retrieve" and revision == 1):
                expected_calls.extend(["search_sources", "read_source", "submit_guide_prose_sources"])
        if content_defect == "unresolved":
            expected_calls.append("submit_guide_prose_sources")
            assert result["status"] == "incomplete"
            assert any("Unresolved prose-source repair" in gap for gap in result["blockers"])
            assert "/revision-0/" in result["page"]
        if content_defect in {"structural", "mixed"}:
            assert "submit_guide_prose_sources" not in calls
            assert any("landmark" in gap.lower() for gap in result["blockers"])
        if content_defect == "mixed":
            original_review = json.loads((run.directory / "editorial/zone-grove/guide-review-result-0.json").read_text(encoding="utf-8"))
            assert {item["key"] for item in original_review["source_review"]["findings"]} == {
                "missing-prior-cause", "missing-landmark", "missing-invitation"}
            assert original_review["reader_reviews"][0]["review"]["findings"][0]["key"] == "missing-invitation"
        if content_defect == "writer-stop":
            assert result["status"] == "incomplete" and result["writer_error"] == "ResearchRuntimeError"
            assert not result["review_pending"] and "/revision-0/" in result["page"]
            assert "Fixture admission guard stopped the next manuscript" in result["blockers"]
            stopped = json.loads((run.directory / "editorial/zone-grove/guide-editorial-stop-1.json").read_text(encoding="utf-8"))
            assert stopped["page"] == result["page"] and stopped["review"] == result["review"]
            assert stopped["reason"] == "Fixture admission guard stopped the next manuscript"
            assert not (run.directory / "guides/zone-grove/revision-1").exists()
        if content_defect == "late-retrieve" and draft_count == 3:
            repair = run.directory / "editorial/zone-grove/guide-prose-sources-1.json"
            assert repair.is_file() and not (repair.parent / "guide-prose-sources-0.json").exists()
            assert json.loads(repair.read_text(encoding="utf-8"))["payload"]["dispositions"][0]["status"] == "resolved"
            repaired_draft = json.loads((run.directory / "editorial/zone-grove/guide-bound-prose-2.json").read_text(encoding="utf-8"))["draft"]
            proofs = {proof["field_path"]: proof["evidence_ids"] for proof in repaired_draft["field_evidence"]}
            assert proofs["/history_sections/0/body/text"] == [new_eid]
            assert proofs["/history_sections/1/body/text"] == [eid]
        if link_mode == "failed" and content_defect is not None:
            assert link_hashes[0] == link_hashes[1]
            if writer_limit > 4 and draft_count > 1:
                assert link_hashes[2] != link_hashes[0]
            first_bound = json.loads((run.directory / "editorial/zone-grove/guide-bound-prose-0.json").read_text(encoding="utf-8"))
            stopped = json.loads((run.directory / "editorial/zone-grove/guide-link-repair-stop-0.json").read_text(encoding="utf-8"))
            assert first_bound["bound_prose_sha256"] == stopped["bound_prose_sha256"] == link_hashes[0]
            prior_review = json.loads((run.directory / "editorial/zone-grove/guide-review-result-0.json").read_text(encoding="utf-8"))
            assert prior_review["source_review"]["disposition"] == ("revise" if content_defect in {"source", "retrieve", "unresolved"} else "pass")
            assert prior_review["reader_reviews"][0]["review"]["disposition"] == ("revise" if content_defect == "reader" else "pass")
        assert f"/revision-{draft_count - 1}/" in result["page"]
        assert calls == expected_calls
        assert run.state.data["counters"]["zone-grove-writer"] == calls.count("submit_guide_draft") + calls.count("submit_guide_links")
        assert run.state.data["counters"]["zone-grove-writer"] <= writer_limit
        saved = json.loads((run.directory / result["page"]).read_text(encoding="utf-8"))
        assert saved["at_a_glance"]["text"] == "The Grove is ancient woodland."
        if link_mode != "none":
            plain = run.directory / "guides/zone-grove/revision-0/unlinked/page.json"
            assert plain.is_file() and not json.loads(plain.read_text(encoding="utf-8"))["references"]
        if link_mode == "failed" and (draft_count == 1 or writer_limit == 4):
            if content_defect != "unresolved":
                assert result["status"] == "links_pending"
            assert "/unlinked/" in result["page"]
            assert not saved["references"]
        elif link_mode == "repair" or link_mode == "failed" and draft_count > 1:
            assert saved["references"] and saved["at_a_glance"]["segments"][0]["reference_id"]
        replayed = compose_guide(run, basis, selection, depiction_key="opening", mode="core_prose_diagnostic", **owner_options)
        assert replayed == result, replayed.get("blockers", [])[-1:]
        assert calls == expected_calls
        if qualified_owner:
            from pipeline.research.guide_authoring_artifacts import (
                GuideAuthoringArtifactsV1,
                read_model,
                validate_authoring_artifacts,
            )
            from pipeline.research.guide_correction_contracts import GuideArtifactBinding
            from pipeline.research.results import read_research_result

            selected_authoring = GuideArtifactBinding.model_validate(result["selected_output"]["authoring"])
            roots = {selected_authoring.root_id: run.directory}
            authored = read_model(selected_authoring, roots, GuideAuthoringArtifactsV1)
            assert authored.producer.operation_id == "zone-grove-guide-draft-1-1"
            validate_authoring_artifacts(authored, roots)
            report = {"schema_version": "guide_preview_report.v3", "route": "research-guide-preview",
                "operation": "guide_generation", "catalog_state": "not_assembled", "human_approval": False,
                "complete": False, "status": "incomplete", "run_id": run.run_id,
                "frozen_digest": run.manifest["frozen_digest"], "pages": {selection.page_id: result}}
            run.save("guide-report.json", report)
            cold = read_research_result(run.directory)
            assert cold.pages[selection.page_id]["page"] == result["page"]
            assert cold.pages[selection.page_id]["review"] == result["review"]
            assert cold.pages[selection.page_id]["manuscript_available"]
            assert not cold.complete
        if content_defect == "scope":
            assert basis.brief.open_questions[0].status == "open" and basis.brief.open_questions[0].material
            assert basis.brief.omissions[0].essential
    finally:
        run.sources.close()
