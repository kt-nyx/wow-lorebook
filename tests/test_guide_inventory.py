"""A final research reply may retain useful entries without more source calls."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from urllib.parse import quote

import pytest
from pydantic import ValidationError

from pipeline.contracts.models import SourcePointer
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_inventory import (
    CandidateValidationError,
    _contains,
    _identifier_observed,
    _links_in_excerpt,
    _normal,
    finalize_inventory,
)
from pipeline.research.guide_models import GuideCandidate, GuideResearchPayload
from pipeline.research.models import PageBriefPayload
from pipeline.research.normalization import normalize_html, normalize_wikitext


def source(tmp_path: Path) -> tuple[CaptureLibrary, dict[str, dict]]:
    store = CaptureStore(tmp_path / "objects")
    bodies = {
        "zone-valley": (
            1,
            "Observed Valley",
            """<h2>Current valley</h2>
        <p>Observed Valley is a wooded region.</p>
        <p><a href='/wiki/Sunspire'>Sunspire</a> is the valley's capital city.</p>
        <p>The Quiet Shrine is a memorial to the valley's founders.</p>
        <p><a href='/wiki/Watcher_(east)'>Watcher</a> guards the eastern bridge.</p>
        <p><a href='/wiki/Watcher_(west)'>Watcher</a> guards the western bridge.</p>
        <p>The valley is open to both Alliance and Horde.</p>""",
        ),
        "instance-rookery": (
            2,
            "Rookery",
            """<h2>Current inhabitants</h2>
        <p>Rookery is a fortress occupied by the stone guard.</p>
        <p><a href='/wiki/Captain_Rook'>Captain Rook</a>, a stone guard captain, watches the Rookery's gates. NPC ID: 501.</p>
        <p>Warden Two, a guard without a dedicated profile, watches the inner Rookery. NPC ID: 502.</p>
        <p>The stone guard accepts assistance from both Alliance and Horde.</p>
        <h2>Former inhabitants</h2><p>Old Warden once guarded the Rookery before its fall.</p>""",
        ),
        "zone-other": (
            3,
            "Other Valley",
            """<p>Other Valley is a region.</p>
        <p>The Foreign Shrine is a memorial to Other Valley's founders.</p>""",
        ),
    }
    captures = []
    bindings = {}
    for subject, (page_id, name, body) in bodies.items():
        raw = body.encode()
        cap = normalize_html(
            raw,
            identity=SourceIdentity(
                wiki_id="warcraft_wiki_en",
                page_id=page_id,
                revision_id=10 + page_id,
                canonical_title=name,
                canonical_url="https://warcraft.wiki.gg/wiki/" + name.replace(" ", "_"),
            ),
            raw_object_hash=store.put_raw(raw),
        )
        store.put_capture(cap)
        captures.append(cap.digest)
        bindings[cap.digest] = CaptureBinding(
            project_page_id=subject,
            source_role="primary",
            entity_type="instance" if subject.startswith("instance-") else "zone",
        )
    view = SourceView(capture_digests=tuple(captures))
    store.put_view(view)
    library = CaptureLibrary(store, view, bindings=bindings)
    reads = {}
    for doc, header in library.documents.items():
        for unit in library.read(doc, max_chars=30000)["units"]:
            reads[unit["text"]] = unit
    return library, reads


def containing(reads: dict[str, dict], text: str) -> dict:
    return next(unit for original, unit in reads.items() if text in original)


def candidate(
    reads: dict[str, dict], text: str, *, name: str, kind="landmark", key="site", **changes
) -> GuideCandidate:
    eid = containing(reads, text)["evidence_id"]
    values = dict(
        key=key,
        kind=kind,
        observed_name=name,
        identity_evidence_ids=[eid],
        type_description="Original local type",
        type_evidence_ids=[eid],
        local_relation="Original local relationship",
        local_relation_evidence_ids=[eid],
        scope=dict(
            depiction_key="current-frame",
            representation_refs=["selected-retail"],
            applicability="current",
            evidence_ids=[eid],
            qualification=None,
        ),
    )
    values.update(changes)
    return GuideCandidate.model_validate(values)


def brief() -> PageBriefPayload:
    return PageBriefPayload.model_validate(
        dict(
            depiction=dict(
                label="Selected depiction",
                representation="Selected retained source",
                local_situation="The source's opening state",
                status="unresolved",
                evidence_ids=[],
                entry_basis=dict(
                    representation_evidence_ids=[],
                    local_state_evidence_ids=[],
                    reason="Still under review",
                ),
                alternative_or_null=None,
            ),
            accounts=[],
            constraints=[],
            open_questions=[],
            omissions=[],
        )
    )


def finish(library, candidates, *, subject="zone-valley", **overrides):
    options = dict(
        library=library,
        subject_page_id=subject,
        depiction_key="current-frame",
        offered_evidence_ids=set(library._records),
        offered_documents=set(library.documents),
        applicable_representation_refs={"selected-retail"},
    )
    options.update(overrides)
    return finalize_inventory(
        GuideResearchPayload(brief=brief(), candidates=candidates, coverage=[]), **options
    )


