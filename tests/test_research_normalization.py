"""Source relationships must survive normalization without invented rendering."""

from hashlib import sha256

import pytest

from pipeline.research.captures import BlockRecord, SourceCaptureV1, SourceIdentity
from pipeline.research.normalization import normalize_html, normalize_wikitext

IDENTITY = SourceIdentity(
    wiki_id="warcraft_wiki_en",
    page_id=12,
    revision_id=34,
    canonical_title="Observed page",
    canonical_url="https://warcraft.wiki.gg/wiki/Observed_page",
)


def raw(text: str) -> SourceCaptureV1:
    return normalize_wikitext(
        text,
        identity=IDENTITY,
        raw_object_hash=sha256(text.encode()).hexdigest(),
        raw_path="$.query.pages[0].revisions[0].slots.main.content",
        origin_kind="json",
    )


def html(text: str) -> SourceCaptureV1:
    return normalize_html(
        text,
        identity=IDENTITY,
        raw_object_hash=sha256(text.encode()).hexdigest(),
        raw_path="$.parse.text",
    )


def contexts(capture: SourceCaptureV1, block: BlockRecord) -> set[tuple[str, str]]:
    ids = {
        edge.context_id
        for edge in capture.context_edges
        if edge.subject.target_kind == "block" and edge.subject.target_id == block.id
    }
    return {(context.kind, context.text) for context in capture.contexts if context.id in ids}


@pytest.mark.parametrize(
    "normalizer,text",
    [
        (raw, "== History ==\nFirst.\n=== Account ===\nNested.\n== History ==\nSecond."),
        (
            html,
            "<h2>History</h2><p>First.</p><h3>Account</h3><p>Nested.</p><h2>History</h2><p>Second.</p>",
        ),
    ],
)
def test_heading_occurrences_retain_full_ancestry(normalizer, text: str) -> None:
    capture = normalizer(text)
    first, nested, repeated = capture.headings
    assert first.text == repeated.text == "History"
    assert first.id != repeated.id
    assert nested.parent_id == first.id
    assert repeated.parent_id is None
    assert [b.section_id for b in capture.blocks] == [first.id, nested.id, repeated.id]


def test_raw_templates_are_literal_scoped_observations_with_unknown_expansion() -> None:
    source = "Literal account.\n\n{{Quest|speaker=Éowyn|phase={{Phase|x=y}}|note=first\n\nsecond}}\n\nIndependent prose.\n\n[[Category:Observed]]"
    capture = raw(source)
    assert capture.content_status == "partial"
    assert "template_expansion" in capture.missing_capabilities
    assert any(
        "categories" in warning and "unknown" in warning for warning in capture.context_warnings
    )
    invocation = next(block for block in capture.blocks if block.kind == "template")
    assert "{{Phase|x=y}}" in invocation.text and "first\n\nsecond" in invocation.text
    fields = {f.name: f for f in capture.fields}
    assert fields["speaker"].text == "Éowyn"
    assert fields["phase"].text == "{{Phase|x=y}}"
    for value in fields.values():
        origin = value.origins[0]
        assert source[origin.start : origin.stop] == value.text
        assert origin.locator_kind == "json" and ".slots.main.content" in origin.locator
        assert any(
            edge.subject.target_kind == "field" and edge.subject.target_id == value.id
            for edge in capture.context_edges
        )
    independent = next(block for block in capture.blocks if block.text == "Independent prose.")
    assert not contexts(capture, independent)
    assert [(c.value, c.provenance) for c in capture.categories] == [
        ("Observed", "literal_wikitext")
    ]
    assert not capture.version_markers  # 'phase' is not a host-invented era verdict.


@pytest.mark.parametrize(
    "normalizer,text",
    [
        (raw, "É 🐻 before <b>[[Quel'Thalas#History|the kingdom]]</b>; [[Quel'Thalas|again]]."),
        (
            html,
            '<p>É 🐻 before <b><a href="/wiki/Quel%27Thalas#History">the kingdom</a></b>; <a href="/wiki/Quel%27Thalas">again</a>.</p>',
        ),
    ],
)
def test_link_occurrences_keep_unicode_offsets_nested_formatting_and_origins(
    normalizer, text: str
) -> None:
    capture = normalizer(text)
    block = capture.blocks[0]
    assert len(block.links) == 2
    first, second = block.links
    assert first.target_title == second.target_title == "Quel'Thalas"
    assert first.fragment == "History"
    assert first.start == len("É 🐻 before ")
    for link in block.links:
        assert block.text[link.start : link.stop] == link.anchor_text
        assert link.origins[0].raw_sha256 == capture.raw_object_refs[0]
    if normalizer is raw:
        assert (
            text[first.origins[0].start : first.origins[0].stop]
            == "[[Quel'Thalas#History|the kingdom]]"
        )
    else:
        assert first.origins[0].locator.endswith("/b[1]/a[1]/@href")
        assert first.origins[0].locator.startswith("$.parse.text:")


