"""Plans and exact source bindings survive whole-page prose and link compilation."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.addon.guide_v2 import project_guide, validate_guide
from pipeline.contracts.guide_v2 import InstanceGuideV2, TextSegment, ViewContext
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    AuthorDraftPayload,
    AuthorFieldEvidence,
    LinkRepairPayload,
    LoreLinkOccurrence,
    PlanProposal,
    _target_labels,
    authored_fields,
    bind_author_prose,
    cast_field_proofs,
    compile_lore_links,
    finalize_author_draft,
    finalize_bound_links,
    finalize_guide_plan,
    finalize_link_repair,
    frozen_url_fields,
    link_repair_phase,
    plan_phase,
    planned_field_evidence_paths,
    planner_packet_projection,
    prepare_unlinked_draft,
    selection_from_page,
    write_phase,
    writer_packet_projection,
)
from pipeline.research.normalization import normalize_html
from pipeline.research.runtime import digest
from pipeline.research.stage import _offered

FIXTURE = Path(__file__).parent / "fixtures/guide_v2"


def plain_page(kind="zone"):
    path = FIXTURE / (
        "zones/zone-greenwood.json" if kind == "zone" else "instances/instance-emerald-archive.json"
    )
    value = json.loads(path.read_text(encoding="utf-8"))

    def clear(node):
        if isinstance(node, dict):
            if "segments" in node:
                node["segments"] = []
            for child in node.values():
                clear(child)
        elif isinstance(node, list):
            for child in node:
                clear(child)

    clear(value)
    value["references"] = []
    return validate_guide(value)


def sources(tmp_path, *, extra_html=""):
    store = CaptureStore(tmp_path / "objects")
    raw = """<p>The <a href="/wiki/River_wardens">river wardens</a>, also called <a href="/wiki/River_wardens">woodland guardians</a>, guard the woodland.</p>
    <p><a href="/wiki/Watcher_(east)">Watcher</a> guards the eastern bridge.</p>
    <p><a href="/wiki/Watcher_(west)">Watcher</a> guards the western bridge.</p>
    <p><a href="/wiki/Arcanist_Veyra">The talking mask</a> has an undisclosed identity.</p>
    <p>The keeper <a href="/wiki/Liana">Líana</a> tends the records.</p>""".encode()
    raw += extra_html.encode()
    cap = normalize_html(
        raw,
        identity=SourceIdentity(
            wiki_id="warcraft-en",
            page_id=50,
            revision_id=60,
            canonical_title="Fixture sources",
            canonical_url="https://warcraft.wiki.gg/wiki/Fixture_sources",
        ),
        raw_object_hash=store.put_raw(raw),
    )
    store.put_capture(cap)
    view = SourceView(capture_digests=(cap.digest,))
    store.put_view(view)
    library = CaptureLibrary(
        store,
        view,
        bindings={
            cap.digest: CaptureBinding(
                project_page_id="zone-greenwood", source_role="primary", entity_type="zone"
            )
        },
    )
    doc = next(iter(library.documents))
    units = library.read(doc, max_chars=20000)["units"]
    return library, units


def plan_for(page, library, units, *, complete=True, mode="complete_guide", selection=None):
    selection = selection or selection_from_page(page, inventory_complete=complete)
    proposal = PlanProposal.model_validate(
        dict(
            main_story="The place's defining change and its causes",
            chapters=[
                dict(
                    id=chapter.id,
                    purpose="Explain this substantial development",
                    developments=["A supported causal development"],
                    introductions=[],
                    transition_to_next="Explain how this change leads onward"
                    if index == 0
                    else None,
                    account_keys=[f"account-{index}"],
                    evidence_ids=[units[0]["evidence_id"]],
                )
                for index, chapter in enumerate(page.history_sections)
            ],
            unresolved_questions=[],
        )
    )
    required = [f"account-{i}" for i in range(len(page.history_sections))]
    prepared = finalize_guide_plan(
        proposal,
        selection=selection,
        depiction_key="opening",
        library=library,
        offered_evidence_ids=set(library._records),
        required_account_keys=required,
        allowed_account_keys=required,
        mode=mode,
    )
    return selection, prepared, proposal


def draft_for(page, eid, links=()):
    return AuthorDraftPayload(
        page=page,
        field_evidence=[
            AuthorFieldEvidence(field_path=path, evidence_ids=[eid])
            for path in authored_fields(page)
        ],
        writer_gaps=[],
        lore_links=list(links),
    )


def target(units, index=0, id="river-wardens", url="River_wardens", label="river wardens"):
    return ApprovedLoreTarget(
        id=id,
        wiki_url="https://warcraft.wiki.gg/wiki/" + url,
        evidence_ids=[units[index]["evidence_id"]],
        labels=[label],
    )


@pytest.mark.parametrize("kind", ["zone", "instance"])
def test_whole_page_retains_every_selected_section_and_cast_without_claiming_editorial_approval(
    tmp_path, kind
):
    library, units = sources(tmp_path)
    page = plain_page(kind)
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    prepared = finalize_author_draft(
        draft,
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[],
    )
    assert prepared.structurally_complete and prepared.status == "awaiting_source_review"
    assert prepared.page == page
    assert prepared.page_sha256 == digest(page.model_dump(mode="json"))
    assert prepared.plan_sha256 == plan.plan_sha256
    if isinstance(page, InstanceGuideV2):
        assert len(prepared.page.characters) == 15
    else:
        assert prepared.page.landmarks and prepared.page.story_invitations
    assert all(
        pointer.locator.startswith("capture:")
        for refs in prepared.field_sources.values()
        for pointer in refs
    )


def test_plan_freezes_real_pointers_and_all_selected_entries_before_writing(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    selection, plan, proposal = plan_for(page, library, units)
    assert plan.plan.selected_landmark_ids == [card.id for card in selection.landmarks]
    assert plan.plan.selected_story_variant_ids == [
        card.entry_variant_id for card in selection.story_invitations
    ]
    pointer = plan.plan.chapters[0].source_refs[0]
    assert library.resolve(pointer)["text"] == units[0]["text"]
    with pytest.raises(ValueError, match="delivered"):
        finalize_guide_plan(
            proposal,
            selection=selection,
            depiction_key="opening",
            library=library,
            offered_evidence_ids=set(),
            required_account_keys=[],
            allowed_account_keys=["account-0", "account-1"],
        )


def test_single_arc_history_has_source_backed_exception_not_forced_split(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    page.history_sections = page.history_sections[:1]
    selection, _, proposal = plan_for(page, library, units)
    proposal.single_chapter_justification = "This source supports one substantial development; splitting it would repeat the same account"
    proposal.single_chapter_evidence_ids = [units[0]["evidence_id"]]
    prepared = finalize_guide_plan(
        proposal,
        selection=selection,
        depiction_key="opening",
        library=library,
        offered_evidence_ids=set(library._records),
        required_account_keys=["account-0"],
        allowed_account_keys=["account-0"],
    )
    assert not prepared.gaps and prepared.single_chapter_sources
    assert prepared.single_chapter_justification


def test_missing_essential_account_remains_gap_instead_of_disappearing(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    selection, _, proposal = plan_for(page, library, units)
    proposal.chapters[1].account_keys = []
    prepared = finalize_guide_plan(
        proposal,
        selection=selection,
        depiction_key="opening",
        library=library,
        offered_evidence_ids=set(library._records),
        required_account_keys=["account-0", "account-1"],
        allowed_account_keys=["account-0", "account-1"],
    )
    assert any("account-1" in gap for gap in prepared.gaps)


@pytest.mark.parametrize("mutation", ["remove-landmark", "map", "faction", "chapter"])
def test_writer_cannot_change_frozen_mechanics_or_drop_selected_content(tmp_path, mutation):
    library, units = sources(tmp_path)
    page = plain_page()
    selection, plan, _ = plan_for(page, library, units)
    if mutation == "remove-landmark":
        page.landmarks.pop()
    elif mutation == "map":
        page.story_invitations[0].map_target.x = 0.9
    elif mutation == "faction":
        page.story_invitations[0].faction = "horde"
    else:
        page.history_sections.reverse()
    with pytest.raises(ValueError, match="frozen|chapter"):
        finalize_author_draft(
            draft_for(page, units[0]["evidence_id"]),
            prepared_plan=plan,
            selection=selection,
            library=library,
            offered_evidence_ids=set(library._records),
            lore_targets=[],
        )


def test_known_character_alias_can_be_preapproved_per_view_without_changing_structure(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page("instance")
    selection = selection_from_page(page, inventory_complete=True)
    selection.characters[0].default_identity.approved_names = ["Keeper Líana"]
    selection.characters[0].revealed_identity.approved_names = ["Keeper Líana"]
    selection, plan, _ = plan_for(page, library, units, selection=selection)
    page.characters[0].default.name = "Keeper Líana"
    page.characters[0].revealed.name = "Keeper Líana"
    result = finalize_author_draft(
        draft_for(page, units[0]["evidence_id"]),
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[],
    )
    assert result.structurally_complete


def test_first_history_mention_and_standalone_card_links_preserve_exact_unicode(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    page.landmarks[0].summary.text = "The river wardens shelter travelers, including Líana."
    second = page.history_sections[1].body
    second.text = "The river wardens saved the remaining records."
    links = [
        LoreLinkOccurrence(
            field_path="/history_sections/1/body/text",
            exact_phrase="river wardens",
            target_id="river-wardens",
        ),
        LoreLinkOccurrence(
            field_path="/landmarks/0/summary/text",
            exact_phrase="river wardens",
            target_id="river-wardens",
        ),
    ]
    compiled = compile_lore_links(
        page,
        links,
        targets=[target(units)],
        library=library,
        offered_evidence_ids=set(library._records),
    )
    assert compiled.history_sections[0].body.segments
    assert not compiled.history_sections[1].body.segments
    assert compiled.landmarks[0].summary.segments
    for value in [compiled.history_sections[0].body, compiled.landmarks[0].summary]:
        assert "".join(segment.text for segment in value.segments) == value.text
    assert compiled.landmarks[0].summary.text == page.landmarks[0].summary.text


def test_history_first_mention_uses_reading_order_across_aliases_not_proposal_order(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    page.history_sections[1].body.text = "The woodland guardians preserved the records."
    approved = target(units)
    approved.labels.append("woodland guardians")
    occurrences = [
        LoreLinkOccurrence(
            field_path="/history_sections/1/body/text",
            exact_phrase="woodland guardians",
            target_id="river-wardens",
        ),
        LoreLinkOccurrence(
            field_path="/history_sections/0/body/text",
            exact_phrase="river wardens",
            target_id="river-wardens",
        ),
    ]
    result = compile_lore_links(
        page,
        occurrences,
        targets=[approved],
        library=library,
        offered_evidence_ids=set(library._records),
    )
    assert result.history_sections[0].body.segments
    assert not result.history_sections[1].body.segments


@pytest.mark.parametrize("phrase", ["Kel’Thuzad", "Kel‘Thuzad"])
@pytest.mark.parametrize("label", ["Kel'Thuzad", "kel’thuzad"])
def test_writer_smart_apostrophe_links_preserve_exact_manuscript_and_source(
    tmp_path, phrase, label
):
    library, units = sources(
        tmp_path,
        extra_html="""<p><a href="/wiki/Kel%27Thuzad">Kel'Thuzad</a> appears in this synthetic account.</p>""",
    )
    page = plain_page()
    page.history_sections[
        0
    ].body.text = f"Élan remains. {phrase} appears in this synthetic account."
    page.history_sections[1].body.text = f"Later, {phrase} appears again."
    selection, plan, _ = plan_for(page, library, units)
    approved = target(units, 5, "synthetic-figure", "Kel%27Thuzad", label)
    original_target = approved.model_dump(mode="json")
    source_pointer = library.record(units[5]["evidence_id"])["pointer"]
    draft = draft_for(
        page,
        units[5]["evidence_id"],
        links=[
            LoreLinkOccurrence(
                field_path="/history_sections/1/body/text",
                exact_phrase=phrase,
                target_id=approved.id,
            )
        ],
    )
    prepared = finalize_author_draft(
        draft,
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[approved],
    )
    body = prepared.page.history_sections[0].body
    assert body.text == page.history_sections[0].body.text
    assert [(segment.text, segment.reference_id) for segment in body.segments] == [
        ("Élan remains. ", None),
        (phrase, approved.id),
        (" appears in this synthetic account.", None),
    ]
    assert not prepared.page.history_sections[1].body.segments
    assert prepared.page.references[0].wiki_url == approved.wiki_url
    assert approved.model_dump(mode="json") == original_target
    assert "Kel'Thuzad" in library.resolve(source_pointer)["text"]
    assert prepared.field_sources["/history_sections/0/body/text"] == [source_pointer]


