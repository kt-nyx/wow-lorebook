"""Accepted planning binds current authoring meaning and actual delivery."""
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_authoring_owner_binding import qualified_arguments

from pipeline.research.guide_authoring import PlanProposal, finalize_guide_plan
from pipeline.research.guide_correction_contracts import GuideCorrectionInputRole
from pipeline.research.guide_owner_inputs import (
    _current_root,
    qualified_loaded_planning_inputs,
    verified_current_planning_inputs,
)
from pipeline.research.guide_workflow import guide_chapter_account_keys
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, monkeypatch):
    library, _, basis, selection, owner, extras = qualified_arguments(tmp_path / "sources")
    required, allowed = guide_chapter_account_keys(basis)
    original = next(iter(owner.source_records))
    proposal = PlanProposal.model_validate({"main_story": "The local institution and its defining concerns",
        "chapters": [{"id": "origins", "purpose": "Explain the local institution",
            "developments": ["The institution responds to the local concern"], "introductions": [],
            "transition_to_next": "Its work shapes the present", "account_keys": ["institution"], "evidence_ids": [original]},
            {"id": "present", "purpose": "Explain the present local situation",
             "developments": ["The local concern remains meaningful"], "introductions": [],
             "transition_to_next": None, "account_keys": [], "evidence_ids": [original]}], "unresolved_questions": []})
    plan = finalize_guide_plan(proposal, selection=selection, depiction_key="standing", library=library,
        offered_evidence_ids=set(owner.source_records), required_account_keys=required,
        allowed_account_keys=allowed)
    packet = {**extras, "brief": basis.brief.model_dump(mode="json"),
        "independent_boundary": basis.boundary.model_dump(mode="json"),
        "guide_selection": selection.model_dump(mode="json"), "depiction_key": "standing", "authoring_mode": plan.mode,
        "required_chapter_account_keys": sorted(required), "allowed_chapter_account_keys": sorted(allowed)}
    relative = "editorial/zone-valley/guide-plan-0.json"
    artifact = {"header": {"subject_id": "zone-valley"}, "payload": proposal.model_dump(mode="json")}
    phase = SimpleNamespace(path=relative, artifact_path=relative, artifact=artifact, payload=proposal, packet=packet,
        actual_originals=dict(owner.source_records))
    directory = tmp_path / "run"
    manifest = {"frozen": {"run_id": "research-codex-planning-unit"}, "artifacts": {}}

    def save(name, value):
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_bytes(value))
        manifest["artifacts"][name] = sha256(path.read_bytes()).hexdigest()

    save(relative, artifact)
    save("editorial/zone-valley/prepared-guide-plan.json", plan.model_dump(mode="json"))
    calls = []

    def authenticate(root, actual):
        calls.append((root.path, actual.path))
        assert actual is phase

    # Explicit preauthenticated unit seam. The real factories must invoke it
    # before issuing a seal; native request verification has separate fixtures.
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer", authenticate)
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", lambda *_args, **_kwargs: phase)
    run = SimpleNamespace(directory=directory, run_id="research-codex-planning-unit", manifest=manifest, library=library)
    return SimpleNamespace(run=run, owner=owner, basis=basis, selection=selection, proposal=proposal,
        plan=plan, phase=phase, calls=calls, save=save, required=required, allowed=allowed)


def token_for(f):
    return verified_current_planning_inputs(f.run, f.owner, f.phase, f.plan, basis=f.basis, depiction_key="standing")


def validate(f, token, **changes):
    token.validate(**{"basis": f.basis, "selection": f.selection, "depiction_key": "standing", "library": f.run.library,
        "required_account_keys": f.required, "allowed_account_keys": f.allowed, "mode": f.plan.mode, **changes})


