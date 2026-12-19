"""Selective original-source handoffs retain references, context and read room."""

from copy import deepcopy
from typing import Any

import pytest
from pydantic import BaseModel

from pipeline.research.library import SourceLibrary
from pipeline.research.models import ProjectedTextUnit
from pipeline.research.packets import editor_review_view, referenced_evidence, select_source_packet
from pipeline.research.wire import expand_source_records


class Reader:
    def __init__(self, *records: dict[str, Any]) -> None:
        self.records = {record["evidence_id"]: record for record in records}

    def record(self, evidence_id: str) -> dict[str, Any]:
        if evidence_id not in self.records:
            raise ValueError("Unknown or unread evidence handle")
        return deepcopy(self.records[evidence_id])


def record(key: str, **changes: Any) -> dict[str, Any]:
    return {
        "evidence_id": key, "document_id": "doc-one", "block_index": 0,
        "headings": ["A substantial account"], "phase": ["An uncertain report"],
        "context_handles": ["ctx-attribution"], "pointer_status": "resolved",
        "text": "Élan 🐉 recalls a disputed past.", "start": 0, "end": 31,
        **changes,
    }


def test_reference_extraction_uses_typed_fields_in_saved_json_and_models() -> None:
    class Payload(BaseModel):
        evidence_ids: list[str]

    payload = {
        "key": "ev-not-a-reference", "reason": "Mention ev-prose",
        "depiction": {"entry_basis_evidence_ids": ["ev-frame"]},
        "account": {"evidence_ids": ["ev-account", "ev-frame"]},
        "identity": {"metadata_evidence_ids": ["ev-name"]},
        "record": {"evidence_id": "ev-record"},
    }
    assert referenced_evidence(payload, Payload(evidence_ids=["ev-model"])) == {
        "ev-frame", "ev-account", "ev-name", "ev-record", "ev-model",
    }


def test_mandatory_originals_and_independent_orientation_survive_unchanged() -> None:
    cited = record("ev-cited", context_spans=[{
        "kind": "notice", "text": "Uncertain report", "start": 4, "end": 15,
        "covers_excerpt": False,
    }], arbitrary_extension={"warning": ["Do not generalize"]})
    orientation = record("ev-orientation", document_id="doc-setup", phase=["Local opening"])
    unrelated = record("ev-unrelated", document_id="doc-side-story", text="x" * 5000)
    selection = select_source_packet(
        Reader(cited, orientation, unrelated), required_ids=["ev-cited"],
        orientation_ids=["ev-orientation"], available_ids=["ev-unrelated"],
    )
    assert not selection.overflow
    assert expand_source_records(selection.source_records) == [cited, orientation]
    assert selection.omitted_ids == ("ev-unrelated",)
    assert selection.manifest()["omitted_documents"] == [
        {"document_id": "doc-side-story", "previously_read_passages_omitted": 1},
    ]


def test_already_read_original_note_remains_attached_to_its_passage() -> None:
    cited = record("ev-cited")
    note = record("ev-note", block_index=None, context_handle="ctx-attribution",
                  context_handles=[], text="Vision account, not an eyewitness report.")
    selection = select_source_packet(Reader(cited, note), required_ids=["ev-cited"],
                                     available_ids=["ev-note"])
    assert set(selection.mandatory_ids) == {"ev-cited", "ev-note"}
    assert "Vision account" in str(selection.source_records)


def test_optional_neighbor_cannot_lose_its_original_note_to_fit_budget() -> None:
    cited = record("ev-cited")
    neighbor = record("ev-neighbor", block_index=1, context_handles=["ctx-late"])
    note = record("ev-note", block_index=None, context_handle="ctx-late",
                  context_handles=[], text="A later vision " * 100)
    reader = Reader(cited, neighbor, note)
    alone = select_source_packet(reader, required_ids=["ev-cited"])
    selection = select_source_packet(reader, required_ids=["ev-cited"],
                                     available_ids=["ev-neighbor", "ev-note"],
                                     max_chars=alone.serialized_chars + 500)
    assert selection.selected_ids == ("ev-cited",)
    assert set(selection.omitted_ids) == {"ev-neighbor", "ev-note"}


def test_only_coherent_already_read_neighbors_fill_optional_space() -> None:
    records = [
        record("ev-cited", block_index=5),
        record("ev-before", block_index=4),
        record("ev-after", block_index=6),
        record("ev-far", block_index=9),
        record("ev-other-heading", block_index=4, headings=["A minor diversion"]),
        record("ev-late", block_index=6, phase=["After the confrontation"]),
    ]
    selection = select_source_packet(Reader(*records), required_ids=["ev-cited"],
                                     available_ids=[r["evidence_id"] for r in reversed(records)])
    assert selection.selected_ids == ("ev-before", "ev-cited", "ev-after")
    assert set(selection.omitted_ids) == {"ev-far", "ev-other-heading", "ev-late"}


