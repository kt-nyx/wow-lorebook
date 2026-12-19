"""Closed historical proof reuse never survives an operation or changed inputs."""
import json
import os
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from test_research_captures import capture

from pipeline.research.archive_read_context import archive_read_bytes, validate_archive_root_alias
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.historical_verification import (
    _OPERATION,
    exclude_current_output,
    historical_read_closure,
    historical_verification_scope,
    retain_verified_context,
    retained_verification_build,
    retained_verification_get,
    retained_verification_key,
)


@dataclass
class _Qualified:
    unchanged: bool = True

    def validate(self):
        if not self.unchanged:
            raise ValueError("changed snapshot")

    def historical_graph_snapshot(self):
        return str(self.unchanged)


def _register(path, key="parent"):
    with retained_verification_build(key), historical_read_closure() as closure:
        archive_read_bytes(path)
        validate_archive_root_alias("parent", path.parent)
        context = _Qualified()
        retain_verified_context(key, context, closure)
    return context, closure


def test_exact_reuse_propagates_complete_closure_and_resets_on_exception(tmp_path):
    path = tmp_path / "receipt.json"
    path.write_bytes(b"native proof")
    with pytest.raises(RuntimeError), historical_verification_scope() as operation:
        original, first = _register(path)
        with historical_read_closure() as outer:
            assert retained_verification_get("parent") is original
        assert outer.files == first.files and outer.aliases == first.aliases
        assert operation.hits == 1
        with historical_verification_scope() as nested:
            assert nested is operation
        raise RuntimeError("interrupted operation")
    assert _OPERATION.get() is None and not operation.entries
    with historical_verification_scope():
        assert retained_verification_get("parent") is None


@pytest.mark.parametrize("change", ["manifest", "producer", "capture", "raw", "view"])
def test_hit_rechecks_all_input_bytes_even_with_same_length_and_timestamp(tmp_path, change):
    target = tmp_path / change
    target.write_bytes(b"original bytes")
    stamp = target.stat()
    with historical_verification_scope():
        _register(target)
        target.write_bytes(b"modified bytes")
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with pytest.raises(ValueError, match="input bytes changed"):
            retained_verification_get("parent")


def test_mutated_semantic_snapshot_and_incomplete_and_recursive_entries_rejected(tmp_path):
    target = tmp_path / "proof"
    target.write_bytes(b"proof")
    with historical_verification_scope() as operation:
        context, closure = _register(target)
        context.unchanged = False
        with pytest.raises(ValueError, match="snapshot"):
            retained_verification_get("parent")
        with pytest.raises(ValueError, match="Cyclic"), retained_verification_build("cycle"):
            retained_verification_get("cycle")
        assert not operation.in_flight
        with pytest.raises(RuntimeError), retained_verification_build("failed"):
            raise RuntimeError("not qualified")
        assert "failed" not in operation.entries
        closure.files.clear()
        with pytest.raises(ValueError, match="input closure"):
            retain_verified_context("empty", _Qualified(), closure)


@pytest.mark.parametrize("kind", ["raw", "capture"])
def test_preexisting_capture_batch_hits_record_all_bytes_and_reject_tampering(tmp_path, kind):
    store = CaptureStore(tmp_path / "objects")
    value = capture(store)
    key = store.put_capture(value)
    view = SourceView(capture_digests=(key,))
    store.put_view(view)
    with store.verification_batch():
        store.get_capture(key)
        with historical_read_closure() as closure:
            store.get_capture(key)
        expected = {store._path("captures", key, ".json"),
            *(store._path("raw", item, ".bin") for item in value.raw_object_refs)}
        assert set(closure.files) == expected
        target = (store._path("raw", value.raw_object_refs[0], ".bin") if kind == "raw"
            else store._path("captures", key, ".json"))
        target.write_bytes(b"tampered before nested closure")
        with pytest.raises(ValueError, match="cached object bytes changed"), historical_read_closure():
            store.get_capture(key)


def test_source_view_and_all_its_objects_are_observed(tmp_path):
    store = CaptureStore(tmp_path / "objects")
    key = store.put_capture(capture(store))
    view = SourceView(capture_digests=(key,))
    store.put_view(view)
    with historical_read_closure() as closure:
        store.get_view(view.digest)
    assert store._path("views", view.digest, ".json") in closure.files
    assert store._path("captures", key, ".json") in closure.files
    assert any("raw" in path.parts for path in closure.files)


def test_disabled_nested_collection_keeps_outer_reads_without_starting_new_inventory(tmp_path):
    target = tmp_path / "proof.json"
    target.write_bytes(b"proof")
    with historical_read_closure() as outer, historical_read_closure(enabled=False) as disabled:
        archive_read_bytes(target)
    assert target in outer.files and not disabled.files


