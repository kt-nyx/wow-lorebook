"""Copied proof reads retain recorded identity and cannot become live work."""
from __future__ import annotations

import json
import shutil
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from pipeline.research.archive_read_context import (
    ArchiveInputRoot,
    ArchiveRootMapping,
    archive_glob,
    archive_is_file,
    archive_read_bytes,
    collect_archive_reads,
    verify_archive_read_context,
)
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    verify_artifact_binding,
)
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.runtime import canonical_bytes, digest


def archive(tmp_path, *, page="zone-one", alias="parent", name="old-run", value="original"):
    original = tmp_path / "originals" / name
    original.mkdir(parents=True)
    raw = canonical_bytes({"value": value, "artifact_roots": {"parent": str(original)}})
    (original / "evidence.json").write_bytes(raw)
    frozen = {"run_id": name}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen),
                "artifacts": {"evidence.json": sha256(raw).hexdigest()}}
    (original / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    package = tmp_path / "package"
    copied = "retained/" + name
    shutil.copytree(original, package / copied)
    files = {path.relative_to(original).as_posix(): sha256(path.read_bytes()).hexdigest()
             for path in original.rglob("*") if path.is_file()}
    mapping = ArchiveRootMapping(page, alias, original, copied, files, "run-manifest.json",
        files["run-manifest.json"], name, digest(frozen))
    binding = GuideArtifactBinding(root_id=alias, path="evidence.json", raw_sha256=sha256(raw).hexdigest(),
                                   canonical_payload_sha256=digest(json.loads(raw)))
    return original, package, mapping, binding


def test_moved_copy_uses_no_original_filesystem_and_preserves_proof(tmp_path):
    original, package, mapping, binding = archive(tmp_path)
    proof = json.loads((original / "evidence.json").read_bytes())
    old_proof_hash = digest(proof)
    original.rename(tmp_path / "unavailable-original")
    moved = tmp_path / "moved-package"
    package.rename(moved)
    context = verify_archive_read_context(moved, (mapping,))
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        root = _Root("parent", original)
        assert root.path == root.identity_path == original
        assert root.physical_path == moved / mapping.copied_root
        verified = verify_artifact_binding(binding, {"parent": original})
        assert verified.value == proof and digest(verified.value) == old_proof_hash
        assert verified.value["artifact_roots"]["parent"] == str(original)
        assert archive_glob(original, "*.json") == [original / name for name in mapping.files]
        assert not archive_is_file(original / "not-present.json")


def test_recorded_identity_never_resolves_the_original_filesystem(tmp_path, monkeypatch):
    original, package, mapping, binding = archive(tmp_path)
    resolve = Path.resolve

    def forbid_original_resolve(path, *args, **kwargs):
        if path == original or original in path.parents:
            raise AssertionError("Recorded original identity consulted its filesystem")
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", forbid_original_resolve)
    context = verify_archive_read_context(package, (mapping,))
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        root = _Root("parent", original)
        assert root.identity_path == original
        assert verify_artifact_binding(binding, {"parent": original}).value["artifact_roots"]["parent"] == str(original)


def test_qualification_cannot_write_a_seed_into_the_frozen_package(tmp_path):
    from pipeline.research.guide_correction_inputs import load_parent_inputs

    original, package, mapping, _ = archive(tmp_path)
    context = verify_archive_read_context(package, (mapping,))
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        with pytest.raises(ValueError, match="outside_scratch"):
            load_parent_inputs(original, "zone-one", seed_root=package / "seed", _read_context=context)
    assert not (package / "seed").exists()


def test_nested_repeated_aliases_resolve_by_original_identity_and_page(tmp_path):
    first, package, one, ref_one = archive(tmp_path, name="first", value="one")
    nested, _, two, ref_two = archive(tmp_path, name="nested", value="two")
    foreign, _, three, _ = archive(tmp_path, page="zone-two", name="foreign", value="foreign")
    context = verify_archive_read_context(package, (one, two, three))
    for root in (first, nested, foreign):
        root.rename(root.with_name(root.name + "-unavailable"))
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        assert verify_artifact_binding(ref_one, {"parent": first}).value["value"] == "one"
        assert verify_artifact_binding(ref_two, {"parent": nested}).value["value"] == "two"
        with pytest.raises(ValueError, match="unmapped"):
            verify_artifact_binding(ref_one, {"parent": foreign})
        with pytest.raises(ValueError, match="nested_scope_changed"):
            with context.reading("zone-two", scratch_root=tmp_path / "scratch"):
                pass
        from pipeline.research.guide_correction_inputs import load_parent_inputs
        with pytest.raises(ValueError, match="page_scope_changed"):
            load_parent_inputs(first, "zone-two", seed_root=tmp_path / "scratch/seed", _read_context=context)


@pytest.mark.parametrize("fault", ["missing-member", "foreign-run", "foreign-frozen", "manifest-hash", "escape"])
def test_factory_rejects_incomplete_or_foreign_inventory(tmp_path, fault):
    _, package, mapping, _ = archive(tmp_path)
    if fault == "missing-member":
        mapping = replace(mapping, files={k: v for k, v in mapping.files.items() if k != "evidence.json"})
    elif fault == "foreign-run":
        mapping = replace(mapping, run_id="other-run")
    elif fault == "foreign-frozen":
        mapping = replace(mapping, frozen_digest="0" * 64)
    elif fault == "manifest-hash":
        mapping = replace(mapping, manifest_raw_sha256="0" * 64)
    else:
        mapping = replace(mapping, copied_root="../originals")
    with pytest.raises(ValueError):
        verify_archive_read_context(package, (mapping,))


def test_unmapped_uninventoried_and_tampered_reads_never_fall_back(tmp_path):
    original, package, mapping, binding = archive(tmp_path)
    (original / "not-in-inventory.json").write_bytes(b"original still exists")
    context = verify_archive_read_context(package, (mapping,))
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"readable")
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        with pytest.raises(ValueError, match="alias_unmapped"):
            verify_artifact_binding(binding.model_copy(update={"root_id": "invented"}), {"invented": original})
        with pytest.raises(ValueError, match="uninventoried"):
            archive_read_bytes(original / "not-in-inventory.json")
        with pytest.raises(ValueError, match="unmapped"):
            archive_read_bytes(outside)
        (package / mapping.copied_root / "evidence.json").write_bytes(b"changed after factory")
        with pytest.raises(ValueError, match="hash_mismatch"):
            archive_read_bytes(original / "evidence.json")


