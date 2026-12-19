from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError

from pipeline.contracts.models import InstancePage, SourcePointer, ZonePage
from pipeline.research.models import (
    BoundaryCheckPayload,
    EditorialDraftPayload,
    PageBriefPayload,
    SourceReviewPayload,
    assess_source_review,
)
from pipeline.research.projection import PageMetadata, catalog_metadata_audit_unit, project_draft

_URL = "https://warcraft.wiki.gg/wiki/School"
_POINTER = SourcePointer(source_id="source-school", revision_id="mw:1", locator="block:0:0:10", excerpt_hash="hash")


def _unit(key: str, slot: str, *, title: str | None = None, target: str | None = None) -> dict[str, Any]:
    return {"key": key, "slot": slot, "title_or_null": title, "text": f"The {key} account.",
            "target_ref_or_null": target, "account_keys": [], "evidence_ids": ["e1"]}


def _project(units: list[dict[str, Any]], *, kind: str = "zone", targets: Any = None,
             pointers: Any = None, urls: Any = None, instance_targets: Any = None) -> Any:
    metadata = (PageMetadata("zone-school", "zone", "School", _URL) if kind == "zone"
                else PageMetadata("instance-school", "instance", "School", _URL,
                                  parent_zone_id="zone-school", instance_type="dungeon"))
    return project_draft(metadata, EditorialDraftPayload.model_validate({"units": units, "writer_gaps": []}),
                         {"e1": _POINTER} if pointers is None else pointers,
                         targets or {}, instance_targets or set(),
                         source_urls={"e1": _URL} if urls is None else urls)


def _target(kind: str, **extras: Any) -> dict[str, Any]:
    return {"id": f"{kind}-target", "kind": kind, "name": "Registered name", "wiki_url": _URL,
            "metadata_evidence_ids": ["e1"], **extras}


def _provisional(kind: str, *, subject: str = "zone-school", **extras: Any) -> dict[str, Any]:
    fields = {
        "location": ["location_type", "significance_tag"],
        "quest": ["faction", "start_anchor", "chain_refs"],
        "instance": ["instance_type"],
        "character": ["role"] if extras.get("role", "uncertain") != "uncertain" else [],
        "faction": [],
    }[kind]
    return _target(kind, provisional=True, registry_proof={
        "document_id": "doc-target", "subject_page_id": subject,
        "identity_evidence_ids": ["e1"], "type_evidence_ids": ["e1"],
        "local_relation_evidence_ids": ["e1"],
        "local_relation": "The order maintains the local refuge.",
        "metadata_fields": [{"field": field, "evidence_ids": ["e1"]} for field in fields],
    }, **extras)


def _catalog_enriched(subject: str, *, identifier: str = "instance-school") -> dict[str, Any]:
    return _target("instance", id=identifier, parent_zone_id="zone-school", instance_type="dungeon",
                   metadata={"instance_type": "dungeon"}, catalog_metadata_enrichment={
                       "subject_page_id": subject, "target_id": identifier, "document_id": "doc-school",
                       "field": "instance_type", "value": "dungeon", "identity_evidence_ids": ["e1"],
                       "evidence_ids": ["e1"], "catalog_baseline_digest": "baseline", "entry_digest": "overlay",
                   })


@pytest.mark.parametrize("kind", ["zone", "instance"])
def test_projects_core_history_and_activity_to_current_public_schema(kind: str) -> None:
    projection = _project([
        _unit("identity", "identity"), _unit("present", "present"),
        _unit("past", "history", title="Before the confinement"),
        _unit("study", "activity", title="The old discipline"),
    ], kind=kind)
    (ZonePage if kind == "zone" else InstancePage).model_validate(projection.page)
    assert projection.display["history_sections"] == [{"heading": "Before the confinement", "body": "The past account."}]
    assert projection.page["history_sections"][0]["source_refs"] == [_POINTER.model_dump()]
    assert projection.display["story_activities"] == ["The old discipline: The study account."]
    assert len(projection.unit_to_projection["past"]) == 2
    assert all(projection.unit_to_projection.values())
    assert projection.page["sources"] == [{"source_id": "source-school", "revision_id": "mw:1", "url": _URL}]
    assert "name" in {unit.field_path for unit in projection.text_units}
    if kind == "instance":
        assert not next(unit for unit in projection.text_units if unit.field_path == "instance_type").visible


