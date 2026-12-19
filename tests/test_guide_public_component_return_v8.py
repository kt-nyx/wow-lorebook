"""An explicit new public pair corrects only rejected meanings under the same assignment."""

import json
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_public_selection_revision_resume import RevisingCoverageRunner
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.research.runtime import canonical_bytes, digest


class PublicReturnRunner(StoryPrefixQualityRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal == "submit_public_selection":
            self.calls.append(terminal)
            value = deepcopy(self.prior)
            for row in value["decisions"]:
                if row["obligation_id"] in self.editable:
                    row["public_meaning"]["necessary_context"].append(
                        row["public_meaning"]["statement"]
                    )
            return dict(name=terminal, arguments=value)
        result = super().response(prompt)
        if terminal == "submit_public_selection_check" and getattr(self, "revise", False):
            result["arguments"].update(
                disposition="revise",
                no_missing_important_meaning=False,
                findings=["The owned meaning still needs clarification."],
            )
            for row in result["arguments"]["decisions"]:
                if row["obligation_id"] in self.editable:
                    row["necessary_meaning_preserved"] = False
        return result


@pytest.fixture(scope="module")
def public_return_parent(tmp_path_factory):
    from dataclasses import replace

    from pipeline.ai import codex_research_client
    from pipeline.ai.research_tokens import CodexTokenEstimate

    path = tmp_path_factory.mktemp("public-owned-parent")
    patch = pytest.MonkeyPatch()
    original_client = guide_catalog_fixture._client

    def counter(*a, **kw):
        old, ledger, fake = original_client(*a, **kw)
        return (
            codex_research_client.CodexResearchClient(
                ledger,
                executable=old.executable,
                model=old.model,
                reasoning_effort=old.reasoning_effort,
                timeout_seconds=old.timeout_seconds,
                runner=fake,
                input_counter=CodexTokenEstimate(old.model),
            ),
            ledger,
            fake,
        )

    class Rejected(RevisingCoverageRunner):
        def response(self, prompt):
            result = super().response(prompt)
            if result["name"] == "submit_public_selection_check":
                packet = json.loads(prompt["conversation"][0]["content"])
                ids = [
                    r["obligation_id"]
                    for r in packet["proposal"]["decisions"]
                    if r["public_meaning"] is not None
                ][:2]
                for row in result["arguments"]["decisions"]:
                    if row["obligation_id"] in ids:
                        row.update(source_supported=False, necessary_meaning_preserved=False)
            return result

    original = guide_catalog_fixture.run_guide_preview
    patch.setattr(guide_catalog_fixture, "_client", counter)
    patch.setattr(guide_catalog_fixture, "PairRunner", Rejected)
    patch.setattr(
        guide_catalog_fixture,
        "run_guide_preview",
        lambda *a, **kw: original(
            *a,
            **{
                **kw,
                "quality_contract": "guide_quality.v1",
                "config": replace(kw["config"], review_turns=24),
            },
        ),
    )
    try:
        parent = guide_catalog_fixture.complete_pair(path / "parent", patch)
        parent.ledger.close_run(parent.directory.name, "incomplete")
        assert not parent.report["complete"]
        yield parent
    finally:
        patch.undo()


def public_request(parent, tmp_path, monkeypatch, base):
    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import (
        ComponentWorkAuthorization,
        ComponentWorkReview,
        GuideCorrectionRequestV8,
        PublicSelectionPairPermission,
        PublicSelectionReturnScope,
        component_work_identity,
    )
    from pipeline.research.guide_correction_inputs import (
        load_parent_inputs,
        prewriting_public_reassessment_checkpoint,
    )
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_public_selection_io import (
        public_return_assignment_identity,
        public_return_scope_core,
    )

    loaded = load_parent_inputs(parent.directory, "zone-grove", seed_root=tmp_path / "prior")
    prior, assignment, _ = prewriting_public_reassessment_checkpoint(
        loaded, _allow_rejected_meanings=True
    )
    authdir = tmp_path / "current-work"

    def record(name, value):
        return save_binding(authdir, name, value).model_copy(update={"root_id": "current-work"})

    before = json.loads((parent.directory / prior.prior_proposal.path).read_bytes())["payload"]
    check = json.loads((parent.directory / prior.prior_assessment.path).read_bytes())["payload"]
    rejected = {
        r["obligation_id"]
        for r in check["decisions"]
        if not r["source_supported"] or not r["necessary_meaning_preserved"]
    }
    scope = PublicSelectionReturnScope(
        entries=loaded.owner_inputs.provenance.producers.entries,
        selection_proposal=loaded.owner_inputs.provenance.producers.selection_proposal,
        selection=loaded.owner_inputs.provenance.producers.selection,
        assignment=record("assignment.json", assignment.model_dump(mode="json")),
        assignment_identity_sha256=public_return_assignment_identity(assignment),
        prior_proposal=prior.prior_proposal,
        prior_assessment=prior.prior_assessment,
        editable_meaning_revisions={
            r["obligation_id"]: digest(r)
            for r in before["decisions"]
            if r["obligation_id"] in rejected
        },
        new_pair_permission=prior.prior_proposal,
    )
    grant = PublicSelectionPairPermission(
        page_id=loaded.page_id,
        scope_core_sha256=public_return_scope_core(scope),
        inherited_pairs=0,
        additional_pairs=1,
        authorizer_id="owner",
        reviewer_id="independent",
        implementer_id="implementer",
        reason="One explicitly new pair, correcting only rejected meanings under the unchanged assignment.",
    )
    scope = scope.model_copy(
        update={"new_pair_permission": record("new-pair.json", grant.model_dump(mode="json"))}
    )
    initial = json.loads(parent.ledger.path.read_bytes())
    snapshot = loaded.correction_snapshot(
        "public_selection",
        campaign_id=initial["campaign_id"],
        campaign_max_calls=initial["max_calls"],
        campaign_max_tokens=initial["max_tokens"],
        component_work_scope=scope,
    )
    runner = PublicReturnRunner()
    runner.prior = before
    runner.editable = rejected
    exe = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(exe.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=exe)
    client = codex_research_client.CodexResearchClient(
        parent.ledger,
        executable=exe,
        model=settings.model,
        reasoning_effort=settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model),
    )
    ledger = json.loads(parent.ledger.path.read_bytes())
    campaigns = tmp_path / "campaigns"
    campaigns.mkdir()
    campaign = campaigns / (ledger["campaign_id"] + ".json")
    campaign.write_bytes(parent.ledger.path.read_bytes())
    raw = base.model_dump(mode="json")
    raw.update(
        schema_version="guide_correction_request.v8",
        kind="public_selection_return",
        owner="public_selection",
        correction_ordinal=2,
        parent_run_id=loaded.parent_run_id,
        parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id,
        root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        page_id=loaded.page_id,
        depiction_key=loaded.depiction_key,
        parent_page_sha256=None,
        work_scope=scope.model_dump(mode="json"),
        affected_keys=[loaded.page_id],
        allowed_mutations=[dict(target_key=loaded.page_id, field_name="public_selection")],
        preserved_records=[
            dict(target_key=k, field_name=f, canonical_sha256=v)
            for (k, f), v in snapshot.record_hashes.items()
            if (k, f) != (loaded.page_id, "public_selection")
        ],
        inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles],
        sources=loaded.source_bindings.model_dump(mode="json"),
        question_revisions=dict(snapshot.question_revisions),
        work_authorization=scope.entries.model_dump(mode="json"),
        work_review=scope.entries.model_dump(mode="json"),
    )
    ids = sorted(snapshot.qualified_evidence_ids)
    originals = next(r.artifacts for r in loaded.artifact_roles if r.role == "original_evidence")
    raw["justification"].update(
        required_owner="public_selection",
        target_keys=[loaded.page_id],
        original_evidence_ids=ids,
        original_artifacts=[r.model_dump(mode="json") for r in originals],
    )
    raw["adjudication"].update(
        required_owner="public_selection",
        target_keys=[loaded.page_id],
        original_evidence_ids=ids,
        justification_sha256=digest(raw["justification"]),
        parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256,
        page_id=loaded.page_id,
        page_sha256=None,
        source_bindings_sha256=digest(raw["sources"]),
    )
    for key in ("justification", "adjudication"):
        raw[key + "_artifact"] = record(key + ".json", raw[key]).model_dump(mode="json")
    config = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"][
        "configuration"
    ]
    state = json.loads((parent.directory / "runtime-state.json").read_bytes())
    child = "research-codex-public-component"
    raw["execution"].update(
        child_run_id=child,
        output_path=str(tmp_path / child),
        campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"],
        campaign_max_tokens=ledger["max_tokens"],
        configuration=config,
        profile=execution_profile(client).model_dump(mode="json"),
        absolute_deadline_unix=state["deadline"],
    )
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    allocation = shared_original_correction_allocation(loaded.owner_inputs, provisional, campaign)
    raw["execution"]["configuration"].update(allocation["remaining"])
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    auth = ComponentWorkAuthorization(
        approval_id="public-return",
        authorizer_id="owner",
        implementer_id="implementer",
        page_id=loaded.page_id,
        parent_manifest=loaded.parent_manifest,
        work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(scope.model_dump(mode="json")),
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        allocation_manifest=loaded.parent_manifest,
        predecessor_execution_authority=loaded.parent_manifest,
        inherited_public_pairs_remaining=0,
        max_public_pairs=1,
        deadline=dict(kind="inherited", prior_deadline_unix=state["deadline"]),
        reason="One new independently reviewed pair without renewing the spent historical pairs.",
    )
    ref = record("work-authorization.json", auth.model_dump(mode="json"))
    review = ComponentWorkReview(
        reviewer_id="independent",
        implementer_id="implementer",
        authorization_raw_sha256=ref.raw_sha256,
        work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(scope.model_dump(mode="json")),
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        verdict="GO",
        findings=(),
    )
    raw.update(
        work_authorization=ref.model_dump(mode="json"),
        work_review=record("review.json", review.model_dump(mode="json")).model_dump(mode="json"),
    )
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    p = authdir / "request.json"
    p.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    return loaded, request, p, settings, runner, campaigns, campaign, authdir


