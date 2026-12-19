"""Final reconciliation gets bounded correction chances without new research."""

import json
from copy import deepcopy

import httpx
import pytest
from test_guide_research import boundary
from test_research_stage import _brief, _client, _sources

from pipeline.research.guide_models import (
    GuideBoundaryCheckPayload,
    GuideResearchPayload,
    validate_question_continuity,
)
from pipeline.research.guide_research import research_guide_basis
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import ResearchConfiguration, _prepare
from pipeline.research.wire import expand_source_records


@pytest.mark.parametrize("outcome,allowance,attempts", [
    ("valid-third", 10, 3), ("continued-failure", 10, 3), ("shared-cap", 9, 2),
])
def test_real_reconciliation_corrects_two_distinct_defects_within_shared_limits(
    tmp_path, outcome, allowance, attempts,
):
    calls = []
    reconciliations = []

    def provider(request):
        body = json.loads(request.content)
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        terminal = body["tools"][-1]["name"]
        rows = packet.get("source_records", packet.get("orientation", {}).get("units", []))
        if isinstance(rows, dict):
            rows = expand_source_records(rows)
        eid = next(row["evidence_id"] for row in rows if "green woodland" in row["text"])
        question = dict(key="earlier-purpose", question="Why was the institution founded?",
            affected_keys=["zone-grove"], material=True, next_discriminating_source_or_null=None,
            status="resolved", evidence_ids=[eid], resolution_or_null="Its original purpose is documented.")
        if terminal == "submit_boundary_check":
            payload = GuideBoundaryCheckPayload.model_validate(boundary(eid)).model_dump(mode="json")
        else:
            payload = dict(brief=_brief(eid, provisional=terminal != "submit_reconciled_research"),
                candidates=[], coverage=[], question_routes=[])
            payload["brief"]["open_questions"] = [question]
            payload = GuideResearchPayload.model_validate(payload).model_dump(mode="json")
            if terminal == "submit_reconciled_research":
                assert [tool["name"] for tool in body["tools"]] == [terminal]
                reconciliations.append(deepcopy(body))
                if len(reconciliations) == 1:
                    payload["brief"]["accounts"] *= 2  # A schema error, followed by a different semantic defect.
                elif len(reconciliations) == 2 or outcome != "valid-third":
                    payload["brief"]["open_questions"] = []
        calls.append(terminal)
        return httpx.Response(200, json={"id": f"turn-{len(calls)}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(payload), "call_id": f"call-{len(calls)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    source = _sources(tmp_path / "sources")
    client, ledger = _client(tmp_path, provider)
    config = ResearchConfiguration(publication_format="guide-v2", research_turns=allowance, initial_research_turns=1)
    run = _prepare(source, tmp_path / "run", client, ledger, "reconciliation-corrections", config, False)
    metadata = PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove")
    packet = {"subject": {"id": metadata.id}, "orientation": run.library.orientation(metadata.id, max_chars=6000),
              "representation_candidates": [{"representation_ref": "requested-zone-grove"}]}
    try:
        def research():
            return research_guide_basis(run, metadata, initial_packet=packet, depiction_key="standing",
                representation_refs=["requested-zone-grove"])

        if outcome == "valid-third":
            result = research()
            assert result.ready and result.reconciled
            assert result.brief.open_questions[0].status == "resolved"
            saved_path = run.directory / "editorial/zone-grove/guide-reconciled-research.json"
            before = len(calls)
            assert research() == result and len(calls) == before
        else:
            with pytest.raises(ValueError, match="dropped an existing source question"):
                research()
            saved_path = run.directory / "editorial/zone-grove/guide-reconciled-research-failed.json"
        assert len(reconciliations) == attempts
        assert run.state.data["counters"]["zone-grove-research"] == 1 + attempts
        assert allowance - run.state.data["counters"]["zone-grove-research"] == 6
        saved = json.loads(saved_path.read_text(encoding="utf-8"))
        feedback = [json.loads(item["output"]) for item in saved["history"] if item.get("type") == "function_call_output"]
        errors = [item["error"] for item in feedback if item.get("status") == "invalid_request"]
        assert "Duplicate brief keys" in errors[0]
        assert "earlier-purpose" in errors[1] and "resolved" in errors[1]
        if outcome != "valid-third":
            assert saved["stop_kind"] == ("phase_allowance" if outcome == "shared-cap" else "invalid_terminals")
        assert "Duplicate brief keys" in reconciliations[1]["input"][-1]["output"]
        if attempts == 3:
            assert "earlier-purpose" in reconciliations[2]["input"][-1]["output"]
    finally:
        run.sources.close()


def test_question_continuity_reports_missing_and_changed_keys_and_fields():
    raw = _brief("original")
    raw["open_questions"] = [dict(key=key, question="Original question " + key,
        affected_keys=["zone-grove"], material=True, next_discriminating_source_or_null=None,
        status="resolved", evidence_ids=["original"], resolution_or_null="Documented.") for key in ["retained", "missing"]]
    prior = GuideResearchPayload(brief=raw, candidates=[], coverage=[]).brief.open_questions
    current = deepcopy(prior[:1])
    current[0].question = "Changed question"
    current[0].affected_keys = []
    current[0].material = False
    current[0].evidence_ids = []
    with pytest.raises(ValueError) as rejected:
        validate_question_continuity(current, prior)
    message = str(rejected.value)
    assert "missing" in message and "including resolved questions" in message
    assert "retained fields=question,affected_keys,material,evidence_ids" in message
