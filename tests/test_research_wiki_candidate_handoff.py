"""Uncaptured verified wiki leads survive a fresh role without becoming facts."""

import json
from pathlib import Path
from typing import Any, cast

import pytest
from test_research_tools import action, mock_wiki, session

from pipeline.research.stage import _offered
from pipeline.research.tools import SourceSessionError


def _search(source: Any) -> dict[str, Any]:
    result = action(
        source,
        "wiki_search",
        {"query": "school", "limit": 2},
        "boundary-search",
        role="zone-seed-boundary",
    )
    return cast(dict[str, Any], result)


def test_boundary_wiki_search_grants_fresh_research_capture_but_no_factual_evidence(
    tmp_path: Path,
) -> None:
    source = session(tmp_path, live=True)
    requests = mock_wiki(source)
    result = _search(source)
    candidate = result["results"][0]["candidate_handle"]
    leads = source.discovery_leads()
    assert leads["documents"] == []
    assert leads["wiki_candidates"] == [
        {"candidate_handle": candidate, "title": "Other", "page_id": 22}
    ]
    evidence, documents, references = _offered(leads)
    assert not evidence and not documents and candidate in references
    assert not any(
        key in leads["wiki_candidates"][0] for key in ("snippet", "text", "evidence_id", "pointer")
    )
    captured = action(
        source,
        "capture_wiki_page",
        {"candidate_handle": candidate, "revision_id": None},
        "target-capture",
        docs=documents,
        refs=references,
        role="zone-seed-research",
    )
    assert (
        "Élan" in captured["units"][0]["text"]
        and captured["units"][0]["pointer_status"] == "resolved"
    )
    assert source.library.pointer_for(captured["units"][0]["evidence_id"]) is not None
    assert "wiki_candidates" not in source.discovery_leads()
    assert (
        source.discovery_leads()["documents"][0]["document_id"]
        == captured["document"]["document_id"]
    )
    assert len(requests) == 3


def test_handoff_and_capture_exact_replay_rebuilds_directory_without_get_or_action_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = session(tmp_path, live=True)
    mock_wiki(source)
    found = _search(source)
    candidate = found["results"][0]["candidate_handle"]
    before = source.discovery_leads()
    args = {"candidate_handle": candidate, "revision_id": None}
    captured = action(
        source,
        "capture_wiki_page",
        args,
        "target-capture",
        refs=_offered(before)[2],
        role="zone-seed-research",
    )
    after = source.discovery_leads()
    files = {
        p.relative_to(source.directory): p.read_bytes()
        for p in source.directory.rglob("*")
        if p.is_file()
    }
    replay = session(tmp_path, live=True)
    monkeypatch.setattr(
        replay.wiki.client, "get", lambda *a, **k: pytest.fail("Replay must not GET")
    )
    assert replay.discovery_leads()["documents"] == []
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        action(
            replay,
            "capture_wiki_page",
            args,
            "target-capture",
            refs={candidate},
            role="zone-seed-research",
        )
    assert _search(replay) == found and replay.discovery_leads() == before
    assert (
        action(
            replay,
            "capture_wiki_page",
            args,
            "target-capture",
            refs=_offered(before)[2],
            role="zone-seed-research",
        )
        == captured
    )
    assert replay.discovery_leads() == after
    assert {
        p.relative_to(source.directory): p.read_bytes()
        for p in source.directory.rglob("*")
        if p.is_file()
    } == files


def test_unknown_unoffered_and_unreturned_cached_handles_do_not_grant_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = session(tmp_path, live=True)
    mock_wiki(source)
    found = _search(source)
    known = found["results"][0]["candidate_handle"]
    phantom = source.wiki.register("Not returned by a successful helper", page_id=99).handle
    monkeypatch.setattr(
        source.wiki.client, "get", lambda *a, **k: pytest.fail("Invalid capability must not GET")
    )
    for operation, handle, refs in [
        ("unknown", "wiki-unknown", {"wiki-unknown"}),
        ("unoffered", known, set()),
        ("unreturned", phantom, {phantom}),
    ]:
        result = action(
            source,
            "capture_wiki_page",
            {"candidate_handle": handle, "revision_id": None},
            operation,
            refs=refs,
            role="zone-seed-research",
        )
        assert result["status"] == "invalid_request"
    assert not _offered({"question": f"Capture {known} to learn more"})[2]


def test_candidate_directory_has_shared_bound_newest_batch_order_and_no_snippets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = session(tmp_path, live=True)
    action(source, "search_sources", {"query": "school", "limit": 2}, "local")
    docs = source.discovered_documents

    def search(query: str, *, limit: int, operation_id: str) -> list[Any]:
        first = 1 if query == "first" else 21
        return [
            source.wiki.register(
                f"Article {index}", page_id=index + 100, snippet="UNTRUSTED_SEARCH_SNIPPET"
            )
            for index in range(first, first + limit)
        ]

    monkeypatch.setattr(source.wiki, "search", search)
    for query in ("first", "recent"):
        action(source, "wiki_search", {"query": query, "limit": 20}, query)
    packet = source.discovery_leads()
    assert len(packet["documents"]) + len(packet["wiki_candidates"]) == 24
    assert packet["total"] == len(docs) and packet["documents"] == list(docs.values())
    assert packet["wiki_candidate_total"] == 40 and packet["directory_total"] == 41
    assert packet["directory_omitted_count"] == packet["omitted_wiki_candidate_count"] == 17
    assert [row["title"] for row in packet["wiki_candidates"][:2]] == ["Article 21", "Article 22"]
    assert "UNTRUSTED_SEARCH_SNIPPET" not in json.dumps(packet)
    packet["wiki_candidates"][0]["title"] = "Detached edit"
    assert source.discovery_leads()["wiki_candidates"][0]["title"] == "Article 21"
    for limit in (1, 2, 5):
        selected = source.discovery_leads(limit)
        assert len(selected["documents"]) + len(selected["wiki_candidates"]) <= limit


def test_link_candidates_without_page_id_are_leads_and_failed_capture_stays_pending(
    tmp_path: Path,
) -> None:
    source = session(tmp_path, live=True)
    mock_wiki(source, blocked=True)
    doc = next(iter(source.library.documents))
    links = action(
        source, "list_source_links", {"document_id": doc, "start": 0, "limit": 20}, "links"
    )
    expected = next(row["candidate_handle"] for row in links["links"] if "candidate_handle" in row)
    assert source.discovery_leads()["wiki_candidates"] == [
        {"candidate_handle": expected, "title": "Other", "page_id": None}
    ]
    result = action(
        source,
        "capture_wiki_page",
        {"candidate_handle": expected, "revision_id": None},
        "unavailable",
        refs={expected},
    )
    assert result["status"] == "unavailable"
    assert source.discovery_leads()["wiki_candidates"][0]["candidate_handle"] == expected


def test_forged_unknown_result_handle_never_enters_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = session(tmp_path, live=True)
    monkeypatch.setattr(
        source,
        "_dispatch",
        lambda *a, **k: {
            "results": [
                {"candidate_handle": "wiki-forged", "title": "Not registered", "page_id": 99}
            ]
        },
    )
    _search(source)
    assert "wiki_candidates" not in source.discovery_leads()
