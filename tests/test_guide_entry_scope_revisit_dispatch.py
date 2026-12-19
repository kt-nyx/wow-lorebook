"""Checked owner reconsideration reuses source work instead of restarting it."""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_entry_checkpoint import fixture

from pipeline.research.guide_correction_cycle import qualify_accepted_entry_checkpoint
from pipeline.research.guide_corrections import _execute_child
from pipeline.research.runtime import digest


def test_revisit_dispatch_requires_fresh_scope_but_no_source_or_partition_repeat(tmp_path, monkeypatch, correction):
    f = fixture(tmp_path, correction)
    checkpoint = qualify_accepted_entry_checkpoint(f.loaded)
    calls, saved = [], {}
    # Explicit prequalified recipe seam: this test covers coordinator dispatch;
    # pending/native/domain authentication has separate strict producer tests.
    revisit = SimpleNamespace(_digest=digest("qualified-unit-revisit"), candidate_binding=checkpoint.owner_check,
        scope_binding=checkpoint.owner_check, validate=lambda **kwargs: calls.append("validate_revisit"))
    checkpoint = replace(checkpoint, next_stage="entry_scope", scope_revisit=revisit)
    object.__setattr__(checkpoint, "_digest", checkpoint._snapshot())
    f.loaded.basis, f.loaded.owner_inputs = f.cap.basis, f.cap
    f.loaded.artifact_roles, f.loaded.import_sha256 = f.request.inputs, digest("unit-import")
    f.loaded.selection_proposal, f.loaded.child_guides = None, ()
    before_maps = dict(f.loaded.entries.map_resolutions)
    run = SimpleNamespace(run_id="research-codex-unit-scope-revisit", directory=tmp_path / "next", library=f.cap.library,
        manifest={"frozen_digest": digest("next"), "frozen": {"guide_correction_lineage": {}}},
        config=SimpleNamespace(targeted_research_turns=3), state=SimpleNamespace(transition=lambda _state: None),
        save=lambda path, value: saved.setdefault(path, value))
    admission = SimpleNamespace(request_sha256=digest(f.request.model_dump(mode="json")),
        import_specification_sha256=digest("unit-import"), parent_records=())

    def revisit_owner(_run, inputs, request, **kwargs):
        assert kwargs["source_followup"] is False and kwargs["retained_source"] is None
        assert kwargs["scope_revisit"] is revisit
        assert inputs.entries.map_resolutions == before_maps
        calls.append("fresh_scope_owner")
        return SimpleNamespace(entries=inputs.entries, owner_inputs=f.cap,
            checks={"owner_validation": "passed", "source_qualification": "passed", "map_qualification": "failed"})

    class ReachedSelector(BaseException):
        pass

    def selector(_run, _basis, entries, **kwargs):
        assert calls.count("fresh_scope_owner") == 1
        assert entries.map_resolutions == before_maps
        assert saved["correction/entry-scope-revisit.json"]["fresh_source_followup"] is False
        assert saved["correction/entry-scope-revisit.json"]["fresh_native_partition"] is False
        assert saved["correction/entry-scope-revisit.json"]["fresh_scope_judgment_required"] is True
        assert saved["correction/retained-entry-owner.json"]["next_stage"] == "entry_scope"
        raise ReachedSelector

    monkeypatch.setattr("pipeline.research.guide_corrections.run_entry_correction", revisit_owner)
    monkeypatch.setattr("pipeline.research.guide_corrections.selection_phase", selector)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verified_current_owner_inputs", lambda *_args, **_kwargs: f.cap)
    with pytest.raises(ReachedSelector):
        _execute_child(run, f.loaded, f.request, admission, accepted_checkpoint=checkpoint)
    assert f.loaded.entries.map_resolutions == before_maps