def test_city_and_lore_site_survive_without_own_profiles(tmp_path):
    library, reads = source(tmp_path)
    city = candidate(reads, "capital city", name="Sunspire", type_description="capital city")
    shrine = candidate(reads, "Quiet Shrine", name="The Quiet Shrine", key="shrine")
    inventory = finish(library, [city, shrine])
    assert len(inventory.candidates) == 2
    assert inventory.candidates[0].observed_wiki_url == "https://warcraft.wiki.gg/wiki/Sunspire"
    assert inventory.candidates[1].observed_wiki_url is None
    assert all(item.provisional for item in inventory.candidates)
    assert all(item.proposal.audience == "unknown" for item in inventory.candidates)
    assert all(item.source_evidence for item in inventory.candidates)


def test_required_roster_character_needs_no_biography_or_further_read(tmp_path, monkeypatch):
    library, reads = source(tmp_path)
    eid = containing(reads, "Warden Two")["evidence_id"]
    item = candidate(
        reads,
        "Warden Two",
        name="Warden Two",
        kind="character",
        required=True,
        required_evidence_ids=[eid],
        identifiers=[dict(kind="npc", value=502, evidence_ids=[eid])],
        uncertainties=["Explanation needs independent source review"],
    )
    monkeypatch.setattr(
        library, "read", lambda *a, **kw: pytest.fail("Finalization must not read another source")
    )
    inventory = finish(library, [item], subject="instance-rookery")
    result = inventory.candidates[0]
    assert result.identity_key == "identifier:npc:502"
    assert result.observed_wiki_url is None and result.proposal.required
    assert result.proposal.uncertainties
    assert result.proposal.audience == "unknown"
    assert "role" not in result.proposal.model_dump()


def test_ids_are_deterministic_and_proofs_resolve(tmp_path):
    library, reads = source(tmp_path)
    item = candidate(reads, "capital city", name="Sunspire")
    one, two = finish(library, [item]), finish(library, [item])
    assert one == two
    proof = one.candidates[0].source_evidence[0]
    assert "Sunspire" in library.resolve(proof.source_ref, document_id=proof.document_id)["text"]


@pytest.mark.parametrize(
    "fault",
    [
        "unoffered",
        "undelivered-document",
        "wrong-depiction",
        "wrong-representation",
        "rejected-scope",
    ],
)
def test_unread_or_wrong_scope_metadata_is_rejected(tmp_path, fault):
    library, reads = source(tmp_path)
    item = candidate(reads, "capital city", name="Sunspire")
    options = {}
    if fault == "unoffered":
        options["offered_evidence_ids"] = set()
    elif fault == "undelivered-document":
        options["offered_documents"] = set()
    elif fault == "wrong-depiction":
        options["depiction_key"] = "another-frame"
    elif fault == "wrong-representation":
        options["applicable_representation_refs"] = set()
    else:
        options["rejected_scope_evidence_ids"] = item.identity_evidence_ids
    with pytest.raises(ValueError):
        finish(library, [item], **options)


def test_foreign_context_cannot_prove_local_membership(tmp_path):
    library, reads = source(tmp_path)
    item = candidate(reads, "Foreign Shrine", name="The Foreign Shrine")
    with pytest.raises(ValueError, match="Local relationship"):
        finish(library, [item])


def test_guessed_wiki_url_and_npc_number_are_rejected(tmp_path):
    library, reads = source(tmp_path)
    item = candidate(
        reads,
        "capital city",
        name="Sunspire",
        wiki_url="https://warcraft.wiki.gg/wiki/Invented_Capital",
    )
    with pytest.raises(ValueError, match="destination"):
        finish(library, [item])
    item = candidate(
        reads,
        "Warden Two",
        name="Warden Two",
        kind="character",
        identifiers=[dict(kind="npc", value=999, evidence_ids=item.identity_evidence_ids)],
    )
    with pytest.raises(ValueError, match="NPC/quest"):
        finish(library, [item], subject="instance-rookery")


def test_same_name_entities_require_disambiguation_and_keep_distinct_people(tmp_path):
    library, reads = source(tmp_path)
    east = candidate(reads, "eastern bridge", name="Watcher", key="east")
    west = candidate(reads, "western bridge", name="Watcher", key="west")
    result = finish(library, [east, west])
    assert len({item.id for item in result.candidates}) == 2
    # Remove observed destinations: now identical names cannot silently become
    # one identity merely because they occur on separate source coordinates.
    monkey = library.list_links
    library.list_links = lambda doc: []
    with pytest.raises(ValueError, match="Same-name"):
        finish(library, [east, west])
    library.list_links = monkey


def test_sourced_qualifiers_support_distinct_unlinked_same_names(tmp_path, monkeypatch):
    library, reads = source(tmp_path)
    east = candidate(
        reads,
        "eastern bridge",
        name="Watcher",
        key="east",
        identity_qualifier="eastern bridge",
        qualifier_evidence_ids=[containing(reads, "eastern bridge")["evidence_id"]],
    )
    west = candidate(
        reads,
        "western bridge",
        name="Watcher",
        key="west",
        identity_qualifier="western bridge",
        qualifier_evidence_ids=[containing(reads, "western bridge")["evidence_id"]],
    )
    monkeypatch.setattr(library, "list_links", lambda doc: [])
    assert len(finish(library, [east, west]).candidates) == 2


