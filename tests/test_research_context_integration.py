"""An oversized fresh capture grants a read lead, never its hidden source text."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_stage import _client, _Provider, _sources

from pipeline.common.io import read_json
from pipeline.research import stage
from pipeline.research import tools as source_tools
from pipeline.research.captures import CaptureStore
from pipeline.research.stage import ResearchConfiguration, run_research_preview
from pipeline.research.tools import SourceSession
from pipeline.research.wiki import WikiClient
from pipeline.research.wire import expand_source_records

_HIDDEN_TAIL = "UNDELIVERED_TAIL_MUST_NOT_BECOME_EVIDENCE"
_WIKITEXT = (
    "Other is an order whose scribes tend the Grove.\n== History ==\n"
    + "Original fragment about the old trees. " * 130
    + _HIDDEN_TAIL
    + " More original history." * 100
)


@pytest.mark.parametrize("interrupt_after_capture_delivery", [False, True])
def test_oversized_capture_reads_smaller_same_revision_without_hidden_evidence_or_new_allowance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupt_after_capture_delivery: bool,
) -> None:
    http_calls: list[httpx.Request] = []
    sessions: list[SourceSession] = []
    real_session = SourceSession

    def serve(request: httpx.Request) -> httpx.Response:
        http_calls.append(request)
        if request.url.params.get("list") == "search":
            return httpx.Response(
                200,
                json={
                    "query": {
                        "search": [
                            {
                                "pageid": 22,
                                "title": "Other",
                                "snippet": "An unverified discovery lead",
                            }
                        ]
                    }
                },
            )
        revision: dict[str, Any] = {"revid": 33, "timestamp": "2026-01-01T00:00:00Z"}
        if request.url.params.get("revids") == "33":
            revision["slots"] = {
                "main": {
                    "contentmodel": "wikitext",
                    "contentformat": "text/x-wiki",
                    "content": _WIKITEXT,
                }
            }
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": [
                        {
                            "pageid": 22,
                            "ns": 0,
                            "title": "Other",
                            "revisions": [revision],
                        }
                    ]
                }
            },
        )

    def source_session(directory: Path, *args: Any, **kwargs: Any) -> SourceSession:
        wiki = WikiClient(
            CaptureStore(directory / "objects"),
            client=httpx.Client(transport=httpx.MockTransport(serve)),
            max_attempts=kwargs.get("max_source_attempts", 50),
            deadline=kwargs.get("deadline"),
            acquisition_dir=directory / "acquisitions",
        )
        session = real_session(directory, *args, wiki_client=wiki, **kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr(source_tools, "SourceSession", source_session)

    class CaptureEditor(_Provider):
        error_envelopes: list[dict[str, Any]]

        def __init__(self) -> None:
            super().__init__()
            self.error_envelopes = []

        def __call__(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            packet = json.loads(
                next(
                    item["content"]
                    for item in reversed(body["input"])
                    if item.get("role") == "user"
                )
            )
            if (
                body["tools"][-1]["name"] == "submit_review"
                and packet["subject"]["id"] == "zone-grove"
            ):
                calls = [item for item in body["input"] if item.get("type") == "function_call"]
                available = {item["name"] for item in body["tools"]}
                if len(calls) < 3:
                    self.requests.append(body)
                    if not calls:
                        return self._response("wiki_search", {"query": "Other", "limit": 1})
                    previous = next(
                        json.loads(item["output"])
                        for item in reversed(body["input"])
                        if item.get("type") == "function_call_output"
                    )
                    if len(calls) == 1:
                        assert "capture_wiki_page" in available and "wiki_search" not in available
                        return self._response(
                            "capture_wiki_page",
                            {
                                "candidate_handle": previous["results"][0]["candidate_handle"],
                                "revision_id": None,
                            },
                        )
                    self.error_envelopes.append(previous)
                    assert previous["original_text_offered"] is False
                    assert "units" not in previous and "evidence_id" not in json.dumps(previous)
                    assert "Original fragment about the old trees." not in json.dumps(previous)
                    assert "Other is an order whose scribes tend the Grove." not in json.dumps(
                        previous
                    )
                    assert _HIDDEN_TAIL not in json.dumps(body)
                    assert available == {"read_source", "submit_review"}
                    args = previous["smaller_read"]["arguments"]
                    assert args["max_chars"] == 3000 and args["selection"] is None
                    evidence_ids, documents, _ = stage._offered(previous)
                    assert not evidence_ids and documents == {args["document_id"]}

                    # Capturing stored full original records, but this role has
                    # not received them. Neither citation nor registration can
                    # turn their existence on disk into supplied source proof.
                    reader = sessions[-1].library
                    hidden = [
                        row
                        for row in reader._records.values()
                        if row["document_id"] == args["document_id"]
                    ]
                    assert hidden and any(_HIDDEN_TAIL in row["text"] for row in hidden)
                    initial_ids = stage._offered(packet)[0]
                    hidden_id = next(
                        row["evidence_id"] for row in hidden if _HIDDEN_TAIL in row["text"]
                    )
                    with pytest.raises(ValueError, match="not offered"):
                        reader.validate_evidence([hidden_id], allowed_ids=initial_ids)
                    rejected = sessions[-1].registry.admit(
                        {
                            "subject_page_id": "zone-grove",
                            "proposals": [
                                {
                                    "document_id": args["document_id"],
                                    "kind": "faction",
                                    "identity_evidence_ids": [hidden_id],
                                    "type_evidence_ids": [hidden_id],
                                    "local_relation": "Its scribes tend the Grove.",
                                    "local_relation_evidence_ids": [hidden_id],
                                }
                            ],
                        },
                        library=reader,
                        offered_evidence_ids=initial_ids,
                        offered_documents=documents,
                        catalog_targets={},
                    )
                    assert not rejected["provisional_targets"]
                    assert "not actually offered" in rejected["prose_fallbacks"][0]["reason"]
                    return self._response("read_source", args)
                assert len(calls) == 3 and available == {"submit_review"}
                previous = next(
                    json.loads(item["output"])
                    for item in reversed(body["input"])
                    if item.get("type") == "function_call_output"
                )
                read = expand_source_records(previous["units"])
                assert sum(len(row["text"]) for row in read) == 3000
                assert _HIDDEN_TAIL not in json.dumps(body)
            return super().__call__(request)

    provider = CaptureEditor()
    client, ledger = _client(tmp_path, provider)
    client.max_input_tokens = 9000

    def count(body: dict[str, Any]) -> int:
        outputs = [
            json.loads(item["output"])
            for item in body["input"]
            if item.get("type") == "function_call_output"
        ]
        # This applies to the actual capture payload, including a prospective
        # terminal-only request. The transmitted error/smaller read both fit.
        if any("document" in result and "units" in result for result in outputs):
            return 9001
        return 2500 if any("results" in result for result in outputs) else 1000

    client.input_counter = count
    config = ResearchConfiguration(
        author_variant="separate", live_sources=True, editorial_input_target=2000
    )
    source, directory = _sources(tmp_path / "source"), tmp_path / "preview"
    delivery = stage._Run.source_delivery

    def commit_then_interrupt(self: Any, operation_id: str, *args: Any, **kwargs: Any) -> str:
        result = delivery(self, operation_id, *args, **kwargs)
        if operation_id == "zone-grove-review-0-2-source-1":
            raise KeyboardInterrupt(
                "Interrupted after exact oversized-capture delivery was durable"
            )
        return result

    try:
        if interrupt_after_capture_delivery:
            monkeypatch.setattr(stage._Run, "source_delivery", commit_then_interrupt)
            with pytest.raises(KeyboardInterrupt):
                run_research_preview(
                    source, directory, client=client, ledger=ledger, run_id="pair", config=config
                )
            assert read_json(directory / "runtime-state.json")["counters"]["zone-grove-review"] == 2
            assert len(http_calls) == 3  # Search, identity and pinned revision.
            monkeypatch.setattr(stage._Run, "source_delivery", delivery)
        report = run_research_preview(
            source,
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            config=config,
            resume=interrupt_after_capture_delivery,
        )
        assert report["complete"], report
        assert len(http_calls) == 3
        review = read_json(directory / "editorial/zone-grove/review-0.json")
        assert [action["name"] for action in review["source_reads"]] == [
            "wiki_search",
            "capture_wiki_page",
            "read_source",
        ]
        assert [action["offered"] for action in review["source_reads"]] == [True, False, True]
        error = read_json(directory / review["source_reads"][1]["delivery_path"])
        assert error["original_evidence_offered"] is False
        assert error["delivered_result"] == provider.error_envelopes[0]
        assert not stage._offered(error["delivered_result"])[0]
        helper = read_json(
            directory / "sources/results" / (review["source_reads"][1]["operation_id"] + ".json")
        )["result"]
        unoffered = {row["evidence_id"] for row in helper["units"] if _HIDDEN_TAIL in row["text"]}
        assert unoffered and not unoffered.intersection(review["offered_evidence_ids"])
        assert _HIDDEN_TAIL not in json.dumps(review["history"])
        assert read_json(directory / "runtime-state.json")["counters"]["zone-grove-review"] == 4
        zone_reviews = [
            body
            for body in provider.requests
            if body["tools"][-1]["name"] == "submit_review"
            and json.loads(
                next(item["content"] for item in body["input"] if item.get("role") == "user")
            )["subject"]["id"]
            == "zone-grove"
        ]
        assert len(zone_reviews) == 4
        boundary = read_json(directory / "editorial/zone-grove/boundary.json")
        view = read_json(directory / "editorial/zone-grove/source-view.json")
        assert boundary["header"]["input_hashes"]["source_view"] != view["view"]["view_digest"]
        boundaries = [
            body
            for body in provider.requests
            if body["tools"][-1]["name"] == "submit_boundary_check"
        ]
        assert len(boundaries) == 2  # One per page; unrelated capture did not force a recheck.
        usage, calls = ledger.summary(), len(provider.requests)
        source_attempts = (directory / "sources/action-state.json").read_bytes()
        assert run_research_preview(
            source,
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            config=config,
            resume=True,
        )["complete"]
        assert (
            len(http_calls) == 3 and len(provider.requests) == calls and ledger.summary() == usage
        )
        assert (directory / "sources/action-state.json").read_bytes() == source_attempts
    finally:
        for session in sessions:
            session.wiki.close()
