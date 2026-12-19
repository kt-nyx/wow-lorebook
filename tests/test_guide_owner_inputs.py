"""A stored handle and a stored declaration never manufacture source authority."""
import base64
import json
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_rank_settlement import settlement_fixture

from pipeline.research.guide_owner_inputs import (
    GuideOwnerInputState,
    OwnerRankDependencies,
    _save_owner_state,
    _verified_owner_inputs,
    handoff_sources,
    owner_state,
    persist_current_owner_inputs,
    verify_native_producer,
    verify_story_question_augmentation,
)
from pipeline.research.runtime import canonical_bytes, digest


def verified_fixture(tmp_path):
    fixture = settlement_fixture(tmp_path)
    records = {key: fixture.library.record(key) for key in fixture.entries.offered_evidence_ids}
    for record in records.values():
        if hasattr(record.get("pointer"), "model_dump"):
            record["pointer"] = record["pointer"].model_dump(mode="json")
    verified = _verified_owner_inputs(basis=fixture.basis, entries=fixture.entries, library=fixture.library,
        records=records, by_owner={"basis": set(records), "entries": set(records)})
    return fixture, verified, records


def test_retained_originals_forward_without_claiming_current_role_delivery(tmp_path):
    _, verified, records = verified_fixture(tmp_path)
    required = {next(iter(records))}
    packet = handoff_sources(verified, {}, required, max_chars=40000)
    audit = packet["owner_input_handoff"]
    assert audit["current_role_required_ids"] == []
    assert set(audit["retained_required_ids_by_owner"]["basis"]) == required
    assert packet["source_records"]


def test_unrelated_cached_original_does_not_become_owner_authority(tmp_path):
    fixture, verified, records = verified_fixture(tmp_path)
    excluded = next(iter(records))
    narrowed = _verified_owner_inputs(basis=fixture.basis, entries=fixture.entries, library=fixture.library,
        records={key: row for key, row in records.items() if key != excluded},
        by_owner={"basis": set(records) - {excluded}})
    assert fixture.library.record(excluded)
    with pytest.raises(ValueError, match="lacks qualified original authority"):
        handoff_sources(narrowed, {}, {excluded}, max_chars=40000)
    # Actual new delivery admits that exact original, without rewriting the
    # retained owner's allowance or pretending metadata alone delivered it.
    packet = handoff_sources(narrowed, {excluded: records[excluded]}, {excluded}, max_chars=40000)
    assert packet["owner_input_handoff"]["current_role_required_ids"] == [excluded]
    assert excluded not in narrowed.authorized_original_ids
    verified.validate()


def test_current_delivery_must_include_exact_original_bytes(tmp_path):
    _, verified, records = verified_fixture(tmp_path)
    key = next(iter(records))
    changed = deepcopy(records[key])
    changed["text"] += " Unsupported new fact."
    with pytest.raises(ValueError, match="differs from its source reader"):
        handoff_sources(verified, {key: changed}, {key}, max_chars=40000)


def test_changed_retained_reader_bytes_stop_forwarding(tmp_path):
    fixture, verified, records = verified_fixture(tmp_path)
    key = next(iter(records))
    fixture.library._records[key]["text"] += " changed"
    with pytest.raises(ValueError, match="differs from its source reader"):
        handoff_sources(verified, {}, {key}, max_chars=40000)


@pytest.mark.parametrize("component", ["decision", "original", "capability"])
def test_postqualification_changes_cannot_reuse_capability(tmp_path, component):
    _, verified, records = verified_fixture(tmp_path)
    if component == "decision":
        verified.basis.research.brief.depiction.label += " changed"
    elif component == "original":
        verified.source_records[next(iter(records))]["text"] += " changed"
    else:
        verified = replace(verified, _capability=object())
    with pytest.raises(ValueError, match="changed after qualification"):
        handoff_sources(verified, {}, {next(iter(records))}, max_chars=40000)


def test_state_snapshot_copies_mutable_decisions_and_sorts_host_sets(tmp_path):
    fixture, verified, _ = verified_fixture(tmp_path)
    expected = owner_state(verified.entries)
    fixture.entries.source_packet["unrelated_metadata"] = "later change"
    assert owner_state(verified.entries) == expected
    assert expected["offered_evidence_ids"] == sorted(expected["offered_evidence_ids"])
    verified.validate()


def test_mandatory_originals_over_limit_are_not_trimmed(tmp_path):
    _, verified, records = verified_fixture(tmp_path)
    packet = handoff_sources(verified, {}, set(records), max_chars=1, max_records=1)
    assert packet["source_selection"]["mandatory_overflow"]
    assert set(packet["source_selection"]["mandatory_evidence_ids"]) == set(records)


