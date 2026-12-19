"""Source research answers survive restart without a moving-source query."""

import json
from pathlib import Path

import httpx
import pytest

from pipeline.research.tools import SourceSession, SourceSessionError


def snapshots(tmp_path: Path, *, ambiguous=False) -> Path:
    row = {"source_id": "source-seed", "revision_id": "rev-seed", "entity_id": "zone-seed",
           "entity_type": "zone", "name": "Seed", "url": "https://warcraft.wiki.gg/wiki/Seed",
           "section_blocks": [{"text": "Élan led the school. Another leader followed.", "section_role": "History",
                               "links": [{"anchor_text": "school", "href": "/wiki/Other"},
                                         {"anchor_text": "outside", "href": "https://example.com/x"}]}],
           "infobox": {"Era": "old", "Type": "zone"}, "categories": ["Zones"]}
    rows = [row]
    if ambiguous:
        rows.append({**row, "categories": ["Classic zones"]})
    path = tmp_path / "snapshots.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def session(tmp_path: Path, **kwargs) -> SourceSession:
    return SourceSession(tmp_path / "sources", snapshots(tmp_path), **kwargs)


def action(source: SourceSession, name: str, args: dict, op: str, *, docs=None, refs=None, role="research"):
    return source.execute(name, args, operation_id=op, role=role,
                          documents=set(source.library.documents) if docs is None else docs,
                          references=set() if refs is None else refs)


def read(source: SourceSession, op="read"):
    doc = next(iter(source.library.documents))
    return action(source, "read_source", {"document_id": doc, "selection": None, "start": 0, "max_chars": 60}, op)


def test_exact_unicode_read_and_context_replay(tmp_path):
    source = session(tmp_path)
    result = read(source)
    row = result["units"][0]
    pointer = source.library.pointer_for(row["evidence_id"])
    assert pointer is not None and "Élan" in row["text"]
    context = row["context_handles"][0]
    opened = action(source, "read_context", {"handle": context, "start": 0, "max_chars": 20}, "context", refs={context})
    restarted = session(tmp_path)
    assert read(restarted) == result
    assert restarted.library.resolve(pointer)["text"] == row["text"]
    assert action(restarted, "read_context", {"handle": context, "start": 0, "max_chars": 20}, "context", refs={context}) == opened
    assert json.loads((source.directory / "action-state.json").read_text())["attempts"] == 2


def test_mid_context_bounds_survive_restart_and_exact_evidence_reread(tmp_path):
    source = session(tmp_path)
    result = read(source)
    handle = result["units"][0]["context_handles"][0]
    args = {"handle": handle, "start": 2, "max_chars": 3}
    context = action(source, "read_context", args, "middle-context", refs={handle})
    row = context["units"][0]
    assert row["text"] == "sto" and (row["start"], row["end"]) == (2, 5)
    restarted = session(tmp_path)
    read(restarted)
    assert action(restarted, "read_context", args, "middle-context", refs={handle}) == context
    reread = action(restarted, "reread_evidence", {"evidence_id": row["evidence_id"]}, "reread-middle", refs={row["evidence_id"]})
    assert reread["units"][0]["context_handle"] == handle
    assert (reread["units"][0]["start"], reread["units"][0]["end"], reread["units"][0]["text"]) == (2, 5, "sto")


def test_foreign_handle_cannot_reuse_an_authorized_receipt(tmp_path):
    source = session(tmp_path)
    result = read(source)
    doc = result["document_id"]
    with pytest.raises(SourceSessionError, match="permission changed"):
        action(source, "read_source", {"document_id": doc, "selection": None, "start": 0, "max_chars": 60}, "read", docs=set())
    refused = action(source, "read_source", {"document_id": doc, "selection": None, "start": 0, "max_chars": 60}, "foreign", docs=set())
    assert refused["status"] == "invalid_request"