def test_catalog_own_instance_type_is_audited_without_reclassifying_catalog_identity() -> None:
    units = [_unit("identity", "identity"), _unit("present", "present")]
    original = _project(units, kind="instance")
    target = _catalog_enriched("instance-school")
    enriched = _project(units, kind="instance", targets={"instance-school": target})
    assert enriched.page == original.page and enriched.display == original.display
    audit = next(text for text in enriched.text_units if text.field_path == "instance_type")
    assert len(enriched.text_units) == len(original.text_units)
    assert audit.target_ref_or_null == "instance-school" and not audit.visible
    assert audit.draft_unit_key_or_null is None
    assert audit.id not in {key for ids in enriched.unit_to_projection.values() for key in ids}
    assert "provisional" not in target  # Its parent is the zone, not its own instance ID.
    metadata = PageMetadata("instance-school", "instance", "School", _URL,
                            parent_zone_id="zone-school", instance_type="dungeon")
    reviewed = {text.id: ["e1"] for text in enriched.text_units}
    reviewed.pop(audit.id)
    with pytest.raises(ValueError, match="Missing reviewed evidence"):
        project_draft(metadata, EditorialDraftPayload.model_validate({"units": units, "writer_gaps": []}), {"e1": _POINTER},
                      {"instance-school": target}, set(), source_urls={"e1": _URL},
                      reviewed_evidence_by_text_unit=reviewed)


def test_own_catalog_type_proof_survives_in_sources_and_identity_provenance() -> None:
    target = _catalog_enriched("instance-school")
    target["catalog_metadata_enrichment"]["evidence_ids"] = ["etype"]
    target["metadata_evidence_ids"].append("etype")
    type_pointer = _POINTER.model_copy(update={"source_id": "type-source"})
    projection = _project([_unit("identity", "identity")], kind="instance",
                          targets={"instance-school": target}, pointers={"e1": _POINTER, "etype": type_pointer},
                          urls={"e1": _URL, "etype": _URL + "_Type"})
    assert type_pointer.model_dump() in projection.page["provenance"]["identity_header"]
    assert {source["source_id"] for source in projection.page["sources"]} == {"source-school", "type-source"}


def test_catalog_enrichment_audits_authored_link_and_host_navigation_without_a_card() -> None:
    target = _catalog_enriched("zone-school")
    original_target = {key: value for key, value in target.items() if key != "catalog_metadata_enrichment"}
    card = _unit("school", "instance_link", target="instance-school")
    original = _project([card], targets={"instance-school": original_target}, instance_targets={"instance-school"})
    enriched = _project([card], targets={"instance-school": target}, instance_targets={"instance-school"})
    assert enriched.display == original.display and enriched.page == original.page
    audit = next(text for text in enriched.text_units if ".registry_metadata." in text.field_path)
    assert audit.draft_unit_key_or_null == "school" and audit.id in enriched.unit_to_projection["school"]
    assert audit.target_ref_or_null == "instance-school" and not audit.visible
    metadata = PageMetadata("zone-school", "zone", "School", _URL)
    # The host can audit required navigation even if no author supplied a card.
    host = catalog_metadata_audit_unit(metadata, target, owner_path="instance_links.0",
                                       evidence_pointers={"e1": _POINTER})
    assert host is not None and host[0].target_ref_or_null == "instance-school"
    assert host[0].id == audit.id and host[0].draft_unit_key_or_null is None
    assert host[1] == ["e1"] and not host[0].visible


@pytest.mark.parametrize("defect", ["subject", "target", "value", "nested", "whole_provisional", "unknown", "context"])
def test_catalog_enrichment_cannot_escape_scoped_original_proof_audit(defect: str) -> None:
    target = _catalog_enriched("instance-school")
    proof = target["catalog_metadata_enrichment"]
    pointers: dict[str, SourcePointer | None] = {"e1": _POINTER}
    if defect == "subject":
        proof["subject_page_id"] = "zone-school"
    elif defect == "target":
        proof["target_id"] = "instance-other"
    elif defect == "value":
        proof["value"] = "raid"
    elif defect == "nested":
        target["metadata"]["instance_type"] = "raid"
    elif defect == "whole_provisional":
        target["provisional"] = True
    elif defect == "unknown":
        proof["evidence_ids"] = ["unread"]
        target["metadata_evidence_ids"].append("unread")
    else:
        proof["evidence_ids"] = ["context"]
        target["metadata_evidence_ids"].append("context")
        pointers["context"] = None
    with pytest.raises(ValueError, match="Catalog|catalog"):
        _project([_unit("identity", "identity")], kind="instance", targets={"instance-school": target},
                 pointers=pointers)


