"""Saved research data keeps its proof scope; entry persistence is JSON-safe."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter

from pipeline.research.captures import SourceIdentity
from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_entries import EntrySourcePayload, GuideEntries
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.models import Question
from pipeline.research.normalization import normalize_html
from pipeline.research.stage import _offered, _Run
from pipeline.research.tools import SourceSession
from tests.test_guide_cast import setup

ARTIFACTS = Path(__file__).parents[1] / "artifacts/guide-implementation/stage5/full-guide-inputs"


def module(name, monkeypatch):
    monkeypatch.syspath_prepend(str(ARTIFACTS))
    spec = importlib.util.spec_from_file_location(name, ARTIFACTS / (name + ".py"))
    assert spec is not None and spec.loader is not None
    result = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, result)
    spec.loader.exec_module(result)
    return result


def test_entry_save_serializes_nested_cast_pointers_models_and_frozensets(tmp_path, monkeypatch):
    runner = module("run_saved_pilot22_diagnostic_v3", monkeypatch)
    payload, options = setup(tmp_path, count=2)
    cast = finalize_cast_research(payload, **options)
    entries = GuideEntries(cast, None, (), {}, (), frozenset(options["offered_evidence_ids"]),
        frozenset(options["offered_documents"]), {"source_records": list(options["library"]._records.values())}, (), ())
    with pytest.raises(TypeError):
        json.dumps(asdict(entries))
    saved = {}
    runner.save_entries(SimpleNamespace(save=lambda path, value: saved.update({path: json.loads(json.dumps(value))})),
        "instance-citadel", entries)
    restored = TypeAdapter(GuideEntries).validate_python(saved["editorial/instance-citadel/guide-entries.json"])
    assert restored.cast == entries.cast
    assert restored.offered_evidence_ids == entries.offered_evidence_ids
    assert restored.offered_documents == entries.offered_documents


@pytest.mark.parametrize("fault", [None, "wrong-phase", "host-only-proof"])
def test_saved_admission_revalidates_original_delivery_without_dispatch(tmp_path, monkeypatch, fault):
    repair = module("saved_pilot22_repair_v3", monkeypatch)
    _payload, options = setup(tmp_path, count=2)
    delivered, host_only = sorted(options["offered_evidence_ids"])
    page, name = "zone-western-plaguelands", "diagnostic-start-sources"
    packet = {"subject": {"id": page}, "depiction_key": "opening"}
    value = EntrySourcePayload(coverage_evidence_ids=[host_only if fault == "host-only-proof" else delivered],
        questions=[], research_notes=[])
    admission = {"page_id": page, "phase_name": "another-phase" if fault == "wrong-phase" else name,
        "artifact_path": f"editorial/{page}/{name}.json", "input_frame": packet,
        "offered_evidence_ids": [delivered], "offered_reference_keys": [], "payload": value.model_dump(mode="json"),
        "artifact_sha256": "retained-original-digest"}
    saved, checked = {}, []
    run = SimpleNamespace(library=options["library"],
        save=lambda path, value: saved.update({path: value}))
    run.validate = lambda model, payload, ids, refs: _Run.validate(run, model, payload, ids, refs)
    admitted = repair.AdmittedResearchRun(run, lambda *_: admission, sources=None)
    def validate(payload, ids):
        checked.append((payload, ids))
    def act():
        return admitted.phase(page, name, page + "-research", EntrySourcePayload, "instruction", packet,
            terminal="submit_entry_sources", semantic_validator=validate, max_turns=1, source_tools=True)
    if fault:
        with pytest.raises(ValueError):
            act()
        assert not saved and not checked
    else:
        result = act()
        assert result.offered == {delivered}
        assert checked == [(value, {delivered})]
        record = next(iter(saved.values()))
        assert record["classification"] == "admitted-saved-research-data"
        assert record["model_operation_imported"] is False and record["model_dispatch_performed"] is False
        assert "history" not in record and "model_operation_id" not in record


@pytest.mark.parametrize("unsupported", [False, True])
def test_unfinished_regroup_registers_original_question_targets_without_rewriting(tmp_path, monkeypatch, unsupported):
    repair = module("saved_pilot22_repair_v3", monkeypatch)
    _payload, options = setup(tmp_path, count=2)
    page, name = "zone-western-plaguelands", "diagnostic-principal-entries"
    original = Question(key="prior-question", question="Which original opening is supported?",
        affected_keys=["retained-story"], material=True, status="open", evidence_ids=[],
        next_discriminating_source_or_null="Retained original offer", resolution_or_null=None)
    body = {"subject": {"id": page}, "prior_source_questions": [original.model_dump(mode="json")]}
    submitted = original.model_copy(deep=True)
    if unsupported:
        submitted.affected_keys = ["unoffered-story"]
    value = StoryDecisionPayload(groups=[], omissions=[], pair_decisions=[], source_gaps=[submitted])
    run = SimpleNamespace(library=options["library"])
    run.validate = lambda model, payload, ids, refs: _Run.validate(run, model, payload, ids, refs)
    def fresh(*args, **limits):
        assert limits["source_tools"] is False and limits["max_turns"] == 4
        packet = args[5]
        ids, _docs, refs = _offered(packet)
        checked = run.validate(args[3], value.model_dump(mode="json"), ids, refs)
        limits["semantic_validator"](checked, ids)
        return SimpleNamespace(payload=checked)
    run.phase = fresh
    def no_saved_data(*_):
        raise AssertionError("No failed or invented saved candidate may be loaded")
    admitted = repair.AdmittedResearchRun(run, no_saved_data, sources=None, admitted_paths=(), allow_unfinished=True)
    def check(payload, _ids):
        validate_question_continuity(payload.source_gaps, [original])
    def act():
        return admitted.phase(page, name, page + "-research", StoryDecisionPayload, "instruction", body,
            terminal="submit_story_decisions", semantic_validator=check, max_turns=60, source_tools=False)
    if unsupported:
        with pytest.raises(ValueError, match="Unknown affected_keys references"):
            act()
    else:
        assert act().payload.source_gaps == [original]
    assert body["prior_source_questions"] == [original.model_dump(mode="json")]
    assert "prior_question_targets" not in body


def test_missing_completed_source_still_cannot_dispatch(tmp_path, monkeypatch):
    repair = module("saved_pilot22_repair_v3", monkeypatch)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Source research must not repeat")
    admitted = repair.AdmittedResearchRun(SimpleNamespace(phase=forbidden), forbidden, sources=None,
        admitted_paths=(), allow_unfinished=True)
    with pytest.raises(ValueError, match="completed cast/source"):
        admitted.phase("zone-western-plaguelands", "diagnostic-start-sources", "zone-western-plaguelands-research",
            EntrySourcePayload, "instruction", {}, terminal="submit_entry_sources", semantic_validator=forbidden,
            max_turns=60, source_tools=True)


@pytest.mark.parametrize("delivered", [True, False])
def test_context_question_keeps_original_handle_after_source_view_growth(tmp_path, monkeypatch, delivered):
    repair = module("saved_pilot22_repair_v3", monkeypatch)
    payload, options = setup(tmp_path, count=2)
    original_library = options["library"]
    original_id = payload.actors[0].candidate.identity_evidence_ids[0]
    record = original_library.record(original_id)
    pointer = original_library.pointer_for(original_id)
    assert pointer is not None
    store = original_library.store
    raw = b"<p>A separate retained source.</p>"
    capture = normalize_html(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=500, revision_id=600,
        canonical_title="Separate source", canonical_url="https://warcraft.wiki.gg/wiki/Separate_source"),
        raw_object_hash=store.put_raw(raw))
    store.put_capture(capture)
    extended = original_library.source_view.model_copy(update={
        "capture_digests": (*original_library.source_view.capture_digests, capture.digest)})
    session = SimpleNamespace(view=original_library.source_view, library=original_library,
        store=store, bindings={original_library._capture_digests[doc]: binding
            for doc, binding in original_library._bindings.items()})
    SourceSession._extend(session, extended)
    library = session.library
    fresh = library.read(record["document_id"], selection=record["block_id"],
        start=record["start"], max_chars=record["end"] - record["start"])["units"][0]["evidence_id"]
    assert fresh != original_id and library.pointer_for(fresh) == pointer
    monkeypatch.setattr(repair, "HISTORY_CONTEXT_POINTER", pointer)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Retained context must not be reread or given a new handle")
    monkeypatch.setattr(library, "read", forbidden)
    page = "zone-synthetic"
    baseline = Question(key="baseline", question="Retained question", affected_keys=[page], material=False,
        status="open", evidence_ids=[], next_discriminating_source_or_null=None, resolution_or_null=None)
    causal = Question(key="diagnostic-historical-causal-context", question="Original causal context?",
        affected_keys=[page], material=True, status="resolved", evidence_ids=[original_id],
        next_discriminating_source_or_null=None, resolution_or_null="The retained original supplies the context.")
    original_questions = [baseline.model_dump(mode="json"), causal.model_dump(mode="json")]
    admission = {"page_id": page, "phase_name": "diagnostic-start-sources",
        "initial_packet": {"prior_source_questions": original_questions}, "artifact_sha256": "original-artifact",
        "offered_evidence_ids": [original_id] if delivered else []}
    entries = GuideEntries(None, None, (), {}, (), frozenset(options["offered_evidence_ids"]),
        frozenset(options["offered_documents"]), {}, (), (), source_questions=(baseline,))
    basis = SimpleNamespace(metadata=SimpleNamespace(id=page), research={}, boundary={})
    run = SimpleNamespace(library=library, config=SimpleNamespace(editorial_input_target=180000),
        save=lambda _path, value: json.dumps(value))
    if not delivered:
        with pytest.raises(ValueError, match="actually delivered"):
            repair.admit_history_context(run, basis, entries, admission)
    else:
        result = repair.admit_history_context(run, basis, entries, admission)
        assert result.source_questions == (baseline, causal)
        assert result.source_questions[-1].evidence_ids == [original_id]
        assert fresh not in result.offered_evidence_ids
        validate_question_continuity(list(result.source_questions), [baseline, causal])
    assert admission["initial_packet"]["prior_source_questions"] == original_questions
