"""V3 adds reviewed authoring scope without changing old requests or budgets.

Existing fixtures isolate native/spending authentication; real owner, protected
manuscript and checkpoint seals, source bytes and admission validators execute.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_protected_manuscript_admission import admission_fixture
from test_guide_writing_checkpoint import fixture as writing_fixture

from pipeline.research.guide_authoring import WriterGap
from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideCorrectionRequestV3,
    GuideFailedAuthoringCandidateV1,
    parse_correction_request_json,
    supports_decision_context,
    validate_correction_request,
)
from pipeline.research.guide_correction_cycle import (
    _targeted_diagnostic_manuscript,
    qualify_accepted_entry_checkpoint,
    validate_checkpoint_advance_scope,
)
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction, monkeypatch, *, gap=True):
    import test_guide_protected_authoring as authored

    original = authored.draft_for
    if gap:
        def draft(*args, **kwargs):
            value = original(*args, **kwargs)
            value.writer_gaps = [WriterGap(key="opening-route", field_path="/story_invitations",
                explanation="The opening remains uncertain.", material=True, evidence_ids=[])]
            return value
        monkeypatch.setattr(authored, "draft_for", draft)
    prior, snapshot, roots, token, protected = admission_fixture(tmp_path, correction, monkeypatch)
    approval_dir = tmp_path / "approval"
    roots["approval"] = approval_dir
    approval = save_binding(approval_dir, "authorization.json", {
        "approved_plan_sha256": digest("Approved targeted implementation plan fixture"),
        "user_instruction": "Implement the reviewed plan with explicit owned warning-note edits.",
        "interpretation": "Implementation approval only; no content/release or new spending pool."}).model_copy(update={"root_id": "approval"})
    policy = {"prior_draft_sha256": digest(protected.raw_draft.model_dump(mode="json")),
        "parent_selection_sha256": digest(protected.selection.model_dump(mode="json")), "owner": prior.owner,
        "authoring_approval_raw_sha256": approval.raw_sha256,
        "card_permissions": [{"owner_key": "story-1", "collection": "story_invitations", "actions": ["added"]}],
        "gap_permissions": [{"prior_gap_key": "opening-route",
            "prior_gap_sha256": digest(protected.raw_draft.writer_gaps[0].model_dump(mode="json")),
            "question_key": "opening-route", "collection": "story_invitations", "allow_relocation": True}] if gap else []}
    request = GuideCorrectionRequestV3.model_validate_json(canonical_bytes({**prior.model_dump(mode="json"),
        "schema_version": "guide_correction_request.v3", "authoring_policy": policy,
        "authoring_approval": approval.model_dump(mode="json")}))
    return SimpleNamespace(prior=prior, request=request, snapshot=snapshot, roots=roots, token=token, protected=protected)


def admit(f, **kwargs):
    return validate_correction_request(f.request, roots=f.roots, snapshot=f.snapshot, now_unix=1000,
        authorized_continuation=f.token, protected_authoring=kwargs.get("protected", f.protected))


def test_v3_admission_binds_exact_old_manuscript_note_question_and_approval_without_writes(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    result = admit(f)
    assert result.request_sha256 == digest(f.request.model_dump(mode="json"))
    assert supports_decision_context(f.request) and supports_decision_context(f.prior)
    assert isinstance(parse_correction_request_json(f.request.model_dump_json()), GuideCorrectionRequestV3)
    assert f.request.failed_authoring_candidate is None
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


def test_historical_v1_v2_bytes_do_not_acquire_policy_defaults(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    for request in (correction[0], f.prior):
        before = canonical_bytes(request.model_dump(mode="json"))
        restored = parse_correction_request_json(before)
        assert canonical_bytes(restored.model_dump(mode="json")) == before
        assert not {"authoring_policy", "authoring_approval", "failed_authoring_candidate"} & restored.model_dump().keys()
    assert not supports_decision_context(correction[0])
    legacy = f.prior.model_dump(mode="json")
    legacy["authoring_policy"] = f.request.authoring_policy.model_dump(mode="json")
    with pytest.raises(ValueError):
        parse_correction_request_json(canonical_bytes(legacy))


@pytest.mark.parametrize("fault", ["draft", "selection", "owner_key", "collection", "old_card", "gap_hash",
                                   "question", "approval_hash", "approval_bytes", "no_protected", "missing_update_ids"])
def test_targeted_permissions_cannot_replace_protected_inputs_or_widen_owner_scope(tmp_path, correction, monkeypatch, fault):
    f = fixture(tmp_path, correction, monkeypatch)
    policy = f.request.authoring_policy.model_copy(deep=True)
    if fault == "draft":
        policy.prior_draft_sha256 = digest("foreign draft")
    elif fault == "selection":
        policy.parent_selection_sha256 = digest("foreign old selection")
    elif fault == "owner_key":
        policy.card_permissions[0].owner_key = "unapproved-owner"
    elif fault == "collection":
        policy.card_permissions[0].collection = "landmarks"
    elif fault == "old_card":
        policy.card_permissions[0].existing_card_ids = ["unrelated-card"]
    elif fault == "missing_update_ids":
        policy.card_permissions[0].actions = ["updated"]
        policy.card_permissions[0].allowed_authored_suffixes = ["title"]
    elif fault == "gap_hash":
        policy.gap_permissions[0].prior_gap_sha256 = digest("another old row")
    elif fault == "question":
        policy.gap_permissions[0].question_key = "foreign-question"
    elif fault == "approval_hash":
        policy.authoring_approval_raw_sha256 = digest("another approval")
    elif fault == "approval_bytes":
        (f.roots["approval"] / "authorization.json").write_text("{}")
    f.request = f.request.model_copy(update={"authoring_policy": policy})
    with pytest.raises(ValueError):
        admit(f, protected=None if fault == "no_protected" else f.protected)


@pytest.mark.parametrize("extra", ["remove", "material", "resolve"])
def test_policy_has_no_warning_removal_demotion_or_resolution_slot(tmp_path, correction, monkeypatch, extra):
    f = fixture(tmp_path, correction, monkeypatch)
    record = f.request.model_dump(mode="json")
    record["authoring_policy"]["gap_permissions"][0][extra] = True
    with pytest.raises(ValueError):
        parse_correction_request_json(canonical_bytes(record))


def test_checkpoint_policy_addition_keeps_all_old_factual_scope_and_question_bindings(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    checkpoint = f.token.work_checkpoint
    validate_checkpoint_advance_scope(f.prior, f.request, checkpoint)
    for changes in ({"affected_keys": (*f.request.affected_keys, "unapproved")},
                    {"preserved_records": ()}, {"question_revisions": {}},
                    {"allowed_mutations": ()}):
        with pytest.raises(CorrectionContractProblem):
            validate_checkpoint_advance_scope(f.prior, f.request.model_copy(update=changes), checkpoint)


def test_same_policy_reviewed_retry_can_drop_exact_candidate_selector_but_not_change_permissions(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    selected = f.request.model_copy(update={"failed_authoring_candidate": GuideFailedAuthoringCandidateV1(
        phase=f.protected.recipe.author_draft, operation_id="explicit-old-writer-operation", candidate_payload_sha256=digest("candidate"))})
    validate_checkpoint_advance_scope(selected, f.request, f.token.work_checkpoint)
    changed = f.request.authoring_policy.model_copy(update={"gap_permissions": []})
    with pytest.raises(CorrectionContractProblem, match="authoring_policy_changed"):
        validate_checkpoint_advance_scope(selected, f.request.model_copy(update={"authoring_policy": changed}), f.token.work_checkpoint)


def test_non_v3_request_cannot_downgrade_or_gain_targeted_policy_in_place(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    with pytest.raises(CorrectionContractProblem):
        validate_checkpoint_advance_scope(f.request, f.prior, f.token.work_checkpoint)


def test_explicit_failed_phase_binding_is_verified_without_inferencing_an_operation(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    candidate = GuideFailedAuthoringCandidateV1(phase=f.protected.recipe.author_draft,
        operation_id="exact-action-for-orchestration-to-authenticate", candidate_payload_sha256=digest("candidate"))
    f.request = f.request.model_copy(update={"failed_authoring_candidate": candidate})
    assert admit(f).request_sha256 == digest(f.request.model_dump(mode="json"))
    # Phase bytes are admission proof; matching native op/prefix/payload remains
    # the orchestration boundary and no equality/newest-file inference occurs.
    f.request = f.request.model_copy(update={"failed_authoring_candidate": candidate.model_copy(update={
        "phase": candidate.phase.model_copy(update={"path": "missing-phase.json"})})})
    with pytest.raises(CorrectionContractProblem, match="artifact_missing"):
        admit(f)


@pytest.mark.parametrize("fault", [None, "legacy", "complete", "active", "selection", "foreign_parent", "declaration"])
def test_only_qualified_v3_incomplete_writing_checkpoint_can_retain_diagnostic_files(tmp_path, correction, monkeypatch, fault):
    f = fixture(tmp_path / "request", correction, monkeypatch, gap=False)
    writing = writing_fixture(tmp_path / "writing", correction, monkeypatch)
    checkpoint = qualify_accepted_entry_checkpoint(writing.loaded)
    assert checkpoint.next_stage == "writing"
    request = f.request.model_copy(update={"parent_manifest": checkpoint.parent_manifest,
        "parent_run_id": checkpoint.parent_request.execution.child_run_id,
        "page_id": checkpoint.parent_request.page_id, "depiction_key": checkpoint.parent_request.depiction_key,
        "sources": checkpoint.source_bindings})
    runtime, report = {"state": "incomplete"}, {"complete": False}
    if fault == "legacy":
        request = f.prior
    elif fault == "complete":
        report["complete"] = True
    elif fault == "active":
        runtime["state"] = "researching"
    elif fault == "selection":
        checkpoint = replace(checkpoint, next_stage="selection")
    elif fault == "foreign_parent":
        request = request.model_copy(update={"parent_run_id": "foreign-parent"})
    elif fault == "declaration":
        checkpoint = SimpleNamespace(next_stage="writing")
    assert _targeted_diagnostic_manuscript(request, checkpoint, runtime=runtime, report=report) is (fault is None)