def test_provenance_root_map_changes_invalidate_capability(tmp_path):
    fixture, _, records = verified_fixture(tmp_path)
    verified = _verified_owner_inputs(basis=fixture.basis, entries=fixture.entries, library=fixture.library,
        records=records, by_owner={"basis": set(records)}, artifact_roots={"original": tmp_path})
    verified.artifact_roots["original"] = tmp_path / "different"
    with pytest.raises(ValueError, match="changed after qualification"):
        verified.validate()


@pytest.mark.parametrize("literal", [False, True])
def test_native_fact_permission_uses_own_request_not_another_role_or_metadata(tmp_path, monkeypatch, literal):
    fixture, _, records = verified_fixture(tmp_path)
    key = next(iter(records))
    payload = {"evidence_ids": [key]}
    raw = {"synthetic_unit_terminal": True}
    receipt = {"stdout_base64": base64.b64encode(b"unit-fixture").decode(),
        "final_base64": base64.b64encode(canonical_bytes(raw)).decode()}
    history = [{"role": "user", "content": json.dumps({"source_records": [records[key]]} if literal else
        {"candidate_inventory": {"evidence_ids": [key]}})}]
    # Native authenticity is a separate, already-tested boundary. This focused
    # test varies only what its authenticated request actually contained.
    monkeypatch.setattr("pipeline.evaluation.importers._request_delivery", lambda *args: ("verified_request_prefix", history))
    monkeypatch.setattr("pipeline.ai.codex_research_client.parse_exec_jsonl", lambda *args: (raw, {}, []))
    monkeypatch.setattr("pipeline.ai.codex_research_client.validate_action", lambda *args: {"arguments": payload})
    root = SimpleNamespace(read=lambda path: ({"host_request": {}} if path.endswith("codex-request.json") else receipt, None))
    phase = SimpleNamespace(artifact={"header": {"model_operation_id": "fixture-native"},
        "history": history, "payload": payload})
    assert fixture.library.record(key)  # Availability elsewhere does not grant permission.
    if literal:
        verify_native_producer(root, phase)
    else:
        with pytest.raises(ValueError, match="absent from its own actual request"):
            verify_native_producer(root, phase)


def test_producer_state_has_no_manifest_cycle_and_preserves_imported_parent_alias(tmp_path, monkeypatch):
    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_owner_inputs import verify_bundle_bindings
    from pipeline.research.stage import _Run

    fixture, _, records = verified_fixture(tmp_path / "source")
    old_parent = tmp_path / "old-parent"
    old_parent.mkdir()
    verified = _verified_owner_inputs(basis=fixture.basis, entries=fixture.entries, library=fixture.library,
        records=records, by_owner={"basis": set(records), "entries": set(records)}, artifact_roots={"parent": old_parent})
    directory = tmp_path / "new-owner"
    directory.mkdir()
    frozen = {"run_id": "unit-owner-state", "campaign_id": "unit-no-execution"}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {}}

    run = _Run.__new__(_Run)
    run.directory, run.manifest, run._library, run.run_id = directory, manifest, fixture.library, frozen["run_id"]
    run.sources = None
    run.save(f"editorial/{fixture.basis.metadata.id}/guide-entries.json", owner_state(fixture.entries))
    run.save("source-view.json", {"source_view_ref": fixture.library.source_view_ref})
    path = persist_current_owner_inputs(run, verified, depiction_key="opening")
    state = json.loads((directory / path).read_bytes())
    assert "parent_manifest" not in state
    assert state["frozen_digest"] == digest(frozen)
    assert any("/owner-inputs/" in item for item in manifest["artifacts"])

    def immutable_reference(name, value):
        target = old_parent / name
        target.write_bytes(canonical_bytes(value))
        return GuideArtifactBinding(root_id="parent", path=name, raw_sha256=sha256(target.read_bytes()).hexdigest(),
            canonical_payload_sha256=digest(value))

    # These deliberately labeled unit files prove preservation of declared
    # dependency bytes. Domain admission is separately tested with real saved I.
    dependencies = {field: immutable_reference(field + ".json", {"unit_dependency": field})
        for field in OwnerRankDependencies.model_fields}
    later = GuideOwnerInputState.model_validate_json(canonical_bytes({**state,
        "selection_proposal": fixture.parent_proposal.model_dump(mode="json"),
        "selection": fixture.parent_selection.model_dump(mode="json"),
        "rank_dependencies": {key: value.model_dump(mode="json") for key, value in dependencies.items()}}))
    later.producers.selection_proposal = immutable_reference("selection-proposal.json", fixture.original_proposal_payload)
    later.producers.selection = immutable_reference("selection.json", fixture.parent_selection.model_dump(mode="json"))
    # The explicit producer root is now consumed even when it is absent from
    # the redundant phase inventory. This namespace-only fixture stops before
    # native/domain admission, but its declared producer files still need their
    # ordinary immutable manifest.
    (old_parent / "run-manifest.json").write_bytes(canonical_bytes({
        "schema_version": "research_run.v1", "frozen": {}, "frozen_digest": digest({}),
        "artifacts": {item.name: sha256(item.read_bytes()).hexdigest() for item in old_parent.iterdir() if item.is_file()}}))
    second_path = _save_owner_state(run, later)
    assert second_path != path
    assert json.loads((directory / path).read_bytes()) == state
    assert manifest["guide_owner_input_states"][fixture.basis.metadata.id] == second_path
    with pytest.raises(Exception, match="Saved artifact changed"):
        run.save(path, {"must_not_overwrite": True})

    class ReachedBoundClosure(Exception):
        pass

    def check(bundle, roots):
        verify_bundle_bindings(bundle, roots)
        assert bundle.parent_manifest.root_id == "owner-unit-owner-state"
        assert roots["parent"].resolve() == old_parent.resolve()
        assert roots["owner-unit-owner-state"].resolve() == directory.resolve()
        assert bundle.selection == fixture.parent_selection
        assert bundle.rank_dependencies.model_dump(mode="json") == later.rank_dependencies.model_dump(mode="json")
        raise ReachedBoundClosure

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_bundle_bindings", check)
    # Stop before domain admission: this fixture deliberately does not contain
    # real native producers. It proves frozen/hash/namespace closure only.
    with pytest.raises(ReachedBoundClosure):
        load_parent_inputs(directory, fixture.basis.metadata.id, seed_root=tmp_path / "new-seed")


