from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, asdict, replace
from hashlib import sha256

import pytest

from pipeline.contracts.guide_v2 import ViewContext
from pipeline.evaluation.models import (
    CaseRecord,
    CompletionAxes,
    OriginalEvidence,
    ViewSnapshot,
    record_digest,
)
from pipeline.evaluation.quote_catalog import (
    DEFAULT_CHUNK_POLICY,
    ChunkPolicy,
    build_citation_catalog,
)
from pipeline.evaluation.rubric import visible_fields


def fixture_case(source="SOURCE_PRIVATE_NAME", visible="Visible account.", markdown=None):
    display = {"history_sections": [{"body": {"text": visible}}]}
    markdown = visible if markdown is None else markdown
    view = ViewSnapshot(
        key="view-unknown-concealed", context=ViewContext(), display=display,
        display_sha256=record_digest(display), markdown=markdown,
        markdown_sha256=sha256(markdown.encode()).hexdigest(), variant_id="test-view",
    )
    return CaseRecord(
        case_id="private-case", family_id="private-family", archive_id="fictional", route="fictional_calibration",
        classification="fictional_calibration", views=(view,), completion=CompletionAxes(manuscript="present"),
        evidence=(OriginalEvidence(id="evidence-1", kind="synthetic", verification="synthetic_fixture",
                                   text=source, text_sha256=sha256(source.encode()).hexdigest()),),
        private_metadata={"cast": "HIDDEN_CAST_NAME", "opening_frame": "PRIVATE_OPENING", "expected": "PRIVATE_LABEL"},
    )


def test_role_isolation_and_shared_ids_do_not_expose_hidden_names_or_case_hashes():
    case = fixture_case()
    intent = build_citation_catalog("source_intent", case)
    reader = build_citation_catalog("newcomer", case, case.views[0])
    assessor = build_citation_catalog("source_assessor", case, case.views[0])
    assert {entry.kind for entry in intent.entries} == {"source"}
    assert {entry.kind for entry in reader.entries} == {"visible"}
    assert {entry.citation_id for entry in assessor.entries} == {
        entry.citation_id for catalog in (intent, reader) for entry in catalog.entries
    }
    for forbidden in (case.case_id, case.digest, "SOURCE_PRIVATE_NAME", "HIDDEN_CAST_NAME", "PRIVATE_OPENING", "PRIVATE_LABEL"):
        assert forbidden not in json.dumps(reader.packet())
    assert "Visible account." not in json.dumps(intent.packet())
    assert "source_intent" not in json.dumps(reader.packet())
    assert all(entry.citation_id.startswith("S") for entry in intent.entries)
    assert {entry.citation_id[0] for entry in reader.entries} == {"V", "M"}


