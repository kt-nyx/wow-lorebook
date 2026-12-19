"""Current manuscript qualification preserves exact sources across lawful growth.

The existing parent fixture labels its synthetic native-authentication seam.
Current source checks, packet/audit validation, working compilation and seals
remain real. Actual native prefix closure is a later integration gate.
"""
from __future__ import annotations

import pytest
from test_guide_protected_authoring import authored_parent

from pipeline.research import guide_owner_inputs as owners
from pipeline.research.guide_authoring_artifacts import save_record


def test_recorded_birth_profile_survives_current_verifier_profile_change(tmp_path, monkeypatch):
    f = authored_parent(tmp_path, monkeypatch)
    protected, _, _ = owners.qualified_protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
    assert protected is not None
    first_profile, first_hash = "research_active_code.v2", "a" * 64
    monkeypatch.setattr(owners, "_current_manuscript_verifier_profile", lambda: (first_profile, first_hash))
    first = owners.qualify_current_manuscript(protected, library=f.loaded.library,
        code_profile=first_profile, code_sha256=first_hash)
    reference = save_record(f.f.run, first.record, category="historical-catalog-qualifications", page_id="zone-valley")
    current_profile, current_hash = "research_active_code.v2", "b" * 64
    monkeypatch.setattr(owners, "_current_manuscript_verifier_profile", lambda: (current_profile, current_hash))
    replayed = owners.qualify_current_manuscript(protected, library=f.loaded.library,
        code_profile=current_profile, code_sha256=current_hash, recorded_qualification=reference)
    replayed.validate(library=f.loaded.library)
    assert replayed.record == first.record
    assert replayed.record.original_qualification_code_sha256 == first_hash
    assert replayed.verifier_code_sha256 == current_hash
    assert replayed.working_bound == first.working_bound and replayed.working_prepared == first.working_prepared
    # The old ephemeral capability cannot masquerade as checked by the new code.
    with pytest.raises(ValueError, match="verifier profile changed"):
        first.validate(library=f.loaded.library)


def grow_reader(library):
    """Use the real source-session replacement path, with local captured bytes."""
    from pipeline.research.captures import SourceIdentity
    from pipeline.research.normalization import normalize_html
    from pipeline.research.tools import SourceSession

    session = SourceSession(library.store.root.parent, base_view=library.source_view,
        bindings=library.manifest()["bindings"], live=False, guide_v2=True)
    session.library = library  # this is the role's already-issued reader state
    raw = b"<p>An unrelated observatory overlooks a distant mountain.</p>"
    capture = normalize_html(raw, identity=SourceIdentity(wiki_id="warcraft_wiki_en", page_id=9999,
        revision_id=99, canonical_title="Unrelated Observatory",
        canonical_url="https://warcraft.wiki.gg/wiki/Unrelated_Observatory"),
        raw_object_hash=session.store.put_raw(raw))
    session.store.put_capture(capture)
    view = session.view.model_copy(update={"capture_digests": (*session.view.capture_digests, capture.digest)})
    session.store.put_view(view)
    session._extend(view)
    assert session.library is not library and session.library.view_digest != library.view_digest
    return session


def test_reader_growth_preserves_retained_authority_and_recorded_cold_proof(tmp_path, monkeypatch):
    f = authored_parent(tmp_path, monkeypatch)
    protected, _, qualification = owners.qualified_protected_authoring_inputs(
        f.loaded, owner=f.owner, phases=f.phases)
    reference = save_record(f.f.run, qualification.record,
        category="historical-catalog-qualifications", page_id="zone-valley")
    old_record = qualification.record.model_dump(mode="json")
    session = grow_reader(f.loaded.library)
    try:
        qualification.validate(library=session.library)
        replayed = owners.qualify_current_manuscript(protected, library=session.library,
            code_profile=qualification.verifier_code_profile, code_sha256=qualification.verifier_code_sha256,
            recorded_qualification=reference)
        replayed.validate(library=session.library)
        assert replayed.record.model_dump(mode="json") == old_record
        assert replayed.working_bound == qualification.working_bound
        assert replayed.working_prepared == qualification.working_prepared
        assert replayed.record.original_qualification_reader_view_sha256 != session.library.view_digest
        assert replayed.record.source_closure_evidence_ids == sorted(protected.bound_prose.offered_evidence_ids)
    finally:
        session.close()


@pytest.mark.parametrize("fault", ["text", "pointer", "alias"])
def test_reader_growth_cannot_mask_changed_or_missing_retained_dependencies(tmp_path, monkeypatch, fault):
    f = authored_parent(tmp_path, monkeypatch)
    protected, _, qualification = owners.qualified_protected_authoring_inputs(
        f.loaded, owner=f.owner, phases=f.phases)
    reference = save_record(f.f.run, qualification.record,
        category="historical-catalog-qualifications", page_id="zone-valley")
    session = grow_reader(f.loaded.library)
    try:
        key = qualification.record.source_closure_evidence_ids[0]
        if fault == "text":
            session.library._records[key]["text"] += " Altered original."
        elif fault == "pointer":
            pointer = session.library._records[key]["pointer"]
            session.library._records[key]["pointer"] = pointer.model_copy(update={"excerpt_hash": "sha256:" + "0" * 64})
        else:
            del session.library._records[key]
        with pytest.raises(ValueError):
            qualification.validate(library=session.library)
        with pytest.raises(ValueError):
            owners.qualify_current_manuscript(protected, library=session.library,
                code_profile=qualification.verifier_code_profile, code_sha256=qualification.verifier_code_sha256,
                recorded_qualification=reference)
    finally:
        session.close()


@pytest.mark.parametrize("fault", [None, "brief", "selection", "plan"])
def test_pending_native_manuscript_requires_its_exact_original_writer_context(tmp_path, monkeypatch, fault):
    import json

    from pipeline.research.runtime import canonical_bytes

    f = authored_parent(tmp_path, monkeypatch, pending=True)
    assert f.loaded.prepared_draft.status == "links_pending"
    assert f.loaded.prepared_draft.link_assembly is None
    if fault is not None:
        wire = json.loads(f.writer.history[0]["content"])
        if fault == "brief":
            wire["brief"] = {"unqualified": "different assignment"}
        elif fault == "selection":
            wire["guide_selection"]["name"] = "A different selected subject"
        else:
            wire["prepared_plan"]["plan_sha256"] = "f" * 64
        f.writer.history[0]["content"] = canonical_bytes(wire).decode()
        with pytest.raises(ValueError, match="wire packet differs"):
            owners.qualified_protected_authoring_inputs(f.loaded, owner=f.owner, phases=f.phases)
    else:
        protected, owner, qualification = owners.qualified_protected_authoring_inputs(
            f.loaded, owner=f.owner, phases=f.phases)
        protected.validate(library=f.loaded.library)
        owner.validate()
        assert protected.prepared_draft == f.loaded.prepared_draft
        assert qualification is None  # no invented accepted effective link set