def test_relocated_capture_batch_hit_uses_copied_bytes_with_reuse_disabled(tmp_path):
    import shutil
    from dataclasses import replace
    from hashlib import sha256

    from test_archive_read_context import archive

    from pipeline.research.archive_read_context import verify_archive_read_context
    from pipeline.research.guide_correction_inputs import _ConfinedCaptureStore

    original, package, mapping, _ = archive(tmp_path)
    source = CaptureStore(original / "objects")
    key = source.put_raw(b"authenticated copied raw")
    shutil.copytree(source.root, package / mapping.copied_root / "objects")
    mapping = replace(mapping, files={path.relative_to(original).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in original.rglob("*") if path.is_file()})
    original.rename(tmp_path / "unavailable-original")
    context = verify_archive_read_context(package, (mapping,))
    with context.reading("zone-one", scratch_root=tmp_path / "scratch"):
        copied = _ConfinedCaptureStore(original / "objects")
        with copied.verification_batch():
            assert copied.get_raw(key) == b"authenticated copied raw"
            with historical_read_closure() as outer, historical_read_closure(enabled=False) as disabled:
                assert copied.get_raw(key) == b"authenticated copied raw"
            assert not disabled.files
            assert all(path.is_relative_to(package) for path in outer.files)


def test_identity_is_exact_for_source_roots_record_code_and_live_mode(tmp_path, monkeypatch):
    from pipeline.research import archive_read_context, stage

    parent = SimpleNamespace(path=tmp_path, files={"guide-report.json": "manifested"},
        manifest={"frozen_digest": "frozen"})
    runtime = tmp_path / "runtime-state.json"
    runtime.write_text(json.dumps({"state": "incomplete", "configuration_hash": "frozen"}))
    monkeypatch.setattr(stage, "_code_fingerprints", lambda: {"code": "v1"})
    library = SimpleNamespace(view_digest="source-one")
    roots = {"parent": tmp_path}
    record = {"parent_manifest": "exact", "current_authoring": "exact producer"}
    with historical_verification_scope():
        key = retained_verification_key(record, roots=roots, library=library, parent=parent)
        assert key is not None
        assert key != retained_verification_key({**record, "current_authoring": "new"}, roots=roots, library=library, parent=parent)
        assert key != retained_verification_key(record, roots={"other-alias": tmp_path}, library=library, parent=parent)
        library.view_digest = "source-two"
        assert key != retained_verification_key(record, roots=roots, library=library, parent=parent)
        library.view_digest = "source-one"
        monkeypatch.setattr(stage, "_code_fingerprints", lambda: {"code": "v2"})
        assert key != retained_verification_key(record, roots=roots, library=library, parent=parent)
        monkeypatch.setattr(archive_read_context, "require_live_archive_access", lambda: (_ for _ in ()).throw(ValueError("archive mode")))
        assert retained_verification_key(record, roots=roots, library=library, parent=parent) is None


def test_live_or_current_output_never_eligible(tmp_path):
    parent = SimpleNamespace(path=tmp_path, files={"guide-report.json": "manifested"},
        manifest={"frozen_digest": "frozen"})
    runtime = tmp_path / "runtime-state.json"
    with historical_verification_scope():
        for state in ("created", "researching"):
            runtime.write_text(json.dumps({"state": state, "configuration_hash": "frozen"}))
            assert retained_verification_key({}, roots={}, library=None, parent=parent) is None
        runtime.write_text(json.dumps({"state": "incomplete", "configuration_hash": "frozen"}))
        exclude_current_output(tmp_path)
        assert retained_verification_key({}, roots={}, library=None, parent=parent) is None


def test_current_output_in_transitive_closure_is_never_reused(tmp_path):
    target = tmp_path / "current" / "page.json"
    target.parent.mkdir()
    target.write_bytes(b"mutable output")
    with historical_verification_scope() as operation:
        _register(target)
        exclude_current_output(target.parent)
        assert retained_verification_get("parent") is None
        _register(target, "other-parent")
        assert "other-parent" not in operation.entries


def test_current_output_physical_target_is_excluded_even_with_other_lexical_alias(tmp_path):
    target = tmp_path / "historical-alias" / "page.json"
    physical = tmp_path / "current" / "page.json"
    target.parent.mkdir()
    target.write_bytes(b"current output behind an alias")
    with historical_verification_scope() as operation:
        context, closure = _register(target)
        # Model the resolved target of a Windows directory junction without
        # requiring machine-wide symlink privileges for this focused test.
        closure.files[target] = (physical, closure.files[target][1])
        exclude_current_output(physical.parent)
        assert retained_verification_get("parent") is None
        retain_verified_context("another-parent", context, closure)
        assert "another-parent" not in operation.entries


