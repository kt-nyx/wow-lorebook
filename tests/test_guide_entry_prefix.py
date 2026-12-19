"""Focused negatives for the one authenticated pre-roster recovery boundary."""
from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256

import pytest
import test_guide_entry_prefix_integration as prefix_integration

from pipeline.research.guide_correction_inputs import ParentInputProblem
from pipeline.research.guide_entry_prefix import load_entry_prefix
from pipeline.research.runtime import canonical_bytes

partial_pair = prefix_integration.partial_pair


def _rewrite_bound(parent, relative, change):
    path = parent.directory / relative
    raw = json.loads(path.read_text())
    change(raw)
    data = canonical_bytes(raw)
    path.write_bytes(data)
    manifest_path = parent.directory / "run-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["artifacts"][relative] = sha256(data).hexdigest()
    manifest_path.write_bytes(canonical_bytes(manifest))


def test_prefix_seal_rejects_changed_subject_and_fabricated_capability(partial_pair, tmp_path):
    prefix = load_entry_prefix(partial_pair.directory, "instance-school", seed_root=tmp_path / "seed")
    with pytest.raises(ParentInputProblem, match="changed_after_qualification"):
        replace(prefix, page_id="other").validate()
    with pytest.raises(ParentInputProblem, match="changed_after_qualification"):
        replace(prefix, _capability=object()).validate()
    prefix.entry_source_result.roster_document_ids.append("doc-not-actually-read")
    with pytest.raises(ParentInputProblem, match="changed_after_qualification"):
        prefix.validate()


def test_native_entry_source_cannot_be_replaced_by_rehashed_model_answer(partial_pair, tmp_path):
    _rewrite_bound(partial_pair, "editorial/instance-school/guide-entry-sources.json",
        lambda value: value["payload"]["coverage_evidence_ids"].append("ev-model-forgery"))
    with pytest.raises(ValueError, match="native submission"):
        load_entry_prefix(partial_pair.directory, "instance-school", seed_root=tmp_path / "seed")


def test_entry_source_actual_delivery_set_cannot_be_expanded(partial_pair, tmp_path):
    _rewrite_bound(partial_pair, "editorial/instance-school/guide-entry-sources.json",
        lambda value: value["offered_evidence_ids"].append("ev-not-delivered"))
    with pytest.raises(ParentInputProblem, match="offered_set_mismatch"):
        load_entry_prefix(partial_pair.directory, "instance-school", seed_root=tmp_path / "seed")


def test_prefix_never_admits_an_unready_basis(partial_pair, tmp_path):
    _rewrite_bound(partial_pair, "editorial/instance-school/guide-basis-summary.json",
        lambda value: value.update(ready=False))
    with pytest.raises(ParentInputProblem, match="basis_not_ready"):
        load_entry_prefix(partial_pair.directory, "instance-school", seed_root=tmp_path / "seed")


def test_failed_roster_cannot_claim_another_opening(partial_pair, tmp_path):
    _rewrite_bound(partial_pair, "editorial/instance-school/guide-roster-floor-failed.json",
        lambda value: value["phase_packet"].update(depiction_key="another-opening"))
    with pytest.raises(ParentInputProblem, match="failed_stage_context_mismatch"):
        load_entry_prefix(partial_pair.directory, "instance-school", seed_root=tmp_path / "seed")


def test_prefix_source_chain_retains_real_registry_only_effects(tmp_path):
    from types import SimpleNamespace

    from test_research_registry import offered, proposal, sources

    from pipeline.research.guide_entry_prefix import _prefix_source_state
    from pipeline.research.registry import EntityRegistry

    source = sources(tmp_path)
    initial_view = source.view.digest
    doc, evidence = offered(source)
    args = {"subject_page_id": "zone-valley", "proposals": [proposal(doc, evidence).model_dump(mode="json")]}
    source.execute("register_targets", args, operation_id="register-order", role="zone-valley-research",
        offered_evidence_ids={evidence}, documents={doc}, references={"zone-valley", evidence},
        allow_registry=True, subject_id="zone-valley")
    assert source.view.digest == initial_view
    assert source.registry.export_state() != EntityRegistry().export_state()

    def read(relative):
        path = source.directory / relative.removeprefix("sources/")
        return json.loads(path.read_bytes()), None

    root = SimpleNamespace(read=read)
    view, registry = _prefix_source_state(root, ["read-Restoration-Order", "register-order"],
        initial_view=initial_view, source_store=source.store)
    assert view == initial_view
    assert registry == source.registry.export_state()
    restored = EntityRegistry()
    restored.restore_state(registry)
    assert restored.targets_for("zone-valley")