def test_html_notices_tabs_speakers_and_phases_have_bounded_scope() -> None:
    capture = html("""<h2>One</h2><div class="notice">Section condition</div><p>One account.</p>
    <div class="tabbertab" title="Alliance"><div data-speaker="Guide" data-phase="Before battle"><p>Alliance words.</p></div></div>
    <div class="tabbertab" title="Horde"><p>Horde words.</p></div>
    <h3>Detail</h3><p>Child account.</p><h2>Two</h2><p>Other account.</p>""")
    by_text = {b.text.strip(): b for b in capture.blocks}
    alliance = contexts(capture, by_text["Alliance words."])
    assert {
        ("notice", "Section condition"),
        ("tab", "Alliance"),
        ("speaker", "Guide"),
        ("quest_phase", "Before battle"),
    } <= alliance
    horde = contexts(capture, by_text["Horde words."])
    assert ("tab", "Horde") in horde
    assert ("speaker", "Guide") not in horde and ("tab", "Alliance") not in horde
    assert ("notice", "Section condition") in contexts(capture, by_text["Child account."])
    assert not contexts(capture, by_text["Other account."])
    speaker = next(c for c in capture.contexts if c.kind == "speaker")
    assert speaker.origins[0].locator.endswith("/@data-speaker")


def test_container_notice_does_not_apply_to_adjacent_container() -> None:
    capture = html(
        '<div><div class="notice">Local</div><p>Affected</p></div><div><p>Independent</p></div>'
    )
    affected, independent = [b for b in capture.blocks if b.kind == "paragraph"]
    assert ("notice", "Local") in contexts(capture, affected)
    assert not contexts(capture, independent)


@pytest.mark.parametrize(
    "normalizer,text",
    [
        (
            raw,
            '{| class="wikitable"\n|+ Census\n! Name !! Value\n|-\n| rowspan="2" | A || B\n|-\n| C\n|}',
        ),
        (
            html,
            '<table><caption>Census</caption><tr><th>Name</th><th>Value</th></tr><tr><td rowspan="2">A</td><td>B</td></tr><tr><td>C</td></tr></table>',
        ),
    ],
)
def test_tables_keep_caption_column_headers_and_rowspan(normalizer, text: str) -> None:
    capture = normalizer(text)
    cells = {b.text.strip(): b for b in capture.blocks if b.kind == "table_cell"}
    assert (cells["A"].table.row, cells["A"].table.column, cells["A"].table.rowspan) == (1, 0, 2)
    assert (cells["C"].table.row, cells["C"].table.column) == (2, 1)
    assert ("table_header", "Value") in {(k, v.strip()) for k, v in contexts(capture, cells["C"])}
    assert ("table_header", "Name") not in {
        (k, v.strip()) for k, v in contexts(capture, cells["C"])
    }
    assert ("table_caption", "Census") in contexts(capture, cells["C"])


def test_named_raw_reference_markers_bind_to_one_note_even_when_definition_is_later() -> None:
    capture = raw(
        'First<ref name="book"/>.\n\nSecond<ref name="book">[[Book|The book]], page 7.</ref>.'
    )
    assert len(capture.references) == 2
    first, second = capture.references
    assert first.targets == second.targets
    assert first.targets[0] == 'cite:["named","","book"]'
    note = next(b for b in capture.blocks if b.id == first.targets[1])
    assert note.kind == "reference" and note.text == "The book, page 7."
    assert note.links[0].target_title == "Book"
    assert [b.text for b in capture.blocks if b.kind == "paragraph"] == ["First.", "Second."]


def test_html_reference_navigation_and_oldid_links_keep_distinct_origins() -> None:
    capture = html(
        '<p>Account<sup class="reference"><a href="#cite_note-book">[1]</a></sup> <a href="/index.php?title=Book&amp;oldid=99#Page">book</a>.</p><ol class="references"><li id="cite_note-book">The note.</li></ol><nav><p><a href="/wiki/Elsewhere">Elsewhere</a></p></nav>'
    )
    account = capture.blocks[0]
    assert account.links[0].kind == "reference"
    assert account.links[1].revision_id == 99 and account.links[1].fragment == "Page"
    marker = next(r for r in capture.references if r.label == "[1]")
    assert marker.targets[0] == "cite_note-book"
    assert next(b for b in capture.blocks if b.id == marker.targets[1]).text == "The note."
    assert capture.blocks[-1].links[0].kind == "navigation"


