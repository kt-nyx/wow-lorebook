"""Review resumes checked linked prose, never another generation pipeline.

Existing fixtures expose a scoped preauthenticated native-producer seam. Whole
source bindings, manifests, prose/link finalizers and issued seals remain real;
these tests do not claim a fresh real-provider execution or cold parent import.
"""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_protected_authoring import authored_parent
from test_guide_review import ReviewRun
from test_guide_writing_checkpoint import fixture as writing_checkpoint

from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    LinkRepairPayload,
    LoreLinkOccurrence,
    bind_author_prose,
    finalize_bound_links,
    finalize_link_repair,
    link_repair_phase,
    planned_field_evidence_paths,
    writer_packet_projection,
)
from pipeline.research.guide_correction_cycle import qualify_accepted_entry_checkpoint
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_owner_inputs import (
    _current_root,
    _verified_owner_inputs,
    protected_authoring_inputs,
    qualified_loaded_review_inputs,
)
from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest


def linked_parent(tmp_path, monkeypatch, *, repaired=True):
    parent = authored_parent(tmp_path, monkeypatch)
    f, loaded, old_owner = parent.f, parent.loaded, parent.owner
    prefix = "editorial/zone-valley/"
    label_id = next(eid for eid, row in old_owner.source_records.items() if "Sunspire" in row["text"])
    prose_id = next(eid for eid in old_owner.source_records
                    if eid != label_id and eid in referenced_evidence(f.proposal))
    target = ApprovedLoreTarget(id="observed-city", wiki_url="https://warcraft.wiki.gg/wiki/Sunspire",
        evidence_ids=[label_id], labels=["Sunspire"])
    raw = loaded.raw_draft.model_copy(deep=True)
    raw.page.at_a_glance.text = "Sunspire anchors the valley."
    for binding in raw.field_evidence:
        binding.evidence_ids = [prose_id]
    chosen = LoreLinkOccurrence(field_path="/at_a_glance/text", exact_phrase="Sunspire",
        target_id=target.id, context_evidence_ids=[])
    raw.lore_links = [chosen.model_copy(update={"target_id": "invalid-native-target"}) if repaired else chosen]
    packet = {"source_records": list(old_owner.source_records.values()),
              "approved_lore_targets": [target.model_dump(mode="json")]}
    bound = bind_author_prose(raw, prepared_plan=f.plan, selection=f.selection, library=f.run.library,
        offered_evidence_ids=set(old_owner.source_records), lore_targets=[target], source_packet=packet)
    repair = LinkRepairPayload(bound_prose_sha256=bound.bound_prose_sha256, lore_links=[chosen])
    prepared = (finalize_link_repair(bound, repair, library=f.run.library) if repaired
                else finalize_bound_links(bound, raw.lore_links, library=f.run.library))
    projected, audit = writer_packet_projection({**packet, "guide_selection": f.selection.model_dump(mode="json"),
        "prepared_plan": f.plan.model_dump(mode="json"),
        "planned_field_evidence_paths": planned_field_evidence_paths(f.selection, f.plan)},
        library=f.run.library, audit_path=prefix + "guide-draft-3-metadata-audit.json")
    parent.writer.packet = projected
    parent.writer.history[0]["content"] = canonical_bytes(projected).decode()
    parent.writer.artifact["payload"] = raw.model_dump(mode="json")
    f.save(parent.writer.path, parent.writer.artifact)
    f.save(prefix + "guide-draft-3-metadata-audit.json", audit)

    def phase(*args, **options):
        assert args[3] is LinkRepairPayload and not options["source_tools"]
        return SimpleNamespace(path=prefix + "guide-links-3.json", packet=args[5], payload=repair,
            artifact={"header": {"subject_id": "zone-valley", "created_at": "2026-11-01T00:00:03+00:00"},
                "payload": repair.model_dump(mode="json")},
            actual_originals=packet_original_records(args[5]))

    f.run.save, f.run.phase = f.save, phase
    linker = None
    if repaired:
        linker = link_repair_phase(f.run, bound=bound, error="Unapproved original target", max_turns=1, name="guide-links-3")
        f.save(linker.path, linker.artifact)
    f.save(prefix + "guide-bound-prose-3.json", bound.model_dump(mode="json"))
    f.save("guides/zone-valley/revision-3/prepared-draft.json", prepared.model_dump(mode="json"))
    f.save("guides/zone-valley/revision-3/page.json", prepared.page.model_dump(mode="json"))
    (f.run.directory / "run-manifest.json").write_bytes(canonical_bytes(f.run.manifest))
    root = _current_root(f.run)
    refs = {path: root.read(path, manifested=True)[1] for path in f.run.manifest["artifacts"]}
    phases = {phase.path: phase for phase in [*parent.phases, *([linker] if linker else [])]}
    for item in phases.values():
        item.root = root
    bundle = old_owner.provenance.model_copy(update={"parent_manifest": root.read("run-manifest.json")[1],
        "native_phases": [refs[path] for path in phases]}, deep=True)
    owner = _verified_owner_inputs(basis=old_owner.basis, entries=old_owner.entries, library=f.run.library,
        records=old_owner.source_records, by_owner=old_owner.by_owner, selection=old_owner.selection,
        selection_proposal=old_owner.selection_proposal, provenance=bundle, artifact_roots={root.root_id: root.path})
    roles = tuple(role.model_copy(update={"artifacts": tuple(refs[reference.path] for reference in role.artifacts)})
                  for role in loaded.artifact_roles)
    loaded = replace(loaded, owner_inputs=owner, raw_draft=raw, original_draft_payload=raw.model_dump(mode="json"),
        bound_prose=bound, prepared_draft=prepared, artifact_roles=roles, artifact_roots=dict(owner.artifact_roots))
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", lambda _root, path, **_kwargs: phases[path])
    return SimpleNamespace(parent=parent, loaded=loaded, owner=owner, phases=list(phases.values()),
        linker=linker, repair=repair, label_id=label_id, raw=raw, bound=bound, prepared=prepared)