@pytest.mark.parametrize("phrase", ["Kel’Thuzan", "Kel′Thuzad", "KelThuzad", "Kél’Thuzad"])
def test_apostrophe_equivalence_does_not_admit_other_names_or_punctuation(tmp_path, phrase):
    library, units = sources(
        tmp_path,
        extra_html="""<p><a href="/wiki/Kel%27Thuzad">Kel'Thuzad</a> appears.</p>""",
    )
    page = plain_page()
    page.history_sections[0].body.text = f"{phrase} appears."
    approved = target(units, 5, "synthetic-figure", "Kel%27Thuzad", "Kel'Thuzad")
    occurrence = LoreLinkOccurrence(
        field_path="/history_sections/0/body/text", exact_phrase=phrase, target_id=approved.id
    )
    with pytest.raises(ValueError, match="source-observed"):
        compile_lore_links(
            page,
            [occurrence],
            targets=[approved],
            library=library,
            offered_evidence_ids=set(library._records),
        )
    with pytest.raises(ValueError, match="observed article link"):
        compile_lore_links(
            page,
            [],
            targets=[approved.model_copy(update={"labels": [phrase]})],
            library=library,
            offered_evidence_ids=set(library._records),
        )


def test_apostrophe_equivalence_never_changes_exact_final_phrase_matching(tmp_path):
    library, units = sources(
        tmp_path,
        extra_html="""<p><a href="/wiki/Kel%27Thuzad">Kel'Thuzad</a> appears.</p>""",
    )
    page = plain_page()
    page.history_sections[0].body.text = "Kel’Thuzad appears."
    occurrence = LoreLinkOccurrence(
        field_path="/history_sections/0/body/text",
        exact_phrase="Kel'Thuzad",
        target_id="synthetic-figure",
    )
    with pytest.raises(ValueError, match="exact final"):
        compile_lore_links(
            page,
            [occurrence],
            targets=[target(units, 5, "synthetic-figure", "Kel%27Thuzad", "Kel'Thuzad")],
            library=library,
            offered_evidence_ids=set(library._records),
        )


