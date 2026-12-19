"""Reference ownership survives the ordinary research tools and frozen old evidence."""

from __future__ import annotations

import base64
import json
from hashlib import sha256
from pathlib import Path

import httpx
import pytest

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceCaptureV1, SourceIdentity, SourceView
from pipeline.research.normalization import normalize_html, normalize_wikitext
from pipeline.research.tools import SourceSession
from pipeline.research.wiki import WikiClient

FIXTURE = Path(__file__).parent / "fixtures/source-reference-v2.json"
IDENTITY = SourceIdentity(
    wiki_id="warcraft-en", page_id=1001, revision_id=2002,
    canonical_title="Fictional reference audit",
    canonical_url="https://warcraft.wiki.gg/wiki/Fictional_reference_audit",
)


def capture_in(store: CaptureStore, text: str, *, html: bool = False) -> SourceCaptureV1:
    normalizer = normalize_html if html else normalize_wikitext
    capture = normalizer(text, identity=IDENTITY, raw_object_hash=store.put_raw(text.encode()))
    store.put_capture(capture)
    return capture


def source_contexts(session: SourceSession, block_id: str, *, operation: str = "claim"):
    document = next(iter(session.library.documents))
    source = session.execute("read_source", {
        "document_id": document, "selection": block_id, "start": 0, "max_chars": 6000,
    }, operation_id=operation, role="source-research", documents={document}, references=set())
    contexts = []
    for index, handle in enumerate(source["units"][0]["context_handles"]):
        context = session.execute("read_context", {
            "handle": handle, "start": 0, "max_chars": 6000,
        }, operation_id=f"{operation}-context-{index}", role="source-research",
            documents={document}, references={handle})["units"][0]
        if context["kind"] == "source_reference":
            contexts.append(context)
    return source, contexts


def test_grouped_reference_public_tool_resolves_only_its_own_original(tmp_path):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store,
        'First claim<ref name="same" group="note">First [[Alpha|source]].</ref>.\n\n'
        'Second claim<ref name="same" group="cite">Second [[Beta|source]].</ref>.')
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        for index, (claim, expected, title) in enumerate([
            ("First claim.", "First source.", "Alpha"), ("Second claim.", "Second source.", "Beta"),
        ]):
            block = next(block for block in capture.blocks if block.text == claim)
            _, contexts = source_contexts(session, block.id, operation=f"claim-{index}")
            assert len(contexts) == 1
            context = contexts[0]
            assert context["text"] == expected
            assert context["pointer_status"] == "context_only"
            assert context["unavailable"] is False
            assert len(context["block_ids"]) == 1
            assert [link["url"] for link in context["links"]] == [f"https://warcraft.wiki.gg/wiki/{title}"]
            document = next(iter(session.library.documents))
            note = session.execute("read_source", {
                "document_id": document, "selection": context["block_ids"][0], "start": 0, "max_chars": 6000,
            }, operation_id=f"note-{index}", role="source-research", documents={document}, references=set())
            assert note["units"][0]["text"] == expected
            assert session.library.pointer_for(note["units"][0]["evidence_id"]) is not None
    finally:
        session.close()


@pytest.mark.parametrize("name_attr", ["name", "NAME"])
def test_reference_attribute_keys_are_case_insensitive_without_borrowing_into_default_group(tmp_path, name_attr):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store,
        f'A<ref {name_attr}="same" GROUP="note">Named [[Alpha|source]].</ref>.\n\n'
        'B<ref name="same"/>.')
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        first = next(block for block in capture.blocks if block.text == "A.")
        _, named = source_contexts(session, first.id, operation="named")
        assert [context["text"] for context in named] == ["Named source."]
        second = next(block for block in capture.blocks if block.text == "B.")
        _, default = source_contexts(session, second.id, operation="default")
        assert len(default) == 1 and default[0]["unavailable"] is True
        assert default[0]["block_ids"] == [] and default[0]["links"] == []
        assert "Named source." not in default[0]["text"]
    finally:
        session.close()


@pytest.mark.parametrize("source,expected", [
    ('A<ref group="no&#116;e" name="sa&#109;e">One.</ref> B<ref group="note" name="same"/>', ["One.", "One."]),
    ('A<ref group=" \t note \r " name=" same ">One.</ref> B<ref group="note" name="same"/>', ["One.", "One."]),
    ('A<ref group="&amp;#116;" name="same">Encoded.</ref> B<ref group="t" name="same">Letter.</ref>'
     ' C<ref group="&#116;" name="same"/> D<ref group="&amp;#116;" name="same"/>',
     ["Encoded.", "Letter.", "Letter.", "Encoded."]),
    ('A<ref group="&notable;" name="same">Literal.</ref> B<ref group="¬able;" name="same">Other.</ref>'
     ' C<ref group="&notable;" name="same"/>', ["Literal.", "Other.", "Literal."]),
    ('A<ref group="&not" name="same">Literal.</ref> B<ref group="¬" name="same">Other.</ref>'
     ' C<ref group="&not" name="same"/>', ["Literal.", "Other.", "Literal."]),
    ('A<ref group="&#32;note&#32;" name="same">Encoded spaces.</ref>'
     ' B<ref group="note" name="same">Plain.</ref> C<ref group=" note " name="same"/>',
     ["Encoded spaces.", "Plain.", "Plain."]),
    ('A<ref group="note" name="one&colon;two">One.</ref> B<ref group="note" name="one:two"/>', ["One.", "One."]),
    ('A<ref group="&#0;" name="same">One.</ref> B<ref group="�" name="same"/>', ["One.", "One."]),
])
def test_literal_reference_values_use_one_pass_decoding_in_public_tools(tmp_path, source, expected):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store, source)
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        _, contexts = source_contexts(session, "block:0")
        assert [context["text"] for context in contexts] == expected
        assert all(context["unavailable"] is False and context["pointer_status"] == "context_only" for context in contexts)
    finally:
        session.close()