@pytest.mark.parametrize("revise", [False, True, "host_stop"])
def test_public_component_one_new_pair_full_native_and_cold(
    public_return_parent, tmp_path, monkeypatch, correction, revise
):
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_corrections import execute_guide_correction
    from pipeline.research.results import read_research_result

    parent = public_return_parent
    loaded, request, p, settings, runner, campaigns, campaign, authdir = public_request(
        parent, tmp_path, monkeypatch, correction[0]
    )
    runner.revise = revise is True
    before = json.loads(campaign.read_bytes())
    old = (parent.directory / "run-manifest.json").read_bytes()
    with monkeypatch.context() as patch:
        if revise == "host_stop":
            from pipeline.research import guide_corrections as service

            def host_stop(*args, **kwargs):
                raise ValueError("Injected host stop after committed public pair")

            patch.setattr(service, "_authored_return", host_stop)
        result = execute_guide_correction(
            p,
            parent.directory,
            tmp_path / "execution-seed",
            settings=settings,
            campaign_root=campaigns,
            lineage_roots={},
        )
    assert result.complete == (revise is False), result
    output = tmp_path / request.execution.child_run_id
    assert read_research_result(output).complete == (revise is False)
    assert (
        runner.calls.count("submit_public_selection")
        == runner.calls.count("submit_public_selection_check")
        == 1
    )
    assert not set(runner.calls) & {
        "submit_entry_sources",
        "submit_guide_selection",
        "submit_story_decisions",
        "submit_roster_floor",
    }
    after = json.loads(campaign.read_bytes())
    assert all(after["operations"][k] == v for k, v in before["operations"].items())
    assert (parent.directory / "run-manifest.json").read_bytes() == old
    if revise is False:
        cold = load_parent_inputs(output, loaded.page_id, seed_root=tmp_path / "cold")
        from pipeline.research.guide_correction_inputs import (
            prewriting_public_reassessment_checkpoint,
        )

        with pytest.raises(ValueError, match="cannot_discard_accepted_downstream"):
            prewriting_public_reassessment_checkpoint(cold, _allow_rejected_meanings=True)
        assert (
            cold.selection == loaded.selection
            and cold.selection_proposal == loaded.selection_proposal
        )
        assert cold.entries.map_resolutions == loaded.entries.map_resolutions
        assert (
            runner.calls.count("submit_guide_source_review") == 1
            and runner.calls.count("submit_guide_reader_review") == 6
        )
        assert (output / "correction/public-selection-return.json").is_file()
    elif revise == "host_stop":
        from pipeline.research.guide_correction_inputs import _Root
        from pipeline.research.guide_public_selection_io import qualify_public_return_commit

        cold = load_parent_inputs(output, loaded.page_id, seed_root=tmp_path / "host-cold")
        own_root = "owner-" + request.execution.child_run_id
        roots = {**cold.artifact_roots, own_root: output}
        committed = qualify_public_return_commit(
            cold.owner_inputs,
            _Root(own_root, output).read(
                "correction/public-selection-return.json", manifested=True
            )[1],
            roots=roots,
            library=cold.library,
        )
        committed.validate()
        assert not (output / "guides").exists() and cold.prepared_draft is None
        successor = json.loads((output / "correction/successor.json").read_bytes())
        assert successor["owner_decision"] == "accepted"
        # Both a sibling and an invented technical retry must refuse before dispatch.
        from pipeline.research.guide_correction_contracts import (
            ComponentTechnicalDiagnosis,
            ComponentWorkAuthorization,
            ComponentWorkReview,
            GuideCorrectionRequestV8,
            component_work_identity,
        )
        from pipeline.research.guide_correction_runtime import (
            _claim_directory,
            shared_original_correction_allocation,
        )

        claim_path = (
            _claim_directory(campaign, request)
            / "component-work"
            / component_work_identity(request)
            / "claim.json"
        )
        claim_raw = claim_path.read_bytes()
        runtime_raw = (output / "runtime-state.json").read_bytes()

        def record(name, value):
            return save_binding(authdir, name, value).model_copy(update={"root_id": "current-work"})

        def binding(name):
            return _Root(own_root, output).read(name, manifested=True)[1]

        note = record(
            "technical-note.json",
            {"finding": "Injected host stop; settled public pair cannot be reasked."},
        )
        diagnosis = ComponentTechnicalDiagnosis(
            implementer_id="implementer",
            reviewer_id="independent",
            failure_kind="implementation",
            prior_claim_raw_sha256=sha256(claim_raw).hexdigest(),
            prior_runtime_sha256=sha256(runtime_raw).hexdigest(),
            previous_code_sha256=request.execution.profile.code_sha256,
            reviewed_code_sha256=request.execution.profile.code_sha256,
            review_artifacts=(note,),
            reason="Exact host stop after a settled public pair, no semantic renewal.",
        )
        diagnosis_ref = record("diagnosis.json", diagnosis.model_dump(mode="json"))
        for technical in (False, True):
            raw = request.model_dump(mode="json")
            child = request.execution.child_run_id + ("-technical" if technical else "-sibling")
            raw["execution"].update(child_run_id=child, output_path=str(tmp_path / child))
            provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
            remaining = shared_original_correction_allocation(
                loaded.owner_inputs, provisional, campaign
            )
            raw["execution"]["configuration"].update(remaining["remaining"])
            provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
            oldauth = json.loads((authdir / "work-authorization.json").read_bytes())
            oldauth.update(
                approval_id=child,
                execution_sha256=digest(provisional.execution.model_dump(mode="json")),
            )
            if technical:
                oldauth.update(
                    predecessor_execution_authority=binding(
                        "correction/component-work-authority.json"
                    ).model_dump(mode="json"),
                    transition=dict(
                        kind="retry_unaccepted",
                        prior_claim_raw_sha256=sha256(claim_raw).hexdigest(),
                        prior_attempt_manifest=_Root(own_root, output).manifest_binding.model_dump(
                            mode="json"
                        ),
                        prior_request_sha256=digest(request.model_dump(mode="json")),
                        prior_runtime_sha256=sha256(runtime_raw).hexdigest(),
                        diagnosis=diagnosis_ref.model_dump(mode="json"),
                    ),
                )
            auth = ComponentWorkAuthorization.model_validate_json(canonical_bytes(oldauth))
            authref = record(child + "-auth.json", auth.model_dump(mode="json"))
            review = ComponentWorkReview(
                reviewer_id="independent",
                implementer_id="implementer",
                authorization_raw_sha256=authref.raw_sha256,
                work_identity_sha256=component_work_identity(provisional),
                work_scope_sha256=digest(request.work_scope.model_dump(mode="json")),
                execution_sha256=digest(provisional.execution.model_dump(mode="json")),
                verdict="GO",
                findings=(),
            )
            raw.update(
                work_authorization=authref.model_dump(mode="json"),
                work_review=record(
                    child + "-review.json", review.model_dump(mode="json")
                ).model_dump(mode="json"),
            )
            retry = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
            assert component_work_identity(retry) == component_work_identity(request)
            path = authdir / (child + ".json")
            path.write_bytes(canonical_bytes(raw))
            before_calls = list(runner.calls)
            ledger_before = campaign.read_bytes()
            with pytest.raises(
                ValueError,
                match="public_judgment_cannot_be_retried"
                if technical
                else "already|changed|owned|claim",
            ):
                execute_guide_correction(
                    path,
                    parent.directory,
                    tmp_path / (child + "-seed"),
                    settings=settings,
                    campaign_root=campaigns,
                    lineage_roots={"current-work": authdir, own_root: output},
                )
            assert (
                runner.calls == before_calls
                and campaign.read_bytes() == ledger_before
                and claim_path.read_bytes() == claim_raw
            )
            assert not (tmp_path / child).exists()
    else:
        assert not (output / "guides").exists()
        assert not (output / "correction/public-selection-return.json").exists()