@pytest.mark.parametrize("length", [0, 1, 767, 768, 769, 1152, 1536, 10965])
def test_windows_cover_every_nonwhitespace_character_with_bounded_overlap(length):
    source = ("abc Ω\r\n" * (length // 7 + 1))[:length]
    case = fixture_case(source=source)
    catalog = build_citation_catalog("source_intent", case)
    covered = {index for entry in catalog.entries for index in range(entry.start, entry.end)}
    assert all(index in covered for index, char in enumerate(source) if not char.isspace())
    for entry in catalog.entries:
        assert entry.quote == source[entry.start:entry.end]
        assert entry.quote.strip() and 0 < len(entry.quote) <= 768
        assert entry.start % 384 == 0
    if catalog.entries:
        assert catalog.entries[-1].end == length
        assert sum(entry.end == length for entry in catalog.entries) == 1
    if length > 768:
        assert catalog.entries[0].end - catalog.entries[1].start == 384


def test_unicode_crlf_and_raw_wiki_templates_are_not_normalized_or_spliced():
    raw = "{{title|déjà Ω😀e\u0301}}\r\n" + "{{raw|a=b|x=[[link|label]]}}" * 55 + "\r\nEND"
    case = fixture_case(source=raw, visible="Public e\u0301 😀\r\ntext", markdown="# Public\r\n**e\u0301 😀**")
    before = case.model_dump_json()
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    for entry in catalog.entries:
        body = raw if entry.kind == "source" else case.views[0].markdown if entry.ref_id == "/markdown" else next(iter(visible_fields(case.views[0]).values()))
        assert entry.quote == body[entry.start:entry.end]
        assert json.loads(json.dumps(asdict(entry), ensure_ascii=False))["quote"] == entry.quote
        assert catalog.resolve(entry.citation_id).quote.encode("utf-8") == entry.quote.encode("utf-8")
    assert case.model_dump_json() == before
    assert catalog.entries[0].end == 768  # code points, independent of UTF-8 byte length
    assert len(catalog.entries[0].quote.encode("utf-8")) > 768


def test_every_admitted_source_field_and_markdown_body_has_complete_nonblank_coverage():
    case = fixture_case(source="source Ω\r\n" * 200, visible="field e\u0301 " * 200, markdown="# markdown 😀\r\n" * 200)
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    texts = {("source", "evidence-1"): case.evidence[0].text,
             **{("visible", key): text for key, text in visible_fields(case.views[0]).items()},
             ("visible", "/markdown"): case.views[0].markdown}
    for identity, text in texts.items():
        covered = {index for entry in catalog.entries if (entry.kind, entry.ref_id) == identity
                   for index in range(entry.start, entry.end)}
        assert all(index in covered for index, char in enumerate(text) if not char.isspace())


def test_whitespace_only_windows_supply_no_choices_but_neighboring_text_remains_covered():
    source = "\r\n " * 700 + "x" + " " * 1000
    case = fixture_case(source=source, visible="   ", markdown="\r\n")
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    assert catalog.entries and all(entry.kind == "source" for entry in catalog.entries)
    assert all(entry.quote.strip() for entry in catalog.entries)
    assert any(entry.start <= source.index("x") < entry.end for entry in catalog.entries)
    assert case.evidence[0].text == source
    assert not build_citation_catalog("source_intent", fixture_case(source=" \r\n\t")).entries


def test_exact_selected_view_is_required_and_changes_cannot_reuse_old_ids():
    case = fixture_case()
    foreign = fixture_case(visible="Another selected view.")
    with pytest.raises(ValueError, match="exact selected"):
        build_citation_catalog("newcomer", case, foreign.views[0])
    first = build_citation_catalog("newcomer", case, case.views[0])
    second = build_citation_catalog("newcomer", foreign, foreign.views[0])
    assert first.digest != second.digest
    with pytest.raises(ValueError, match="not offered"):
        second.resolve(first.entries[0].citation_id)
    tampered = case.views[0].model_copy(update={"markdown": "Changed without a hash."})
    with pytest.raises(ValueError, match="Markdown hash mismatch"):
        build_citation_catalog("newcomer", case.model_copy(update={"views": (tampered,)}), tampered)


def test_digest_binds_only_role_policy_and_entries_and_policy_changes_are_visible():
    case = fixture_case()
    catalog = build_citation_catalog("newcomer", case, case.views[0])
    assert catalog.digest == record_digest({"role": catalog.role, "chunk_policy": asdict(catalog.chunk_policy),
                                            "entries": [asdict(entry) for entry in catalog.entries]})
    identity_change = case.model_copy(update={"case_id": "another-private-case", "private_metadata": {"hidden": "OTHER"}})
    assert build_citation_catalog("newcomer", identity_change, case.views[0]).digest == catalog.digest
    policy_change = build_citation_catalog("newcomer", case, case.views[0], chunk_policy=replace(DEFAULT_CHUNK_POLICY, version="unicode_windows.v2"))
    assert policy_change.entries == catalog.entries and policy_change.digest != catalog.digest
    long_case = fixture_case(source="a" * 1600)
    assert build_citation_catalog("source_intent", long_case).digest != build_citation_catalog(
        "source_intent", long_case, chunk_policy=ChunkPolicy(window_chars=512, stride_chars=256)).digest


def test_resolver_has_no_cross_role_or_unknown_id_fallback():
    case = fixture_case()
    source = build_citation_catalog("source_intent", case)
    reader = build_citation_catalog("newcomer", case, case.views[0])
    for catalog, foreign_id in ((source, reader.entries[0].citation_id), (reader, source.entries[0].citation_id)):
        with pytest.raises(ValueError, match="not offered"):
            catalog.resolve(foreign_id)
        with pytest.raises(ValueError, match="not offered"):
            catalog.resolve("S000000000000")
    for catalog in (source, reader):
        entry = catalog.entries[0]
        warrant = catalog.resolve(entry.citation_id)
        assert warrant.model_dump() == {"kind": entry.kind, "ref_id": entry.ref_id, "quote": entry.quote}
    with pytest.raises(ValueError, match="support this role"):
        build_citation_catalog("pairwise", case)


def test_entries_are_immutable_verified_slices_and_packet_edits_do_not_change_catalog():
    case = fixture_case()
    catalog = build_citation_catalog("source_intent", case)
    entry = catalog.entries[0]
    with pytest.raises(FrozenInstanceError):
        entry.quote = "edited"
    with pytest.raises(FrozenInstanceError):
        catalog.entries = ()
    with pytest.raises(ValueError, match="exact authorized"):
        replace(catalog, entries=(replace(entry, quote="X" * len(entry.quote)),))
    with pytest.raises(ValueError, match="nonblank"):
        replace(entry, quote=" " * len(entry.quote))
    packet = catalog.packet()
    packet["entries"][0]["quote"] = "edited packet"
    assert catalog.resolve(entry.citation_id).quote == entry.quote
    assert catalog.packet()["catalog_sha256"] == catalog.digest


def test_identical_text_with_distinct_source_refs_retains_provenance():
    case = fixture_case(source="Repeated source text.")
    second = case.evidence[0].model_copy(update={"id": "evidence-2"})
    case = case.model_copy(update={"evidence": (*case.evidence, second)})
    catalog = build_citation_catalog("source_intent", case)
    assert len(catalog.entries) == 2
    assert len({entry.citation_id for entry in catalog.entries}) == 2
    assert {entry.ref_id for entry in catalog.entries} == {"evidence-1", "evidence-2"}


def test_context_and_unverified_originals_do_not_gain_citation_authority():
    case = fixture_case()
    context = case.evidence[0].model_copy(update={"id": "context-only", "kind": "context", "verification": "unverified"})
    unverified = case.evidence[0].model_copy(update={"id": "unchecked", "kind": "original", "verification": "unverified"})
    case = case.model_copy(update={"evidence": (context, unverified)})
    assert not build_citation_catalog("source_intent", case).entries
    assert all(entry.kind == "visible" for entry in build_citation_catalog("source_assessor", case, case.views[0]).entries)


@pytest.mark.parametrize("changes", [{"window_chars": 0}, {"stride_chars": 0}, {"stride_chars": 769}, {"offset_unit": "bytes"}])
def test_invalid_chunk_policy_is_rejected(changes):
    with pytest.raises(ValueError, match="chunk policy"):
        replace(DEFAULT_CHUNK_POLICY, **changes)
