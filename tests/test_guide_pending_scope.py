"""A declined native scope can justify only the exact saved host demotion."""
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_entries import basis_for
from test_guide_entry_scope import decision_for
from test_guide_entry_scope import scope as scope

from pipeline.research.guide_entries import GuideEntries
from pipeline.research.guide_entry_scope import entry_claim_scope_inputs
from pipeline.research.guide_owner_inputs import qualify_loaded_owner_inputs
from pipeline.research.guide_pending_scope import find_pending_scope_story, pending_scope_story
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest


def fixture(scope, tmp_path, monkeypatch):
    values = scope['values']
    group, question = values['group'].model_copy(deep=True), values['question']
    entry = group.entries[0]
    entry.kind = 'principal'
    owners = {**values['owner_records'],
        'story_source_gap': {'question': question.model_dump(mode='json'), 'group': group.model_dump(mode='json')},
        'entry_completeness': {'entry': entry.model_dump(mode='json'), 'map_proposals': {}}}
    inputs = entry_claim_scope_inputs(**{**values, 'group': group, 'owner_records': owners})
    candidate = StoryDecisionPayload(groups=[group], omissions=values['omissions'], source_gaps=[question],
        pair_decisions=[], research_notes=[])
    body = {'subject': {'id': 'zone-town'}, 'depiction_key': values['depiction_key'],
        'independent_boundary': values['boundary'].model_dump(mode='json'),
        'retained_story_decisions': candidate.model_dump(mode='json'),
        'quest_observations': [quest.model_dump(mode='json') for quest in values['quests']],
        'prior_source_questions': [question.model_dump(mode='json')]}
    packet = inputs.packet()
    original_ids = {row['evidence_id'] for row in packet['originals']}
    packet['source_binding'].update(phase_packet_sha256=digest(body),
        delivered_evidence_sha256=digest(sorted(original_ids)))
    from pipeline.research.guide_entry_scope import EntryScopeInputs

    frozen = EntryScopeInputs(json.dumps(packet, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    root = SimpleNamespace(root_id='unit-native', path=tmp_path / 'native', refs={})
    originals = {eid: deepcopy(values['library'].record(eid)) for eid in original_ids}
    for row in originals.values():
        if hasattr(row.get('pointer'), 'model_dump'):
            row['pointer'] = row['pointer'].model_dump(mode='json')
    native = SimpleNamespace(root=root, path='editorial/zone-town/correction-entry-decision.json',
        packet={**body, 'proposal_protocol': {'unit': 'owned native candidate'}}, actual_originals=originals,
        artifact={'header': {'schema_version': 'StoryDecision.v1', 'subject_id': 'zone-town', 'created_at': '2026-11-24T20:00:00+00:00',
            'input_hashes': {'source_view': values['library'].view_digest}}, 'payload': candidate.model_dump(mode='json')})
    declined = SimpleNamespace(root=root, path='editorial/zone-town/correction-entry-scope.json',
        packet=frozen.review_packet(), actual_originals={},
        artifact={'header': {'schema_version': 'EntryClaimScopeReview.v1', 'subject_id': 'zone-town', 'created_at': '2026-11-24T20:01:00+00:00'},
            'payload': {'disposition': 'uncertain', 'decision': None, 'reason': 'Insufficient independent proof.'}})
    pending = pending_scope_story(candidate, frozen)
    basis = basis_for(values['library'], PageMetadata('zone-town', 'zone', values['location_label'],
        'https://warcraft.wiki.gg/wiki/Town'))
    basis = replace(basis, boundary=values['boundary'])
    entries = GuideEntries(None, pending, (), {}, tuple(values['quests']), frozenset(values['offered_evidence_ids']),
        frozenset(row['document_id'] for row in originals.values()), {}, (native.path, declined.path), (),
        basis.inventory, (question,))
    loaded = SimpleNamespace(page_id='zone-town', depiction_key=values['depiction_key'], basis=basis,
        entries=entries, library=values['library'], artifact_roots={}, selection=None, selection_proposal=None,
        plan_proposal=None, raw_draft=None, artifact_roles=(), parent_run_id='unit-parent', provider_index=SimpleNamespace(archives=[]))
    authenticated = []
    # Explicit preauthenticated producer seam. Domain transformation, literal
    # candidate records and full saved story/input equality remain real.
    monkeypatch.setattr('pipeline.research.guide_owner_inputs.verify_native_producer',
        lambda root, phase: authenticated.append(phase.path))
    monkeypatch.setattr('pipeline.research.guide_pending_scope.resolve_phase_documents',
        lambda root, artifact: SimpleNamespace(reader_view_digest=values['library'].view_digest,
            source_view=values['library'].source_view))
    return SimpleNamespace(loaded=loaded, candidate=native, scope=declined, frozen=frozen,
        pending=pending, authenticated=authenticated, original_ids=original_ids, owners=owners)


@pytest.mark.parametrize("schema", ["StoryDecision.v1", "StoryDecisionPayload.v1", "GuideSelection.v1"])
def test_scope_revisit_discovery_uses_the_canonical_persisted_story_header(scope, tmp_path, monkeypatch, schema):
    from hashlib import sha256

    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_owner_inputs import (
        GuideOwnerInputBundle,
        OwnerInputProducers,
        OwnerSourceSegment,
        _verified_owner_inputs,
        owner_state,
        qualified_entry_scope_revisit,
    )
    from pipeline.research.runtime import canonical_bytes

    f = fixture(scope, tmp_path, monkeypatch)
    accepted = qualify_loaded_owner_inputs(f.loaded, [f.candidate, f.scope])
    f.authenticated.clear()
    f.candidate.artifact["header"]["schema_version"] = schema
    native_root = f.candidate.root
    native_root.path.mkdir(parents=True)

    def save(path, value):
        raw = canonical_bytes(value)
        target = native_root.path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return GuideArtifactBinding(root_id=native_root.root_id, path=path,
            raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=digest(value))

    candidate_ref = save(f.candidate.path, f.candidate.artifact)
    scope_ref = save(f.scope.path, f.scope.artifact)
    entries_ref = save("guide-entries.json", owner_state(accepted.entries))
    view_ref = save("source-view.json", {"source_view_ref": f.loaded.library.source_view.digest})
    frozen = {"run_id": "unit-canonical-story-revisit"}
    save("run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {ref.path: ref.raw_sha256
            for ref in (candidate_ref, scope_ref, entries_ref, view_ref)}})
    root = _Root(native_root.root_id, native_root.path)
    f.candidate.root = f.scope.root = root
    roots = {root.root_id: root.path}
    provenance = GuideOwnerInputBundle(page_id=f.loaded.page_id, depiction_key=f.loaded.depiction_key,
        parent_manifest=root.manifest_binding, basis=accepted.basis, entries=accepted.entries,
        producers=OwnerInputProducers(basis_root_id=root.root_id, entries=entries_ref), initial_source_view=view_ref,
        source_segments=[OwnerSourceSegment(root_id=root.root_id, operations=[],
            start_view=f.loaded.library.view_digest, final_view=f.loaded.library.view_digest)],
        native_phases=[candidate_ref, scope_ref])
    owner = _verified_owner_inputs(basis=accepted.basis, entries=accepted.entries, library=f.loaded.library,
        records=accepted.source_records, by_owner=accepted.by_owner, provenance=provenance, artifact_roots=roots)
    f.loaded.owner_inputs, f.loaded.artifact_roots = owner, roots

    def completed(actual_root, path, **kwargs):
        assert actual_root.path.resolve() == root.path.resolve()
        return {f.candidate.path: f.candidate, f.scope.path: f.scope}[path]

    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", completed)
    revisit = qualified_entry_scope_revisit(f.loaded)
    if schema != "StoryDecision.v1":
        assert revisit is None and f.authenticated == []
        return
    assert revisit is not None
    revisit.validate(owner_inputs=owner)
    assert revisit.candidate_binding == candidate_ref and revisit.scope_binding == scope_ref
    assert revisit.candidate == StoryDecisionPayload.model_validate(f.candidate.artifact["payload"])
    assert revisit.inputs.packet() == f.frozen.packet() and revisit.original_ids == f.original_ids
    assert owner.entries.story_decisions == f.pending and f.scope.actual_originals == {}
    assert owner.entries.map_resolutions == accepted.entries.map_resolutions
    assert f.authenticated == [f.candidate.path, f.scope.path]