@pytest.mark.parametrize("slot", ["identity", "present"])
def test_duplicate_scalar_units_and_duplicate_unit_ids_fail(slot: str) -> None:
    with pytest.raises(ValidationError, match="Duplicate scalar slot"):
        _project([_unit("one", slot), _unit("two", slot)])
    with pytest.raises(ValidationError, match="Duplicate draft unit keys"):
        _project([_unit("same", "identity"), _unit("same", "present")])


@pytest.mark.parametrize("kind,slot", [("zone", "character"), ("instance", "location"),
                                       ("instance", "instance_link"), ("instance", "quest_account")])
def test_illegal_page_card_slots_require_prose_instead(kind: str, slot: str) -> None:
    with pytest.raises(ValueError, match="Illegal"):
        _project([_unit("card", slot, target="target", title="Safe title" if slot == "quest_account" else None)], kind=kind)


@pytest.mark.parametrize("slot,title,target", [
    ("identity", "Dropped title", None), ("present", None, "target"),
    ("history", None, None), ("faction", None, None), ("faction", "Invented name", "target"),
])
def test_adapter_shapes_prevent_silent_title_and_target_loss(slot: str, title: Any, target: Any) -> None:
    with pytest.raises(ValidationError):
        _project([_unit("one", slot, title=title, target=target)])


def test_context_evidence_is_allowed_alongside_one_citeable_pointer() -> None:
    unit = _unit("one", "identity")
    unit["evidence_ids"] = ["context", "e1"]
    assert _project([unit], pointers={"context": None, "e1": _POINTER}).page["at_a_glance"]
    with pytest.raises(ValueError, match="no citeable evidence"):
        _project([unit], pointers={"context": None, "e1": None})
    with pytest.raises(ValueError, match="Unknown evidence ID"):
        _project([unit])


def test_public_sources_preserve_two_revisions_and_do_not_invent_urls() -> None:
    pointer2 = _POINTER.model_copy(update={"revision_id": "mw:2"})
    unit = _unit("one", "identity")
    unit["evidence_ids"] = ["e1", "e2"]
    projection = _project([unit], pointers={"e1": _POINTER, "e2": pointer2}, urls={"source-school": _URL})
    assert [source["revision_id"] for source in projection.page["sources"]] == ["mw:1", "mw:2"]
    with pytest.raises(ValueError, match="Missing observed source URL"):
        _project([unit], pointers={"e1": _POINTER, "e2": pointer2}, urls={})


def test_registered_faction_and_instance_card_names_are_auditable() -> None:
    targets = {
        "f": _target("faction"),
        "i": _target("instance", parent_zone_id="zone-school", instance_type="dungeon"),
    }
    projection = _project([_unit("f", "faction", target="f"), _unit("i", "instance_link", target="i")],
                          targets=targets, instance_targets={"instance-target"})
    assert projection.display["instance_links"][0]["target_id"] == "instance-target"
    assert projection.display["major_factions"][0]["name"] == "Registered name"
    names = [unit for unit in projection.text_units if unit.field_path.endswith(".name")]
    assert len(names) == 2
    assert {unit.target_ref_or_null for unit in names} == {"f", "i"}


def test_card_admission_requires_type_metadata_and_matching_internal_ownership() -> None:
    unit = _unit("card", "instance_link", target="i")
    target = _target("instance", instance_type="dungeon", parent_zone_id="zone-elsewhere")
    with pytest.raises(ValueError, match="matching catalog ownership"):
        _project([unit], targets={"i": target}, instance_targets={"instance-target"})
    target = _target("instance")
    with pytest.raises(ValueError, match="established instance type"):
        _project([unit], targets={"i": target})
    target = _target("character")
    with pytest.raises(ValueError, match="Incompatible target kind"):
        _project([unit], targets={"i": target})
    target = _target("instance", instance_type="dungeon", metadata_evidence_ids=[])
    with pytest.raises(ValueError, match="requires metadata evidence"):
        _project([unit], targets={"i": target})