def test_duplicate_canonical_identity_rejected_without_silent_loss(tmp_path):
    library, reads = source(tmp_path)
    one = candidate(reads, "capital city", name="Sunspire", key="first")
    two = one.model_copy(update={"key": "second"})
    with pytest.raises(ValueError, match="Duplicate canonical"):
        finish(library, [one, two])


def test_every_duplicate_or_same_name_conflict_participant_is_available_for_repair(
    tmp_path, monkeypatch
):
    library, reads = source(tmp_path)
    one = candidate(reads, "capital city", name="Sunspire", key="first")
    duplicates = [
        one,
        one.model_copy(update={"key": "second"}),
        one.model_copy(update={"key": "third"}),
    ]
    with pytest.raises(CandidateValidationError) as error:
        finish(library, duplicates)
    assert error.value.candidate_keys == ("first", "second", "third")
    assert {issue["path"] for issue in error.value.issues} == {
        f"/candidates/{index}/identity_evidence_ids" for index in range(3)
    }
    east = candidate(reads, "eastern bridge", name="Watcher", key="east")
    west = candidate(reads, "western bridge", name="Watcher", key="west")
    monkeypatch.setattr(library, "list_links", lambda doc: [])
    with pytest.raises(CandidateValidationError) as error:
        finish(library, [east, west])
    assert error.value.candidate_keys == ("east", "west")
    assert {issue["path"] for issue in error.value.issues} == {
        "/candidates/0/identity_qualifier",
        "/candidates/1/identity_qualifier",
    }


def test_partial_read_does_not_grant_unread_links(tmp_path):
    library, reads = source(tmp_path)
    unit = containing(reads, "capital city")
    partial = library.read(unit["document_id"], selection=unit["block_id"], start=0, max_chars=3)[
        "units"
    ][0]
    item = candidate(
        reads, "capital city", name="Sunspire", wiki_url="https://warcraft.wiki.gg/wiki/Sunspire"
    )
    raw = item.model_dump(mode="json")
    raw["identity_evidence_ids"] = [partial["evidence_id"]]
    with pytest.raises(ValueError, match="name has not been read"):
        finish(library, [GuideCandidate.model_validate(raw)])


def test_unknown_audience_never_defaults_to_shared_or_neutral(tmp_path):
    library, reads = source(tmp_path)
    raw = candidate(reads, "capital city", name="Sunspire").model_dump(mode="json")
    raw["audience"] = "shared"
    with pytest.raises(ValidationError, match="Known audience"):
        GuideCandidate.model_validate(raw)
    eid = containing(reads, "both Alliance and Horde")["evidence_id"]
    raw["audience_evidence_ids"] = [eid]
    result = finish(library, [GuideCandidate.model_validate(raw)])
    assert result.candidates[0].proposal.audience == "shared"


def test_coverage_retains_gaps_and_resolves_candidate_ids(tmp_path):
    library, reads = source(tmp_path)
    item = candidate(reads, "capital city", name="Sunspire")
    payload = GuideResearchPayload.model_validate(
        dict(
            brief=brief().model_dump(mode="json"),
            candidates=[item.model_dump(mode="json")],
            coverage=[
                dict(
                    key="settlements",
                    section="landmarks",
                    status="source_backed",
                    candidate_keys=["site"],
                    evidence_ids=item.identity_evidence_ids,
                    reason="The retained primary names the capital",
                    required=True,
                ),
                dict(
                    key="entry-gaps",
                    section="story_invitations",
                    status="gap",
                    candidate_keys=[],
                    evidence_ids=[],
                    reason="Entry source not yet read",
                    required=True,
                ),
            ],
        )
    )
    result = finalize_inventory(
        payload,
        library=library,
        subject_page_id="zone-valley",
        depiction_key="current-frame",
        offered_evidence_ids=set(library._records),
        offered_documents=set(library.documents),
        applicable_representation_refs={"selected-retail"},
    )
    assert result.coverage[0].candidate_ids == [result.candidates[0].id]
    assert result.coverage[1].proposal.status == "gap" and not result.coverage[1].source_evidence
    bad = deepcopy(payload.model_dump(mode="json"))
    bad["coverage"][1]["status"] = "not_applicable"
    with pytest.raises(ValidationError):
        GuideResearchPayload.model_validate(bad)