@pytest.mark.parametrize("fault", ["unaffected", "reason", "section", "order"])
def test_public_return_rejects_changes_outside_owned_meanings(tmp_path, fault):
    from test_guide_public_selection import inputs, proposal_for

    from pipeline.research.guide_public_selection_io import validate_public_meaning_revision

    f = inputs(tmp_path)
    proposal = proposal_for(f)
    selected = [r for r in proposal.decisions if r.public_meaning is not None]
    target = selected[0].obligation_id
    context = SimpleNamespace(
        prior_proposal=proposal,
        scope=SimpleNamespace(
            editable_meaning_revisions={target: digest(selected[0].model_dump(mode="json"))}
        ),
    )
    changed = proposal.model_copy(deep=True)
    row = next(r for r in changed.decisions if r.obligation_id == target)
    row.public_meaning.necessary_context.append(row.public_meaning.statement)
    validate_public_meaning_revision(changed, context)
    if fault == "unaffected":
        next(
            r for r in changed.decisions if r.obligation_id == selected[1].obligation_id
        ).public_meaning.statement += " Another claim."
    elif fault == "reason":
        row.reason += " A changed decision."
    elif fault == "section":
        row.public_meaning.section = (
            "present" if row.public_meaning.section != "present" else "history"
        )
    else:
        changed.decisions.reverse()
    with pytest.raises(ValueError):
        validate_public_meaning_revision(changed, context)