def test_limits_and_invalid_results_survive_restart(tmp_path):
    source = session(tmp_path, max_actions=1)
    result = action(source, "not_a_tool", {}, "invalid")
    restarted = session(tmp_path, max_actions=1)
    assert action(restarted, "not_a_tool", {}, "invalid") == result
    with pytest.raises(SourceSessionError, match="limit"):
        read(restarted)
    with pytest.raises(SourceSessionError, match="policy changed"):
        session(tmp_path, max_actions=2)


def test_changed_request_and_interrupted_helper_are_not_redispatched(tmp_path):
    source = session(tmp_path)
    action(source, "search_sources", {"query": "school", "limit": 2}, "find")
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        action(source, "search_sources", {"query": "else", "limit": 2}, "find")
    path = source.directory / "results/find.json"
    receipt = json.loads(path.read_text())
    receipt["status"] = "dispatching"
    path.write_text(json.dumps(receipt))
    with pytest.raises(SourceSessionError, match="interrupted"):
        action(source, "search_sources", {"query": "school", "limit": 2}, "find")


def test_ambiguous_legacy_wrappers_are_context_only(tmp_path):
    source = SourceSession(tmp_path / "sources", snapshots(tmp_path, ambiguous=True))
    assert source.view.legacy_resolvers == ()
    result = read(source)
    assert result["units"][0]["pointer_status"] == "ambiguous_legacy_context"
    assert source.library.pointer_for(result["units"][0]["evidence_id"]) is None


def test_fixed_tools_offer_fields_find_and_scoped_signals(tmp_path):
    source = session(tmp_path)
    doc = next(iter(source.library.documents))
    found = action(source, "find_in_source", {"document_id": doc, "query": "school", "limit": 1}, "find")
    assert found["snippets_are_evidence"] is False
    assert found["matches"][0]["selection"] == "block:0"
    fields = action(source, "source_fields", {"document_id": doc, "start": 0, "limit": 20}, "fields")
    assert "original_wrapper" not in json.dumps(fields)
    quests = action(source, "quest_structure", {"document_id": doc, "start": 0, "limit": 20}, "quest")
    assert quests["relation_semantics"].startswith("unknown")
    signals = action(source, "version_signals", {"document_id": doc, "start": 0, "limit": 20}, "versions")
    assert signals["items"][0]["value"] == "Zones"
    assert "capture_wiki_page" not in {t["name"] for t in source.tool_schemas()}


def test_verified_unread_search_hit_becomes_readable_lead_for_another_role(tmp_path):
    source = session(tmp_path)
    assert source.discovered_documents == {} and source.library._records == {}
    found = action(source, "search_sources", {"query": "school", "limit": 3}, "discover", role="page-research")
    doc = found["results"][0]["document_id"]
    leads = source.discovery_leads()
    assert leads["documents"] == [{"document_id": doc, "name": "Seed"}]
    assert source.library._records == {}  # Headers/snippets do not grant factual evidence.
    assert "evidence_id" not in json.dumps(leads)
    later_docs = {row["document_id"] for row in leads["documents"]}
    original = action(source, "read_source", {"document_id": doc, "selection": None, "start": 0, "max_chars": 60},
                      "editor-reads-unread-hit", role="page-review", docs=later_docs)
    assert "Élan" in original["units"][0]["text"]
    assert source.library.pointer_for(original["units"][0]["evidence_id"]) is not None


def test_discovery_leads_rebuild_from_receipts_without_mutating_journal_or_resetting_actions(tmp_path):
    source = session(tmp_path)
    args = {"query": "school", "limit": 3}
    action(source, "search_sources", args, "discover")
    expected = source.discovered_documents
    path = source.directory / "results/discover.json"
    receipt_bytes = path.read_bytes()
    attempts = (source.directory / "action-state.json").read_bytes()
    copy = source.discovered_documents
    copy[next(iter(copy))]["name"] = "Modified external dictionary"
    assert source.discovered_documents == expected
    restarted = session(tmp_path)
    assert restarted.discovered_documents == {}
    action(restarted, "search_sources", args, "discover")
    assert restarted.discovered_documents == expected
    assert path.read_bytes() == receipt_bytes
    assert (source.directory / "action-state.json").read_bytes() == attempts