def test_repeated_plain_subreads_do_not_displace_neighboring_context() -> None:
    whole = record("ev-whole", text="An entire account.", start=0, end=18)
    part = record("ev-part", text="entire", start=3, end=9)
    neighbor = record("ev-neighbor", block_index=1)
    selection = select_source_packet(Reader(whole, part, neighbor), required_ids=["ev-whole"],
                                     available_ids=["ev-part", "ev-neighbor"])
    assert selection.selected_ids == ("ev-whole", "ev-neighbor")
    assert selection.omitted_ids == ("ev-part",)


def test_referenced_subreads_are_kept_even_when_redundant() -> None:
    records = [record("ev-whole", text="An entire account.", start=0, end=18),
               record("ev-part", text="entire", start=3, end=9)]
    selection = select_source_packet(Reader(*records), required_ids=["ev-whole", "ev-part"])
    assert set(selection.selected_ids) == {"ev-whole", "ev-part"}


@pytest.mark.parametrize("limits", [{"max_chars": 1}, {"max_records": 1}])
def test_mandatory_overflow_preserves_every_original_and_reports_failure(limits: dict[str, int]) -> None:
    records = [record("ev-one"), record("ev-two", block_index=1)]
    selection = select_source_packet(Reader(*records), required_ids=["ev-one", "ev-two"], **limits)
    assert selection.overflow
    assert set(selection.selected_ids) == {"ev-one", "ev-two"}
    assert selection.manifest()["mandatory_overflow"] is True
    assert not selection.omitted_ids


def test_budgeted_selection_is_deterministic_and_does_not_modify_sources() -> None:
    records = [record("ev-one"), record("ev-two", block_index=1),
               record("ev-three", block_index=2)]
    original = deepcopy(records)
    reader = Reader(*records)
    first = select_source_packet(reader, required_ids=["ev-two"],
                                 available_ids=["ev-one", "ev-three"], max_records=2)
    second = select_source_packet(reader, required_ids=["ev-two"],
                                  available_ids=["ev-three", "ev-one"], max_records=2)
    assert first.packet() == second.packet()
    assert first.selected_ids == ("ev-one", "ev-two")
    first.packet()["source_records"]["documents"].clear()
    assert records == original
    assert first.packet() == second.packet()


def test_unknown_required_or_available_handle_is_rejected() -> None:
    reader = Reader(record("ev-known"))
    with pytest.raises(ValueError, match="unread"):
        select_source_packet(reader, required_ids=["ev-unknown"])
    with pytest.raises(ValueError, match="unread"):
        select_source_packet(reader, required_ids=["ev-known"], available_ids=["ev-unknown"])


def test_actual_saved_reader_passage_and_its_long_original_note_survive() -> None:
    source = {
        "entity_id": "zone-example", "entity_type": "zone", "name": "Example",
        "source_id": "src-example", "revision_id": "rev-one",
        "url": "https://warcraft.wiki.gg/wiki/Example", "infobox": {},
        "section_blocks": [{"text": "A disputed account. [1]", "section_role": "History"}],
        "parse_html": '<h2>History</h2><p>A disputed account.<sup class="reference">'
        '<a href="#cite_note-1">[1]</a></sup></p><ol class="references">'
        '<li id="cite_note-1">A vision, not an eyewitness account.</li></ol>',
    }
    library = SourceLibrary([source])
    doc = next(iter(library.documents))
    passage = library.read(doc)["units"][0]
    note = library.read_context(passage["context_handles"][0])["units"][0]
    selection = select_source_packet(library, required_ids=[passage["evidence_id"]],
                                     available_ids=[note["evidence_id"]])
    assert set(selection.mandatory_ids) == {passage["evidence_id"], note["evidence_id"]}
    assert "not an eyewitness" in str(selection.source_records)
    assert library.pointer_for(passage["evidence_id"]) is not None


def test_positive_bounds_are_required() -> None:
    with pytest.raises(ValueError, match="positive"):
        select_source_packet(Reader(), required_ids=[], max_chars=0)


