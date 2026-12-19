"""Skipped list roots remain readable with their original local ownership."""

from hashlib import sha256

import pytest

from pipeline.research import normalization
from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import (
    BlockRecord,
    CaptureStore,
    SourceCaptureV1,
    SourceIdentity,
    SourceView,
)
from pipeline.research.normalization import normalize_html
from pipeline.research.observations import inspect_source

IDENTITY = SourceIdentity(wiki_id="warcraft_en", page_id=42, revision_id=123,
    canonical_title="Observed", canonical_url="https://warcraft.wiki.gg/wiki/Observed")


def html(text):
    return normalize_html(text, identity=IDENTITY, raw_object_hash=sha256(text.encode()).hexdigest())


def scopes(capture, block):
    contexts = {context.id: context for context in capture.contexts}
    return {(contexts[edge.context_id].kind, contexts[edge.context_id].text)
            for edge in capture.context_edges if edge.subject.target_id == block.id}


@pytest.mark.parametrize("before,after", [
    ("<ul><li>", "</li></ul>"), ("<p>", "</p>"), ("<blockquote>", "</blockquote>"),
    ("<pre>", "</pre>"), ("<span>", "</span>"), ("<div class='notice'>", "</div>"),
    ("<ol><li id='cite_note-book'>", "</li></ol>"),
    ("<table><caption>", "</caption><tr><td>Cell</td></tr></table>"),
    ("<table><tr><td>", "</td></tr></table>"), ("<table><tr><th>", "</th></tr></table>"),
])
@pytest.mark.parametrize("wrapper", [False, True])
def test_every_inline_owner_preserves_each_child_link_once(before, after, wrapper):
    child = '<ul><li><a href="/wiki/Child">Child</a></li></ul>'
    if wrapper:
        child = "<div><section>" + child + "</section></div>"
    capture = html(before + "Parent" + child + after)
    assert capture.content_status == "complete", capture.context_warnings
    assert [block.text for block in capture.blocks].count("Child") == 1
    assert [block.text for block in capture.blocks].count("Parent") == 1
    linked = [link for block in capture.blocks for link in block.links if link.target_title == "Child"]
    assert len(linked) == 1
    assert linked[0].origins[0].locator.endswith("/ul[1]/li[1]/a[1]/@href")


def test_deeper_lists_keep_source_order_depth_and_no_duplicate_prose():
    capture = html("<ul><li>Parent<div><ul><li>One<span><ol><li>Two<div><dl><dd>Three</dd></dl></div></li></ol></span></li></ul></div></li><li>Sibling</li></ul>")
    assert [block.text for block in capture.blocks] == ["Parent", "One", "Two", "Three", "Sibling"]
    assert [block.list_depth for block in capture.blocks] == [1, 2, 3, 4, 1]


def test_wrapper_contexts_are_reused_for_same_node_and_confined_to_descendants():
    capture = html("""<ul><li>Parent<span data-edition="Classic" data-speaker="Guide" data-quest-phase="Before">
Label<div class="tabbertab" title="Alliance"><div class="notice">Conditional</div><ul><li>Scoped</li></ul></div>
</span><nav><ul><li><a href="/wiki/Nav">Navigation</a></li></ul></nav><ul><li>Independent</li></ul></li></ul>
<div data-edition="Classic"><ul><li>Other occurrence</li></ul></div>""")
    blocks = {block.text.strip(): block for block in capture.blocks}
    expected = {("edition", "Classic"), ("speaker", "Guide"), ("quest_phase", "Before"),
                ("tab", "Alliance"), ("notice", "Conditional")}
    assert expected <= scopes(capture, blocks["Scoped"])
    assert not scopes(capture, blocks["Independent"])
    assert not scopes(capture, blocks["Navigation"])
    assert blocks["Navigation"].links[0].kind == "navigation"
    editions = [context for context in capture.contexts if context.kind == "edition"]
    assert len(editions) == 2  # Same text at two actual DOM nodes, not duplicate passes.
    assert len([context for context in capture.contexts if context.kind == "speaker"]) == 1