@pytest.mark.parametrize("problem", [None, "metadata_only_proof", "rewritten_question"])
def test_host_question_baseline_requires_exact_authenticated_inputs(tmp_path, monkeypatch, problem):
    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_correction_inputs import _Phase
    from pipeline.research.guide_owner_inputs import (
        OwnerStoryQuestionAugmentation,
        _normal_owner_question_bindings,
    )
    from pipeline.research.guide_stories import StoryDecisionPayload

    fixture, _, records = verified_fixture(tmp_path / "sources")
    first = next(iter(records))
    row = records[first]
    second_row = fixture.library.read(row["document_id"], selection="block:" + str(row["block_index"]),
        start=row["start"] + 1, max_chars=row["end"] - row["start"] - 1)["units"][0]
    second = second_row["evidence_id"]
    records[second] = second_row
    original_question = fixture.parent_proposal.questions[0].model_copy(update={"evidence_ids": [first]})
    added = original_question.model_copy(update={"key": "additional-input-question", "question": "Does another prerequisite apply?",
        "evidence_ids": [second]})
    original = StoryDecisionPayload(groups=[], omissions=[], pair_decisions=[], source_gaps=[original_question])
    retained = original_question.model_copy(update={"question": "Unapproved rewritten question"}) if problem == "rewritten_question" else original_question
    packet = {"prior_source_questions": [retained.model_dump(mode="json"), added.model_dump(mode="json")],
        "source_records": [] if problem == "metadata_only_proof" else [records[second]],
        "candidate_inventory": {"evidence_ids": [first, second]}}
    frozen = {"unit": "authenticated input boundary supplied separately"}
    history = [{"role": "user", "content": json.dumps(packet)}]
    failure = {"phase_packet": packet, "frozen_digest": digest(frozen),
        "input_digest": digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None}),
        "last_terminal": {"operation_id": "unit-failed-owner"}, "history": history}
    root = tmp_path / "archive"
    root.mkdir()
    artifacts = {}

    def save(name, value):
        (root / name).write_bytes(canonical_bytes(value))
        artifacts[name] = sha256((root / name).read_bytes()).hexdigest()
        return GuideArtifactBinding(root_id="unit-archive", path=name, raw_sha256=artifacts[name],
            canonical_payload_sha256=digest(value))

    producer_ref = save("story.json", {"payload": original.model_dump(mode="json")})
    question_ref = save("questions.json", failure)
    raw_entries = replace(fixture.entries, story_decisions=original, source_questions=(original_question,))
    entries_ref = save("guide-entries.json", owner_state(raw_entries))
    (root / "run-manifest.json").write_bytes(canonical_bytes({"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": artifacts}))
    original_history = [{"role": "user", "content": json.dumps({"source_records": [records[first]]})}]
    # This unit isolates host derivation and proof permissions. Actual native
    # authentication is exercised by the real H archive qualification.
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", lambda selected, path, **kwargs:
        _Phase(selected, path, {"payload": original.model_dump(mode="json")}, {}, frozenset({first}), tuple(original_history)))
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer", lambda *args: None)
    monkeypatch.setattr("pipeline.evaluation.importers._request_delivery", lambda *args: ("verified_request_prefix", history))
    proof = OwnerStoryQuestionAugmentation(story_producer=producer_ref, question_packet=question_ref)
    if problem:
        with pytest.raises(ValueError):
            verify_story_question_augmentation(proof, artifact_roots={"unit-archive": root},
                native_origins={}, library=fixture.library)
    else:
        result = verify_story_question_augmentation(proof, artifact_roots={"unit-archive": root},
            native_origins={}, library=fixture.library)
        assert result.source_gaps == [original_question, added]
        assert result.model_dump(mode="json", exclude={"source_gaps"}) == original.model_dump(mode="json", exclude={"source_gaps"})
        assert original.source_gaps == [original_question]
        # The existing explicit verifier genuinely derived a different normal
        # owner. The new raw-normal scope must defer to that qualified recipe,
        # rather than require the augmented entries to equal the raw producer.
        derived_entries = replace(raw_entries, story_decisions=result, source_questions=tuple(result.source_gaps))
        assert owner_state(derived_entries) != owner_state(raw_entries)
        bundle = SimpleNamespace(story_question_augmentation=proof, entries=derived_entries,
            producers=SimpleNamespace(entries=entries_ref))
        loaded = SimpleNamespace(artifact_roots={"unit-archive": root}, entries=derived_entries)
        assert _normal_owner_question_bindings(bundle, loaded) is None