def review_inputs() -> dict[str, Any]:
    def account(key: str, essential: bool, rule: str) -> dict[str, Any]:
        return {"key": key, "essential": essential, "constraint_keys": [rule], "evidence_ids": ["ev-" + key],
                "purpose": "Explain the institution", "premise": "A local institution endures.",
                "stakes": "Its work continues.", "scope": {"qualification": "Keep the original qualifier."}}

    def constraint(key: str, disposition: str = "ongoing", material: bool = False) -> dict[str, Any]:
        return {"key": key, "disposition": disposition, "material": material, "evidence_ids": ["ev-" + key],
                "text": "Exact scoped source interpretation.", "scope": {"factions": ["One account"]}}

    def question(key: str, material: bool) -> dict[str, Any]:
        return {"key": key, "material": material, "question": "Which public conditions explain the institution?",
                "status": "open", "affected_keys": ["important"], "evidence_ids": ["ev-" + key],
                "next_discriminating_source_or_null": "Read doc-ungranted in the original archive.",
                "resolution_or_null": None}

    important = account("important", True, "material-rule")
    used, unused = account("used", False, "linked-rule"), account("unused", False, "unused-rule")
    return {
        "subject": {"id": "zone-grove", "kind": "zone", "name": "Grove", "parent_continent": "Unknown",
                    "expansion_context": "retail", "parent_zone_id": None, "instance_type": None},
        "brief": {"depiction": {"label": "The standing school", "evidence_ids": ["ev-depiction"]},
                  "accounts": [important, used, unused],
                  "constraints": [constraint("material-rule", material=True), constraint("protected-rule", "protected"),
                                  constraint("linked-rule"), constraint("unused-rule")],
                  "open_questions": [question("material-question", True), question("optional-question", False)],
                  "omissions": [{"subject": "A missing cause", "essential": True, "evidence_ids": ["ev-omission"]},
                                {"subject": "A minor excursion", "essential": False, "evidence_ids": ["ev-excursion"]}]},
        "boundary": {"entry_situation": "The original local opening.", "entry_basis_evidence_ids": ["ev-opening"],
                     "disposition": "revise", "constraints": [constraint("boundary-protected", "protected"),
                                                               constraint("boundary-minor")],
                     "open_questions": [question("boundary-material", True), question("boundary-optional", False)],
                     "findings": [], "safe_material_to_retain": [
                         {"key": "safe-essential", "essential": True, "statement": "An indispensable prior cause.",
                          "evidence_ids": ["ev-safe-essential"]},
                         {"key": "safe-optional", "essential": False, "statement": "An optional prior detail.",
                          "evidence_ids": ["ev-safe-optional"]}]},
        "draft": {"units": [{"key": "present", "account_keys": ["important", "used"], "evidence_ids": ["ev-written"]}],
                  "writer_gaps": [{"account_key": "important", "reason": "An unwritten finer distinction is unknown.",
                                   "essential_meaning_missing": False}]},
        "text_units": [ProjectedTextUnit("zone-grove:currently", "currently", "The institution endures.",
                                         "present", None, True),
                       ProjectedTextUnit("zone-grove:location_cards.0.registry_metadata.location_type",
                                         "location_cards.0.registry_metadata.location_type", "The site is a fortress.",
                                         "card", "location-one", False)],
        "registry_targets": {
            "zone-grove": {"id": "zone-grove", "name": "Grove", "kind": "zone", "metadata_evidence_ids": ["ev-title"],
                           "metadata": {"parent_continent": "Unknown", "expansion_context": "retail",
                                        "parent_zone_id": None, "instance_type": None}},
            "location-one": {"id": "location-one", "provisional": True, "location_type": "fortress",
                             "registry_proof": {"metadata_fields": [{"field": "location_type", "evidence_ids": ["ev-type"]}]},
                             "metadata_evidence_ids": ["ev-type"]},
        },
    }


def test_editor_view_keeps_essential_used_and_protected_meaning_without_optional_obligations() -> None:
    inputs = review_inputs()
    view = editor_review_view(**inputs)
    assert view["brief"]["accounts"] == inputs["brief"]["accounts"][:2]
    assert view["brief"]["constraints"] == inputs["brief"]["constraints"][:3]
    assert view["boundary"]["constraints"] == inputs["boundary"]["constraints"][:1]
    assert view["brief"]["open_questions"] == inputs["brief"]["open_questions"][:1]
    assert view["boundary"]["open_questions"] == inputs["boundary"]["open_questions"][:1]
    assert view["brief"]["omissions"] == inputs["brief"]["omissions"][:1]
    assert view["boundary"]["safe_material_to_retain"] == inputs["boundary"]["safe_material_to_retain"][:1]
    assert view["boundary"]["disposition"] == "revise"  # Presentation never approves the frame.
    assert view["editor_view"]["required_account_keys"] == ["important"]
    assert view["editor_view"]["required_safe_material_keys"] == ["safe-essential"]
    assert view["writer_gaps"] == []