def test_declined_scope_reproduces_exact_pending_host_story_without_granting_scope_delivery(scope, tmp_path, monkeypatch):
    f = fixture(scope, tmp_path, monkeypatch)
    result = find_pending_scope_story(f.loaded, [f.candidate, f.scope])
    assert result.pending == f.pending and result.candidate.groups[0].entries[0].kind == 'principal'
    assert result.pending.groups[0].entries[0].kind == 'unresolved'
    assert f.scope.actual_originals == {} and len(f.authenticated) == 2
    assert result.inputs.packet() == f.frozen.packet()
    cap = qualify_loaded_owner_inputs(f.loaded, [f.candidate, f.scope])
    cap.validate()
    assert cap.entries.story_decisions == f.pending
    assert cap.authorized_original_ids <= f.original_ids
    assert f.scope.actual_originals == {}


@pytest.mark.parametrize('fault', ['positive_scope', 'question', 'group', 'quotation', 'candidate_delivery', 'foreign', 'chronology', 'other_host_change'])
def test_pending_derivation_cannot_be_used_as_a_positive_decision_or_general_host_patch(scope, tmp_path, monkeypatch, fault):
    f = fixture(scope, tmp_path, monkeypatch)
    packet = f.scope.packet['scope_review_inputs']
    if fault == 'positive_scope':
        f.scope.artifact['payload'] = {'disposition': 'supported', 'decision': decision_for(f.frozen, scope['description']).model_dump(mode='json'), 'reason': 'Not a declined review.'}
    elif fault == 'question':
        packet['question']['status'] = 'resolved'
        packet['question']['resolution_or_null'] = 'An invented conjunction answer.'
        packet['question_revision_sha256'] = digest(packet['question'])
    elif fault == 'group':
        packet['group']['significance_reason'] = 'Different native group meaning'
    elif fault == 'quotation':
        packet['originals'][0]['text'] += ' Changed original.'
    elif fault == 'candidate_delivery':
        f.candidate.actual_originals.pop(scope['description'])
    elif fault == 'foreign':
        f.scope.artifact['header']['subject_id'] = 'another-guide'
    elif fault == 'chronology':
        f.scope.artifact['header']['created_at'] = '2026-11-24T19:00:00+00:00'
    else:
        f.loaded.entries.story_decisions.groups[0].significance_reason += ' Unapproved host edit.'
        assert find_pending_scope_story(f.loaded, [f.candidate, f.scope]) is None
        with pytest.raises(ValueError, match='exact native owning producer'):
            qualify_loaded_owner_inputs(f.loaded, [f.candidate, f.scope])
        return
    f.scope.packet['input_sha256'] = digest(packet)
    with pytest.raises(ValueError):
        find_pending_scope_story(f.loaded, [f.candidate, f.scope])