def test_common_loader_reuses_only_historical_graph_with_fresh_consumer_wrappers(tmp_path, monkeypatch):
    from hashlib import sha256

    from pipeline.research import guide_correction_inputs, guide_retained_authoring, stage
    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.runtime import canonical_bytes, digest

    parent_raw = b'{"frozen_digest":"frozen"}'
    (tmp_path / "run-manifest.json").write_bytes(parent_raw)
    (tmp_path / "runtime-state.json").write_text(json.dumps({"state": "incomplete", "configuration_hash": "frozen"}))
    inventory = {"page_id": "instance-any"}
    inventory_raw = canonical_bytes(inventory)
    (tmp_path / "authoring.json").write_bytes(inventory_raw)
    proof = tmp_path / "native-result.json"
    proof.write_bytes(b"authenticated native result")
    manifest = GuideArtifactBinding(root_id="parent", path="run-manifest.json",
        raw_sha256=sha256(parent_raw).hexdigest(), canonical_payload_sha256=digest(json.loads(parent_raw)))
    authoring = GuideArtifactBinding(root_id="parent", path="authoring.json",
        raw_sha256=sha256(inventory_raw).hexdigest(), canonical_payload_sha256=digest(inventory))
    record = {"schema_version": "retained_authoring_context.v1",
        "parent_manifest": manifest.model_dump(mode="json"), "current_authoring": authoring.model_dump(mode="json")}
    historical_reader = SimpleNamespace(view_digest="accepted-view", _records={"source-proof": "historical only"})
    protected = SimpleNamespace(owner_inputs=SimpleNamespace(library=historical_reader))
    loads = []

    class Root:
        def __init__(self, root_id, path):
            self.path, self.manifest_binding = path, manifest
            self.files, self.manifest = {"guide-report.json": "manifested"}, {"frozen_digest": "frozen"}
            archive_read_bytes(path / "run-manifest.json")
            validate_archive_root_alias(root_id, path)

    class Context:
        def __init__(self, current, library):
            self.current, self.library = current, library

        def validate(self):
            if self.library.view_digest != historical_reader.view_digest:
                raise ValueError("source frame changed")

        def record(self):
            self.validate()
            return record

        def historical_graph_snapshot(self):
            return digest(record)

    def load(*args, **kwargs):
        loads.append(kwargs["seed_root"])
        archive_read_bytes(proof)
        return SimpleNamespace(protected_authoring=protected)

    monkeypatch.setattr(guide_correction_inputs, "_Root", Root)
    monkeypatch.setattr(guide_correction_inputs, "load_parent_inputs", load)
    monkeypatch.setattr(guide_retained_authoring, "retained_authoring_context",
        lambda current, *, library: Context(current, library))
    monkeypatch.setattr(stage, "_code_fingerprints", lambda: {"validator": "code"})
    consumers = [SimpleNamespace(view_digest="accepted-view", _records={},
        _retained_authoring_contexts={"old-forged-cache": object()}) for _ in range(2)]
    roots = {"parent": tmp_path}
    with historical_verification_scope() as operation:
        left, right = [guide_retained_authoring.load_retained_context(record, roots=roots, library=reader)
            for reader in consumers]
        assert len(loads) == 1 and operation.hits == 1
        assert left is not right and left.current is right.current is protected
        assert left.library is consumers[0] and right.library is consumers[1]
        assert all(not reader._records for reader in consumers)
    guide_retained_authoring.load_retained_context(record, roots=roots, library=consumers[0])
    assert len(loads) == 2  # A new operation performs ordinary cold qualification.
    with historical_verification_scope():
        guide_retained_authoring.load_retained_context(record, roots=roots, library=consumers[0])
        proof.write_bytes(b"changed producer bytes")
        with pytest.raises(ValueError, match="input bytes changed"):
            guide_retained_authoring.load_retained_context(record, roots=roots, library=consumers[1])


def test_ancestor_mutable_source_records_cannot_hide_behind_unchanged_parent_digest():
    from pipeline.research.guide_retained_authoring import QualifiedRetainedAuthoringContext
    from pipeline.research.runtime import digest

    records = {"original": {"text": "authenticated source"}}
    expected = digest(records)

    class Owner:
        def validate(self):
            if digest(records) != expected:
                raise ValueError("ancestor source records changed")

    ancestor = SimpleNamespace(owner_inputs=Owner(), _snapshot=lambda: "ancestor", _digest="ancestor")
    current = SimpleNamespace(owner_inputs=SimpleNamespace(validate=lambda: None),
        _snapshot=lambda: "current-with-unchanged-ancestor-digest", _digest="current-with-unchanged-ancestor-digest",
        retained_predecessor=ancestor)
    context = QualifiedRetainedAuthoringContext(current, ancestor, None, None, "")
    assert context.historical_graph_snapshot()
    records["original"]["text"] = "changed after qualification"
    with pytest.raises(ValueError, match="ancestor source records changed"):
        context.historical_graph_snapshot()


def test_local_rank_handoff_declines_archive_inventory_mode_before_using_proof(tmp_path):
    from pipeline.research.archive_read_context import ArchiveInputRoot, collect_archive_reads
    from pipeline.research.guide_owner_inputs import (
        _LOADED_RANK_COMPONENT_CAPABILITY,
        _QualifiedLoadedRankComponent,
    )

    source = tmp_path / "source"
    source.mkdir()
    with historical_verification_scope() as operation:
        # No proof object is needed or allowed to be consumed in this mode.
        handoff = _QualifiedLoadedRankComponent(None, None, None, operation, "", "", None,
            _LOADED_RANK_COMPONENT_CAPABILITY)
        with collect_archive_reads("instance-any", (ArchiveInputRoot("parent", source),),
                scratch_root=tmp_path / "scratch"):
            assert handoff.for_inputs(None, None) is None
