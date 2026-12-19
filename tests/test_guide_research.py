"""Original-source research and the independently reconciled authoring handoff."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_research_stage import _brief, _client, _sources

from pipeline.research.guide_models import GuideBoundaryCheckPayload, GuideResearchPayload
from pipeline.research.guide_research import (
    BOUNDARY_INSTRUCTION,
    RESEARCH_INSTRUCTION,
    _basis_blockers,
    _validate_continuity,
    _validate_reconciliation,
    guide_source_read_plan,
    original_read_ids,
    research_guide_basis,
    select_guide_sources,
)
from pipeline.research.models import BoundaryCheckPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import ResearchConfiguration, _prepare
from pipeline.research.wire import expand_source_records


def boundary(eid, *, disposition="pass", status="open"):
    return dict(entry_situation="The local institutions endure.", entry_basis_evidence_ids=[eid],
                constraints=[], safe_material_to_retain=[], findings=[], disposition=disposition,
                open_questions=[] if disposition == "pass" else [{
                    "key": "opening-proof", "question": "Does this describe the institution before the later change?",
                    "affected_keys": ["zone-grove"], "material": True,
                    "next_discriminating_source_or_null": "Original institutional account" if status == "open" else None,
                    "status": status, "evidence_ids": [eid], "resolution_or_null": None}])


def entry_question(eid, *, key="story-grouping", target="zone-grove"):
    return dict(key=key, question="Which introductory quests belong to the same local story?", affected_keys=[target],
                material=True, next_discriminating_source_or_null="Read the observed introductory quest offers and prerequisites",
                status="open", evidence_ids=[eid], resolution_or_null=None)


def routed_research(eid="original", *, phase="entries"):
    brief = _brief(eid)
    brief["open_questions"] = [entry_question(eid)]
    return GuideResearchPayload(brief=brief, candidates=[], coverage=[],
                                question_routes=[dict(question_key="story-grouping", phase=phase)])


def linked_omission_research():
    raw = routed_research().model_dump(mode="json")
    raw["brief"]["omissions"] = [dict(subject="Required card entry", reason="The original start is still unread.",
                                      essential=True, evidence_ids=["original"])]
    raw["omission_links"] = [dict(omission_subject="Required card entry", question_keys=["story-grouping"])]
    return GuideResearchPayload.model_validate(raw)


@pytest.mark.parametrize("fault", ["subject", "duplicate-link", "duplicate-subject", "question", "duplicate-question", "nonmaterial", "empty"])
def test_guide_omission_links_reject_unbound_or_nonmaterial_ownership(fault):
    raw = linked_omission_research().model_dump(mode="json")
    if fault == "subject":
        raw["omission_links"][0]["omission_subject"] = "Undeclared omission"
    elif fault == "duplicate-link":
        raw["omission_links"] *= 2
    elif fault == "duplicate-subject":
        raw["brief"]["omissions"] *= 2
    elif fault == "question":
        raw["omission_links"][0]["question_keys"] = ["undeclared"]
    elif fault == "duplicate-question":
        raw["omission_links"][0]["question_keys"] *= 2
    elif fault == "empty":
        raw["omission_links"][0]["question_keys"] = []
    else:
        raw["brief"]["open_questions"][0]["material"] = False
    with pytest.raises(ValueError):
        GuideResearchPayload.model_validate(raw)


def test_only_fully_entry_linked_essential_omissions_leave_the_basis_gate():
    payload = linked_omission_research()
    checked = BoundaryCheckPayload.model_validate(boundary("original"))
    assert _basis_blockers(payload, checked, reconciled=True) == []
    raw = payload.model_dump(mode="json")
    raw["omission_links"] = []
    assert "Essential omission in brief: Required card entry" in _basis_blockers(
        GuideResearchPayload.model_validate(raw), checked, reconciled=True)
    raw = payload.model_dump(mode="json")
    raw["brief"]["open_questions"].append(entry_question("original", key="essential-cause"))
    raw["omission_links"][0]["question_keys"].append("essential-cause")
    mixed = GuideResearchPayload.model_validate(raw)
    assert mixed.omission_phase("Required card entry") == "basis"
    assert "Essential omission in brief: Required card entry" in _basis_blockers(mixed, checked, reconciled=True)


@pytest.mark.parametrize("fault", ["drop-link", "replace-question", "drop-omission", "essential", "proof"])
def test_linked_omission_continuity_prevents_self_certified_downgrades(fault):
    prior = linked_omission_research()
    current = prior.model_copy(deep=True)
    if fault == "drop-link":
        current.omission_links = []
    elif fault == "replace-question":
        current.omission_links[0].question_keys = ["another-question"]
    elif fault == "drop-omission":
        current.brief.omissions = []
        current.omission_links = []
    elif fault == "essential":
        current.brief.omissions[0].essential = False
    else:
        current.brief.omissions[0].evidence_ids = []
    with pytest.raises(ValueError):
        _validate_continuity(current, prior)


@pytest.mark.parametrize("fault", ["drop", "essential", "proof"])
def test_unlinked_essential_omission_is_not_silently_removed_or_downgraded(fault):
    prior = linked_omission_research()
    prior.omission_links = []
    current = prior.model_copy(deep=True)
    if fault == "drop":
        current.brief.omissions = []
    elif fault == "essential":
        current.brief.omissions[0].essential = False
    else:
        current.brief.omissions[0].evidence_ids = []
    with pytest.raises(ValueError, match="Essential omission"):
        _validate_continuity(current, prior)


def test_unlinked_basis_omission_can_gain_basis_question_link_and_proven_resolution():
    raw = linked_omission_research().model_dump(mode="json")
    raw["question_routes"] = []
    links = raw.pop("omission_links")
    prior = GuideResearchPayload.model_validate(raw)
    raw["omission_links"] = links
    raw["brief"]["open_questions"][0].update(status="resolved", resolution_or_null="The original account now supplies the essential cause.")
    raw["brief"]["omissions"][0]["essential"] = False
    resolved = GuideResearchPayload.model_validate(raw)
    _validate_continuity(resolved, prior)
    assert resolved.omission_phase(resolved.brief.omissions[0].subject) == "basis"
    raw["brief"]["omissions"] = []
    raw["omission_links"] = []
    reconciled = GuideResearchPayload.model_validate(raw)
    _validate_continuity(reconciled, resolved)


def test_first_omission_link_can_clarify_already_entry_owned_work_without_dropping_obligation():
    current = linked_omission_research()
    prior = current.model_copy(deep=True)
    prior.omission_links = []
    _validate_continuity(current, prior)
    assert prior.omission_phase("Required card entry") == "basis"
    assert current.omission_phase("Required card entry") == "entries"
    assert current.brief.omissions == prior.brief.omissions and current.brief.omissions[0].essential
    assert current.brief.open_questions == prior.brief.open_questions


def test_first_omission_link_cannot_invent_entry_question_to_reclassify_core_gap():
    raw = linked_omission_research().model_dump(mode="json")
    raw["omission_links"] = []
    prior = GuideResearchPayload.model_validate(raw)
    raw["brief"]["open_questions"].append(entry_question("original", key="new-easier-question"))
    raw["question_routes"].append(dict(question_key="new-easier-question", phase="entries"))
    raw["omission_links"] = [dict(omission_subject="Required card entry", question_keys=["new-easier-question"])]
    current = GuideResearchPayload.model_validate(raw)
    with pytest.raises(ValueError, match="already entry-owned"):
        _validate_continuity(current, prior)


@pytest.mark.parametrize("routes", [
    [{"question_key": "unknown", "phase": "entries"}],
    [{"question_key": "story-grouping", "phase": "entries"}, {"question_key": "story-grouping", "phase": "basis"}],
    [{"question_key": "story-grouping", "phase": "writing"}],
])
def test_guide_question_routes_reject_unknown_duplicate_or_unsupported_phases(routes):
    payload = routed_research().model_dump(mode="json")
    payload["question_routes"] = routes
    with pytest.raises(ValueError):
        GuideResearchPayload.model_validate(payload)


def test_only_explicit_entry_questions_leave_basis_readiness_but_other_guards_stay():
    payload = routed_research()
    checked = BoundaryCheckPayload.model_validate(boundary("original"))
    original = payload.model_dump(mode="json")
    assert _basis_blockers(payload, checked, reconciled=True) == []
    assert payload.model_dump(mode="json") == original
    legacy = GuideResearchPayload.model_validate({key: value for key, value in original.items() if key != "question_routes"})
    assert legacy.question_phase("story-grouping") == "basis"
    assert "Unresolved material question: story-grouping" in _basis_blockers(legacy, checked, reconciled=True)
    payload.brief.depiction.status = "unresolved"
    raw = payload.model_dump(mode="json")
    raw["brief"]["omissions"] = [dict(subject="Essential cause", reason="Still unread", essential=True, evidence_ids=[])]
    raw["brief"]["constraints"] = [dict(key="missing-constraint", subject="Initial relationship",
        scope=dict(factions=[], representation_refs=[], qualification=None), disposition="unresolved",
        text="The opening relationship still needs proof.", material=True, evidence_ids=[], reason="Source not yet inspected.")]
    payload = GuideResearchPayload.model_validate(raw)
    assert "Reconciled depiction remains unsupported" in _basis_blockers(payload, checked, reconciled=True)
    assert "Essential omission in brief: Essential cause" in _basis_blockers(payload, checked, reconciled=True)
    assert "Unresolved material constraint: missing-constraint" in _basis_blockers(payload, checked, reconciled=True)
    assert _basis_blockers(routed_research(), checked, reconciled=False)


@pytest.mark.parametrize("mutation", ["drop", "route", "text", "scope", "material", "evidence"])
def test_followup_and_reconciliation_cannot_discard_or_reclassify_existing_questions(mutation):
    prior = routed_research()
    payload = prior.model_copy(deep=True)
    if mutation == "drop":
        payload.brief.open_questions = []
    elif mutation == "route":
        payload.question_routes = []  # An omitted route means basis, not the previous entries ownership.
    else:
        question = payload.brief.open_questions[0]
        if mutation == "text":
            question.question = "An easier unrelated question?"
        elif mutation == "scope":
            question.affected_keys = []
        elif mutation == "material":
            question.material = False
        else:
            question.evidence_ids = []
    checked = BoundaryCheckPayload.model_validate(boundary("original"))
    for validate in (lambda: _validate_continuity(payload, prior), lambda: _validate_reconciliation(payload, prior, checked)):
        with pytest.raises(ValueError):
            validate()


@pytest.mark.parametrize("first_boundary", ["pass", "revise", "blocked", "research-gap", "entry-gap", "mixed-gap", "omission-gap", "clarify-entry-omission"])
def test_actual_phases_reconcile_originals_and_obey_shared_allowances(tmp_path: Path, first_boundary: str) -> None:
    calls, checks = [], []

    def provider(request):
        body = json.loads(request.content)
        terminal = body["tools"][-1]["name"]
        packet = json.loads(body["input"][-1]["content"])
        assert packet["basis_scope"]["subject_page_id"] == "zone-grove"
        rows = packet.get("source_records", packet.get("orientation", {}).get("units", []))
        if isinstance(rows, dict):
            rows = expand_source_records(rows)
        eid = next(row["evidence_id"] for row in rows if "green woodland" in row["text"])
        calls.append((terminal, packet))
        if terminal == "submit_guide_research" and "provisional_research" in packet:
            active = packet["active_research_questions"]
            if first_boundary == "clarify-entry-omission":
                assert active == [] and packet["active_boundary_questions"] == []
                assert [item["subject"] for item in packet["essential_omissions"]] == ["Complete navigable invitations"]
            elif first_boundary in {"research-gap", "mixed-gap", "omission-gap"}:
                assert [question["key"] for question in active] == ["opening-proof"]
                assert packet["active_boundary_questions"] == []
                if first_boundary == "omission-gap":
                    assert [item["subject"] for item in packet["essential_omissions"]] == ["The institution's earlier cause"]
            else:
                assert active == []
                assert [question["key"] for question in packet["active_boundary_questions"]] == ["opening-proof"]
            assert all(question["key"] != "story-grouping" for question in active)
        if terminal == "submit_boundary_check":
            assert "AUTHOR_PROPOSED_OPENING" not in json.dumps(packet)
            assert "provisional_research" not in packet and "research_notes" not in packet
            checks.append(packet)
            if len(checks) > 1:
                assert packet["neutral_questions"] == ([] if first_boundary != "revise" else [{
                    "key": "opening-proof", "question": boundary(eid, disposition="revise")["open_questions"][0]["question"],
                    "affected_keys": ["zone-grove"], "origin": "independent_boundary", "status": "open"}])
            mode = first_boundary if len(checks) == 1 and first_boundary in {"revise", "blocked"} else "pass"
            payload = GuideBoundaryCheckPayload.model_validate(boundary(eid, disposition=mode,
                status="source_unavailable" if mode == "blocked" else "open")).model_dump(mode="json")
        else:
            brief = _brief(eid, provisional=terminal != "submit_reconciled_research")
            payload = dict(brief=brief, candidates=[], coverage=[], question_routes=[])
            if first_boundary in {"research-gap", "mixed-gap", "omission-gap"}:
                question = boundary(eid, disposition="revise")["open_questions"][0]
                if terminal == "submit_reconciled_research" or "provisional_research" in packet:
                    question.update(status="resolved", evidence_ids=[eid], resolution_or_null="The original account establishes the continuing institution.")
                elif len(calls) > 1:
                    question.update(status="resolved", evidence_ids=[eid], resolution_or_null="The original account establishes the continuing institution.")
                payload["brief"]["open_questions"] = [question]
            if first_boundary in {"entry-gap", "mixed-gap", "omission-gap", "clarify-entry-omission"}:
                question = entry_question(eid)
                payload["brief"]["open_questions"].append(question)
                payload["question_routes"] = [{"question_key": question["key"], "phase": "entries"}]
                if first_boundary in {"mixed-gap", "omission-gap"}:
                    payload["question_routes"].append({"question_key": "opening-proof", "phase": "basis"})
            if first_boundary in {"omission-gap", "clarify-entry-omission"}:
                payload["brief"]["omissions"] = [dict(subject="Complete navigable invitations", essential=True,
                    reason="Principal access, maps and final selection remain unresolved in entries.", evidence_ids=[eid])]
                payload["omission_links"] = [dict(omission_subject="Complete navigable invitations", question_keys=["story-grouping"])]
                if first_boundary == "clarify-entry-omission" and not (
                        "provisional_research" in packet or terminal == "submit_reconciled_research"):
                    payload["omission_links"] = []
                if first_boundary == "omission-gap" and payload["brief"]["open_questions"][0]["status"] != "resolved":
                    payload["brief"]["omissions"].append(dict(subject="The institution's earlier cause", essential=True,
                        reason="The public account still needs its essential explanation.", evidence_ids=[eid]))
                    payload["omission_links"].append(dict(omission_subject="The institution's earlier cause", question_keys=["opening-proof"]))
            if terminal == "submit_reconciled_research":
                assert [tool["name"] for tool in body["tools"]] == [terminal]
                assert packet["independent_boundary"]["entry_situation"] == brief["depiction"]["local_situation"]
            payload = GuideResearchPayload.model_validate(payload).model_dump(mode="json")
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(payload), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    run = _prepare(source, tmp_path / "run", client, ledger, "guide-basis", ResearchConfiguration(publication_format="guide-v2"), False)
    orientation = run.library.orientation("zone-grove", max_chars=6000)
    metadata = PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove")
    packet = {"subject": {"id": metadata.id}, "orientation": orientation,
              "representation_candidates": [{"representation_ref": "requested-zone-grove"}]}
    try:
        result = research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
                                      representation_refs=["requested-zone-grove"])
        assert result.ready == (first_boundary != "blocked")
        assert result.offered_evidence_ids and result.offered_documents
        assert all(path.startswith("editorial/zone-grove/") for path in result.phase_paths)
        if result.ready:
            assert result.reconciled and result.brief.depiction.local_situation == "The local institutions endure."
            assert "AUTHOR_PROPOSED_OPENING" not in result.brief.model_dump_json()
            assert result.source_packet["source_records"]
            assert len(calls) == (5 if first_boundary in {"revise", "research-gap", "mixed-gap", "omission-gap", "clarify-entry-omission"} else 3)
            if first_boundary in {"entry-gap", "mixed-gap", "omission-gap", "clarify-entry-omission"}:
                retained = result.research.questions_for_phase("entries")[0]
                assert retained.model_dump(mode="json") == entry_question(retained.evidence_ids[0])
                assert all(retained.key not in [item["key"] for item in check.get("neutral_questions", [])] for check in checks)
                if first_boundary in {"omission-gap", "clarify-entry-omission"}:
                    assert result.brief.omissions[0].essential and result.research.omission_phase(result.brief.omissions[0].subject) == "entries"
        else:
            assert not result.reconciled and "Independent boundary: blocked" in result.blockers
            assert len(calls) == 2
        counters = run.state.data["counters"]
        assert counters["zone-grove-research"] == (3 if first_boundary in {"revise", "research-gap", "mixed-gap", "omission-gap", "clarify-entry-omission"} else (1 if first_boundary == "blocked" else 2))
        assert not any("guide" in key for key in counters)
        if first_boundary in {"revise", "research-gap", "mixed-gap", "omission-gap", "clarify-entry-omission"}:
            assert counters["zone-grove-revisits"] == 1
        count_before = len(calls)
        replay = research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
                                     representation_refs=["requested-zone-grove"])
        assert replay == result and len(calls) == count_before
    finally:
        run.sources.close()


def test_original_read_plan_keeps_quest_fields_and_coherent_accounts_separate() -> None:
    library = SimpleNamespace(documents={"quest": {"field_inventory": {"items": [{"group": "Questbox", "name": "start"}]}},
                                         "roster": {"field_inventory": {"items": []}}})
    plan = guide_source_read_plan(library, ["quest", "roster", "quest"], read_chars=1000)
    assert [item.name for item in plan] == ["inspect_quest_fields", "inspect_story_structure", "inspect_story_structure"]
    assert all(item.arguments["max_chars"] == 1000 for item in plan)
    assert plan[0].arguments["limit"] == 20
    with pytest.raises(KeyError):
        guide_source_read_plan(library, ["unacquired"])
    with pytest.raises(ValueError, match="ceiling"):
        guide_source_read_plan(library, ["quest"], read_chars=6001)
    assert original_read_ids([{"units": [{"evidence_id": "original"}], "observed_links": [{"evidence_id": "lead"}]}]) == {"original"}


def test_select_originals_does_not_remove_mixed_public_history_and_future(tmp_path: Path) -> None:
    from test_guide_inventory import containing, source

    library, reads = source(tmp_path)
    row = containing(reads, "Old Warden")
    ids = {row["evidence_id"]}
    packet = select_guide_sources(library, offered_evidence_ids=ids, required_evidence_ids=ids, max_chars=1)
    records = expand_source_records(packet["source_records"])
    assert any(record["text"] == row["text"] for record in records)
    assert packet["source_selection"]["mandatory_overflow"]
    with pytest.raises(ValueError, match="unread"):
        select_guide_sources(library, offered_evidence_ids=[], required_evidence_ids=ids)


def test_reconciliation_cannot_drop_protected_constraint_or_checked_opening_proof() -> None:
    original = GuideResearchPayload(brief=_brief("original"), candidates=[], coverage=[])
    checked = BoundaryCheckPayload.model_validate(boundary("independent"))
    with pytest.raises(ValueError, match="entry basis"):
        _validate_reconciliation(original, original, checked)
    protected = dict(key="later-fate", subject="The institution", scope={"factions": [], "representation_refs": [], "qualification": None},
                     disposition="protected", text="Its later fate is unknown at entry.", material=True,
                     evidence_ids=["original"], reason="The original sequence establishes this later event.")
    checked = BoundaryCheckPayload.model_validate({**boundary("original"), "constraints": [protected]})
    with pytest.raises(ValueError, match="protected constraint"):
        _validate_reconciliation(original, original, checked)
    corrected = original.model_copy(deep=True)
    corrected.brief.constraints = [checked.constraints[0].model_copy(deep=True)]
    _validate_reconciliation(corrected, original, checked)
    later_opening = deepcopy(corrected)
    later_opening.brief.depiction.local_situation = "The institution has fallen after the later revolt."
    with pytest.raises(ValueError, match="checked local opening"):
        _validate_reconciliation(later_opening, original, checked)
    downgraded = deepcopy(corrected)
    downgraded.brief.constraints[0].material = False
    with pytest.raises(ValueError, match="protected constraint"):
        _validate_reconciliation(downgraded, original, checked)
    substituted = deepcopy(corrected)
    substituted.brief.constraints[0].text = "A different later event is protected."
    with pytest.raises(ValueError, match="protected constraint"):
        _validate_reconciliation(substituted, original, checked)


@pytest.mark.parametrize("continuity_defect", ["drop-question", "change-phase"])
def test_reconciliation_reports_continuity_constraints_and_opening_defects_together(
    continuity_defect,
) -> None:
    prior = routed_research()
    constraint = dict(
        key="public-cause", subject="The institution",
        scope={"factions": [], "representation_refs": [], "qualification": None},
        disposition="established", text="Its public prior cause must survive.", material=True,
        evidence_ids=["independent"], reason="The original account establishes the cause.",
    )
    protected = {**constraint, "key": "protected-detail", "disposition": "protected", "material": False,
                 "text": "The later detail is protected."}
    checked = BoundaryCheckPayload.model_validate({
        **boundary("independent"), "constraints": [constraint, protected],
    })
    payload = prior.model_copy(deep=True)
    if continuity_defect == "drop-question":
        payload.brief.open_questions = []
        payload.question_routes = []
        continuity_message = "dropped an existing source question"
    else:
        payload.question_routes = []
        continuity_message = "cannot change research phase"
    payload.brief.constraints = [checked.constraints[0].model_copy(deep=True)]
    payload.brief.constraints[0].text = "A paraphrased cause."
    payload.brief.depiction.local_situation = "A paraphrased opening."
    originals = [item.model_dump(mode="json") for item in (payload, prior, checked)]

    with pytest.raises(ValueError) as rejected:
        _validate_reconciliation(payload, prior, checked)

    message = str(rejected.value)
    assert continuity_message in message
    assert "material/protected constraint: public-cause" in message
    assert "material/protected constraint: protected-detail" in message
    assert "retain the independent original entry basis" in message
    assert "retain the exact independently checked local opening" in message
    assert message.index("entry basis") < message.index("material/protected constraint")
    assert message.index("checked local opening") < message.index("material/protected constraint")
    assert [item.model_dump(mode="json") for item in (payload, prior, checked)] == originals


def test_research_instructions_distinguish_adaptive_themes_and_unread_sources() -> None:
    assert "culture, ecology" in RESEARCH_INSTRUCTION and "fixed story count" in RESEARCH_INSTRUCTION
    assert "actual failed attempt" in RESEARCH_INSTRUCTION and "accessible" in BOUNDARY_INSTRUCTION
    assert "later outcomes" in BOUNDARY_INSTRUCTION


def test_candidate_only_repair_freezes_brief_coverage_subject_and_required_obligation():
    from test_guide_inventory import brief

    from pipeline.research.guide_models import CandidateRepairPayload, GuideCandidate
    from pipeline.research.guide_research import apply_candidate_repair
    from pipeline.research.runtime import digest

    item = GuideCandidate.model_validate(dict(key="site", kind="landmark", observed_name="A city",
        identity_evidence_ids=["read"], type_description="City", type_evidence_ids=["read"],
        local_relation="In region", local_relation_evidence_ids=["read"], required=True,
        required_evidence_ids=["read"], scope=dict(depiction_key="standing", representation_refs=[],
            applicability="current", evidence_ids=["read"], qualification=None),
        identity_qualifier="Unsupported", qualifier_evidence_ids=["read"]))
    base = GuideResearchPayload(brief=brief(), candidates=[item], coverage=[])
    base.brief.open_questions = routed_research().brief.open_questions
    base.question_routes = routed_research().question_routes
    base.brief.omissions = linked_omission_research().brief.omissions
    base.omission_links = linked_omission_research().omission_links
    fixed = item.model_copy(update={"identity_qualifier": None, "qualifier_evidence_ids": []})
    patch = CandidateRepairPayload(base_sha256=digest(base.model_dump(mode="json")), replacement_candidates=[fixed])
    result = apply_candidate_repair(base, patch, ["site"])
    assert result.brief == base.brief and result.coverage == base.coverage
    assert result.question_routes == base.question_routes
    assert result.omission_links == base.omission_links
    assert base.candidates[0].identity_qualifier == "Unsupported"
    for change in ({"required": False}, {"required_evidence_ids": ["other"]},
                   {"observed_name": "Another place"}, {"kind": "story"}):
        altered = patch.model_copy(update={"replacement_candidates": [fixed.model_copy(update=change)]})
        with pytest.raises(ValueError):
            apply_candidate_repair(base, altered, ["site"])
    with pytest.raises(ValueError, match="exactly"):
        apply_candidate_repair(base, patch.model_copy(update={"replacement_candidates": []}), ["site"])
    with pytest.raises(ValueError, match="bind"):
        apply_candidate_repair(base, patch.model_copy(update={"base_sha256": "0" * 64}), ["site"])
    quoted = base.model_copy(update={"candidates": [item.model_copy(update={"observed_name": "A city’s memorial"})]})
    straight = fixed.model_copy(update={"observed_name": "A city's memorial"})
    punctuation = CandidateRepairPayload(base_sha256=digest(quoted.model_dump(mode="json")), replacement_candidates=[straight])
    assert apply_candidate_repair(quoted, punctuation, ["site"]).candidates[0].observed_name == "A city's memorial"


def test_real_phase_candidate_repair_is_source_free_bounded_and_replays_without_calls(tmp_path: Path):
    calls = []
    frozen = {}
    from pipeline.research.guide_models import GuideCandidate

    def provider(request):
        body = json.loads(request.content)
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        terminal = body["tools"][-1]["name"]
        rows = packet.get("source_records", packet.get("orientation", {}).get("units", []))
        if isinstance(rows, dict):
            rows = expand_source_records(rows)
        eid = next(row["evidence_id"] for row in rows if "green woodland" in row["text"])
        name = terminal
        if terminal == "submit_guide_research" and len(calls) == 0:
            name, payload = "search_sources", {"query": "Carried", "limit": 2}
        elif terminal == "submit_guide_research" and len(calls) == 1:
            result = json.loads(body["input"][-1]["output"])
            name, payload = "read_source", dict(document_id=result["results"][0]["document_id"],
                selection=None, start=0, max_chars=500)
        elif terminal == "submit_candidate_repair":
            assert len(body["tools"]) == 1
            assert "brief" not in packet and "provisional_research" not in packet
            candidate = deepcopy(packet["rejected_candidates"][0])
            candidate.update(identity_qualifier=None, qualifier_evidence_ids=[])
            payload = dict(base_sha256=packet["base_sha256"], replacement_candidates=[candidate])
        elif terminal == "submit_boundary_check":
            payload = GuideBoundaryCheckPayload.model_validate(boundary(eid)).model_dump(mode="json")
        else:
            item = dict(key="woodland", kind="landmark", observed_name="The Grove",
                identity_evidence_ids=[eid], type_description="Woodland", type_evidence_ids=[eid],
                local_relation="The region itself", local_relation_evidence_ids=[eid],
                scope=dict(depiction_key="standing", representation_refs=["requested-zone-grove"],
                    applicability="current", evidence_ids=[eid], qualification=None),
                required=True, required_evidence_ids=[eid])
            if terminal == "submit_guide_research":
                item.update(identity_qualifier="Invented exact qualifier", qualifier_evidence_ids=[eid])
            payload = dict(brief=_brief(eid), candidates=[GuideCandidate.model_validate(item).model_dump(mode="json")], coverage=[], question_routes=[])
            payload = GuideResearchPayload.model_validate(payload).model_dump(mode="json")
            frozen["brief"] = deepcopy(payload["brief"])
        calls.append(name)
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": name, "arguments": json.dumps(payload), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    run = _prepare(source, tmp_path / "run", client, ledger, "guide-repair", ResearchConfiguration(publication_format="guide-v2"), False)
    packet = {"subject": {"id": "zone-grove"}, "orientation": run.library.orientation("zone-grove", max_chars=6000),
              "representation_candidates": [{"representation_ref": "requested-zone-grove"}]}
    metadata = PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove")
    try:
        result = research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
                                      representation_refs=["requested-zone-grove"])
        assert result.ready and result.brief.model_dump(mode="json") == frozen["brief"]
        assert calls == ["search_sources", "read_source", "submit_guide_research", "submit_guide_research", "submit_candidate_repair",
                         "submit_boundary_check", "submit_reconciled_research"]
        assert run.state.data["counters"]["zone-grove-research"] == 6
        assert any("effective" in path for path in result.phase_paths)
        from pipeline.research.guide_delivery import (
            original_delivery_receipt,
            phase_original_records,
        )
        from pipeline.research.guide_research import (
            candidate_repair_input_history,
            verify_candidate_repair_derivation,
        )
        from pipeline.research.runtime import digest

        effective_path = next(path for path in result.phase_paths if "effective" in path)
        effective = json.loads((run.directory / effective_path).read_bytes())
        failed = json.loads((run.directory / effective["failed_artifact"]).read_bytes())
        patch = json.loads((run.directory / effective["repair_artifact"]).read_bytes())
        assembled, actual = verify_candidate_repair_derivation(effective, failed, patch,
            failed_delivery_history=candidate_repair_input_history(failed, failed=True),
            repair_delivery_history=candidate_repair_input_history(patch, failed=False))
        assert assembled.model_dump(mode="json") == effective["payload"]
        assert effective["original_delivery"] == original_delivery_receipt(actual)
        assert effective["payload"] != patch["payload"]  # Host result is not native repair wire.
        # A separately prepared output after the rejected terminal was never
        # shown to that model. Preserve it in the failed record, not permission.
        tail = {"evidence_id": "ev-unoffered-tail", "document_id": "doc-tail", "text": "Prepared but never delivered."}
        tailed = deepcopy(failed)
        tailed["history"].append({"type": "function_call_output", "call_id": "unoffered-tail",
                                  "output": json.dumps({"units": [tail]})})
        tailed["offered_evidence_ids"].append(tail["evidence_id"])
        derived = deepcopy(effective)
        derived["failed_sha256"] = digest(tailed)
        _, without_tail = verify_candidate_repair_derivation(derived, tailed, patch)
        assert tail["evidence_id"] not in without_tail
        with pytest.raises(ValueError, match="actual native input prefix"):
            verify_candidate_repair_derivation(derived, tailed, patch, failed_delivery_history=tailed["history"])
        promoted = deepcopy(derived)
        promoted["original_delivery"] = original_delivery_receipt({**without_tail, tail["evidence_id"]: tail})
        with pytest.raises(ValueError, match="actual-original delivery changed"):
            verify_candidate_repair_derivation(promoted, tailed, patch)
        legacy = deepcopy(effective)
        del legacy["original_delivery"]
        legacy["history"] = failed["history"] + patch["history"]
        historic, _ = verify_candidate_repair_derivation(legacy, failed, patch)
        assert historic == assembled  # Historical no-receipt byte/history domain stays readable.
        count = len(calls)
        used = run.state.data["counters"]["zone-grove-research"]
        for index in range(run.state.data["limits"]["zone-grove-research"] - used):
            run.state.consume("zone-grove-research", f"later-section-work-{index}")
        again = research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
                                     representation_refs=["requested-zone-grove"])
        assert again == result and len(calls) == count
        run.sources.close()
        resumed = _prepare(source, tmp_path / "run", client, ledger, "guide-repair",
                            ResearchConfiguration(publication_format="guide-v2"), True)
        try:
            resumed_packet = {**packet, "orientation": resumed.library.orientation("zone-grove", max_chars=6000)}
            recovered = research_guide_basis(resumed, metadata, initial_packet=resumed_packet, depiction_key="standing",
                                            representation_refs=["requested-zone-grove"])
            assert recovered == result and len(calls) == count
            from pipeline.research.guide_research import _research_phase

            # Completed replay exposes the derived actual records, not restored
            # journal/cache membership, and rechecks the consumer's source bytes.
            replayed = _research_phase(resumed, "zone-grove", "guide-research", "zone-grove-research",
                RESEARCH_INSTRUCTION, json.loads(failed["history"][0]["content"]), terminal="submit_guide_research",
                max_turns=1, semantic_validator=lambda *_: None)
            assert phase_original_records(replayed) == actual
            first_id = next(iter(actual))
            resumed.library._records[first_id]["text"] += " Changed retained original."
            with pytest.raises(ValueError, match="differs from its source reader"):
                _research_phase(resumed, "zone-grove", "guide-research", "zone-grove-research", RESEARCH_INSTRUCTION,
                    json.loads(failed["history"][0]["content"]), terminal="submit_guide_research",
                    max_turns=1, semantic_validator=lambda *_: None)
        finally:
            resumed.sources.close()
    finally:
        run.sources.close()


@pytest.mark.parametrize("stop", ["Unknown native execution outcome", "Original research deadline reached",
                                  "Campaign token allowance reached", "Frozen code/schema changed"])
def test_candidate_repair_never_recovers_execution_integrity_or_budget_stops(stop, tmp_path):
    from pipeline.research.guide_research import _research_phase
    from pipeline.research.runtime import ResearchRuntimeError

    def fail(*args, **kwargs):
        raise ResearchRuntimeError(stop)

    run = SimpleNamespace(phase=fail, directory=tmp_path)
    with pytest.raises(ResearchRuntimeError, match=stop):
        _research_phase(run, "zone-grove", "research", "zone-grove-research", "Research", {},
                        terminal="submit_guide_research", max_turns=4, semantic_validator=lambda *args: None)