@pytest.mark.parametrize(
    "subject,opposite",
    [("zone-valley", ["characters"]), ("instance-rookery", ["landmarks", "story_invitations"])],
)
def test_opposite_page_coverage_precedes_candidate_only_repair_without_dropping_it(
    tmp_path, subject, opposite
):
    library, reads = source(tmp_path)
    item = candidate(
        reads, "capital city", name="Sunspire", required=True, required_evidence_ids=["unoffered"]
    )
    payload = GuideResearchPayload.model_validate(
        dict(
            brief=brief().model_dump(mode="json"),
            candidates=[item],
            coverage=[
                dict(
                    key=f"opposite-{index}",
                    section=section,
                    status="gap",
                    candidate_keys=[],
                    evidence_ids=[],
                    reason="Opposite page section",
                    required=True,
                )
                for index, section in enumerate(opposite)
            ],
        )
    )
    original = payload.model_dump(mode="json")
    with pytest.raises(ValueError) as error:
        finalize_inventory(
            payload,
            library=library,
            subject_page_id=subject,
            depiction_key="current-frame",
            offered_evidence_ids=set(library._records),
            offered_documents=set(library.documents),
            applicable_representation_refs=["selected-retail"],
        )
    assert not isinstance(error.value, CandidateValidationError)
    for index, section in enumerate(opposite):
        assert f"/coverage/{index}/section={section!r}" in str(error.value)
    allowed = (
        ["characters", "history"]
        if subject.startswith("instance-")
        else ["history", "landmarks", "story_invitations"]
    )
    assert f"allowed sections={allowed}" in str(error.value)
    assert payload.model_dump(mode="json") == original
    payload.coverage = []
    with pytest.raises(CandidateValidationError):
        finalize_inventory(
            payload,
            library=library,
            subject_page_id=subject,
            depiction_key="current-frame",
            offered_evidence_ids=set(library._records),
            offered_documents=set(library.documents),
            applicable_representation_refs=["selected-retail"],
        )


def test_actual_school_candidate_patch_cannot_fix_its_frozen_opposite_page_coverage(tmp_path):
    root = (
        Path(__file__).resolve().parents[1]
        / "artifacts/runs/research-codex-guide-full-wpl-school-02"
    )
    failure_path = (
        root / "editorial/instance-scholomance/guide-research-candidate-repair-failed.json"
    )
    if not failure_path.exists():
        pytest.skip("Optional retained second pilot failure is unavailable in this checkout")
    from pipeline.research.runtime import digest

    failure_bytes = failure_path.read_bytes()
    failure = json.loads(failure_bytes)
    assert failure["last_error"] == "Research coverage names a removed or inapplicable section"
    response = json.loads(
        (
            root
            / "model-operations/instance-scholomance-guide-research-15/codex-normalized-turn.json"
        ).read_text(encoding="utf-8")
    )
    original_arguments = json.loads(
        next(item["arguments"] for item in response["output"] if item.get("type") == "function_call")
    )
    base = GuideResearchPayload.model_validate(original_arguments)
    patch = failure["last_terminal"]["arguments"]
    # Bind historical proof to its original schema, before today's added defaults.
    assert patch["base_sha256"] == digest(original_arguments)
    replacements = {
        item["key"]: GuideCandidate.model_validate(item) for item in patch["replacement_candidates"]
    }
    assembled = base.model_copy(
        update={"candidates": [replacements.get(item.key, item) for item in base.candidates]}
    )
    assert assembled.coverage == base.coverage
    library, _ = source(tmp_path)
    with pytest.raises(ValueError) as error:
        finalize_inventory(
            assembled,
            library=library,
            subject_page_id="instance-scholomance",
            depiction_key="persistent-retail-opening",
            offered_evidence_ids=[],
            offered_documents=[],
            applicable_representation_refs=[],
        )
    assert not isinstance(error.value, CandidateValidationError)
    assert "/coverage/3/section='landmarks'" in str(error.value)
    assert "/coverage/4/section='story_invitations'" in str(error.value)
    assert failure_path.read_bytes() == failure_bytes


def test_context_only_and_derived_records_cannot_be_original_proof(tmp_path):
    library, reads = source(tmp_path)
    item = candidate(reads, "capital city", name="Sunspire")
    eid = item.identity_evidence_ids[0]
    library._records[eid]["source_provenance"] = "legacy_derived_parser_observation"
    with pytest.raises(ValueError, match="original"):
        finish(library, [item])


def literal_source(tmp_path, raw, title="Observed Valley"):
    store = CaptureStore(tmp_path / "objects")
    cap = normalize_wikitext(
        raw,
        identity=SourceIdentity(
            wiki_id="warcraft-en",
            page_id=91,
            revision_id=92,
            canonical_title=title,
            canonical_url="https://warcraft.wiki.gg/wiki/"
            + quote(title.replace(" ", "_"), safe="/:"),
        ),
        raw_object_hash=store.put_raw(raw.encode()),
    )
    store.put_capture(cap)
    library = CaptureLibrary(
        store,
        SourceView(capture_digests=(cap.digest,)),
        bindings={
            cap.digest: CaptureBinding(
                project_page_id="zone-valley", source_role="primary", entity_type="zone"
            )
        },
    )
    doc = next(iter(library.documents))
    units = library.read(doc, max_chars=30000)["units"]
    return library, cap, doc, units


@pytest.mark.parametrize("name", ["Quiet Hall", "Étoile's End"])
def test_observed_wikitext_title_is_encoded_without_changing_raw_link_proof(tmp_path, name):
    library, _, _, units = literal_source(tmp_path, "Observed Valley contains [[" + name + "]].")
    reads = {unit["text"]: unit for unit in units}
    item = candidate(reads, name, name=name)
    original = next(
        link for link in library.list_links(units[0]["document_id"]) if link["text"] == name
    )
    assert original["href"] == name
    result = finish(library, [item])
    assert result.candidates[0].observed_wiki_url == "https://warcraft.wiki.gg/wiki/" + quote(
        name.replace(" ", "_"), safe="/:'"
    )
    normalized = _links_in_excerpt(library, library.record(units[0]["evidence_id"]))[0]
    assert normalized["href"] == name and normalized["start"] == original["start"]
    assert " " not in normalized["url"]


