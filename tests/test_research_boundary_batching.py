"""Use the existing second research scope before the last independent check."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_boundary_routing import _BlockedRetrieval
from test_research_stage import _client, _run, _sources

from pipeline.common.io import read_json
from pipeline.research.stage import ResearchConfiguration, _Run, run_research_preview
from pipeline.research.wire import expand_source_records


class _BatchProvider(_BlockedRetrieval):
    def __init__(self, *, status: str = "open", next_source: bool = True,
                 linked: bool = True, still_open: bool = False, conflicting: bool = False) -> None:
        super().__init__()
        self.boundary_reads = True  # Three initial decisions leave one fresh check.
        self.pending_status, self.next_source, self.linked = status, next_source, linked
        self.still_open, self.conflicting = still_open, conflicting
        self.steps: dict[str, int] = {}
        self.originals: set[str] = set()

    @staticmethod
    def _second(packet: dict[str, Any]) -> bool:
        return any(q["key"] == "pending-original" for q in packet["research_notes"]["open_questions"])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        packet = json.loads(body["input"][0]["content"])
        page = packet["subject"]["id"]
        if body["tools"][-1]["name"] == "submit_notes" and "boundary_questions" in packet and self._second(packet):
            step = self.steps.get(page, 0)
            if step < 2 and len(body["tools"]) > 1:
                self.steps[page] = step + 1
                self.requests.append(body)
                if step == 0:
                    return self._response("search_sources", {"query": "Carried original source observation", "limit": 1})
                found = json.loads(body["input"][-1]["output"])
                return self._response("read_source", {
                    "document_id": found["results"][0]["document_id"],
                    "selection": None, "start": 0, "max_chars": 2000,
                })
            if step == 2:
                original = json.loads(body["input"][-1]["output"])
                assert any("keepers' roots still grow" in row["text"] for row in expand_source_records(original["units"]))
                self.originals.add(page)
        return super().__call__(request)

    def _response(self, terminal: str, args: dict[str, Any]) -> httpx.Response:
        packet = json.loads(self.requests[-1]["input"][0]["content"])
        page = packet["subject"]["id"]
        if terminal == "submit_notes" and "boundary_questions" in packet:
            if not self._second(packet) or self.still_open:
                args["depiction"]["status"] = "unresolved"
                args["open_questions"] = [{
                    "key": "pending-original", "question": "Which condition did the field account establish?",
                    "affected_keys": [page if self.linked else "institution"], "material": True,
                    "next_discriminating_source_or_null": "The original field account" if self.next_source else None,
                    "status": self.pending_status, "evidence_ids": args["depiction"]["evidence_ids"],
                    "resolution_or_null": "The original establishes the condition." if self.pending_status == "resolved" else None,
                }]
            elif page in self.originals:
                original = json.loads(self.requests[-1]["input"][-1]["output"])
                args["depiction"]["evidence_ids"].extend(
                    row["evidence_id"] for row in expand_source_records(original["units"]))
        if terminal == "submit_boundary_check" and self.boundaries[page] > 1:
            assert "AUTHOR_PROPOSED_OPENING" not in json.dumps(packet)
            assert "research_notes" not in packet
            if page not in self.originals or self.still_open:
                args["disposition"] = "blocked"
            else:
                assert any("keepers' roots still grow" in row["text"]
                           for row in expand_source_records(packet["source_records"]))
        result = super()._response(terminal, args)
        if terminal == "submit_boundary_check" and self.boundaries[page] == 1 and self.conflicting:
            # An explicit material non-retrieval judgment must reach the checker.
            response = json.loads(result.content)
            call = next(item for item in response["output"] if item.get("type") == "function_call")
            payload = json.loads(call["arguments"])
            payload["findings"].append({
                "key": "conflicting-frame", "code": "frame_conflict", "severity": "material",
                "targets": [{"kind": "page", "key": page, "field_or_null": None}],
                "evidence_ids": payload["entry_basis_evidence_ids"],
                "explanation": "The proposed frame conflicts with another original.",
                "requested_action": "revise_brief", "next_question_or_null": None,
            })
            call["arguments"] = json.dumps(payload)
            return httpx.Response(200, json=response)
        return result


@pytest.mark.parametrize("status", ["open", "budget_limited"])
def test_pending_original_uses_second_scope_before_one_final_check_and_replays(tmp_path: Path, status: str) -> None:
    provider = _BatchProvider(status=status)
    report, directory, client, ledger = _run(tmp_path, provider)
    assert report["complete"], report
    state = read_json(directory / "runtime-state.json")
    for page in ("zone-grove", "instance-school"):
        assert not (directory / f"editorial/{page}/boundary-recheck-1.json").exists()
        assert read_json(directory / f"editorial/{page}/boundary-recheck-2.json")["payload"]["disposition"] == "pass"
        assert state["counters"][page + "-boundary"] == 4
        assert state["counters"][page + "-revisits"] == 2
        assert state["counters"][page + "-research"] <= 12
    files = {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
    before = len(provider.requests), ledger.summary()
    repeated = run_research_preview(tmp_path / "source", directory, client=client, ledger=ledger, run_id="pair",
                                    config=ResearchConfiguration(author_variant="separate"), resume=True)
    assert repeated["complete"] and (len(provider.requests), ledger.summary()) == before
    assert files == {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


@pytest.mark.parametrize("options", [
    {"status": "source_unavailable"}, {"status": "resolved"}, {"next_source": False},
    {"linked": False}, {"conflicting": True},
])
def test_non_actionable_or_conflicting_notes_are_checked_without_automatic_retry(tmp_path: Path, options: dict[str, Any]) -> None:
    report, directory, _, _ = _run(tmp_path, _BatchProvider(**options))
    assert not report["complete"]
    for page in ("zone-grove", "instance-school"):
        assert (directory / f"editorial/{page}/boundary-recheck-1.json").exists()
        assert not (directory / f"editorial/{page}/boundary-research-2.json").exists()
    assert not list((directory / "bundle/zones").glob("*.json"))
    assert not list((directory / "bundle/instances").glob("*.json"))


@pytest.mark.parametrize("config", [
    ResearchConfiguration(author_variant="separate", research_turns=5),
    ResearchConfiguration(author_variant="separate", max_revisits=1),
])
def test_batching_does_not_borrow_research_reserve_or_revisit_capacity(tmp_path: Path, config: ResearchConfiguration) -> None:
    report, directory, _, _ = _run(tmp_path, _BatchProvider(), config=config)
    assert not report["complete"]
    state = read_json(directory / "runtime-state.json")
    for page in ("zone-grove", "instance-school"):
        assert state["counters"][page + "-research"] <= config.research_turns - 2
        assert state["counters"][page + "-revisits"] <= config.max_revisits
        assert not (directory / f"editorial/{page}/boundary-research-2.json").exists()


def test_second_unresolved_scope_still_gets_fresh_check_and_no_author(tmp_path: Path) -> None:
    provider = _BatchProvider(still_open=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert not report["complete"] and not provider.drafts
    for page in ("zone-grove", "instance-school"):
        assert read_json(directory / f"editorial/{page}/boundary-recheck-2.json")["payload"]["disposition"] == "blocked"


@pytest.mark.parametrize("interrupt", ["second_source", "before_check"])
def test_acknowledged_second_scope_preserves_route_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupt: str,
) -> None:
    provider = _BatchProvider()
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"
    original_phase, original_delivery = _Run.phase, _Run.source_delivery

    def phase(run: _Run, page: str, name: str, *args: Any, **kwargs: Any) -> Any:
        if page == "zone-grove" and name == "boundary-recheck-2" and interrupt == "before_check":
            raise RuntimeError("Interrupted after completed second research")
        return original_phase(run, page, name, *args, **kwargs)

    def delivery(run: _Run, operation_id: str, *args: Any, **kwargs: Any) -> str:
        result = original_delivery(run, operation_id, *args, **kwargs)
        if operation_id == "zone-grove-boundary-research-2-1-source-1" and interrupt == "second_source":
            raise RuntimeError("Interrupted after acknowledged second source decision")
        return result

    monkeypatch.setattr(_Run, "phase", phase)
    monkeypatch.setattr(_Run, "source_delivery", delivery)
    config = ResearchConfiguration(author_variant="separate")
    with pytest.raises(RuntimeError, match="Interrupted"):
        run_research_preview(source, directory, client=client, ledger=ledger, run_id="pair", config=config)
    first_notes = (directory / "editorial/zone-grove/boundary-research-1.json").read_bytes()
    acknowledged_path = directory / "scripted/zone-grove-boundary-research-2-1/response.json"
    acknowledged = acknowledged_path.read_bytes()
    monkeypatch.setattr(_Run, "phase", original_phase)
    monkeypatch.setattr(_Run, "source_delivery", original_delivery)
    repeated = run_research_preview(source, directory, client=client, ledger=ledger, run_id="pair", config=config, resume=True)
    assert repeated["complete"], repeated
    assert first_notes == (directory / "editorial/zone-grove/boundary-research-1.json").read_bytes()
    assert acknowledged == acknowledged_path.read_bytes()
    assert not (directory / "editorial/zone-grove/boundary-recheck-1.json").exists()
    assert provider.boundaries["zone-grove"] == 2
