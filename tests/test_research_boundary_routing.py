"""Recover actionable boundary gaps without approving unverified openings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_stage import _client, _Provider, _run, _sources

from pipeline.common.io import read_json
from pipeline.research import tools as source_tools
from pipeline.research.captures import CaptureStore
from pipeline.research.stage import ResearchConfiguration, run_research_preview
from pipeline.research.tools import SourceSession
from pipeline.research.wiki import WikiClient
from pipeline.research.wire import expand_source_records


class _BlockedRetrieval(_Provider):
    def __init__(self, *, question: str = "next", persistent: bool = False) -> None:
        super().__init__()
        self.question, self.persistent = question, persistent

    def _response(self, terminal: str, args: dict[str, Any]) -> httpx.Response:
        packet = json.loads(self.requests[-1]["input"][0]["content"])
        page = packet["subject"]["id"]
        if terminal == "submit_boundary_check" and (self.boundaries[page] == 1 or self.persistent):
            args["disposition"] = "blocked"
            if self.persistent:
                args["entry_situation"] = "A later conquest is being mistaken for the initial standing condition."
            args["findings"] = [{
                "key": "missing-original", "code": "local_basis_unread", "severity": "material",
                "targets": [{"kind": "page", "key": page, "field_or_null": None}],
                "evidence_ids": args["entry_basis_evidence_ids"],
                "explanation": "The original account must distinguish the standing condition from a later change.",
                "requested_action": "retrieve",
                "next_question_or_null": "What condition is already established?" if self.question == "next" else None,
            }]
            if self.question == "linked":
                args["open_questions"] = [{
                    "key": "opening-question", "question": "What condition is already established?",
                    "affected_keys": [page], "material": True,
                    "next_discriminating_source_or_null": "The original local account",
                    "status": "open", "evidence_ids": args["entry_basis_evidence_ids"],
                    "resolution_or_null": None,
                }]
        return super()._response(terminal, args)


@pytest.mark.parametrize("question", ["next", "linked"])
def test_actionable_blocked_boundary_uses_existing_research_and_independent_recheck_with_exact_replay(
    tmp_path: Path, question: str,
) -> None:
    provider = _BlockedRetrieval(question=question)
    report, directory, client, ledger = _run(tmp_path, provider)
    assert report["complete"], report["pages"]
    assert provider.boundaries == {"zone-grove": 2, "instance-school": 2}
    for page, result in report["pages"].items():
        assert result["revisits"] == 1
        assert read_json(directory / f"editorial/{page}/boundary.json")["payload"]["disposition"] == "blocked"
        assert read_json(directory / f"editorial/{page}/boundary-recheck-1.json")["payload"]["disposition"] == "pass"
        assert (directory / f"editorial/{page}/boundary-research-1.json").is_file()
    checks = [body for body in provider.requests if body["tools"][-1]["name"] == "submit_boundary_check"]
    assert all("AUTHOR_PROPOSED_OPENING" not in json.dumps(body) for body in checks)
    saved = {path.relative_to(directory): path.read_bytes() for path in directory.rglob("*") if path.is_file()}
    calls, accounting = len(provider.requests), ledger.summary()
    resumed = run_research_preview(tmp_path / "source", directory, client=client, ledger=ledger,
                                   run_id="pair", resume=True,
                                   config=ResearchConfiguration(author_variant="separate"))
    assert resumed["complete"] and len(provider.requests) == calls and ledger.summary() == accounting
    assert saved == {path.relative_to(directory): path.read_bytes() for path in directory.rglob("*") if path.is_file()}


def test_blocked_without_actionable_question_is_not_reopened(tmp_path: Path) -> None:
    provider = _BlockedRetrieval(question="none")
    report, directory, _, _ = _run(tmp_path, provider)
    assert not report["complete"] and not provider.drafts
    assert provider.boundaries == {"zone-grove": 1, "instance-school": 1}
    assert not list((directory / "editorial").glob("*/boundary-research-*.json"))
    assert all(result["revisits"] == 0 for result in report["pages"].values())


def test_retrieval_does_not_approve_a_still_unsafe_opening_or_exceed_revisit_limit(tmp_path: Path) -> None:
    provider = _BlockedRetrieval(persistent=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert not report["complete"] and not provider.drafts
    assert provider.boundaries == {"zone-grove": 3, "instance-school": 3}
    assert all(result["revisits"] == 2 for result in report["pages"].values())
    assert not list((directory / "editorial").glob("*/boundary-research-3.json"))
    assert not list((directory / "editorial").glob("*/boundary-basis.json"))


def test_no_recheck_capacity_keeps_actionable_boundary_blocked(tmp_path: Path) -> None:
    provider = _BlockedRetrieval()
    report, directory, _, _ = _run(tmp_path, provider,
                                  config=ResearchConfiguration(author_variant="separate", boundary_turns=1))
    assert not report["complete"] and not provider.drafts
    assert provider.boundaries == {"zone-grove": 1, "instance-school": 1}
    assert not list((directory / "editorial").glob("*/boundary-research-*.json"))


@pytest.mark.parametrize("research_turns", [12, 5])
def test_targeted_revisit_can_search_capture_submit_and_recheck_only_with_original_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, research_turns: int,
) -> None:
    http_calls: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        http_calls.append(request)
        if request.url.params.get("list") == "search":
            return httpx.Response(200, json={"query": {"search": [
                {"pageid": 22, "title": "Standing institution", "snippet": "A discovery lead"},
            ]}})
        revision: dict[str, Any] = {"revid": 33, "timestamp": "2026-01-01T00:00:00Z"}
        if request.url.params.get("revids") == "33":
            revision["slots"] = {"main": {"contentmodel": "wikitext", "contentformat": "text/x-wiki",
                                           "content": "The keepers' institution was already active before the later conquest."}}
        return httpx.Response(200, json={"query": {"pages": [
            {"pageid": 22, "ns": 0, "title": "Standing institution", "revisions": [revision]},
        ]}})

    real_session = SourceSession

    def session(directory: Path, *args: Any, **kwargs: Any) -> SourceSession:
        wiki = WikiClient(CaptureStore(directory / "objects"),
                          client=httpx.Client(transport=httpx.MockTransport(serve)),
                          max_attempts=kwargs.get("max_source_attempts", 50), deadline=kwargs.get("deadline"),
                          acquisition_dir=directory / "acquisitions")
        return real_session(directory, *args, wiki_client=wiki, **kwargs)

    monkeypatch.setattr(source_tools, "SourceSession", session)

    class SearchingRevisit(_BlockedRetrieval):
        def __init__(self) -> None:
            super().__init__()
            self.explorations: dict[str, int] = {}
            self.captured: set[str] = set()
            self.capture_evidence: dict[str, list[str]] = {}

        def __call__(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            packet = json.loads(body["input"][0]["content"])
            page = packet["subject"]["id"]
            if body["tools"][-1]["name"] == "submit_notes" and "boundary_questions" in packet:
                step = self.explorations.get(page, 0)
                names = {tool["name"] for tool in body["tools"]}
                if step < 2 and names != {"submit_notes"}:
                    self.explorations[page] = step + 1
                    self.requests.append(body)
                    if step == 0:
                        return self._response("wiki_search", {"query": "Standing institution", "limit": 1})
                    previous = json.loads(body["input"][-1]["output"])
                    return self._response("capture_wiki_page", {
                        "candidate_handle": previous["results"][0]["candidate_handle"], "revision_id": None,
                    })
                if step == 2:
                    previous = json.loads(body["input"][-1]["output"])
                    records = expand_source_records(previous["units"])
                    assert any("already active before" in record["text"] for record in records)
                    self.captured.add(page)
                    self.capture_evidence[page] = [record["evidence_id"] for record in records]
            return super().__call__(request)

        def _response(self, terminal: str, args: dict[str, Any]) -> httpx.Response:
            packet = json.loads(self.requests[-1]["input"][0]["content"])
            page = packet["subject"]["id"]
            if terminal == "submit_boundary_check" and self.boundaries[page] > 1:
                if page in self.captured:
                    records = expand_source_records(packet["source_records"])
                    assert any("already active before" in record["text"] for record in records)
                else:
                    args["disposition"] = "blocked"
            if terminal == "submit_notes" and "boundary_questions" in packet and page not in self.captured:
                args["depiction"]["status"] = "unresolved"
            elif terminal == "submit_notes" and "boundary_questions" in packet:
                args["depiction"]["evidence_ids"].extend(self.capture_evidence[page])
                args["depiction"]["entry_basis"]["local_state_evidence_ids"].extend(self.capture_evidence[page])
            return super()._response(terminal, args)

    provider = SearchingRevisit()
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"
    config = ResearchConfiguration(author_variant="separate", research_turns=research_turns, live_sources=True)
    report = run_research_preview(source, directory, client=client, ledger=ledger, run_id="pair", config=config)
    successful = research_turns == 12
    assert report["complete"] is successful
    counters = read_json(directory / "runtime-state.json")["counters"]
    for page in ("zone-grove", "instance-school"):
        revisit = read_json(directory / f"editorial/{page}/boundary-research-1.json")
        assert [row["name"] for row in revisit["source_reads"]] == (
            ["wiki_search", "capture_wiki_page"] if successful else ["wiki_search"])
        assert counters[page + "-research"] <= research_turns - 2  # Original reconciliation reserve survives.
        recheck = read_json(directory / f"editorial/{page}/boundary-recheck-1.json")
        assert recheck["payload"]["disposition"] == ("pass" if successful else "blocked")
    if not successful:
        assert not provider.drafts and not provider.captured
        assert not list((directory / "editorial").glob("*/boundary-basis.json"))
    before = ledger.summary(), len(provider.requests), len(http_calls)
    saved = {path.relative_to(directory): path.read_bytes() for path in directory.rglob("*") if path.is_file()}
    repeated = run_research_preview(source, directory, client=client, ledger=ledger, run_id="pair",
                                    config=config, resume=True)
    assert repeated["complete"] is successful
    assert (ledger.summary(), len(provider.requests), len(http_calls)) == before
    assert saved == {path.relative_to(directory): path.read_bytes() for path in directory.rglob("*") if path.is_file()}