def test_current_planner_is_authenticated_before_originals_and_plan_are_forwarded(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    token = token_for(f)
    validate(f, token)
    assert f.calls == [(f.run.directory, f.phase.path)]
    assert token.plan == f.plan and token.proposal == f.proposal
    assert token.owner_inputs.by_owner["planning"] == frozenset(f.phase.actual_originals)
    assert token.original_records == f.phase.actual_originals
    assert token.producer.raw_sha256 == f.run.manifest["artifacts"][f.phase.path]


@pytest.mark.parametrize("change", ["basis", "selection", "depiction", "mode", "accounts"])
def test_retained_plan_requires_current_authoring_context_not_only_internal_consistency(tmp_path, monkeypatch, change):
    f = fixture(tmp_path, monkeypatch)
    token = token_for(f)
    kwargs = {}
    if change == "basis":
        boundary = f.basis.boundary.model_copy(update={"entry_situation": "A different local opening"})
        kwargs["basis"] = replace(f.basis, boundary=boundary)
    elif change == "selection":
        kwargs["selection"] = f.selection.model_copy(update={"name": "A different selected subject"})
    elif change == "depiction":
        kwargs["depiction_key"] = "different-opening"
    elif change == "mode":
        kwargs["mode"] = "core_prose_diagnostic"
    else:
        kwargs["allowed_account_keys"] = {"institution", "new-unqualified-account"}
    with pytest.raises(ValueError, match="Current authoring context"):
        validate(f, token, **kwargs)


@pytest.mark.parametrize("change", ["foreign", "unread", "packet", "accounts", "prepared", "native"])
def test_factory_rejects_unverified_or_changed_planning_inputs(tmp_path, monkeypatch, change):
    f = fixture(tmp_path, monkeypatch)
    if change == "foreign":
        f.phase.artifact["header"]["subject_id"] = "another-guide"
    elif change == "unread":
        f.phase.actual_originals = {}
    elif change == "packet":
        f.phase.packet["brief"] = {"different": "unqualified meaning"}
    elif change == "accounts":
        f.phase.packet["allowed_chapter_account_keys"].append("new-account")
    elif change == "prepared":
        f.save("editorial/zone-valley/prepared-guide-plan.json", {**f.plan.model_dump(mode="json"), "gaps": ["changed"]})
    else:
        def reject(*_args):
            raise ValueError("Actual native producer failed authentication")
        monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer", reject)
    with pytest.raises(ValueError):
        token_for(f)


def test_plan_or_original_mutation_invalidates_seal(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    token = token_for(f)
    token.proposal.main_story = "An unapproved changed account"
    with pytest.raises(ValueError, match="planning input changed"):
        validate(f, token)
    assert digest(f.proposal.model_dump(mode="json")) != digest(token.proposal.model_dump(mode="json"))


def test_loaded_planner_uses_bound_native_role_and_rechecks_actual_delivery(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    root = _current_root(f.run)
    producer = root.read(f.phase.path, manifested=True, member="payload")[1]
    prepared = root.read("editorial/zone-valley/prepared-guide-plan.json", manifested=True)[1]
    monkeypatch.setattr("pipeline.research.guide_correction_inputs._Root", lambda *_args: root)
    loaded = SimpleNamespace(owner_inputs=f.owner, plan_proposal=f.proposal, prepared_plan=f.plan,
        artifact_roles=(GuideCorrectionInputRole(role="plan_proposal", artifacts=(producer,)),
            GuideCorrectionInputRole(role="prepared_plan", artifacts=(prepared,))),
        artifact_roots={root.root_id: root.path}, depiction_key="standing", library=f.run.library)
    token = qualified_loaded_planning_inputs(loaded)
    validate(f, token)
    assert len(f.calls) == 1 and token.producer.path == producer.path
    f.phase.actual_originals = {}
    with pytest.raises(ValueError, match="absent from its own delivery"):
        qualified_loaded_planning_inputs(loaded)


@pytest.mark.parametrize("delivered", [True, False])
def test_new_planner_capture_reaches_writer_only_through_actual_delivery(tmp_path, monkeypatch, delivered):
    from test_guide_quest_offers import retained_session

    from pipeline.research.captures import SourceIdentity
    from pipeline.research.guide_delivery import packet_original_records
    from pipeline.research.guide_owner_inputs import handoff_sources
    from pipeline.research.normalization import normalize_wikitext

    provider_calls = []
    session, _, _, _ = retained_session(tmp_path / "source-session", provider_calls)
    try:
        monkeypatch.setattr("test_guide_authoring_owner_binding.source", lambda _path: (session.library, []))
        f = fixture(tmp_path / "planner", monkeypatch)
        original_reader = session.library
        text = "The newly read original explains the local institution's connecting development."
        capture = normalize_wikitext(text, identity=SourceIdentity(wiki_id="warcraft-en", page_id=88,
            revision_id=99, canonical_title="Fresh Connection", canonical_url="https://warcraft.wiki.gg/wiki/Fresh_Connection"),
            raw_object_hash=session.store.put_raw(text.encode()))
        session.store.put_capture(capture)
        view = session.view.model_copy(update={"capture_digests": (*session.view.capture_digests, capture.digest)})
        session.store.put_view(view)
        session._extend(view)
        assert session.library is not original_reader and f.owner.library is original_reader
        f.run.library = session.library
        document = next(key for key, row in session.library.documents.items() if row["name"] == "Fresh Connection")
        originals = packet_original_records(session.library.read(document, max_chars=6000))
        assert originals and not originals.keys() & f.owner.authorized_original_ids
        f.proposal.chapters[0].evidence_ids.extend(originals)
        f.phase.artifact["payload"] = f.proposal.model_dump(mode="json")
        f.save(f.phase.path, f.phase.artifact)
        f.plan = finalize_guide_plan(f.proposal, selection=f.selection, depiction_key="standing", library=session.library,
            offered_evidence_ids=set(f.owner.source_records) | originals.keys(), required_account_keys=f.required,
            allowed_account_keys=f.allowed)
        f.save("editorial/zone-valley/prepared-guide-plan.json", f.plan.model_dump(mode="json"))
        if not delivered:
            with pytest.raises(ValueError, match="absent from its own delivery"):
                token_for(f)
        else:
            f.phase.actual_originals.update(originals)
            token = token_for(f)
            validate(f, token)
            packet = handoff_sources(token.owner_inputs, {}, set(originals), max_chars=40000, library=session.library)
            assert set(originals) <= packet_original_records(packet).keys()
            assert set(originals) <= token.owner_inputs.by_owner["planning"]
        assert provider_calls == []
    finally:
        session.close()
