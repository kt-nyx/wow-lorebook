"""Standard wiki acquisition retains failures and exact pinned source identity."""

import json

import httpx
import pytest

from pipeline.research.captures import CaptureStore
from pipeline.research.wiki import WikiClient, WikiUnavailable


def _client(tmp_path, handler, **kwargs):
    store = CaptureStore(tmp_path / "sources")
    return WikiClient(store, client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs)


def _metadata(title="The Grove", page_id=11):
    return {"query": {"pages": [{"pageid": page_id, "ns": 0, "title": title,
        "revisions": [{"revid": 31, "timestamp": "2026-01-01T00:00:00Z"}]}]}}


def _content(page_id=11, revision_id=31):
    return {"query": {"pages": [{"pageid": page_id, "ns": 0, "title": "The Grove", "revisions": [{
        "revid": revision_id, "timestamp": "2026-01-01T00:00:00Z", "slots": {"main": {
            "contentmodel": "wikitext", "contentformat": "text/x-wiki",
            "content": "{{Infobox zone|name=The Grove}}\nA woodland.\n== History ==\nKeepers planted 魔法 trees.",
        }}}]}]}}


@pytest.mark.parametrize("title", ["Template:Zone quests", "Template:Instance roster", "Template:Storylines"])
def test_template_search_reports_scope_without_registering_capability(tmp_path, title):
    def serve(request):
        assert request.url.params["srnamespace"] == "0"
        return httpx.Response(200, json={"query": {"search": [{"pageid": 11, "ns": 10, "title": title}]}})

    client = _client(tmp_path, serve, allow_templates=True)
    with pytest.raises(WikiUnavailable, match="article_search_scope_excludes_templates"):
        client.search("quests")
    assert not client._candidates


@pytest.mark.parametrize("row", [{"pageid": 0, "ns": 10, "title": "Template:Bad"},
    {"pageid": 1, "ns": 14, "title": "Category:Zones"}, {"pageid": 1, "ns": 0, "title": "https://evil.invalid/x"},
    {"pageid": 1, "ns": 10, "title": ""}, {"pageid": True, "ns": 0, "title": "Bad"}])
def test_malformed_or_disallowed_search_identity_stays_rejected(tmp_path, row):
    client = _client(tmp_path, lambda request: httpx.Response(200, json={"query": {"search": [row]}}))
    with pytest.raises(WikiUnavailable, match="invalid_search_identity"):
        client.search("quests")
    assert not client._candidates


def test_search_resolve_raw_capture_and_restart_replay(tmp_path):
    requests = []

    def serve(request):
        requests.append(request)
        assert "Lorebook" in request.headers["user-agent"]
        assert "authorization" not in request.headers and "cookie" not in request.headers
        params = request.url.params
        if params.get("list") == "search":
            return httpx.Response(200, json={"query": {"search": [{"pageid": 11, "ns": 0, "title": "The Grove", "snippet": "Discovery only"}]}})
        return httpx.Response(200, json=_content() if params.get("prop") == "revisions" else _metadata())

    client = _client(tmp_path, serve)
    candidate = client.search("Grove", operation_id="search")[0]
    acquired = client.capture(candidate.handle, mode="revision_wikitext", operation_id="capture")
    assert acquired.capture.identity.source_id == "mw:warcraft-en:11"
    assert acquired.capture.identity.revision_key == "mw:31"
    assert acquired.capture.content_status == "partial"  # Unexpanded source template is explicit.
    assert any("魔法" in block.text for block in acquired.capture.blocks)
    assert len(requests) == 3
    stored = client.store.get_capture(acquired.capture_digest)
    assert stored == acquired.capture
    # Exact receipts survive a client restart; no second GET or newer revision.
    restarted = _client(tmp_path, lambda r: pytest.fail("A saved source operation repeated its GET"))
    observed = restarted.search("Grove", operation_id="search")[0]
    again = restarted.capture(observed.handle, mode="revision_wikitext", operation_id="capture")
    assert again.capture_digest == acquired.capture_digest


@pytest.mark.parametrize("page_id,revision_id", [(12, 31), (11, 32)])
def test_wrong_canonical_page_or_revision_never_becomes_capture(tmp_path, page_id, revision_id):
    def serve(request):
        return httpx.Response(200, json=_content(page_id, revision_id) if request.url.params.get("prop") == "revisions" else _metadata())

    client = _client(tmp_path, serve)
    candidate = client.register("The Grove")
    with pytest.raises(WikiUnavailable, match="revision_identity_mismatch"):
        client.capture(candidate.handle, mode="revision_wikitext", operation_id="bad")
    assert not client.store.capture_digests()


def test_rendered_challenge_is_retained_and_never_switches_modes(tmp_path):
    calls = []

    def serve(request):
        calls.append(request)
        if request.url.params.get("action") == "parse":
            return httpx.Response(403, content=b"challenge, not an article", headers={"cf-mitigated": "challenge", "set-cookie": "not retained"})
        return httpx.Response(200, json=_metadata())

    client = _client(tmp_path, serve)
    candidate = client.register("The Grove")
    with pytest.raises(WikiUnavailable, match="http_403"):
        client.capture(candidate.handle, mode="rendered_html", operation_id="blocked")
    assert len(calls) == 2 and not client.store.capture_digests()
    receipt = json.loads((client.folder / "blocked-content.json").read_text())
    assert receipt["headers"]["cf-mitigated"] == "challenge" and "set-cookie" not in receipt["headers"]
    assert client.store.get_raw(receipt["body_sha256"]) == b"challenge, not an article"
    with pytest.raises(WikiUnavailable, match="http_403"):
        client.capture(candidate.handle, mode="rendered_html", operation_id="blocked")
    assert len(calls) == 2