def test_quest_card_requires_real_entry_chain_and_faction_metadata() -> None:
    unit = _unit("quest", "quest_account", title="Before the gates", target="q")
    target = _target("quest", faction="shared", start_anchor="The named invitation", chain_refs=["Quest:Invitation"])
    projection = _project([unit], targets={"q": target})
    assert projection.page["major_questlines"][0]["include_decision"] == "include"
    badge = next(text for text in projection.text_units if text.field_path.endswith(".faction"))
    assert badge.text == "shared" and not badge.visible
    target["faction"] = "alliance"
    projection = _project([unit], targets={"q": target})
    badge = next(text for text in projection.text_units if text.field_path.endswith(".faction"))
    assert badge.text == "Alliance" and badge.visible
    for missing in ("faction", "start_anchor", "chain_refs"):
        bad = deepcopy(target)
        del bad[missing]
        with pytest.raises(ValueError):
            _project([unit], targets={"q": bad})


def test_location_requires_actual_type_and_parent_and_instance_character_uses_uncertain_role() -> None:
    location = _target("location", location_type="major_location", zone_id="zone-school", significance_tag="story")
    projection = _project([_unit("place", "location", target="l")], targets={"l": location})
    assert projection.page["location_cards"][0]["location_type"] == "major_location"
    del location["location_type"]
    with pytest.raises(ValueError, match="requires location_type"):
        _project([_unit("place", "location", target="l")], targets={"l": location})
    projection = _project([_unit("person", "character", target="c")], kind="instance", targets={"c": _target("character")})
    assert projection.page["key_characters"][0]["role"] == "uncertain"


def test_partial_pages_remain_partial_and_missing_required_instance_metadata_is_not_guessed() -> None:
    projection = _project([])
    assert projection.page["field_status"] == {"at_a_glance": "no_evidence", "currently": "no_evidence"}
    with pytest.raises(ValueError, match="known instance type and parent zone"):
        project_draft(PageMetadata("instance-school", "instance", "School", _URL),
                      EditorialDraftPayload(units=[], writer_gaps=[]), {}, {}, set(), source_urls={})


def test_reviewed_evidence_replaces_suggestions_without_changing_display_or_author_draft() -> None:
    metadata = PageMetadata("zone-school", "zone", "School", _URL)
    draft = EditorialDraftPayload.model_validate({"units": [
        _unit("identity", "identity"), _unit("past", "history", title="Its early discipline"),
    ], "writer_gaps": []})
    before = draft.model_dump()
    reviewed = SourcePointer(source_id="review-source", revision_id="mw:2", locator="block:1:1:15", excerpt_hash="new")
    pointers = {"e1": _POINTER, "e2": reviewed, "context": None}
    urls = {"e1": _URL, "e2": _URL + "_History"}
    initial = project_draft(metadata, draft, pointers, {}, set(), source_urls=urls)
    checked = project_draft(metadata, draft, pointers, {}, set(), source_urls=urls,
                            reviewed_evidence_by_text_unit={text.id: ["e2"] for text in initial.text_units})
    assert initial.display == checked.display
    assert initial.text_units == checked.text_units
    assert checked.page["sources"] == [{"source_id": "review-source", "revision_id": "mw:2", "url": _URL + "_History"}]
    assert checked.page["history_sections"][0]["source_refs"] == [reviewed.model_dump()]
    assert draft.model_dump() == before
    bad = {text.id: ["e2"] for text in initial.text_units}
    bad[f"{metadata.id}:name"] = ["context"]
    with pytest.raises(ValueError, match="no citeable reviewed evidence"):
        project_draft(metadata, draft, pointers, {}, set(), source_urls=urls,
                      reviewed_evidence_by_text_unit=bad)


def test_provisional_kind_and_scoped_relationship_are_audited_without_public_metadata() -> None:
    unit = _unit("order", "faction", target="f")
    legacy = _project([unit], targets={"f": _target("faction")})
    provisional = _project([unit], targets={"f": _provisional("faction")})
    assert provisional.page == legacy.page
    assert provisional.display == legacy.display
    hidden = [text for text in provisional.text_units if not text.visible]
    assert {text.field_path for text in hidden} == {
        "major_factions.0.registry_metadata.kind", "major_factions.0.registry_metadata.local_relation",
    }
    assert all(text.draft_unit_key_or_null == "order" and text.target_ref_or_null == "f" for text in hidden)
    assert all(text.id in provisional.unit_to_projection["order"] for text in hidden)
    assert "faction" in hidden[0].text
    assert "School (zone-school)" in hidden[1].text
    assert "local refuge" in hidden[1].text
    assert all("registry_metadata" not in str(row) for row in provisional.display["major_factions"])


