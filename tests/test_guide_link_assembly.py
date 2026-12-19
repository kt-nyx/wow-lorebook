"""The host attaches exact name proof without deciding what a passage means."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_authoring import draft_for, plain_page, plan_for, sources, target

from pipeline.research.guide_authoring import (
    LinkRepairPayload,
    LoreLinkOccurrence,
    PreparedDraft,
    _attach_lore_link_witnesses,
    authored_fields,
    bind_author_prose,
    compile_lore_links,
    finalize_bound_links,
    finalize_link_repair,
    link_repair_phase,
    writer_packet_projection,
)
from pipeline.research.runtime import digest


def assembly_fixture(tmp_path, *, phrase="river wardens", context=None):
    library, units = sources(tmp_path, extra_html="""
        <p><a href="/wiki/River_wardens">wardens</a> patrol.</p>
        <p><a href="/wiki/River_wardens">river wardens</a> keep watch.</p>
        <p><a href="/wiki/Archivist_Vale">Archivist'Vale</a> guards the records.</p>""")
    page = plain_page()
    page.history_sections[0].body.text = phrase + " guard the woodland."
    approved = target(units)
    approved.evidence_ids = [units[index]["evidence_id"] for index in (5, 6, 0)]
    approved.labels = ["river wardens", "wardens", "woodland guardians"]
    targets = [approved, target(units, 1, "watcher-east", "Watcher_(east)", "Watcher"),
               target(units, 2, "watcher-west", "Watcher_(west)", "Watcher"),
               target(units, 7, "archivist", "Archivist_Vale", "Archivist'Vale")]
    occurrence = LoreLinkOccurrence(field_path="/history_sections/0/body/text", exact_phrase=phrase,
        target_id="river-wardens", target_uri=approved.wiki_url, context_text=context,
        context_evidence_ids=[units[5]["evidence_id"]])
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"], [occurrence])
    bound = bind_author_prose(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=targets,
        source_packet={"source_records": deepcopy(units)})
    return bound, library, units


@pytest.mark.parametrize("repair", [False, True])
def test_initial_and_repair_attach_label_specific_proof_and_keep_audit(tmp_path, repair):
    bound, library, units = assembly_fixture(tmp_path)
    before = bound.model_dump(mode="json")
    proposals = deepcopy(bound.draft.lore_links)
    final = (finalize_link_repair(bound, LinkRepairPayload(bound_prose_sha256=bound.bound_prose_sha256,
             lore_links=proposals), library=library) if repair
             else finalize_bound_links(bound, proposals, library=library))
    audit = final.link_assembly
    expected = min(units[index]["evidence_id"] for index in (0, 6))
    assert audit.assembled_proposals[0].context_evidence_ids == [expected]
    assert units[5]["evidence_id"] not in audit.label_witnesses["river-wardens"]["river wardens"]
    assert audit.original_proposals == proposals
    assert audit.assembled_proposals[0].model_dump(exclude={"context_evidence_ids"}) == (
        proposals[0].model_dump(exclude={"context_evidence_ids"}))
    assert audit.original_proposals_sha256 == digest(before["draft"]["lore_links"])
    assert audit.assembled_proposals_sha256 == final.link_proposals_sha256
    assert final.link_proposals_sha256 != audit.original_proposals_sha256
    assert authored_fields(final.page) == authored_fields(bound.draft.page)
    assert bound.model_dump(mode="json") == before
    assert PreparedDraft.model_validate(final.model_dump(mode="json")) == final
    # Old private artifacts remain readable with an explicitly absent audit.
    legacy = final.model_dump(mode="json", exclude={"link_assembly"})
    assert PreparedDraft.model_validate(legacy).link_assembly is None


def test_attachment_is_deterministic_and_shared_with_writer_audit(tmp_path):
    bound, library, _ = assembly_fixture(tmp_path)
    first = _attach_lore_link_witnesses(bound, bound.draft.lore_links, library=library)
    reordered = bound.model_copy(deep=True)
    reordered.offered_evidence_ids.reverse()
    reordered.lore_targets[0].evidence_ids.reverse()
    assert _attach_lore_link_witnesses(reordered, reordered.draft.lore_links, library=library) == first
    _, audit = writer_packet_projection({**bound.source_packet,
        "approved_lore_targets": [item.model_dump(mode="json") for item in bound.lore_targets]},
        library=library, audit_path="editorial/link-audit.json")
    assert audit["label_witnesses"] == first.label_witnesses