def test_exact_read_questbox_name_qualifies_its_own_article_not_title_substrings(tmp_path):
    raw = "{{Questbox|name=The Trial|faction=Alliance|id=901}}\nThe Trial takes place in Observed Valley."
    library, cap, doc, units = literal_source(tmp_path, raw, title="The Trial (Alliance)")
    reads = {unit["text"]: unit for unit in units}
    item = candidate(
        reads,
        "{{Questbox",
        name="The Trial",
        kind="story",
        wiki_url="https://warcraft.wiki.gg/wiki/The_Trial_%28Alliance%29",
    )
    result = finish(library, [item])
    assert result.candidates[0].observed_wiki_url == library.documents[doc]["url"]
    name_field = next(
        field for field in cap.fields if field.group == "Questbox" and field.name == "name"
    )
    issued = library.read(doc, selection="field:" + name_field.id)["units"][0]
    assert (
        finish(
            library, [item.model_copy(update={"identity_evidence_ids": [issued["evidence_id"]]})]
        )
        .candidates[0]
        .observed_wiki_url
    )
    body = library.read(
        doc,
        selection=units[0]["block_id"],
        start=units[0]["text"].index("The Trial takes"),
        max_chars=500,
    )["units"][0]
    with pytest.raises(CandidateValidationError, match="destination was not observed"):
        finish(library, [item.model_copy(update={"identity_evidence_ids": [body["evidence_id"]]})])
    with pytest.raises(CandidateValidationError, match="destination was not observed"):
        finish(
            library,
            [
                item.model_copy(
                    update={"wiki_url": "https://warcraft.wiki.gg/wiki/The_Trial_%28Horde%29"}
                )
            ],
        )


def test_questbox_alias_does_not_assign_quest_article_to_same_named_landmark(tmp_path):
    library, _, doc, units = literal_source(
        tmp_path,
        "{{Questbox|name=Sunspire|id=901}}\nSunspire is a city in Observed Valley.",
        title="Sunspire (quest)",
    )
    item = candidate(
        {unit["text"]: unit for unit in units},
        "Sunspire",
        name="Sunspire",
        kind="landmark",
        wiki_url=library.documents[doc]["url"],
    )
    with pytest.raises(CandidateValidationError, match="destination was not observed"):
        finish(library, [item])


@pytest.mark.parametrize(
    "raw,kind,value,expected",
    [
        ("{{Questbox|name=Trial|id=901, 902}}", "quest", 902, True),
        ("{{NPCbox|name=Guard|id=903}}", "npc", 903, True),
        ("{{Elinks-quest|904}}", "quest", 904, True),
        ("{{Elinks-npc|905}}", "npc", 905, True),
        ("{{Questbox|name=Trial|id=901}}", "npc", 901, False),
        ("{{NPCbox|name=Guard|id=903}}", "quest", 903, False),
        ("{{Questbox|id={{unknown|901}}}}", "quest", 901, False),
        ("{{Questbox|id=901|id=902}}", "quest", 902, False),
        ("{{Unrelated|id=901}}", "quest", 901, False),
        ("{{Elinks-quest|901}}", "quest", 90, False),
        ("An incidental number 901 appears here.", "quest", 901, False),
    ],
)
def test_positive_literal_typed_ids_are_not_generic_numbers(tmp_path, raw, kind, value, expected):
    library, _, _, units = literal_source(tmp_path, raw)
    assert (
        any(
            _identifier_observed(kind, value, library.record(unit["evidence_id"]), library)
            for unit in units
        )
        == expected
    )


def test_partial_literal_id_field_and_unrelated_name_field_cannot_supply_identity(tmp_path):
    library, cap, doc, _ = literal_source(
        tmp_path, "{{Questbox|name=The Trial of Stone|id=901, 902}}", title="The Trial (Alliance)"
    )
    id_field = next(
        field for field in cap.fields if field.group == "Questbox" and field.name == "id"
    )
    partial = library.read(doc, selection="field:" + id_field.id, max_chars=3)["units"][0]
    assert partial["text"] == "901" and not _identifier_observed(
        "quest", 901, library.record(partial["evidence_id"]), library
    )
    name_field = next(
        field for field in cap.fields if field.group == "Questbox" and field.name == "name"
    )
    part_name = library.read(doc, selection="field:" + name_field.id, max_chars=9)["units"][0]
    item = candidate(
        {part_name["text"]: part_name},
        "The Trial",
        name="The Trial",
        kind="story",
        wiki_url=library.documents[doc]["url"],
    )
    with pytest.raises(CandidateValidationError, match="destination was not observed"):
        finish(library, [item])


