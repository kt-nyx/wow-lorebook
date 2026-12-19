"""Only read, source-backed proposals become provisional card metadata."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.normalization import normalize_html
from pipeline.research.registry import EntityRegistry, RegistrationBatch, RegistryProposal
from pipeline.research.runtime import digest
from pipeline.research.tools import SourceSession, SourceSessionError


def sources(tmp_path: Path, *, legacy_id: str | None = None) -> SourceSession:
    rows = [
        {"source_id": "root", "revision_id": "root-rev", "entity_id": "zone-valley", "entity_type": "zone",
         "name": "Observed Valley", "url": "https://warcraft.wiki.gg/wiki/Observed_Valley",
         "section_blocks": [{"text": "Observed Valley is a region. The Restoration Order heals the valley.", "section_role": "Overview"}]},
        {"source_id": "order", "revision_id": "order-rev", "entity_id": "zone-valley", "entity_type": "zone",
         "name": "Observed Valley", "url": "https://warcraft.wiki.gg/wiki/Restoration_Order",
         "auxiliary_role": "faction_profile", "infobox": {"_title": "Restoration Order"},
         "section_blocks": [{"text": "The Restoration Order is an independent organization founded to heal Observed Valley.", "section_role": "Overview"}]},
        {"source_id": "site", "revision_id": "site-rev", "entity_id": "zone-valley", "entity_type": "zone",
         "name": "Observed Valley", "url": "https://warcraft.wiki.gg/wiki/Quiet_Town",
         "auxiliary_role": "location_profile", "infobox": {"_title": "Quiet Town"},
         "section_blocks": [{"text": "Quiet Town is a town in Observed Valley, serving as its trading center.", "section_role": "Overview"}]},
        {"source_id": "campaign", "revision_id": "campaign-rev", "entity_id": "zone-valley", "entity_type": "zone",
         "name": "Observed Valley", "url": "https://warcraft.wiki.gg/wiki/Restoration_Campaign",
         "auxiliary_role": "quest_profile", "infobox": {"_title": "Restoration Campaign"},
         "quest_record": {"faction": "shared"},
         "section_blocks": [{"text": "Restoration Campaign is a questline in Observed Valley for both Alliance and Horde. It begins with The Valley's Call, followed by A Common Cause.",
                             "section_role": "Questline", "links": [
                                 {"anchor_text": "The Valley's Call", "href": "/wiki/The_Valley%27s_Call"},
                                 {"anchor_text": "A Common Cause", "href": "/wiki/A_Common_Cause"},
                                 {"anchor_text": "source note", "href": "https://example.com/reference"}]}]},
    ]
    if legacy_id is not None:
        rows[1]["source_id"] = legacy_id
    path = tmp_path / "source.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    return SourceSession(tmp_path / "session", path)


def offered(source: SourceSession, name="Restoration Order"):
    doc = next(doc for doc, header in source.library.documents.items() if header["name"] == name)
    read = source.execute("read_source", {"document_id": doc, "selection": None, "start": 0, "max_chars": 200},
                          operation_id=f"read-{name.replace(' ', '-')}", role="zone-valley-research",
                          documents={doc}, references=set())
    return doc, read["units"][0]["evidence_id"]


def proposal(doc, eid, **kwargs):
    return RegistryProposal(document_id=doc, kind="faction", identity_evidence_ids=[eid], type_evidence_ids=[eid],
                            local_relation="Restoration Order heals Observed Valley.", local_relation_evidence_ids=[eid], **kwargs)


def admit(source, item, *, subject="zone-valley", evidence=None, documents=None, catalog=None):
    return source.registry.admit(RegistrationBatch(subject_page_id=subject, proposals=[item]), library=source.library,
                                 offered_evidence_ids=set(item.identity_evidence_ids + item.type_evidence_ids + item.local_relation_evidence_ids
                                                          + [eid for proof in item.metadata_fields for eid in proof.evidence_ids]) if evidence is None else evidence,
                                 offered_documents={item.document_id} if documents is None else documents,
                                 catalog_targets=catalog or {})


def test_faction_registration_is_provisional_and_does_not_infer_kind_from_owner(tmp_path):
    source = sources(tmp_path)
    assert source.registry.targets_for("zone-valley") == {}  # faction_profile is no admission.
    doc, eid = offered(source)
    result = admit(source, proposal(doc, eid))
    target = result["provisional_targets"][0]
    assert target["name"] == "Restoration Order" and target["kind"] == "faction"
    assert target["provisional"] is True and target["registry_proof"]["subject_page_id"] == "zone-valley"
    assert target["metadata_evidence_ids"] == [eid]
    restored = EntityRegistry()
    restored.restore_state(source.registry.export_state())
    assert restored.targets_for("zone-valley") == source.registry.targets_for("zone-valley")


def test_read_but_not_offered_evidence_and_foreign_documents_cannot_register(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    assert admit(source, proposal(doc, eid), evidence=set())["prose_fallbacks"]
    assert admit(source, proposal(doc, eid), documents=set())["prose_fallbacks"]
    assert source.registry.targets_for("zone-valley") == {}


def test_context_only_and_wrong_article_identity_are_not_identity_proof(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    context = source.library.record(eid)["context_handles"][0]
    context_id = source.library.read_context(context)["units"][0]["evidence_id"]
    assert admit(source, proposal(doc, context_id))["prose_fallbacks"]
    root_doc, root_eid = offered(source, "Observed Valley")
    assert root_doc != doc
    item = proposal(doc, eid).model_copy(update={"identity_evidence_ids": [root_eid]})
    assert "captured article" in admit(source, item)["prose_fallbacks"][0]["reason"]


def test_location_card_needs_typed_metadata_and_its_own_proofs(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source, "Quiet Town")
    item = proposal(doc, eid).model_copy(update={"kind": "location", "local_relation": "Quiet Town lies in Observed Valley."})
    assert "Use sourced prose" in admit(source, item)["prose_fallbacks"][0]["reason"]
    values = item.model_dump(mode="json")
    values.update(location_type="town", significance_tag="Trading center",
                  metadata_fields=[{"field": "location_type", "evidence_ids": [eid]},
                                   {"field": "significance_tag", "evidence_ids": [eid]}])
    valid = RegistryProposal.model_validate(values)
    target = admit(source, valid)["provisional_targets"][0]
    assert target["zone_id"] == "zone-valley" and target["location_type"] == "town"


def test_conflicting_kind_or_local_role_does_not_overwrite(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    item = proposal(doc, eid)
    first = admit(source, item)["provisional_targets"][0]
    changed = item.model_copy(update={"kind": "character"})
    assert admit(source, changed)["conflicts"]
    changed = item.model_copy(update={"local_relation": "Restoration Order rules the valley."})
    assert admit(source, changed)["conflicts"]
    assert source.registry.targets_for("zone-valley")[first["id"]] == first
    second = admit(source, item, subject="zone-other")["provisional_targets"][0]
    assert second["id"] == first["id"] and second["registry_proof"]["subject_page_id"] == "zone-other"


def test_catalog_identity_is_preserved_without_proposal_overwrite(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    catalog = {"catalog-order": {"id": "catalog-order", "kind": "faction", "name": "Fixed catalog name",
                                 "wiki_url": source.library.documents[doc]["url"]}}
    result = admit(source, proposal(doc, eid), catalog=catalog)
    assert result["existing_catalog_targets"] == [catalog["catalog-order"]]
    assert source.registry.targets_for("zone-valley") == {}


def test_incompatible_metadata_is_rejected_instead_of_silently_dropped(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    item = proposal(doc, eid, instance_type="dungeon")
    assert "incompatible" in admit(source, item)["prose_fallbacks"][0]["reason"]


def test_quest_card_requires_source_entry_faction_and_observed_chain_links(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source, "Restoration Campaign")
    values = proposal(doc, eid).model_dump(mode="json")
    values.update(kind="quest", local_relation="This questline concerns restoration in Observed Valley.",
                  faction="shared", start_anchor="The Valley's Call",
                  chain_refs=["https://warcraft.wiki.gg/wiki/The_Valley%27s_Call", "https://warcraft.wiki.gg/wiki/A_Common_Cause"],
                  metadata_fields=[{"field": field, "evidence_ids": [eid]} for field in ("faction", "start_anchor", "chain_refs")])
    valid = RegistryProposal.model_validate(values)
    target = admit(source, valid)["provisional_targets"][0]
    assert target["faction"] == "shared" and len(target["chain_refs"]) == 2
    bad_values = deepcopy(values)
    bad_values["chain_refs"] = ["https://warcraft.wiki.gg/wiki/Invented_Quest"]
    result = admit(source, RegistryProposal.model_validate(bad_values))
    assert "observed article links" in result["prose_fallbacks"][0]["reason"]
    bad_values = deepcopy(values)
    bad_values["metadata_fields"] = bad_values["metadata_fields"][1:]
    assert "faction" in admit(source, RegistryProposal.model_validate(bad_values))["prose_fallbacks"][0]["reason"]


def test_verified_identity_id_is_stable_across_article_revisions(tmp_path):
    store = CaptureStore(tmp_path / "objects")
    identity = SourceIdentity(wiki_id="warcraft-en", page_id=51, revision_id=11,
                              canonical_title="Restoration Order", canonical_url="https://warcraft.wiki.gg/wiki/Restoration_Order")
    raw = "<p>The Restoration Order is an order working in Observed Valley.</p>"
    raw_id = store.put_raw(raw.encode())
    ids = []
    for revision in (11, 12):
        cap = normalize_html(raw, identity=identity.model_copy(update={"revision_id": revision}), raw_object_hash=raw_id)
        store.put_capture(cap)
        reader = CaptureLibrary(store, SourceView(capture_digests=(cap.digest,)))
        doc = next(iter(reader.documents))
        eid = reader.read(doc)["units"][0]["evidence_id"]
        result = EntityRegistry().admit(RegistrationBatch(subject_page_id="zone-valley", proposals=[proposal(doc, eid)]),
                                        library=reader, offered_evidence_ids={eid}, offered_documents={doc}, catalog_targets={})
        ids.append(result["provisional_targets"][0]["id"])
    assert ids[0] == ids[1]


def test_legacy_mw_looking_label_does_not_become_verified_page_identity(tmp_path):
    source = sources(tmp_path, legacy_id="mw:warcraft-en:51")
    doc, eid = offered(source)
    target = admit(source, proposal(doc, eid))["provisional_targets"][0]
    assert target["identity_key"] == "warcraft.wiki.gg/wiki/Restoration Order"


def test_unread_chain_links_in_same_capture_do_not_prove_chain_membership(tmp_path):
    source = sources(tmp_path)
    doc = next(doc for doc, h in source.library.documents.items() if h["name"] == "Restoration Campaign")
    eid = source.library.read(doc, max_chars=55)["units"][0]["evidence_id"]
    values = proposal(doc, eid).model_dump(mode="json")
    values.update(kind="quest", faction="shared", start_anchor="The Valley's Call",
                  chain_refs=["https://warcraft.wiki.gg/wiki/The_Valley%27s_Call"],
                  metadata_fields=[{"field": field, "evidence_ids": [eid]} for field in ("faction", "start_anchor", "chain_refs")])
    assert "observed article links" in admit(source, RegistryProposal.model_validate(values))["prose_fallbacks"][0]["reason"]


def test_derived_legacy_shared_field_needs_positive_original_faction_evidence(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source, "Restoration Campaign")
    derived = source.library.read(doc, selection="field:quest_record:faction")["units"][0]
    assert derived["text"] == "shared" and derived["pointer_status"] == "resolved"
    assert derived["source_provenance"] == "legacy_derived_parser_observation"
    pointer = source.library.pointer_for(derived["evidence_id"])
    assert pointer and source.store.resolve(pointer, source.view) == "shared"
    values = proposal(doc, eid).model_dump(mode="json")
    values.update(kind="quest", faction="shared", start_anchor="The Valley's Call",
                  chain_refs=["https://warcraft.wiki.gg/wiki/The_Valley%27s_Call"],
                  metadata_fields=[{"field": "faction", "evidence_ids": [derived["evidence_id"]]},
                                   {"field": "start_anchor", "evidence_ids": [eid]},
                                   {"field": "chain_refs", "evidence_ids": [eid]}])
    rejected = admit(source, RegistryProposal.model_validate(values))
    assert "legacy derived quest_record alone" in rejected["prose_fallbacks"][0]["reason"]
    values["metadata_fields"][0]["evidence_ids"].append(eid)
    accepted = admit(source, RegistryProposal.model_validate(values))
    assert accepted["provisional_targets"][0]["faction"] == "shared"


def test_registry_action_is_research_only_and_bound_to_offered_phase_subject(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    args = RegistrationBatch(subject_page_id="zone-valley", proposals=[proposal(doc, eid)]).model_dump(mode="json")
    assert "register_targets" not in {t["name"] for t in source.tool_schemas()}
    for op, role, enabled, subject, refs in [
        ("disabled", "zone-valley-research", False, "zone-valley", {eid, "zone-valley"}),
        ("editor", "zone-valley-review", True, "zone-valley", {eid, "zone-valley"}),
        ("foreign", "zone-valley-research", True, "zone-other", {eid, "zone-valley"}),
        ("unoffered", "zone-valley-research", True, "zone-valley", {eid}),
    ]:
        result = source.execute("register_targets", args, operation_id=op, role=role, documents={doc}, references=refs,
                                allow_registry=enabled, subject_id=subject, offered_evidence_ids={eid})
        assert result["status"] == "invalid_request"
    assert source.registry.targets_for("zone-valley") == {}


def test_registry_effects_replay_exactly_from_empty_base_and_check_role_refs(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    args = RegistrationBatch(subject_page_id="zone-valley", proposals=[proposal(doc, eid)]).model_dump(mode="json")
    kwargs = {"operation_id": "register", "role": "zone-valley-research", "documents": {doc},
              "references": {eid, "zone-valley"}, "allow_registry": True, "subject_id": "zone-valley",
              "offered_evidence_ids": {eid}}
    result = source.execute("register_targets", args, **kwargs)
    target = result["provisional_targets"][0]
    replay = sources(tmp_path)
    assert replay.registry.targets_for("zone-valley") == {}
    offered(replay)
    assert replay.execute("register_targets", args, **kwargs) == result
    assert replay.registry.targets_for("zone-valley")[target["id"]] == target
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        replay.execute("register_targets", args, **{**kwargs, "allow_registry": False})
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        replay.execute("register_targets", args, **{**kwargs, "references": {"zone-valley"}})
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        replay.execute("register_targets", args, **{**kwargs, "documents": set()})
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        replay.execute("register_targets", args, **{**kwargs, "offered_evidence_ids": set()})


def test_registry_replay_refuses_result_that_skips_a_prior_registration(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    args = RegistrationBatch(subject_page_id="zone-valley", proposals=[proposal(doc, eid)]).model_dump(mode="json")
    source.execute("register_targets", args, operation_id="register", role="zone-valley-research", documents={doc},
                    references={eid, "zone-valley"}, allow_registry=True, subject_id="zone-valley", offered_evidence_ids={eid})
    source.execute("search_sources", {"query": "town", "limit": 1}, operation_id="after", role="zone-valley-research",
                    documents=set(), references=set())
    replay = sources(tmp_path)
    with pytest.raises(SourceSessionError, match="Registry effects"):
        replay.execute("search_sources", {"query": "town", "limit": 1}, operation_id="after", role="zone-valley-research",
                        documents=set(), references=set())


def test_registry_state_rejects_a_model_assigned_target_id(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    admit(source, proposal(doc, eid))
    state = deepcopy(source.registry.export_state())
    state["entries"][0]["id"] = "invented-id"
    with pytest.raises(ValueError, match="noncanonical"):
        EntityRegistry().restore_state(state)


def test_rereadable_source_lead_does_not_count_as_actual_registry_evidence(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    args = RegistrationBatch(subject_page_id="zone-valley", proposals=[proposal(doc, eid)]).model_dump(mode="json")
    kwargs = {"role": "zone-valley-research", "documents": {doc}, "references": {eid, "zone-valley"},
              "allow_registry": True, "subject_id": "zone-valley"}
    rejected = source.execute("register_targets", args, operation_id="lead-only", offered_evidence_ids=set(), **kwargs)
    assert rejected["status"] == "invalid_request" and "reread" in rejected["error"]
    assert source.registry.targets_for("zone-valley") == {}
    reread = source.execute("reread_evidence", {"evidence_id": eid}, operation_id="reread-lead",
                            role="zone-valley-research", documents={doc}, references={eid})
    actual = {unit["evidence_id"] for unit in reread["units"]}
    accepted = source.execute("register_targets", args, operation_id="after-reread", offered_evidence_ids=actual, **kwargs)
    assert accepted["provisional_targets"]


def test_saved_finding_withdrawal_preserves_old_proposal_and_allows_corrected_kind(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    wrong = proposal(doc, eid).model_copy(update={"kind": "character"})
    target = admit(source, wrong)["provisional_targets"][0]
    request = {"subject_page_id": "zone-valley", "finding_key": "wrong-type",
               "targets": [{"target_id": target["id"], "expected_entry_digest": digest(target)}]}
    with pytest.raises(ValueError, match="saved-finding authority"):
        source.registry.withdraw(request, authorized_corrections={})
    source.registry.withdraw(request, authorized_corrections={"wrong-type": {target["id"]}})
    assert source.registry.targets_for("zone-valley") == {}
    history = source.registry.export_state()["retired_entries"]
    assert history[0]["target"]["kind"] == "character" and history[0]["entry_digest"] == digest(target)
    corrected = admit(source, proposal(doc, eid))["provisional_targets"][0]
    assert corrected["id"] == target["id"] and corrected["kind"] == "faction"
    restored = EntityRegistry()
    restored.restore_state(source.registry.export_state())
    assert restored.export_state() == source.registry.export_state()


def test_withdrawal_is_atomic_and_refuses_stale_cross_page_or_catalog_targets(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    target = admit(source, proposal(doc, eid))["provisional_targets"][0]
    request = {"subject_page_id": "zone-valley", "finding_key": "fix",
               "targets": [{"target_id": target["id"], "expected_entry_digest": "0" * 64}]}
    allowed = {"fix": {target["id"], "catalog-target"}}
    before = source.registry.export_state()
    with pytest.raises(ValueError, match="stale"):
        source.registry.withdraw(request, authorized_corrections=allowed)
    request["targets"][0]["expected_entry_digest"] = digest(target)
    request["targets"].append({"target_id": "catalog-target", "expected_entry_digest": "0" * 64})
    with pytest.raises(ValueError, match="catalog targets"):
        source.registry.withdraw(request, authorized_corrections=allowed)
    assert source.registry.export_state() == before
    request["targets"] = request["targets"][:1]
    request["subject_page_id"] = "zone-other"
    with pytest.raises(ValueError, match="this subject"):
        source.registry.withdraw(request, authorized_corrections=allowed)
    assert source.registry.export_state() == before


def test_withdrawal_tool_authority_and_exact_retirement_replay(tmp_path):
    source = sources(tmp_path)
    doc, eid = offered(source)
    register = RegistrationBatch(subject_page_id="zone-valley", proposals=[proposal(doc, eid).model_copy(update={"kind": "character"})]).model_dump(mode="json")
    shared = {"role": "zone-valley-research", "documents": {doc}, "references": {eid, "zone-valley"},
              "allow_registry": True, "subject_id": "zone-valley", "offered_evidence_ids": {eid}}
    target = source.execute("register_targets", register, operation_id="wrong-register", **shared)["provisional_targets"][0]
    withdrawal = {"subject_page_id": "zone-valley", "finding_key": "wrong-type",
                  "targets": [{"target_id": target["id"], "expected_entry_digest": digest(target)}]}
    authority = {"wrong-type": {target["id"]}}
    assert "withdraw_registry_targets" not in {t["name"] for t in source.tool_schemas(allow_registry=True)}
    fix = {**shared, "references": {*shared["references"], "wrong-type", target["id"]}, "authorized_registry_corrections": authority}
    refused = source.execute("withdraw_registry_targets", withdrawal, operation_id="editor-withdraw", **{**fix, "role": "zone-valley-review"})
    assert refused["status"] == "invalid_request"
    result = source.execute("withdraw_registry_targets", withdrawal, operation_id="withdraw", **fix)
    assert source.registry.targets_for("zone-valley") == {}
    good = RegistrationBatch(subject_page_id="zone-valley", proposals=[proposal(doc, eid)]).model_dump(mode="json")
    accepted = source.execute("register_targets", good, operation_id="corrected-register", **shared)
    assert accepted["provisional_targets"][0]["kind"] == "faction"
    before = source.registry.export_state()
    replay = sources(tmp_path)
    offered(replay)
    replay.execute("register_targets", register, operation_id="wrong-register", **shared)
    replay.execute("withdraw_registry_targets", withdrawal, operation_id="editor-withdraw", **{**fix, "role": "zone-valley-review"})
    assert replay.execute("withdraw_registry_targets", withdrawal, operation_id="withdraw", **fix) == result
    replay.execute("register_targets", good, operation_id="corrected-register", **shared)
    assert replay.registry.export_state() == before
    with pytest.raises(SourceSessionError, match="request/permission changed"):
        replay.execute("withdraw_registry_targets", withdrawal, operation_id="withdraw", **{**fix, "authorized_registry_corrections": {}})
