"""Actual invitation maps bind a point to its delivered giver/faction clause."""

import pytest
from test_guide_maps import observation, qualified_catalog
from test_guide_npc_location_maps import npc_location
from test_guide_stories import payload_for, quest_library

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import SourceView
from pipeline.research.guide_correction_contracts import CorrectionContractProblem
from pipeline.research.guide_correction_entries import _retain_requalified_map
from pipeline.research.guide_entries import EntryMapProposal, qualify_entry_map
from pipeline.research.guide_maps import resolve_giver_map
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    story_family_id,
    story_invitations,
    validate_story_decisions,
)
from pipeline.research.normalization import normalize_wikitext


def invitation_map(tmp_path, source, *, faction="horde", giver="Warden Varo", excerpt=None):
    library, offered = quest_library(tmp_path, [{"id": 101, "title": "A Common Danger", "side": "Both", "start": source}])
    quest = observe_quests(library, offered)[0]
    data = payload_for([quest])
    data["groups"][0]["entries"][0].update(faction=faction, giver_name=giver,
        faction_evidence_ids=quest.giver_evidence_ids)
    payload = StoryDecisionPayload.model_validate(data)
    validate_story_decisions(payload, quests=[quest], library=library, offered_evidence_ids=offered, subject_page_id="zone-grove")
    coordinate = quest.giver_evidence_ids[0]
    if excerpt is not None:
        # The mapper receives the selected reread, not an unused full Start
        # original from the earlier story-research role.
        offered.remove(coordinate)
        row = library.record(coordinate)
        start, stop = excerpt(source)
        coordinate = library.read(row["document_id"], selection="field:" + row["field_id"],
            start=start, max_chars=stop-start)["units"][0]["evidence_id"]
        offered.append(coordinate)
    candidate = observation(quest).model_copy(update={"faction": faction, "giver_name": giver,
        "giver_evidence_ids": [coordinate, *quest.field_evidence["id"]],
        "coordinate_evidence_id": coordinate, "route_scope_evidence_ids": [coordinate]})
    group, entry = payload.groups[0], payload.groups[0].entries[0]
    resolution = qualify_entry_map(EntryMapProposal(route_key="route", coordinates=candidate, external_coordinate_id=None),
        entry=entry, group=group, quests=[quest], library=library, sources=None, map_catalog=qualified_catalog(),
        depiction_key="standing", offered_evidence_ids=offered)
    route = story_family_id("zone-grove", quest) + "-" + entry.route_key
    cards, gaps = story_invitations(payload, zone_id="zone-grove", quests=[quest], maps={route: resolution})
    return resolution, cards, gaps, library.record(coordinate)


@pytest.mark.parametrize("template", ["Co", "Coords"])
@pytest.mark.parametrize("separator", ["; ", "\n", "<br/>"])
@pytest.mark.parametrize("narrow", [False, True])
def test_full_and_exact_second_giver_clause_emit_the_correct_public_pin(tmp_path, template, separator, narrow):
    source = ("Alliance: [[Warden Lysa]] {{" + template + "|35|62|Western Plaguelands}}" + separator
              + "Horde: [[Warden Varo]] {{" + template + "|45|72|Western Plaguelands}}")
    excerpt = (lambda value: (value.index("Horde:"), len(value))) if narrow else None
    resolution, cards, gaps, row = invitation_map(tmp_path, source, excerpt=excerpt)
    assert resolution.status == "resolved", resolution.gaps
    assert not gaps and len(cards) == 1
    assert (cards[0].map_target.ui_map_id, cards[0].map_target.x, cards[0].map_target.y) == (22, .45, .72)
    assert cards[0].giver_name == "Warden Varo" and cards[0].faction == "horde"
    provenance = resolution.coordinate_provenance
    assert source[provenance["clause_start"]:provenance["clause_stop"]] == provenance["original_clause"]
    assert source[provenance["coordinate_start"]:provenance["coordinate_stop"]] == "{{" + template + "|45|72|Western Plaguelands}}"
    assert provenance["evidence_id"] == row["evidence_id"]


@pytest.mark.parametrize("source,excerpt", [
    ("Historical: Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}", lambda text: (text.index("Horde:"), len(text))),
    ("{{Classic only|Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}}}", lambda text: (text.index("Horde:"), len(text)-2)),
    ("Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}} (before the change)", lambda text: (0, text.index(" ("))),
    ("Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}", lambda text: (text.index("[["), len(text))),
    ("Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}", lambda text: (text.index("{{"), len(text))),
])
def test_cropped_reads_cannot_erase_governing_context_or_delivery_requirements(tmp_path, source, excerpt):
    resolution, cards, gaps, _ = invitation_map(tmp_path, source, excerpt=excerpt)
    assert resolution.status == "gap" and resolution.target is None
    assert resolution.gaps and not cards and gaps


@pytest.mark.parametrize("source", [
    "Horde: [[Warden Varo impostor]] {{Co|45|72|Western Plaguelands}}",
    "Alliance: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}",
    "Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}{{Co|40|50|Western Plaguelands}}",
    "Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}; Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}",
    "Horde: [[Warden Varo]] {{Classic only|{{Co|45|72|Western Plaguelands}}}}",
    "Horde: [[Warden Varo|Varo; Horde: another]] {{Co|45|72|Western Plaguelands|conditional; result}}",
    "Horde: [[Warden Varo]] {{Co|NaN|72|Western Plaguelands}}",
])
def test_ambiguous_wrong_or_conditionally_nested_routes_never_emit_verified_pins(tmp_path, source):
    resolution, cards, gaps, _ = invitation_map(tmp_path, source)
    assert resolution.status == "gap" and resolution.target is None
    assert resolution.gaps and not cards and gaps