def protected(f):
    result, owner = protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
    return result, replace(f.loaded, protected_authoring=result, owner_inputs=owner)


def review_for(f):
    _, loaded = protected(f)
    review = qualified_loaded_review_inputs(loaded)
    owner = review.owner_inputs
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=loaded.library, offered_evidence_ids=set(owner.authorized_original_ids), entries=owner.entries,
        selection=owner.selection)
    return review, loaded, basis


def test_successful_old_bound_native_link_repair_reproduces_the_whole_linked_manuscript(tmp_path, monkeypatch):
    f = linked_parent(tmp_path, monkeypatch)
    result, loaded = protected(f)
    result.validate(library=loaded.library)
    assert result.bound_prose == f.bound
    assert result.raw_draft == f.raw and result.prepared_draft == f.prepared
    assert result.retained_link_repair == f.repair
    assert result.retained_link_repair.bound_prose_sha256 == f.bound.bound_prose_sha256
    assert f.linker.path in f.parent.authenticated
    assert f.label_id not in referenced_evidence(f.raw, f.parent.f.proposal, f.repair)
    assert f.label_id in loaded.owner_inputs.by_owner["protected_authoring"]
    assert f.prepared.link_assembly.assembled_proposals[0].context_evidence_ids == [f.label_id]


def test_unrepaired_compiled_label_is_retained_only_from_its_actual_writer_delivery(tmp_path, monkeypatch):
    f = linked_parent(tmp_path, monkeypatch, repaired=False)
    result, loaded = protected(f)
    assert result.retained_link_repair is None and result.prepared_draft == f.prepared
    assert f.label_id not in referenced_evidence(f.raw, f.parent.f.proposal)
    assert f.label_id in loaded.owner_inputs.by_owner["protected_authoring"]
    assert f.prepared.link_assembly.assembled_proposals[0].context_evidence_ids == [f.label_id]
    # Same cached original is insufficient when that writer never received it.
    f.parent.writer.actual_originals.pop(f.label_id)
    with pytest.raises(ValueError):
        protected(f)


