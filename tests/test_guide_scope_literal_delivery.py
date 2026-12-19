"""The real scope phase credits only literal originals, including on repair turns."""
import json
from hashlib import sha256

import httpx
import pytest
from test_guide_entry_scope import decision_for
from test_guide_entry_scope import scope as scope
from test_research_stage import _client

from pipeline.research.guide_correction_entries import run_entry_scope_review
from pipeline.research.guide_delivery import ORIGINAL_DELIVERY_POLICY, history_original_records
from pipeline.research.guide_entry_scope import (
    EntryClaimScopeReview,
    EntryScopeInputs,
    entry_claim_scope_inputs,
)
from pipeline.research.runtime import RunState, canonical_bytes, digest
from pipeline.research.stage import (
    CURRENT_CODE_PROFILE,
    ResearchConfiguration,
    _code_fingerprints,
    _Run,
)


def real_scope_run(tmp_path, scope, provider):
    """Real phase/lifetime/accounting with scripted transport, not a cold archive."""
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / 'phase'
    (directory / 'inputs').mkdir(parents=True)
    for name in ('source_manifest.json', 'inputs/source-snapshots.json'):
        (directory / name).write_bytes(b'[]')
    frozen = {'run_id': 'scope-literal-unit', 'code_profile': CURRENT_CODE_PROFILE, 'code': _code_fingerprints(),
        'source_manifest_sha256': sha256(b'[]').hexdigest(),
        'source_snapshots_name': 'source-snapshots.json', 'source_snapshots_sha256': sha256(b'[]').hexdigest(),
        'guide_original_delivery_policy': ORIGINAL_DELIVERY_POLICY}
    state = RunState(directory, frozen, {'zone-town-research': 8}, deadline_seconds=600)
    ledger.attach_run('scope-literal-unit', max_calls=8, max_tokens=1000000)
    manifest = {'schema_version': 'research_run.v1', 'frozen': frozen,
        'frozen_digest': digest(frozen), 'artifacts': {}}
    return _Run(directory, client, ledger, 'scope-literal-unit',
        ResearchConfiguration(publication_format='guide-v2'), scope['values']['library'], None,
        manifest, state, sources=scope['active'])


@pytest.mark.parametrize('invalid_first', [None, 'metadata_only', 'cached_original'])
def test_real_scope_phase_delivers_originals_and_rejects_other_warrants(scope, tmp_path, invalid_first):
    values, requests = scope['values'], []
    if invalid_first == 'metadata_only':
        values['group'].evidence_ids.append('ev-000000000000')
    inputs = entry_claim_scope_inputs(**values)
    old_packet = inputs.packet()
    originals = {row['evidence_id'] for row in old_packet['originals']}
    if invalid_first == 'cached_original':
        # Local reading creates a real cached original outside this scope's
        # frozen delivery. It must still not become a current model warrant.
        document = old_packet['quest']['document_id']
        cached = values['library'].read(document, max_chars=6000)['units']
        invalid = next(row['evidence_id'] for row in cached if row['evidence_id'] not in originals)
    else:
        invalid = 'ev-000000000000'

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        packet = json.loads(body['input'][0]['content'])
        frozen = EntryScopeInputs(canonical_bytes(packet['scope_review_inputs']).decode())
        assert frozen.packet()['originals'] == old_packet['originals']
        assert packet['input_sha256'] == frozen.revision_sha256
        assert packet['subject'] == {'id': values['page_id']}
        assert set(history_original_records(body['input'])) == originals
        decision = decision_for(frozen, scope['description'])
        if invalid_first and len(requests) == 1:
            decision.opening_support[0].evidence_ids = [invalid]
        elif invalid_first:
            assert 'Unknown evidence IDs' in body['input'][-1]['output']
        review = EntryClaimScopeReview(disposition='supported', decision=decision,
            reason='Scripted independent original-based interpretation for the phase regression.')
        return httpx.Response(200, json={'id': str(len(requests)), 'status': 'completed', 'output': [{
            'type': 'function_call', 'name': 'submit_entry_claim_scope',
            'arguments': review.model_dump_json(), 'call_id': str(len(requests))}],
            'usage': {'input_tokens': 1000, 'output_tokens': 100}})

    run = real_scope_run(tmp_path, scope, provider)
    app = run_entry_scope_review(run, page_id='zone-town', inputs=inputs,
        owner_records=values['owner_records'], max_turns=2)
    assert app is not None and set(app.original_delivery_ids) == originals
    saved = json.loads((run.directory / 'editorial/zone-town/correction-entry-scope.json').read_bytes())
    assert set(saved['original_delivery']['evidence_ids']) == originals
    assert len(requests) == (2 if invalid_first else 1)
    assert inputs.packet() == old_packet and values['question'].status == 'open'


def test_scope_producer_refuses_changed_nested_original_before_a_call(scope, tmp_path):
    inputs = entry_claim_scope_inputs(**scope['values'])
    packet = inputs.packet()
    packet['originals'][0]['text'] = 'A changed quotation must not borrow a canonical source record.'
    calls = []
    run = real_scope_run(tmp_path, scope, lambda request: calls.append(request))
    with pytest.raises(ValueError, match='original snapshot changed'):
        run_entry_scope_review(run, page_id='zone-town', inputs=EntryScopeInputs(canonical_bytes(packet).decode()),
            owner_records=scope['values']['owner_records'])
    assert calls == []