@pytest.mark.parametrize("problem", [None, "wrong_parent", "unqualified_type"])
def test_current_selection_reproduction_uses_authenticated_child_metadata(tmp_path, monkeypatch, problem):
    from test_guide_entries import basis_for, entries_for
    from test_guide_inventory import candidate, source

    from pipeline.research.guide_correction_inputs import _Phase
    from pipeline.research.guide_entries import SelectionProposal, finalize_selection
    from pipeline.research.guide_owner_inputs import verified_current_owner_inputs
    from pipeline.research.projection import PageMetadata

    library, reads = source(tmp_path / "sources")
    site = candidate(reads, "capital city", name="Sunspire", kind="instance", type_description="capital city")
    basis = basis_for(library, PageMetadata("zone-valley", "zone", "Observed Valley",
        "https://warcraft.wiki.gg/wiki/Observed_Valley"), candidates=[site],
        depiction="current-frame", representation="selected-retail")
    entries = entries_for(basis)
    eid = site.identity_evidence_ids[0]
    proposal = SelectionProposal.model_validate({"landmarks": [{"candidate_id": basis.inventory.candidates[0].id,
        "place_type": "city", "type_label": "City", "type_evidence_ids": [eid],
        "significance_evidence_ids": [eid], "significance_reason": "The documented fortified site."}],
        "characters": [], "coverage": [{"section": section, "complete": True, "evidence_ids": [eid],
            "reason": "Original coverage."} for section in ("landmarks", "story_invitations")], "questions": []})
    child = PageMetadata("instance-sunspire", "instance", "Sunspire", "https://warcraft.wiki.gg/wiki/Sunspire",
        parent_zone_id="zone-other" if problem == "wrong_parent" else basis.metadata.id,
        instance_type=None if problem == "unqualified_type" else "dungeon")
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=library, child_guides=[child])
    records = {key: {field: value for field, value in library.record(key).items() if field != "pointer"}
        for key in basis.offered_evidence_ids}
    retained = _verified_owner_inputs(basis=basis, entries=entries, library=library, records=records,
        by_owner={"basis": set(records), "entries": set(records)})
    directory = tmp_path / "run"
    directory.mkdir()
    path = "selection.json"
    raw = {"payload": proposal.model_dump(mode="json")}
    (directory / path).write_bytes(canonical_bytes(raw))
    packet = {"child_guides": [asdict(child)], "source_records": list(records.values())}
    history = ({"role": "user", "content": json.dumps(packet)},)

    def completed(root, relative):
        root.read(relative, manifested=True)
        return _Phase(root, relative, raw, packet, frozenset(records), history)

    # Native authenticity has independent archive tests. Exercise the real
    # factory/finalizer against the exact supplied authenticated packet context.
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", completed)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer", lambda *args: None)
    run = SimpleNamespace(directory=directory, library=library, run_id="unit-child-context", manifest={
        "frozen": {"run_id": "unit-child-context"}, "artifacts": {path: sha256((directory / path).read_bytes()).hexdigest()}})
    verified = verified_current_owner_inputs(run, basis, entries, selection=selection,
        selection_proposal=proposal, selection_phase_path=path, retained=retained)
    assert verified.selection == selection
    if problem is None:
        assert verified.selection.inventory_complete
        assert verified.selection.landmarks[0].target_guide_id == child.id
        assert verified.selection.landmarks[0].instance_kind == "dungeon"
        assert finalize_selection(proposal, basis=basis, entries=entries, library=library) != selection
    else:
        assert not verified.selection.inventory_complete
        assert verified.selection.inventory_gaps == selection.inventory_gaps
        assert not verified.selection.landmarks