def test_all_invalid_candidates_have_precise_paths_and_real_qualifier_alternatives(tmp_path):
    library, reads = source(tmp_path)
    one = candidate(
        reads,
        "capital city",
        name="Sunspire",
        key="unknown-proof",
        required=True,
        required_evidence_ids=["unoffered"],
    )
    two = candidate(
        reads,
        "eastern bridge",
        name="Watcher",
        key="wrong-url",
        wiki_url="https://warcraft.wiki.gg/wiki/Invented",
    )
    three = candidate(
        reads,
        "eastern bridge",
        name="Watcher",
        key="invented-qualifier",
        identity_qualifier="eastern commander",
        qualifier_evidence_ids=two.identity_evidence_ids,
    )
    with pytest.raises(CandidateValidationError) as error:
        finish(library, [one, two, three])
    assert error.value.candidate_keys == ("unknown-proof", "wrong-url", "invented-qualifier")
    assert [row["path"] for row in error.value.issues] == [
        "/candidates/0/required_evidence_ids/0",
        "/candidates/1/wiki_url",
        "/candidates/2/identity_qualifier",
    ]
    assert "excerpt context" in error.value.issues[2]["message"]


@pytest.mark.parametrize("apostrophe", ["\u2018", "\u2019"])
def test_smart_apostrophes_match_observed_names_without_rewriting_identity_proof(
    tmp_path, apostrophe
):
    library, _, _, units = literal_source(
        tmp_path, "Observed Valley contains [[Keeper's Retreat]]."
    )
    reads = {unit["text"]: unit for unit in units}
    straight = candidate(reads, "Keeper's Retreat", name="Keeper's Retreat")
    smart_name = "Keeper" + apostrophe + "s Retreat"
    smart = straight.model_copy(update={"observed_name": smart_name})
    result = finish(library, [smart]).candidates[0]
    assert result.id == finish(library, [straight]).candidates[0].id
    assert result.proposal.observed_name == smart_name
    assert result.observed_wiki_url == "https://warcraft.wiki.gg/wiki/Keeper's_Retreat"
    assert "Keeper's Retreat" in library.record(straight.identity_evidence_ids[0])["text"]


def test_smart_apostrophes_apply_to_exact_quest_alias_and_qualifier_not_similar_names(tmp_path):
    raw = "{{Questbox|name=The Keeper's Trial|id=901}}\nThe king's guard leads the trial in Observed Valley."
    library, _, doc, units = literal_source(tmp_path, raw, title="The Keeper's Trial (Alliance)")
    item = candidate(
        {unit["text"]: unit for unit in units},
        "{{Questbox",
        name="The Keeper\u2019s Trial",
        kind="story",
        identity_qualifier="the king\u2019s guard",
        qualifier_evidence_ids=[units[0]["evidence_id"]],
        wiki_url=library.documents[doc]["url"],
    )
    assert finish(library, [item]).candidates[0].observed_wiki_url == library.documents[doc]["url"]
    for different in (
        "The Keepers Trial",
        "The Keeper\u2032s Trial",
        "The K\u00e8eper\u2019s Trial",
        "The Keeper\u2019s Trial Annex",
    ):
        assert _normal(different) != _normal(item.observed_name)
        with pytest.raises(CandidateValidationError, match="name has not been read"):
            finish(library, [item.model_copy(update={"observed_name": different})])
    with pytest.raises(CandidateValidationError, match="qualifier is not present"):
        finish(
            library, [item.model_copy(update={"identity_qualifier": "the king\u2019s loyalists"})]
        )


def test_actual_pilot02_smart_names_match_retained_straight_apostrophe_originals():
    root = (
        Path(__file__).resolve().parents[1]
        / "artifacts/runs/research-codex-guide-full-wpl-school-02"
    )
    response_path = (
        root
        / "model-operations/zone-western-plaguelands-guide-research-16/codex-normalized-turn.json"
    )
    if not response_path.exists():
        pytest.skip("Optional retained second pilot is unavailable in this checkout")
    from pipeline.research.wire import expand_source_records

    response_bytes = response_path.read_bytes()
    response = json.loads(response_bytes)
    payload = json.loads(
        next(
            item["arguments"] for item in response["output"] if item.get("type") == "function_call"
        )
    )
    request = json.loads((response_path.parent / "codex-request.json").read_text(encoding="utf-8"))[
        "host_request"
    ]
    initial = json.loads(request["input"][0]["content"])
    records = {
        row["evidence_id"]: row for row in expand_source_records(initial["orientation"]["units"])
    }
    receipts = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(
            (root / "sources/results").glob(
                "zone-western-plaguelands-guide-research-*-source-1.json"
            ),
            key=lambda path: int(path.name.split("-research-")[1].split("-source-")[0]),
        )
    ]
    for receipt in receipts:
        records.update(receipt["issued_records"])
    store = CaptureStore(root / "sources/objects")
    view = store.get_view(receipts[-1]["after_view"])
    selected = [
        item for item in payload["candidates"] if item["key"] in {"menders-stead", "uther-s-tomb"}
    ]
    assert len(selected) == 2
    for candidate_value in selected:
        name = candidate_value["observed_name"]
        assert "\u2019" in name
        for eid in candidate_value["identity_evidence_ids"]:
            row = records[eid]
            if row.get("pointer"):
                original = store.resolve(SourcePointer.model_validate(row["pointer"]), view)
            else:
                cap = store.get_capture(
                    next(
                        digest
                        for digest in view.capture_digests
                        if "doc-" + digest[:12] == row["document_id"]
                    )
                )
                block = next(block for block in cap.blocks if block.index == row["block_index"])
                original = block.text[row["start"] : row["end"]]
            assert original == row["text"]
            assert "'" in original and "\u2019" not in original
            assert _contains(original, name)
    assert response_path.read_bytes() == response_bytes


