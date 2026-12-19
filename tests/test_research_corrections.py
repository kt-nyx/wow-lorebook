"""Targeted corrections preserve unknowns and exact independent-frame sources."""

from copy import deepcopy

import pytest

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.corrections import (
    ResearchCorrectionPayload,
    boundary_receipt_current,
    make_boundary_receipt,
    validate_research_correction,
)
from pipeline.research.models import BoundaryCheckPayload, Finding, PageBriefPayload
from pipeline.research.normalization import normalize_html
from pipeline.research.runtime import digest


def brief():
    return PageBriefPayload.model_validate({
        "depiction": {"label": "The school", "representation": "The school", "local_situation": "Scholars remain confined.",
                      "status": "supported", "evidence_ids": ["e1"], "entry_basis": {
                          "representation_evidence_ids": ["e1"], "local_state_evidence_ids": ["e1"], "reason": "Opening source."},
                      "alternative_or_null": None},
        "accounts": [{"key": "school", "purpose": "Explain the confinement.", "premise": "Scholars remain confined.",
                      "stakes": "Their fate remains unresolved.", "scope": {"factions": [], "representation_refs": [], "qualification": None},
                      "evidence_ids": ["e1"], "constraint_keys": [], "preferred_slots": ["present"], "essential": True}],
        "constraints": [], "open_questions": [], "omissions": [],
    })


def finding(key="missing-cause", **changes):
    values = {"key": key, "code": "missing_cause", "severity": "material", "targets": [{"kind": "account", "key": "school", "field_or_null": None}],
              "evidence_ids": ["e1"], "explanation": "A cause needs investigation.", "requested_action": "retrieve", "next_question_or_null": "Why are they confined?"}
    values.update(changes)
    return Finding.model_validate(values)


def question(key, *, material=True, **changes):
    values = {"key": key, "question": "What precise date?", "affected_keys": ["school"], "material": material,
              "next_discriminating_source_or_null": None, "status": "open", "evidence_ids": [], "resolution_or_null": None}
    values.update(changes)
    return values


def correction(**changes):
    values = {"brief": brief().model_dump(mode="json"), "frame_relation": "compatible", "reason": "The local opening is unchanged.",
              "question_dispositions": [], "finding_dispositions": [{"finding_key": "missing-cause", "action": "supported",
              "evidence_ids": ["e1"], "reason": "The original source supplies the missing cause.", "residual_question_key_or_null": None}]}
    values.update(changes)
    return ResearchCorrectionPayload.model_validate(values)


def test_correction_disposes_exact_material_actionable_findings_and_original_evidence():
    findings = [finding(), finding("minor", severity="minor"), finding("informational", requested_action="none")]
    validate_research_correction(correction(), brief(), findings, {"e1"})
    with pytest.raises(ValueError, match="exact key"):
        validate_research_correction(correction(finding_dispositions=[]), brief(), findings, {"e1"})
    with pytest.raises(ValueError, match="Unknown evidence"):
        validate_research_correction(correction(), brief(), findings, set())


@pytest.mark.parametrize("action,material", [("narrowed", False), ("omitted", False), ("unresolved", True)])
def test_precision_and_unresolved_findings_keep_honest_residual_questions(action, material):
    new_brief = brief().model_dump(mode="json")
    new_brief["open_questions"] = [question("remaining-date", material=material)]
    disposition = {"finding_key": "missing-cause", "action": action, "evidence_ids": ["e1"],
                   "reason": "Retain the supported broad account without inventing the precise date.", "residual_question_key_or_null": "remaining-date"}
    repaired = correction(brief=new_brief, finding_dispositions=[disposition])
    validate_research_correction(repaired, brief(), [finding()], {"e1"})
    stamped = deepcopy(new_brief)
    stamped["open_questions"][0].update(status="resolved", resolution_or_null="A guessed date", evidence_ids=["e1"])
    with pytest.raises(ValueError, match="explicitly unanswered"):
        validate_research_correction(correction(brief=stamped, finding_dispositions=[disposition]), brief(), [finding()], {"e1"})
    empty = brief().model_dump(mode="json")
    with pytest.raises(ValueError, match="explicitly unanswered"):
        validate_research_correction(correction(brief=empty, finding_dispositions=[disposition]), brief(), [finding()], {"e1"})