@pytest.mark.parametrize("fault", [None, "candidate", "previous_entries", "owner_packet", "request", "fresh_delivery", "question_baseline"])
def test_retained_native_candidate_can_be_demoted_again_only_through_exact_saved_revisit_receipt(
        scope, correction, tmp_path, monkeypatch, fault):
    from hashlib import sha256

    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_entry_scope import EntryScopeInputs
    from pipeline.research.guide_owner_inputs import owner_state
    from pipeline.research.runtime import canonical_bytes

    f = fixture(scope, tmp_path, monkeypatch)
    old_root = f.candidate.root
    old_root.path.mkdir(parents=True)

    def save(root, path, value):
        raw = canonical_bytes(value)
        target = root.path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return GuideArtifactBinding(root_id=root.root_id, path=path,
            raw_sha256=sha256(raw).hexdigest(), canonical_payload_sha256=digest(value))

    candidate_ref = save(old_root, f.candidate.path, f.candidate.artifact)
    prior_ref = save(old_root, f.scope.path, f.scope.artifact)
    accepted_ref = save(old_root, "guide-entries.json", owner_state(f.loaded.entries))
    old_frozen = {"run_id": "old-native-candidate"}
    save(old_root, "run-manifest.json", {"schema_version": "research_run.v1", "frozen": old_frozen,
        "frozen_digest": digest(old_frozen), "artifacts": {ref.path: ref.raw_sha256 for ref in (candidate_ref, prior_ref, accepted_ref)}})
    request = correction[0]
    request = request.model_copy(update={"page_id": f.loaded.page_id, "depiction_key": f.loaded.depiction_key,
        "question_revisions": {q.key: digest(q.model_dump(mode="json")) for q in f.loaded.entries.source_questions},
        "inputs": tuple(role.model_copy(update={"artifacts": (accepted_ref,)}) if role.role == "entries" else role
            for role in request.inputs)})
    new = SimpleNamespace(root_id="scope-child", path=tmp_path / "scope-child")
    body = deepcopy({key: value for key, value in f.candidate.packet.items() if key != "proposal_protocol"})
    body["retained_story_decisions"] = f.pending.model_dump(mode="json")
    body["current_owner"] = "explicit new saved host context"
    packet = f.frozen.packet()
    packet["source_binding"]["phase_packet_sha256"] = digest(body)
    frozen = EntryScopeInputs(canonical_bytes(packet).decode())
    fresh = SimpleNamespace(root=new, path="editorial/zone-town/correction-entry-scope.json",
        packet=frozen.review_packet(), actual_originals=deepcopy(f.candidate.actual_originals),
        artifact=deepcopy(f.scope.artifact))
    fresh.artifact["header"]["created_at"] = "2026-11-24T20:02:00+00:00"
    fresh.artifact["header"]["schema_version"] = "EntryClaimScopeReview.v1"
    receipt = {"schema_version": "retained_entry_candidate.v1", "request_sha256": digest(request.model_dump(mode="json")),
        "candidate": candidate_ref.model_dump(mode="json"), "prior_scope": prior_ref.model_dump(mode="json"),
        "parent_manifest": request.parent_manifest.model_dump(mode="json"),
        "accepted_entries": accepted_ref.model_dump(mode="json"), "source_bindings": request.sources.model_dump(mode="json"),
        "owner_packet": body, "owner_packet_sha256": digest(body),
        "candidate_payload_sha256": digest(f.candidate.artifact["payload"]),
        "fresh_native_partition": False, "fresh_source_followup": False}
    if fault == "candidate":
        receipt["candidate_payload_sha256"] = digest("another candidate")
    elif fault == "previous_entries":
        receipt["accepted_entries"] = candidate_ref.model_dump(mode="json")
    elif fault == "owner_packet":
        receipt["owner_packet"]["quest_observations"] = []
        receipt["owner_packet_sha256"] = digest(receipt["owner_packet"])
    elif fault == "request":
        receipt["request_sha256"] = digest("another request")
    elif fault == "fresh_delivery":
        fresh.actual_originals = {}
    elif fault == "question_baseline":
        body["prior_source_questions"][0]["question"] += " Different owner question."
        receipt["owner_packet_sha256"] = digest(body)
        packet["source_binding"]["phase_packet_sha256"] = digest(body)
        fresh.packet = EntryScopeInputs(canonical_bytes(packet).decode()).review_packet()
    refs = [save(new, "correction/retained-entry-candidate.json", receipt),
        save(new, "correction/request.json", request.model_dump(mode="json")), save(new, fresh.path, fresh.artifact)]
    frozen_run = {"run_id": request.execution.child_run_id}
    save(new, "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen_run,
        "frozen_digest": digest(frozen_run), "artifacts": {ref.path: ref.raw_sha256 for ref in refs}})
    new = _Root(new.root_id, new.path)
    fresh.root = new
    f.loaded.artifact_roots = {"parent": tmp_path / "parent", old_root.root_id: old_root.path, new.root_id: new.path}
    f.loaded.entries = replace(f.loaded.entries, phase_paths=("correction/retained-entry-candidate.json", fresh.path))
    def completed(root, path, **kwargs):
        if path == f.candidate.path:
            return f.candidate
        return fresh if root.root_id == new.root_id else f.scope

    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", completed)
    if fault is None:
        result = find_pending_scope_story(f.loaded, [f.candidate, fresh])
        assert result.pending == f.pending and result.candidate == StoryDecisionPayload.model_validate(f.candidate.artifact["payload"])
        assert result.scope_phase is fresh and f.scope.actual_originals == {}
        from pipeline.research.guide_owner_inputs import _requalify_entry_state

        bundle = SimpleNamespace(native_phases=(candidate_ref, refs[-1]), native_origins={}, story_question_augmentation=None)
        assert _requalify_entry_state(bundle, f.loaded) == set()
    else:
        try:
            assert find_pending_scope_story(f.loaded, [f.candidate, fresh]) is None
        except ValueError:
            pass