def test_apostrophe_equivalent_names_still_need_canonical_context_and_exact_passage(tmp_path):
    library, units = sources(
        tmp_path,
        extra_html="""
        <p><a href="/wiki/Keeper_(east)">Keeper'Vale</a> guards the eastern archive.</p>
        <p><a href="/wiki/Keeper_(west)">Keeper’Vale</a> guards the western archive.</p>""",
    )
    page = plain_page()
    page.history_sections[
        0
    ].body.text = "Keeper’Vale guards the eastern archive. Keeper’Vale guards the western archive."
    targets = [
        target(units, 5, "keeper-east", "Keeper_(east)", "Keeper'Vale"),
        target(units, 6, "keeper-west", "Keeper_(west)", "Keeper’Vale"),
    ]
    occurrence = LoreLinkOccurrence(
        field_path="/history_sections/0/body/text",
        exact_phrase="Keeper’Vale",
        target_id="keeper-east",
    )
    for context_ids in ([], [units[6]["evidence_id"]]):
        occurrence.context_evidence_ids = context_ids
        with pytest.raises(ValueError, match="canonical context"):
            compile_lore_links(
                page,
                [occurrence],
                targets=targets,
                library=library,
                offered_evidence_ids=set(library._records),
            )
    occurrence.context_evidence_ids = [units[5]["evidence_id"]]
    with pytest.raises(ValueError, match="distinguishing"):
        compile_lore_links(
            page,
            [occurrence],
            targets=targets,
            library=library,
            offered_evidence_ids=set(library._records),
        )
    occurrence.context_text = "Keeper’Vale guards the eastern archive."
    compiled = compile_lore_links(
        page,
        [occurrence],
        targets=targets,
        library=library,
        offered_evidence_ids=set(library._records),
    )
    assert [
        (segment.text, segment.reference_id)
        for segment in compiled.history_sections[0].body.segments
    ] == [
        ("Keeper’Vale", "keeper-east"),
        (" guards the eastern archive. Keeper’Vale guards the western archive.", None),
    ]