def test_normalized_label_keeps_exact_final_unicode_phrase(tmp_path):
    bound, library, units = assembly_fixture(tmp_path, phrase="ARCHIVIST’VALE")
    proposal = bound.draft.lore_links[0].model_copy(update={"target_id": "archivist",
        "target_uri": bound.lore_targets[3].wiki_url})
    final = finalize_bound_links(bound, [proposal], library=library)
    assert final.link_assembly.assembled_proposals[0].context_evidence_ids == [units[7]["evidence_id"]]
    assert final.page.history_sections[0].body.segments[0].text == "ARCHIVIST’VALE"


@pytest.mark.parametrize("change, message", [
    ({"exact_phrase": "invented alias"}, "exact label/canonical destination witness"),
    ({"target_uri": "https://warcraft.wiki.gg/wiki/river_wardens"}, "destination differs"),
    ({"target_id": "unknown"}, "unknown final text field or approved target"),
    ({"context_evidence_ids": ["unavailable-original"]}, "not delivered"),
])
def test_invalid_identity_uri_alias_or_supplied_proof_stays_rejected(tmp_path, change, message):
    bound, library, _ = assembly_fixture(tmp_path)
    with pytest.raises(ValueError, match=message):
        finalize_bound_links(bound, [bound.draft.lore_links[0].model_copy(update=change)], library=library)


def test_available_but_unoffered_witness_cannot_be_borrowed(tmp_path):
    bound, library, units = assembly_fixture(tmp_path)
    bound.lore_targets[0].evidence_ids = [units[5]["evidence_id"]]
    bound.lore_targets[0].labels = ["wardens"]
    # A real matching source elsewhere in the library cannot repair this target's catalog.
    with pytest.raises(ValueError, match="exact label/canonical destination witness"):
        _attach_lore_link_witnesses(bound, bound.draft.lore_links, library=library)
    bound.lore_targets[0].evidence_ids = [units[0]["evidence_id"]]
    bound.lore_targets[0].labels = ["river wardens"]
    bound.offered_evidence_ids.remove(units[0]["evidence_id"])
    with pytest.raises(ValueError, match="not delivered"):
        _attach_lore_link_witnesses(bound, bound.draft.lore_links, library=library)


def test_ambiguous_repeated_name_still_requires_model_chosen_context(tmp_path):
    text = "Watcher guards the eastern bridge. Watcher guards the western bridge."
    bound, library, _ = assembly_fixture(tmp_path, phrase=text)
    occurrence = LoreLinkOccurrence(field_path="/history_sections/0/body/text", exact_phrase="Watcher",
        target_id="watcher-east")
    with pytest.raises(ValueError, match="distinguishing final context"):
        finalize_bound_links(bound, [occurrence], library=library)
    occurrence.context_text = "Watcher guards the eastern bridge."
    final = finalize_bound_links(bound, [occurrence], library=library)
    assert final.page.history_sections[0].body.segments[0].reference_id == "watcher-east"
    assert final.link_assembly.assembled_proposals[0].context_text == occurrence.context_text


def test_repair_delivery_checks_host_attached_proof_as_well_as_submitted_ids(tmp_path):
    bound, library, _ = assembly_fixture(tmp_path)
    repair = LinkRepairPayload(bound_prose_sha256=bound.bound_prose_sha256,
        lore_links=[bound.draft.lore_links[0].model_copy(update={"context_evidence_ids": []})])
    options = {}

    def phase(*args, **kwargs):
        options.update(kwargs)
        return SimpleNamespace(payload=repair)

    run = SimpleNamespace(library=library, save=lambda *args: None, phase=phase)
    link_repair_phase(run, bound=bound, error="wrong witness", max_turns=1)
    validate = options["semantic_validator"]
    with pytest.raises(ValueError, match="attached witness was not delivered"):
        validate(repair, set())
    validate(repair, set(bound.offered_evidence_ids))


def test_direct_compiler_still_refuses_wrong_label_proof(tmp_path):
    bound, library, units = assembly_fixture(tmp_path, phrase="Watcher")
    original = bound.draft.lore_links[0].model_copy(update={"target_id": "watcher-east",
        "target_uri": bound.lore_targets[1].wiki_url,
        "context_evidence_ids": [units[2]["evidence_id"]]})
    with pytest.raises(ValueError, match="canonical context evidence"):
        compile_lore_links(bound.draft.page, [original], targets=bound.lore_targets,
            library=library, offered_evidence_ids=bound.offered_evidence_ids)
    assert finalize_bound_links(bound, [original], library=library).page.references[0].id == "watcher-east"
