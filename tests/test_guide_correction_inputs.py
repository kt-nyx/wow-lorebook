"""Historical reader identities and retained maps survive data-only import."""

import json
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import httpx
import pytest
from test_guide_maps import observation, qualified_catalog
from test_guide_quest_offers import candidate, inspect, retained_session
from test_research_captures import capture

from pipeline.research.capture_library import CaptureLibrary, reader_view_digest
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.guide_coordinates import LiveWowheadNPCClient
from pipeline.research.guide_correction_inputs import (
    ParentInputProblem,
    _journal,
    _Phase,
    _restore_records,
    _Root,
    restore_parent_inputs,
)
from pipeline.research.guide_maps import resolve_giver_map
from pipeline.research.guide_provider_reuse import (
    RetainedProviderArchive,
    RetainedProviderIndex,
    RetainedSourceAction,
)
from pipeline.research.inputs import _copy_view
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.tools import SourceSession


def reader_history(library, views):
    bindings = library.manifest()["bindings"]
    library._retained_reader_views = {
        reader_view_digest(view.digest, {key: bindings[key] for key in view.capture_digests}): view
        for view in views
    }
    library._retained_readers = {}


def test_reissue_uses_original_reader_domain_and_preserves_pointer_and_scope(tmp_path):
    store = CaptureStore(tmp_path / "objects")
    first = capture(store)
    store.put_capture(first)
    old_view = SourceView(capture_digests=(first.digest,))
    old = CaptureLibrary(store, old_view)
    doc = next(iter(old.documents))
    row = old.read(doc, selection="b0", max_chars=9)["units"][0]
    pointer = old.pointer_for(row["evidence_id"])
    later = capture(store, parser_version="post-seed")
    store.put_capture(later)
    view = SourceView(capture_digests=(first.digest, later.digest))
    current = CaptureLibrary(store, view)
    fresh = current.read(doc, selection="b0", max_chars=9)["units"][0]
    assert fresh["evidence_id"] != row["evidence_id"]
    reader_history(current, (old_view, view))
    _restore_records(current, [row])
    assert current.record(row["evidence_id"])["text"] == row["text"]
    assert current.pointer_for(row["evidence_id"]) == pointer
    changed = {**row, "headings": ["Contradictory scope"]}
    with pytest.raises(ParentInputProblem, match="scope_mismatch"):
        _restore_records(current, [changed])


def test_missing_historical_issue_context_does_not_rename_original(tmp_path):
    store = CaptureStore(tmp_path / "objects")
    first = capture(store)
    store.put_capture(first)
    old_view = SourceView(capture_digests=(first.digest,))
    old = CaptureLibrary(store, old_view)
    doc = next(iter(old.documents))
    row = old.read(doc, selection="b0", max_chars=8)["units"][0]
    later = capture(store, parser_version="later")
    store.put_capture(later)
    current = CaptureLibrary(store, SourceView(capture_digests=(first.digest, later.digest)))
    with pytest.raises(ValueError, match="Unknown or unread"):
        _restore_records(current, [row])
    assert row["evidence_id"] not in current._records