def test_unresolved_prior_question_cannot_disappear_during_research_correction():
    values = brief().model_dump(mode="json")
    values["open_questions"] = [question("prior-date")]
    prior = PageBriefPayload.model_validate(values)
    with pytest.raises(ValueError, match="every prior material"):
        validate_research_correction(correction(), prior, [finding()], {"e1"})


def reader(tmp_path):
    store = CaptureStore(tmp_path)
    identity = SourceIdentity(wiki_id="warcraft-en", page_id=80, revision_id=11, canonical_title="The School",
                              canonical_url="https://warcraft.wiki.gg/wiki/The_School")
    text = '<div data-edition="Retail"><h2>History</h2><p>Scholars remain confined.</p></div>'
    raw = store.put_raw(text.encode())
    capture = normalize_html(text, identity=identity, raw_object_hash=raw)
    store.put_capture(capture)
    view = SourceView(capture_digests=(capture.digest,))
    library = CaptureLibrary(store, view)
    doc = next(iter(library.documents))
    original = library.read(doc)["units"][0]
    context = library.read_context(original["context_handles"][0])["units"][0]
    boundary = BoundaryCheckPayload.model_validate({"entry_situation": "Scholars remain confined.",
        "entry_basis_evidence_ids": [original["evidence_id"], context["evidence_id"]],
        "constraints": [], "safe_material_to_retain": [], "open_questions": [], "findings": [], "disposition": "pass"})
    return library, capture, boundary


def test_boundary_receipt_survives_unrelated_append_and_reopened_handles(tmp_path):
    library, capture, boundary = reader(tmp_path)
    receipt = make_boundary_receipt(boundary, library, {"policy": "one"})
    assert boundary_receipt_current(receipt, boundary, library, {"policy": "one"})
    other = capture.model_copy(update={"identity": capture.identity.model_copy(update={"page_id": 81, "canonical_title": "Another place"})})
    library.store.put_capture(other)
    extended = CaptureLibrary(library.store, SourceView(capture_digests=(capture.digest, other.digest)))
    assert extended._records == {}  # Old global-view evidence handles are absent.
    assert boundary_receipt_current(receipt, boundary, extended, {"policy": "one"})
    assert not boundary_receipt_current(receipt, boundary, extended, {"policy": "changed"})
    changed = boundary.model_copy(update={"entry_situation": "A different local opening."})
    assert not boundary_receipt_current(receipt, changed, extended, {"policy": "one"})
    removed = CaptureLibrary(library.store, SourceView(capture_digests=(other.digest,)))
    assert not boundary_receipt_current(receipt, boundary, removed, {"policy": "one"})


def test_boundary_dependencies_verify_context_bytes_excerpt_and_retained_capture(tmp_path):
    library, capture, boundary = reader(tmp_path)
    receipt = make_boundary_receipt(boundary, library, "policy")
    reopened = CaptureLibrary(library.store, library.source_view)
    context = next(dep for dep in receipt.dependencies if dep.context_handle)
    reopened._contexts[context.context_handle]["text"] = "Different edition"
    assert not boundary_receipt_current(receipt, boundary, reopened, "policy")
    reopened = CaptureLibrary(library.store, library.source_view)
    pointer = next(dep for dep in receipt.dependencies if dep.pointer is not None)
    bad = receipt.model_copy(update={"dependencies": [dep.model_copy(update={"excerpt_digest": digest("not the original")})
                                                       if dep == pointer else dep for dep in receipt.dependencies]})
    assert not boundary_receipt_current(bad, boundary, reopened, "policy")
    raw_path = library.store._path("raw", capture.raw_object_refs[0], ".bin")
    raw_path.write_bytes(b"changed outside the immutable store")
    assert not boundary_receipt_current(receipt, boundary, reopened, "policy")
