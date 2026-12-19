"""An explicit host-result binding wins over a guessed historical filename."""

from hashlib import sha256

import pytest

from pipeline.research.guide_authoring import GuideSelection
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_inputs import (
    ParentInputProblem,
    _load_finalized_selection,
    _read_owner_phase,
    _retained_provider_index,
    _Root,
    _selection_producer_root,
)
from pipeline.research.runtime import canonical_bytes, digest


@pytest.mark.parametrize("problem", [None, "changed_bytes", "wrong_payload_hash", "legacy"])
def test_finalized_selection_uses_exact_external_binding_and_retains_legacy_read(tmp_path, problem):
    relative = "editorial/zone-valley/"
    selection = GuideSelection(page_id="zone-valley", name="Observed Valley",
        wiki_url="https://warcraft.wiki.gg/wiki/Observed_Valley", parent_zone_id=None,
        landmarks=[], story_invitations=[], characters=[], inventory_complete=False,
        inventory_gaps=["A qualified invitation map remains unavailable."])
    parent_path, external_path = tmp_path / "parent", tmp_path / "declared-host-results"
    (parent_path / relative).mkdir(parents=True)
    external_path.mkdir()
    historical = parent_path / relative / "guide-selection.json"
    historical.write_bytes(canonical_bytes(selection.model_copy(update={"name": "Historical filename"}).model_dump(mode="json")))
    (parent_path / "run-manifest.json").write_bytes(canonical_bytes({
        "schema_version": "research_run.v1", "frozen": {}, "frozen_digest": digest({}),
        "artifacts": {relative + "guide-selection.json": sha256(historical.read_bytes()).hexdigest()}}))
    declared = external_path / "verified-selection.json"
    declared.write_bytes(canonical_bytes(selection.model_dump(mode="json")))
    reference = GuideArtifactBinding(root_id="declared", path=declared.name,
        raw_sha256=sha256(declared.read_bytes()).hexdigest(),
        canonical_payload_sha256=digest(selection.model_dump(mode="json")))
    parent = _Root("parent", parent_path)
    if problem == "changed_bytes":
        declared.write_bytes(canonical_bytes(selection.model_copy(update={"name": "Changed declared result"}).model_dump(mode="json")))
    elif problem == "wrong_payload_hash":
        reference = reference.model_copy(update={"canonical_payload_sha256": "0" * 64})
    if problem in {"changed_bytes", "wrong_payload_hash"}:
        with pytest.raises(ValueError, match="artifact_.*_hash_mismatch"):
            _load_finalized_selection(parent, relative, reference=reference, roots={"declared": external_path})
        return
    actual, bound = _load_finalized_selection(parent, relative,
        reference=None if problem == "legacy" else reference, roots={"declared": external_path})
    if problem == "legacy":
        assert actual.name == "Historical filename"
        assert bound == parent.refs[relative + "guide-selection.json"]
    else:
        assert actual == selection
        assert bound == reference
        assert relative + "guide-selection.json" not in parent.refs


@pytest.mark.parametrize("problem", [None, "unbound", "invalid_envelope", "fallback"])
def test_explicit_native_binding_accepts_checkpoint_directory_but_not_unbound_or_invalid(tmp_path, problem):
    path = "checkpoint/editorial/zone-valley/guide-story-decisions.json"
    value = {"header": {"model_operation_id": "actual-native-operation"}, "history": [], "payload": {"groups": []}}
    if problem == "invalid_envelope":
        value = {"metadata_handle": "not a native phase"}
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_bytes(canonical_bytes(value))
    (tmp_path / "run-manifest.json").write_bytes(canonical_bytes({
        "schema_version": "research_run.v1", "frozen": {}, "frozen_digest": digest({}),
        "artifacts": {} if problem == "unbound" else {path: sha256(target.read_bytes()).hexdigest()}}))
    root = _Root("checkpoint", tmp_path)
    if problem == "unbound":
        with pytest.raises(ParentInputProblem, match="unmanifested"):
            _read_owner_phase(root, path, prefix="", declared=True)
    elif problem == "invalid_envelope":
        with pytest.raises(ParentInputProblem, match="parent_owner_native_phase_invalid"):
            _read_owner_phase(root, path, prefix="", declared=True)
    elif problem == "fallback":
        assert _read_owner_phase(root, path, prefix="", declared=False) is None
    else:
        # Only selection of the exact manifested envelope occurs here. Native
        # authenticity and its source chain remain the caller's mandatory checks.
        assert _read_owner_phase(root, path, prefix="", declared=True) == value


