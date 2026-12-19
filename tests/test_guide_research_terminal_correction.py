"""Last-slot research submission errors may use one unreserved correction."""

import json
from copy import deepcopy

import httpx
import pytest
from test_guide_research import boundary
from test_research_stage import _brief, _client, _sources

from pipeline.research.guide_models import GuideBoundaryCheckPayload, GuideResearchPayload
from pipeline.research.guide_research import research_guide_basis
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import ResearchConfiguration, _prepare
from pipeline.research.wire import expand_source_records


@pytest.mark.parametrize("scope", ["initial", "followup"])
@pytest.mark.parametrize("outcome", ["corrected", "persistent-invalid", "no-shared-room", "already-valid"])
def test_research_terminal_correction_is_bounded_by_shared_reserves_and_replays(tmp_path, scope, outcome):
    calls, target_requests = [], []
    allowance = (11 if scope == "initial" else 12) - int(outcome == "no-shared-room")

    def provider(request):
        body = json.loads(request.content)
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        terminal = body["tools"][-1]["name"]
        action = terminal
        rows = packet.get("source_records", packet.get("orientation", {}).get("units", []))
        rows = expand_source_records(rows) if isinstance(rows, dict) else rows
        eid = next(row["evidence_id"] for row in rows if "green woodland" in row["text"])
        followup = "independent_questions" in packet
        is_target = terminal == "submit_guide_research" and followup == (scope == "followup")
        if terminal == "submit_boundary_check":
            first_boundary = calls.count("submit_boundary_check") == 0
            payload = GuideBoundaryCheckPayload.model_validate(boundary(eid,
                disposition="revise" if scope == "followup" and first_boundary else "pass")).model_dump(mode="json")
        else:
            payload = GuideResearchPayload(brief=_brief(eid, provisional=terminal != "submit_reconciled_research"),
                candidates=[], coverage=[]).model_dump(mode="json")
            payload["brief"]["open_questions"] = [dict(key="source-scope", question="Is the source scoped to this page?",
                affected_keys=[packet["subject"]["id"]], material=False, next_discriminating_source_or_null=None,
                status="resolved", evidence_ids=[eid], resolution_or_null="The page's original account is retained.")]
            if is_target:
                target_requests.append(deepcopy(body))
                attempt = len(target_requests)
                if attempt == 1:
                    action, payload = "read_source", dict(document_id=rows[0]["document_id"], selection=None,
                        start=0, max_chars=256)
                    assert any(tool["name"] == action for tool in body["tools"])
                else:
                    assert [tool["name"] for tool in body["tools"]] == [terminal]
                    if outcome != "already-valid" and (attempt == 2 or outcome == "persistent-invalid"):
                        payload["brief"]["open_questions"][0]["affected_keys"] = ["unobserved locality"]
                    if attempt == 3:
                        assert "Unknown affected_keys references: unobserved locality" in body["input"][-1]["output"]
        calls.append(action)
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": action, "arguments": json.dumps(payload), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    config = ResearchConfiguration(publication_format="guide-v2", research_turns=allowance,
        initial_research_turns=2 if scope == "initial" else 1, targeted_research_turns=2)
    run = _prepare(source, tmp_path / "run", client, ledger, "research-terminal-correction", config, False)
    metadata = PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove")
    packet = {"subject": {"id": metadata.id}, "orientation": run.library.orientation(metadata.id, max_chars=6000),
        "representation_candidates": [{"representation_ref": "requested-zone-grove"}]}
    phase_name = "guide-research" if scope == "initial" else "guide-research-followup-1"

    def research():
        return research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
            representation_refs=["requested-zone-grove"])

    try:
        success = outcome in {"corrected", "already-valid"}
        if success:
            result = research()
            assert result.ready and result.reconciled
            assert result.brief.open_questions[0].affected_keys == [metadata.id]
            before = list(calls)
            assert research() == result and calls == before
        else:
            with pytest.raises(ValueError, match="Unknown affected_keys references: unobserved locality"):
                research()
        attempts = 3 if outcome in {"corrected", "persistent-invalid"} else 2
        assert len(target_requests) == attempts
        target_operations = [operation for operation in run.state.data["counted_operations"]["zone-grove-research"]
                             if operation.startswith("zone-grove-" + phase_name + "-")]
        assert len(target_operations) == attempts
        used = run.state.data["counters"]["zone-grove-research"]
        assert allowance - used >= 6
        if not success:
            assert allowance - used == 8  # Both reconciliation turns and all six downstream turns remain.
        saved = json.loads((run.directory / f"editorial/zone-grove/{phase_name}{'' if success else '-failed'}.json").read_text(encoding="utf-8"))
        errors = [json.loads(item["output"])["error"] for item in saved["history"]
                  if item.get("type") == "function_call_output" and json.loads(item["output"]).get("status") == "invalid_request"]
        assert len(errors) == (0 if outcome == "already-valid" else 2 if outcome == "persistent-invalid" else 1)
        assert all("Unknown affected_keys references: unobserved locality" in error for error in errors)
        if not success:
            assert saved["stop_kind"] == ("invalid_terminals" if outcome == "persistent-invalid" else "phase_allowance")
            assert saved["last_terminal"]["arguments"]["brief"]["open_questions"][0]["affected_keys"] == ["unobserved locality"]
    finally:
        run.sources.close()