def test_literal_whitespace_equivalent_reference_definitions_conflict(tmp_path):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store,
        'A<ref group="note" name="same">First [[Alpha|source]].</ref>'
        ' B<ref group="  note  " name=" same ">Second [[Beta|source]].</ref>')
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        _, contexts = source_contexts(session, "block:0")
        assert len(contexts) == 2
        assert all(context["unavailable"] and not context["block_ids"] and not context["links"] for context in contexts)
        assert any("conflicting" in warning.casefold() for warning in capture.context_warnings)
    finally:
        session.close()


@pytest.mark.parametrize("group", ["no&#116;e", "&amp;#116;"])
def test_reference_container_value_is_decoded_once_before_inheritance(tmp_path, group):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store,
        f'A<ref group="{group}" name="same"/>.\n\n'
        f'<references group="{group}"><ref name="same">One [[Alpha|source]].</ref></references>')
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        _, contexts = source_contexts(session, "block:0")
        assert len(capture.references) == 1
        assert [context["text"] for context in contexts] == ["One source."]
        assert contexts[0]["unavailable"] is False
    finally:
        session.close()


@pytest.mark.parametrize("source,expected", [
    ('A<ref name="same">Default.</ref> B<ref name="same" group="note">Named.</ref>', ["Default.", "Named."]),
    ('A<ref name="book" group="note"/> B<ref name="book" group="note">Book.</ref> C<ref name="book" group="note"/>', ["Book."] * 3),
    ('A<ref>One.</ref> B<ref>Two.</ref> C<ref name="anonymous:0">Three.</ref>', ["One.", "Two.", "Three."]),
    ('''A<ref name='x:y' group='α'>One.</ref> B<ref name='y' group='α:x'>Two.</ref>''', ["One.", "Two."]),
    ('A<ref name="Same" group="note">Upper.</ref> B<ref name="same" group="note">Lower.</ref>', ["Upper.", "Lower."]),
    ('A<ref NAME="same" GROUP="note">Named.</ref> B<ref name="same">Default.</ref>', ["Named.", "Default."]),
    ('A<ref name="book">Same [[Alpha|note]].</ref> B<ref name="book">Same [[Alpha|note]].</ref>', ["Same note."] * 2),
])
def test_reference_keys_do_not_collide_or_lose_forward_definitions(tmp_path, source, expected):
    store = CaptureStore(tmp_path / "store")
    capture = capture_in(store, source)
    reader = CaptureLibrary(store, SourceView(capture_digests=(capture.digest,)))
    contexts = [reader.read_context(handle)["units"][0] for handle in reader.documents[next(iter(reader.documents))]["reference_handles"]]
    assert [context["text"] for context in contexts] == expected
    assert all(context["unavailable"] is False for context in contexts)
    assert len({ref.origins[0].start for ref in capture.references}) == len(capture.references)


@pytest.mark.parametrize("definitions", [
    '<ref name="same">First.</ref> B<ref name="same">Second.</ref>',
    '<ref name="same">[[Alpha|Same]].</ref> B<ref name="same">[[Beta|Same]].</ref>',
])
def test_conflicting_definitions_are_unavailable_through_public_context_fallback(tmp_path, definitions):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store, 'A' + definitions)
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        _, contexts = source_contexts(session, "block:0")
        assert len(contexts) == 2
        for context in contexts:
            assert context["unavailable"] is True
            assert context["block_ids"] == [] and context["links"] == []
            assert context["pointer_status"] == "context_only"
            assert "unresolved" in context["text"].casefold()
            assert "cite:" not in context["text"] + context["label"]
            assert context["text"] not in {"First.", "Second.", "Same."}
        assert len([block for block in capture.blocks if block.kind == "reference"]) == 2
        assert any("conflicting" in warning.casefold() for warning in capture.context_warnings)
    finally:
        session.close()


@pytest.mark.parametrize("group_attr,name_attr", [("group", "name"), ("GROUP", "NaMe")])
def test_literal_reference_list_inherits_group_without_extra_markers_or_sibling_leak(tmp_path, group_attr, name_attr):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store,
        f'A<ref {group_attr}="note" {name_attr}="same"/>.\n\n'
        f'<references {group_attr}="note"><ref {name_attr}="same">Named [[Alpha|note]].</ref></references>\n\n'
        'B<ref name="same">Default [[Beta|note]].</ref>.')
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        assert len(capture.references) == 2
        for index, (claim, expected) in enumerate([("A.", "Named note."), ("B.", "Default note.")]):
            block = next(block for block in capture.blocks if block.text == claim)
            _, contexts = source_contexts(session, block.id, operation=f"claim-{index}")
            assert [context["text"] for context in contexts] == [expected]
    finally:
        session.close()