def test_cell_descendants_keep_grid_headers_caption_phase_and_reader_reachability(tmp_path):
    text = """<table><caption>Roster<div><ul><li>Caption detail</li></ul></div></caption>
<tr><th scope="col">Faction</th><th scope="col">Name</th></tr>
<tbody data-edition="Current roster"><tr data-phase="Before"><th scope="row">Alliance<div><ul><li>Header detail</li></ul></div></th>
<td data-speaker="Guide">Parent<span data-edition="Retail"><ul><li><a href="/wiki/Child">Child</a></li></ul></span></td></tr></tbody>
<tr><td>Other faction</td><td>Other name</td></tr></table>"""
    store = CaptureStore(tmp_path / "objects")
    raw = store.put_raw(text.encode())
    capture = normalize_html(text, identity=IDENTITY, raw_object_hash=raw)
    store.put_capture(capture)
    reader = CaptureLibrary(store, SourceView(capture_digests=(capture.digest,)))
    blocks = {block.text: block for block in capture.blocks}
    child = blocks["Child"]
    assert child.table == blocks["Parent"].table
    assert (child.table.row, child.table.column) == (1, 1)
    assert {("table_header", "Name"), ("table_header", "Alliance"), ("table_caption", "Roster"),
            ("quest_phase", "Before"), ("speaker", "Guide"), ("edition", "Retail"),
            ("edition", "Current roster")} <= scopes(capture, child)
    assert not {("quest_phase", "Before"), ("speaker", "Guide"), ("edition", "Retail"),
                ("edition", "Current roster")} & scopes(capture, blocks["Other name"])
    assert blocks["Header detail"].table == blocks["Alliance"].table
    assert ("table_caption", "Roster") in scopes(capture, blocks["Caption detail"])
    doc = next(iter(reader.documents))
    assert reader.search("Child")
    result = inspect_source(reader, "inspect_roster", document_id=doc, selection=child.id, start=0, max_chars=1000)
    assert result["units"][0]["text"] == "Child"
    assert result["observations"][0]["table"]["column"] == 1
    assert result["observations"][0]["links"][0]["url"] == "https://warcraft.wiki.gg/wiki/Child"
    assert [block.text for block in capture.blocks].index("Child") < [block.text for block in capture.blocks].index("Other faction")


def test_exclusive_wrapper_heading_does_not_escape_to_other_list():
    capture = html('<h2>One</h2><ul><li>Parent<div class="tabbertab" title="Alliance"><h3>Detail</h3><ul><li>A</li></ul></div><div class="tabbertab" title="Horde"><ul><li>B</li></ul></div></li></ul>')
    blocks = {block.text: block for block in capture.blocks}
    headings = {heading.id: heading.text for heading in capture.headings}
    assert headings[blocks["A"].section_id] == "Detail"
    assert headings[blocks["B"].section_id] == "One"


def test_caption_and_cell_headings_remain_local_to_their_descendant_lists():
    capture = html('<h2>Outer</h2><table><caption>Roster<h3>Caption heading</h3><ul><li>Caption child</li></ul></caption>'
        '<tr><td>Cell<h3>Local heading</h3><ul><li>A</li></ul></td><td>Second<ul><li>B</li></ul></td></tr></table><p>After</p>')
    blocks = {block.text: block for block in capture.blocks}
    headings = {heading.id: heading.text for heading in capture.headings}
    assert headings[blocks["Caption child"].section_id] == "Caption heading"
    assert headings[blocks["A"].section_id] == "Local heading"
    assert headings[blocks["B"].section_id] == headings[blocks["After"].section_id] == "Outer"


def test_unsupported_nested_table_remains_explicitly_partial():
    capture = html("<ul><li>Parent<table><tr><td><ul><li>Unowned</li></ul></td></tr></table></li></ul>")
    assert capture.content_status == "partial"
    assert any("Nested HTML table relationships remain unresolved" in warning for warning in capture.context_warnings)
    assert "Unowned" not in [block.text for block in capture.blocks]


def test_old_capture_stays_immutable_while_retained_raw_creates_new_parser_result(tmp_path):
    text = "<ul><li>Parent<div><ul><li>Recovered</li></ul></div></li></ul>"
    store = CaptureStore(tmp_path / "objects")
    raw = store.put_raw(text.encode())
    # A retained old-parser representation, deliberately missing the child.
    old = SourceCaptureV1(identity=IDENTITY, acquisition_format="rendered_html",
        parser_version="archivum_structure.v1/mwparserfromhell-0.7.2/beautifulsoup-html.parser",
        content_status="complete", raw_object_refs=(raw,),
        blocks=(BlockRecord(id="block:0", index=0, kind="list_item", text="Parent"),))
    store.put_capture(old)
    old_bytes = store.get_capture(old.digest).model_dump_json()
    current = normalize_html(store.get_raw(raw).decode(), identity=old.identity, raw_object_hash=raw)
    store.put_capture(current)
    assert current.parser_version == normalization.PARSER_VERSION
    assert current.digest != old.digest and current.raw_object_refs == old.raw_object_refs
    assert [block.text for block in current.blocks] == ["Parent", "Recovered"]
    assert store.get_capture(old.digest).model_dump_json() == old_bytes
    assert store.get_capture(old.digest).content_status == "complete"
    assert SourceView(capture_digests=(old.digest,)).digest != SourceView(capture_digests=(current.digest,)).digest
