from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.context_window import ReadRestriction, ReadWindow, original_result_present
from pipeline.research.normalization import normalize_html, normalize_wikitext
from pipeline.research.observations import INSPECTION_TOOLS
from pipeline.research.tools import SourceSession, SourceSessionError
from pipeline.research.wiki import WikiUnavailable


def make_session(tmp_path: Path, *, text: str | None = None, html: bool = False,
                 guide_v2: bool = True, live: bool = False) -> SourceSession:
    directory = tmp_path / "sources"
    store = CaptureStore(directory / "objects")
    text = text or '''== Encounters ==
{| class="wikitable"
! Name !! Role
|-
| [[Lilian Voss]] || An ally seeking vengeance.
|}
{{Scholomance encounters|image=Scholomance.jpg}}
[[File:Scholomance.jpg|The academy]]
== Story ==
The road leads to [[Andorhal]].
'''
    raw = store.put_raw(text.encode())
    normalizer = normalize_html if html else normalize_wikitext
    cap = normalizer(text, identity=SourceIdentity(wiki_id="warcraft_en", page_id=42,
        canonical_title="Scholomance", canonical_url="https://warcraft.wiki.gg/wiki/Scholomance", revision_id=123),
        raw_object_hash=raw)
    store.put_capture(cap)
    return SourceSession(directory, base_view=SourceView(capture_digests=(cap.digest,)), guide_v2=guide_v2, live=live)


def inspect(session: SourceSession, name: str = "inspect_roster", *, op: str = "inspect", **kwargs: Any) -> dict[str, Any]:
    doc = next(iter(session.library.documents))
    arguments = {"document_id": doc, "selection": None, "start": 0, "max_chars": 6000, **kwargs}
    return session.execute(name, arguments, operation_id=op, role="source-research", documents={doc}, references=set())


def test_tools_are_explicit_profile_only_and_old_policy_is_unchanged(tmp_path: Path) -> None:
    old = make_session(tmp_path, guide_v2=False)
    assert not INSPECTION_TOOLS.intersection(tool["name"] for tool in old.tool_schemas())
    assert "guide_source_observations" not in json.loads((old.directory / "policy.json").read_text())
    assert old.wiki.allow_templates is False
    with pytest.raises(WikiUnavailable, match="unavailable_article"):
        old.wiki._page({"query": {"pages": [{"pageid": 777, "title": "Template:Example", "ns": 10}]}}, "test")
    denied = inspect(old)
    assert denied["status"] == "invalid_request" and not denied.get("units")
    with pytest.raises(SourceSessionError, match="policy changed"):
        make_session(tmp_path, guide_v2=True)
    new = make_session(tmp_path / "new")
    assert INSPECTION_TOOLS.issubset(tool["name"] for tool in new.tool_schemas())
    assert json.loads((new.directory / "policy.json").read_text())["guide_source_observations"] == "guide_source_observations.v1"


