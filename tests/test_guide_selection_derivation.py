"""Known selection derivations bind producers rather than serialized capabilities."""
import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_entries import basis_for, entries_for
from test_guide_stories import quest_library

from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_inputs import _Phase
from pipeline.research.guide_entries import SelectionProposal, finalize_selection
from pipeline.research.guide_owner_inputs import (
    _verified_owner_inputs,
    prepare_selection_continuation,
    selection_continuation_adapter,
    selection_predecessor_questions,
)
from pipeline.research.guide_selection_proposals import SelectionPredecessor
from pipeline.research.models import Question
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, monkeypatch):
    library, _ = quest_library(tmp_path / "sources", [{"id": 101, "title": "First Appeal", "side": "Alliance"}])
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    ids = sorted(basis.offered_evidence_ids)
    assert len(ids) >= 3
    original = Question(key="map-question", question="Where does the appeal begin?", affected_keys=["zone-grove"],
        material=True, status="open", evidence_ids=[ids[0]], next_discriminating_source_or_null="Original map",
        resolution_or_null="The exact starting point remains unknown.")
    selected_question = original.model_copy(update={"evidence_ids": ids[:2]})
    successor = original.model_copy(update={"evidence_ids": [ids[0], ids[2]],
        "resolution_or_null": "New retained proof leaves the precise starting point unknown."})
    before = replace(entries_for(basis), source_questions=(original,))
    after = replace(before, source_questions=(successor,))
    proposal = SelectionProposal(landmarks=[], characters=[], questions=[selected_question], coverage=[
        dict(section=section, complete=False, evidence_ids=[ids[0]], reason="The exact map remains unresolved")
        for section in ("landmarks", "story_invitations")])
    old_selection = finalize_selection(proposal, basis=basis, entries=before, library=library)
    directory = tmp_path / "lineage"
    directory.mkdir()
    artifacts = {}

    def save(name, value, member=None):
        raw = canonical_bytes(value)
        (directory / name).write_bytes(raw)
        artifacts[name] = sha256(raw).hexdigest()
        payload = value[member] if member else value
        return GuideArtifactBinding(root_id="lineage", path=name, raw_sha256=artifacts[name],
            canonical_payload_sha256=digest(payload), json_member=member)

    from pipeline.research.guide_owner_inputs import owner_state

    old_ref = save("old-entries.json", owner_state(before))
    (directory / "current").mkdir()
    current_ref = save("current/guide-entries.json", owner_state(after))
    selection_ref = save("old-selection.json", old_selection.model_dump(mode="json"))
    records = {key: {name: value for name, value in library.record(key).items() if name != "pointer"}
               for key in basis.offered_evidence_ids}
    packet = {"subject": {"id": basis.metadata.id}, "child_guides": [], "frozen_cast": None,
        "independent_boundary": basis.boundary.model_dump(mode="json"),
        "candidate_inventory": (before.candidate_inventory or basis.inventory).model_dump(mode="json"),
        "source_records": list(records.values())}
    artifact = {"header": {"subject_id": basis.metadata.id}, "payload": proposal.model_dump(mode="json"),
        "history": [{"role": "user", "content": json.dumps(packet)}]}
    proposal_ref = save("old-native-selection.json", artifact, member="payload")
    frozen = {"run_id": "unit-selection-lineage"}
    (directory / "run-manifest.json").write_bytes(canonical_bytes({"schema_version": "research_run.v1",
        "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": artifacts}))

    # Native byte authentication has its own actual-archive qualification. This
    # isolated test exercises exact declared bindings and whole domain replay.
    def completed(root, path, *, origin=None):
        assert origin is None  # This isolated fixture declares only one native namespace.
        raw = root.read(path, manifested=True)[0]
        return _Phase(root, path, raw, packet, frozenset(records), tuple(raw["history"]))

    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", completed)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer", lambda *args: None)
    capability = _verified_owner_inputs(basis=basis, entries=after, library=library, records=records,
        by_owner={"basis": set(records), "entries": set(records)}, producer_bindings=[current_ref],
        artifact_roots={"lineage": directory})
    return SimpleNamespace(capability=capability, predecessor=SelectionPredecessor(proposal=proposal_ref,
        entries=old_ref, selection=selection_ref), directory=directory, current_ref=current_ref)