def test_normalization_is_deterministic_and_refuses_unverified_identity() -> None:
    assert raw("Literal.").digest == raw("Literal.").digest
    unverified = IDENTITY.model_copy(update={"page_id": None, "legacy_source_id": "old"})
    with pytest.raises(ValueError, match="verified"):
        normalize_html("<p>Literal.</p>", identity=unverified, raw_object_hash="a" * 64)


def test_tab_headings_do_not_become_other_alternatives_heading() -> None:
    capture = html(
        '<h2>Shared account</h2><div class="tabbertab" title="Classic"><h3>Old account</h3><p>Old.</p></div><div class="tabbertab" title="Retail"><p>Current.</p></div><p>Outside.</p>'
    )
    shared, old = capture.headings
    by_text = {b.text: b for b in capture.blocks}
    assert by_text["Old."].section_id == old.id
    assert by_text["Current."].section_id == shared.id
    assert by_text["Outside."].section_id == shared.id
    assert ("tab", "Classic") not in contexts(capture, by_text["Current."])


def test_spanning_row_headers_and_layered_column_headers_are_both_retained() -> None:
    capture = html(
        '<table><tr><th></th><th scope="colgroup" colspan="2">Current version</th></tr><tr><th></th><th scope="col">Alliance</th><th scope="col">Horde</th></tr><tr><th scope="row" rowspan="2">Before battle</th><td>A</td><td>B</td></tr><tr><td>C</td><td>D</td></tr></table>'
    )
    cells = {b.text: b for b in capture.blocks}
    assert {
        ("table_header", "Current version"),
        ("table_header", "Alliance"),
        ("table_header", "Before battle"),
    } <= contexts(capture, cells["C"])
    assert {
        ("table_header", "Current version"),
        ("table_header", "Horde"),
        ("table_header", "Before battle"),
    } <= contexts(capture, cells["D"])
    assert ("table_header", "Alliance") not in contexts(capture, cells["D"])


def test_nested_template_and_argument_links_remain_transclusion_observations() -> None:
    capture = raw("Intro {{Outer|speaker=[[Guide|Éowyn]]|phase={{Inner|x=y}}}} tail.")
    block = capture.blocks[0]
    assert [(link.target_title, link.kind) for link in block.links] == [
        ("Template:Outer", "transclusion"),
        ("Guide", "transclusion"),
        ("Template:Inner", "transclusion"),
    ]
    for link in block.links:
        assert block.text[link.start : link.stop] == link.anchor_text
    inner_field = next(f for f in capture.fields if f.group == "Inner")
    scoped_contexts = {
        e.context_id for e in capture.context_edges if e.subject.target_id == inner_field.id
    }
    assert {c.text for c in capture.contexts if c.id in scoped_contexts} == {"Outer", "Inner"}


@pytest.mark.parametrize("normalizer", [raw, html])
def test_inline_speaker_only_scopes_the_observed_words(normalizer) -> None:
    text = 'Before <span data-speaker="Guide">spoken words</span> after.'
    capture = normalizer(text if normalizer is raw else f"<p>{text}</p>")
    block = capture.blocks[0]
    speaker = next(c for c in capture.contexts if c.kind == "speaker")
    edge = next(e for e in capture.context_edges if e.context_id == speaker.id)
    assert block.text[edge.subject.start : edge.subject.stop] == "spoken words"
    if normalizer is raw:
        origin = speaker.origins[0]
        assert text[origin.start : origin.stop] == 'data-speaker="Guide"'


def test_wikitext_caption_link_coordinates_do_not_include_caption_syntax() -> None:
    capture = raw("{|\n|+ [[Book|The account]]\n! Value\n|-\n| A\n|}")
    caption = next(b for b in capture.blocks if b.kind == "table_caption")
    link = caption.links[0]
    assert caption.text[link.start : link.stop] == "The account"


def test_inline_edition_and_speaker_do_not_apply_to_later_template_fields() -> None:
    capture = raw(
        'Before <span data-edition="Classic" data-speaker="Guide">Old words.</span> {{Box|text=New words.}}'
    )
    field = next(f for f in capture.fields if f.name == "text")
    ids = {
        edge.context_id
        for edge in capture.context_edges
        if edge.subject.target_kind == "field" and edge.subject.target_id == field.id
    }
    assert {(c.kind, c.text) for c in capture.contexts if c.id in ids} == {("template", "Box")}


def test_invisible_html_comments_do_not_become_literal_prose() -> None:
    capture = html("<!-- maintenance note --><p>Public <!-- hidden -->account.</p>")
    assert [b.text for b in capture.blocks] == ["Public account."]