def test_roster_returns_original_table_scope_links_and_template_gap_without_verdicts(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    result = inspect(session)
    assert result["acquisition_format"] == "revision_wikitext"
    assert original_result_present(result)
    linked = next(obs for obs in result["observations"] if any(link["target_title"] == "Lilian Voss" for link in obs["links"]))
    assert linked["table"]["column"] == 0
    assert linked["table"]["row"] == 1
    assert linked["headings"] == ["Encounters"]
    assert any(scope["kind"] == "table_header" and scope["text"].strip() == "Name" for scope in linked["scoped_context"])
    gap = next(gap for obs in result["observations"] for gap in obs["transclusion_gaps"])
    assert gap["template_title"] == "Template:Scholomance encounters"
    assert "expansion" in gap["reason"]
    assert not any(key in linked for key in ["hostility", "current", "significance", "required", "audience"])
    for unit in result["units"]:
        pointer = session.library.pointer_for(unit["evidence_id"])
        assert pointer and session.library.resolve(pointer)["text"] == unit["text"]
    session.close()


def test_partial_read_never_attaches_unread_link_and_resumes_same_selection(tmp_path: Path) -> None:
    session = make_session(tmp_path, text="The road leads to [[Andorhal]].")
    result = inspect(session, max_chars=8)
    assert result["continuation"]["start"] == 8
    assert not result["observations"][0]["links"]
    next_read = inspect(session, op="next", start=8)
    assert next_read["observations"][0]["links"][0]["target_title"] == "Andorhal"
    assert next_read["observations"][0]["links"][0]["excerpt_start"] >= 0
    assert next_read["observations"][0]["links"][0]["link_is_lore_evidence"] is False


def test_media_reads_only_retained_originals_and_fields(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    result = inspect(session, "inspect_media")
    assert any(obs["media_leads"] for obs in result["observations"])
    field = next(field for field in session.library._captures[next(iter(session.library.documents))].fields if field.name == "image")
    field_read = inspect(session, "inspect_media", op="field", selection=f"field:{field.id}")
    obs = field_read["observations"][0]
    assert obs["field"]["name"] == "image"
    assert obs["literal_media_names"][0]["text"] == "Scholomance.jpg"
    assert field_read["units"][0]["text"] == "Scholomance.jpg"
    assert "licensing" in result["media_limitations"][-1]


def test_rendered_table_preserves_local_tab_and_edition_and_image_gap(tmp_path: Path) -> None:
    session = make_session(tmp_path, html=True, text='''<div class="mw-parser-output">
<h2>Residents</h2><div class="tabbertab" title="Current" data-edition="Retail">
<table><tr><th>Name</th><th>Context</th></tr><tr><td><a href="/wiki/Lilian_Voss">Lilian Voss</a></td><td>Ally</td></tr></table>
<img src="/images/secret.jpg" alt="Secret identity" /></div><p>Elsewhere.</p></div>''')
    result = inspect(session, "inspect_media")
    row = next(obs for obs in result["observations"] if obs["links"])
    assert any(scope["kind"] == "tab" and scope["text"] == "Current" for scope in row["scoped_context"])
    assert any(scope["kind"] == "edition" and scope["text"] == "Retail" for scope in row["scoped_context"])
    assert "secret.jpg" not in json.dumps(result)
    assert "src attributes" in " ".join(result["media_limitations"])
    elsewhere = next(unit for unit in result["units"] if unit["text"] == "Elsewhere.")
    assert not any(scope["kind"] in {"tab", "edition"} for scope in elsewhere["context_spans"])


def test_permission_journal_replay_and_no_implicit_acquisition(tmp_path: Path) -> None:
    session = make_session(tmp_path)
    doc = next(iter(session.library.documents))
    args = {"document_id": doc, "selection": None, "start": 0, "max_chars": 6000}
    denied = session.execute("inspect_roster", args, operation_id="denied", role="source-research", documents=set(), references=set())
    assert denied["status"] == "invalid_request" and not denied.get("units")
    first = inspect(session)
    assert session.view.capture_digests == (first["capture_digest"],)
    assert not (session.directory / "acquisitions").exists()
    replay = make_session(tmp_path)
    assert inspect(replay) == first
    unit = first["units"][0]
    assert replay.library.record(unit["evidence_id"])["text"] == unit["text"]
    with pytest.raises(SourceSessionError, match="permission changed"):
        replay.execute("inspect_roster", args, operation_id="inspect", role="source-research", documents=set(), references=set())


@pytest.mark.parametrize("name", sorted(INSPECTION_TOOLS))
def test_context_window_treats_inspection_as_original_with_safe_smaller_read_fallback(name: str) -> None:
    args = {"document_id": "doc-1", "selection": "block:2", "start": 3, "max_chars": 100}
    restriction = ReadRestriction.from_read(name, args, max_chars=50)
    assert restriction.tool_name == "read_source" and restriction.selection == "block:2"
    state = ReadWindow("await_original")
    state.validate_call(name, args)
    next_state = state.observe(name=name, arguments=args, result={}, offered=False,
        above_soft=True, oversized=True, turns_remaining=3, smaller_retry=restriction)
    assert next_state.mode == "retry_smaller"
    restriction.validate_call("read_source", {**args, "max_chars": 50})
    assert state.observe(name=name, arguments=args, result={"units": []}, offered=True,
        above_soft=True, oversized=False, turns_remaining=3).mode == "must_submit"


def test_structural_observations_are_bounded_with_explicit_followup(tmp_path: Path) -> None:
    session = make_session(tmp_path, text="\n\n".join(f"A paragraph {index}." for index in range(35)))
    result = inspect(session, "inspect_story_structure")
    assert len(result["observations"]) == 20 and result["observations_complete"] is False
    followup = result["observation_continuation"]
    continued = inspect(session, "inspect_story_structure", op="more", selection=followup["selection"], start=followup["start"])
    assert continued["units"][0]["text"] == "A paragraph 20."


def test_bulk_quest_fields_share_one_character_cap_and_resume_literal_proof(tmp_path: Path) -> None:
    session = make_session(tmp_path, text="{{Questbox|id=101|side=Alliance|previous=[[A]] and [[B]]|next=[[C]]|start=[[Lysa]]|unused=}}")
    doc = next(iter(session.library.documents))

    def bulk(op: str, start: int = 0, limit: int = 20, max_chars: int = 6000, docs=None):
        return session.execute("inspect_quest_fields", {"document_id": doc, "start": start, "limit": limit, "max_chars": max_chars},
            operation_id=op, role="story-research", documents={doc} if docs is None else docs, references=set())

    first = bulk("first", limit=2)
    assert [unit["field_name"] for unit in first["units"]] == ["id", "side"]
    assert first["next_start"] == 2
    second = bulk("second", start=2)
    assert second["units"][0]["text"] == "[[A]] and [[B]]"
    assert second["result_complete"] and second["next_start"] is None
    clipped = bulk("clipped", max_chars=6)
    assert sum(len(unit["text"]) for unit in clipped["units"]) == 6
    assert clipped["partial_fields"] and not clipped["result_complete"]
    assert clipped["partial_fields"][0]["selection"].startswith("field:")
    assert clipped["partial_fields"][0]["start"] > 0
    assert clipped["partial_fields"][0]["complete_reread"]["start"] == 0
    for unit in first["units"] + second["units"]:
        assert session.library.resolve(session.library.pointer_for(unit["evidence_id"]))["text"] == unit["text"]
    assert bulk("denied", docs=set())["status"] == "invalid_request"
    assert bulk("over-cap", max_chars=6001)["status"] == "invalid_request"
    assert bulk("first", limit=2) == first
    state = ReadWindow("await_original")
    state.validate_call("inspect_quest_fields", {"document_id": doc, "start": 0, "limit": 20, "max_chars": 6000})
    assert state.observe(name="inspect_quest_fields", arguments={}, result=first, offered=True, above_soft=True,
                         oversized=False, turns_remaining=3).mode == "must_submit"


@pytest.mark.parametrize("namespace", [10, 6, 14])
def test_observed_template_is_explicit_capture_capability_with_exact_replay(tmp_path: Path, namespace: int) -> None:
    session = make_session(tmp_path, live=True, text="{{Scholomance encounters}}")
    requests = []

    def response(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        requests.append(params)
        assert params.get("list") != "search"  # No namespace-zero search workaround.
        page: dict[str, Any] = {"pageid": 777, "title": "Template:Scholomance encounters", "ns": namespace,
                               "revisions": [{"revid": 888, "timestamp": "2026-11-19T00:00:00Z"}]}
        if "revids" in params:
            page["revisions"][0]["slots"] = {"main": {"contentmodel": "wikitext", "contentformat": "text/x-wiki",
                                                      "content": "[[Lilian Voss]] stands beside the academy."}}
        return httpx.Response(200, json={"query": {"pages": [page]}})

    session.wiki.client.close()
    session.wiki.client = httpx.Client(transport=httpx.MockTransport(response))
    result = inspect(session)
    assert requests == []  # Register is local; inspect never fetches linked content.
    gap = result["observations"][0]["transclusion_gaps"][0]
    link = result["observations"][0]["links"][0]
    assert link["url"] == "https://warcraft.wiki.gg/wiki/Template:Scholomance_encounters"
    handle = gap["candidate_handle"]
    assert handle == link["candidate_handle"]
    assert any(row["candidate_handle"] == handle for row in session.discovery_leads()["wiki_candidates"])
    assert "Lilian Voss" not in json.dumps(result)
    args = {"candidate_handle": handle, "revision_id": None}
    denied = session.execute("capture_wiki_page", args, operation_id="denied-capture", role="source-research",
                             documents=set(), references=set())
    assert denied["status"] == "invalid_request" and requests == []
    captured = session.execute("capture_wiki_page", args, operation_id="capture", role="source-research",
                               documents=set(), references={handle})
    if namespace == 10:
        assert "Lilian Voss" in captured["units"][0]["text"]
        assert len(requests) == 2 and len(session.view.capture_digests) == 2
        captured_doc = captured["document"]["document_id"]
        assert session.library._captures[captured_doc].acquisition_format == "revision_wikitext"
        assert json.loads((session.wiki.folder / "state.json").read_text())["policy"]["allowed_namespaces"] == [0, 10]
    else:
        assert captured["status"] == "unavailable" and captured["reason"] == "unavailable_article"
        assert len(requests) == 1 and len(session.view.capture_digests) == 1
    count = len(requests)
    restarted = make_session(tmp_path, live=True, text="{{Scholomance encounters}}")
    assert inspect(restarted) == result
    assert restarted.discovery_leads()["wiki_candidates"][0]["candidate_handle"] == handle
    assert restarted.execute("capture_wiki_page", args, operation_id="capture", role="source-research",
                              documents=set(), references={handle}) == captured
    assert len(requests) == count
    session.close()
    restarted.close()