def test_collection_records_only_actual_original_reads_and_not_scratch(tmp_path):
    original, _, _, _ = archive(tmp_path)
    (original / "unrelated.txt").write_text("not read")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with collect_archive_reads("zone-one", [ArchiveInputRoot("parent", original)], scratch_root=scratch) as reads:
        (scratch / "derived.json").write_bytes(b"derived")
        _Root("parent", original)
        assert archive_read_bytes(scratch / "derived.json") == b"derived"
    assert set(reads.files[original]) == {"run-manifest.json", "evidence.json"}
    assert reads.aliases == {("parent", original)}
    assert scratch not in reads.files


def test_capture_objects_and_provider_reads_are_collected_and_relocated(tmp_path):
    from test_research_captures import capture

    from pipeline.research.captures import CaptureStore, SourceView
    from pipeline.research.guide_correction_inputs import _ConfinedCaptureStore
    from pipeline.research.guide_provider_reuse import RetainedProviderArchive

    original = tmp_path / "old-source"
    store = CaptureStore(original / "sources/objects")
    item = capture(store)
    store.put_capture(item)
    view = SourceView(capture_digests=(item.digest,))
    store.put_view(view)
    provider = original / "provider"
    provider.mkdir()
    raw = canonical_bytes({"raw_source": "retained"})
    (provider / "proof.json").write_bytes(raw)
    provider_hashes = {"proof.json": sha256(raw).hexdigest()}
    scratch = tmp_path / "scratch"
    with collect_archive_reads("zone-one", [ArchiveInputRoot("source", original)], scratch_root=scratch) as reads:
        selected = _ConfinedCaptureStore(original / "sources/objects")
        assert selected.get_view(view.digest) == view
        assert selected.get_capture(item.digest) == item
        assert RetainedProviderArchive(provider, provider_hashes).read("proof.json")["raw_source"] == "retained"
    assert len(reads.files[original]) >= 4
    package = tmp_path / "package"
    shutil.copytree(original, package / "source")
    mapping = ArchiveRootMapping("zone-one", "source", original, "source", reads.files[original])
    context = verify_archive_read_context(package, (mapping,))
    original.rename(tmp_path / "old-source-unavailable")
    before = {path.relative_to(package): path.read_bytes() for path in package.rglob("*") if path.is_file()}
    with context.reading("zone-one", scratch_root=scratch):
        selected = _ConfinedCaptureStore(original / "sources/objects")
        assert selected.get_view(view.digest) == view
        assert selected.get_capture(item.digest) == item
        assert RetainedProviderArchive(provider, provider_hashes).read("proof.json")["raw_source"] == "retained"
    assert before == {path.relative_to(package): path.read_bytes() for path in package.rglob("*") if path.is_file()}