@pytest.mark.parametrize("source", [
    'A<ref group="note" name="same"/>.<references group="note"><ref group="other" name="same">Wrong.</ref></references>',
    'A<ref group="{{dynamic}}" name="same">Unexpanded.</ref>',
])
def test_unresolved_group_semantics_do_not_attach_a_guessed_note(tmp_path, source):
    store = CaptureStore(tmp_path / "sources/objects")
    capture = capture_in(store, source)
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)), guide_v2=True)
    try:
        _, contexts = source_contexts(session, "block:0")
        assert contexts and all(context["unavailable"] for context in contexts)
        assert all(not context["block_ids"] and not context["links"] for context in contexts)
    finally:
        session.close()


@pytest.mark.parametrize("case_key", ["grouped", "selector_name"])
def test_frozen_v2_capture_view_journal_pointer_and_context_replay_stay_exact(tmp_path, case_key):
    fixture = json.loads(FIXTURE.read_bytes())["cases"][case_key]
    root = tmp_path / "sources"
    for relative, encoded in fixture["files"].items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(encoded))
    before = {p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}
    view = SourceView.model_validate_json(json.dumps(fixture["view"]))
    session = SourceSession(root, base_view=view, guide_v2=True)
    try:
        source = session.execute("read_source", {
            "document_id": fixture["document"], "selection": "block:0", "start": 0, "max_chars": 6000,
        }, operation_id="frozen-source", role="source-research", documents={fixture["document"]}, references=set())
        # The direct reader has exactly the historical meaning, including its old bug.
        handle = source["units"][0]["context_handles"][0]
        context = session.execute("read_context", {"handle": handle, "start": 0, "max_chars": 6000},
            operation_id="frozen-context", role="source-research", documents={fixture["document"]}, references={handle})
        assert source == fixture["source_result"] and context == fixture["context_result"]
        assert session.library.pointer_for(source["units"][0]["evidence_id"]).model_dump(mode="json") == fixture["pointer"]
        assert session.store.get_capture(fixture["capture_digest"]).model_dump(mode="json") == fixture["capture"]
        assert view.digest == fixture["view_digest"]
        corrected = normalize_wikitext(fixture["source"], identity=IDENTITY,
            raw_object_hash=session.store.put_raw(fixture["source"].encode()))
        assert corrected.identity == SourceCaptureV1.model_validate_json(json.dumps(fixture["capture"])).identity
        assert corrected.raw_object_refs == (sha256(fixture["source"].encode()).hexdigest(),)
        assert corrected.digest != fixture["capture_digest"]
        assert corrected.parser_version.startswith("lorebook_structure.v3/")
        session.store.put_capture(corrected)
        current = CaptureLibrary(session.store, SourceView(capture_digests=(corrected.digest,)))
        doc = next(iter(current.documents))
        handle = current.documents[doc]["reference_handles"][0]
        assert current.read_context(handle)["units"][0]["text"] == ("First source." if case_key == "grouped" else "An old note.")
    finally:
        session.close()
    # Newly stored derivation/replay files are allowed; every old file must be exact.
    assert all(sha256((root / name).read_bytes()).hexdigest() == digest for name, digest in before.items())


def test_mocked_normal_wiki_capture_keeps_authenticated_identity_and_title(tmp_path):
    source = 'A<ref group="note" name="same">First.</ref> B<ref group="cite" name="same">Second.</ref>'
    def serve(request):
        revision = {"revid": 2002, "timestamp": "2026-01-01T00:00:00Z"}
        if request.url.params.get("prop") == "revisions":
            revision["slots"] = {"main": {"contentmodel": "wikitext", "contentformat": "text/x-wiki", "content": source}}
        return httpx.Response(200, json={"query": {"pages": [{"pageid": 1001, "ns": 0,
            "title": IDENTITY.canonical_title, "revisions": [revision]}]}})
    store = CaptureStore(tmp_path / "objects")
    client = WikiClient(store, client=httpx.Client(transport=httpx.MockTransport(serve)))
    acquired = client.capture(client.register(IDENTITY.canonical_title).handle,
        mode="revision_wikitext", operation_id="ordinary-capture")
    assert acquired.capture.identity.page_id == 1001 and acquired.capture.identity.revision_id == 2002
    assert acquired.capture.parser_version.startswith("lorebook_structure.v3/")
    assert next(field.text for field in acquired.capture.fields if field.id == "source:canonical_title") == IDENTITY.canonical_title
    reader = CaptureLibrary(store, SourceView(capture_digests=(acquired.capture_digest,)))
    doc = next(iter(reader.documents))
    assert [reader.read_context(handle)["units"][0]["text"] for handle in reader.documents[doc]["reference_handles"]] == ["First.", "Second."]