@pytest.fixture(scope="module")
def saved_wpl_proposals(tmp_path_factory):
    """Replay retained originals in a copied store; never mutate a historical run."""
    from pipeline.research.inputs import _copy_view
    from pipeline.research.stage import _offered
    from pipeline.research.wire import expand_source_records

    root = (
        Path(__file__).resolve().parents[1]
        / "artifacts/runs/research-codex-guide-full-wpl-school-01"
    )
    if not (
        root
        / "model-operations/zone-western-plaguelands-guide-research-15/codex-normalized-turn.json"
    ).exists():
        pytest.skip("Optional retained native proposal replay is unavailable in this checkout")
    receipts = [
        json.loads(
            (
                root / f"sources/results/zone-western-plaguelands-guide-research-{i}-source-1.json"
            ).read_text(encoding="utf-8")
        )
        for i in range(1, 13)
    ]
    snapshot = json.loads((root / "source-view.json").read_text(encoding="utf-8"))
    source_store = CaptureStore(root / "sources/objects")
    view = source_store.get_view(receipts[-1]["after_view"])
    store = CaptureStore(tmp_path_factory.mktemp("saved-wpl-inventory") / "objects")
    _copy_view(source_store, store, view)
    library = CaptureLibrary(store, view, bindings=snapshot["bindings"])
    request = json.loads(
        (
            root / "model-operations/zone-western-plaguelands-guide-research-13/codex-request.json"
        ).read_text(encoding="utf-8")
    )["host_request"]
    initial = json.loads(request["input"][0]["content"])
    for row in expand_source_records(initial["orientation"]["units"]):
        assert row["pointer_status"] == "resolved"
        doc = row["document_id"]
        unit = (
            library._field_units[doc][row["field_id"]]
            if row.get("field_id")
            else next(
                unit for unit in library._units[doc] if unit.get("block_id") == row.get("block_id")
            )
        )
        issued = library._issue(doc, unit, row["start"], row["end"])
        record = deepcopy(library._records[issued["evidence_id"]])
        assert record["text"] == row["text"]
        record["evidence_id"] = row["evidence_id"]
        library._records[row["evidence_id"]] = record
    for receipt in receipts:
        for eid, row in receipt["issued_records"].items():
            record = deepcopy(row)
            if record.get("pointer"):
                record["pointer"] = SourcePointer.model_validate(record["pointer"])
                assert (
                    library.resolve(record["pointer"], document_id=record["document_id"])["text"]
                    == record["text"]
                )
            library._records[eid] = record
    offered = set(_offered(initial)[0])
    for message in request["input"]:
        if message.get("type") == "function_call_output":
            offered.update(_offered(json.loads(message["output"]))[0])
    assert len(offered) == 176 and not offered - set(library._records)
    proposals = {}
    for turn in (13, 14, 15):
        response = json.loads(
            (
                root
                / f"model-operations/zone-western-plaguelands-guide-research-{turn}/codex-normalized-turn.json"
            ).read_text(encoding="utf-8")
        )
        args = next(
            item["arguments"] for item in response["output"] if item.get("type") == "function_call"
        )
        proposals[turn] = GuideResearchPayload.model_validate(json.loads(args))
    return library, offered, proposals


@pytest.mark.parametrize("turn", [13, 14, 15])
def test_real_frozen_wpl_proposals_keep_compatibility_separate_from_genuine_errors(
    saved_wpl_proposals, turn
):
    library, offered, proposals = saved_wpl_proposals
    payload = proposals[turn]
    original = payload.model_dump(mode="json")
    with pytest.raises(ValueError, match="/coverage/3/section='characters'") as global_error:
        finalize_inventory(
            payload,
            library=library,
            subject_page_id="zone-western-plaguelands",
            depiction_key="persistent-retail-opening",
            offered_evidence_ids=offered,
            offered_documents={library.record(eid)["document_id"] for eid in offered},
            applicable_representation_refs=["requested-zone-western-plaguelands"],
        )
    assert not isinstance(global_error.value, CandidateValidationError)
    # Inspect candidate failures separately; this diagnostic-only copy cannot
    # certify or silently remove coverage from the retained rejected payload.
    with pytest.raises(CandidateValidationError) as error:
        finalize_inventory(
            payload.model_copy(update={"coverage": []}),
            library=library,
            subject_page_id="zone-western-plaguelands",
            depiction_key="persistent-retail-opening",
            offered_evidence_ids=offered,
            offered_documents={library.record(eid)["document_id"] for eid in offered},
            applicable_representation_refs=["requested-zone-western-plaguelands"],
        )
    # Actual read space-containing links, Questbox aliases and all typed IDs
    # now qualify. No invented qualifier or evidence reference is excused.
    assert error.value.candidate_keys == (
        ("scholomance", "andorhal-alliance", "andorhal-horde")
        if turn == 13
        else ("andorhal-alliance", "andorhal-horde")
    )
    for issue in error.value.issues:
        if issue["candidate_key"] == "scholomance":
            assert issue["path"] == "/candidates/3/required_evidence_ids/0"
        else:
            assert issue["path"].endswith("/identity_qualifier")
            assert (
                "observed literal faction values=['Alliance']" in issue["message"]
                or "observed literal faction values=['Horde']" in issue["message"]
            )
    assert payload.model_dump(mode="json") == original