@pytest.mark.parametrize("problem", [None, "changed_bytes", "unmanifested", "legacy"])
def test_explicit_selection_producer_uses_bound_root_and_requires_its_manifest(tmp_path, problem):
    path = "checkpoint/editorial/zone-valley/guide-entry-selection.json"
    value = {"header": {"model_operation_id": "original-native-selection"}, "history": [],
        "payload": {"characters": [], "landmarks": [], "coverage": [], "questions": []}}
    actual = tmp_path / "actual-producer"
    target = actual / path
    target.parent.mkdir(parents=True)
    target.write_bytes(canonical_bytes(value))
    reference = GuideArtifactBinding(root_id="actual", path=path,
        raw_sha256=sha256(target.read_bytes()).hexdigest(), canonical_payload_sha256=digest(value))
    (actual / "run-manifest.json").write_bytes(canonical_bytes({
        "schema_version": "research_run.v1", "frozen": {}, "frozen_digest": digest({}),
        "artifacts": {} if problem == "unmanifested" else {path: reference.raw_sha256}}))
    parent = _Root.__new__(_Root)  # The legacy identity is deliberately a separate object.
    producer = _Root("actual", actual)
    if problem == "changed_bytes":
        target.write_bytes(canonical_bytes({**value, "payload": {"substituted": True}}))
    if problem in {"changed_bytes", "unmanifested"}:
        with pytest.raises(ValueError, match="artifact_raw_hash_mismatch|unmanifested"):
            _selection_producer_root(parent, reference, roots={"actual": producer}, artifact_roots={"actual": actual})
    else:
        selected = _selection_producer_root(parent, None if problem == "legacy" else reference,
            roots={"actual": producer}, artifact_roots={"actual": actual})
        assert selected is (parent if problem == "legacy" else producer)
        if problem is None:
            assert selected.read(path, manifested=True, member="payload")[0] == value["payload"]


@pytest.mark.parametrize("problem", [None, "missing_archive", "changed_raw"])
def test_declared_provider_receipts_are_present_at_first_index_validation(tmp_path, monkeypatch, problem):
    from test_guide_correction_inputs import retained_proof_fixture

    from pipeline.research.guide_owner_inputs import OwnerProviderArchive
    from pipeline.research.guide_provider_reuse import RetainedProviderIndex

    old, _, _, archive, action, _, _, variant, delivered, _ = retained_proof_fixture(tmp_path)
    declared = OwnerProviderArchive(root_id="actual-provider", directory=archive.directory.name,
        files=dict(archive.file_hashes))
    if problem == "changed_raw":
        target = archive.directory / next(path for path in archive.file_hashes if path.startswith("raw/"))
        target.write_bytes(target.read_bytes() + b"changed")
    calls = []

    def index(providers, actions, library):
        calls.append([provider.directory for provider in providers])
        return RetainedProviderIndex(providers, actions, library)

    monkeypatch.setattr("pipeline.research.guide_correction_inputs.RetainedProviderIndex", index)
    seed = tmp_path / "new-seed"
    options = {"declared": [] if problem == "missing_archive" else [declared],
        "roots": {"actual-provider": archive.directory.parent}, "seed_root": seed}
    if problem is not None:
        with pytest.raises(ValueError, match="no admitted provider receipt|changed|artifact_raw_hash_mismatch"):
            _retained_provider_index([], [action], old.library, **options)
    else:
        providers = []
        original = {path: (archive.directory / path).read_bytes() for path in archive.file_hashes}
        actual = _retained_provider_index(providers, [action], old.library, **options)
        assert len(calls) == 1
        assert calls[0] == [providers[0].directory]
        assert providers[0].directory.is_relative_to(seed)
        assert providers[0].directory != archive.directory
        # The normal semantic-role serialization must be self-contained; the
        # external immutable files remain the original provenance authority.
        role = {"directory": providers[0].directory.relative_to(seed).as_posix(),
            "files": dict(providers[0].file_hashes)}
        assert canonical_bytes(role)
        assert all((seed / role["directory"] / path).read_bytes() == raw for path, raw in original.items())
        assert all((archive.directory / path).read_bytes() == raw for path, raw in original.items())
        assert actual.quest_offer_variants(delivered, old.library) == [variant]