def test_optional_questions_and_unwritten_gaps_remain_nonfactual_unknown_opportunities() -> None:
    inputs = review_inputs()
    view = editor_review_view(**inputs)
    opportunities = view["optional_research_opportunities"]
    assert len(opportunities) == 3
    assert all(item["factual_authority"] is False and item["coverage_required"] is False for item in opportunities)
    assert opportunities[0]["status"] == "open"
    assert opportunities[0]["next_discriminating_source_or_null"] == "Read doc-ungranted in the original archive."
    assert not referenced_evidence(opportunities)
    assert all("document_id" not in item for item in opportunities)
    assert "ev-material-question" in referenced_evidence(view)
    assert "ev-optional-question" not in referenced_evidence(view)
    assert "ev-safe-essential" in referenced_evidence(view)
    assert "ev-safe-optional" not in referenced_evidence(view)


def test_real_missing_essential_meaning_remains_a_gap_including_legacy_defaults() -> None:
    inputs = review_inputs()
    gap = inputs["draft"]["writer_gaps"][0]
    gap["essential_meaning_missing"] = True
    assert editor_review_view(**inputs)["writer_gaps"] == [gap]
    del gap["essential_meaning_missing"]
    assert editor_review_view(**inputs)["writer_gaps"] == [{**gap, "essential_meaning_missing": True}]
    gap["account_key"] = "used"  # An optional parent is not an essential coverage obligation.
    view = editor_review_view(**inputs)
    assert not view["writer_gaps"]
    assert view["optional_research_opportunities"][-1]["essential_meaning_missing"] is True


def test_view_omits_only_conventional_unaudited_host_defaults_not_facts_or_proofs() -> None:
    inputs = review_inputs()
    view = editor_review_view(**inputs)
    assert "parent_continent" not in view["subject"] and "expansion_context" not in view["subject"]
    assert view["subject"]["id"] == "zone-grove" and view["subject"]["instance_type"] is None
    metadata = view["registry_targets"]["zone-grove"]["metadata"]
    assert metadata == {"parent_zone_id": None, "instance_type": None}
    assert view["registry_targets"]["location-one"] == inputs["registry_targets"]["location-one"]
    assert view["registry_targets"]["zone-grove"]["metadata_evidence_ids"] == ["ev-title"]
    inputs["subject"].update(parent_continent="Eastern Kingdoms", expansion_context="cataclysm")
    assert editor_review_view(**inputs)["subject"] == inputs["subject"]


def test_every_actual_visible_and_hidden_text_survives_and_audited_defaults_are_not_hidden() -> None:
    inputs = review_inputs()
    inputs["text_units"].append(ProjectedTextUnit("zone-grove:parent_continent", "parent_continent", "Unknown",
                                                None, None, False))
    view = editor_review_view(**inputs)
    assert len(view["projected_text_units"]) == 3
    assert [item["visible"] for item in view["projected_text_units"]] == [True, False, False]
    assert view["subject"]["parent_continent"] == "Unknown"
    assert view["registry_targets"]["zone-grove"]["metadata"]["parent_continent"] == "Unknown"


def test_complete_artifacts_are_unchanged_and_views_are_bound_to_original_payloads() -> None:
    inputs = review_inputs()
    original = deepcopy(inputs)
    view = editor_review_view(**inputs)
    digests = deepcopy(view["editor_view"]["original_payload_digests"])
    view["brief"]["accounts"][0]["scope"]["qualification"] = "Changed only in this copied view"
    view["registry_targets"]["location-one"]["registry_proof"]["metadata_fields"].clear()
    assert inputs == original
    assert editor_review_view(**inputs)["editor_view"]["original_payload_digests"] == digests
    inputs["brief"]["accounts"][-1]["premise"] = "A different omitted optional idea."
    changed = editor_review_view(**inputs)
    assert changed["editor_view"]["original_payload_digests"]["brief"] != digests["brief"]


def test_unknown_used_accounts_and_writer_gap_targets_fail_instead_of_disappearing() -> None:
    inputs = review_inputs()
    inputs["draft"]["units"][0]["account_keys"].append("not-in-brief")
    with pytest.raises(ValueError, match="unknown accounts"):
        editor_review_view(**inputs)
    inputs = review_inputs()
    inputs["draft"]["writer_gaps"][0]["account_key"] = "not-in-brief"
    with pytest.raises(ValueError, match="unknown account"):
        editor_review_view(**inputs)