def test_faction_word_inside_givers_name_is_not_specific_route_proof(tmp_path):
    resolution, cards, gaps, _ = invitation_map(tmp_path,
        "[[Horde Warden]] {{Co|35|62|Western Plaguelands}}", giver="Horde Warden")
    assert resolution.status == "gap" and resolution.target is None
    assert "faction" in " ".join(resolution.gaps)
    assert not cards and gaps


def test_current_requalification_retains_unchanged_old_map_and_records_new_association(tmp_path):
    candidate, _, _, _ = invitation_map(tmp_path, "Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}")
    assert candidate.status == "resolved"
    retained = candidate.model_copy(update={"coordinate_provenance": None}, deep=True)
    original = retained.model_dump_json()
    result, audit = _retain_requalified_map(retained, candidate, route_key="route")
    assert result.model_dump_json() == original
    assert audit["only_changed_field"] == "/coordinate_provenance"
    assert audit["new_literal_source_association"] == candidate.coordinate_provenance


@pytest.mark.parametrize("change", ["point", "giver", "faction", "evidence", "status", "provenance_kind"])
def test_new_span_diagnostics_cannot_preserve_changed_or_wrong_old_maps(tmp_path, change):
    candidate, _, _, _ = invitation_map(tmp_path, "Horde: [[Warden Varo]] {{Co|45|72|Western Plaguelands}}")
    retained = candidate.model_copy(update={"coordinate_provenance": None}, deep=True)
    if change == "point":
        retained.target.x = .35  # The original audit's wrong first-giver point.
    elif change == "giver":
        retained.giver_name = "Warden Lysa"
    elif change == "faction":
        retained.faction = "alliance"
    elif change == "evidence":
        retained.evidence_ids = retained.evidence_ids[:-1]
    elif change == "status":
        retained.status = "gap"
        retained.target = None
    else:
        candidate.coordinate_provenance["source_kind"] = "invented-source-kind"
    with pytest.raises(CorrectionContractProblem, match="correction_unaffected_map_changed"):
        _retain_requalified_map(retained, candidate, route_key="route")


def source_with_context(library, selected_capture, *, prefix="", suffix=""):
    source = library.store.get_raw(selected_capture.raw_object_refs[0]).decode()
    source = prefix + source + suffix
    raw = library.store.put_raw(source.encode())
    replacement = normalize_wikitext(source, identity=selected_capture.identity, raw_object_hash=raw)
    library.store.put_capture(replacement)
    captures = [capture.digest for capture in library._captures.values() if capture.digest != selected_capture.digest]
    reader = CaptureLibrary(library.store, SourceView(capture_digests=(*captures, replacement.digest)))
    offered = [unit["evidence_id"] for doc, capture in reader._captures.items() for field in capture.fields if field.text
               for unit in reader.read(doc, selection="field:" + field.id)["units"]]
    return reader, offered


@pytest.mark.parametrize("heading,valid", [("Historical locations", False), ("Former locations", False),
                                           ("Locations", True), ("Current locations", True)])
@pytest.mark.parametrize("npc", [False, True])
def test_canonical_section_context_rejects_obsolete_locations_without_banning_current_sections(tmp_path, heading, valid, npc):
    if npc:
        old, _, original = npc_location(tmp_path, typed=True)
        capture = old._captures[old.record(original.coordinate_evidence_id)["document_id"]]
    else:
        old, _ = quest_library(tmp_path)
        capture = next(iter(old._captures.values()))
    library, offered = source_with_context(old, capture, prefix="== " + heading + " ==\n")
    candidate = observation(observe_quests(library, offered)[0])
    if npc:
        candidate.giver_name = "Nathaniel Dumah"
        candidate.coordinate_evidence_id = next(eid for eid in offered if library.record(eid).get("field_group", "").casefold() == "npcbox"
                                               and library.record(eid).get("field_name") == "location")
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing")
    assert (result.status == "resolved") == valid, result.gaps
    if not valid:
        assert result.target is None


@pytest.mark.parametrize("prefix,suffix,valid", [
    ("", "\nOrdinary following prose.\n{{Elinks-quest|101}}", True),
    ("Historical:\n", "", False),
    ("{{Classic only|", "}}", False),
])
def test_start_owner_follows_canonical_ancestry_instead_of_banning_unrelated_following_content(tmp_path, prefix, suffix, valid):
    old, _ = quest_library(tmp_path)
    capture = next(iter(old._captures.values()))
    library, offered = source_with_context(old, capture, prefix=prefix, suffix=suffix)
    candidate = observation(observe_quests(library, offered)[0])
    result = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing")
    assert (result.status == "resolved") == valid, result.gaps


@pytest.mark.parametrize("template", ["Co", "Coords"])
@pytest.mark.parametrize("location,valid", [
    ("{{%s|48|32|Western Plaguelands}}", True),
    ("{{%s|48|32|Western Plaguelands}}{{Co|50|35|Western Plaguelands}}", False),
    ("{{Classic only|{{%s|48|32|Western Plaguelands}}}}", False),
    ("Historical: {{%s|48|32|Western Plaguelands}}", False),
])
@pytest.mark.parametrize("typed", [False, True])
def test_npc_location_requires_one_current_literal_point_for_both_template_forms(tmp_path, monkeypatch, template, location, valid, typed):
    monkeypatch.setattr("test_guide_npc_location_maps.LOCATION", location % template)
    library, offered, candidate = npc_location(tmp_path, typed=typed)
    resolution = resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing")
    assert (resolution.status == "resolved") == valid
    if valid:
        assert (resolution.target.x, resolution.target.y) == (.48, .32)
        assert resolution.coordinate_provenance["coordinate_space"] == "verified_npc_location_parameter"
    else:
        assert resolution.target is None and resolution.gaps
