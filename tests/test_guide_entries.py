"""Card research freezes source identities before the writer sees any selection."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from test_guide_cast import setup as cast_setup
from test_guide_inventory import candidate, containing, source
from test_guide_maps import observation, qualified_catalog
from test_guide_research import boundary, entry_question
from test_guide_stories import payload_for, quest_library
from test_research_stage import _brief, _client, _sources

from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_entries import (
    EntrySourcePayload,
    GuideEntries,
    RosterFloorPayload,
    SelectionProposal,
    character_metadata_proofs,
    finalize_roster_floor,
    finalize_selection,
    research_guide_entries,
    resolve_child_metadata,
    roster_unit_ids,
    selection_phase,
)
from pipeline.research.guide_inventory import finalize_inventory
from pipeline.research.guide_models import GuideResearchPayload, ResearchCoverage
from pipeline.research.guide_research import GuideBasis, select_guide_sources
from pipeline.research.guide_stories import StoryDecisionPayload, observe_quests
from pipeline.research.models import BoundaryCheckPayload, PageBriefPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest
from pipeline.research.stage import ResearchConfiguration, _prepare
from pipeline.research.wire import expand_source_records


def basis_for(library, metadata, *, candidates=(), depiction="standing", representation="requested-zone-grove"):
    ids = set(library._records)
    eid = next(iter(ids))
    brief = PageBriefPayload.model_validate(_brief(eid))
    payload = GuideResearchPayload(brief=brief, candidates=list(candidates), coverage=[])
    inventory = finalize_inventory(payload, library=library, subject_page_id=metadata.id, depiction_key=depiction,
        offered_evidence_ids=ids, offered_documents=set(library.documents), applicable_representation_refs=[representation])
    originals = select_guide_sources(library, offered_evidence_ids=ids, required_evidence_ids=ids)
    return GuideBasis(metadata, brief, BoundaryCheckPayload.model_validate(boundary(eid)), inventory, payload,
        frozenset(ids), frozenset(library.documents), originals, (), (), True)


def entries_for(basis, *, cast=None):
    return GuideEntries(cast, None, (), {}, (), basis.offered_evidence_ids, basis.offered_documents,
                        basis.source_packet, (), ())


def selection_unit_owner_inputs(monkeypatch):
    """Qualify explicit unit inputs, without pretending they have native archives.

    These tests exercise selection semantics with synthetic basis/cast producers.
    Real producer authentication belongs to the owner-input integration tests.
    Source bytes and the capability seal are still checked by the real factory.
    """
    from pipeline.research.guide_owner_inputs import _verified_owner_inputs

    def qualified(run, basis, entries, *, selection=None, selection_proposal=None, **_kwargs):
        owners = {"basis": set(basis.offered_evidence_ids), "entries": set(entries.offered_evidence_ids)}
        if selection_proposal is not None:
            from pipeline.research.packets import referenced_evidence

            owners["selection"] = referenced_evidence(selection_proposal)
        ids = set().union(*owners.values())
        records = {eid: {key: value for key, value in run.library.record(eid).items() if key != "pointer"}
                   for eid in ids}
        return _verified_owner_inputs(basis=basis, entries=entries, library=run.library,
            records=records, by_owner=owners, selection=selection, selection_proposal=selection_proposal)

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verified_current_owner_inputs", qualified)


def test_entry_source_packet_explicitly_requests_unknown_current_child_kind(tmp_path):
    library, _ = source(tmp_path)
    basis = basis_for(library, PageMetadata("zone-valley", "zone", "Observed Valley", "https://warcraft.wiki.gg/wiki/Observed_Valley"))
    child = PageMetadata("instance-rookery", "instance", "Rookery", "https://warcraft.wiki.gg/wiki/Rookery", parent_zone_id="zone-valley")

    class PacketObserved(Exception):
        pass

    class Runner:
        config = ResearchConfiguration(publication_format="guide-v2")
        directory = tmp_path / "run"

        def __init__(self):
            self.library = library

        def remaining_before_phase(self, *_):
            return 96

        def phase(self, *args, **kwargs):
            assert args[5]["required_child_guides"][0]["id"] == child.id
            assert args[5]["required_child_guides"][0]["instance_type"] is None
            assert args[5]["required_child_guides"][0]["wiki_url"] == child.wiki_url
            assert "instance-type" in args[4] and "actual current child's Infobox/type" in args[4]
            assert kwargs["source_tools"]
            raise PacketObserved

    with pytest.raises(PacketObserved):
        research_guide_entries(Runner(), basis, depiction_key="standing", representation_refs=["selected"], child_guides=[child])


def test_entry_source_handoff_preserves_routed_question_and_refuses_silent_loss(tmp_path):
    from types import SimpleNamespace

    library, _ = source(tmp_path)
    basis = basis_for(library, PageMetadata("zone-valley", "zone", "Observed Valley", "https://warcraft.wiki.gg/wiki/Observed_Valley"))
    eid = next(iter(basis.offered_evidence_ids))
    raw = basis.research.model_dump(mode="json")
    raw["brief"]["open_questions"] = [entry_question(eid, target="institution")]
    raw["question_routes"] = [dict(question_key="story-grouping", phase="entries")]
    research = GuideResearchPayload.model_validate(raw)
    basis = replace(basis, brief=research.brief, research=research)

    class PacketObserved(Exception):
        pass

    def inspect(*args, **kwargs):
        packet = args[5]
        assert packet["prior_source_questions"] == raw["brief"]["open_questions"]
        assert packet["prior_source_questions"][0]["next_discriminating_source_or_null"]
        assert packet["prior_question_targets"] == [{"key": "institution"}]
        value = EntrySourcePayload(coverage_evidence_ids=[eid], questions=research.brief.open_questions, research_notes=[])
        kwargs["semantic_validator"](value, set(basis.offered_evidence_ids))
        for mutation in ("drop", "material", "evidence"):
            changed = value.model_copy(deep=True)
            if mutation == "drop":
                changed.questions = []
            elif mutation == "material":
                changed.questions[0].material = False
            else:
                changed.questions[0].evidence_ids = []
            with pytest.raises(ValueError):
                kwargs["semantic_validator"](changed, set(basis.offered_evidence_ids))
        raise PacketObserved

    run = SimpleNamespace(library=library, config=ResearchConfiguration(publication_format="guide-v2"),
                          directory=tmp_path / "run", remaining_before_phase=lambda *_: 96, phase=inspect)
    with pytest.raises(PacketObserved):
        research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-zone-grove"])


@pytest.mark.parametrize("spare_correction", [True, False])
def test_existing_child_type_proof_needs_no_duplicate_and_terminal_correction_respects_reserve(
    tmp_path, spare_correction,
):
    from pipeline.research.capture_library import CaptureBinding
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.normalization import normalize_wikitext
    from pipeline.research.runtime import ResearchRuntimeError

    store = CaptureStore(tmp_path / "objects")
    captures = []
    for number, title, raw in (
        (1, "The Citadel", "The Citadel is a region.\n\n[[The Library]] is an academy in the Citadel."),
        (2, "The Library", "{{Infobox instance|name=The Library|type=Dungeon}}\n\nThe Library is in the Citadel."),
    ):
        capture = normalize_wikitext(raw, identity=SourceIdentity(
            wiki_id="warcraft-en", page_id=number, revision_id=number + 10,
            canonical_title=title, canonical_url="https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")),
            raw_object_hash=store.put_raw(raw.encode()))
        store.put_capture(capture)
        captures.append(capture)
    view = SourceView(capture_digests=tuple(capture.digest for capture in captures))
    store.put_view(view)
    directory = tmp_path / "input"
    directory.mkdir()
    primary = captures[0].digest
    (directory / "capture-input.json").write_text(json.dumps({
        "schema_version": "capture_research_input.v1", "store_path": "../objects",
        "source_view_ref": view.digest,
        "bindings": {primary: CaptureBinding(project_page_id="zone-citadel", entity_type="zone",
                                             source_role="primary").model_dump(mode="json")},
        "requested_pages": [{"entity_id": "zone-citadel", "entity_type": "zone",
                             "primary_capture_digest": primary}],
    }), encoding="utf-8")
    calls, accepted = [], []
    child_doc = type_eid = existing = None

    def provider(request):
        body = json.loads(request.content)
        tools = [tool["name"] for tool in body["tools"]]
        if not calls:
            action, value = "read_source", dict(document_id=child_doc, selection=None, start=0, max_chars=6000)
        else:
            action = "submit_entry_sources"
            assert tools == [action]
            if len(calls) == 1:
                # The erroneous payload repeats a retained child solely to add its classification.
                duplicate = existing.model_dump(mode="json")
                duplicate["metadata"] = [dict(field="instance-type", value="dungeon", evidence_ids=[type_eid])]
                value = dict(coverage_evidence_ids=[type_eid], candidates=[duplicate],
                             questions=[], research_notes=[])
            else:
                feedback = json.loads(body["input"][-1]["output"])
                assert "Duplicate guide candidate key" in feedback["error"]
                value = dict(coverage_evidence_ids=[type_eid], candidates=[], questions=[], research_notes=[])
            value = EntrySourcePayload.model_validate(value).model_dump(mode="json")
        calls.append(action)
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": action, "arguments": json.dumps(value),
            "call_id": f"call-{len(calls)}"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    class EntryObserved(Exception):
        pass

    client, ledger = _client(tmp_path, provider)
    run = _prepare(directory, tmp_path / "run", client, ledger, "entry-correction",
                   ResearchConfiguration(publication_format="guide-v2", research_turns=96,
                                         targeted_research_turns=2), False)
    try:
        reads = {}
        for doc, header in run.library.documents.items():
            for unit in run.library.read(doc, max_chars=6000)["units"]:
                reads[unit["text"]] = unit
            if header["name"] == "The Library":
                child_doc = doc
        type_eid = containing(reads, "Infobox instance")["evidence_id"]
        existing = candidate(reads, "The Library is an academy", name="The Library", kind="instance",
            key="library", wiki_url="https://warcraft.wiki.gg/wiki/The_Library",
            scope=dict(depiction_key="standing", representation_refs=["selected"], applicability="current",
                       evidence_ids=[type_eid], qualification=None))
        metadata = PageMetadata("zone-citadel", "zone", "The Citadel", "https://warcraft.wiki.gg/wiki/The_Citadel")
        basis = basis_for(run.library, metadata, candidates=[existing], representation="selected")
        child = PageMetadata("instance-library", "instance", "The Library", existing.wiki_url,
                             parent_zone_id=metadata.id)
        role = metadata.id + "-research"
        prior_turns = 85 if spare_correction else 86
        for index in range(prior_turns):
            run.state.consume(role, f"previous-{index}")
        original_phase = run.phase

        def entry_only(*args, **kwargs):
            assert args[1] == "guide-entry-sources"
            assert kwargs["max_turns"] == 2
            assert kwargs["invalid_terminal_extra_turns"] == int(spare_correction)
            result = original_phase(*args, **kwargs)
            accepted.append(result)
            raise EntryObserved

        run.phase = entry_only
        expected = EntryObserved if spare_correction else ResearchRuntimeError
        with pytest.raises(expected):
            research_guide_entries(run, basis, depiction_key="standing", representation_refs=["selected"],
                                   child_guides=[child])
        assert calls == ["read_source", "submit_entry_sources"] + (["submit_entry_sources"] if spare_correction else [])
        assert run.state.data["limits"][role] == 96
        assert run.state.data["counters"][role] == 88  # All eight reserved turns survive.
        assert len(accepted) == int(spare_correction)
        if accepted:
            assert not accepted[0].payload.candidates
            assert accepted[0].payload.coverage_evidence_ids == [type_eid]
            entries = replace(entries_for(basis), candidate_inventory=basis.inventory,
                              offered_evidence_ids=frozenset(accepted[0].offered))
            resolution = resolve_child_metadata([child], entries=entries, library=run.library)
            assert resolution.child_guides[0].instance_type == "dungeon"
            assert not resolution.gaps and type_eid in resolution.evidence_ids
            assert len(resolution.entries.candidate_inventory.candidates) == 1
            assert not existing.metadata
    finally:
        run.sources.close()


def test_roster_floor_is_source_backed_and_does_not_silently_skip_inspected_rows(tmp_path):
    library, reads = source(tmp_path)
    row = containing(reads, "Captain Rook")
    eid = row["evidence_id"]
    payload = RosterFloorPayload.model_validate(dict(rows=[dict(observed_name="Captain Rook", classification="boss",
        evidence_ids=[eid], classification_evidence_ids=[eid], reason="The current source roster identifies the actor.")],
        inspected_evidence_ids=[eid], source_coverage_evidence_ids=[eid], questions=[]))
    floor, gaps = finalize_roster_floor(payload, library=library, offered_evidence_ids=[eid], roster_evidence_ids=[eid])
    assert floor[0]["key"].startswith("roster-") and gaps == []
    _, empty_gaps = finalize_roster_floor(payload.model_copy(update={"rows": []}), library=library,
        offered_evidence_ids=[eid], roster_evidence_ids=[eid])
    assert "no classified actor" in " ".join(empty_gaps)
    payload.inspected_evidence_ids = []
    with pytest.raises(ValueError, match="skipped"):
        finalize_roster_floor(payload, library=library, offered_evidence_ids=[eid], roster_evidence_ids=[eid])
    payload.inspected_evidence_ids = [eid]
    payload.rows[0].observed_name = "Invented Captain"
    with pytest.raises(ValueError, match="name does not occur"):
        finalize_roster_floor(payload, library=library, offered_evidence_ids=[eid], roster_evidence_ids=[eid])


def test_roster_question_uses_registered_subject_not_an_observed_name_as_an_implicit_key():
    from pipeline.research.models import validate_reference_keys

    payload = RosterFloorPayload.model_validate(dict(rows=[dict(observed_name="Observed Guardian", classification="unresolved",
        evidence_ids=["original-proof"], classification_evidence_ids=["original-proof"], reason="Private encounter rank is uncertain.")],
        inspected_evidence_ids=["original-proof"], source_coverage_evidence_ids=["original-proof"], questions=[dict(
            key="private-rank", question="What is the guardian's private encounter rank?", affected_keys=["instance-observed"],
            material=True, next_discriminating_source_or_null="Current encounter account", status="source_unavailable",
            evidence_ids=["original-proof"], resolution_or_null=None)]))
    validate_reference_keys(payload, {"instance-observed"})
    payload.questions[0].affected_keys = [payload.rows[0].observed_name]
    with pytest.raises(ValueError, match="Unknown affected_keys references"):
        validate_reference_keys(payload, {"instance-observed"})
    # Actual registration still works; the guidance does not change host policy.
    validate_reference_keys(payload, {"instance-observed", payload.rows[0].observed_name})


def test_landmark_selection_uses_observed_identity_and_reports_missing_child_navigation(tmp_path):
    library, reads = source(tmp_path)
    city = candidate(reads, "capital city", name="Sunspire", type_description="capital city")
    metadata = PageMetadata("zone-valley", "zone", "Observed Valley", "https://warcraft.wiki.gg/wiki/Observed_Valley")
    basis = basis_for(library, metadata, candidates=[city], depiction="current-frame", representation="selected-retail")
    eid = city.identity_evidence_ids[0]
    proposal = SelectionProposal.model_validate(dict(landmarks=[dict(candidate_id=basis.inventory.candidates[0].id,
        place_type="city", type_label="City", type_evidence_ids=[eid], significance_evidence_ids=[eid], significance_reason="A major settlement.")],
        characters=[], coverage=[dict(section=name, complete=True, evidence_ids=[eid], reason="Original coverage account.")
            for name in ["landmarks", "story_invitations"]], questions=[]))
    selected = finalize_selection(proposal, basis=basis, entries=entries_for(basis), library=library)
    assert selected.inventory_complete and selected.landmarks[0].name == "Sunspire"
    child = PageMetadata("instance-rookery", "instance", "Rookery", "https://warcraft.wiki.gg/wiki/Rookery",
                         parent_zone_id=metadata.id, instance_type="dungeon")
    incomplete = finalize_selection(proposal, basis=basis, entries=entries_for(basis), library=library, child_guides=[child])
    assert not incomplete.inventory_complete and "Child guide" in " ".join(incomplete.inventory_gaps)
    proposal.landmarks[0].type_label = "Dungeon"
    with pytest.raises(ValueError, match="in-world"):
        finalize_selection(proposal, basis=basis, entries=entries_for(basis), library=library)


def test_frozen_cast_selects_every_actor_and_preserves_initial_ally_and_concealment(tmp_path):
    payload, options = cast_setup(tmp_path, count=3)
    library = options["library"]
    payload.actors[1].disclosure.presence_is_spoiler = True
    payload.actors[1].disclosure_basis = "explicit_presence_secret"
    payload.actors[1].presence_disclosure_evidence_ids = payload.actors[1].presence_evidence_ids
    frozen = finalize_cast_research(payload, **options)
    metadata = PageMetadata("instance-citadel", "instance", "Observed Citadel", "https://warcraft.wiki.gg/wiki/Observed_Citadel",
                            parent_zone_id="zone-valley", instance_type="dungeon")
    basis = basis_for(library, metadata)
    entries = entries_for(basis, cast=frozen)
    eid = next(iter(basis.offered_evidence_ids))
    proposal = SelectionProposal.model_validate(dict(landmarks=[], characters=[dict(actor_id=actor.id, safe_default_name=None,
        default_name_evidence_ids=[]) for actor in frozen.actors], coverage=[dict(section="characters", complete=True,
            evidence_ids=[eid], reason="Complete current roster.")], questions=[]))
    selected = finalize_selection(proposal, basis=basis, entries=entries, library=library)
    assert selected.inventory_complete and len(selected.characters) == 3
    assert selected.characters[0].initial_roles.shared == "ally"
    assert selected.characters[0].default_identity == selected.characters[0].revealed_identity
    assert selected.characters[1].default_identity is None
    proposal.characters.pop()
    with pytest.raises(ValueError, match="every frozen"):
        finalize_selection(proposal, basis=basis, entries=entries, library=library)


@pytest.mark.parametrize(("raw_only", "partial_old"), [(False, False), (True, False), (True, True)])
def test_zone_actual_phase_research_groups_stories_and_qualifies_numeric_map(tmp_path: Path, raw_only: bool, partial_old: bool, monkeypatch):
    selection_unit_owner_inputs(monkeypatch)
    rows = [{"id": 101, "title": "A Local Call", "side": "Both", "previous": "None",
        "description": "Bridgewatch is a town whose old records are threatened; its wardens make their initial appeal here."}]
    if partial_old:
        rows.append({"id": 202, "title": "An Old Errand", "side": "Horde", "previous": "None",
                     "description": "An unrelated historical errand from the old edition."})
    library, _ = quest_library(tmp_path, rows)
    directory = tmp_path / "input"
    directory.mkdir()
    primary = library.source_view.capture_digests[0]
    (directory / "capture-input.json").write_text(json.dumps({"schema_version": "capture_research_input.v1", "store_path": "../objects",
        "source_view_ref": library.source_view.digest, "bindings": {primary: {"project_page_id": "zone-grove", "entity_type": "zone", "source_role": "primary"}},
        "requested_pages": [{"entity_id": "zone-grove", "entity_type": "zone", "primary_capture_digest": primary}]}), encoding="utf-8")
    calls = []
    quests = []

    def provider(request):
        body = json.loads(request.content)
        terminal = body["tools"][-1]["name"]
        if "output" in body["input"][-1]:
            raise AssertionError(body["input"][-1]["output"])
        packet = json.loads(body["input"][-1]["content"])
        calls.append(terminal)
        if terminal == "submit_entry_sources":
            if raw_only:
                originals = expand_source_records(packet["source_records"])
                assert originals and all(row.get("field_id") is None for row in originals)
                eid = next(row["evidence_id"] for row in originals if "Bridgewatch" in row["text"])
                coverage_ids = [row["evidence_id"] for row in originals]
            else:
                eid = quests[0].field_evidence["description"][0]
                coverage_ids = quests[0].evidence_ids
            value = dict(coverage_evidence_ids=coverage_ids, questions=[], research_notes=[], coverage=[dict(
                key="landmark-source-coverage", section="landmarks", status="source_backed", candidate_keys=["bridgewatch"],
                evidence_ids=[eid], reason="The supplemental original identifies the central town.", required=True)], candidates=[dict(
                key="bridgewatch", kind="landmark", observed_name="Bridgewatch", identity_evidence_ids=[eid],
                type_description="town", type_evidence_ids=[eid], local_relation="The threatened town at the center of the appeal.",
                local_relation_evidence_ids=[eid], scope=dict(depiction_key="standing", representation_refs=["requested-zone-grove"],
                    applicability="current", evidence_ids=[eid], qualification=None))])
        elif terminal == "submit_story_decisions":
            if raw_only:
                rows = expand_source_records(packet["source_records"])
                delivered = {row["evidence_id"] for row in rows}
                projection = packet["quest_field_projection"]
                assert set(projection) == {"artifact_path", "artifact_digest", "diagnostics"}
                saved_projection = json.loads((run.directory / projection["artifact_path"]).read_text(encoding="utf-8"))
                assert digest(saved_projection) == projection["artifact_digest"]
                assert projection["artifact_path"] in run.manifest["artifacts"]
                assert set(saved_projection["additional_evidence_ids"]) <= delivered
                assert set(saved_projection["original_evidence_ids"]) <= delivered
                assert set(saved_projection["original_evidence_ids"]) <= set(basis.offered_evidence_ids)
                assert saved_projection["lineage"] and bool(projection["diagnostics"]) == partial_old
                if partial_old:
                    assert {item["code"] for item in projection["diagnostics"]} == {"partial_original_questbox"}
                    assert "inventory" in packet["quest_inventory_uncertainty_instruction"]
                assert {row.get("field_name") for row in rows} >= {"id", "start", "side", "description"}
                quests[:] = observe_quests(run.library, delivered)
                assert len(quests) == 1 and quests[0].quest_id == 101
                assert quests[0].faction == "shared" and "Warden Lysa" in quests[0].giver_text
            value = StoryDecisionPayload.model_validate(payload_for(quests)).model_dump(mode="json")
        elif terminal == "submit_entry_maps":
            assert packet["principal_routes"][0]["key"].endswith("-shared-main")
            value = dict(entries=[dict(route_key=packet["principal_routes"][0]["key"],
                coordinates=observation(quests[0]).model_dump(mode="json"), external_coordinate_id=None)], questions=[dict(
                    key="entry-location", question="Is this the initial giver's map position?",
                    affected_keys=[packet["principal_routes"][0]["key"]], material=True,
                    next_discriminating_source_or_null="The original giver field and qualified map identity", status="open",
                    evidence_ids=[], resolution_or_null=None)])
        else:
            assert terminal == "submit_guide_selection"
            new_site = packet["candidate_inventory"]["candidates"][0]
            delivered = {row["evidence_id"] for row in expand_source_records(packet["source_records"])}
            # The local description supports this synthetic coverage claim;
            # unrelated identity/previous fields from the earlier research pool
            # are not citations the current source-free selector received.
            coverage_proof = quests[0].field_evidence["description"]
            assert set(coverage_proof) <= delivered
            assert set(quests[0].giver_evidence_ids) <= delivered
            assert any("{{Co|35|62|Western Plaguelands}}" in run.library.record(eid)["text"]
                       for eid in quests[0].giver_evidence_ids)
            value = dict(landmarks=[dict(candidate_id=new_site["id"], place_type="town", type_label="Town",
                type_evidence_ids=quests[0].field_evidence["description"], significance_evidence_ids=quests[0].field_evidence["description"],
                significance_reason="The central threatened settlement.")], characters=[], coverage=[dict(section=section, complete=True,
                evidence_ids=coverage_proof, reason="The sole local major story is covered.", provisional_obligations=[])
                for section in ["landmarks", "story_invitations"]],
                questions=[{**packet["prior_source_questions"][0], "status": "resolved", "evidence_ids": quests[0].giver_evidence_ids,
                    "resolution_or_null": "The original starting-giver coordinate and qualified map resolver establish this destination."}])
        if terminal == "submit_entry_sources":
            value = EntrySourcePayload.model_validate(value).model_dump(mode="json")
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(value), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(directory, tmp_path / "run", client, ledger, "entry-research", ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        for doc in run.library.documents:
            run.library.read(doc, max_chars=35 if run.library.documents[doc]["name"] == "An Old Errand" else 6000)
            if not raw_only:
                for field in run.library._field_units[doc]:
                    run.library.read(doc, selection="field:" + field, max_chars=6000)
        quests = observe_quests(run.library, set(run.library._records))
        assert bool(quests) != raw_only
        basis = basis_for(run.library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
        basis.research.coverage = [ResearchCoverage(key="landmark-source-coverage", section="landmarks", status="gap", candidate_keys=[],
            evidence_ids=[], reason="The original basis lacked site detail.", required=True)]
        entries = research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-zone-grove"], map_catalog=qualified_catalog())
        assert not entries.gaps and len(entries.story_cards) == 1
        assert not basis.inventory.candidates and entries.candidate_inventory.candidates[0].proposal.observed_name == "Bridgewatch"
        assert entries.candidate_inventory.coverage[0].proposal.status == "source_backed"
        target = entries.story_cards[0].map_target
        assert target.ui_map_id == 22 and target.x == .35 and target.y == .62
        prepared = selection_phase(run, basis, entries)
        selected = prepared.selection
        assert selected.inventory_complete and len(selected.story_invitations) == 1
        assert selected.landmarks[0].name == "Bridgewatch"
        preserved = {row["evidence_id"] for row in expand_source_records(prepared.source_packet["source_records"])}
        assert set(prepared.proposal.landmarks[0].type_evidence_ids) <= preserved
        assert len(calls) == 4 and run.state.data["counters"]["zone-grove-research"] == 4
        if raw_only:
            projection_path = run.directory / "editorial/zone-grove/guide-quest-field-projection.json"
            original_projection = projection_path.read_bytes()
            replay = research_guide_entries(run, basis, depiction_key="standing",
                representation_refs=["requested-zone-grove"], map_catalog=qualified_catalog())
            assert projection_path.read_bytes() == original_projection
            assert [quest.model_dump(mode="json") for quest in replay.quests] == [quest.model_dump(mode="json") for quest in entries.quests]
            assert replay.story_cards == entries.story_cards and replay.map_resolutions == entries.map_resolutions
            assert len(calls) == 4 and run.state.data["counters"]["zone-grove-research"] == 4
    finally:
        run.sources.close()


def test_grouping_packet_keeps_read_quest_offer_and_notes_under_packing_pressure(tmp_path):
    from types import SimpleNamespace

    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.normalization import normalize_wikitext
    from pipeline.research.runtime import atomic_json

    store = CaptureStore(tmp_path / "objects")
    raw = ("{{Questbox|name=A Local Appeal|id=101|start=[[Warden Lysa]]|faction=Neutral|previous=None}}\n"
           "==Objectives==\nSpeak to the warden by the town records.\n"
           "==Description==\nThe flood threatens the town's old records.\n\nHelp us move them before the river rises.\n"
           "==Notes==\nThis offer is available without the messenger's referral.\n"
           "===Local dialogue===\n* The warden welcomes help from either side.\n"
           "{{QuestDescription|The messenger offers another route to this same concern.}}\n"
           "{| class=\"wikitable\"\n! Route !! Availability\n|-\n| Warden || Direct approach\n|}\n"
           "\nUNREAD: a later cached account must not be promoted.\n"
           "==Trivia==\nOptional publication trivia is not grouping proof.\n")
    caps = []
    for index, (title, content) in enumerate((("A Local Appeal", raw), ("Regional Background", "Unrelated background. " * 400))):
        cap = normalize_wikitext(content, identity=SourceIdentity(wiki_id="warcraft-en", page_id=80 + index,
            revision_id=90 + index, canonical_title=title, canonical_url="https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")),
            raw_object_hash=store.put_raw(content.encode()))
        store.put_capture(cap)
        caps.append(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=tuple(cap.digest for cap in caps)))
    doc = next(doc for doc, header in library.documents.items() if header["name"] == "A Local Appeal")
    unread = next(block for block in caps[0].blocks if "UNREAD:" in block.text)
    trivia = next(block for block in caps[0].blocks if "Optional publication trivia" in block.text)
    for block in caps[0].blocks:
        if block.id not in {unread.id, trivia.id}:
            library.read(doc, selection=block.id)
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    unrelated = next(key for key in library.documents if key != doc)
    extra = [*library.read(unrelated, max_chars=6000)["units"], *library.read(doc, selection=trivia.id)["units"]]
    offered = set(basis.offered_evidence_ids) | {unit["evidence_id"] for unit in extra}
    basis = replace(basis, offered_evidence_ids=frozenset(offered),
                    source_packet=select_guide_sources(library, offered_evidence_ids=offered))
    unread_ids = {unit["evidence_id"] for unit in library.read(doc, selection=unread.id)["units"]}

    class GroupingObserved(Exception):
        pass

    def inspect(_page, phase_name, _role, _model, _instruction, packet, **kwargs):
        if phase_name == "guide-entry-sources":
            return SimpleNamespace(payload=EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[]),
                                   offered=offered, artifact_path=None)
        assert phase_name == "guide-major-stories" and kwargs["source_tools"] is False
        rows = expand_source_records(packet["source_records"])
        text = "\n".join(row["text"] for row in rows)
        assert "Help us move them before the river rises." in text
        assert "This offer is available without the messenger's referral." in text
        assert "The warden welcomes help from either side." in text
        assert "The messenger offers another route to this same concern." in text and "Direct approach" in text
        assert {row["kind"] for row in rows} >= {"list_item", "template", "table_cell"}
        assert not unread_ids & {row["evidence_id"] for row in rows}
        assert "Unrelated background" not in text and "Optional publication trivia" not in text
        assert packet["source_selection"]["mandatory_overflow"]
        fields = {row.get("field_name") for row in rows if row.get("field_group") == "Questbox"}
        assert fields >= {"id", "start", "faction"} and "description" not in fields
        raise GroupingObserved

    run = SimpleNamespace(library=library, config=SimpleNamespace(editorial_input_target=1, targeted_research_turns=2),
        directory=tmp_path / "run", remaining_before_phase=lambda *_: 96, phase=inspect,
        save=lambda path, value: atomic_json(tmp_path / "run" / path, value))
    with pytest.raises(GroupingObserved):
        research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-zone-grove"])


@pytest.mark.parametrize("value,known,expected,conflict", [
    ("[[Dungeon]]", None, "dungeon", False),
    ("5-player Dungeon", None, "dungeon", False),
    ("Raid", None, "raid", False),
    ("Academy", None, None, False),
    ("Dungeon / Raid", None, None, True),
    ("Dungeon", "raid", "raid", True),
])
def test_child_kind_resolves_only_original_classification_and_preserves_known_kind(tmp_path, value, known, expected, conflict):
    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.normalization import normalize_wikitext

    store = CaptureStore(tmp_path / "objects")
    raw = "{{Infobox instance\n|name=The Library\n|type=" + value + "\n}}"
    cap = normalize_wikitext(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=80, revision_id=81,
        canonical_title="The Library", canonical_url="https://warcraft.wiki.gg/wiki/The_Library"), raw_object_hash=store.put_raw(raw.encode()))
    store.put_capture(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=(cap.digest,)))
    doc = next(iter(library.documents))
    library.read(doc)
    for field in cap.fields:
        library.read(doc, selection="field:" + field.id)
    ids = frozenset(library._records)
    entries = GuideEntries(None, None, (), {}, (), ids, frozenset([doc]),
        select_guide_sources(library, offered_evidence_ids=ids, required_evidence_ids=ids), (), ())
    child = PageMetadata("instance-library", "instance", "The Library", "https://warcraft.wiki.gg/wiki/The_Library",
        parent_zone_id="zone-citadel", instance_type=known)
    result = resolve_child_metadata([child], entries=entries, library=library)
    assert result.child_guides[0].instance_type == expected
    assert ("conflict" in " ".join(result.gaps).casefold()) == conflict
    if expected is None:
        assert result.gaps
    elif not conflict:
        assert not result.gaps and result.evidence_ids
        assert set(result.evidence_ids) <= set(result.entries.source_packet["child_type_evidence_ids"])
    foreign = replace(child, wiki_url="https://warcraft.wiki.gg/wiki/A_Different_Library", instance_type=None)
    assert resolve_child_metadata([foreign], entries=entries, library=library).child_guides[0].instance_type is None


def test_unread_or_partial_child_type_is_not_promoted(tmp_path):
    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.normalization import normalize_wikitext

    store = CaptureStore(tmp_path / "objects")
    raw = "{{Infobox instance|name=The Library|type=Dungeon / Raid}}"
    cap = normalize_wikitext(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=80, revision_id=81,
        canonical_title="The Library", canonical_url="https://warcraft.wiki.gg/wiki/The_Library"), raw_object_hash=store.put_raw(raw.encode()))
    store.put_capture(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=(cap.digest,)))
    doc = next(iter(library.documents))
    field = next(item for item in cap.fields if item.name == "type")
    library.read(doc, selection="field:" + field.id, max_chars=7)
    ids = frozenset(library._records)
    entries = GuideEntries(None, None, (), {}, (), ids, frozenset([doc]),
        select_guide_sources(library, offered_evidence_ids=ids, required_evidence_ids=ids), (), ())
    child = PageMetadata("instance-library", "instance", "The Library", "https://warcraft.wiki.gg/wiki/The_Library",
        parent_zone_id="zone-citadel")
    assert resolve_child_metadata([child], entries=entries, library=library).child_guides[0].instance_type is None
    empty = replace(entries, offered_evidence_ids=frozenset(), source_packet=select_guide_sources(library, offered_evidence_ids=[]))
    assert resolve_child_metadata([child], entries=empty, library=library).child_guides[0].instance_type is None


@pytest.mark.parametrize("heading", ["Former incarnation", "Original raid", "Current incarnation"])
def test_child_literal_field_inherits_containing_section_and_needs_current_scope(tmp_path, heading):
    from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.guide_models import GuideCandidate
    from pipeline.research.normalization import normalize_wikitext

    store = CaptureStore(tmp_path / "objects")
    raw = "== " + heading + " ==\n{{Infobox instance|name=The Library|type=Raid|location=The Citadel}}"
    cap = normalize_wikitext(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=80, revision_id=81,
        canonical_title="The Library", canonical_url="https://warcraft.wiki.gg/wiki/The_Library"), raw_object_hash=store.put_raw(raw.encode()))
    store.put_capture(cap)
    parent_raw = "The Citadel houses the region's archives."
    parent = normalize_wikitext(parent_raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=84, revision_id=85,
        canonical_title="The Citadel", canonical_url="https://warcraft.wiki.gg/wiki/The_Citadel"),
        raw_object_hash=store.put_raw(parent_raw.encode()))
    store.put_capture(parent)
    library = CaptureLibrary(store, SourceView(capture_digests=(cap.digest, parent.digest)), bindings={parent.digest:
        CaptureBinding(project_page_id="zone-citadel", entity_type="zone", source_role="primary")})
    doc = next(doc for doc, header in library.documents.items() if header["url"].endswith("The_Library"))
    units = library.read(doc)["units"]
    for field in cap.fields:
        library.read(doc, selection="field:" + field.id)
    ids = frozenset(library._records)
    entries = GuideEntries(None, None, (), {}, (), ids, frozenset([doc]),
        select_guide_sources(library, offered_evidence_ids=ids, required_evidence_ids=ids), (), ())
    child = PageMetadata("instance-library", "instance", "The Library", "https://warcraft.wiki.gg/wiki/The_Library", parent_zone_id="zone-citadel")
    assert resolve_child_metadata([child], entries=entries, library=library).child_guides[0].instance_type is None
    eid = units[0]["evidence_id"]
    proposal = GuideCandidate.model_validate(dict(key="library", kind="instance", observed_name="The Library",
        identity_evidence_ids=[eid], type_description="Library", type_evidence_ids=[eid], local_relation="A local archive",
        local_relation_evidence_ids=[eid], scope=dict(depiction_key="opening", representation_refs=["selected"],
            applicability="current", evidence_ids=[eid], qualification=None),
        metadata=[dict(field="instance-type", value="raid", evidence_ids=[eid])]))
    basis = basis_for(library, PageMetadata("zone-citadel", "zone", "The Citadel", "https://warcraft.wiki.gg/wiki/The_Citadel"),
        candidates=[proposal], depiction="opening", representation="selected")
    qualified = resolve_child_metadata([child], entries=replace(entries, candidate_inventory=basis.inventory), library=library)
    assert qualified.child_guides[0].instance_type == ("raid" if heading == "Current incarnation" else None)


@pytest.mark.parametrize("applicability,value,expected", [("current", "dungeon", "dungeon"),
                                                       ("historical", "dungeon", None), ("current", "raid", None)])
def test_child_kind_can_use_current_scoped_candidate_metadata_without_child_profile(tmp_path, applicability, value, expected):
    from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.guide_models import GuideCandidate
    from pipeline.research.normalization import normalize_html

    store = CaptureStore(tmp_path / "objects")
    raw = b"<p><a href='/wiki/Lower_Library'>Lower Library</a> is a dungeon beneath the citadel.</p>"
    cap = normalize_html(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=82, revision_id=83,
        canonical_title="The Citadel", canonical_url="https://warcraft.wiki.gg/wiki/The_Citadel"), raw_object_hash=store.put_raw(raw))
    store.put_capture(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=(cap.digest,)), bindings={cap.digest:
        CaptureBinding(project_page_id="zone-citadel", entity_type="zone", source_role="primary")})
    doc = next(iter(library.documents))
    eid = library.read(doc)["units"][0]["evidence_id"]
    proposal = GuideCandidate.model_validate(dict(key="library", kind="instance", observed_name="Lower Library",
        identity_evidence_ids=[eid], type_description="A subterranean site", type_evidence_ids=[eid],
        local_relation="Beneath the citadel", local_relation_evidence_ids=[eid],
        scope=dict(depiction_key="opening", representation_refs=["selected"], applicability=applicability, evidence_ids=[eid], qualification=None),
        metadata=[dict(field="instance-type", value=value, evidence_ids=[eid])]))
    basis = basis_for(library, PageMetadata("zone-citadel", "zone", "The Citadel", "https://warcraft.wiki.gg/wiki/The_Citadel"),
        candidates=[proposal], depiction="opening", representation="selected")
    entries = replace(entries_for(basis), candidate_inventory=basis.inventory)
    child = PageMetadata("instance-lower-library", "instance", "Lower Library", "https://warcraft.wiki.gg/wiki/Lower_Library",
                          parent_zone_id="zone-citadel")
    result = resolve_child_metadata([child], entries=entries, library=library)
    assert result.child_guides[0].instance_type == expected
    if expected is None:
        assert result.gaps
    else:
        assert not result.gaps and eid in result.evidence_ids


def test_explicit_read_roster_template_route_includes_plain_original_paragraph(tmp_path):
    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
    from pipeline.research.normalization import normalize_html

    store = CaptureStore(tmp_path / "objects")
    raw = b"<p>Guard One\nGuard Two</p>"
    capture = normalize_html(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=90, revision_id=91,
        canonical_title="Template:Citadel", canonical_url="https://warcraft.wiki.gg/wiki/Template:Citadel"),
        raw_object_hash=store.put_raw(raw))
    store.put_capture(capture)
    library = CaptureLibrary(store, SourceView(capture_digests=(capture.digest,)))
    doc = next(iter(library.documents))
    units = library.read(doc)["units"]
    ids = {unit["evidence_id"] for unit in units}
    assert any(unit["kind"] == "paragraph" and not unit.get("headings") for unit in units)
    assert roster_unit_ids(library, ids, instance_id="instance-citadel", roster_document_ids=[doc]) == ids
    with pytest.raises(ValueError, match="actually read"):
        roster_unit_ids(library, [], instance_id="instance-citadel", roster_document_ids=[doc])


def test_cast_wiki_link_uses_observed_identity_even_when_optional_proposal_url_is_null(tmp_path):
    from pipeline.research.guide_cast import CastResearchPayload

    library, reads = source(tmp_path)
    actor_candidate = candidate(reads, "Captain Rook", name="Captain Rook", kind="character", key="captain",
        audience="shared", audience_evidence_ids=[containing(reads, "accepts assistance")["evidence_id"]])
    assert actor_candidate.wiki_url is None
    eid = actor_candidate.identity_evidence_ids[0]
    payload = CastResearchPayload.model_validate(dict(rows=[dict(key="captain-row", observed_name="Captain Rook", classification="boss",
        actor_keys=["captain"], evidence_ids=[eid], classification_evidence_ids=[eid], reason="Inspected required fixture row.")],
        actors=[dict(candidate=actor_candidate.model_dump(mode="json"), presence_kind="ordinary", presence_description="A guardian at the gate.",
            presence_evidence_ids=[eid], roles=[], no_badge_reason="The source does not establish allegiance.", no_badge_evidence_ids=[eid],
            disclosure={}, identity_disclosure_evidence_ids=[], presence_disclosure_evidence_ids=[],
            disclosure_basis="ordinary_known_identity", disclosure_reason="The source openly identifies the guardian.")],
        source_coverage_evidence_ids=[eid], source_gaps=[]))
    metadata = PageMetadata("instance-rookery", "instance", "Rookery", "https://warcraft.wiki.gg/wiki/Rookery", parent_zone_id="zone-valley")
    basis = basis_for(library, metadata, depiction="current-frame", representation="selected-retail")
    frozen = finalize_cast_research(payload, brief=basis.brief, library=library, instance_id=metadata.id,
        depiction_key="current-frame", offered_evidence_ids=basis.offered_evidence_ids, offered_documents=basis.offered_documents,
        applicable_representation_refs=["selected-retail"], observed_roster_keys=["captain-row"], required_roster_keys=["captain-row"])
    entries = entries_for(basis, cast=frozen)
    proposal = SelectionProposal.model_validate(dict(landmarks=[], characters=[dict(actor_id=frozen.actors[0].id,
        safe_default_name=None, default_name_evidence_ids=[])], coverage=[dict(section="characters", complete=True,
            evidence_ids=[eid], reason="The fixture actor is covered.")], questions=[]))
    selected = finalize_selection(proposal, basis=basis, entries=entries, library=library)
    assert selected.characters[0].revealed_identity.wiki_url == "https://warcraft.wiki.gg/wiki/Captain_Rook"
    assert len(character_metadata_proofs(selected, entries)) == 2


@pytest.mark.parametrize("changed_prior_question", [False, True])
def test_instance_actual_phases_freeze_independent_roster_before_cast_and_selection(tmp_path: Path, changed_prior_question, monkeypatch):
    selection_unit_owner_inputs(monkeypatch)
    source_dir = _sources(tmp_path / "source")
    snapshots_path = source_dir / "source_snapshots.json"
    snapshots = json.loads(snapshots_path.read_text(encoding="utf-8"))
    snapshots[1]["section_blocks"] = [{"section_role": "Current inhabitants", "text":
        "Captain Rook is a guardian in the School, listed among its current encounters. "
        "His initial allegiance requires the guardian's own account."}]
    auxiliary = dict(entity_id="instance-school", entity_type="instance", name="Captain Rook", source_id="captain-account",
        url="https://warcraft.wiki.gg/wiki/Captain_Rook", revision_id="mw:5", auxiliary_role="related_lore",
        section_blocks=[dict(section_role="Initial relationship", text="Captain Rook initially aids both Alliance and Horde at the School.")])
    snapshots.append(auxiliary)
    snapshots_path.write_text(json.dumps(snapshots), encoding="utf-8")
    manifest_path = source_dir / "source_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.append({key: auxiliary[key] for key in ("entity_id", "entity_type", "name", "source_id", "url")})
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    calls, eid, role_eid, captain_doc, cast_step = [], None, None, None, 0
    floor_errors = []

    def provider(request):
        nonlocal cast_step, role_eid
        body = json.loads(request.content)
        terminal = body["tools"][-1]["name"]
        if "output" in body["input"][-1]:
            returned = json.loads(body["input"][-1]["output"])
            if "error" in returned:
                assert changed_prior_question and terminal == "submit_roster_floor"
                assert returned["error"] == "New roster questions repeat a new or protected prior key"
                floor_errors.append(returned["error"])
        packet = json.loads(next(item for item in body["input"] if item.get("role") == "user")["content"])
        action = terminal
        if terminal == "submit_entry_sources":
            assert packet["prior_source_questions"][0] == entry_question(eid, key="inherited-cast", target="institution")
            assert {"key": "institution"} in packet["prior_question_targets"]
            value = dict(coverage_evidence_ids=[eid], questions=[*packet["prior_source_questions"], dict(key="initial-role", question="What is the guardian's initial allegiance?",
                affected_keys=["instance-school"], material=True, next_discriminating_source_or_null="Captain Rook's own account",
                status="open", evidence_ids=[eid], resolution_or_null=None)], research_notes=[])
        elif terminal == "submit_roster_floor":
            assert "candidate_inventory" not in packet
            value = dict(rows=[dict(observed_name="Captain Rook", classification="boss", evidence_ids=[eid],
                classification_evidence_ids=[eid], reason="The current encounter list establishes membership, not hostility.")],
                inspected_evidence_ids=packet["roster_unit_evidence_ids"], source_coverage_evidence_ids=[eid], questions=[dict(
                    key="roster-audience", question="Which factions can meet this guardian?", affected_keys=["instance-school"],
                    material=True, next_discriminating_source_or_null="Captain Rook's original initial account", status="open",
                    evidence_ids=[eid], resolution_or_null=None)])
            value["new_questions"] = value.pop("questions")
            if changed_prior_question and not floor_errors:
                value["new_questions"].append({**deepcopy(packet["prior_source_questions"][0]),
                    "resolution_or_null": "A new partial finding is not a permitted prior-question edit."})
            protocol = packet["proposal_protocol"] if not floor_errors else returned["proposal_protocol"]
            value = {"decision_context_sha256": protocol["decision_context_sha256"],
                     "base_revision_sha256": protocol["base_revision_sha256"], "proposal": {"kind": "initial_floor", **value}}
        elif terminal == "submit_cast_research":
            cast_step += 1
            if cast_step == 1:
                calls.append("search_sources")
                return httpx.Response(200, json={"id": "find-captain", "status": "completed", "output": [{"type": "function_call",
                    "name": "search_sources", "arguments": json.dumps(dict(query="Captain Rook", limit=5)), "call_id": "find-captain"}],
                    "usage": {"input_tokens": 1000, "output_tokens": 100}})
            if cast_step == 2:
                search = json.loads(body["input"][-1]["output"])
                assert captain_doc in {row["document_id"] for row in search["results"]}
                calls.append("read_source")
                return httpx.Response(200, json={"id": "read-captain", "status": "completed", "output": [{"type": "function_call",
                    "name": "read_source", "arguments": json.dumps(dict(document_id=captain_doc, selection=None, start=0, max_chars=6000)),
                    "call_id": "read-captain"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})
            read = json.loads(body["input"][-1]["output"])
            role_eid = expand_source_records(read["units"])[0]["evidence_id"]
            independent = packet["independent_roster_rows"][0]
            assert independent["classification"] == "boss"
            actor = dict(candidate=dict(key="captain", kind="character", observed_name="Captain Rook", identity_evidence_ids=[eid, role_eid],
                type_description="guardian", type_evidence_ids=[eid], local_relation="Guarding the School", local_relation_evidence_ids=[eid],
                scope=dict(depiction_key="standing", representation_refs=["requested-instance-school"], applicability="current",
                    evidence_ids=[eid], qualification=None), audience="shared", audience_evidence_ids=[role_eid]),
                presence_kind="ordinary", presence_description="A guardian in the School", presence_evidence_ids=[eid],
                conditional_presence=False, conditional_presence_evidence_ids=[],
                roles=[dict(audience="shared", relationship="ally", evidence_ids=[role_eid], reason="The new original account establishes the initial relationship.")],
                no_badge_reason=None, no_badge_evidence_ids=[], disclosure={}, identity_disclosure_evidence_ids=[],
                presence_disclosure_evidence_ids=[], disclosure_basis="ordinary_known_identity", disclosure_reason="Known guardian")
            from pipeline.research.guide_cast import CastResearchPayload
            value = CastResearchPayload.model_validate(dict(rows=[{**independent, "actor_keys": ["captain"]}], actors=[actor],
                source_coverage_evidence_ids=[eid], source_gaps=[])).model_dump(mode="json")
        else:
            assert terminal == "submit_guide_selection"
            value = dict(landmarks=[], characters=[dict(actor_id=packet["frozen_cast"]["actors"][0]["id"],
                safe_default_name=None, default_name_evidence_ids=[])], coverage=[dict(section="characters", complete=True,
                evidence_ids=[eid], reason="The complete current roster is accounted for.", provisional_obligations=[])],
                questions=[{**question, "status": "resolved", "evidence_ids": list(dict.fromkeys([*question["evidence_ids"], role_eid])),
                    "resolution_or_null": "The newly read original account explicitly establishes initial aid to both factions."}
                    for question in packet["prior_source_questions"]])
        if terminal == "submit_entry_sources":
            value = EntrySourcePayload.model_validate(value).model_dump(mode="json")
        if terminal == "submit_roster_floor":
            from pipeline.research.guide_roster_proposals import RosterFloorSubmission

            value = RosterFloorSubmission.model_validate(value).model_dump(mode="json")
        calls.append(action)
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(value), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(source_dir, tmp_path / "run", client, ledger, "cast-research", ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        for doc, header in run.library.documents.items():
            if header["name"] == "Captain Rook":
                captain_doc = doc
            else:
                run.library.read(doc, max_chars=6000)
        eid = next(key for key, row in run.library._records.items() if "Captain Rook" in row["text"])
        metadata = PageMetadata("instance-school", "instance", "The School", "https://warcraft.wiki.gg/wiki/The_School",
                                parent_zone_id="zone-grove", instance_type="dungeon")
        basis = basis_for(run.library, metadata)
        payload = basis.research.model_dump(mode="json")
        payload["brief"]["open_questions"] = [entry_question(eid, key="inherited-cast", target="institution")]
        payload["question_routes"] = [dict(question_key="inherited-cast", phase="entries")]
        research = GuideResearchPayload.model_validate(payload)
        basis = replace(basis, brief=research.brief, research=research)
        entries = research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-instance-school"])
        assert not entries.gaps and len(entries.cast.inventory.actors) == 1
        assert role_eid not in basis.offered_evidence_ids and role_eid in entries.offered_evidence_ids
        assert entries.source_questions[0].status == "open"
        assert len(entries.source_questions) == 3
        assert entries.source_questions[0] == basis.brief.open_questions[0]
        assert entries.cast.inventory.actors[0].inclusion == "required"
        prepared = selection_phase(run, basis, entries)
        selected = prepared.selection
        assert selected.inventory_complete and selected.characters[0].initial_roles.shared == "ally"
        assert selected.characters[0].default_identity == selected.characters[0].revealed_identity
        for mutation in ("proof", "material", "unread"):
            changed = prepared.proposal.model_copy(deep=True)
            if mutation == "proof":
                changed.questions[0].evidence_ids = [role_eid]
            elif mutation == "material":
                changed.questions[0].material = False
            else:
                changed.questions[0].evidence_ids.append("unread-evidence")
            with pytest.raises(ValueError):
                finalize_selection(changed, basis=basis, entries=entries, library=run.library)
        unresolved = prepared.proposal.model_copy(deep=True)
        unresolved.questions[0].status = "open"
        unresolved.questions[0].resolution_or_null = None
        assert not finalize_selection(unresolved, basis=basis, entries=entries, library=run.library).inventory_complete
        unresolved.questions = []
        with pytest.raises(ValueError, match="retain each prior source question"):
            finalize_selection(unresolved, basis=basis, entries=entries, library=run.library)
        assert floor_errors == (["New roster questions repeat a new or protected prior key"] if changed_prior_question else [])
        assert calls == ["submit_entry_sources", "submit_roster_floor", *(["submit_roster_floor"] if changed_prior_question else []),
            "search_sources", "read_source", "submit_cast_research", "submit_guide_selection"]
        assert run.state.data["counters"]["instance-school-research"] == 6 + int(changed_prior_question)
    finally:
        run.sources.close()