def test_public_work_identity_excludes_new_pair_and_alias_metadata(tmp_path):
    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        PublicSelectionReturnScope,
        component_work_identity,
    )

    ref = GuideArtifactBinding(
        root_id="old", path="artifact.json", raw_sha256="a" * 64, canonical_payload_sha256="b" * 64
    )
    scope = PublicSelectionReturnScope(
        entries=ref,
        selection_proposal=ref,
        selection=ref,
        assignment=ref,
        assignment_identity_sha256="c" * 64,
        prior_proposal=ref,
        prior_assessment=ref,
        editable_meaning_revisions={"account:one": "d" * 64},
        new_pair_permission=ref,
    )
    request = SimpleNamespace(page_id="zone-one", kind="public_selection_return", work_scope=scope)
    identity = component_work_identity(request)
    changed = scope.model_copy(
        update={
            name: ref.model_copy(update={"root_id": "alias", "raw_sha256": "e" * 64})
            for name in (
                "entries",
                "selection_proposal",
                "selection",
                "assignment",
                "prior_proposal",
                "prior_assessment",
                "new_pair_permission",
            )
        }
    )
    assert (
        component_work_identity(
            SimpleNamespace(page_id=request.page_id, kind=request.kind, work_scope=changed)
        )
        == identity
    )
    assert (
        component_work_identity(
            SimpleNamespace(
                page_id=request.page_id,
                kind=request.kind,
                work_scope=changed.model_copy(update={"assignment_identity_sha256": "f" * 64}),
            )
        )
        != identity
    )


