"""Acquire registered wiki articles through explicit, recorded MediaWiki modes.

Search results are discovery leads. Only verified revision content becomes a
capture. The client never follows arbitrary URLs or substitutes raw wikitext
after a blocked rendered request. Every response body precedes interpretation.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit

import httpx

from pipeline.research.captures import (
    CaptureStore,
    CategoryRecord,
    ContextOrigin,
    FieldRecord,
    SourceCaptureV1,
    SourceIdentity,
)
from pipeline.research.runtime import atomic_json, digest, run_lock, safe_id

Mode = Literal["revision_wikitext", "rendered_html"]
_SAFE_HEADERS = {"date", "etag", "last-modified", "cache-control", "retry-after", "content-type",
                 "content-length", "cf-mitigated", "location"}


class WikiUnavailable(RuntimeError):
    def __init__(self, reason: str, receipt_id: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.receipt_id = reason, receipt_id


@dataclass(frozen=True)
class WikiCandidate:
    handle: str
    title: str
    page_id: int | None = None
    snippet: str | None = None


@dataclass(frozen=True)
class WikiAcquisition:
    capture_digest: str
    capture: SourceCaptureV1
    receipt_id: str


class WikiClient:
    """One approved origin, bounded GETs, immutable bodies and exact replay."""

    def __init__(self, store: CaptureStore, *, origin: str = "https://warcraft.wiki.gg",
                 wiki_id: str = "warcraft-en", user_agent: str = "Lorebook/0.1 (lore research)",
                 max_attempts: int = 50, max_bytes: int = 2_000_000,
                 deadline: float | None = None, client: httpx.Client | None = None,
                 acquisition_dir: Path | None = None, allow_templates: bool = False,
                 claim_attempt: Callable[[str], None] | None = None) -> None:
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.port not in {None, 443} or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("A wiki origin must be a plain approved HTTPS origin")
        if min(max_attempts, max_bytes) < 1 or not user_agent.strip():
            raise ValueError("Positive source limits and a genuine project User-Agent are required")
        self.store, self.origin, self.wiki_id = store, origin.rstrip("/"), wiki_id
        self.max_attempts, self.max_bytes, self.deadline = max_attempts, max_bytes, deadline
        self.user_agent = user_agent
        self.allow_templates = allow_templates
        self.claim_attempt = claim_attempt
        # Shared immutable objects can serve many runs. Attempt limits/deadlines
        # and HTTP operation identity belong to a particular run's journal.
        self.folder = acquisition_dir or store.root / "acquisitions"
        self.client = client or httpx.Client(timeout=20, follow_redirects=False)
        self._owns_client = client is None
        self._candidates: dict[str, WikiCandidate] = {}

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def register(self, title_or_url: str, *, page_id: int | None = None, snippet: str | None = None) -> WikiCandidate:
        title = title_or_url.strip()
        if title.startswith(("http://", "https://")):
            parsed = urlsplit(title)
            if (f"{parsed.scheme}://{parsed.netloc}" != self.origin or not parsed.path.startswith("/wiki/")
                    or parsed.username or parsed.password or parsed.query):
                raise ValueError("Only article links from the configured wiki may be registered")
            title = unquote(parsed.path.removeprefix("/wiki/"))
        title = title.split("#", 1)[0].replace("_", " ").strip()
        if not title or len(title) > 256 or any(ord(char) < 32 for char in title):
            raise ValueError("Invalid wiki article title")
        if page_id is not None and (type(page_id) is not int or page_id <= 0):
            raise ValueError("Invalid observed page identity")
        handle = "wiki-" + digest({"wiki": self.wiki_id, "origin": self.origin, "title": title,
                                   "page_id": page_id})[:20]
        candidate = WikiCandidate(handle, title, page_id, snippet)
        self._candidates[handle] = candidate
        return candidate

    def _request(self, parameters: dict[str, Any], operation_id: str | None = None) -> tuple[dict[str, Any], str, str]:
        params = {"format": "json", "formatversion": 2, "maxlag": 5, **parameters}
        request: dict[str, Any] = {"url": self.origin + "/api.php", "parameters": params, "user_agent": self.user_agent}
        fingerprint = digest(request)
        with run_lock(self.folder):
            policy = {"origin": self.origin, "wiki_id": self.wiki_id, "max_attempts": self.max_attempts,
                      "max_bytes": self.max_bytes, "deadline": self.deadline, "user_agent": self.user_agent}
            if self.allow_templates:
                policy["allowed_namespaces"] = [0, 10]
            if self.claim_attempt is not None:
                policy["shared_source_guard"] = "source_http.v1"
            state_path = self.folder / "state.json"
            state: dict[str, Any] = (json.loads(state_path.read_text(encoding="utf-8"))
                                     if state_path.exists() else {"policy": policy, "attempts": 0})
            if state["policy"] != policy:
                raise WikiUnavailable("Source limits/origin changed during resume")
            selected = safe_id(operation_id) if operation_id is not None else f"source-{state['attempts'] + 1:06d}"
            receipt_path = self.folder / f"{selected}.json"
            if receipt_path.exists():
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                if receipt["fingerprint"] != fingerprint:
                    raise WikiUnavailable("Source operation identity changed", selected)
                if receipt["status"] == "dispatching":
                    raise WikiUnavailable("Source dispatch was interrupted; use a new bounded attempt", selected)
                if receipt["status"] != "received":
                    raise WikiUnavailable(receipt["status"], selected)
                body = self.store.get_raw(receipt["body_sha256"])
            else:
                if state["attempts"] >= self.max_attempts or (self.deadline is not None and time.time() >= self.deadline):
                    raise WikiUnavailable("Source attempt/deadline limit reached")
                if self.claim_attempt is not None:
                    self.claim_attempt(selected)
                state["attempts"] += 1
                atomic_json(state_path, state)
                receipt = {"schema_version": "wiki_acquisition.v1", "id": selected, "request": request,
                           "fingerprint": fingerprint, "status": "dispatching", "started_at": time.time()}
                atomic_json(receipt_path, receipt)
                try:
                    response = self.client.get(request["url"], params=params,
                                               headers={"User-Agent": self.user_agent}, follow_redirects=False)
                except httpx.HTTPError as exc:
                    receipt.update(status="transport_failure", error_type=type(exc).__name__, ended_at=time.time())
                    atomic_json(receipt_path, receipt)
                    raise WikiUnavailable("transport_failure", selected) from exc
                body = response.content
                body_hash = self.store.put_raw(body)
                headers = {key: value for key, value in response.headers.items() if key.lower() in _SAFE_HEADERS}
                status = "received"
                if response.status_code != 200:
                    status = f"http_{response.status_code}"
                elif len(body) > self.max_bytes:
                    status = "response_too_large"
                receipt.update(status=status, http_status=response.status_code, headers=headers,
                               body_sha256=body_hash, bytes=len(body), ended_at=time.time())
                atomic_json(receipt_path, receipt)
                if status != "received":
                    raise WikiUnavailable(status, selected)
            try:
                payload = json.loads(body)
            except (ValueError, UnicodeDecodeError) as exc:
                raise WikiUnavailable("non_json_response", selected) from exc
            if not isinstance(payload, dict) or payload.get("error") or payload.get("errors"):
                raise WikiUnavailable("mediawiki_error", selected)
            if payload.get("warnings"):
                raise WikiUnavailable("mediawiki_warning_requires_review", selected)
            return payload, selected, receipt["body_sha256"]

    def search(self, query: str, *, limit: int = 8, operation_id: str | None = None) -> list[WikiCandidate]:
        if not query.strip() or len(query) > 256 or not 1 <= limit <= 20:
            raise ValueError("Wiki search requires a bounded query and result count")
        payload, receipt_id, _ = self._request({"action": "query", "list": "search", "srsearch": query,
                                               "srnamespace": 0, "srlimit": limit}, operation_id)
        query_data = payload.get("query")
        rows = query_data.get("search") if isinstance(query_data, dict) else None
        if not isinstance(rows, list):
            raise WikiUnavailable("invalid_search_response", receipt_id)
        results = []
        for row in rows:
            if (not isinstance(row, dict) or type(row.get("pageid")) is not int or row["pageid"] <= 0
                    or not isinstance(row.get("title"), str) or not row["title"].strip()
                    or any(ord(char) < 32 for char in row["title"]) or len(row["title"]) > 256
                    or row["title"].startswith(("http://", "https://"))):
                raise WikiUnavailable("invalid_search_identity", receipt_id)
            if row.get("ns") == 10 and row["title"].startswith("Template:"):
                raise WikiUnavailable("article_search_scope_excludes_templates", receipt_id)
            if row.get("ns", 0) != 0 or row["title"].startswith("Template:"):
                raise WikiUnavailable("invalid_search_identity", receipt_id)
            results.append(self.register(row["title"], page_id=row["pageid"], snippet=row.get("snippet")))
        return results

    def _candidate(self, handle: str) -> WikiCandidate:
        if handle not in self._candidates:
            raise ValueError("Wiki candidate was not registered by this source service")
        return self._candidates[handle]

    def _page(self, payload: dict[str, Any], receipt_id: str) -> dict[str, Any]:
        query_data = payload.get("query")
        pages = query_data.get("pages") if isinstance(query_data, dict) else None
        if not isinstance(pages, list) or len(pages) != 1:
            raise WikiUnavailable("missing_or_ambiguous_page", receipt_id)
        page = pages[0]
        namespaces = {0, 10} if self.allow_templates else {0}
        if (not isinstance(page, dict) or page.get("missing") or page.get("invalid") or page.get("ns") not in namespaces
                or type(page.get("pageid")) is not int or not isinstance(page.get("title"), str) or not page["title"]):
            raise WikiUnavailable("unavailable_article", receipt_id)
        return page

    def resolve(self, handle: str, *, operation_id: str | None = None) -> SourceIdentity:
        candidate = self._candidate(handle)
        selector = {"pageids": candidate.page_id} if candidate.page_id is not None else {"titles": candidate.title}
        payload, receipt_id, _ = self._request({"action": "query", "prop": "info|revisions", "redirects": 1,
                                               "rvprop": "ids|timestamp", **selector}, operation_id)
        page = self._page(payload, receipt_id)
        if candidate.page_id is not None:
            if page["pageid"] != candidate.page_id and not self._title_path(payload, candidate.title, page["title"], True):
                raise WikiUnavailable("canonical_identity_mismatch", receipt_id)
        elif not self._title_path(payload, candidate.title, page["title"], False):
            raise WikiUnavailable("unrelated_title_response", receipt_id)
        revisions = page.get("revisions", [])
        if len(revisions) != 1 or type(revisions[0].get("revid")) is not int:
            raise WikiUnavailable("missing_revision_identity", receipt_id)
        revision = revisions[0]
        # Lookup aliases belong to the acquisition; canonical material is stable
        # whether it was discovered through a redirect or its current title.
        return SourceIdentity(wiki_id=self.wiki_id, page_id=page["pageid"], canonical_title=page["title"],
                              canonical_url=self.origin + "/wiki/" + quote(page["title"].replace(" ", "_"), safe="/:"),
                              revision_id=revision["revid"], revision_timestamp=revision.get("timestamp"))

    @staticmethod
    def _title_path(payload: dict[str, Any], requested: str, observed: str, require_redirect: bool) -> bool:
        """Accept only explicit API normalization/redirect chains, not resemblance."""
        query = payload.get("query", {})
        edges = [(item.get("from"), item.get("to"), kind == "redirects")
                 for kind in ("normalized", "redirects") for item in query.get(kind, [])
                 if isinstance(item, dict)]
        current, redirected = requested, False
        seen: set[str] = set()
        for _ in range(len(edges) + 1):
            if current == observed and (redirected or not require_redirect):
                return True
            if current in seen:
                return False
            seen.add(current)
            choices = {(target, redirect) for source, target, redirect in edges
                       if source == current and isinstance(target, str)}
            if len(choices) != 1:
                return False
            current, is_redirect = choices.pop()
            redirected |= is_redirect
        return False

    def capture(self, handle: str, *, mode: Mode, revision_id: int | None = None,
                operation_id: str | None = None) -> WikiAcquisition:
        """Acquire the explicitly selected format; a failure never switches it."""
        if mode not in {"revision_wikitext", "rendered_html"}:
            raise ValueError("Select revision_wikitext or rendered_html explicitly")
        self._candidate(handle)
        prefix = safe_id(operation_id) if operation_id else None
        identity = self.resolve(handle, operation_id=f"{prefix}-identity" if prefix else None)
        selected_revision = revision_id if revision_id is not None else identity.revision_id
        if type(selected_revision) is not int or selected_revision <= 0:
            raise ValueError("A positive pinned revision is required")
        from pipeline.research.normalization import normalize_html, normalize_wikitext
        if mode == "revision_wikitext":
            payload, receipt_id, body_hash = self._request({"action": "query", "prop": "revisions",
                "revids": selected_revision, "rvprop": "ids|timestamp|sha1|content", "rvslots": "main"},
                f"{prefix}-content" if prefix else None)
            if payload.get("continue"):
                raise WikiUnavailable("partial_pinned_revision_response", receipt_id)
            page = self._page(payload, receipt_id)
            revisions = page.get("revisions", [])
            if page["pageid"] != identity.page_id or len(revisions) != 1 or revisions[0].get("revid") != selected_revision:
                raise WikiUnavailable("revision_identity_mismatch", receipt_id)
            revision = revisions[0]
            slot = revision.get("slots", {}).get("main", {})
            if (slot.get("contentmodel") != "wikitext" or slot.get("contentformat") != "text/x-wiki"
                    or not isinstance(slot.get("content"), str) or "texthidden" in revision or "contenthidden" in slot):
                raise WikiUnavailable("missing_or_unsupported_revision_content", receipt_id)
            identity = identity.model_copy(update={"revision_id": selected_revision,
                "revision_timestamp": revision.get("timestamp"), "revision_sha1": revision.get("sha1"),
                "canonical_title": page["title"],
                "canonical_url": self.origin + "/wiki/" + quote(page["title"].replace(" ", "_"), safe="/:")})
            capture = normalize_wikitext(slot["content"], identity=identity, raw_object_hash=body_hash,
                                         raw_path="$.query.pages[0].revisions[0].slots.main.content", origin_kind="json")
            title_path = "$.query.pages[0].title"
        elif mode == "rendered_html":
            payload, receipt_id, body_hash = self._request({"action": "parse", "oldid": selected_revision,
                                                            "prop": "text|revid|displaytitle|categories"},
                                                           f"{prefix}-content" if prefix else None)
            parsed = payload.get("parse", {})
            if (not isinstance(parsed, dict) or parsed.get("pageid") != identity.page_id
                    or parsed.get("revid") != selected_revision or not isinstance(parsed.get("text"), str)
                    or not isinstance(parsed.get("title"), str) or not parsed["title"]):
                raise WikiUnavailable("rendered_revision_identity_mismatch", receipt_id)
            identity = identity.model_copy(update={"revision_id": selected_revision,
                "revision_timestamp": identity.revision_timestamp if identity.revision_id == selected_revision else None,
                "canonical_title": parsed["title"],
                "canonical_url": self.origin + "/wiki/" + quote(parsed["title"].replace(" ", "_"), safe="/:")})
            # DOM origins address actual HTML bytes, not the enclosing API JSON.
            # Retain both objects; the receipt binds the exact extraction.
            html_hash = self.store.put_raw(parsed["text"].encode("utf-8"))
            capture = normalize_html(parsed["text"], identity=identity, raw_object_hash=html_hash)
            categories = []
            for index, item in enumerate(parsed.get("categories", [])):
                value = item.get("category", item.get("*")) if isinstance(item, dict) else None
                if not isinstance(value, str):
                    raise WikiUnavailable("invalid_rendered_categories", receipt_id)
                categories.append(CategoryRecord(value=value, provenance="captured_render", origins=(
                    ContextOrigin(raw_sha256=body_hash, locator_kind="json", locator=f"$.parse.categories[{index}]"),)))
            capture = capture.model_copy(update={"raw_object_refs": tuple(sorted({*capture.raw_object_refs, body_hash})),
                                                 "categories": (*capture.categories, *categories)})
            title_path = "$.parse.title"
        else:
            raise ValueError("Select revision_wikitext or rendered_html explicitly")
        title = FieldRecord(id="source:canonical_title", group="source_identity", name="canonical_title",
                            text=identity.canonical_title, origins=(ContextOrigin(
                                raw_sha256=body_hash, locator_kind="json", locator=title_path),))
        capture = capture.model_copy(update={"fields": (*capture.fields, title)})
        capture_digest = self.store.put_capture(capture)
        return WikiAcquisition(capture_digest, capture, receipt_id)
