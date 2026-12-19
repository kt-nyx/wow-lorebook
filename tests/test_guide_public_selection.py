"""New public obligations replace editorial maxima without replacing authority."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_cast import setup as cast_setup
from test_guide_entries import basis_for
from test_guide_question_scope import research as scoped_research
from test_guide_question_scope import scoped_boundary

from pipeline.research.guide_public_selection import (
    COMBINED_PUBLIC_CONTRACT_INSTRUCTION,
    FunctionalPublicObligation,
    GuidePublicSelection,
    PublicSelectionAssessment,
    PublicSelectionProposal,
    build_public_selection_assignment,
    effective_public_obligations,
    freeze_public_selection,
    run_public_selection,
    validate_public_selection_assessment,
)
from pipeline.research.models import BoundaryCheckPayload, PageBriefPayload, Question
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest


def inputs(tmp_path):
    _, options = cast_setup(tmp_path, 1, first_presence=(
        "<p>Guard 1 is an ally at the gate of Observed Citadel. The quarry's closure displaced its masons, "
        "who founded the citadel's stone guild. The guild remains the citadel's principal institution. "
        "A mason once repaired a bell by replacing three pins. This repair was unrelated to the quarry's closure. "
        "The upper sanctuary admits only members of the guild. At dawn its existing guardian spirit "
        "becomes perceptible through the enchanted bell.</p>"))
    library = options["library"]
    basis = basis_for(library, PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley"))
    eid = next(iter(basis.offered_evidence_ids))
    brief = basis.brief.model_dump(mode="json")
    brief["depiction"]["local_situation"] = basis.boundary.entry_situation
    prototype = brief["accounts"][0]
    brief["accounts"] = [
        {**deepcopy(prototype), "key": "guild-origin", "purpose": "The quarry closure led displaced masons to found the guild.",
         "premise": "The guild's origin explains why this place endures.", "preferred_slots": []},
        {**deepcopy(prototype), "key": "bell-repair", "purpose": "Three replacement pins repaired a bell.",
         "premise": "A supporting technical anecdote.", "preferred_slots": ["history"]},
        {**deepcopy(prototype), "key": "guild-current", "purpose": "The guild is still the principal institution.",
         "preferred_slots": ["identity"],
         "scope": {"factions": [], "representation_refs": [], "qualification": "Within the citadel"}},
    ]
    brief["constraints"] = [{"key": "separate-events", "subject": "bell-repair",
        "scope": {"factions": [], "representation_refs": [], "qualification": None},
        "disposition": "context_only", "text": "Do not present the bell repair as the cause of the quarry closure.",
        "material": True, "evidence_ids": [eid], "reason": "The originals explicitly distinguish the events."}]
    boundary = basis.boundary.model_dump(mode="json")
    boundary["constraints"] = deepcopy(brief["constraints"])
    boundary["safe_material_to_retain"] = [
        {"key": "guild-basis", "kind": "public_history", "essential": True,
         "statement": "The displaced masons founded the guild, alongside an illustrative bell repair.",
         "evidence_ids": [eid], "reason": "Legacy research combined origin and supporting detail."},
        {"key": "sanctuary-access", "kind": "entry_condition", "essential": True,
         "statement": "The upper sanctuary admits only guild members.", "evidence_ids": [eid],
         "reason": "Actual original-backed access requirement."},
    ]
    brief = PageBriefPayload.model_validate(brief)
    basis = replace(basis, brief=brief, boundary=BoundaryCheckPayload.model_validate(boundary),
        research=basis.research.model_copy(update={"brief": brief}, deep=True))
    functional = [FunctionalPublicObligation(key="guardian", kind="current_cast", section="characters",
        statement="Retain the current guardian and its initial ally relationship.", evidence_ids=[eid]),
        FunctionalPublicObligation(key="parent-zone", kind="navigation", section="identity",
        statement="Retain configured parent zone destination zone-valley.", evidence_ids=[])]
    assignment = build_public_selection_assignment(basis, library=library, source_owner_sha256="a" * 64,
        entry_owner_sha256="b" * 64, functional_obligations=functional)
    return SimpleNamespace(basis=basis, library=library, assignment=assignment, eid=eid, functional=functional)


def proposal_for(f, *, omit_cause=False):
    rows = []
    for obligation in f.assignment.obligations:
        private = obligation.source_key == "bell-repair" or (omit_cause and obligation.source_key == "guild-origin")
        section = "identity" if obligation.source_key == "guild-current" else "present" if obligation.authority == "source" else "history"
        statement = ("The quarry closure displaced the masons who founded the guild."
            if obligation.source_key == "guild-basis" else obligation.minimum_meaning)
        rows.append({"obligation_id": obligation.obligation_id, "decision": "private" if private else "narrow",
            "public_meaning": None if private else {"statement": statement, "section": section,
                "necessary_context": [], "qualifications": list(obligation.required_qualifications), "evidence_ids": [f.eid]},
            "evidence_ids": [f.eid], "reason": "Retain the defining causal meaning; the supporting repair stays in research."})
        if obligation.authority == "source":
            rows[-1]["decision"] = "retain"
    return PublicSelectionProposal.model_validate({"decisions": rows})


def assessment_for(f, proposal, *, rejected=()):
    return PublicSelectionAssessment.model_validate({"proposal_sha256": digest(proposal.model_dump(mode="json")),
        "decisions": [{"obligation_id": row.obligation_id, "source_supported": True, "opening_safe": True,
            "necessary_meaning_preserved": row.obligation_id not in rejected, "context_and_qualification_preserved": True,
            "evidence_ids": [f.eid], "reason": "Independently checked against the original causal account."}
            for row in proposal.decisions], "no_missing_important_meaning": not rejected,
        "source_authorities_compatible": True,
        "findings": ["A necessary causal meaning is missing."] if rejected else [],
        "evidence_ids": [f.eid], "disposition": "revise" if rejected else "pass"})


def frozen(f, proposal=None, assessment=None):
    proposal = proposal or proposal_for(f)
    assessment = assessment or assessment_for(f, proposal)
    originals = {row["evidence_id"]: row for row in f.assignment.source_records}
    values = dict(assignment=f.assignment, library=f.library, proposer_originals=originals, assessor_originals=originals)
    selected = freeze_public_selection(proposal, assessment, **values)
    return selected, effective_public_obligations(selected, **values), values


def test_optional_research_stays_private_without_legacy_maximum_shadow(tmp_path):
    f = inputs(tmp_path)
    original_brief = f.basis.brief.model_dump(mode="json")
    original_boundary = f.basis.boundary.model_dump(mode="json")
    selected, effective, _ = frozen(f)
    assert f.basis.brief.accounts[1].essential
    assert effective.history_account_keys == {"guild-origin", "guild-basis"}
    assert "bell-repair" not in effective.allowed_account_keys
    assert "guild-current" not in effective.history_account_keys
    assert effective.required_for_section("identity")[0].public_meaning.qualifications == ["Within the citadel"]
    assert {item.key for item in effective.public_brief.accounts} == {"guild-origin", "guild-current"}
    assert "bell repair" not in effective.public_boundary.safe_material_to_retain[0].statement
    assert len(effective.superseded_obligation_ids) == len(f.assignment.obligations)
    assert selected.independent_assessment.disposition == "pass" and not effective.blockers
    assert f.basis.brief.model_dump(mode="json") == original_brief
    assert f.basis.boundary.model_dump(mode="json") == original_boundary


def test_negative_accuracy_constraint_survives_omission_of_its_optional_episode(tmp_path):
    f = inputs(tmp_path)
    _, effective, _ = frozen(f)
    assert not any(row.obligation_id == "account:bell-repair" for row in effective.meanings)
    assert effective.public_brief.constraints == f.basis.brief.constraints
    assert effective.public_boundary.constraints == f.basis.boundary.constraints
    assert all("Do not present" in row.text for row in effective.source_constraints)
    assert effective.functional_obligations == tuple(f.functional)


def test_independent_check_rejects_omission_of_a_genuinely_needed_cause(tmp_path):
    f = inputs(tmp_path)
    proposal = proposal_for(f, omit_cause=True)
    check = assessment_for(f, proposal, rejected=["account:guild-origin"])
    with pytest.raises(ValueError, match="no independent acceptance"):
        frozen(f, proposal, check)
    check.disposition = "pass"
    with pytest.raises(ValueError, match="missing meaning"):
        validate_public_selection_assessment(check, proposal=proposal, assignment=f.assignment,
            offered_evidence_ids={f.eid})


def test_positive_qualified_claim_cannot_keep_claim_while_dropping_qualification(tmp_path):
    f = inputs(tmp_path)
    proposal = proposal_for(f)
    proposal.decisions[2].public_meaning.qualifications = []
    with pytest.raises(ValueError, match="keep its source qualification"):
        frozen(f, proposal)


@pytest.mark.parametrize("change", ["omitted", "paraphrased", "moved_to_context"])
def test_qualification_repair_identifies_exact_obligation_field_and_missing_text(tmp_path, change):
    f = inputs(tmp_path)
    proposal = proposal_for(f)
    row = next(row for row in proposal.decisions if row.obligation_id == "account:guild-current")
    row.public_meaning.qualifications = ["Inside the citadel"] if change == "paraphrased" else []
    if change == "moved_to_context":
        row.public_meaning.necessary_context = ["Within the citadel"]
    with pytest.raises(ValueError) as failure:
        frozen(f, proposal)
    message = str(failure.value)
    assert "account:guild-current" in message
    assert "public_meaning.qualifications" in message
    assert "Copy each missing required_qualifications string exactly" in message
    assert repr("Within the citadel") in message
    assert "source-owner correction" in message


def test_source_authority_semantic_paraphrase_requires_exact_statement_copy(tmp_path):
    f = inputs(tmp_path)
    proposal = proposal_for(f)
    row = next(row for row in proposal.decisions if row.obligation_id == "safe_material:sanctuary-access")
    row.public_meaning.statement = "Only guild members may enter the upper sanctuary."
    with pytest.raises(ValueError) as failure:
        frozen(f, proposal)
    message = str(failure.value)
    assert "safe_material:sanctuary-access" in message
    assert "public_meaning.statement" in message
    assert "decision='retain'" in message
    assert "copy minimum_meaning exactly" in message
    assert repr("The upper sanctuary admits only guild members.") in message
    assert "source-owner correction" in message
    # Correcting the protocol leaves editorial context free to explain the claim.
    row.public_meaning.statement = "The upper sanctuary admits only guild members."
    row.public_meaning.necessary_context = ["Membership is the condition for entry."]
    row.reason = "Keep the established access condition distinct from optional background."
    frozen(f, proposal)


def test_mixed_source_constraint_returns_to_owner_instead_of_downstream_waiver(tmp_path):
    f = inputs(tmp_path)
    original = f.basis.boundary.constraints[0].model_dump(mode="json")
    proposal = proposal_for(f)
    assessment = assessment_for(f, proposal)
    assessment.source_authorities_compatible = False
    assessment.disposition = "revise"
    assessment.findings = ["Source owner must separate the accuracy restriction from an optional affirmative demand."]
    with pytest.raises(ValueError, match="no independent acceptance"):
        frozen(f, proposal, assessment)
    assert f.basis.boundary.constraints[0].model_dump(mode="json") == original


@pytest.mark.parametrize("change", ["omit", "rewrite", "narrow"])
def test_physical_access_authority_cannot_be_waived_by_editorial_owner(tmp_path, change):
    f = inputs(tmp_path)
    proposal = proposal_for(f)
    row = next(row for row in proposal.decisions if row.obligation_id == "safe_material:sanctuary-access")
    if change == "omit":
        row.decision, row.public_meaning = "private", None
    elif change == "rewrite":
        row.public_meaning.statement = "Everyone may enter freely."
    else:
        row.decision = "narrow"
    with pytest.raises(ValueError, match="source/access authority"):
        frozen(f, proposal)


@pytest.mark.parametrize("change", ["unread", "tampered_text", "stale_proposal", "body_writer_edit", "owner", "opening", "functional"])
def test_unread_tampered_and_stale_acceptance_cannot_authorize_a_changed_claim(tmp_path, change):
    f = inputs(tmp_path)
    selected, _, values = frozen(f)
    if change == "unread":
        values["assessor_originals"] = {}
    elif change == "tampered_text":
        values["assessor_originals"] = deepcopy(values["assessor_originals"])
        values["assessor_originals"][f.eid]["text"] = "A forged original."
    elif change == "stale_proposal":
        selected.independent_assessment.proposal_sha256 = "c" * 64
    elif change == "body_writer_edit":
        selected.proposal.decisions[0].public_meaning.statement = "The masons arrived for an invented reason."
    else:
        assignment = f.assignment.model_copy(deep=True)
        field = {"owner": "source_owner_sha256", "opening": "checked_opening_sha256",
            "functional": "functional_obligations_sha256"}[change]
        setattr(assignment.envelope, field, "d" * 64)
        values["assignment"] = assignment
    with pytest.raises(ValueError):
        effective_public_obligations(selected, **values)


@pytest.mark.parametrize("owner", ["basis", "entries"])
def test_unknown_remains_original_owner_dependency_and_cannot_be_resolved_by_selection(tmp_path, owner):
    f = inputs(tmp_path)
    question = Question(key="cause-precision", question="Which faction authorized the quarry closure?",
        affected_keys=["guild-origin"], material=True, next_discriminating_source_or_null=None,
        status="open", evidence_ids=[f.eid], resolution_or_null=None)
    brief = f.basis.brief.model_copy(update={"open_questions": [question]}, deep=True)
    research = f.basis.research.model_dump(mode="json")
    research.update(brief=brief.model_dump(mode="json"), question_routes=[{"question_key": question.key, "phase": owner}])
    f.basis = replace(f.basis, brief=brief, research=type(f.basis.research).model_validate(research))
    f.assignment = build_public_selection_assignment(f.basis, library=f.library,
        source_owner_sha256="a" * 64, entry_owner_sha256="b" * 64, functional_obligations=f.functional)
    _, effective, _ = frozen(f)
    assert effective.remaining_dependencies[0].owner == owner
    assert effective.remaining_dependencies[0].question == question
    assert effective.public_brief.open_questions == [question]
    assert effective.blockers == (f"Unresolved {owner} question: cause-precision",)


def test_prior_source_scope_remains_effective_without_reclassifying_original_unknown(tmp_path):
    f = inputs(tmp_path)
    research = scoped_research(f.eid)
    boundary = scoped_boundary(research, f.eid)
    research.brief.depiction.local_situation = boundary.entry_situation
    research.brief.constraints = [row.model_copy(deep=True) for row in boundary.constraints]
    f.basis = replace(f.basis, brief=research.brief, boundary=boundary, research=research)
    f.assignment = build_public_selection_assignment(f.basis, library=f.library,
        source_owner_sha256="a" * 64, entry_owner_sha256="b" * 64)
    _, effective, _ = frozen(f)
    assert not effective.remaining_dependencies and not effective.remaining_omissions
    assert not effective.public_brief.open_questions and not effective.public_brief.omissions
    assert f.assignment.original_brief.open_questions[0].status == "open"
    assert f.assignment.original_brief.open_questions[0].material
    assert f.assignment.original_brief.omissions[0].essential
    safe = next(row for row in f.assignment.obligations if row.source_key == "standing-purpose")
    assert safe.authority == "source"
    assert effective.public_boundary.constraints == boundary.constraints


def test_bounded_phases_are_independent_and_use_actual_original_delivery(tmp_path):
    f = inputs(tmp_path)
    proposal = proposal_for(f)
    check = assessment_for(f, proposal)
    calls, saved = [], {}

    class Runner:
        library = f.library

        def phase(self, page, name, role, model, instruction, packet, **kwargs):
            calls.append((name, role, packet, kwargs))
            assert kwargs["max_turns"] == 2 and kwargs["source_tools"] is False
            assert not {"prior_history", "completed_artifact"} & kwargs.keys()
            originals = {row["evidence_id"]: row for row in packet["source_records"]}
            if len(calls) == 1:
                assert "copy each supplied\nrequired_qualifications string exactly" in instruction
                assert "public_meaning.qualifications" in instruction
                assert "public_meaning.statement\nmust copy minimum_meaning exactly" in instruction
                assert "Editorial-authority statements may still be narrowed" in instruction
                assert "request a source-owner correction" in instruction
            else:
                assert COMBINED_PUBLIC_CONTRACT_INSTRUCTION in instruction
                assert packet["functional_obligations"] == [row.model_dump(mode="json") for row in f.functional]
            payload = proposal if len(calls) == 1 else check
            kwargs["semantic_validator"](payload, set(originals))
            return SimpleNamespace(payload=payload, actual_originals=originals)

        def save(self, path, value):
            saved[path] = value

    selected, effective, prefix = run_public_selection(Runner(), assignment=f.assignment)
    assert prefix == "guide-public-selection"
    assert len(calls) == 2 and calls[0][1] != calls[1][1]
    assert "proposal" not in calls[0][2] and calls[1][2]["proposal"] == proposal.model_dump(mode="json")
    assert GuidePublicSelection.model_validate(next(iter(saved.values()))) == selected
    assert effective.history_account_keys == {"guild-origin", "guild-basis"}
    assert effective.functional_obligations == tuple(f.functional)


class ReviewSequence:
    def __init__(self, fixture, outcomes):
        self.fixture = fixture
        self.library = fixture.library
        self.outcomes = iter(outcomes)
        self.calls = []
        self.saved = {}

    def phase(self, page, name, role, model, instruction, packet, **kwargs):
        self.calls.append((name, instruction, deepcopy(packet), kwargs))
        assert not {"prior_history", "completed_artifact"} & kwargs.keys()
        assert kwargs["source_tools"] is False
        originals = {row["evidence_id"]: row for row in packet["source_records"]}
        if model is PublicSelectionProposal:
            payload = proposal_for(self.fixture)
        else:
            proposal = PublicSelectionProposal.model_validate(packet["proposal"])
            payload = assessment_for(self.fixture, proposal)
            outcome = next(self.outcomes)
            if outcome != "pass":
                payload.disposition = "blocked" if outcome == "blocked" else "revise"
                payload.source_authorities_compatible = outcome != "incompatible"
                payload.no_missing_important_meaning = False
                payload.findings = ["A supported material qualification needs clarification."]
        kwargs["semantic_validator"](payload, set(originals))
        return SimpleNamespace(payload=payload, actual_originals=originals)

    def save(self, path, value):
        self.saved[path] = value


def test_semantic_revision_gets_one_fresh_pair_without_priming_independent_check(tmp_path):
    f = inputs(tmp_path)
    run = ReviewSequence(f, ["revise", "pass"])
    selected, _, prefix = run_public_selection(run, assignment=f.assignment)
    assert prefix == "guide-public-selection-revision-1"
    assert [row[0] for row in run.calls] == ["guide-public-selection", "guide-public-selection-check",
        "guide-public-selection-revision-1", "guide-public-selection-revision-1-check"]
    assignment = f.assignment.model_dump(mode="json")
    assert run.calls[0][2] == run.calls[2][2] == assignment
    assert "prior_assessment" in run.calls[2][1] and '"factual_authority": false' in run.calls[2][1]
    assert "prior_assessment" not in run.calls[3][1]
    assert run.calls[1][1] == run.calls[3][1]
    assert set(run.calls[3][2]) == {*assignment, "proposal", "proposal_sha256"}
    assert list(run.saved) == [f"editorial/{f.basis.metadata.id}/{prefix}-accepted.json"]
    assert selected.independent_assessment.disposition == "pass"


@pytest.mark.parametrize("outcomes,calls,message", [
    (["revise", "revise"], 4, "remains incomplete"),
    (["blocked"], 2, "source owner"),
    (["incompatible"], 2, "source owner"),
])
def test_nonpassing_review_never_freezes_or_refreshes_its_allowance(tmp_path, outcomes, calls, message):
    f = inputs(tmp_path)
    run = ReviewSequence(f, outcomes)
    with pytest.raises(ValueError, match=message):
        run_public_selection(run, assignment=f.assignment)
    assert len(run.calls) == calls and not run.saved


def test_qualified_prior_revision_consumes_first_pair_and_preserves_source_qualifications(tmp_path):
    f = inputs(tmp_path)
    proposal = proposal_for(f)
    assessment = assessment_for(f, proposal, rejected=["account:guild-origin"])
    run = ReviewSequence(f, ["pass"])
    selected, _, prefix = run_public_selection(run, assignment=f.assignment, initial_feedback=(proposal, assessment))
    assert len(run.calls) == 2 and prefix == "guide-public-selection-revision-1"
    assert run.calls[0][2] == f.assignment.model_dump(mode="json")
    meaning = next(row.public_meaning for row in selected.proposal.decisions if row.obligation_id == "account:guild-current")
    assert meaning.qualifications == ["Within the citadel"]
    run = ReviewSequence(f, [])
    with pytest.raises(ValueError, match="remains incomplete"):
        run_public_selection(run, assignment=f.assignment, initial_feedback=(proposal, assessment), max_pairs=1)
    assert not run.calls and not run.saved


def test_revision_cannot_drop_literal_source_qualification(tmp_path):
    f = inputs(tmp_path)

    class UnqualifiedRevision(ReviewSequence):
        def phase(self, *args, **kwargs):
            if args[1].endswith("revision-1"):
                value = proposal_for(f)
                next(row for row in value.decisions if row.obligation_id == "account:guild-current").public_meaning.qualifications = []
                kwargs["semantic_validator"](value, {f.eid})
            return super().phase(*args, **kwargs)

    run = UnqualifiedRevision(f, ["revise"])
    with pytest.raises(ValueError, match="keep its source qualification"):
        run_public_selection(run, assignment=f.assignment)
    assert len(run.calls) == 2 and not run.saved


def test_revise_without_actual_original_delivery_cannot_trigger_another_pair(tmp_path):
    f = inputs(tmp_path)

    class MissingDelivery(ReviewSequence):
        def phase(self, *args, **kwargs):
            result = super().phase(*args, **kwargs)
            if args[3] is PublicSelectionAssessment:
                result.actual_originals = {}
            return result

    run = MissingDelivery(f, ["revise"])
    with pytest.raises(ValueError, match="not actually delivered"):
        run_public_selection(run, assignment=f.assignment)
    assert len(run.calls) == 2 and not run.saved
