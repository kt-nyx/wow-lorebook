"""New component intake/claims keep old transactions and their spending immutable."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_guide_correction_contracts import correction as correction

from pipeline.research.guide_correction_contracts import (
    GuideCorrectionRequestV8,
    component_work_identity,
    parse_correction_request_json,
)
from pipeline.research.guide_correction_cycle import QualifiedComponentWork
from pipeline.research.guide_correction_runtime import claim_correction, component_work_position
from pipeline.research.runtime import canonical_bytes, digest


def request_v8(template):
    raw = template.model_dump(mode="json")
    entry = next(role.artifacts[0] for role in template.inputs if role.role == "entries")
    raw.update(
        schema_version="guide_correction_request.v8",
        kind="source_coverage_return",
        correction_ordinal=2,
        affected_keys=[template.page_id],
        allowed_mutations=[dict(target_key=template.page_id, field_name="coverage")],
        work_scope=dict(
            kind="source_coverage_return",
            entries=entry.model_dump(mode="json"),
            prior_inventory_sha256=digest("inventory"),
            source_questions_sha256=digest([]),
            coverage_revisions={"exact-row": digest("old row")},
            source_producers={"exact-row": entry.model_dump(mode="json")},
            selection_proposal=entry.model_dump(mode="json"),
            selection=entry.model_dump(mode="json"),
            selector_question_revisions={},
            qualified_map_proof_sha256=digest("map proof"),
        ),
        work_authorization=template.justification_artifact.model_dump(mode="json"),
        work_review=template.adjudication_artifact.model_dump(mode="json"),
    )
    return GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))


def test_component_identity_uses_content_not_alias_approval_child_or_unrelated_manifest(correction):
    old = correction[0]
    request = request_v8(old)
    raw = request.model_dump(mode="json")
    for field in ("entries", "selection", "selection_proposal"):
        raw["work_scope"][field]["root_id"] = "renamed"
        raw["work_scope"][field]["path"] = "alternate-identical.json"
        raw["work_scope"][field]["raw_sha256"] = "b" * 64
    raw["inputs"] = [
        {**role, "artifacts": [raw["work_scope"]["entries"]]} if role["role"] == "entries" else role
        for role in raw["inputs"]
    ]
    raw["parent_manifest"]["raw_sha256"] = "d" * 64
    raw["work_authorization"]["raw_sha256"] = "a" * 64
    raw["execution"]["child_run_id"] = "research-codex-different"
    changed = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    assert component_work_identity(changed) == component_work_identity(request)
    changed = request.model_copy(
        update={
            "work_scope": request.work_scope.model_copy(
                update={"coverage_revisions": {"other": digest("old row")}}
            )
        }
    )
    assert component_work_identity(changed) != component_work_identity(request)
    assert parse_correction_request_json(old.model_dump_json()) == old
    assert old.correction_ordinal == 1


@pytest.mark.parametrize("fault", ["ordinal1", "wrongowner", "worldmutation", "unhashedcomponent"])
def test_component_scope_is_strict(correction, fault):
    raw = request_v8(correction[0]).model_dump(mode="json")
    if fault == "ordinal1":
        raw["correction_ordinal"] = 1
    elif fault == "wrongowner":
        raw["owner"] = "selection"
    elif fault == "worldmutation":
        raw["allowed_mutations"][0]["field_name"] = "entries"
    else:
        raw["work_scope"]["entries"]["canonical_payload_sha256"] = None
    with pytest.raises(ValidationError):
        GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))


def test_component_claim_is_one_slot_and_exact_recovery(correction, tmp_path, monkeypatch):
    from pipeline.research import guide_correction_cycle as cycle

    template = correction[0]
    request = request_v8(template)
    # Claim unit isolation: the independently native-tested owner/domain intake
    # is represented by its qualified result; no source or execution is mocked
    # into a passed integration claim by this test.
    from pipeline.research.guide_correction_contracts import GuideCorrectionAdmission
    from pipeline.research.stage import ResearchConfiguration

    config = ResearchConfiguration.from_record(request.execution.configuration)
    admission = GuideCorrectionAdmission(
        digest(request.model_dump(mode="json")),
        digest("import"),
        config,
        Path(request.execution.output_path),
        request.parent_run_id,
        request.page_id,
        1500.0,
        (),
    )
    metadata = {"work_identity_sha256": component_work_identity(request), "correction_ordinal": 2}
    qualified = QualifiedComponentWork(
        digest(request.model_dump(mode="json")), metadata, {}, object()
    )
    monkeypatch.setattr(cycle, "qualify_component_work", lambda *a, **kw: qualified)
    campaign = tmp_path / "campaign.json"
    assert component_work_position(campaign, request) == 2
    first = claim_correction(
        request,
        admission,
        campaign_path=campaign,
        execution_record={"actual": "fixture"},
        component_work=qualified,
        now_unix=1000.0,
    )
    again = claim_correction(
        request,
        admission,
        campaign_path=campaign,
        execution_record={"actual": "fixture"},
        component_work=qualified,
        now_unix=1001.0,
    )
    assert first.path == again.path and first.payload == again.payload
    assert component_work_position(campaign, request) == 2
    sibling = request.model_copy(
        update={
            "execution": request.execution.model_copy(
                update={
                    "child_run_id": "research-codex-sibling",
                    "output_path": str(tmp_path / "research-codex-sibling"),
                }
            )
        }
    )
    sibadmission = replace(
        admission,
        request_sha256=digest(sibling.model_dump(mode="json")),
        canonical_output_path=tmp_path / "research-codex-sibling",
    )
    with pytest.raises(ValueError, match="already_claimed"):
        claim_correction(
            sibling,
            sibadmission,
            campaign_path=campaign,
            execution_record={"actual": "fixture"},
            component_work=qualified,
            now_unix=1002.0,
        )
    payload = json.loads(first.path.read_bytes())
    payload["component_work"]["correction_ordinal"] = 3
    first.path.write_bytes(canonical_bytes(payload))
    with pytest.raises(ValueError, match="history_changed"):
        component_work_position(campaign, request)


@pytest.mark.parametrize(
    "remain_gap,transition_mode",
    [
        (False, None),
        (True, None),
        (False, "retry_unaccepted"),
        (False, "retry_protocol_failure"),
        (False, "finish_accepted_native"),
        (True, "finish_accepted_native"),
    ],
)
def test_source_component_service_native_and_full_cold(
    tmp_path, monkeypatch, correction, remain_gap, transition_mode
):
    import time
    from hashlib import sha256

    import guide_catalog_fixture
    from test_guide_correction_contracts import save_binding
    from test_guide_source_coverage_return import GapParent, native_case

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import (
        ComponentWorkAuthorization,
        ComponentWorkReview,
    )
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation
    from pipeline.research.guide_corrections import execute_guide_correction, execution_profile

    original_client = guide_catalog_fixture._client

    def production_counter_parent(*args, **kwargs):
        old, ledger, fake = original_client(*args, **kwargs)
        client = codex_research_client.CodexResearchClient(
            ledger,
            executable=old.executable,
            model=old.model,
            reasoning_effort=old.reasoning_effort,
            timeout_seconds=old.timeout_seconds,
            runner=fake,
            input_counter=CodexTokenEstimate(old.model),
        )
        return client, ledger, fake

    monkeypatch.setattr(guide_catalog_fixture, "_client", production_counter_parent)
    fixture = native_case(
        tmp_path / "fixture", monkeypatch, correction[0],
        extra_row=remain_gap and transition_mode is None,
    )
    fixture.run.sources.close()
    parent, loaded = fixture.parent, fixture.loaded
    parent.ledger.close_run(parent.directory.name, "incomplete")

    class ComponentRunner(GapParent):
        def response(self, prompt):
            response = super().response(prompt)
            packet = json.loads(prompt["conversation"][0]["content"])
            if "source_coverage_return_authority" in packet:
                response["arguments"].update(
                    coverage=[
                        {
                            **row,
                            "status": "gap" if remain_gap else "source_backed",
                            "reason": "Exact original proof still leaves a coverage gap."
                            if remain_gap
                            else "Delivered original map/start proof accounts for the selected opening.",
                        }
                        for row in packet["required_coverage"]
                    ],
                    questions=packet["prior_source_questions"],
                )
            if (
                getattr(self, "fail_source_protocol", False)
                and "source_coverage_return_authority" in packet
            ):
                response["arguments"]["coverage"][0]["key"] = "unbound-wire-row"
            return response

    runner = ComponentRunner()
    runner.parent = False
    runner.fail_source_protocol = transition_mode == "retry_protocol_failure"
    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(
        ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest()
    )
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(
        parent.ledger,
        executable=executable,
        model=settings.model,
        reasoning_effort=settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model),
    )
    old_bytes = parent.ledger.path.read_bytes()
    ledger = json.loads(old_bytes)
    campaign_dir = tmp_path / "campaigns"
    campaign_dir.mkdir()
    campaign = campaign_dir / (ledger["campaign_id"] + ".json")
    campaign.write_bytes(old_bytes)
    snapshot = loaded.correction_snapshot(
        "entries",
        campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"],
        campaign_max_tokens=ledger["max_tokens"],
        include_entry_coverage=True,
    )
    authdir = tmp_path / "current-work"

    def record(name, value):
        return save_binding(authdir, name, value).model_copy(update={"root_id": "current-work"})

    raw = request_v8(correction[0]).model_dump(mode="json")
    raw.update(
        parent_run_id=loaded.parent_run_id,
        parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id,
        root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        page_id=loaded.page_id,
        depiction_key=loaded.depiction_key,
        parent_page_sha256=None,
        work_scope=fixture.scope.model_dump(mode="json"),
        affected_keys=[loaded.page_id],
        allowed_mutations=[dict(target_key=loaded.page_id, field_name="coverage")],
        preserved_records=[
            dict(target_key=k, field_name=f, canonical_sha256=v)
            for (k, f), v in snapshot.record_hashes.items()
            if (k, f) != (loaded.page_id, "coverage")
        ],
        inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles],
        sources=loaded.source_bindings.model_dump(mode="json"),
        question_revisions=dict(snapshot.question_revisions),
    )
    ids = sorted(snapshot.qualified_evidence_ids)
    originals = next(r.artifacts for r in loaded.artifact_roles if r.role == "original_evidence")
    raw["justification"].update(
        target_keys=[loaded.page_id],
        original_evidence_ids=ids,
        original_artifacts=[r.model_dump(mode="json") for r in originals],
    )
    raw["adjudication"].update(
        target_keys=[loaded.page_id],
        original_evidence_ids=ids,
        justification_sha256=digest(raw["justification"]),
        parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256,
        page_id=loaded.page_id,
        page_sha256=None,
        source_bindings_sha256=digest(raw["sources"]),
    )
    raw["justification_artifact"] = record("justification.json", raw["justification"]).model_dump(
        mode="json"
    )
    raw["adjudication_artifact"] = record("adjudication.json", raw["adjudication"]).model_dump(
        mode="json"
    )
    child = "research-codex-source-component-v8"
    parent_state = json.loads((parent.directory / "runtime-state.json").read_bytes())
    config = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"][
        "configuration"
    ]
    raw["execution"].update(
        child_run_id=child,
        output_path=str(tmp_path / child),
        campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"],
        campaign_max_tokens=ledger["max_tokens"],
        configuration=config,
        profile=execution_profile(client).model_dump(mode="json"),
        absolute_deadline_unix=min(time.time() + 600, parent_state["deadline"]),
    )
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    allocation = shared_original_correction_allocation(loaded.owner_inputs, provisional, campaign)
    raw["execution"]["configuration"].update(allocation["remaining"])
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    auth = ComponentWorkAuthorization(
        approval_id="current-owner-approval",
        authorizer_id="owner",
        implementer_id="implementer",
        page_id=loaded.page_id,
        parent_manifest=loaded.parent_manifest,
        work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(provisional.work_scope.model_dump(mode="json")),
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        allocation_manifest=loaded.parent_manifest,
        predecessor_execution_authority=loaded.parent_manifest,
        inherited_public_pairs_remaining=2,
        max_public_pairs=2,
        deadline=dict(kind="inherited", prior_deadline_unix=parent_state["deadline"]),
        reason="Explicit source coverage judgment over retained facts, not fresh discovery.",
    )
    authref = record("work-authorization.json", auth.model_dump(mode="json"))
    review = ComponentWorkReview(
        reviewer_id="independent",
        implementer_id="implementer",
        authorization_raw_sha256=authref.raw_sha256,
        work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(provisional.work_scope.model_dump(mode="json")),
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        verdict="GO",
        findings=(),
    )
    raw.update(
        work_authorization=authref.model_dump(mode="json"),
        work_review=record("review.json", review.model_dump(mode="json")).model_dump(mode="json"),
    )
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    request_path = authdir / "request.json"
    request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    if transition_mode is None and not remain_gap:
        from copy import deepcopy

        from pipeline.research.guide_correction_contracts import ComponentDeadlinePermission
        from pipeline.research.guide_correction_cycle import qualify_component_work

        roots = {**loaded.owner_inputs.artifact_roots, "current-work": authdir}
        for position in (3, 4):
            with pytest.raises(ValueError, match="position_stale_or_skipped"):
                qualify_component_work(
                    request.model_copy(update={"correction_ordinal": position}),
                    owner_inputs=loaded.owner_inputs,
                    campaign_path=campaign,
                    roots=roots,
                )
        for name, expected in (
            ("role", "original_settings_changed"),
            ("timeout", "native_settings_changed"),
            ("deadline", "implicit_deadline_extension"),
            ("calls", "original_pool_expanded"),
            ("public", "public_allowance_expanded"),
            ("explicit_extension", None),
        ):
            variant = request.model_dump(mode="json")
            permission = deepcopy(auth.model_dump(mode="json"))
            probe = authdir / ("probe-" + name)
            probe_id = "probe-" + name

            def probe_record(filename, value):
                return save_binding(probe, filename, value).model_copy(update={"root_id": probe_id})

            if name == "role":
                variant["execution"]["configuration"]["research_turns"] += 1
            elif name == "timeout":
                variant["execution"]["profile"]["request_timeout_seconds"] += 1
            elif name == "deadline":
                variant["execution"]["absolute_deadline_unix"] = parent_state["deadline"] + 10
            elif name == "calls":
                variant["execution"]["configuration"]["codex_run_max_calls"] += 1
            elif name == "public":
                permission["inherited_public_pairs_remaining"] = 1
            else:
                new_deadline = parent_state["deadline"] + 300
                variant["execution"]["absolute_deadline_unix"] = new_deadline
                variant["execution"]["configuration"]["deadline_seconds"] = (
                    int(new_deadline - time.time()) + 1
                )
                extension = ComponentDeadlinePermission(
                    authorizer_id="owner",
                    work_identity_sha256=component_work_identity(request),
                    parent_manifest_raw_sha256=request.parent_manifest.raw_sha256,
                    prior_deadline_unix=parent_state["deadline"],
                    new_deadline_unix=new_deadline,
                    reason="Separate explicit finite extension, not a reset spending grant.",
                )
                permission["deadline"] = dict(
                    kind="explicit_extension",
                    prior_deadline_unix=parent_state["deadline"],
                    new_deadline_unix=new_deadline,
                    permission=probe_record(
                        "extension.json", extension.model_dump(mode="json")
                    ).model_dump(mode="json"),
                )
            permission["execution_sha256"] = digest(variant["execution"])
            permission_ref = probe_record("authorization.json", permission)
            inspection = review.model_copy(
                update={
                    "authorization_raw_sha256": permission_ref.raw_sha256,
                    "execution_sha256": digest(variant["execution"]),
                }
            )
            variant.update(
                work_authorization=permission_ref.model_dump(mode="json"),
                work_review=probe_record(
                    "review.json", inspection.model_dump(mode="json")
                ).model_dump(mode="json"),
            )
            candidate = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(variant))
            if expected is None:
                qualified = qualify_component_work(
                    candidate,
                    owner_inputs=loaded.owner_inputs,
                    campaign_path=campaign,
                    roots={**roots, probe_id: probe},
                )
                assert qualified.metadata["absolute_deadline_unix"] == new_deadline
                assert qualified.metadata["shared_original_allocation"] == allocation
            else:
                with pytest.raises(ValueError, match=expected):
                    qualify_component_work(
                        candidate,
                        owner_inputs=loaded.owner_inputs,
                        campaign_path=campaign,
                        roots={**roots, probe_id: probe},
                    )
    options = {"lineage_roots": {"current-work": authdir}}
    if transition_mode is not None:
        from pipeline.research import guide_corrections as service
        from pipeline.research import guide_source_coverage_revision as domain
        from pipeline.research.guide_correction_contracts import (
            ComponentTechnicalDiagnosis,
            GuideArtifactBinding,
        )
        from pipeline.research.guide_correction_runtime import _claim_directory

        # Deliberately injected host faults exercise the real transaction spine;
        # this fixture does not claim to reproduce an old production code defect.
        def stopped(*args, **kwargs):
            raise ValueError("Injected technical source host-completion fault")

        with monkeypatch.context() as patch:
            if transition_mode == "retry_unaccepted":
                patch.setattr(domain, "run_source_coverage_return", stopped)
            elif transition_mode == "finish_accepted_native":
                patch.setattr(
                    service, "qualified_source_coverage_owner_inputs", stopped, raising=False
                )
                original_factory = __import__(
                    "pipeline.research.guide_owner_inputs",
                    fromlist=["qualified_source_coverage_owner_inputs"],
                )
                patch.setattr(original_factory, "qualified_source_coverage_owner_inputs", stopped)
            first = execute_guide_correction(
                request_path,
                parent.directory,
                tmp_path / "execution-import",
                settings=settings,
                campaign_root=campaign_dir,
                **options,
            )
        assert not first.complete
        runner.fail_source_protocol = False
        protocol_failed = None
        if transition_mode == "retry_protocol_failure":
            failed_path = (
                Path(request.execution.output_path)
                / f"editorial/{loaded.page_id}/guide-source-coverage-return-failed.json"
            )
            protocol_failed = failed_path.read_bytes()
            archive = json.loads(protocol_failed)
            assert archive["last_terminal"] and "payload" not in archive and "header" not in archive
        old_request = request
        old_directory = Path(request.execution.output_path)
        old_root = "owner-" + request.execution.child_run_id

        def binding(relative):
            data = (old_directory / relative).read_bytes()
            return GuideArtifactBinding(
                root_id=old_root,
                path=relative,
                raw_sha256=sha256(data).hexdigest(),
                canonical_payload_sha256=digest(json.loads(data)),
            )

        claim_path = (
            _claim_directory(campaign, request)
            / "component-work"
            / component_work_identity(request)
            / "claim.json"
        )
        claim_bytes = claim_path.read_bytes()
        runtime_bytes = (old_directory / "runtime-state.json").read_bytes()
        transition_dir = authdir / "technical-transition"

        def fresh_record(name, value):
            return save_binding(transition_dir, name, value).model_copy(
                update={"root_id": "component-transition"}
            )

        note = fresh_record(
            "review-note.json",
            {"finding": "Injected host fault, unchanged substantive source work."},
        )
        diagnosis = ComponentTechnicalDiagnosis(
            implementer_id="implementer",
            reviewer_id="independent",
            failure_kind="native_protocol"
            if transition_mode == "retry_protocol_failure"
            else "implementation",
            prior_claim_raw_sha256=sha256(claim_bytes).hexdigest(),
            prior_runtime_sha256=sha256(runtime_bytes).hexdigest(),
            previous_code_sha256=request.execution.profile.code_sha256,
            reviewed_code_sha256=request.execution.profile.code_sha256,
            review_artifacts=(note,),
            reason="Only host completion or unfinished source work is authorized by this fixture.",
        )
        transition = dict(
            kind="retry_unaccepted"
            if transition_mode == "retry_protocol_failure"
            else transition_mode,
            prior_claim_raw_sha256=sha256(claim_bytes).hexdigest(),
            prior_attempt_manifest=binding("run-manifest.json").model_dump(mode="json"),
            prior_request_sha256=digest(request.model_dump(mode="json")),
            prior_runtime_sha256=sha256(runtime_bytes).hexdigest(),
            diagnosis=fresh_record("diagnosis.json", diagnosis.model_dump(mode="json")).model_dump(
                mode="json"
            ),
        )
        if transition_mode == "finish_accepted_native":
            source_receipt = json.loads(
                (old_directory / f"editorial/{loaded.page_id}/guide-entries.json").read_bytes()
            )["source_packet"]["source_coverage_return"]
            transition.update(
                source_phase=source_receipt["source_phase"],
                native_authority=source_receipt["authority"],
            )
        raw = request.model_dump(mode="json")
        child += "-" + transition_mode
        raw["execution"].update(child_run_id=child, output_path=str(tmp_path / child))
        provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
        remaining = shared_original_correction_allocation(
            loaded.owner_inputs, provisional, campaign
        )
        raw["execution"]["configuration"].update(remaining["remaining"])
        raw["justification_artifact"] = fresh_record(
            "justification.json", raw["justification"]
        ).model_dump(mode="json")
        raw["adjudication_artifact"] = fresh_record(
            "adjudication.json", raw["adjudication"]
        ).model_dump(mode="json")
        provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
        authority_data = auth.model_dump(mode="json")
        authority_data.update(
            approval_id="current-reviewed-technical-transition",
            transition=transition,
            execution_sha256=digest(provisional.execution.model_dump(mode="json")),
            predecessor_execution_authority=binding(
                "correction/component-work-authority.json"
            ).model_dump(mode="json"),
            deadline=dict(
                kind="inherited", prior_deadline_unix=old_request.execution.absolute_deadline_unix
            ),
        )
        newauth = ComponentWorkAuthorization.model_validate_json(canonical_bytes(authority_data))
        newauthref = fresh_record("authorization.json", newauth.model_dump(mode="json"))
        newreview = ComponentWorkReview(
            reviewer_id="independent",
            implementer_id="implementer",
            authorization_raw_sha256=newauthref.raw_sha256,
            work_identity_sha256=component_work_identity(provisional),
            work_scope_sha256=digest(provisional.work_scope.model_dump(mode="json")),
            execution_sha256=digest(provisional.execution.model_dump(mode="json")),
            verdict="GO",
            findings=(),
        )
        raw.update(
            work_authorization=newauthref.model_dump(mode="json"),
            work_review=fresh_record("review.json", newreview.model_dump(mode="json")).model_dump(
                mode="json"
            ),
        )
        request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
        request_path = transition_dir / "request.json"
        request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
        options = {
            "lineage_roots": {
                "current-work": authdir,
                "component-transition": transition_dir,
                old_root: old_directory,
            }
        }
    result = execute_guide_correction(
        request_path,
        parent.directory,
        tmp_path / "execution-import",
        settings=settings,
        campaign_root=campaign_dir,
        **options,
    )
    if transition_mode is not None:
        assert claim_path.read_bytes() == claim_bytes
        assert (old_directory / "runtime-state.json").read_bytes() == runtime_bytes
        if protocol_failed is not None:
            assert failed_path.read_bytes() == protocol_failed

    assert result.complete is not remain_gap, result
    cold = load_parent_inputs(tmp_path / child, loaded.page_id, seed_root=tmp_path / "cold")
    assert cold.selection.inventory_complete is not remain_gap
    assert cold.selection_proposal == loaded.selection_proposal
    assert cold.entries.map_resolutions == loaded.entries.map_resolutions
    assert cold.entries.source_questions == loaded.entries.source_questions
    assert cold.entries.candidate_inventory.coverage[0].proposal.status == (
        "gap" if remain_gap else "source_backed"
    )
    if remain_gap:
        assert runner.calls == ["submit_entry_sources"]
    if remain_gap and transition_mode is None:
        from types import SimpleNamespace

        from pipeline.research.guide_correction_cycle import _validate_component_frontier
        from pipeline.research.guide_source_coverage_revision import (
            validate_source_coverage_return_scope,
        )

        second = loaded.entries.candidate_inventory.coverage[1].proposal
        old_scope = fixture.scope.model_copy(
            update={
                "coverage_revisions": {second.key: digest(second.model_dump(mode="json"))},
                "source_producers": {
                    second.key: next(iter(fixture.scope.source_producers.values()))
                },
            }
        )
        old_parent = request.model_copy(update={"correction_ordinal": 3, "work_scope": old_scope})
        with pytest.raises(ValueError, match="parent_drops_accepted_component"):
            _validate_component_frontier(
                old_parent,
                auth,
                campaign_path=campaign,
                roots={**loaded.owner_inputs.artifact_roots, "current-work": authdir},
                owner_inputs=loaded.owner_inputs,
            )
        current_scope = old_scope.model_copy(
            update={
                "entries": cold.owner_inputs.provenance.producers.entries,
                "prior_inventory_sha256": digest(
                    cold.entries.candidate_inventory.model_dump(mode="json")
                ),
                "selection_proposal": cold.owner_inputs.provenance.producers.selection_proposal,
                "selection": cold.owner_inputs.provenance.producers.selection,
            }
        )
        current_parent = old_parent.model_copy(
            update={
                "parent_run_id": cold.parent_run_id,
                "parent_manifest": cold.parent_manifest,
                "work_scope": current_scope,
            }
        )
        _validate_component_frontier(
            current_parent,
            auth,
            campaign_path=campaign,
            roots=cold.owner_inputs.artifact_roots,
            owner_inputs=cold.owner_inputs,
        )
        # This is a real second row and a valid current domain scope, not merely
        # an ancestry-shaped dictionary or a grant to perform another call.
        providers = SimpleNamespace(
            coordinate_observation=lambda key: cold.provider_index.coordinate_observation(
                key, cold.library
            ),
            quest_start_observation=lambda key: cold.provider_index.quest_start_observation(
                key, cold.library
            ),
        )
        validate_source_coverage_return_scope(cold.owner_inputs, current_scope, sources=providers)
    assert parent.ledger.path.read_bytes() == old_bytes
    assert "submit_guide_selection" not in runner.calls
    assert "submit_story_decisions" not in runner.calls
    assert runner.calls.count("submit_entry_sources") == (
        3 if transition_mode == "retry_protocol_failure" else 1
    )


def test_current_code_profile_binds_new_domain_without_changing_v3_membership(tmp_path):
    from pipeline.research.stage import (
        CURRENT_CODE_PROFILE,
        HISTORICAL_V3_CODE_PROFILE,
        _code_fingerprints,
    )

    root = Path(__file__).resolve().parents[1]
    current = _code_fingerprints(CURRENT_CODE_PROFILE, root=root)
    historical = _code_fingerprints(HISTORICAL_V3_CODE_PROFILE, root=root)
    target = "pipeline/research/guide_source_coverage_revision.py"
    assert target in current and target not in historical
    assert CURRENT_CODE_PROFILE == "research_active_code.v8"
    for name in current:
        copied = tmp_path / name
        copied.parent.mkdir(parents=True, exist_ok=True)
        copied.write_bytes((root / name).read_bytes())
    before_current = _code_fingerprints(CURRENT_CODE_PROFILE, root=tmp_path)
    before_historical = _code_fingerprints(HISTORICAL_V3_CODE_PROFILE, root=tmp_path)
    with (tmp_path / target).open("ab") as handle:
        handle.write(b"\n# exact code fingerprint mutation fixture\n")
    assert _code_fingerprints(CURRENT_CODE_PROFILE, root=tmp_path) != before_current
    assert _code_fingerprints(HISTORICAL_V3_CODE_PROFILE, root=tmp_path) == before_historical


def test_owner_requested_optional_role_permission_does_not_extend_to_source_coverage(correction):
    from test_guide_correction_contracts import reauthorize

    from pipeline.research.guide_correction_contracts import (
        CorrectionContractProblem,
        validate_correction_request,
    )

    request = request_v8(correction[0])
    justification = request.justification.model_copy(update={"kind": "owner_requested_revision", "severity": "optional"})
    request = reauthorize(request, correction[2], justification=justification,
        adjudication=request.adjudication.model_copy(update={"verdict": "optional"}))
    # Pure admission unit: only the permission-class boundary is under test;
    # this is not native source qualification or a claim that work may dispatch.
    work = QualifiedComponentWork(digest(request.model_dump(mode="json")), {}, correction[2], None)
    with pytest.raises(CorrectionContractProblem, match="not_material_supported"):
        validate_correction_request(request, roots=correction[2], snapshot=correction[1], now_unix=1000., component_work=work)