@pytest.mark.parametrize("kind,slot,extras,fields", [
    ("location", "location", {"zone_id": "zone-school", "location_type": "fortress", "significance_tag": "story"},
     {"location_type", "significance_tag"}),
    ("character", "character", {"role": "enemy"}, {"role"}),
    ("character", "character", {}, set()),
    ("instance", "instance_link", {"parent_zone_id": "zone-school", "instance_type": "dungeon"}, {"instance_type"}),
    ("quest", "quest_account", {"faction": "shared", "start_anchor": "The named invitation",
                                "chain_refs": ["Quest:Invitation", "Quest:The_Refuge"]},
     {"faction", "start_anchor", "chain_refs"}),
])
def test_every_used_provisional_metadata_value_is_in_the_hidden_inventory(
    kind: str, slot: str, extras: dict[str, Any], fields: set[str],
) -> None:
    page_kind = "instance" if kind == "character" else "zone"
    subject = "instance-school" if page_kind == "instance" else "zone-school"
    target = _provisional(kind, subject=subject, **extras)
    unit = _unit("card", slot, target="t", title="Before the gates" if slot == "quest_account" else None)
    projection = _project([unit], kind=page_kind, targets={"t": target})
    hidden = {text.field_path.rsplit(".", 1)[-1]: text for text in projection.text_units
              if ".registry_metadata." in text.field_path}
    assert hidden.keys() == fields | {"kind", "local_relation"}
    for field in fields:
        assert str(extras[field]) in hidden[field].text or (
            isinstance(extras[field], list) and all(value in hidden[field].text for value in extras[field])
        )
        assert not hidden[field].visible


@pytest.mark.parametrize("defect", [
    "false_marker", "missing_proof", "unknown_proof_field", "wrong_subject", "missing_type_proof",
    "missing_typed_proof", "duplicate_typed_proof", "incompatible_typed_proof", "missing_metadata_union",
    "unknown_metadata_value", "wrong_slot",
])
def test_provisional_registry_defects_fail_instead_of_escaping_review(defect: str) -> None:
    target = _provisional("location", zone_id="zone-school", location_type="fortress", significance_tag="story")
    if defect == "false_marker":
        target["provisional"] = False
    elif defect == "missing_proof":
        del target["registry_proof"]
    elif defect == "unknown_proof_field":
        target["registry_proof"]["invented"] = "An unchecked assumption"
    elif defect == "wrong_subject":
        target["registry_proof"]["subject_page_id"] = "zone-other"
    elif defect == "missing_type_proof":
        target["registry_proof"]["type_evidence_ids"] = []
    elif defect == "missing_typed_proof":
        target["registry_proof"]["metadata_fields"].pop()
    elif defect == "duplicate_typed_proof":
        target["registry_proof"]["metadata_fields"] *= 2
    elif defect == "incompatible_typed_proof":
        target["registry_proof"]["metadata_fields"].append({"field": "faction", "evidence_ids": ["e1"]})
    elif defect == "missing_metadata_union":
        target["registry_proof"]["local_relation_evidence_ids"] = ["other"]
    elif defect == "unknown_metadata_value":
        target["faction"] = "shared"
    else:
        target["eligible_slots"] = ["faction"]
    with pytest.raises(ValueError, match="registry"):
        _project([_unit("place", "location", target="t")], targets={"t": target})


def test_provisional_local_relation_requires_a_citeable_proof_not_just_fluent_summary() -> None:
    target = _provisional("faction")
    target["registry_proof"]["local_relation_evidence_ids"] = ["context"]
    target["metadata_evidence_ids"].append("context")
    with pytest.raises(ValueError, match="registry field has no citeable evidence"):
        _project([_unit("order", "faction", target="t")], targets={"t": target},
                 pointers={"e1": _POINTER, "context": None})