@pytest.mark.parametrize("fault", ["wrong_payload_bound", "wrong_packet_bound", "future_witness", "changed_linked_page"])
def test_link_repair_cannot_change_old_bound_context_or_borrow_a_future_witness(tmp_path, monkeypatch, fault):
    f = linked_parent(tmp_path, monkeypatch)
    if fault == "wrong_payload_bound":
        f.linker.artifact["payload"]["bound_prose_sha256"] = "a" * 64
        f.parent.f.save(f.linker.path, f.linker.artifact)
    elif fault == "wrong_packet_bound":
        f.linker.packet["bound_prose_sha256"] = "a" * 64
    elif fault == "future_witness":
        f.linker.actual_originals.pop(f.label_id)
        assert f.label_id in f.loaded.library._records  # Availability is not that native prefix's delivery.
    else:
        changed = f.prepared.model_copy(update={"gaps": ["Changed host result"]}, deep=True)
        f.parent.f.save("guides/zone-valley/revision-3/prepared-draft.json", changed.model_dump(mode="json"))
    with pytest.raises(ValueError):
        protected(f)


def test_thin_review_seal_exposes_exact_real_finalizers_not_a_new_writer_answer(tmp_path, monkeypatch):
    f = linked_parent(tmp_path, monkeypatch)
    review, loaded, basis = review_for(f)
    review.validate(basis=basis, selection=loaded.selection, depiction_key=loaded.depiction_key, library=loaded.library)
    assert review.raw_author_payload == f.raw
    assert review.bound_prose == f.bound and review.prepared_draft == f.prepared
    assert review.retained_link_repair == f.repair
    assert review.planning_inputs.plan == loaded.prepared_plan


@pytest.mark.parametrize("fault", ["basis", "selection", "depiction", "mutated_linked_page", "missing_protected"])
def test_review_state_needs_current_context_and_exact_protected_manuscript(tmp_path, monkeypatch, fault):
    f = linked_parent(tmp_path, monkeypatch)
    if fault == "missing_protected":
        with pytest.raises(ValueError, match="qualified linked manuscript"):
            qualified_loaded_review_inputs(f.loaded)
        return
    review, loaded, basis = review_for(f)
    selection, depiction = loaded.selection, loaded.depiction_key
    if fault == "basis":
        basis = replace(basis, boundary=basis.boundary.model_copy(update={"entry_situation": "Different opening"}, deep=True))
    elif fault == "selection":
        selection = selection.model_copy(update={"name": "Different selected subject"}, deep=True)
    elif fault == "depiction":
        depiction = "different-representation"
    else:
        review.prepared_draft.gaps.append("Unqualified replacement")
    with pytest.raises(ValueError):
        review.validate(basis=basis, selection=selection, depiction_key=depiction, library=loaded.library)


def review_checkpoint(tmp_path, correction, monkeypatch):
    """Reuse the entry receipt-chain fixture; issue review seals separately."""
    checkpoint = writing_checkpoint(tmp_path / "checkpoint", correction, monkeypatch)
    manuscript = linked_parent(tmp_path / "manuscript", monkeypatch)
    review, loaded, basis = review_for(manuscript)
    checkpoint.loaded.owner_inputs = review.owner_inputs
    checkpoint.loaded.library = loaded.library
    for name in ("plan_proposal", "prepared_plan", "raw_draft", "bound_prose", "prepared_draft", "protected_authoring"):
        setattr(checkpoint.loaded, name, getattr(loaded, name))
    value = json.loads((checkpoint.root / "correction/successor.json").read_bytes())
    for check in value["checks"]:
        if check["check"] in {"draft_preservation", "link_compilation"}:
            check["status"] = "passed"
    by_check = {row["check"]: row for row in value["checks"]}
    for name, status in (("draft_preservation", "passed"), ("link_compilation", "passed"),
                         ("source_review", "stopped"), ("distinct_view_reader_reviews", "stopped")):
        if name in by_check:
            by_check[name]["status"] = status
        else:
            value["checks"].append({"check": name, "status": status, "artifact": value["checks"][0]["artifact"]})
    checkpoint.save("correction/successor.json", value)
    (checkpoint.root / "run-manifest.json").write_bytes(canonical_bytes(checkpoint.manifest))
    checkpoint.loaded.parent_manifest = _Root("selected-parent", checkpoint.root).manifest_binding
    # This seam joins independently tested real review and entry-chain seals.
    # The test exercises checkpoint classification/dispatch, not a cold import.
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.qualified_loaded_review_inputs", lambda _inputs: review)
    return checkpoint, review, basis


