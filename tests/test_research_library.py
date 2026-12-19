"""Focused source contracts for the saved-source product checkpoint."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.generate.saved_evidence import SavedEvidence
from pipeline.research.library import SourceLibrary


def snapshot(**changes):
    row = {
        "entity_id": "zone-grove",
        "entity_type": "zone",
        "name": "Grove",
        "source_id": "src-grove",
        "revision_id": "mw:1",
        "url": "https://warcraft.wiki.gg/wiki/Grove",
        "body": "Old trees.",
        "section_blocks": [{"section_role": "lead", "text": "Old trees."}],
        "infobox": {},
        "categories": ["Zones"],
    }
    row.update(changes)
    return row


def only_document(library):
    return next(iter(library.documents))


def test_restart_preserves_unicode_ranges_and_legacy_pointer(tmp_path: Path):
    row = snapshot(section_blocks=[{"text": "  Élan 🐉 lives here.  ", "section_role": "lead"}])
    directory = tmp_path / "data/ingest"
    directory.mkdir(parents=True)
    (directory / "source_snapshots.json").write_text(json.dumps([row]), encoding="utf-8")
    library = SourceLibrary.from_run(tmp_path)
    doc = only_document(library)
    unit = library.read(doc, start=2, max_chars=6)["units"][0]
    pointer = library.pointer_for(unit["evidence_id"])
    assert pointer is not None
    assert unit["text"] == "Élan 🐉"
    assert SavedEvidence([row]).resolve(pointer).text == unit["text"]
    restarted = SourceLibrary.from_run(tmp_path)
    assert restarted.view_digest == library.view_digest
    assert restarted.resolve(pointer)["text"] == unit["text"]
    assert (
        restarted.read(doc, start=2, max_chars=6)["units"][0]["evidence_id"] == unit["evidence_id"]
    )


def test_wrapper_changes_view_and_never_last_wins():
    first = snapshot()
    second = snapshot(categories=["Classic zones"], parent_zone_id="zone-other")
    old = SavedEvidence([first])
    pointer = old.excerpt(old.captures[0], "block:0").pointer
    library = SourceLibrary([first, second])
    reversed_library = SourceLibrary([second, first])
    assert library.view_digest == reversed_library.view_digest
    assert len(library.manifest()["ambiguous_legacy_contexts"]) == 1
    with pytest.raises(ValueError, match="ambiguous_legacy_context"):
        library.resolve(pointer)
    for doc in library.documents:
        unit = library.read(doc)["units"][0]
        assert unit["pointer_status"] == "ambiguous_legacy_context"
        assert library.pointer_for(unit["evidence_id"]) is None
        assert library.resolve(pointer, document_id=doc)["document_id"] == doc
    assert SourceLibrary([first]).view_digest != SourceLibrary([second]).view_digest


def test_all_consumed_metadata_is_frozen_not_mutable_input():
    row = snapshot(priority=1)
    library = SourceLibrary([row])
    before = library.view_digest
    row["priority"] = 3
    row["section_blocks"][0]["text"] = "Tampered"
    assert library.read(only_document(library))["units"][0]["text"] == "Old trees."
    assert before != SourceLibrary([row]).view_digest


def test_raw_context_restores_ancestry_tab_speaker_table_and_footnote():
    html = """<h2>Past</h2><h3>Local custom</h3><h4>Witness</h4>
      <div data-title="Horde"><dl><dt>Scholar</dt><dd>A report.<sup class="reference">
      <a href="#cite_note-1">[1]</a></sup></dd></dl></div>
      <h2>Present</h2><table><tr><th rowspan="2">Group</th><th>Work</th></tr>
      <tr><td colspan="2">Keepers</td></tr></table>
      <ol class="references"><li id="cite_note-1">Vision account; not an eyewitness report.</li></ol>"""
    library = SourceLibrary(
        [
            snapshot(
                parse_html=html,
                section_blocks=[
                    {
                        "text": "A report. [1]",
                        "section_role": "witness",
                        "parent_section_role": "past",
                    },
                    {"text": "Keepers", "section_role": "present"},
                ],
            )
        ]
    )
    units = library.read(only_document(library))["units"]
    assert units[0]["headings"] == ["Past", "Local custom", "Witness"]
    contexts = [library.read_context(h)["units"][0] for h in units[0]["context_handles"]]
    assert {r["kind"] for r in contexts} == {"tab", "speaker", "footnote"}
    assert any("Vision account" in r["text"] for r in contexts)
    for context in contexts:
        assert context["pointer"] is None
        assert library.pointer_for(context["evidence_id"]) is None
    table = library.read_context(units[1]["context_handles"][0])["units"][0]
    assert table["kind"] == "table"
    assert "Row 0, cell 0, th, rowspan=2" in table["text"]
    assert "Row 1, cell 0, td, rowspan=1, colspan=2: Keepers" in table["text"]


def test_duplicate_raw_text_does_not_choose_first_heading():
    library = SourceLibrary(
        [
            snapshot(
                parse_html="<h2>Old</h2><p>Same.</p><h2>New</h2><p>Same.</p>",
                section_blocks=[{"text": "Same.", "section_role": "flattened"}],
            )
        ]
    )
    unit = library.read(only_document(library))["units"][0]
    assert unit["raw_match_status"] == "ambiguous"
    assert unit["headings"] == ["flattened"]


def test_orientation_balances_setup_against_large_root_and_records_unread():
    root = snapshot(section_blocks=[{"text": "x" * 10000, "section_role": "lead"}])
    setup = snapshot(
        source_id="setup",
        auxiliary_role="storyline",
        url="https://warcraft.wiki.gg/wiki/Grove_storyline",
        section_blocks=[{"text": "Early helper needs aid.", "section_role": "setup"}],
    )
    extra = snapshot(source_id="extra", auxiliary_role="faction_profile")
    library = SourceLibrary([root, setup, extra])
    orientation = library.orientation("zone-grove", max_chars=200)
    assert any(u["text"] == "Early helper needs aid." for u in orientation["units"])
    assert orientation["unread"][0]["characters"] > 9000
    assert orientation["unoffered_document_count"] == 1
    assert sum(len(u["text"]) for u in orientation["units"]) <= 200


def test_missing_identity_context_only_body_and_unknown_metadata_are_honest():
    missing = snapshot()
    missing.pop("revision_id")
    library = SourceLibrary([missing, snapshot(section_blocks=[])])
    assert library.manifest()["unavailable"][0]["reason"] == "missing_source_identity"
    unit = library.read(only_document(library))["units"][0]
    assert unit["pointer_status"] == "context_only"
    assert library.metadata("zone-grove")["parent_continent"] == "Unknown"
    assert library.metadata("zone-grove")["instance_type"] is None


def test_instance_type_requires_explicit_metadata_and_parent():
    row = snapshot(
        entity_id="instance-room",
        entity_type="instance",
        name="Room",
        parent_zone_id="zone-grove",
        infobox={"Type": "Dungeon"},
    )
    assert SourceLibrary([row]).metadata("instance-room")["instance_type"] == "dungeon"
    assert SourceLibrary([row]).metadata("instance-room")["parent_zone_id"] == "zone-grove"
    unknown = deepcopy(row)
    unknown["infobox"] = {}
    assert SourceLibrary([unknown]).metadata("instance-room")["instance_type"] is None


def test_unread_handles_foreign_role_and_unknown_reads_fail():
    library = SourceLibrary([snapshot()])
    with pytest.raises(ValueError, match="unread"):
        library.record("invented")
    with pytest.raises(ValueError, match="Unknown source"):
        library.read("foreign")
    unit = library.read(only_document(library))["units"][0]
    with pytest.raises(ValueError, match="not offered"):
        library.validate_evidence([unit["evidence_id"]], allowed_ids=set())
    manifest = library.source_manifest([unit["evidence_id"]])
    assert manifest[0]["pointer"]["locator"].endswith("block:0:0:10")
    json.dumps(manifest)


def test_links_and_search_expose_sources_without_invented_entity_types():
    row = snapshot(
        section_blocks=[
            {
                "text": "The keepers study old trees.",
                "section_role": "lead",
                "links": [{"anchor_text": "keepers", "href": "/wiki/Keepers"}],
            }
        ]
    )
    library = SourceLibrary([row])
    hit = library.search("keepers")[0]
    assert hit["block_index"] == 0
    assert "evidence_id" not in hit  # A search hit still needs an exact read.
    assert (
        library.list_links(only_document(library))[0]["url"]
        == "https://warcraft.wiki.gg/wiki/Keepers"
    )
    assert "kind" not in library.list_links(only_document(library))[0]


def test_orientation_reads_guide_after_long_root_and_context_is_bounded():
    library = SourceLibrary(
        [
            snapshot(
                section_blocks=[
                    {"text": "x" * 10000, "section_role": "lead"},
                    {"text": "The original predicament.", "section_role": "adventure_guide"},
                ]
            )
        ]
    )
    orientation = library.orientation("zone-grove", max_chars=100)
    assert any(u["text"] == "The original predicament." for u in orientation["units"])
    assert sum(len(u["text"]) for u in orientation["units"]) <= 100
    assert orientation["unread"][0]["selection"] is None


def test_parent_notice_scope_quest_phase_and_citation_spacing_survive():
    library = SourceLibrary(
        [
            snapshot(
                parse_html="""<h2>Variant</h2>
        <div class="hatnote">This variant is fictional.</div><h3>Speaker</h3>
        <p>Known account.<sup><a href="#cite_note-9">[9]</a></sup></p>
        <ol><li id="cite_note-9">Original note is long enough to require another read.</li></ol>""",
                section_blocks=[
                    {
                        "text": "This section concerns content related to an older representation.",
                        "section_role": "speaker",
                    },
                    {"text": "Known account. [ 9 ]", "section_role": "speaker"},
                ],
            )
        ]
    )
    unit = library.read(only_document(library), selection=1)["units"][0]
    assert unit["phase"] == ["This section concerns content related to an older representation."]
    contexts = [library.read_context(h, max_chars=8) for h in unit["context_handles"]]
    assert {r["units"][0]["kind"] for r in contexts} == {"notice", "footnote"}
    assert all(r["unread"] and r["next_start"] == 8 for r in contexts)
    assert all(len(r["units"][0]["text"]) == 8 for r in contexts)


def test_registry_only_admits_explicit_page_ownership_not_profile_guess():
    child = snapshot(
        entity_id="instance-room",
        entity_type="instance",
        source_id="src-room",
        name="Room",
        parent_zone_id="zone-grove",
        infobox={"Type": "Dungeon"},
    )
    profile = snapshot(
        source_id="profile", auxiliary_role="character_profile", name="Uncertain actor"
    )
    library = SourceLibrary([snapshot(), child, profile])
    targets = library.registry_targets("instance-room")
    assert set(targets) == {"zone-grove", "instance-room"}
    assert targets["instance-room"]["metadata"]["parent_zone_id"] == "zone-grove"
    assert targets["instance-room"]["parent_zone_id"] == "zone-grove"
    assert targets["instance-room"]["instance_type"] == "dungeon"
    assert targets["instance-room"]["evidence_ids"]
    assert set(library.registry_targets("zone-grove")) == set(targets)


def test_handles_are_compact_but_manifest_keeps_full_wrapper_hashes():
    library = SourceLibrary([snapshot()])
    doc = only_document(library)
    unit = library.read(doc)["units"][0]
    assert len(doc) == 16
    assert len(unit["evidence_id"]) == 15
    assert "pointer" not in unit
    assert len(library.manifest()["documents"][doc]["wrapper_digest"]) == 64
    assert library.pointer_for(unit["evidence_id"]) is not None


def test_original_quest_structure_is_context_and_completion_stays_labelled():
    row = snapshot(
        quest_record={"prerequisites": ["First task"], "faction": "Alliance"},
        section_blocks=[{"text": "The work is finished.", "section_role": "completion_edit"}],
    )
    library = SourceLibrary([row])
    doc = only_document(library)
    assert library.read(doc)["units"][0]["phase"] == ["completion_edit"]
    contexts = [
        library.read_context(h)["units"][0] for h in library.documents[doc]["context_handles"]
    ]
    quest = next(r for r in contexts if r["kind"] == "quest_record")
    assert json.loads(quest["text"]) == row["quest_record"]
    assert library.pointer_for(quest["evidence_id"]) is None


def test_repeated_identical_heading_tags_do_not_leak_old_notice():
    library = SourceLibrary(
        [
            snapshot(
                parse_html="""<h2>Past</h2><h3>Same</h3>
        <div class="hatnote">Old variant only.</div><p>Old report.</p>
        <h2>Present</h2><h3>Same</h3><p>New report.</p>""",
                section_blocks=[
                    {"text": "Old report.", "section_role": "same", "parent_section_role": "past"},
                    {
                        "text": "New report.",
                        "section_role": "same",
                        "parent_section_role": "present",
                    },
                ],
            )
        ]
    )
    old, new = library.read(only_document(library))["units"]
    assert old["context_handles"]
    assert not new["context_handles"]
    assert new["headings"] == ["Present", "Same"]


def test_flat_role_marker_does_not_cross_parent_context():
    library = SourceLibrary(
        [
            snapshot(
                section_blocks=[
                    {
                        "text": "This section concerns an old variant.",
                        "section_role": "same",
                        "parent_section_role": "past",
                    },
                    {
                        "text": "Current account.",
                        "section_role": "same",
                        "parent_section_role": "present",
                    },
                ]
            )
        ]
    )
    assert library.read(only_document(library), selection=1)["units"][0]["phase"] == []


def test_table_context_limit_includes_cell_text_and_structural_metadata():
    html = "<table><tr><th>Role</th><td>" + "x" * 10000 + "</td></tr></table>"
    library = SourceLibrary([snapshot(parse_html=html, section_blocks=[{"text": "Role"}])])
    unit = library.read(only_document(library))["units"][0]
    handle = unit["context_handles"][0]
    read = library.read_context(handle, max_chars=8)
    assert len(read["units"][0]["text"]) == 8
    assert "cells" not in read["units"][0]
    assert len(json.dumps(read)) < 1000
    assert read["unread"] > 10000
    whole = ""
    cursor = 0
    while cursor is not None:
        part = library.read_context(handle, start=cursor, max_chars=1000)
        whole += part["units"][0]["text"]
        cursor = part["next_start"]
    assert "Row 0, cell 1, td, rowspan=1, colspan=1: " + "x" * 10000 in whole


def test_returned_reads_headers_and_search_results_cannot_change_frozen_view():
    library = SourceLibrary([snapshot()])
    doc = only_document(library)
    before = library.view_digest
    read = library.read(doc)["units"][0]
    read["headings"].append("Injected")
    read["context_handles"].append("foreign")
    headers = library.documents
    headers[doc]["outline"].append("Injected")
    headers[doc]["name"] = "Injected"
    hits = library.search("trees")
    hits[0]["outline"].append("Injected")
    hits[0]["limitations"].clear()
    assert library.read(doc)["units"][0]["headings"] == ["lead"]
    assert library.read(doc)["units"][0]["context_handles"] == []
    assert library.documents[doc]["outline"] == ["lead"]
    assert library.documents[doc]["name"] == "Grove"
    assert library.documents[doc]["limitations"]
    assert library.view_digest == before


def test_observed_profile_title_null_role_and_partial_raw_context_are_explicit():
    row = snapshot(
        name="Owner region",
        infobox={"_title": "Observed source title"},
        auxiliary_role=None,
        parse_html="<p>Old trees.</p>",
    )
    library = SourceLibrary([row])
    header = library.documents[only_document(library)]
    assert header["name"] == "Observed source title"
    assert header["name_origin"] == "infobox_title"
    assert header["owner_name"] == "Owner region"
    assert header["source_role"] == "primary"
    assert header["limitations"]
    assert library.orientation("zone-grove")["units"]


def test_url_title_fallback_is_an_unverified_label_not_page_identity():
    library = SourceLibrary(
        [
            snapshot(
                name="Owner school",
                auxiliary_role="character_profile",
                url="https://warcraft.wiki.gg/wiki/Barov?oldid=1#History",
            )
        ]
    )
    header = library.documents[only_document(library)]
    assert header["name"] == "Barov"
    assert header["name_origin"] == "url_title_unverified"
    assert header["owner_name"] == "Owner school"
    assert header["page_id"] == "zone-grove"


def test_view_digest_binds_full_wrappers_and_unavailable_sources():
    valid = snapshot()
    unavailable = snapshot(source_id="unavailable")
    unavailable.pop("revision_id")
    first = SourceLibrary([valid, unavailable])
    assert first.view_digest == SourceLibrary([unavailable, valid]).view_digest
    assert first.view_digest != SourceLibrary([valid]).view_digest
    changed = deepcopy(unavailable)
    changed["body"] = "Changed unavailable source."
    assert first.view_digest != SourceLibrary([valid, changed]).view_digest
    from pipeline.generate.saved_evidence import content_digest

    expected = content_digest(
        {
            "documents": [content_digest(valid)],
            "unavailable": [
                {"wrapper_digest": content_digest(unavailable), "reason": "missing_source_identity"}
            ],
        }
    )
    assert first.view_digest == expected


def test_quoted_named_article_beats_repeated_navigation_in_other_documents():
    target = snapshot(
        source_id="watch",
        url="https://warcraft.wiki.gg/wiki/The_Cedar_Watch",
        infobox={"_title": "The Cedar Watch"},
        section_blocks=[
            {
                "text": "Wardens request aid from their sheltered camp.",
                "section_role": "description",
            }
        ],
    )
    navigation = [
        snapshot(
            source_id=f"other-{i}",
            url=f"https://warcraft.wiki.gg/wiki/Other_{i}",
            infobox={"_title": f"Other notice {i}"},
            section_blocks=[
                {"text": "The Cedar Watch woodland report", "section_role": "navigation"}
                for _ in range(10)
            ],
        )
        for i in range(3)
    ]
    library = SourceLibrary([*navigation, target])
    hits = library.search('"The Cedar Watch" woodland report', limit=4)
    assert hits[0]["url"] == target["url"]
    assert hits[0]["exact_title_match"]
    assert len({hit["document_id"] for hit in hits}) == len(hits) == 4
    assert all("evidence_id" not in hit for hit in hits)


def test_topical_search_uses_whole_words_headings_and_ignores_query_noise():
    woodland = snapshot(
        source_id="woodland",
        url="https://warcraft.wiki.gg/wiki/Woodland",
        section_blocks=[{"text": "Wolves prowl the forest.", "section_role": "lead"}],
    )
    unrelated = snapshot(
        source_id="unrelated",
        url="https://warcraft.wiki.gg/wiki/Unrelated",
        section_blocks=[
            {"text": "Werewolves study forestry before sunset.", "section_role": "lead"}
        ],
    )
    restored = snapshot(
        source_id="restored",
        url="https://warcraft.wiki.gg/wiki/Restored",
        section_blocks=[{"text": "Trees recover.", "section_role": "restoration_edit"}],
    )
    library = SourceLibrary([woodland, unrelated, restored])
    hits = library.search("the wolves in the forest for the report")
    assert [hit["url"] for hit in hits] == [woodland["url"]]
    assert library.search("restoration")[0]["url"] == restored["url"]
    assert library.search("for the and") == []
