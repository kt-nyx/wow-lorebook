"""An original owner's chronology cannot advance into a later work parent."""
import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_owner_question_chronology import phase, question

from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.guide_entries import GuideEntries
from pipeline.research.guide_owner_inputs import (
    _bound_question_phases,
    _entry_question_owner_baseline,
    _normal_owner_question_bindings,
    owner_state,
)
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.runtime import canonical_bytes, digest


def normal_owner(tmp_path, *, same_path=False, correction=False):
    initial = question(["story-original"])
    mapped = initial.model_copy(update={"evidence_ids": [*initial.evidence_ids, "old-map-original"]})
    newer = mapped.model_copy(update={"evidence_ids": [*mapped.evidence_ids, "new-owner-original"]})
    story = StoryDecisionPayload(groups=[], omissions=[], pair_decisions=[], research_notes=[], source_gaps=[initial])
    story_phase = phase([initial], prior=[initial], story=True)
    old_map = phase([mapped], prior=[initial], created="2026-11-24T09:02:00+00:00")
    old_map.artifact["payload"]["entries"] = []
    future = phase([newer], prior=[mapped], created="2026-11-24T10:00:00+00:00")
    future.artifact["payload"]["coverage_evidence_ids"] = []
    prefix = "editorial/zone-fixture/"
    story_phase.path = prefix + "guide-major-stories.json"
    old_map.path = prefix + "guide-entry-maps.json"
    future.path = old_map.path if same_path else prefix + "correction-entry-sources.json"
    entries = GuideEntries(None, story, (), {}, (), frozenset(), frozenset(), {},
        (story_phase.path, old_map.path), (), source_questions=(mapped,))

    def saved_root(root_id, path, values):
        frozen = {"run_id": "research-codex-" + root_id}
        manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}}
        for name, value in values.items():
            target = path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            raw = canonical_bytes(value)
            target.write_bytes(raw)
            manifest["artifacts"][name] = sha256(raw).hexdigest()
        (path / "run-manifest.json").write_bytes(canonical_bytes(manifest))
        return _Root(root_id, path)

    entry_path = prefix + "guide-entries.json"
    values = {entry_path: owner_state(entries), story_phase.path: story_phase.artifact, old_map.path: old_map.artifact}
    if correction:
        values["correction/request.json"] = {"intent": "existing-correction-owner"}
    root = saved_root("original-normal", tmp_path / "old", values)
    newer_root = saved_root("new-correction", tmp_path / "new", {future.path: future.artifact})
    story_phase.root = old_map.root = root
    future.root = newer_root
    producer = root.read(entry_path, manifested=True)[1]
    bundle = SimpleNamespace(producers=SimpleNamespace(entries=producer), entries=entries,
        parent_manifest=root.manifest_binding, story_question_augmentation=None)
    roots = {root.root_id: root.path, newer_root.root_id: newer_root.path}
    loaded = SimpleNamespace(entries=entries, artifact_roots=roots, page_id="zone-fixture",
        depiction_key="opening", basis=None)
    # Only the native authentication seam is prequalified here, as in the
    # chronology unit fixtures. Saved manifests, roots, paths, raw bindings and
    # whole question-continuity validation below are real.
    return SimpleNamespace(bundle=bundle, loaded=loaded, root=root, newer_root=newer_root, entries=entries,
        story=story, story_phase=story_phase, old_map=old_map, future=future, initial=initial, mapped=mapped, newer=newer)


@pytest.mark.parametrize("same_path", [False, True])
def test_protected_normal_owner_uses_its_manifested_endpoint_not_later_owner(tmp_path, same_path):
    f = normal_owner(tmp_path, same_path=same_path)
    phases = [f.story_phase, f.old_map, f.future]
    bindings = _normal_owner_question_bindings(f.bundle, f.loaded)
    scoped = _bound_question_phases(phases, bindings, artifact_roots=f.loaded.artifact_roots)
    assert scoped == [f.old_map]
    assert _entry_question_owner_baseline(f.story, [f.mapped], story_phase=f.story_phase,
        question_phases=scoped) == [f.initial]
    # A genuine newer owner still validates separately, including its proof.
    assert _entry_question_owner_baseline(f.story, [f.newer], story_phase=f.story_phase,
        question_phases=phases) == [f.initial]
    assert f.future.artifact["payload"]["questions"] == [f.newer.model_dump(mode="json")]
    with pytest.raises(ValueError):
        _entry_question_owner_baseline(f.story, [f.mapped], story_phase=f.story_phase, question_phases=phases)
    # No stop-on-value: the original owner's own later map makes this stale.
    with pytest.raises(ValueError):
        _entry_question_owner_baseline(f.story, [f.initial], story_phase=f.story_phase, question_phases=scoped)


@pytest.mark.parametrize("fault", ["missing", "wrong_hash", "foreign_root", "unmanifested_path", "changed_entries"])
def test_original_question_scope_requires_exact_declared_producers(tmp_path, fault):
    f = normal_owner(tmp_path, same_path=True)
    if fault == "unmanifested_path":
        f.bundle.entries = replace(f.entries, phase_paths=(*f.entries.phase_paths, "editorial/zone-fixture/missing.json"))
        f.loaded.entries = f.bundle.entries
        path = f.bundle.producers.entries.path
        raw = canonical_bytes(owner_state(f.bundle.entries))
        (f.root.path / path).write_bytes(raw)
        manifest = json.loads((f.root.path / "run-manifest.json").read_bytes())
        manifest["artifacts"][path] = sha256(raw).hexdigest()
        (f.root.path / "run-manifest.json").write_bytes(canonical_bytes(manifest))
        rebound = _Root(f.root.root_id, f.root.path)
        f.bundle.parent_manifest = rebound.manifest_binding
        f.bundle.producers.entries = rebound.read(path, manifested=True)[1]
    elif fault == "changed_entries":
        f.bundle.entries = replace(f.entries, source_questions=(f.newer,))
    if fault in {"unmanifested_path", "changed_entries"}:
        with pytest.raises(ValueError):
            _normal_owner_question_bindings(f.bundle, f.loaded)
        return
    bindings = _normal_owner_question_bindings(f.bundle, f.loaded)
    phases = [f.story_phase, f.old_map, f.future]
    if fault == "missing":
        phases.remove(f.old_map)
    elif fault == "wrong_hash":
        bindings = (bindings[0].model_copy(update={"raw_sha256": "0" * 64}),)
    else:
        bindings = (bindings[0].model_copy(update={"root_id": f.newer_root.root_id}),)
    with pytest.raises(ValueError, match="exact declared native producer"):
        _bound_question_phases(phases, bindings, artifact_roots=f.loaded.artifact_roots)


def test_verified_alias_of_the_same_original_producer_is_lawful(tmp_path):
    f = normal_owner(tmp_path)
    bindings = _normal_owner_question_bindings(f.bundle, f.loaded)
    f.loaded.artifact_roots["original-alias"] = f.root.path
    aliased = tuple(ref.model_copy(update={"root_id": "original-alias"}) for ref in bindings)
    assert _bound_question_phases([f.old_map, f.future], aliased,
        artifact_roots=f.loaded.artifact_roots) == [f.old_map]


@pytest.mark.parametrize("inherited", [False, True])
def test_corrected_or_external_derived_owner_keeps_existing_ancestry_rules(tmp_path, inherited):
    f = normal_owner(tmp_path, correction=not inherited)
    if inherited:
        f.bundle.parent_manifest = f.newer_root.manifest_binding
    assert _normal_owner_question_bindings(f.bundle, f.loaded) is None