def test_review_checkpoint_dispatches_existing_linked_page_without_generation(tmp_path, correction, monkeypatch):
    from pipeline.research.guide_corrections import _execute_child
    from pipeline.research.guide_owner_inputs import owner_state

    f, review, _ = review_checkpoint(tmp_path, correction, monkeypatch)
    checkpoint = qualify_accepted_entry_checkpoint(f.loaded)
    checkpoint.validate()
    assert checkpoint.next_stage == "review" and checkpoint.review_inputs is review
    assert checkpoint.checks["map_qualification"] == "failed"
    f.loaded.basis, f.loaded.import_sha256 = checkpoint.owner_inputs.basis, digest("unit-import")
    f.loaded.child_guides, f.loaded.artifact_roles = (), f.request.inputs
    saved = {}
    # Dispatch-only fixture: exact producer wire copying has independent real
    # binding/persistence coverage; this fixture isolates review forwarding.
    monkeypatch.setattr("pipeline.research.guide_corrections._entry_return_payload",
        lambda entries, **_kwargs: owner_state(entries))
    run = SimpleNamespace(run_id="research-codex-unit-next-review", library=review.owner_inputs.library,
        directory=tmp_path / "next", config=SimpleNamespace(targeted_research_turns=3),
        manifest={"frozen_digest": digest("unit-next"), "frozen": {"guide_correction_lineage": {}}},
        state=SimpleNamespace(transition=lambda _state: None), save=lambda path, value: saved.setdefault(path, value))
    admission = SimpleNamespace(request_sha256=digest(f.request.model_dump(mode="json")),
        import_specification_sha256=digest("unit-import"), parent_records=())

    class ReachedReview(BaseException):
        pass

    def reject(*_args, **_kwargs):
        raise AssertionError("Completed generation stages must not execute again")

    def authored(_run, _inputs, **kwargs):
        assert kwargs["review_inputs"] is review
        assert kwargs["planning_inputs"] is review.planning_inputs
        receipt = saved["correction/retained-author-draft.json"]
        assert receipt["fresh_native_writer"] is receipt["fresh_native_linker"] is False
        assert receipt["page_sha256"] == review.prepared_draft.page_sha256
        assert saved["correction/retained-guide-plan.json"]["fresh_native_plan"] is False
        assert saved["correction/retained-entry-owner.json"]["checks"]["map_qualification"] == "failed"
        raise ReachedReview

    monkeypatch.setattr("pipeline.research.guide_corrections.run_entry_correction", reject)
    monkeypatch.setattr("pipeline.research.guide_corrections.selection_phase", reject)
    monkeypatch.setattr("pipeline.research.guide_corrections._authored_return", authored)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", lambda *_a, **_k: None)
    with pytest.raises(ReachedReview):
        _execute_child(run, f.loaded, f.request, admission, accepted_checkpoint=checkpoint)


@pytest.mark.parametrize("outcome", ["pass", "revise", "paused"])
def test_existing_binding_only_return_runs_ordinary_reviews_and_keeps_manuscript(tmp_path, monkeypatch, outcome):
    from pipeline.research.guide_corrections import _authored_return
    from pipeline.research.guide_review import GuideSourceReview

    f = linked_parent(tmp_path, monkeypatch)
    review, loaded, basis = review_for(f)
    loaded = replace(loaded, owner_inputs=review.owner_inputs)

    def change(model, data, _packet):
        if model is GuideSourceReview and outcome == "revise":
            data["disposition"] = "revise"
            data["fields"][0].update(verdict="uncertain", reason="Synthetic retained-page source gap")

    run = ReviewRun(next(iter(review.owner_inputs.source_records)), change)
    run.library = loaded.library
    run.directory = tmp_path / "review-child"
    run.manifest = {"artifacts": {}}
    original_save = run.save

    def save(path, value):
        from hashlib import sha256

        original_save(path, value)
        target = run.directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = canonical_bytes(value)
        target.write_bytes(raw)
        run.manifest["artifacts"][path] = sha256(raw).hexdigest()

    run.save = save
    run.config = SimpleNamespace(editorial_input_target=40000, review_check_turns=3)
    run.remaining_before_phase = lambda *_args: 30
    run.phase_attempts = lambda *_args: 0
    real_phase = run.phase

    def phase(*args, **kwargs):
        if outcome == "paused":
            raise ResearchRuntimeError("paused_context")
        return real_phase(*args, **kwargs)

    run.phase = phase

    def reject(*_args, **_kwargs):
        raise AssertionError("Retained review must not generate prose, plans or links")

    monkeypatch.setattr("pipeline.research.guide_corrections.compose_guide", reject)
    monkeypatch.setattr("pipeline.research.guide_corrections.write_corrected_author_draft", reject)
    # Persistence of the genuine protected recipe is covered separately; this
    # seam keeps the review consumer's mocked native judgments explicit.
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", lambda *_a, **_k: None)
    row, checks = _authored_return(run, loaded, basis=basis, entries=loaded.entries,
        selection=loaded.selection, proposal=loaded.selection_proposal, owner_inputs=review.owner_inputs,
        planning_inputs=review.planning_inputs, review_inputs=review)
    assert run.saved[row["prepared_draft"]]["page"] == review.prepared_draft.page.model_dump(mode="json")
    assert checks["draft_preservation"] == checks["link_compilation"] == "passed"
    assert not row["human_approval"]
    if outcome == "paused":
        assert row["review_pending"] and checks["source_review"] == "stopped"
        assert checks["distinct_view_reader_reviews"] == "stopped" and not run.calls
        assert "paused_context" in row["blockers"]
    else:
        assert not row["review_pending"] and len(run.calls) == 7
        assert run.calls[0][3]["source_tools"] is True
        assert all(not call[3]["source_tools"] for call in run.calls[1:])
        assert checks["source_review"] == ("passed" if outcome == "pass" else "failed")
        assert checks["distinct_view_reader_reviews"] == "passed"
        if outcome == "revise":
            assert not row["complete"] and row["status"] == "incomplete"