def test_exact_native_prefix_reauthenticates_from_unmanifested_copied_receipts(tmp_path, monkeypatch):
    from test_codex_research_client import _body, _client

    from pipeline.research.guide_owner_inputs import authenticated_native_action
    from pipeline.research.runtime import RunState

    client_home = tmp_path / "fake-client"
    client_home.mkdir()
    client, _, runner = _client(client_home, monkeypatch)
    original = tmp_path / "native-run"
    state = RunState(original, {"offline_fixture": True}, {"research": 1}, deadline_seconds=60)
    body = _body()
    client.perform_model_turn(body, operation_id="one-action", run_id="one", run_dir=original,
                              role="research", state=state)
    frozen = {"run_id": "one"}
    manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}}
    (original / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    with collect_archive_reads("zone-one", [ArchiveInputRoot("writer", original)],
                               scratch_root=tmp_path / "scratch") as reads:
        action, prefix = authenticated_native_action(_Root("writer", original), "one-action", body["input"])
    assert action == {"name": "submit", "arguments": {"ok": True}}
    assert len(reads.files[original]) == 4  # Manifest and the three authenticated native files.
    package = tmp_path / "package"
    for relative in reads.files[original]:
        selected = package / "writer" / relative
        selected.parent.mkdir(parents=True, exist_ok=True)
        selected.write_bytes((original / relative).read_bytes())
    mapping = ArchiveRootMapping("zone-one", "writer", original, "writer", reads.files[original],
        "run-manifest.json", reads.files[original]["run-manifest.json"], "one", digest(frozen))
    context = verify_archive_read_context(package, (mapping,))
    original.rename(tmp_path / "native-run-unavailable")
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        assert authenticated_native_action(_Root("writer", original), "one-action", body["input"]) == (action, prefix)
    assert len(runner.dispatches) == 1  # Simulated native subprocess; copied verification makes no call.


@pytest.mark.parametrize("entry", ["admission", "claim", "execute", "bootstrap", "normal-execute", "normal-resume"])
def test_live_research_entrypoints_refuse_relocation_before_setup(tmp_path, entry):
    _, package, mapping, _ = archive(tmp_path)
    context = verify_archive_read_context(package, (mapping,))
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        with pytest.raises(ValueError, match="forbidden_for_live_execution"):
            if entry == "admission":
                from pipeline.research.guide_correction_contracts import validate_correction_request
                validate_correction_request(None, roots={}, snapshot=None, now_unix=0)
            elif entry == "claim":
                from pipeline.research.guide_correction_runtime import claim_correction
                claim_correction(None, None, campaign_path=tmp_path / "must-not-exist", execution_record={})
            elif entry == "execute":
                from pipeline.research.guide_corrections import execute_guide_correction
                execute_guide_correction(tmp_path / "absent", tmp_path, tmp_path / "seed",
                    settings=None, campaign_root=tmp_path / "must-not-exist")
            elif entry == "normal-execute":
                from pipeline.research.service import execute_research
                execute_research(tmp_path / "absent", tmp_path / "output",
                    run_id="research-codex-test-relocation-refused", settings=None,
                    campaign_id="test", campaign_root=tmp_path / "must-not-exist")
            elif entry == "normal-resume":
                from pipeline.research.service import load_research_resume
                load_research_resume(tmp_path / "absent", tmp_path / "must-not-exist")
            else:
                from pipeline.research.guide_correction_runtime import GuideCorrectionClaim
                GuideCorrectionClaim(tmp_path / "absent", {}).bootstrap()
    assert not (tmp_path / "must-not-exist").exists()
