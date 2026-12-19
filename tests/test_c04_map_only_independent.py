"""A map-only return keeps its real native story owner and every other decision."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest
from story_reconciliation_fixture import (
    MappedPairRunner,
    correction_request,
    mapped_pair,
    original_records,
)
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding

from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV2
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_corrections import execute_guide_correction
from pipeline.research.runtime import canonical_bytes, digest


class MapOnlyRunner(MappedPairRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal in {"submit_entry_sources", "submit_story_decisions"}:
            pytest.fail("Map-only correction revisited a protected source or story owner")
        packet, _, _ = original_records(prompt)
        protocol = packet.get("proposal_protocol", {})
        if terminal == "submit_guide_selection" and protocol:
            self.calls.append(terminal)
            return {"name": terminal, "arguments": {
                "decision_context_sha256": protocol["decision_context_sha256"],
                "base_revision_sha256": protocol["base_revision_sha256"], "question_updates": [],
                "coverage_updates": protocol["affected_coverage"], "reconsideration_requests": []}}
        return super().response(prompt)


def exact_files(directory):
    return {p.relative_to(directory).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*") if p.is_file()}


def map_only_case(tmp_path, monkeypatch, template):
    import guide_catalog_fixture

    original_config = guide_catalog_fixture.ResearchConfiguration

    def two_review_rounds(**kwargs):
        # This genuine original allocation must cover its own seven reviews
        # and the child's full seven reviews after lifetime accounting.
        return original_config(**{**kwargs, "review_turns": 16})

    monkeypatch.setattr(guide_catalog_fixture, "ResearchConfiguration", two_review_rounds)
    parent = mapped_pair(tmp_path / "ordinary", monkeypatch)
    assert parent.report["complete"], parent.report
    parent.ledger.close_run(parent.directory.name, status="complete")
    f = correction_request(tmp_path, monkeypatch, parent, template)
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation

    campaign_path = f.campaign / (f.request.execution.campaign_id + ".json")
    f.initial_allocation = shared_original_correction_allocation(f.loaded.owner_inputs, f.request, campaign_path)
    route = sorted(f.loaded.entries.map_resolutions)[0]
    allowed = {(route, "map_resolutions"), (f.loaded.page_id, "gaps")}
    affected = tuple(sorted({key for key, _ in allowed}))
    map_proofs = tuple(f.loaded.entries.map_resolutions[route].evidence_ids)
    maps_role = next(row for row in f.loaded.artifact_roles if row.role == "maps")

    def authorize(name, value):
        return save_binding(f.path.parent, name, value).model_copy(update={"root_id": "authorization"})

    justification = f.request.justification.model_copy(update={"target_keys": affected,
        "original_evidence_ids": map_proofs, "original_artifacts": maps_role.artifacts,
        "explanation": "Requalify only the existing canonical principal-route map; preserve its quest account, initial offer and other decisions."})
    adjudication = f.request.adjudication.model_copy(update={"target_keys": affected,
        "justification_sha256": digest(justification.model_dump(mode="json")), "original_evidence_ids": map_proofs})
    raw = f.request.model_dump(mode="json", exclude={"authoring_policy", "authoring_approval", "failed_authoring_candidate"})
    raw["execution"]["configuration"].update(f.initial_allocation["remaining"])
    raw.update(schema_version="guide_correction_request.v2", kind="missing_entry", affected_keys=list(affected),
        allowed_mutations=[{"target_key": key, "field_name": field} for key, field in sorted(allowed)],
        preserved_records=[{"target_key": key, "field_name": field, "canonical_sha256": value}
            for (key, field), value in sorted(f.snapshot.record_hashes.items()) if (key, field) not in allowed],
        justification=justification.model_dump(mode="json"), adjudication=adjudication.model_dump(mode="json"),
        justification_artifact=authorize("map-justification.json", justification.model_dump(mode="json")).model_dump(mode="json"),
        adjudication_artifact=authorize("map-adjudication.json", adjudication.model_dump(mode="json")).model_dump(mode="json"))
    request = GuideCorrectionRequestV2.model_validate_json(canonical_bytes(raw))
    f.request, f.route = request, route
    f.path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    return f


def test_native_map_only_return_skips_story_discovery_and_cold_loads_exact_inheritance(tmp_path, monkeypatch, correction):
    from pipeline.ai import codex_research_client
    from pipeline.research.guide_correction_contracts import GuideCorrectionMutation
    from pipeline.research.guide_correction_entries import is_map_only_entry_correction

    f = map_only_case(tmp_path, monkeypatch, correction[0])
    parent, request, route = f.parent, f.request, f.route
    assert is_map_only_entry_correction(f.loaded, request)
    for fields in (
        [(f.loaded.page_id, "gaps")],
        [("unobserved-route", "map_resolutions")],
        [(route, "map_resolutions"), (f.loaded.page_id, "questions")],
        [(route, "map_resolutions"), ("relief", "member_quest_keys")],
        [(route, "map_resolutions"), (f.loaded.page_id, "research_notes")],
    ):
        wider = request.model_copy(update={"allowed_mutations": tuple(
            GuideCorrectionMutation(target_key=key, field_name=field) for key, field in fields)})
        assert not is_map_only_entry_correction(f.loaded, wider)
    assert not is_map_only_entry_correction(f.loaded, request.model_copy(update={"kind": "source_universe_growth"}))
    f.path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    runner = MapOnlyRunner()
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    before_files = exact_files(parent.directory)
    old_operations = json.loads((f.campaign / (request.execution.campaign_id + ".json")).read_bytes())["operations"]
    result = execute_guide_correction(f.path, parent.directory, tmp_path / "dispatch-seed", settings=f.settings,
        campaign_root=f.campaign)
    assert result.report["complete"], result.report
    assert json.loads((f.child / "runtime-state.json").read_bytes())["limits"] == f.initial_allocation["remaining_role_limits"]
    assert json.loads((f.child / "run-manifest.json").read_bytes())["frozen"]["guide_shared_original_allocation"] == f.initial_allocation
    assert runner.calls[0] == "submit_entry_maps"
    assert runner.calls.count("submit_entry_maps") == 1
    first_packet = json.loads(runner.dispatches[0]["prompt"]["conversation"][0]["content"])
    assert first_packet["retained_map_proposals"] == {
        route: f.loaded.map_proposals[route].model_dump(mode="json")}
    assert "not current approvals" in first_packet["retained_map_instruction"]
    assert not {"submit_entry_sources", "submit_story_decisions", "submit_guide_research", "submit_roster_floor",
                "submit_cast_research", "submit_guide_plan", "submit_guide_draft"} & set(runner.calls)
    assert runner.calls.count("submit_guide_source_review") == 1
    assert runner.calls.count("submit_guide_reader_review") == 6
    cold = load_parent_inputs(f.child, f.loaded.page_id, seed_root=tmp_path / "cold-map-seed")
    old, new = f.loaded.entries, cold.entries
    assert old.story_decisions == new.story_decisions
    assert old.quests == new.quests
    assert old.source_questions == new.source_questions
    assert old.entry_scope_applications == new.entry_scope_applications
    assert old.candidate_inventory == new.candidate_inventory
    assert old.cast == new.cast
    assert {key: value for key, value in new.map_resolutions.items() if key != route} == {
        key: value for key, value in old.map_resolutions.items() if key != route}
    old_producers = f.loaded.owner_inputs.provenance.producers
    new_producers = cold.owner_inputs.provenance.producers
    assert old_producers.basis_root_id == new_producers.basis_root_id
    assert {key: value for key, value in new_producers.maps.items() if key != route} == {
        key: value for key, value in old_producers.maps.items() if key != route}
    assert new_producers.maps[route] != old_producers.maps[route]
    assert cold.prepared_draft.page == f.loaded.prepared_draft.page
    # Accounting registration requires this genuine sealed owner. It does not
    # create a model run or claim to admit this diagnostic as a source owner.
    from pipeline.research.guide_entry_prefix_service import record_saved_replan_accounting
    from pipeline.research.stage import _code_fingerprints

    preflight = {"schema_version": "saved_source_replan_preflight.v1", "parent": str(f.child.resolve()),
        "parent_manifest": cold.parent_manifest.model_dump(mode="json"), "allocation_root": str(parent.directory.resolve()),
        "allocation_manifest": f.loaded.parent_manifest.model_dump(mode="json"), "campaign_path": str((f.campaign / (request.execution.campaign_id + ".json")).resolve()),
        "page_id": cold.page_id, "run_id": "accounting-only-unexecuted-diagnostic", "output": str(tmp_path / "accounting-only-unexecuted-diagnostic"),
        "configuration": request.execution.configuration, "owner_snapshot_sha256": cold.owner_inputs.snapshot_sha256,
        "selection_sha256": digest(cold.selection.model_dump(mode="json")), "helper_hashes": {"test.py": sha256(Path(__file__).read_bytes()).hexdigest()},
        "active_code": _code_fingerprints(), "normal_discovery_run": False, "initial_research_rerun": False,
        "normal_outer_continuation_claimed": False, "publication_approval": False, "retained_basis_entries_selection": True}
    execution = {"preflight_sha256": digest(preflight), "helper_hashes": preflight["helper_hashes"],
        "absolute_deadline_unix": request.execution.absolute_deadline_unix,
        "profile": {"code_sha256": digest(preflight["active_code"])}}
    review = {"approved": True, "preflight_sha256": digest(preflight)}
    campaign = f.campaign / (request.execution.campaign_id + ".json")
    before_registration = campaign.read_bytes()
    registered = record_saved_replan_accounting(campaign, preflight=preflight, execution=execution,
        independent_review=review, owner_inputs=cold.owner_inputs)
    assert registered["schema_version"] == "saved_source_replan_accounting_claim.v1"
    assert registered == record_saved_replan_accounting(campaign, preflight=preflight, execution=execution,
        independent_review=review, owner_inputs=cold.owner_inputs)
    with pytest.raises(ValueError, match="qualified retained owner"):
        record_saved_replan_accounting(campaign, preflight=preflight, execution=execution,
            independent_review=review, owner_inputs=None)
    with pytest.raises(ValueError, match="changed its retained owner"):
        record_saved_replan_accounting(campaign, preflight={**preflight, "owner_snapshot_sha256": "0" * 64},
            execution=execution, independent_review=review, owner_inputs=cold.owner_inputs)
    assert campaign.read_bytes() == before_registration
    assert exact_files(parent.directory) == before_files
    ledger = json.loads((f.campaign / (request.execution.campaign_id + ".json")).read_bytes())
    assert all(ledger["operations"][key] == value for key, value in old_operations.items())