def test_only_selected_known_document_headers_can_become_discovery_leads(tmp_path, monkeypatch):
    source = session(tmp_path)
    doc = next(iter(source.library.documents))
    read(source)
    assert source.discovered_documents == {}  # Mere presence/reading is not a search-result receipt.
    monkeypatch.setattr(source.library, "search", lambda *_: [
        {"document_id": "doc-foreign", "name": "Forged name", "snippet": "Untrusted lead"},
        {"document_id": doc, "name": "Spoofed result name", "snippet": "Untrusted lore"},
    ])
    action(source, "search_sources", {"query": "school", "limit": 3}, "known-and-foreign")
    assert source.discovered_documents == {doc: {"document_id": doc, "name": "Seed"}}
    assert "Untrusted lore" not in json.dumps(source.discovery_leads())


def test_discovery_lead_packet_is_bounded_with_explicit_omissions(tmp_path):
    path = snapshots(tmp_path)
    rows = json.loads(path.read_text())
    rows.append({**rows[0], "source_id": "source-other", "revision_id": "rev-other", "name": "Other",
                 "url": "https://warcraft.wiki.gg/wiki/Other"})
    path.write_text(json.dumps(rows))
    source = SourceSession(tmp_path / "sources", path)
    action(source, "search_sources", {"query": "school", "limit": 3}, "discover")
    packet = source.discovery_leads(limit=1)
    assert packet["total"] == 2 and packet["omitted_count"] == 1 and len(packet["documents"]) == 1
    with pytest.raises(ValueError, match="between 1 and 24"):
        source.discovery_leads(limit=25)


def test_version_categories_are_paginated_without_repeating_raw_origins(tmp_path):
    path = snapshots(tmp_path)
    rows = json.loads(path.read_text())
    rows[0]["categories"] = [f"Category {i}" for i in range(41)]
    path.write_text(json.dumps(rows))
    source = SourceSession(tmp_path / "sources", path)
    doc = next(iter(source.library.documents))
    first = action(source, "version_signals", {"document_id": doc, "start": 0, "limit": 20}, "versions-1")
    last = action(source, "version_signals", {"document_id": doc, "start": 40, "limit": 20}, "versions-3")
    assert first["total"] == 41 and first["next_start"] == 20
    assert first["result_complete"] is False and len(first["items"]) == 20
    assert last["items"][0]["value"] == "Category 40" and last["result_complete"] is True
    assert len(json.dumps(first)) < source.read_cap
    assert "origins" not in json.dumps(first)


def mock_wiki(source: SourceSession, *, blocked=False):
    requests = []

    def handle(request):
        params = dict(request.url.params)
        requests.append(params)
        if blocked:
            return httpx.Response(403, text="challenge", headers={"cf-mitigated": "challenge"})
        if params.get("list") == "search":
            return httpx.Response(200, json={"query": {"search": [{"title": "Other", "pageid": 22, "ns": 0, "snippet": "lead"}]}})
        if "revids" in params:
            return httpx.Response(200, json={"query": {"pages": [{"pageid": 22, "title": "Other", "ns": 0,
                "revisions": [{"revid": 33, "timestamp": "2026-01-01T00:00:00Z", "slots": {"main": {
                    "contentmodel": "wikitext", "contentformat": "text/x-wiki",
                    "content": "== History ==\nThe school was founded by Élan."}}}]}]}})
        return httpx.Response(200, json={"query": {"pages": [{"pageid": 22, "title": "Other", "ns": 0,
            "revisions": [{"revid": 33, "timestamp": "2026-01-01T00:00:00Z"}]}]}})

    source.wiki.client.close()
    source.wiki.client = httpx.Client(transport=httpx.MockTransport(handle))
    return requests