@pytest.mark.parametrize("fault", [None, "wrong_native", "missing_actual_delivery"])
def test_positive_application_must_match_actual_successful_native_scope(scope, tmp_path, monkeypatch, fault):
    from pipeline.research.guide_entry_scope import bind_entry_scope_application
    from pipeline.research.guide_pending_scope import verify_entry_scope_applications

    f = fixture(scope, tmp_path, monkeypatch)
    decision = decision_for(f.frozen, scope["description"])
    application = bind_entry_scope_application(decision, inputs=f.frozen, owner_records=f.owners,
        library=f.loaded.library, offered_evidence_ids=f.original_ids)
    f.scope.artifact["payload"] = {"disposition": "supported", "decision": decision.model_dump(mode="json"), "reason": "Original opening proof supports this limited claim."}
    f.scope.actual_originals = deepcopy(f.candidate.actual_originals)
    candidate = StoryDecisionPayload.model_validate(f.candidate.artifact["payload"])
    f.loaded.entries = replace(f.loaded.entries, story_decisions=candidate, entry_scope_applications=(application,))
    if fault == "wrong_native":
        f.scope.artifact["payload"]["decision"]["reason"] += " A different independently returned decision."
    elif fault == "missing_actual_delivery":
        f.scope.actual_originals.pop(scope["description"])
    if fault is None:
        verify_entry_scope_applications(f.loaded, [f.candidate, f.scope])
    else:
        with pytest.raises(ValueError):
            verify_entry_scope_applications(f.loaded, [f.candidate, f.scope])