def test_final_hidden_metadata_overlay_replaces_source_evidence_in_the_owning_card() -> None:
    metadata = PageMetadata("zone-school", "zone", "School", _URL)
    draft = EditorialDraftPayload(units=[_unit("order", "faction", target="t")], writer_gaps=[])
    target = _provisional("faction")
    reviewed = _POINTER.model_copy(update={"source_id": "source-review", "revision_id": "mw:2"})
    pointers = {"e1": _POINTER, "reviewed": reviewed, "context": None}
    urls = {"e1": _URL, "reviewed": _URL + "_Review"}
    initial = project_draft(metadata, draft, pointers, {"t": target}, set(), source_urls=urls)
    evidence = {text.id: ["reviewed"] for text in initial.text_units}
    final = project_draft(metadata, draft, pointers, {"t": target}, set(), source_urls=urls,
                          reviewed_evidence_by_text_unit=evidence)
    assert final.display == initial.display and final.text_units == initial.text_units
    assert final.page["sources"] == [{"source_id": "source-review", "revision_id": "mw:2", "url": _URL + "_Review"}]
    assert final.page["provenance"]["major_factions"]["faction-target"] == [reviewed.model_dump()]
    hidden_id = next(text.id for text in initial.text_units if not text.visible)
    missing = {key: value for key, value in evidence.items() if key != hidden_id}
    with pytest.raises(ValueError, match="Missing reviewed evidence"):
        project_draft(metadata, draft, pointers, {"t": target}, set(), source_urls=urls,
                      reviewed_evidence_by_text_unit=missing)
    evidence[hidden_id] = ["context"]
    with pytest.raises(ValueError, match="no citeable reviewed evidence"):
        project_draft(metadata, draft, pointers, {"t": target}, set(), source_urls=urls,
                      reviewed_evidence_by_text_unit=evidence)


def test_hidden_metadata_requires_review_but_cannot_count_as_useful_visible_coverage() -> None:
    projection = _project([_unit("order", "faction", target="t")], targets={"t": _provisional("faction")})
    scope = {"factions": [], "representation_refs": [], "qualification": None}
    brief = PageBriefPayload.model_validate({
        "depiction": {"label": "The refuge", "representation": "The established refuge",
                      "local_situation": "The order maintains a refuge", "status": "supported",
                      "evidence_ids": ["e1"], "entry_basis": {"representation_evidence_ids": ["e1"],
                      "local_state_evidence_ids": ["e1"], "reason": "The original opening."}, "alternative_or_null": None},
        "accounts": [{"key": "refuge", "purpose": "Explain the refuge", "premise": "The order protects refugees.",
                      "stakes": "Their shelter", "scope": scope, "evidence_ids": ["e1"], "constraint_keys": [],
                      "preferred_slots": ["faction"], "essential": True}],
        "constraints": [], "open_questions": [], "omissions": [],
    })
    boundary = BoundaryCheckPayload(entry_situation="The order maintains a refuge", entry_basis_evidence_ids=["e1"],
                                    constraints=[], safe_material_to_retain=[], open_questions=[], findings=[], disposition="pass")
    assertions = [{
        "key": f"a{index}", "text_unit_id": text.id, "quote": text.text, "assertion": text.text,
        "evidence_ids": ["e1"], "occurrence": "during", "timing_immaterial": False, "support": "supported",
        "applicability": "applicable", "disclosure": "safe", "reason": "Original source evidence.",
    } for index, text in enumerate(projection.text_units)]
    hidden_ids = {text.id for text in projection.text_units if not text.visible}
    visible_only = SourceReviewPayload.model_validate({
        "assertions": [item for item in assertions if item["text_unit_id"] not in hidden_ids],
        "findings": [], "coverage": [], "coherence": "coherent", "voice": "in_world", "disposition": "pass",
    })
    assessment = assess_source_review(visible_only, text_units=projection.text_units, brief=brief,
                                      boundary=boundary, evidence_ids={"e1"})
    assert any("Unaudited projected text" in blocker and "registry_metadata" in blocker for blocker in assessment.blockers)
    hidden_assertion = next(item for item in assertions if item["text_unit_id"] in hidden_ids)
    only_hidden_coverage = SourceReviewPayload.model_validate({
        "assertions": assertions, "findings": [], "coverage": [{
            "obligation_kind": "account", "obligation_key": "refuge", "status": "adequate",
            "projected_text_unit_ids": [hidden_assertion["text_unit_id"]],
            "assertion_keys": [hidden_assertion["key"]], "reason": "Only metadata survived.",
        }], "coherence": "coherent", "voice": "in_world", "disposition": "pass",
    })
    assessment = assess_source_review(only_hidden_coverage, text_units=projection.text_units, brief=brief,
                                      boundary=boundary, evidence_ids={"e1"})
    assert "Coverage lacks resolving visible assertions: refuge" in assessment.blockers
    assert "Missing essential coverage: account:refuge" in assessment.blockers