def test_pre_review_state_persists_exact_manuscript_and_original_recipe_without_overwrite(tmp_path, monkeypatch):
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_owner_inputs import (
        GuideOwnerInputState,
        owner_state,
        persist_current_owner_inputs,
    )
    from pipeline.research.stage import _Run

    f = linked_parent(tmp_path / "parent", monkeypatch)
    review, loaded, _ = review_for(f)
    owner = review.owner_inputs
    recipe_ref = next(ref for ref in owner.provenance.immutable_inputs if "protected-authoring/" in ref.path)
    original_recipe = verify_artifact_binding(recipe_ref, owner.artifact_roots).value
    frozen = {"run_id": "research-codex-unit-review-resume", "campaign_id": "unit-no-inference"}
    run = _Run.__new__(_Run)
    run.directory, run.run_id = tmp_path / "review-child", frozen["run_id"]
    run.manifest = {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {}}
    run._library, run.sources = loaded.library, None
    run.owner_producer_root = f.phases[0].root
    prefix = "editorial/zone-valley/"
    run.save(prefix + "guide-entries.json", owner_state(owner.entries))
    run.save(prefix + "guide-selection.json", owner.selection.model_dump(mode="json"))
    run.save(prefix + "guide-bound-prose-0.json", review.bound_prose.model_dump(mode="json"))
    artifacts = {"page": "guides/zone-valley/revision-0/page.json",
        "prepared_draft": "guides/zone-valley/revision-0/prepared-draft.json"}
    run.save(artifacts["page"], review.prepared_draft.page.model_dump(mode="json"))
    run.save(artifacts["prepared_draft"], review.prepared_draft.model_dump(mode="json"))
    path = persist_current_owner_inputs(run, owner, depiction_key="standing", authoring_artifacts=artifacts)
    original_state = (run.directory / path).read_bytes()
    state = GuideOwnerInputState.model_validate_json(original_state)
    assert recipe_ref in state.immutable_inputs
    assert review.protected_authoring.recipe.author_draft in state.immutable_inputs
    assert {artifacts["page"], artifacts["prepared_draft"], prefix + "guide-bound-prose-0.json"} <= {
        ref.path for ref in state.immutable_inputs}
    assert verify_artifact_binding(recipe_ref, owner.artifact_roots).value == original_recipe
    assert run.manifest["guide_owner_input_states"]["zone-valley"] == path
    assert persist_current_owner_inputs(run, owner, depiction_key="standing", authoring_artifacts=artifacts) == path
    assert (run.directory / path).read_bytes() == original_state
    with pytest.raises(ResearchRuntimeError, match="Saved artifact changed"):
        run.save(path, {"unqualified": "overwrite"})