def test_foreign_handles_origins_and_unsupported_mode_do_not_dispatch(tmp_path):
    client = _client(tmp_path, lambda r: pytest.fail("Unregistered/foreign request dispatched"))
    with pytest.raises(ValueError, match="not registered"):
        client.resolve("wiki-forged")
    for value in ["https://evil.test/wiki/The_Grove", "https://user:password@warcraft.wiki.gg/wiki/The_Grove"]:
        with pytest.raises(ValueError):
            client.register(value)
    with pytest.raises(ValueError):
        client.capture(client.register("The Grove").handle, mode="automatic")


def test_api_error_missing_article_and_attempt_cap_are_honest_failures(tmp_path):
    calls = []

    def serve(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, json={"error": {"code": "maxlag"}})
        return httpx.Response(200, json={"query": {"pages": [{"ns": 0, "title": "Missing", "missing": True}]}})

    client = _client(tmp_path, serve, max_attempts=2)
    candidate = client.register("Missing")
    with pytest.raises(WikiUnavailable, match="mediawiki_error"):
        client.resolve(candidate.handle, operation_id="one")
    with pytest.raises(WikiUnavailable, match="unavailable_article"):
        client.resolve(candidate.handle, operation_id="two")
    with pytest.raises(WikiUnavailable, match="limit reached"):
        client.resolve(candidate.handle, operation_id="three")
    assert len(calls) == 2 and not client.store.capture_digests()
    assert json.loads((client.folder / "state.json").read_text())["attempts"] == 2


def test_metadata_identity_switch_requires_verified_redirect(tmp_path):
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(200, json=_metadata(page_id=12))

    client = _client(tmp_path, serve)
    candidate = client.register("The Grove", page_id=11)
    with pytest.raises(WikiUnavailable, match="canonical_identity_mismatch"):
        client.capture(candidate.handle, mode="revision_wikitext", operation_id="switched")
    assert len(calls) == 1 and not client.store.capture_digests()


def test_verified_redirect_and_page_move_keep_canonical_identity(tmp_path):
    def serve(request):
        if request.url.params.get("prop") == "revisions":
            return httpx.Response(200, json=_content())
        result = _metadata()
        if request.url.params.get("pageids") == "9":
            result["query"]["redirects"] = [{"from": "Old Woods", "to": "The Grove"}]
        return httpx.Response(200, json=result)

    client = _client(tmp_path, serve)
    alias = client.register("Old Woods", page_id=9)
    redirected = client.capture(alias.handle, mode="revision_wikitext", operation_id="redirect")
    moved = client.capture(client.register("Former Title", page_id=11).handle,
                           mode="revision_wikitext", operation_id="move")
    assert redirected.capture.identity.page_id == 11 and redirected.capture.identity.canonical_title == "The Grove"
    assert redirected.capture_digest == moved.capture_digest


def test_rendered_capture_retains_html_and_json_origins(tmp_path):
    def serve(request):
        if request.url.params.get("action") == "parse":
            return httpx.Response(200, json={"parse": {"pageid": 11, "revid": 31, "title": "The Grove",
                "text": "<h2>History</h2><p>Keepers planted trees.</p>",
                "categories": [{"category": "Woodlands"}]}})
        return httpx.Response(200, json=_metadata())

    client = _client(tmp_path, serve)
    capture = client.capture(client.register("The Grove").handle, mode="rendered_html", operation_id="render").capture
    assert len(capture.raw_object_refs) == 2
    assert any(item.value == "Woodlands" and item.provenance == "captured_render" for item in capture.categories)
    title = next(field for field in capture.fields if field.id == "source:canonical_title")
    assert title.text == "The Grove" and title.origins[0].locator == "$.parse.title"
    for block in capture.blocks:
        for origin in block.origins:
            assert b"<p>" in client.store.get_raw(origin.raw_sha256)


def test_shared_objects_keep_run_owned_acquisition_limits(tmp_path):
    store = CaptureStore(tmp_path / "shared")
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(200, json=_metadata())

    transport = httpx.Client(transport=httpx.MockTransport(serve))
    first = WikiClient(store, client=transport, max_attempts=1, acquisition_dir=tmp_path / "run-one")
    second = WikiClient(store, client=transport, max_attempts=2, acquisition_dir=tmp_path / "run-two")
    first.resolve(first.register("The Grove").handle)
    second.resolve(second.register("The Grove").handle)
    with pytest.raises(WikiUnavailable, match="limit reached"):
        first.resolve(first.register("The Grove").handle)
    assert len(calls) == 2
    assert json.loads((first.folder / "state.json").read_text())["attempts"] == 1
    assert json.loads((second.folder / "state.json").read_text())["attempts"] == 1