@pytest.mark.parametrize("title", ["Rook (tactics)", "Rook (Catacombs)"])
@pytest.mark.parametrize(
    "declaration",
    [
        "{{Npcbox|name=Captain Rook|id=501}}",
        "{{Infobox NPC|name=Captain Rook|id=501}}",
        "{{Redirect|Captain Rook|the object|Captain Rook (object)}}",
    ],
)
def test_character_own_lead_declaration_proves_exact_same_article(tmp_path, declaration, title):
    from pipeline.research.guide_inventory import _observed_destinations

    raw = "{{About||other|Other Rook}}\n" + declaration + "\n\nCaptain Rook guards Observed Valley."
    library, cap, doc, units = literal_source(tmp_path, raw, title=title)
    item = candidate(
        {unit["text"]: unit for unit in units},
        declaration,
        name="Captain Rook",
        kind="character",
        wiki_url=library.documents[doc]["url"],
    )
    record = library.record(item.identity_evidence_ids[0])
    before = dict(record)
    observed = _observed_destinations(item, library._records, library)
    assert library.documents[doc]["url"] in observed.values()
    assert record == before
    assert cap.identity.aliases == ()
    assert set(observed.values()) == {library.documents[doc]["url"]}
    if "Infobox NPC" not in declaration:  # Existing display-header behavior is unchanged.
        assert (
            library.documents[doc]["url"]
            not in _observed_destinations(
                item.model_copy(update={"kind": "landmark"}), library._records, library
            ).values()
        )


@pytest.mark.parametrize(
    "raw",
    [
        "Captain Rook is described here.",
        "{{Quote|{{Npcbox|name=Captain Rook}}}}",
        "<nowiki>{{Npcbox|name=Captain Rook}}</nowiki>",
        "The description quotes {{Npcbox|name=Captain Rook}}.",
        "{{Npcbox|name=Other Rook|description=Captain Rook}}",
        "{{Npcbox|name=Other Rook|description={{Npcbox|name=Captain Rook}}}}",
        "{{Npcbox|name=Captain Rook|name=Other Rook}}",
        "{{Redirect|Other Rook|Captain Rook|Other destination}}",
        "{{Redirect|Other Rook|the person|Captain Rook}}",
        "{{Redirect|Captain Rook|1=Other Rook}}",
        "== Example ==\n{{Npcbox|name=Captain Rook}}",
        "This article describes Other Rook.\n\nAn example follows.\n\n{{Npcbox|name=Captain Rook}}",
        "This article describes Other Rook.\n\n{{Redirect|Captain Rook|the person|Other}}",
    ],
)
def test_character_destination_does_not_accept_nested_or_incidental_names(tmp_path, raw):
    from pipeline.research.guide_inventory import _observed_destinations

    library, _, doc, units = literal_source(tmp_path, raw, title="Other Rook (tactics)")
    item = candidate(
        {unit["text"]: unit for unit in units},
        "Captain Rook",
        name="Captain Rook",
        kind="character",
    )
    assert (
        library.documents[doc]["url"]
        not in _observed_destinations(item, library._records, library).values()
    )


def test_character_own_declaration_requires_complete_original_block_not_metadata(tmp_path):
    from pipeline.research.guide_inventory import _observed_destinations

    library, cap, doc, units = literal_source(
        tmp_path, "{{Npcbox|name=Captain Rook}}", title="Rook (tactics)"
    )
    item = candidate(
        {unit["text"]: unit for unit in units},
        "Captain Rook",
        name="Captain Rook",
        kind="character",
    )
    original = library.record(item.identity_evidence_ids[0])
    partial = library.read(doc, selection=original["block_id"], start=2, max_chars=200)["units"][0]
    assert (
        library.documents[doc]["url"]
        not in _observed_destinations(
            item.model_copy(update={"identity_evidence_ids": [partial["evidence_id"]]}),
            library._records,
            library,
        ).values()
    )
    field = next(field for field in cap.fields if field.name == "name")
    issued = library.read(doc, selection="field:" + field.id)["units"][0]
    assert (
        library.documents[doc]["url"]
        not in _observed_destinations(
            item.model_copy(update={"identity_evidence_ids": [issued["evidence_id"]]}),
            library._records,
            library,
        ).values()
    )
    library._captures[doc] = cap.model_copy(
        update={"identity": cap.identity.model_copy(update={"aliases": ("Forged Alias",)})}
    )
    assert (
        library.documents[doc]["url"]
        not in _observed_destinations(
            item.model_copy(update={"observed_name": "Forged Alias"}), library._records, library
        ).values()
    )