def test_link_discovery_capture_append_read_and_exact_offline_replay(tmp_path):
    source = session(tmp_path, live=True)
    requests = mock_wiki(source)
    old = read(source)
    old_id = old["units"][0]["evidence_id"]
    doc = next(iter(source.library.documents))
    args = {"document_id": doc, "start": 0, "limit": 20}
    links = action(source, "list_source_links", args, "links")
    assert "candidate_handle" not in links["links"][1]
    candidate = links["links"][0]["candidate_handle"]
    capture_args = {"candidate_handle": candidate, "revision_id": None}
    captured = action(source, "capture_wiki_page", capture_args, "capture", refs={candidate})
    assert "founded by Élan" in captured["units"][0]["text"]
    assert captured["content_status"] == "partial"
    assert len(source.view.capture_digests) == 2 and len(requests) == 2
    assert source.discovered_documents[captured["document"]["document_id"]]["name"] == "Other"
    assert source.library.record(old_id)["text"] == old["units"][0]["text"]
    new_id = captured["units"][0]["evidence_id"]
    restarted = session(tmp_path, live=True)
    assert len(restarted.view.capture_digests) == 1  # Objects alone never admit a source.
    read(restarted)
    assert action(restarted, "list_source_links", args, "links") == links
    assert action(restarted, "capture_wiki_page", capture_args, "capture", refs={candidate}) == captured
    assert restarted.library.record(new_id)["text"] == captured["units"][0]["text"]
    assert len(requests) == 2
    reread = action(restarted, "reread_evidence", {"evidence_id": old_id}, "reread", refs={old_id})
    assert reread["units"][0]["text"] == old["units"][0]["text"]


def test_wiki_search_is_a_lead_and_unavailable_replays_without_http(tmp_path):
    source = session(tmp_path, live=True)
    requests = mock_wiki(source)
    found = action(source, "wiki_search", {"query": "school", "limit": 2}, "wiki")
    assert found["snippets_are_evidence"] is False
    candidate = found["results"][0]["candidate_handle"]
    mock_wiki(source, blocked=True)
    args = {"candidate_handle": candidate, "revision_id": None}
    unavailable = action(source, "capture_wiki_page", args, "capture", refs={candidate})
    assert unavailable["status"] == "unavailable" and unavailable["reason"] == "http_403"
    restarted = session(tmp_path, live=True)
    action(restarted, "wiki_search", {"query": "school", "limit": 2}, "wiki")
    assert action(restarted, "capture_wiki_page", args, "capture", refs={candidate}) == unavailable
    assert len(requests) == 1


def test_template_search_feedback_names_observed_capture_route(tmp_path):
    from pipeline.research.wiki import WikiUnavailable

    source = session(tmp_path, live=True)
    source.wiki.search = lambda *a, **k: (_ for _ in ()).throw(WikiUnavailable("article_search_scope_excludes_templates"))
    result = action(source, "wiki_search", {"query": "template", "limit": 2}, "template-search")
    assert result["reason"] == "article_search_scope_excludes_templates"
    assert "capture_wiki_page" in result["guidance"] and "observed" in result["guidance"]
    assert not source.candidates
    invalid = action(source, "capture_wiki_page", {"candidate_handle": "invented", "revision_id": None}, "invented", refs={"invented"})
    assert invalid["status"] == "invalid_request"


def test_source_view_results_cannot_replay_out_of_order(tmp_path):
    source = session(tmp_path, live=True)
    mock_wiki(source)
    found = action(source, "wiki_search", {"query": "school", "limit": 2}, "wiki")
    candidate = found["results"][0]["candidate_handle"]
    action(source, "capture_wiki_page", {"candidate_handle": candidate, "revision_id": None}, "capture", refs={candidate})
    action(source, "search_sources", {"query": "Other", "limit": 2}, "after")
    restarted = session(tmp_path, live=True)
    with pytest.raises(SourceSessionError, match="original view order"):
        action(restarted, "search_sources", {"query": "Other", "limit": 2}, "after")


def test_result_tampering_is_rejected(tmp_path):
    source = session(tmp_path)
    read(source)
    path = source.directory / "results/read.json"
    receipt = json.loads(path.read_text())
    receipt["result"]["units"][0]["text"] = "Changed"
    path.write_text(json.dumps(receipt))
    with pytest.raises(SourceSessionError, match="result changed"):
        read(session(tmp_path))