@pytest.mark.parametrize("canonical,variant,label", [
    ("Kel%27Thuzad", "Kel%27thuzad", "Kel'Thuzad"),
    ("Plague_of_Undeath", "plague_of_undeath", "Plague of Undeath"),
])
def test_case_variant_target_failure_identifies_occurrence_and_requires_exact_original_proof(
    tmp_path, canonical, variant, label
):
    library, units = sources(tmp_path, extra_html=(
        f'<p><a href="/wiki/{canonical}">{label}</a> shaped the region.</p>'
        f'<p><a href="/wiki/{variant}">{label}</a> is another observed destination.</p>'
    ))
    page = plain_page()
    page.history_sections[0].body.text = label + " shaped the region."
    targets = [target(units, 5, "canonical-subject", canonical, label),
               target(units, 6, "case-variant-subject", variant, label)]
    occurrence = LoreLinkOccurrence(field_path="/history_sections/0/body/text", exact_phrase=label,
                                    target_id="canonical-subject")
    for proof in ([], [units[6]["evidence_id"]]):
        occurrence.context_evidence_ids = proof
        with pytest.raises(ValueError, match="canonical context") as rejected:
            compile_lore_links(page, [occurrence], targets=targets, library=library,
                               offered_evidence_ids=set(library._records))
        assert occurrence.field_path in str(rejected.value)
        assert repr(label) in str(rejected.value)
        assert "target=canonical-subject" in str(rejected.value)
    occurrence.context_evidence_ids = [units[5]["evidence_id"]]
    compiled = compile_lore_links(page, [occurrence], targets=targets, library=library,
                                 offered_evidence_ids=set(library._records))
    assert compiled.history_sections[0].body.segments[0].reference_id == "canonical-subject"
    assert next(item for item in compiled.references if item.id == "canonical-subject").wiki_url == targets[0].wiki_url