def test_bound_recipe_reproduces_whole_old_selection_and_current_owned_question(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    adapter, context = prepare_selection_continuation(f.capability, predecessor=f.predecessor, child_guides=[])
    assert adapter.editable_questions == {"map-question"}
    assert not adapter.editable_sections
    repeated = selection_continuation_adapter(context, roots=f.capability.artifact_roots,
        basis=f.capability.basis, entries=f.capability.entries, library=f.capability.library)
    assert repeated.context_sha256 == adapter.context_sha256


@pytest.mark.parametrize("problem", ["old_bytes", "root_alias", "choice_signature"])
def test_bound_recipe_cannot_substitute_old_bytes_namespace_or_choice_inputs(tmp_path, monkeypatch, problem):
    f = fixture(tmp_path, monkeypatch)
    _, context = prepare_selection_continuation(f.capability, predecessor=f.predecessor, child_guides=[])
    if problem == "old_bytes":
        (f.directory / f.predecessor.entries.path).write_bytes(b"{}")
    elif problem == "root_alias":
        context["artifact_roots"]["lineage"] = str(tmp_path / "other")
    else:
        context["choice_inputs_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        selection_continuation_adapter(context, roots=f.capability.artifact_roots,
            basis=f.capability.basis, entries=f.capability.entries, library=f.capability.library)


def rank_wrapper(f, *, defect=None):
    native = json.loads((f.directory / f.predecessor.proposal.path).read_bytes())
    value = dict(schema_version="host_rank_selection_proposal.v1", producer_phase=f.predecessor.proposal.path,
        producer_payload_sha256=digest(native["payload"]), payload=native["payload"], payload_sha256=digest(native["payload"]))
    if defect == "producer_hash":
        value["producer_payload_sha256"] = "0" * 64
    elif defect == "host_hash":
        value["payload_sha256"] = "0" * 64
    elif defect == "question":
        value["payload"]["questions"][0]["resolution_or_null"] = "An invented replacement assessment"
        value["payload_sha256"] = digest(value["payload"])
    elif defect == "producer_path":
        value["producer_phase"] = "missing-native-choice.json"
    path = "old-rank-wrapper.json"
    raw = canonical_bytes(value)
    (f.directory / path).write_bytes(raw)
    manifest = json.loads((f.directory / "run-manifest.json").read_bytes())
    manifest["artifacts"][path] = sha256(raw).hexdigest()
    (f.directory / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    ref = GuideArtifactBinding(root_id="lineage", path=path, raw_sha256=sha256(raw).hexdigest(),
        canonical_payload_sha256=digest(value["payload"]), json_member="payload")
    f.predecessor = f.predecessor.model_copy(update={"proposal": ref})
    return f


def test_rank_wrapper_keeps_actual_prior_questions_for_fresh_and_retained_selection(tmp_path, monkeypatch):
    f = rank_wrapper(fixture(tmp_path, monkeypatch))
    questions = selection_predecessor_questions(f.capability, f.predecessor)
    assert questions[0].evidence_ids != f.capability.entries.source_questions[0].evidence_ids
    assert len(questions[0].evidence_ids) == 2
    adapter, context = prepare_selection_continuation(f.capability, predecessor=f.predecessor, child_guides=[])
    repeated = selection_continuation_adapter(context, roots=f.capability.artifact_roots,
        basis=f.capability.basis, entries=f.capability.entries, library=f.capability.library)
    assert repeated.context_sha256 == adapter.context_sha256
    assert repeated._baseline["questions"][0] == questions[0].model_dump(mode="json")


@pytest.mark.parametrize("defect", ["producer_hash", "host_hash", "question", "producer_path"])
@pytest.mark.parametrize("consumer", ["questions", "continuation"])
def test_rank_wrapper_cannot_change_native_proof_or_inherited_question(tmp_path, monkeypatch, defect, consumer):
    f = rank_wrapper(fixture(tmp_path, monkeypatch), defect=defect)
    with pytest.raises((ValueError, FileNotFoundError)):
        if consumer == "questions":
            selection_predecessor_questions(f.capability, f.predecessor)
        else:
            prepare_selection_continuation(f.capability, predecessor=f.predecessor, child_guides=[])
