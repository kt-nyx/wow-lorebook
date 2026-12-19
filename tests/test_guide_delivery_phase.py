"""The new guide rule is explicit; old offered fields remain historical data."""

import json
from hashlib import sha256

import httpx
import pytest
from test_research_stage import _client, _sources

from pipeline.research.guide_delivery import original_delivery_receipt, phase_original_ids
from pipeline.research.models import EditorialModel
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _prepare


class CitationPayload(EditorialModel):
    evidence_ids: list[str]


@pytest.mark.parametrize("interrupt", [False, True])
def test_new_phase_actual_citations_restart_and_historical_raw_compatibility(tmp_path, interrupt):
    requests = []
    real_id = metadata_id = None

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        cited = metadata_id if len(requests) == 1 else real_id
        return httpx.Response(200, json={"id": f"turn-{len(requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": "submit_citation", "call_id": f"call-{len(requests)}",
                        "arguments": json.dumps({"evidence_ids": [cited]})}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "source"), tmp_path / "run", client, ledger, "literal-guide",
                   ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        rows = run.library.orientation("zone-grove", max_chars=6000)["units"]
        assert len(rows) >= 2
        actual, metadata = rows[:2]
        real_id, metadata_id = actual["evidence_id"], metadata["evidence_id"]
        row = {key: value for key, value in actual.items() if key != "pointer"}
        packet = {"source_records": [row], "candidate_inventory": {"source_evidence": [
            {"evidence_id": metadata_id, "document_id": metadata["document_id"]}]}}

        def phase():
            return run.phase("zone-grove", "literal", "zone-grove-research", CitationPayload,
                "Cite an actual original.", packet, terminal="submit_citation", max_turns=3, source_tools=False)

        if interrupt:
            real_turn = client.perform_model_turn
            attempts = 0

            def interrupted(body, **options):
                nonlocal attempts
                attempts += 1
                if attempts == 2:
                    raise RuntimeError("interrupt before correction dispatch")
                return real_turn(body, **options)

            client.perform_model_turn = interrupted
            with pytest.raises(RuntimeError, match="before correction dispatch"):
                phase()
        result = phase()
        assert len(requests) == 2
        assert "Unknown evidence IDs" in requests[1]["input"][-1]["output"]
        assert result.offered == phase_original_ids(result) == {real_id}
        path = run.directory / result.artifact_path
        saved = json.loads(path.read_bytes())
        assert saved["offered_evidence_ids"] == sorted([real_id, metadata_id])
        assert saved["original_delivery"] == original_delivery_receipt({real_id: row})
        assert phase().payload == result.payload and len(requests) == 2

        def fixture_artifact(value):
            raw = canonical_bytes(value) + b"\n"
            path.write_bytes(raw)
            run.manifest["artifacts"][result.artifact_path] = sha256(raw).hexdigest()
            (run.directory / "run-manifest.json").write_bytes(canonical_bytes(run.manifest))

        saved["original_delivery"]["records_sha256"] = "0" * 64
        fixture_artifact(saved)
        with pytest.raises(ResearchRuntimeError, match="actual-original delivery changed"):
            phase()

        # An authentic old artifact has no new-policy receipt. Its old permission
        # field stays readable, while new consumers can obtain actual literals.
        del saved["original_delivery"]
        fixture_artifact(saved)
        with pytest.raises(ResearchRuntimeError, match="omitted its actual-original delivery receipt"):
            phase()
        del run.manifest["frozen"]["guide_original_delivery_policy"]
        run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
        fixture_artifact(saved)
        historical = phase()
        assert historical.offered == {real_id, metadata_id}
        assert phase_original_ids(historical) == {real_id}
        assert len(requests) == 2
    finally:
        run.sources.close()


@pytest.mark.parametrize("literal_tool_result", [True, False])
def test_source_outputs_grant_only_actual_originals_and_preserve_handles(tmp_path, monkeypatch, literal_tool_result):
    requests, source_permissions = [], []
    first = second = None

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            name = "read_source"
            args = {"document_id": second["document_id"], "selection": None, "start": 0, "max_chars": 1000}
        else:
            name = "submit_citation"
            target = second if literal_tool_result or len(requests) == 2 else first
            args = {"evidence_ids": [target["evidence_id"]]}
        return httpx.Response(200, json={"id": f"turn-{len(requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": name, "call_id": f"call-{len(requests)}",
                        "arguments": json.dumps(args)}], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "source"), tmp_path / "run", client, ledger, "literal-tool",
                   ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        first, second = [{k: v for k, v in row.items() if k != "pointer"}
                         for row in run.library.orientation("zone-grove", max_chars=6000)["units"][:2]]
        packet = {"source_records": [first], "known_document": {"document_id": second["document_id"]},
                  "candidate_inventory": {"evidence_id": second["evidence_id"], "key": "semantic-target"}}

        def source_tool(name, args, docs, refs, **options):
            assert name == "read_source" and second["document_id"] in docs and "semantic-target" in refs
            source_permissions.append(set(options["offered_evidence_ids"]))
            return ({"units": [second]} if literal_tool_result else
                    {"status": "accepted", "binding": {"evidence_id": second["evidence_id"]}})

        monkeypatch.setattr(run, "source_tool", source_tool)

        def phase():
            return run.phase("zone-grove", "tool", "zone-grove-research", CitationPayload, "Read and cite.",
                packet, terminal="submit_citation", max_turns=4, source_tools=True)

        result = phase()
        expected = {first["evidence_id"], *([second["evidence_id"]] if literal_tool_result else [])}
        assert result.offered == phase_original_ids(result) == expected
        assert source_permissions == [{first["evidence_id"]}]
        calls = len(requests)
        assert calls == (2 if literal_tool_result else 3)
        assert phase().payload == result.payload and len(requests) == calls
        assert source_permissions[-1] == {first["evidence_id"]}
    finally:
        run.sources.close()