@pytest.mark.parametrize("mismatch", [None, "arguments", "result"])
def test_source_receipt_requires_exact_native_call_and_delivered_output(tmp_path, mismatch):
    action = {"name": "inspect_quest_offer_variant", "arguments": {"quest_id": 101},
              "operation_id": "source-1", "delivery_path": "source-deliveries/source-1.json", "offered": True}
    request = {"name": action["name"], "arguments": action["arguments"]}
    result = {"status": "accepted", "binding": {"id": "original-offer"}}
    receipt = {"status": "completed", "request": request, "fingerprint": digest(request), "result": result,
               "result_hash": digest(result), "after_view": "retained-view", "issued_records": {},
               "candidates": {}, "registry_state": {}}
    receipt["effects_hash"] = digest({key:receipt[key] for key in ("after_view", "issued_records", "candidates", "registry_state")})
    delivery = {"helper_result_digest": digest(result), "delivered_result": result,
                "delivered_result_digest": digest(result)}
    for path, value in (("sources/results/source-1.json", receipt), (action["delivery_path"], delivery)):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(canonical_bytes(value))
    manifest = {"schema_version": "research_run.v1", "frozen": {}, "frozen_digest": digest({}),
        "artifacts": {action["delivery_path"]: sha256((tmp_path / action["delivery_path"]).read_bytes()).hexdigest()}}
    (tmp_path / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    history = ({"type": "function_call", "call_id": "original-call", "name": action["name"],
                "arguments": json.dumps({"quest_id": 102} if mismatch == "arguments" else action["arguments"])},
               {"type": "function_call_output", "call_id": "original-call",
                "output": json.dumps({"status": "different"} if mismatch == "result" else result)})
    root = _Root("original", tmp_path)
    phase = _Phase(root, "phase.json", {}, {}, frozenset(), history)
    if mismatch is None:
        assert _journal(root, phase, action)[1] == result
    else:
        with pytest.raises(ParentInputProblem, match="not_actually_delivered"):
            _journal(root, phase, action)


def retained_proof_fixture(tmp_path, *, flaw=None):
    calls = []
    old, args, offered, _ = retained_session(tmp_path / "parent", calls, flaw=flaw)
    initial = old.view
    result = inspect(old, args, offered)
    quest, variant, delivered = candidate(old, args, offered, result)
    provider = old.directory / "coordinates"
    files = {
        path.relative_to(provider).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in provider.rglob("*")
        if path.is_file()
        and (path.name == "policy.json" or path.parent.name in {"raw", "operations"})
    }
    archive = RetainedProviderArchive(provider, files)
    action = RetainedSourceAction(
        "offer-discovery",
        "inspect_quest_offer_variant",
        deepcopy(args),
        deepcopy(result),
        frozenset(offered),
        {"fixture": "exact synthetic action/result/delivery"},
    )
    index = RetainedProviderIndex((archive,), (action,), old.library)
    reader_history(old.library, (initial, old.view))
    child_root = tmp_path / "child/sources"
    destination = CaptureStore(child_root / "objects")
    _copy_view(old.store, destination, old.view)
    child = SourceSession(child_root, base_view=old.view, guide_v2=True)
    loaded = SimpleNamespace(
        library=old.library,
        source_bindings=SimpleNamespace(
            capture_view_sha256=old.view.digest, reader_view_sha256=old.library.view_digest
        ),
        provider_index=index,
        registry_state=old.registry.export_state(),
    )
    return old, child, loaded, archive, action, args, quest, variant, delivered, calls


def test_retained_offer_and_unchanged_map_use_real_consumers_without_child_acquisition(
    tmp_path, monkeypatch
):
    old, child, loaded, _, _, _, quest, variant, delivered, calls = retained_proof_fixture(tmp_path)
    before = {path: path.read_bytes() for path in old.directory.rglob("*") if path.is_file()}
    monkeypatch.setattr(
        LiveWowheadNPCClient, "_fetch", lambda *a, **k: pytest.fail("Retained proof must not fetch")
    )
    monkeypatch.setattr(
        httpx.Client, "request", lambda *a, **k: pytest.fail("No child HTTP during import or reuse")
    )
    restore_parent_inputs(child, loaded)
    added = capture(child.store, parser_version="new-child-acquisition")
    child.store.put_capture(added)
    child._extend(SourceView(capture_digests=(*child.view.capture_digests, added.digest)))
    assert child.library._retained_reader_views == loaded.library._retained_reader_views
    assert set(loaded.library._records).issubset(child.library._records)
    variants = child.quest_offer_variants(delivered)
    assert variants == [variant]
    assert child.quest_offer_variants(set()) == []
    coordinate = observation(quest).model_copy(
        update={
            "quest_id": variant.quest_id,
            "npc_id": variant.npc_id,
            "giver_name": variant.giver_name,
            "faction": variant.faction,
            "giver_evidence_ids": variant.evidence_ids,
            "faction_evidence_ids": variant.evidence_ids,
        }
    )
    actual = resolve_giver_map(
        coordinate,
        catalog=qualified_catalog(),
        library=child.library,
        offered_evidence_ids=delivered,
        depiction_key="standing",
        selected_offer=variant,
        external_mapper=child.coordinate_observation(variant.external_coordinate_id),
        external_quest_start=child.quest_start_observation(variant.external_coordinate_id),
    )
    assert actual.status == "resolved", actual.gaps
    assert actual.target.quest_id == variant.quest_id
    assert len(calls) == 2 and not (child.directory / "coordinates").exists()
    assert (
        not (child.directory / "results").exists()
        and not (child.directory / "http-budget").exists()
    )
    assert child._provider_operations == {} and child._coordinate_operations == {}
    assert {path: path.read_bytes() for path in before} == before
    wrong = coordinate.model_copy(update={"giver_name": "Another giver"})
    with pytest.raises(ValueError, match="exact identity/giver/faction"):
        resolve_giver_map(
            wrong,
            catalog=qualified_catalog(),
            library=child.library,
            offered_evidence_ids=delivered,
            depiction_key="standing",
            selected_offer=variant,
            external_mapper=child.coordinate_observation(variant.external_coordinate_id),
            external_quest_start=child.quest_start_observation(variant.external_coordinate_id),
        )


@pytest.mark.parametrize("fault", ["raw", "policy", "receipt", "anchor", "conflicting_child"])
def test_retained_provider_tampering_and_ambiguous_ownership_refuse(tmp_path, fault):
    old, child, loaded, archive, action, _, _, variant, delivered, _ = retained_proof_fixture(
        tmp_path
    )
    restore_parent_inputs(child, loaded)
    if fault == "raw":
        next((archive.directory / "raw").glob("*.bin")).write_bytes(b"changed original")
    elif fault == "policy":
        (archive.directory / "policy.json").write_bytes(b"{}")
    elif fault == "receipt":
        next((archive.directory / "operations").glob("*.json")).write_bytes(b"{}")
    elif fault == "anchor":
        action.arguments["giver_name"] = "Unapproved changed anchor"
    else:
        child._coordinate_operations[variant.external_coordinate_id] = {"invented": "child owner"}
    with pytest.raises(ValueError):
        child.coordinate_observation(variant.external_coordinate_id)
