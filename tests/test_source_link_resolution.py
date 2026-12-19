"""All source URL consumers share observed titles without widening acquisition."""

from urllib.parse import quote

import pytest

from pipeline.research.captures import CaptureStore, LinkRecord, SourceIdentity, SourceView
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.source_links import source_link_url
from pipeline.research.tools import SourceSession

IDENTITY = SourceIdentity(wiki_id="warcraft_en", page_id=42, revision_id=123,
    canonical_title="Scholomance/History", canonical_url="https://warcraft.wiki.gg/wiki/Scholomance/History")


def test_all_three_consumers_agree_and_unresolved_targets_never_register(tmp_path):
    text = '''Account<ref name="book">{{Scholomance encounters}} {{Template:Questbox}}
[[Help:Foo]] [[Andorhal#É 100%|Town]] [[#History|Here]]
[https://other.example/wiki/Elsewhere?oldid=99#Page External]
[https://warcraft.wiki.gg/wiki/Andorhal?oldid=99#Page Revision]
[mailto:keeper@example.test Contact]
{{#if:condition|value}} {{Template:{{Dynamic}}}}
</ref>.'''
    store = CaptureStore(tmp_path / "sources/objects")
    raw = store.put_raw(text.encode())
    capture = normalize_wikitext(text, identity=IDENTITY, raw_object_hash=raw)
    store.put_capture(capture)
    session = SourceSession(tmp_path / "sources", base_view=SourceView(capture_digests=(capture.digest,)),
                            live=True, guide_v2=True)
    doc = next(iter(session.library.documents))
    references = set()
    def execute(name, arguments):
        return session.execute(name, arguments, operation_id=name, role="source-research", documents={doc}, references=references)
    directory = execute("list_source_links", {"document_id": doc, "start": 0, "limit": 20})["links"]
    inspection = execute("inspect_roster", {"document_id": doc, "selection": None, "start": 0, "max_chars": 6000})
    inspected = [link for observation in inspection["observations"] for link in observation["links"]]
    references.update(handle for unit in inspection["units"] for handle in unit["context_handles"])
    context_handle = next(handle for handle in references if session.library._contexts[handle]["kind"] == "source_reference")
    context_links = execute("read_context", {"handle": context_handle, "start": 0, "max_chars": 6000})["units"][0]["links"]
    by_text = [{link["text"].strip(): link for link in links} for links in (directory, inspected, context_links)]
    expected = {
        "Scholomance encounters": "https://warcraft.wiki.gg/wiki/Template:Scholomance_encounters",
        "Template:Questbox": "https://warcraft.wiki.gg/wiki/Template:Questbox",
        "Help:Foo": "https://warcraft.wiki.gg/wiki/Help:Foo",
        "Town": "https://warcraft.wiki.gg/wiki/Andorhal#" + quote("É 100%", safe=""),
        "Here": IDENTITY.canonical_url + "#History",
        "External": "https://other.example/wiki/Elsewhere?oldid=99#Page",
        "Revision": "https://warcraft.wiki.gg/wiki/Andorhal?oldid=99#Page",
        "Contact": "mailto:keeper@example.test",
        "#if:condition": None,
        "Template:{{Dynamic}}": None,
    }
    for label, url in expected.items():
        assert [links[label]["url"] for links in by_text] == [url, url, url]
    for links in by_text[:2]:
        for label in ("External", "Revision", "Contact", "#if:condition", "Template:{{Dynamic}}"):
            assert "candidate_handle" not in links[label]
        assert links["Scholomance encounters"]["title"] == "Template:Scholomance encounters"
        assert links["Town"]["title"] == "Andorhal"
    assert store.get_capture(capture.digest).model_dump_json() == capture.model_dump_json()
    session.close()


@pytest.mark.parametrize("format", ["rendered_html", "legacy_snapshot", "revision_wikitext"])
def test_literal_external_url_semantics_survive_article_looking_targets(format):
    link = LinkRecord(anchor_text="External", href="//other.example/wiki/Foo?oldid=7#A%20B",
                      target_title="Foo", fragment="A B", revision_id=7, kind="unknown")
    before = link.model_dump_json()
    assert source_link_url(IDENTITY, format, link) == "https://other.example/wiki/Foo?oldid=7#A%20B"
    assert link.model_dump_json() == before


def test_raw_title_and_fragment_are_encoded_once_as_observed_characters():
    link = LinkRecord(anchor_text="Literal", href="A 100%/Child#É 100%", target_title="A 100%/Child",
                      fragment="É 100%", kind="inline")
    assert source_link_url(IDENTITY, "revision_wikitext", link) == (
        "https://warcraft.wiki.gg/wiki/A_100%25/Child#%C3%89%20100%25")


def test_unresolved_target_never_becomes_original_source_page_destination(tmp_path):
    from pipeline.research.capture_library import CaptureLibrary
    from pipeline.research.guide_inventory import _links_in_excerpt
    from pipeline.research.guide_stories import _original_destinations

    store = CaptureStore(tmp_path / "objects")
    text = "{{#if:condition|value}}"
    capture = normalize_wikitext(text, identity=IDENTITY,
        raw_object_hash=store.put_raw(text.encode()))
    store.put_capture(capture)
    library = CaptureLibrary(store, SourceView(capture_digests=(capture.digest,)))
    doc = next(iter(library.documents))
    assert library.list_links(doc)[0]["url"] is None
    units = library.read(doc, selection=capture.blocks[0].id)["units"]
    row = library.record(units[0]["evidence_id"])
    assert _links_in_excerpt(library, row) == []
    assert _original_destinations(library, row) == set()
    assert library.list_links(doc)[0]["url"] is None
