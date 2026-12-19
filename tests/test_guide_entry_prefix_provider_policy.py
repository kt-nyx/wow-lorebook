"""Shared provider policy must not replace the authenticated source chronology."""
from __future__ import annotations

from hashlib import sha256

import httpx
import test_guide_entry_prefix_integration as prefix_integration

from pipeline.research.guide_coordinates import LiveWowheadNPCClient
from pipeline.research.guide_entry_prefix import load_entry_prefix

partial_pair = prefix_integration.partial_pair


def test_shared_provider_policy_preserves_ordered_source_segment_on_cold_load(partial_pair, tmp_path):
    parent = partial_pair
    baseline = load_entry_prefix(parent.directory, "instance-school", seed_root=tmp_path / "baseline-seed")
    expected = baseline.source_segment.operations
    assert len(expected) >= 2
    assert baseline.provider_index.actions == ()

    # A combined zone/instance run may initialize shared provider policy without
    # performing any coordinate action for the instance. Use the real policy
    # writer; any attempt to contact a provider or spend allowance fails here.
    def forbidden(*_args):
        raise AssertionError("Prefix qualification must not fetch provider data")

    coordinates = parent.directory / "sources/coordinates"
    with httpx.Client(transport=httpx.MockTransport(forbidden)) as client:
        LiveWowheadNPCClient(coordinates, claim_attempt=forbidden, client=client)
    policy = (coordinates / "policy.json").read_bytes()
    # An unrelated provider operation in the shared directory must stay outside
    # the instance's retained proof. Its contents must never be parsed here.
    unrelated = coordinates / "operations/zone-only-coordinate.json"
    unrelated.parent.mkdir()
    unrelated.write_bytes(b"not an instance provider receipt")
    manifest = (parent.directory / "run-manifest.json").read_bytes()
    ledger = parent.ledger.path.read_bytes()
    dispatches = len(parent.runner.dispatches)

    for name in ("policy-seed", "cold-policy-seed"):
        prefix = load_entry_prefix(parent.directory, "instance-school", seed_root=tmp_path / name)
        prefix.validate()
        assert isinstance(prefix.source_segment.operations, list)
        assert prefix.source_segment == baseline.source_segment
        assert prefix.source_segment.operations == expected
        assert prefix.provider_index.actions == ()
        assert len(prefix.provider_archives) == 1
        archive = prefix.provider_archives[0]
        assert archive.files == {"policy.json": sha256(policy).hexdigest()}
        retained = prefix.source_seed_path.parent / archive.directory
        assert (retained / "policy.json").read_bytes() == policy
        assert not (retained / "operations").exists()

    assert (parent.directory / "run-manifest.json").read_bytes() == manifest
    assert parent.ledger.path.read_bytes() == ledger
    assert len(parent.runner.dispatches) == dispatches
