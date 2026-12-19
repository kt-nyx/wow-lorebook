"""An unread verified search hit remains a reading lead across fresh roles."""

import json
from pathlib import Path
from typing import Any

import httpx
from research_fakes import ScriptedCodex
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_stage import _Provider, _sources

from pipeline.common.io import read_json
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.stage import ResearchConfiguration, _offered, run_research_preview
from pipeline.research.wire import expand_source_records


class HandoffProvider(_Provider):
    def __init__(self) -> None:
        super().__init__()
        self.author_searched = False
        self.discovered_doc: str | None = None
        self.editor_read = False
        self.editor_initial_packet: dict[str, Any] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        packet = json.loads(
            next(item["content"] for item in reversed(body["input"]) if item.get("role") == "user")
        )
        terminal = body["tools"][-1]["name"]
        if packet["subject"]["id"] == "zone-grove" and terminal == "submit_notes":
            if not self.author_searched:
                self.author_searched = True
                self.requests.append(body)
                return self._response(
                    "search_sources", {"query": "Carried original source observation", "limit": 1}
                )
            if self.discovered_doc is None:
                previous = next(
                    json.loads(item["output"])
                    for item in reversed(body["input"])
                    if item.get("type") == "function_call_output"
                )
                self.discovered_doc = previous["results"][0]["document_id"]
                assert "units" not in previous  # The author never reads this result.
        if (
            packet["subject"]["id"] == "zone-grove"
            and terminal == "submit_review"
            and not self.editor_read
        ):
            self.editor_read = True
            self.editor_initial_packet = packet
            assert self.discovered_doc is not None
            leads = packet["source_discovery_leads"]["documents"]
            assert any(row["document_id"] == self.discovered_doc for row in leads)
            assert self.discovered_doc in _offered(packet)[1]
            assert (
                "Carried original source observation: the keepers' roots still grow."
                not in json.dumps(packet)
            )
            assert all(
                row["document_id"] != self.discovered_doc
                for row in expand_source_records(packet["source_records"])
            )
            self.requests.append(body)
            return self._response(
                "read_source",
                {
                    "document_id": self.discovered_doc,
                    "selection": None,
                    "start": 0,
                    "max_chars": 2000,
                },
            )
        return super().__call__(request)


def test_unread_discovery_handoff_and_completed_resume_preserve_packet_and_counters(
    tmp_path: Path,
) -> None:
    source = _sources(tmp_path / "source")
    output = tmp_path / "output"
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "discovery-handoff")
    provider = HandoffProvider()
    client = ScriptedCodex(ledger, provider)
    config = ResearchConfiguration(author_variant="separate")
    report = run_research_preview(
        source, output, client=client, ledger=ledger, run_id="discovery-handoff", config=config
    )
    assert report["complete"], report
    assert provider.editor_read and provider.editor_initial_packet is not None
    research = read_json(output / "editorial/zone-grove/research-notes.json")
    assert [row["name"] for row in research["source_reads"]] == ["search_sources"]
    review_path = output / "editorial/zone-grove/review-0.json"
    review = read_json(review_path)
    assert [row["name"] for row in review["source_reads"]] == ["read_source"]
    result_path = output / "sources/results/zone-grove-review-0-1-source-1.json"
    result = read_json(result_path)
    assert result["request"]["permission_error"] is None
    assert (
        result["result"]["units"][0]["text"]
        == "Carried original source observation: the keepers' roots still grow."
    )
    actual_ids = {unit["evidence_id"] for unit in result["result"]["units"]}
    assert actual_ids <= set(review["offered_evidence_ids"])
    assert not actual_ids & set(research["offered_evidence_ids"])
    before_ledger = ledger.summary()
    before_runtime = read_json(output / "runtime-state.json")
    before_actions = (output / "sources/action-state.json").read_bytes()
    before_review = review_path.read_bytes()
    requests = len(provider.requests)
    repeated = run_research_preview(
        source,
        output,
        client=client,
        ledger=ledger,
        run_id="discovery-handoff",
        config=config,
        resume=True,
    )
    assert repeated["complete"], repeated
    assert len(provider.requests) == requests
    assert ledger.summary() == before_ledger
    assert read_json(output / "runtime-state.json") == before_runtime
    assert (output / "sources/action-state.json").read_bytes() == before_actions
    assert (
        review_path.read_bytes() == before_review
    )  # Includes the exact original input-packet fingerprint.