def test_zero_native_stop_retries_same_permission_through_qualified_namespace(
    public_return_parent, tmp_path, monkeypatch, correction
):
    from pipeline.research import guide_public_selection_io as domain
    from pipeline.research.guide_correction_contracts import (
        ComponentTechnicalDiagnosis,
        ComponentWorkAuthorization,
        ComponentWorkReview,
        GuideCorrectionRequestV8,
        component_work_identity,
    )
    from pipeline.research.guide_correction_inputs import _Root, load_parent_inputs
    from pipeline.research.guide_correction_runtime import (
        _claim_directory,
        shared_original_correction_allocation,
    )
    from pipeline.research.guide_corrections import execute_guide_correction
    from pipeline.research.results import read_research_result

    parent = public_return_parent
    loaded, request, path, settings, runner, campaigns, campaign, authdir = public_request(
        parent, tmp_path, monkeypatch, correction[0]
    )
    assert "current-work" not in loaded.artifact_roots
    owner_roots = dict(loaded.owner_inputs.artifact_roots)

    def pre_owner(*args, **kwargs):
        raise ValueError("Injected stop before any public owner work")

    with monkeypatch.context() as patch:
        patch.setattr(domain, "run_public_selection_return", pre_owner)
        stopped = execute_guide_correction(
            path,
            parent.directory,
            tmp_path / "first-seed",
            settings=settings,
            campaign_root=campaigns,
            lineage_roots={},
        )
    assert not stopped.complete and not runner.calls
    directory = tmp_path / request.execution.child_run_id
    assert not read_research_result(directory).complete
    assert (directory / "correction/public-pair-permission.json").read_bytes() == (
        authdir / "new-pair.json"
    ).read_bytes()
    assert not (directory / "model-operations").exists() and not (directory / "guides").exists()
    oldroot = "owner-" + request.execution.child_run_id
    prior = _Root(oldroot, directory)
    claim_path = (
        _claim_directory(campaign, request)
        / "component-work"
        / component_work_identity(request)
        / "claim.json"
    )
    claim_raw = claim_path.read_bytes()
    runtime_raw = (directory / "runtime-state.json").read_bytes()
    manifest_raw = (directory / "run-manifest.json").read_bytes()
    ledger_before = json.loads(campaign.read_bytes())
    assert not [
        v
        for v in ledger_before["operations"].values()
        if v["run"] == request.execution.child_run_id
    ]
    techdir = tmp_path / "technical-authority"
    techroot = "component-technical"

    def record(name, value):
        return save_binding(techdir, name, value).model_copy(update={"root_id": techroot})

    note = record(
        "note.json", {"finding": "Exact implementation stop before any semantic owner call."}
    )
    diagnosis = ComponentTechnicalDiagnosis(
        implementer_id="technical-implementer",
        reviewer_id="technical-independent",
        failure_kind="implementation",
        prior_claim_raw_sha256=sha256(claim_raw).hexdigest(),
        prior_runtime_sha256=sha256(runtime_raw).hexdigest(),
        previous_code_sha256=request.execution.profile.code_sha256,
        reviewed_code_sha256=request.execution.profile.code_sha256,
        review_artifacts=(note,),
        reason="Complete only the unspent original pair under the same scope.",
    )
    transition = dict(
        kind="retry_unaccepted",
        prior_claim_raw_sha256=sha256(claim_raw).hexdigest(),
        prior_attempt_manifest=prior.manifest_binding.model_dump(mode="json"),
        prior_request_sha256=digest(request.model_dump(mode="json")),
        prior_runtime_sha256=sha256(runtime_raw).hexdigest(),
        diagnosis=record("diagnosis.json", diagnosis.model_dump(mode="json")).model_dump(
            mode="json"
        ),
    )
    raw = request.model_dump(mode="json")
    child = request.execution.child_run_id + "-zero-technical"
    raw["execution"].update(child_run_id=child, output_path=str(tmp_path / child))
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    pool = shared_original_correction_allocation(loaded.owner_inputs, provisional, campaign)
    raw["execution"]["configuration"].update(pool["remaining"])
    for key in ("justification", "adjudication"):
        raw[key + "_artifact"] = record(key + ".json", raw[key]).model_dump(mode="json")
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    oldauth = json.loads((authdir / "work-authorization.json").read_bytes())
    oldauth.update(
        approval_id="technical-only",
        implementer_id="technical-implementer",
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        predecessor_execution_authority=prior.read(
            "correction/component-work-authority.json", manifested=True
        )[1].model_dump(mode="json"),
        inherited_public_pairs_remaining=1,
        max_public_pairs=1,
        transition=transition,
    )
    auth = ComponentWorkAuthorization.model_validate_json(canonical_bytes(oldauth))
    authref = record("authorization.json", auth.model_dump(mode="json"))
    review = ComponentWorkReview(
        reviewer_id="technical-independent",
        implementer_id="technical-implementer",
        authorization_raw_sha256=authref.raw_sha256,
        work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(request.work_scope.model_dump(mode="json")),
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        verdict="GO",
        findings=(),
    )
    raw.update(
        work_authorization=authref.model_dump(mode="json"),
        work_review=record("review.json", review.model_dump(mode="json")).model_dump(mode="json"),
    )
    retry = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    retry_path = techdir / "request.json"
    retry_path.write_bytes(canonical_bytes(raw))
    assert (
        retry.work_scope == request.work_scope
        and retry.correction_ordinal == request.correction_ordinal
    )
    assert component_work_identity(retry) == component_work_identity(request)
    result = execute_guide_correction(
        retry_path,
        parent.directory,
        tmp_path / "retry-seed",
        settings=settings,
        campaign_root=campaigns,
        lineage_roots={"current-work": authdir, oldroot: directory},
    )
    assert result.complete, result
    output = tmp_path / child
    cold = load_parent_inputs(output, loaded.page_id, seed_root=tmp_path / "cold")
    assert (
        cold.selection == loaded.selection
        and cold.entries.map_resolutions == loaded.entries.map_resolutions
    )
    assert techroot in cold.artifact_roots and cold.artifact_roots[techroot] == techdir
    assert loaded.owner_inputs.artifact_roots == owner_roots and techroot not in owner_roots
    meta = json.loads((output / "run-manifest.json").read_bytes())["frozen"]["guide_component_work"]
    assert (
        meta["inherited_public_pairs_available"] == 1
        and meta["public_pairs_remaining"] == 1
        and meta["additional_public_pairs"] == 0
    )
    assert meta["new_public_pair_permission"] == request.work_scope.new_pair_permission.model_dump(
        mode="json"
    )
    assert (output / "correction/public-pair-permission.json").read_bytes() == (
        directory / "correction/public-pair-permission.json"
    ).read_bytes()
    assert (
        runner.calls.count("submit_public_selection")
        == runner.calls.count("submit_public_selection_check")
        == 1
    )
    assert (
        runner.calls.count("submit_guide_source_review") == 1
        and runner.calls.count("submit_guide_reader_review") == 6
    )
    assert (
        (directory / "run-manifest.json").read_bytes() == manifest_raw
        and (directory / "runtime-state.json").read_bytes() == runtime_raw
        and claim_path.read_bytes() == claim_raw
    )
    after = json.loads(campaign.read_bytes())
    assert all(after["operations"][k] == v for k, v in ledger_before["operations"].items())