def test_same_name_targets_require_canonical_context_and_exact_final_passage(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    page.history_sections[
        0
    ].body.text = "Watcher guards the eastern bridge. Watcher guards the western bridge."
    targets = [
        target(units, 1, "watcher-east", "Watcher_(east)", "Watcher"),
        target(units, 2, "watcher-west", "Watcher_(west)", "Watcher"),
    ]
    occurrence = LoreLinkOccurrence(
        field_path="/history_sections/0/body/text", exact_phrase="Watcher", target_id="watcher-east"
    )
    with pytest.raises(ValueError, match="canonical context"):
        compile_lore_links(
            page,
            [occurrence],
            targets=targets,
            library=library,
            offered_evidence_ids=set(library._records),
        )
    occurrence.context_evidence_ids = [units[1]["evidence_id"]]
    with pytest.raises(ValueError, match="distinguishing"):
        compile_lore_links(
            page,
            [occurrence],
            targets=targets,
            library=library,
            offered_evidence_ids=set(library._records),
        )
    occurrence.context_text = "Watcher guards the eastern bridge."
    other = occurrence.model_copy(
        update={
            "target_id": "watcher-west",
            "context_evidence_ids": [units[2]["evidence_id"]],
            "context_text": "Watcher guards the western bridge.",
        }
    )
    compiled = compile_lore_links(
        page,
        [occurrence, other],
        targets=targets,
        library=library,
        offered_evidence_ids=set(library._records),
    )
    assert [
        segment.reference_id
        for segment in compiled.history_sections[0].body.segments
        if segment.reference_id
    ] == ["watcher-east", "watcher-west"]


def test_invented_target_stale_phrase_and_writer_offsets_cannot_compile(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    wrong = target(units, url="Invented_order")
    with pytest.raises(ValueError, match="observed"):
        compile_lore_links(
            page, [], targets=[wrong], library=library, offered_evidence_ids=set(library._records)
        )
    stale = LoreLinkOccurrence(
        field_path="/history_sections/0/body/text",
        exact_phrase="wardens of the river",
        target_id="river-wardens",
    )
    with pytest.raises(ValueError, match="exact final"):
        compile_lore_links(
            page,
            [stale],
            targets=[target(units)],
            library=library,
            offered_evidence_ids=set(library._records),
        )
    with pytest.raises(ValidationError):
        LoreLinkOccurrence.model_validate({**stale.model_dump(), "start": 0, "end": 5})


def test_known_portrait_links_are_identical_but_safe_persona_cannot_leak_real_identity(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page("instance")
    links = [
        LoreLinkOccurrence(
            field_path="/characters/0/default/description/text",
            exact_phrase="Líana",
            target_id="liana",
        )
    ]
    compiled = compile_lore_links(
        page,
        links,
        targets=[target(units, 4, "liana", "Liana", "Líana")],
        library=library,
        offered_evidence_ids=set(library._records),
    )
    assert compiled.characters[0].default == compiled.characters[0].revealed
    assert compiled.characters[0].default.description.segments
    persona = LoreLinkOccurrence(
        field_path="/characters/1/default/description/text",
        exact_phrase="The talking mask",
        target_id="real-identity",
    )
    page.characters[1].default.description.text = "The talking mask offers guidance."
    with pytest.raises(ValueError, match="concealed canonical"):
        compile_lore_links(
            page,
            [persona],
            targets=[target(units, 3, "real-identity", "Arcanist_Veyra", "The talking mask")],
            library=library,
            offered_evidence_ids=set(library._records),
        )


def test_diagnostic_mode_and_missing_evidence_never_claim_complete_guide(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    page.landmarks = []
    page.story_invitations = []
    selection, plan, _ = plan_for(
        page, library, units, complete=False, mode="core_prose_diagnostic"
    )
    draft = draft_for(page, units[0]["evidence_id"])
    draft.field_evidence.pop()
    result = finalize_author_draft(
        draft,
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[],
    )
    assert result.mode == "core_prose_diagnostic" and result.status == "core_prose_diagnostic"
    assert not result.structurally_complete and any(
        "NOT a complete guide" in gap for gap in result.gaps
    )
    assert any("lacks original evidence" in gap for gap in result.gaps)


def test_large_cast_and_long_history_have_no_global_word_truncation(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page("instance")
    page.history_sections[0].body.text = "A supported development. " * 1000
    selection, plan, _ = plan_for(page, library, units)
    result = finalize_author_draft(
        draft_for(page, units[0]["evidence_id"]),
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[],
    )
    assert (
        len(result.page.characters) == 15
        and result.page.history_sections[0].body.text == page.history_sections[0].body.text
    )
    assert len(project_guide(result.page, ViewContext())["characters"]) > 10
    mapped = cast_field_proofs(draft_for(page, units[0]["evidence_id"]))
    assert any(proof.field_path == "/default/description" for proof in mapped)
    assert all(not proof.field_path.endswith("/text") for proof in mapped)


@pytest.mark.parametrize("kind", ["zone", "instance"])
def test_optional_frozen_url_proof_does_not_replace_required_text_proof(tmp_path, kind):
    library, units = sources(tmp_path)
    page = plain_page(kind)
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    draft.field_evidence.extend(
        AuthorFieldEvidence(field_path=path, evidence_ids=[units[0]["evidence_id"]])
        for path in frozen_url_fields(page)
    )
    expected = planned_field_evidence_paths(selection, plan)
    assert set(expected["required_authored_fields"]) == set(authored_fields(page))
    assert set(expected["optional_frozen_url_fields"]) == set(frozen_url_fields(page))
    result = finalize_author_draft(
        draft,
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[],
    )
    assert result.structurally_complete and "/wiki_url" in result.field_sources
    draft.field_evidence = [item for item in draft.field_evidence if item.field_path != "/name"]
    result = finalize_author_draft(
        draft,
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[],
    )
    assert not result.structurally_complete
    assert "Authored field lacks original evidence: /name" in result.gaps


@pytest.mark.parametrize(
    "path", ["/wiki_url/invalid", "/landmarks/999/wiki_url", "/history_sections/0/wiki_url"]
)
def test_unknown_metadata_paths_are_actionable_and_cannot_be_optional(tmp_path, path):
    library, units = sources(tmp_path)
    page = plain_page()
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    draft.field_evidence.append(
        AuthorFieldEvidence(field_path=path, evidence_ids=[units[0]["evidence_id"]])
    )
    with pytest.raises(ValueError, match="unknown=") as error:
        finalize_author_draft(
            draft,
            prepared_plan=plan,
            selection=selection,
            library=library,
            offered_evidence_ids=set(library._records),
            lore_targets=[],
        )
    assert path in str(error.value)


def test_optional_url_proof_still_requires_original_evidence_and_frozen_destination(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    draft.field_evidence.append(
        AuthorFieldEvidence(field_path="/wiki_url", evidence_ids=["unread-original"])
    )
    with pytest.raises(ValueError, match="not delivered"):
        finalize_author_draft(
            draft,
            prepared_plan=plan,
            selection=selection,
            library=library,
            offered_evidence_ids=set(library._records),
            lore_targets=[],
        )
    draft.field_evidence[-1].evidence_ids = [units[0]["evidence_id"]]
    draft.page.wiki_url = "https://warcraft.wiki.gg/wiki/Other_place"
    with pytest.raises(ValueError, match="Writer changed"):
        finalize_author_draft(
            draft,
            prepared_plan=plan,
            selection=selection,
            library=library,
            offered_evidence_ids=set(library._records),
            lore_targets=[],
        )


def bound_example(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    page.history_sections[0].body.text = "The river wardens guard the woodland."
    selection, plan, _ = plan_for(page, library, units)
    occurrence = LoreLinkOccurrence(
        field_path="/history_sections/0/body/text",
        exact_phrase="river wardens",
        target_id="river-wardens",
        context_text="Not in the final manuscript",
    )
    draft = draft_for(page, units[0]["evidence_id"], [occurrence])
    bound = bind_author_prose(
        draft,
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=set(library._records),
        lore_targets=[target(units)],
        source_packet={"source_records": units},
    )
    return bound, library, units, selection, plan


def test_bad_link_proposal_preserves_book_and_repairs_only_metadata(tmp_path):
    bound, library, _, selection, plan = bound_example(tmp_path)
    raw = bound.draft.model_dump(mode="json")
    with pytest.raises(ValueError, match="exact final-text passage"):
        finalize_author_draft(
            bound.draft,
            prepared_plan=plan,
            selection=selection,
            library=library,
            offered_evidence_ids=bound.offered_evidence_ids,
            lore_targets=bound.lore_targets,
        )
    pending = prepare_unlinked_draft(bound, "The proposed context is not in the final text")
    assert pending.status == "links_pending" and not pending.structurally_complete
    assert not pending.page.references and pending.page == bound.draft.page
    assert pending.field_sources == bound.field_sources
    repair = LinkRepairPayload(
        bound_prose_sha256=bound.bound_prose_sha256,
        lore_links=[bound.draft.lore_links[0].model_copy(update={"context_text": None})],
    )
    final = finalize_link_repair(bound, repair, library=library)
    assert final.status == "awaiting_source_review" and final.structurally_complete
    assert authored_fields(final.page) == authored_fields(pending.page)
    assert final.bound_prose_sha256 == pending.bound_prose_sha256
    assert (
        final.page_sha256 != pending.page_sha256
    )  # Old unlinked reviews cannot certify this page.
    assert final.draft_sha256 == bound.original_draft_sha256
    assert final.link_proposals_sha256 != digest(raw["lore_links"])
    assert final.page.references[0].id == "river-wardens"
    assert bound.draft.model_dump(mode="json") == raw


@pytest.mark.parametrize("mutation", ["prose", "evidence", "targets", "source_packet", "offered"])
def test_link_repair_cannot_change_frozen_book_or_context(tmp_path, mutation):
    bound, library, _, _, _ = bound_example(tmp_path)
    if mutation == "prose":
        bound.draft.page.history_sections[0].body.text += " A new story."
    elif mutation == "evidence":
        bound.draft.field_evidence[0].evidence_ids = []
    elif mutation == "targets":
        bound.lore_targets[0].wiki_url = "https://warcraft.wiki.gg/wiki/Other_place"
    elif mutation == "source_packet":
        bound.source_packet["added_source"] = "unread material"
    else:
        bound.offered_evidence_ids.append("unread material")
    with pytest.raises(ValueError, match="Frozen manuscript"):
        finalize_bound_links(bound, [], library=library)


def test_repair_rejects_wrong_parent_unread_context_and_extra_prose(tmp_path):
    bound, library, _, _, _ = bound_example(tmp_path)
    with pytest.raises(ValidationError):
        LinkRepairPayload.model_validate(
            dict(
                bound_prose_sha256=bound.bound_prose_sha256,
                lore_links=[],
                page=bound.draft.page.model_dump(mode="json"),
            )
        )
    with pytest.raises(ValueError, match="different frozen manuscript"):
        finalize_link_repair(
            bound, LinkRepairPayload(bound_prose_sha256="a" * 64, lore_links=[]), library=library
        )
    with pytest.raises(ValueError, match="removed every original link"):
        finalize_link_repair(
            bound,
            LinkRepairPayload(bound_prose_sha256=bound.bound_prose_sha256, lore_links=[]),
            library=library,
        )
    occurrence = bound.draft.lore_links[0].model_copy(
        update={"context_text": None, "context_evidence_ids": ["unread"]}
    )
    with pytest.raises(ValueError, match="not delivered"):
        finalize_bound_links(bound, [occurrence], library=library)
    occurrence = occurrence.model_copy(
        update={"context_evidence_ids": [], "target_id": "invented-target"}
    )
    with pytest.raises(ValueError, match="unknown final text field or approved target"):
        finalize_bound_links(bound, [occurrence], library=library)


def test_link_phase_uses_same_writer_budget_and_frozen_packet_without_rewriting(tmp_path):
    bound, library, _, _, _ = bound_example(tmp_path)
    original = bound.model_dump(mode="json")
    repair = LinkRepairPayload(
        bound_prose_sha256=bound.bound_prose_sha256,
        lore_links=[bound.draft.lore_links[0].model_copy(update={"context_text": None})],
    )

    class Runner:
        def __init__(self):
            self.library = library
            self.calls = []
            self.saved = {}

        def save(self, relative, payload):
            self.saved[relative] = deepcopy(payload)

        def phase(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            kwargs["semantic_validator"](repair, set(bound.offered_evidence_ids))
            return repair

    runner = Runner()
    assert (
        link_repair_phase(runner, bound=bound, error="Invalid link context", max_turns=2) == repair
    )
    args, options = runner.calls[0]
    assert args[2] == "zone-greenwood-writer" and options["max_turns"] == 2
    assert options["source_tools"] is False and args[3] is LinkRepairPayload
    assert args[5]["source_records"] == bound.source_packet["source_records"]
    assert args[5]["frozen_page"] == bound.draft.page.model_dump(mode="json")
    assert args[5]["bound_prose_sha256"] == bound.bound_prose_sha256
    expected = {**bound.source_packet, "bound_prose_sha256": bound.bound_prose_sha256,
        "frozen_page": bound.draft.page.model_dump(mode="json"),
        "frozen_field_evidence": [item.model_dump(mode="json") for item in bound.draft.field_evidence],
        "frozen_writer_gaps": [item.model_dump(mode="json") for item in bound.draft.writer_gaps],
        "plan_sha256": bound.plan_sha256, "selection_sha256": bound.selection_sha256,
        "original_link_proposals": [item.model_dump(mode="json") for item in bound.draft.lore_links],
        "link_compilation_error": "Invalid link context"}
    assert {key: value for key, value in args[5].items()
        if key not in {"approved_lore_targets", "writer_metadata_audit"}} == expected
    assert _offered(args[5])[:2] == _offered(expected)[:2]
    table = args[5]["approved_lore_targets"]
    targets = [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]]
    assert targets == [item.model_dump(mode="json") for item in bound.lore_targets]
    audit_ref = args[5]["writer_metadata_audit"]
    assert digest(runner.saved[audit_ref["artifact_path"]]) == audit_ref["artifact_digest"]
    assert runner.saved[audit_ref["artifact_path"]]["removed_metadata"]["approved_lore_targets"] == targets
    assert bound.model_dump(mode="json") == original
    # The transport projection grants no exception to the existing frozen-book/compiler checks.
    validate = options["semantic_validator"]
    with pytest.raises(ValueError, match="destination"):
        validate(repair.model_copy(update={"lore_links": [repair.lore_links[0].model_copy(update={
            "target_uri": "https://warcraft.wiki.gg/wiki/Wrong_destination"})]}), set(bound.offered_evidence_ids))
    with pytest.raises(ValueError, match="different frozen manuscript"):
        validate(repair.model_copy(update={"bound_prose_sha256": "a" * 64}), set(bound.offered_evidence_ids))
    with pytest.raises(ValueError, match="exact final-text passage"):
        validate(repair.model_copy(update={"lore_links": bound.draft.lore_links}), set(bound.offered_evidence_ids))
    edited = bound.model_copy(deep=True)
    edited.draft.page.history_sections[0].body.text += " Altered prose."
    with pytest.raises(ValueError, match="Frozen manuscript"):
        link_repair_phase(runner, bound=edited, error="Invalid link context", max_turns=2)
    assert len(runner.calls) == 1
    # If the caller has no turns left, this still makes a useful incomplete artifact.
    pending = prepare_unlinked_draft(bound, "Existing writer allowance exhausted")
    assert not pending.structurally_complete and pending.page.history_sections
    assert "Lore links pending: Existing writer allowance exhausted" in pending.gaps


def test_plain_prose_boundary_rejects_precompiled_segments_and_changed_original(tmp_path):
    bound, library, _, selection, plan = bound_example(tmp_path)
    draft = bound.draft.model_copy(deep=True)
    draft.page.at_a_glance.segments = [TextSegment(text=draft.page.at_a_glance.text)]
    with pytest.raises(ValueError, match="host compiles"):
        bind_author_prose(
            draft,
            prepared_plan=plan,
            selection=selection,
            library=library,
            offered_evidence_ids=bound.offered_evidence_ids,
            lore_targets=bound.lore_targets,
        )
    library._records[bound.offered_evidence_ids[0]]["text"] += " Changed source."
    with pytest.raises(ValueError, match="original source records changed"):
        finalize_bound_links(bound, [], library=library)


def test_phase_helpers_use_existing_roles_budgets_and_frozen_plan(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page()
    selection, plan, _ = plan_for(page, library, units)

    class Runner:
        def __init__(self):
            self.calls = []
            self.saved = {}
            self.library = library

        def save(self, relative, payload):
            self.saved[relative] = deepcopy(payload)

        def phase(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            return "phase"

    runner = Runner()
    assert (
        plan_phase(
            runner,
            selection=selection,
            depiction_key="opening",
            packet={},
            max_turns=3,
            allow_source_tools=False,
        )
        == "phase"
    )
    assert (
        write_phase(runner, selection=selection, prepared_plan=plan, packet={}, max_turns=2)
        == "phase"
    )
    assert (
        runner.calls[0][0][2] == selection.page_id + "-research"
        and runner.calls[0][1]["max_turns"] == 3
        and runner.calls[0][1]["source_tools"] is False
    )
    assert (
        runner.calls[1][0][2] == selection.page_id + "-writer"
        and runner.calls[1][1]["source_tools"] is False
    )
    assert runner.calls[1][0][5]["planned_field_evidence_paths"] == planned_field_evidence_paths(
        selection, plan
    )
    selection.name = "Changed identity"
    with pytest.raises(ValueError, match="freeze"):
        write_phase(runner, selection=selection, prepared_plan=plan, packet={}, max_turns=2)
    assert len(runner.calls) == 2


def test_planner_projection_removes_only_redundant_metadata_and_preserves_originals_and_authority():
    packet = {
        "source_records": {"documents": [{"document_id": "original", "contexts": [
            {"passages": [{"evidence_id": "source-proof", "text": "A complete original passage."}]}]}]},
        "approved_lore_targets": [{"id": "writer-link", "labels": ["an observed name"], "evidence_ids": ["source-proof"]}],
        "source_selection": {"mandatory_evidence_ids": ["source-proof"], "selected_evidence_ids": ["source-proof"],
            "omitted_evidence_ids": ["unoffered-proof"], "mandatory_overflow": True,
            "source_max_chars": 180000, "omitted_documents": [{"document_id": "omitted-original", "reason": "Not selected"}]},
        "source_discovery_leads": {"documents": [{"document_id": "discovered-original"}],
            "wiki_candidates": [{"candidate_handle": "discovered-candidate"}]},
        "brief": {"constraints": [{"key": "protected-fact", "text": "Keep the later outcome concealed."}]},
        "independent_boundary": {"entry_situation": "The unchanged supported opening"},
        "independent_cast": {"pending_rank_coverage": [{"row_key": "unresolved-rank"}]},
        "map_resolutions": {"exact-place": {"target": {"x": 0.25, "y": 0.75}, "evidence_ids": ["source-proof"]}},
        "qualified_story_cards": [{"id": "qualified-story", "faction": "shared"}],
        "required_chapter_account_keys": ["essential-cause"], "allowed_chapter_account_keys": ["essential-cause"],
    }
    original = deepcopy(packet)
    projected, audit = planner_packet_projection(packet, audit_path="editorial/example/plan-audit.json")
    assert packet == original
    assert "approved_lore_targets" not in projected
    assert audit["removed_metadata"] == {
        "approved_lore_targets": original["approved_lore_targets"],
        "source_selection": {key: original["source_selection"][key]
            for key in ("mandatory_evidence_ids", "selected_evidence_ids")},
    }
    assert projected["planner_metadata_audit"]["artifact_digest"] == digest(audit)
    for key in packet.keys() - {"approved_lore_targets", "source_selection"}:
        assert projected[key] == original[key]
    for key in ("mandatory_overflow", "source_max_chars", "omitted_documents", "omitted_evidence_ids"):
        assert projected["source_selection"][key] == original["source_selection"][key]
    assert not {"mandatory_evidence_ids", "selected_evidence_ids"} & projected["source_selection"].keys()
    # Link targets are private writer metadata; every evidence/document/source lead remains offered.
    original_sources = {key: value for key, value in original.items() if key != "approved_lore_targets"}
    assert _offered(projected) == _offered(original_sources)
    assert {"unoffered-proof", "omitted-original", "discovered-original", "discovered-candidate"} <= _offered(projected)[2]
    projected["source_records"]["documents"][0]["contexts"][0]["passages"][0]["text"] = "Changed copy"
    assert packet == original


def test_planner_audits_metadata_while_exact_source_reread_handles_and_writer_catalog_remain(tmp_path):
    library, units = sources(tmp_path)
    selected, plan, _ = plan_for(plain_page(), library, units)
    proof = units[0]["evidence_id"]
    packet = {"source_records": deepcopy(units), "approved_lore_targets": [target(units).model_dump(mode="json")],
        "source_selection": {"mandatory_evidence_ids": [proof], "selected_evidence_ids": [proof],
            "omitted_evidence_ids": ["omitted-proof"]},
        "source_discovery_leads": {"documents": [{"document_id": "discovered-original"}]},
        "required_chapter_account_keys": ["account-0", "account-1"],
        "owner_input_handoff": {"schema_version": "guide_owner_handoff.v1", "owner_state_sha256": "a" * 64,
            "required_originals_sha256": "b" * 64, "current_role_required_ids": [],
            "retained_required_ids_by_owner": {"basis": [proof], "entries": [proof], "selection": [proof]}}}
    original = deepcopy(packet)

    class Runner:
        def __init__(self):
            self.saved, self.calls = {}, []
            self.library = library

        def save(self, relative, payload):
            self.saved[relative] = deepcopy(payload)

        def phase(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            return "bounded-phase"

    run = Runner()
    assert plan_phase(run, selection=selected, depiction_key="opening", packet=packet, max_turns=3) == "bounded-phase"
    args, options = run.calls[0]
    planner = args[5]
    audit_ref = planner["planner_metadata_audit"]
    assert digest(run.saved[audit_ref["artifact_path"]]) == audit_ref["artifact_digest"]
    assert "owner_input_handoff" not in planner
    assert run.saved[audit_ref["artifact_path"]]["removed_metadata"]["owner_input_handoff"] == original["owner_input_handoff"]
    assert options["max_turns"] == 3 and options["source_tools"] is True
    assert args[2] == selected.page_id + "-research" and args[3] is PlanProposal
    assert planner["source_records"] == original["source_records"]
    assert planner["guide_selection"] == selected.model_dump(mode="json")
    assert planner["required_chapter_account_keys"] == original["required_chapter_account_keys"]
    assert planner["source_selection"]["omitted_evidence_ids"] == original["source_selection"]["omitted_evidence_ids"]
    assert planner["source_discovery_leads"] == original["source_discovery_leads"]
    original_sources = {key: value for key, value in original.items() if key != "approved_lore_targets"}
    assert _offered(planner)[0:2] == _offered(original_sources)[0:2]
    assert _offered(original_sources)[2] <= _offered(planner)[2]
    assert packet == original
    assert write_phase(run, selection=selected, prepared_plan=plan, packet=packet, max_turns=2) == "bounded-phase"
    writer = run.calls[1][0][5]
    table = writer["approved_lore_targets"]
    decoded = [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]]
    assert decoded == original["approved_lore_targets"]
    writer_audit = run.saved[writer["writer_metadata_audit"]["artifact_path"]]
    assert "owner_input_handoff" not in writer
    assert writer_audit["removed_metadata"]["owner_input_handoff"] == original["owner_input_handoff"]
    assert writer_audit["removed_metadata"]["approved_lore_targets"] == original["approved_lore_targets"]
    assert writer_audit["removed_metadata"]["source_selection"] == original["source_selection"]
    assert writer["source_records"] == original["source_records"]
    assert "planner_metadata_audit" not in writer


def test_writer_table_keeps_every_destination_and_label_with_positive_original_witnesses(tmp_path):
    library, units = sources(tmp_path, extra_html="""
        <p><a href="/wiki/River_wardens">river wardens</a> remain in the woodland.</p>
        <p><a href="/wiki/River_wardens">keepers of the woodland</a> preserve its paths.</p>""")
    approved = target(units)
    approved.evidence_ids = [units[index]["evidence_id"] for index in (0, 5, 6)]
    approved.labels = ["river wardens", "woodland guardians", "keepers of the woodland"]
    packet = {"approved_lore_targets": [approved.model_dump(mode="json")], "source_records": deepcopy(units),
        "source_selection": {"mandatory_evidence_ids": approved.evidence_ids[:1],
            "selected_evidence_ids": list(approved.evidence_ids), "omitted_evidence_ids": ["unoffered-proof"],
            "mandatory_overflow": True, "omitted_documents": [{"document_id": "omitted-original"}]},
        "brief": {"open_questions": [{"key": "unanswered", "material": True}]},
        "independent_boundary": {"entry_situation": "Supported opening"},
        "guide_selection": {"characters": [{"id": "frozen-character"}]}}
    original = deepcopy(packet)
    projected, audit = writer_packet_projection(packet, library=library, audit_path="editorial/writer-audit.json")
    table = projected["approved_lore_targets"]
    decoded = [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]]
    assert decoded == [{**original["approved_lore_targets"][0],
        "evidence_ids": [units[0]["evidence_id"], units[6]["evidence_id"]]}]
    for row in decoded:
        restored = ApprovedLoreTarget.model_validate(row)
        assert set(restored.labels) <= _target_labels(restored, library, restored.evidence_ids)
    assert _offered(projected)[:2] == _offered(original)[:2]
    for key in packet.keys() - {"approved_lore_targets", "source_selection"}:
        assert projected[key] == original[key]
    assert projected["source_selection"]["mandatory_overflow"] is True
    assert projected["source_selection"]["omitted_documents"] == original["source_selection"]["omitted_documents"]
    assert audit["removed_metadata"] == {"approved_lore_targets": original["approved_lore_targets"],
        "source_selection": {key: original["source_selection"][key] for key in (
            "mandatory_evidence_ids", "selected_evidence_ids", "omitted_evidence_ids")}}
    assert digest(audit) == projected["writer_metadata_audit"]["artifact_digest"]
    assert packet == original
    projected["source_records"][0]["text"] = "Changed copy"
    decoded[0]["labels"].append("unsupported alias")
    assert packet == original
    # The full host catalog remains the authority for link compilation.
    page = plain_page()
    occurrence = LoreLinkOccurrence(field_path="/history_sections/0/body/text",
        exact_phrase="river wardens", target_id=approved.id,
        target_uri="https://warcraft.wiki.gg/wiki/Wrong_destination")
    with pytest.raises(ValueError, match="destination"):
        compile_lore_links(page, [occurrence], targets=[approved], library=library,
            offered_evidence_ids=set(library._records))
    invalid = deepcopy(original)
    invalid["approved_lore_targets"][0]["labels"].append("unsupported alias")
    with pytest.raises(ValueError, match="positive original witness"):
        writer_packet_projection(invalid, library=library, audit_path="editorial/writer-audit.json")
    with pytest.raises(ValueError, match="observed article link"):
        compile_lore_links(page, [], targets=[ApprovedLoreTarget.model_validate(invalid["approved_lore_targets"][0])],
            library=library, offered_evidence_ids=set(library._records))
