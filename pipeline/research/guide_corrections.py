"""One linked, explicitly scoped return to an existing guide decision.

The original run remains an immutable input. This coordinator uses ordinary
source tools, phases, finalizers and whole-guide reviews in a separately charged
child. It cannot authorize a second correction or promote an output to release.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

from pydantic import TypeAdapter

from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.ai.config import AISettings
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.contracts.guide_v2 import InstanceGuideV2
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_authoring import LinkRepairPayload, PreparedDraft, cast_field_proofs
from pipeline.research.guide_authoring_artifacts import (
    AuthoringProducer,
    GuideAuthoringArtifactsV1,
    HostDerivationProducerV1,
    current_progress,
    native_producer,
    progress_row,
    qualify_output,
    record_review,
    record_stage_failure,
    save_record,
)
from pipeline.research.guide_correction_authoring import (
    AuthorizedCardEdit,
    GuideCorrectionAuthoringReceiptV2,
    persist_historical_correction_receipt,
    prepare_structural_delta,
    rebind_unchanged_author_draft,
    refinalize_correction_plan,
    retained_effective_link_derivation,
    write_corrected_author_draft,
    write_targeted_author_draft,
)
from pipeline.research.guide_correction_contracts import (
    Check,
    CorrectionContractProblem,
    GuideArtifactBinding,
    GuideCorrectionAdmission,
    GuideCorrectionChange,
    GuideCorrectionCheckResult,
    GuideCorrectionExecutionProfile,
    GuideCorrectionRequest,
    GuideCorrectionRequestV3,
    GuideCorrectionRequestV6,
    GuideCorrectionRequestV7,
    GuideDecisionSuccessor,
    GuideDecisionSuccessorV2,
    GuidePlanningChange,
    GuideProseChange,
    GuideProseCorrectionRequestV6,
    GuideProseSuccessorV2,
    GuidePublicReassessmentChange,
    GuidePublicReassessmentRequestV6,
    GuidePublicReassessmentSuccessorV2,
    MutationField,
    ZoneEntryRequalificationScope,
    parse_correction_request_json,
    supports_decision_context,
    validate_correction_request,
    validate_decision_successor,
)
from pipeline.research.guide_correction_cycle import (
    AuthorizedContinuationAuthorityV3,
    DevelopmentCycleAuthority,
    QualifiedAcceptedEntryCheckpoint,
    authorized_continuation_roots,
    development_cycle_roots,
    parse_authorized_continuation_authority_json,
    qualify_accepted_entry_checkpoint,
    qualify_authorized_continuation,
    qualify_development_cycle,
)
from pipeline.research.guide_correction_entries import (
    entry_owner_records,
    is_map_only_entry_correction,
    prepare_entry_correction,
    run_entry_correction,
)
from pipeline.research.guide_correction_inputs import (
    LoadedCorrectionInputs,
    RetainedEntrySourceResult,
    load_cycle_entry_source,
    load_cycle_retest_entry_source,
    load_parent_inputs,
    load_retained_entry_source,
    prewriting_planning_checkpoint,
    prewriting_public_reassessment_checkpoint,
    prose_correction_checkpoint,
    restore_parent_inputs,
    validate_retained_map_audit_context,
)
from pipeline.research.guide_correction_runtime import (
    ImplementationRetestAuthority,
    claim_correction,
    finish_correction_bootstrap,
    implementation_retest_roots,
    qualify_implementation_retest,
    shared_original_correction_allocation,
    verify_correction_output_paths,
)
from pipeline.research.guide_decision_context import build_decision_context
from pipeline.research.guide_entries import GuideEntries, character_metadata_proofs, selection_phase
from pipeline.research.guide_maps import MapCatalog
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.guide_review import guide_review_views, review_guide
from pipeline.research.guide_selection_corrections import (
    RankSelectionReconciliation,
    finalize_host_rank_discharge,
    pending_selection_rank_obligations,
    qualify_host_rank_discharge,
    rank_selection_bindings,
)
from pipeline.research.guide_workflow import (
    _guide_review_capacity,
    authoring_basis_with_entry_dispositions,
    compose_guide,
    guide_chapter_account_keys,
    public_lore_targets,
    save_guide_views,
)
from pipeline.research.historical_verification import (
    exclude_current_output,
    historical_verification_operation,
)
from pipeline.research.packets import referenced_evidence
from pipeline.research.results import ResearchExecutionResult, read_research_result
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest, run_lock
from pipeline.research.stage import _preparation_inputs, _prepare, _Run, _settings


def execution_profile(client: CodexResearchClient) -> GuideCorrectionExecutionProfile:
    """The same qualified execution identities that ordinary runs freeze."""
    from pipeline.research import prompts
    from pipeline.research.stage import _code_fingerprints, _code_profile

    code = _code_fingerprints(_code_profile())
    return GuideCorrectionExecutionProfile.model_validate(dict(model=client.model, reasoning_effort=client.reasoning_effort,
        request_timeout_seconds=client.timeout_seconds,
        counter_sha256=digest(_settings(client)["input_counter"]),
        code_sha256=digest(code), prompts_sha256=digest(prompts.prompt_fingerprints()),
        schemas_sha256=digest({key: value for key, value in code.items() if key.endswith(".json")})))


def component_work_artifact_roots(request: Any, request_path: Path, *,
        roots: Mapping[str, Path], lineage_roots: Mapping[str, Path] | None = None,
        resolve_transitions: bool = True
        ) -> tuple[dict[str, Path], Any]:
    """Check the current envelope before loading its expensive saved research.

    Preparation and execution use this same small packaging check. The current
    sidecars occupy one new namespace; historical namespaces retain their exact
    directories. This does not qualify their source or spending authority.
    """
    from pipeline.research.guide_correction_contracts import (
        ComponentFinishAcceptedRank,
        ComponentWorkAuthorization,
        GuideCorrectionRequestV8,
        verify_artifact_binding,
    )

    if not isinstance(request, GuideCorrectionRequestV8):
        raise CorrectionContractProblem("component_work_requires_v8_request")
    current_ids = {request.justification_artifact.root_id, request.adjudication_artifact.root_id,
        request.work_authorization.root_id, request.work_review.root_id}
    if len(current_ids) != 1:
        raise CorrectionContractProblem("component_work_current_namespace_ambiguous")
    current_id = next(iter(current_ids))
    current_directory = Path(request_path).resolve().parent
    selected = {key: Path(value) for key, value in roots.items()}
    explicit = {key: Path(value) for key, value in (lineage_roots or {}).items()}
    if any(current_id in group and group[current_id].resolve() != current_directory
            for group in (selected, explicit)):
        raise CorrectionContractProblem("component_work_historical_namespace_collision")
    selected[current_id] = current_directory
    permission = ComponentWorkAuthorization.model_validate_json(canonical_bytes(
        verify_artifact_binding(request.work_authorization, selected).value))
    transition = permission.transition
    if transition is not None and resolve_transitions:
        references = [transition.prior_attempt_manifest, transition.diagnosis]
        if transition.kind == "finish_accepted_native":
            references.append(transition.native_authority)
            references.extend((transition.rank_pair.derivation, transition.rank_pair.owner_producer,
                transition.rank_pair.independent_producer) if isinstance(transition, ComponentFinishAcceptedRank)
                else (transition.source_phase,))
        for reference in references:
            if reference.root_id not in selected:
                if reference.root_id not in explicit:
                    raise CorrectionContractProblem("component_work_transition_root_unselected")
                selected[reference.root_id] = explicit[reference.root_id]
            elif reference.root_id in explicit and selected[reference.root_id].resolve() != explicit[reference.root_id].resolve():
                raise CorrectionContractProblem("component_work_transition_namespace_changed")
    return selected, permission


def _artifact(run: _Run, relative: str) -> GuideArtifactBinding:
    raw = (run.directory / relative).read_bytes()
    if run.manifest["artifacts"].get(relative) != sha256(raw).hexdigest():
        raise CorrectionContractProblem("correction_output_not_manifested")
    return GuideArtifactBinding(root_id="child", path=relative, raw_sha256=sha256(raw).hexdigest(),
        canonical_payload_sha256=digest(json.loads(raw)))


def _check(run: _Run, name: Check, status: str, *, details: Mapping[str, Any]) -> GuideCorrectionCheckResult:
    path = f"correction/checks/{name}.json"
    run.save(path, {"schema_version": "guide_correction_check.v1", "check": name, "status": status, **details})
    return GuideCorrectionCheckResult.model_validate({"check": name, "status": status,
        "artifact": _artifact(run, path).model_dump(mode="json")})


def _close_known_failed_run(run: _Run, ledger: CodexCampaignLedger) -> None:
    summary = ledger.summary()
    unsettled = any(op["run"] == run.run_id and op["status"] in {"reserved", "dispatched", "outcome_unknown"}
        for op in summary["operations"])
    if not summary["blocked"] and not unsettled:
        ledger.close_run(run.run_id, "incomplete")
        run.state.transition("incomplete")


def _accounts(basis: Any, *, effective_public_obligations: Any = None) -> tuple[set[str], set[str]]:
    return guide_chapter_account_keys(basis, effective_public_obligations=effective_public_obligations)


def _story_context(entries: GuideEntries, proposal: Any, basis: Any) -> dict[str, Any]:
    return {"candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
        "selection_proposal": proposal.model_dump(mode="json"),
        "independent_cast": entries.cast.model_dump(mode="json") if entries.cast else None,
        "story_decisions": entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None,
        "qualified_story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
        "map_resolutions": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()}}


def _rank_return(run: _Run, inputs: LoadedCorrectionInputs, request: GuideCorrectionRequest) -> Any:
    if (inputs.selection_proposal is None or inputs.original_selection_payload is None or inputs.selection is None
            or inputs.prepared_draft is None or not isinstance(inputs.prepared_draft.page, InstanceGuideV2)
            or inputs.source_review is None or inputs.review_packet is None or inputs.rank_delivery is None):
        raise CorrectionContractProblem("correction_rank_inputs_incomplete")
    context: dict[str, Any] = dict(parent_proposal=inputs.selection_proposal, parent_selection=inputs.selection,
        original_proposal_payload=inputs.original_selection_payload, page=inputs.prepared_draft.page,
        basis=inputs.basis, entries=inputs.entries, source_review=inputs.source_review,
        review_packet=inputs.review_packet, delivery=inputs.rank_delivery, library=run.library)
    bindings = rank_selection_bindings(**context)
    coverage = next(row for row in inputs.original_selection_payload["coverage"] if row["section"] == "characters")
    packet = {"bindings": bindings.model_dump(mode="json"), "parent_coverage": coverage,
        "parent_coverage_sha256": digest(coverage),
        "pending_obligations": [item.model_dump(mode="json") for item in pending_selection_rank_obligations(
            inputs.entries.cast, inputs.selection_proposal.questions)],
        "independent_source_review": inputs.source_review.model_dump(mode="json"),
        "qualified_review_delivery": inputs.rank_delivery.model_dump(mode="json"),
        "correction_scope": {"affected_keys": list(request.affected_keys),
            "allowed_mutations": [item.model_dump(mode="json") for item in request.allowed_mutations]},
        "source_records": inputs.review_packet.get("source_records", [])}

    def validate(value: Any, _: set[str]) -> None:
        qualify_host_rank_discharge(value, **context)

    phase = run.phase(request.page_id, "correction-rank-reconciliation", f"{request.page_id}-research",
        RankSelectionReconciliation,
        "Reconcile only the explicitly scoped character-section coverage decision. Copy all exact supplied bindings, "
        "pending rows and question revisions. Discharge only rows already approved by the independently qualified "
        "source review. Do not answer unknown rank, change actors, roles, disclosure, questions or any prose. "
        "A factual membership decision is distinct from encounter-rank bookkeeping. If the prerequisites are "
        "unsupported do not invent approval. Submit the exact reconciliation.",
        packet, terminal="submit_rank_selection_reconciliation", max_turns=min(3, run.config.targeted_research_turns),
        source_tools=False, semantic_validator=validate)
    token = qualify_host_rank_discharge(RankSelectionReconciliation.model_validate(phase.payload.model_dump(mode="json")), **context)
    result = finalize_host_rank_discharge(token, basis=inputs.basis, entries=inputs.entries, library=run.library)
    run.save("correction/rank-selection-receipt.json", result.receipt.model_dump(mode="json"))
    retained_owner_inputs = getattr(inputs, "owner_inputs", None)
    if retained_owner_inputs is not None:
        from pipeline.research.guide_owner_inputs import (
            owner_producer_binding,
            qualified_rank_owner_inputs,
        )
        from pipeline.research.guide_selection_corrections import make_rank_selection_derivation

        if phase.artifact_path is None:
            raise CorrectionContractProblem("correction_rank_producer_not_saved")
        producer = owner_producer_binding(run, phase.artifact_path)
        derivation = make_rank_selection_derivation(
            RankSelectionReconciliation.model_validate(phase.payload.model_dump(mode="json")),
            producer_phase=producer, **context)
        run.save("correction/rank-selection-derivation.json", derivation.model_dump(mode="json"))
        result = replace(result, owner_inputs=qualified_rank_owner_inputs(retained_owner_inputs, token, result,
            library=run.library))
    return result


def _retained_link_repair(inputs: Any) -> LinkRepairPayload | None:
    """Only a manifested producer for this exact old bound manuscript can help."""
    if inputs.bound_prose is None:
        return None
    if inputs.retained_link_repair is not None:
        if inputs.retained_link_repair.bound_prose_sha256 != inputs.bound_prose.bound_prose_sha256:
            raise CorrectionContractProblem("correction_retained_link_repair_producer_changed")
        return cast(LinkRepairPayload, inputs.retained_link_repair)
    roles = [row for row in inputs.artifact_roles if row.role == "author_draft"]
    from pipeline.research.guide_correction_contracts import verify_artifact_binding

    for role in roles:
        for binding in role.artifacts:
            value = verify_artifact_binding(binding, inputs.artifact_roots).value
            if isinstance(value, dict):
                candidate = value.get("payload", value)
                if isinstance(candidate, dict) and candidate.get("bound_prose_sha256") == inputs.bound_prose.bound_prose_sha256:
                    try:
                        return LinkRepairPayload.model_validate(candidate)
                    except ValueError:
                        continue
    return None


def _saved_prepared(run: _Run, row: Mapping[str, Any]) -> PreparedDraft | None:
    relative = row.get("prepared_draft")
    if not isinstance(relative, str) or relative not in run.manifest["artifacts"]:
        return None
    _artifact(run, relative)
    prepared = PreparedDraft.model_validate_json((run.directory / relative).read_bytes())
    if (row.get("page_sha256") != prepared.page_sha256 or row.get("page") not in run.manifest["artifacts"]
            or digest(json.loads((run.directory / row["page"]).read_bytes())) != prepared.page_sha256):
        raise CorrectionContractProblem("correction_saved_manuscript_binding_changed")
    return prepared


def _compose_authored_return(run: _Run, inputs: LoadedCorrectionInputs, *, basis: Any,
                     entries: GuideEntries, selection: Any, proposal: Any,
                     owner_inputs: Any = None, planning_inputs: Any = None,
                     review_inputs: Any = None, request: Any = None,
                     public_selection_receipt: Any = None, public_selection_max_pairs: int = 2,
                     rank_requirement_effects: Any = None, caption_return: Any = None, cast_role_return: Any = None) -> tuple[dict[str, Any], dict[Check, str]]:
    """Use ordinary composition for a first manuscript, stable-field correction otherwise."""
    setattr(run, "guide_output_stage", "correction_binding")
    protected_authoring = getattr(inputs, "protected_authoring", None)
    authoring_inputs = protected_authoring or inputs
    if protected_authoring is not None:
        protected_authoring.validate(library=run.library)
    qualification = getattr(inputs, "current_manuscript_qualification", None)
    if qualification is not None:
        qualification.validate(library=run.library)
        if qualification.historical is not protected_authoring:
            raise CorrectionContractProblem("correction_historical_qualification_changed")
        if not qualification.projection_required:
            qualification = None
    if review_inputs is not None:
        review_inputs.validate(basis=basis, selection=selection, depiction_key=inputs.depiction_key, library=run.library)
        if (review_inputs.protected_authoring is not protected_authoring
                or owner_inputs is None or owner_inputs.snapshot_sha256 != review_inputs.owner_inputs.snapshot_sha256):
            raise CorrectionContractProblem("correction_review_checkpoint_changed")
    if caption_return is not None:
        from pipeline.research.guide_correction_contracts import (
            CaptionReturnScope,
            GuideCorrectionRequestV8,
        )
        from pipeline.research.guide_owner_inputs import qualified_loaded_planning_inputs

        if not isinstance(request, GuideCorrectionRequestV8) or not isinstance(request.work_scope, CaptionReturnScope):
            raise CorrectionContractProblem("caption_return_requires_exact_v8_work")
        caption_return.validate()
        result = compose_guide(run, basis, selection, depiction_key=inputs.depiction_key,
            offered_evidence_ids=set(owner_inputs.authorized_original_ids),
            extra_packet=_story_context(entries, proposal, basis), cast=entries.cast,
            character_metadata=character_metadata_proofs(selection, entries), owner_inputs=owner_inputs,
            planning_inputs=qualified_loaded_planning_inputs(inputs), caption_return=caption_return)
        has_review = bool(result.get("review")) and not result.get("review_pending", True)
        prepared = _saved_prepared(run, result)
        checks = {"plan_finalization": "passed", "draft_preservation": "passed" if result.get("page") else "failed",
            "link_compilation": "failed" if prepared is None or prepared.status == "links_pending" else "passed",
            "source_review": "passed" if result.get("source_disposition") == "pass" else "failed" if has_review else "stopped",
            "distinct_view_reader_reviews": "passed" if has_review and len(result.get("reader_dispositions", [])) == 6
                and all(x == "pass" for x in result["reader_dispositions"]) else "failed" if has_review else "stopped",
            "publication_scope": "passed" if result.get("complete") else "failed"}
        if entries.cast is not None:
            checks["cast_validation"] = result.get("cast_validation", "stopped")
        if result.get("owner_input_state"):
            from pipeline.research.guide_authoring_artifacts import (
                GuideAuthoringArtifactsV2,
                read_model,
            )
            from pipeline.research.guide_owner_inputs import _current_root, parse_owner_input_state

            current = _current_root(run)
            state = parse_owner_input_state(current.read(result["owner_input_state"], manifested=True)[0])
            reference = getattr(state, "authoring_output", None)
            if reference is not None:
                roots = {**inputs.artifact_roots, current.root_id: current.path}
                authored = read_model(reference, roots, GuideAuthoringArtifactsV2)
                if (authored.producer.prepared_caption.model_dump(mode="json") != caption_return.receipt.prepared_caption
                        or authored.producer.caption_phase.model_dump(mode="json") != caption_return.receipt.caption_phase):
                    raise CorrectionContractProblem("caption_return_current_component_changed")
                checks["owner_validation"] = "passed"
        return result, checks
    retained_caption_component = None
    retained_plan_proposal = authoring_inputs.plan_proposal
    extras = _story_context(entries, proposal, basis)
    offered = set(entries.offered_evidence_ids) | set(basis.offered_evidence_ids)
    if owner_inputs is not None:
        from pipeline.research.guide_workflow import validate_authoring_owner_inputs

        if owner_inputs.selection != selection or owner_inputs.selection_proposal != proposal:
            raise CorrectionContractProblem("correction_authoring_owner_state_changed")
        offered = validate_authoring_owner_inputs(owner_inputs, basis, selection,
            library=run.library, extra_packet=extras)
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV4,
        protected_uses_composition,
    )

    composed_parent = protected_uses_composition(protected_authoring)
    from pipeline.research.guide_owner_prose import owner_prose_scope

    owner_prose = owner_prose_scope(request)
    prose_return = isinstance(request, GuideProseCorrectionRequestV6) or owner_prose is not None
    if rank_requirement_effects is not None:
        from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV8

        if not isinstance(request, GuideCorrectionRequestV8) or request.kind != "rank_coverage_return":
            raise CorrectionContractProblem("rank_requirement_effect_requires_exact_v8_work")
        rank_requirement_effects.validate()
    if composed_parent and not prose_return and rank_requirement_effects is None and cast_role_return is None:
        from pipeline.research.guide_quality_policy import guide_quality_enabled

        if (not isinstance(request, GuideCorrectionRequestV4)
                or request.composition_return != "ordinary_quality_recomposition"
                or not guide_quality_enabled(run) or owner_inputs is None):
            raise CorrectionContractProblem("correction_composed_parent_requires_explicit_quality_recomposition")
        run.save("correction/quality-recomposition.json", {
            "schema_version": "guide_correction_quality_recomposition.v1",
            "request_sha256": digest(request.model_dump(mode="json")),
            "protected_predecessor_sha256": digest(protected_authoring.recipe.model_dump(mode="json")),
            "corrected_owner_snapshot_sha256": owner_inputs.snapshot_sha256,
            "producer": "ordinary_quality_composition", "native_components_reused": False,
            "reason": "The corrected source/entry owner feeds a new checked public selection, typed plan and independently owned caption/body. Original native components remain in their protected predecessor."})
    if authoring_inputs.bound_prose is None or owner_prose is not None or (composed_parent and rank_requirement_effects is None and cast_role_return is None):
        prose_options = {}
        if prose_return:
            from pipeline.research.guide_owner_inputs import owner_producer_binding

            if owner_prose is not None:
                from pipeline.research.guide_owner_prose import owner_prose_correction_checkpoint
                scope, checkpoint, _ = owner_prose_correction_checkpoint(inputs, owner_prose,
                    roots=getattr(run, "qualified_artifact_roots", inputs.artifact_roots))
            else:
                scope, checkpoint, _ = prose_correction_checkpoint(inputs)
                if scope != request.prose_scope:
                    raise CorrectionContractProblem("correction_prose_checkpoint_stale")
            prose_options = {"planning_inputs": checkpoint.planning_inputs, "initial_prose_revision": checkpoint,
                "prose_revision_request": owner_producer_binding(run, "correction/request.json")}
        result = compose_guide(run, basis, selection, depiction_key=inputs.depiction_key,
            offered_evidence_ids=offered, extra_packet=extras, cast=entries.cast,
            character_metadata=character_metadata_proofs(selection, entries), owner_inputs=owner_inputs,
            **({"public_selection_receipt": public_selection_receipt,
                "planning_turn_limit": request.planning_scope.max_plan_turns, "planning_source_tools": False}
               if isinstance(request, GuideCorrectionRequestV6) else
               {"public_selection_receipt": public_selection_receipt} if isinstance(request, GuidePublicReassessmentRequestV6) else
               {"public_selection_receipt": public_selection_receipt, "planning_source_tools": False}
               if public_selection_receipt is not None else {}),
            **({"planning_inputs": planning_inputs} if planning_inputs is not None and not composed_parent else {}),
            **({"public_selection_max_pairs": public_selection_max_pairs} if public_selection_max_pairs != 2 else {}),
            **prose_options)
        plan_accepted = False
        if isinstance(request, GuideCorrectionRequestV6):
            from types import SimpleNamespace

            from pipeline.research.guide_authoring import (
                decode_plan_proposal,
                decode_prepared_guide_plan,
            )
            from pipeline.research.guide_owner_inputs import verified_current_planning_inputs

            prefix = f"editorial/{selection.page_id}/"
            if all(prefix + path in run.manifest["artifacts"] for path in ("guide-plan-0.json", "prepared-guide-plan.json")):
                native = json.loads((run.directory / (prefix + "guide-plan-0.json")).read_bytes())
                fresh = decode_prepared_guide_plan(json.loads((run.directory / (prefix + "prepared-guide-plan.json")).read_bytes()))
                verified_current_planning_inputs(run, owner_inputs,
                    SimpleNamespace(artifact_path=prefix + "guide-plan-0.json", payload=decode_plan_proposal(native["payload"])),
                    fresh, basis=basis, depiction_key=inputs.depiction_key)
                plan_accepted = not fresh.gaps
        # A missing manuscript is a real stopped/failed composition, never an approval.
        has_review = bool(result.get("review")) and not result.get("review_pending", True)
        prepared = _saved_prepared(run, result)
        return result, {**({"owner_validation": "passed" if plan_accepted else "failed"}
                if isinstance(request, GuideCorrectionRequestV6) else {}),
            "plan_finalization": ("passed" if plan_accepted else "failed") if isinstance(request, GuideCorrectionRequestV6)
                else "passed" if result.get("page") else "failed",
            "draft_preservation": "passed" if result.get("page") else "failed",
            "link_compilation": "failed" if prepared is None or prepared.status == "links_pending" else "passed",
            "source_review": "passed" if result.get("source_disposition") == "pass" else "failed" if has_review else "stopped",
            "distinct_view_reader_reviews": "passed" if has_review and len(result.get("reader_dispositions", [])) == 6
                and all(x == "pass" for x in result["reader_dispositions"]) else "failed" if has_review else "stopped",
            "publication_scope": "passed" if result.get("complete") else "failed",
            **({"cast_validation": result.get("cast_validation", "stopped")} if entries.cast is not None else {})}
    if (authoring_inputs.original_draft_payload is None or authoring_inputs.prepared_plan is None or authoring_inputs.plan_proposal is None
            or authoring_inputs.selection is None):
        raise CorrectionContractProblem("correction_retained_authoring_inputs_incomplete")
    prior_bound = qualification.working_bound if qualification is not None else authoring_inputs.bound_prose
    prior_prepared = qualification.working_prepared if qualification is not None else getattr(authoring_inputs, "prepared_draft", None)
    offered |= set(authoring_inputs.bound_prose.offered_evidence_ids)
    required_sources = referenced_evidence(authoring_inputs.bound_prose.draft, authoring_inputs.plan_proposal, selection,
        entries.story_decisions, entries.map_resolutions, basis.brief, basis.boundary,
        basis.source_packet.get("publication_scope", {}))
    old_originals = {}
    if qualification is not None:
        from pipeline.research.guide_delivery import packet_original_records

        required_sources |= set(authoring_inputs.bound_prose.offered_evidence_ids)
        old_originals = packet_original_records(authoring_inputs.bound_prose.source_packet)
        required_sources |= set(old_originals)
    if owner_inputs is not None:
        from pipeline.research.guide_owner_inputs import handoff_sources

        packet = handoff_sources(owner_inputs, old_originals, required_sources,
            max_chars=run.config.editorial_input_target, max_records=1024, library=run.library)
    else:
        packet = select_guide_sources(run.library, offered_evidence_ids=offered,
            required_evidence_ids=required_sources, max_chars=run.config.editorial_input_target, max_records=1024)
    if basis.source_packet.get("publication_scope"):
        packet["publication_scope"] = basis.source_packet["publication_scope"]
    if owner_inputs is not None:
        from pipeline.research.guide_models import WITHHELD_PUBLIC_WIKI_URL

        candidates = [actor.proposal.candidate.model_dump(mode="json") for actor in entries.cast.actors
            if any(row.field == WITHHELD_PUBLIC_WIKI_URL for row in actor.proposal.candidate.metadata)] if entries.cast else []
        if candidates:
            packet["public_link_candidates"] = candidates
    targets = public_lore_targets(run.library, packet)
    plan_arguments = rank_requirement_effects.plan_arguments() if rank_requirement_effects is not None else {}
    if cast_role_return is not None:
        from pipeline.research.guide_cast_role_return import cast_role_plan_arguments
        plan_arguments = cast_role_plan_arguments(inputs, successor_owner=owner_inputs)
    required, allowed = _accounts(basis, effective_public_obligations=plan_arguments.get("effective_public_obligations"))
    kwargs: dict[str, Any] = dict(original_draft_payload=authoring_inputs.original_draft_payload, prior_bound=prior_bound,
        plan_proposal=authoring_inputs.plan_proposal, parent_plan=authoring_inputs.prepared_plan, parent_selection=authoring_inputs.selection,
        parent_plan_proposal_sha256=digest(authoring_inputs.plan_proposal.model_dump(mode="json")),
        selection=selection, depiction_key=inputs.depiction_key, library=run.library,
        offered_evidence_ids=offered, lore_targets=targets, source_packet=packet,
        required_account_keys=required, allowed_account_keys=allowed)
    old = authoring_inputs.selection.model_dump(mode="json", exclude={"inventory_complete", "inventory_gaps"})
    new = selection.model_dump(mode="json", exclude={"inventory_complete", "inventory_gaps"})
    dependent_planning = None
    if isinstance(request, GuideCorrectionRequestV4) and request.dependent_planning is not None:
        from pipeline.research.guide_correction_authoring import run_dependent_planning_return
        from pipeline.research.guide_decision_context import entry_question_state

        remaining = int(run.remaining_before_phase(selection.page_id + "-research", selection.page_id + "-guide-plan-0"))
        if remaining < 1:
            raise CorrectionContractProblem("correction_dependent_planning_allowance_insufficient")
        dependent_planning = run_dependent_planning_return(run, request=request,
            prior_proposal=authoring_inputs.plan_proposal, parent_plan=authoring_inputs.prepared_plan,
            selection=selection, current_questions=entry_question_state(entries).effective_questions,
            packet={**packet, **extras}, depiction_key=inputs.depiction_key,
            offered_evidence_ids=offered, required_account_keys=required, allowed_account_keys=allowed,
            max_turns=min(2, remaining))
        retained_plan_proposal = dependent_planning.proposal
    policy_updates: dict[tuple[str, str], list[str]] = {}
    targeted = isinstance(request, GuideCorrectionRequestV3) and request.kind != "rank_coverage_reconciliation"
    if targeted:
        for permission in request.authoring_policy.card_permissions:
            if permission.collection == "story_invitations" and "updated" in permission.actions:
                for card_id in permission.existing_card_ids:
                    policy_updates.setdefault((permission.collection, card_id), []).extend(permission.allowed_authored_suffixes)
        policy_updates = {key: list(dict.fromkeys(fields)) for key, fields in policy_updates.items()
                          if fields}
    policy_work = targeted and (bool(policy_updates) or bool(request.authoring_policy.gap_permissions)
                                or dependent_planning is not None)
    if cast_role_return is not None:
        from pipeline.research.guide_cast_role_return import (
            cast_role_retained_caption,
            rebind_cast_role_authoring,
        )
        retained_caption_ref, retained_caption_component = cast_role_retained_caption(inputs)
        kwargs["lore_targets"] = prior_bound.lore_targets
        retained_derivation = (qualification.working_effective_derivation if qualification is not None else
            retained_effective_link_derivation(protected_authoring, protected_authoring.artifact_roots))
        authored = rebind_cast_role_authoring(cast_role_return, request.work_scope, **kwargs,
            retained_link_repair=authoring_inputs.retained_link_repair,
            prior_prepared=prior_prepared, retained_link_derivation=retained_derivation,
            host_owner_inputs=owner_inputs, retained_plan_arguments=plan_arguments,
            retained_caption=retained_caption_ref, aag_caption=retained_caption_component)
    elif old == new and not policy_work:
        # No writer is acquiring new semantic permissions in a binding-only
        # return. Preserve the exact old catalog alongside its raw intentions.
        kwargs["lore_targets"] = prior_bound.lore_targets
        retained_derivation = (qualification.working_effective_derivation if qualification is not None else
            retained_effective_link_derivation(protected_authoring, protected_authoring.artifact_roots)
            if protected_authoring is not None else None)
        if prior_bound.source_packet.get("aag_visual_component") or prior_bound.source_packet.get("aag_web_component"):
            from pipeline.research.guide_cast_role_return import cast_role_retained_caption
            _, retained_caption_component = cast_role_retained_caption(inputs)
        caption_options = ({"aag_caption": retained_caption_component}
            if getattr(retained_caption_component, "schema_version", None) in {
                "aag_web_component.v1", "prepared_aag_caption.v3", "prepared_aag_caption.v4"} else {})
        authored = rebind_unchanged_author_draft(**kwargs, **caption_options,
            retained_link_repair=(authoring_inputs.retained_link_repair if retained_derivation is not None
                                  else _retained_link_repair(authoring_inputs)),
            prior_prepared=prior_prepared, retained_link_derivation=retained_derivation,
            host_owner_inputs=owner_inputs, rank_requirement_effects=rank_requirement_effects)
    else:
        # V3 may update only the exact old invitation fields granted by its
        # admitted policy. Other live collections retain their existing owner.
        edits = []
        for collection in ("landmarks", "story_invitations", "characters"):
            before = {x.id: x for x in getattr(authoring_inputs.selection, collection)}
            after = {x.id: x for x in getattr(selection, collection)}
            if collection != "story_invitations" and before != after:
                raise CorrectionContractProblem("correction_requires_another_owner")
            keys = dict.fromkeys([*before, *after]) if targeted else before.keys() | after.keys()
            for key in keys:
                if key in before and key in after and before[key] != after[key]:
                    if not targeted:
                        raise CorrectionContractProblem("correction_existing_card_update_not_authorized")
                    permissions = [permission for permission in request.authoring_policy.card_permissions
                                   if permission.collection == collection and "updated" in permission.actions
                                   and key in permission.existing_card_ids]
                    if not permissions:
                        raise CorrectionContractProblem("correction_existing_card_update_not_authorized")
                    policy_updates.setdefault((collection, key), list(dict.fromkeys(
                        suffix for permission in permissions for suffix in permission.allowed_authored_suffixes)))
                if key in before and key in after and (collection, key) in policy_updates:
                    edits.append(AuthorizedCardEdit(collection=collection, card_id=key, action="updated",
                                                    allowed_authored_suffixes=policy_updates[(collection, key)]))
                if key not in before or key not in after:
                    edits.append(AuthorizedCardEdit(collection=collection, card_id=key,
                        action="added" if key not in before else "removed"))
        plan = dependent_planning.plan if dependent_planning is not None else refinalize_correction_plan(authoring_inputs.plan_proposal, parent_plan=authoring_inputs.prepared_plan,
            parent_selection=authoring_inputs.selection, parent_plan_proposal_sha256=kwargs["parent_plan_proposal_sha256"],
            selection=selection, depiction_key=inputs.depiction_key, library=run.library,
            offered_evidence_ids=offered, required_account_keys=required, allowed_account_keys=allowed)
        if isinstance(request, GuideCorrectionRequestV3):
            if protected_authoring is None or request.kind == "rank_coverage_reconciliation":
                raise CorrectionContractProblem("targeted_correction_requires_its_protected_entry_owner")
            authored = write_targeted_author_draft(run, request=request, protected_authoring=protected_authoring,
                basis=basis, owner_inputs=owner_inputs, selection=selection, plan=plan, edits=edits,
                packet={**packet, **extras}, lore_targets=targets,
                retained_link_derivation=retained_effective_link_derivation(protected_authoring, protected_authoring.artifact_roots),
                qualification=qualification,
                **({"dependent_planning": dependent_planning} if dependent_planning is not None else {}),
                max_turns=min(4, run.config.writer_turns))
        else:
            if qualification is not None:
                raise CorrectionContractProblem("historical_catalog_structural_return_requires_targeted_request")
            delta = prepare_structural_delta(authoring_inputs.bound_prose.draft, parent_selection=authoring_inputs.selection,
                selection=selection, edits=edits)
            authored = write_corrected_author_draft(run, original_draft_payload=authoring_inputs.original_draft_payload,
                prior_bound=authoring_inputs.bound_prose, plan_proposal=authoring_inputs.plan_proposal, parent_plan=authoring_inputs.prepared_plan,
                parent_selection=authoring_inputs.selection, parent_plan_proposal_sha256=kwargs["parent_plan_proposal_sha256"],
                plan=plan, selection=selection, delta=delta, packet={**packet, **extras}, lore_targets=targets,
                basis=basis, owner_inputs=owner_inputs,
                max_turns=min(4, run.config.writer_turns))
    setattr(run, "guide_output_stage", "saving_manuscript")
    persisted_receipt = (persist_historical_correction_receipt(run, protected=protected_authoring,
        qualification=qualification, operation=authored.receipt, page_id=selection.page_id)
        if qualification is not None else authored.receipt)
    run.save("correction/authoring-receipt.json", persisted_receipt.model_dump(mode="json"))
    run.save(f"editorial/{selection.page_id}/prepared-guide-plan.json", authored.plan.model_dump(mode="json"))
    run.save(f"editorial/{selection.page_id}/guide-bound-prose-0.json", authored.bound.model_dump(mode="json"))
    artifacts = save_guide_views(run, authored.prepared, revision=0, unlinked=authored.prepared.status == "links_pending")
    artifacts["binding_only_revalidation"] = authored.receipt.binding_only_revalidation
    authoring_ref = None
    current_state_path = None
    if owner_inputs is not None and "saved_output" in artifacts:
        from pipeline.research.guide_owner_inputs import (
            owner_producer_binding,
            persist_current_owner_inputs,
        )

        if protected_authoring is None:
            raise ValueError("Correction manuscript requires its qualified protected authoring recipe")
        predecessor = save_record(run, protected_authoring.recipe, category="protected-authoring", page_id=selection.page_id)
        producer: AuthoringProducer
        effective_ref = owner_producer_binding(run, "correction/authoring-receipt.json")
        if authored.effective_link_derivation is not None:
            effective_ref = save_record(run, authored.effective_link_derivation,
                category="effective-link-derivations", page_id=selection.page_id)
        if authored.targeted_producer is not None:
            assert isinstance(authored.receipt, GuideCorrectionAuthoringReceiptV2)
            producer = HostDerivationProducerV1(derivation="targeted_assembly", predecessors=[predecessor],
                receipt=owner_producer_binding(run, "correction/authoring-receipt.json"))
            draft_path = "correction/host-assembled-draft.json"
            run.save(draft_path, authored.bound.draft.model_dump(mode="json"))
            draft_ref = owner_producer_binding(run, draft_path)
        elif authored.writer_phase is not None:
            producer = native_producer(run, authored.writer_phase)
            draft_ref = producer.phase
        else:
            producer = HostDerivationProducerV1(derivation="cast_role_projection" if cast_role_return is not None else "binding_only", predecessors=[predecessor],
                receipt=owner_producer_binding(run, "correction/authoring-receipt.json"))
            draft_path = "correction/host-bound-draft.json"
            run.save(draft_path, authored.bound.draft.model_dump(mode="json"))
            draft_ref = owner_producer_binding(run, draft_path)
        authoring = GuideAuthoringArtifactsV1(page_id=selection.page_id, depiction_key=inputs.depiction_key,
            revision_key="0", producer=producer,
            selection=owner_producer_binding(run, f"editorial/{selection.page_id}/guide-selection.json"),
            plan_proposal=(dependent_planning.producer if dependent_planning is not None else protected_authoring.recipe.plan_proposal),
            prepared_plan=owner_producer_binding(run, f"editorial/{selection.page_id}/prepared-guide-plan.json"),
            draft=draft_ref, bound_prose=owner_producer_binding(run, f"editorial/{selection.page_id}/guide-bound-prose-0.json"),
            saved_output=GuideArtifactBinding.model_validate(artifacts["saved_output"]),
            link_state="pending" if authored.prepared.status == "links_pending" else "compiled",
            effective_links=(authored.receipt.effective_link_derivation if isinstance(authored.receipt, GuideCorrectionAuthoringReceiptV2) else
                             effective_ref), predecessor=predecessor,
            derivation_receipt=owner_producer_binding(run, "correction/authoring-receipt.json"))
        setattr(run, "guide_output_stage", "authoring_qualification")
        authoring_ref = qualify_output(run, authoring, owner=owner_inputs)
        setattr(run, "guide_output_stage", "owner_persistence")
        current_state_path = persist_current_owner_inputs(run, owner_inputs, depiction_key=inputs.depiction_key,
            authoring_artifacts=authoring, authoring_reference=authoring_ref)
        artifacts = progress_row(run, selection.page_id, {**artifacts, "owner_input_state": current_state_path})
    checks: dict[Check, str] = {"plan_finalization": "passed", "draft_preservation": "passed",
        "link_compilation": "failed" if authored.prepared.status == "links_pending" else "passed"}
    if rank_requirement_effects is not None:
        if not authored.receipt.binding_only_revalidation or authoring_ref is None or current_state_path is None:
            raise CorrectionContractProblem("rank_return_binding_commit_missing")
        checks["owner_validation"] = "passed"
    remaining, minimum = _guide_review_capacity(run, selection.page_id, 0, len(guide_review_views(authored.prepared.page)))
    if remaining < minimum:
        checks.update({"source_review": "stopped", "distinct_view_reader_reviews": "stopped",
            "publication_scope": "stopped"})
        return {**artifacts, "complete": False, "status": "incomplete", "review_pending": True,
            "human_approval": False, "blockers": [*basis.blockers, *authored.prepared.gaps,
                "Correction cannot cover the complete source-and-six-view review"]}, checks
    setattr(run, "guide_output_stage", "review")
    try:
        checked = review_guide(run, prepared_draft=authored.prepared, selection=selection, prepared_plan=authored.plan,
            basis=basis if owner_inputs is not None else replace(basis, source_packet=packet), cast=entries.cast, story_context=extras,
            **({"bound_prose": authored.bound, "plan_proposal": retained_plan_proposal, "entries": entries,
                "selection_proposal": proposal, "owner_inputs": owner_inputs,
                "current_delivery_records": authored.original_records or {}}
               if owner_inputs is not None else {}),
            aag_caption=retained_caption_component,
            max_turns=min(3, run.config.review_check_turns, remaining // minimum), phase_prefix="guide-review-0")
    except (ResearchRuntimeError, ValueError) as exc:
        # A stopped review cannot discard a manuscript already created. Its
        # ordinary projections are useful review deliverables, never a pass.
        checks.update({"source_review": "stopped", "distinct_view_reader_reviews": "stopped",
            "publication_scope": "stopped"})
        failed_row = {**artifacts, "complete": False, "status": "incomplete", "review_pending": True,
            "human_approval": False, "blockers": [*basis.blockers, *authored.prepared.gaps, str(exc)]}, checks
        if current_progress(run, selection.page_id).saved_outputs:
            return record_stage_failure(run, selection.page_id, "review", exc, failed_row[0]), checks
        return failed_row
    setattr(run, "guide_output_stage", "review_persistence")
    review_path = f"editorial/{selection.page_id}/guide-review-result-0.json"
    run.save(review_path, TypeAdapter(type(checked)).dump_python(checked, mode="json"))
    if authoring_ref is not None:
        reviewed_ref = record_review(run, authoring=authoring_ref, review_path=review_path,
            page_id=selection.page_id, owner=owner_inputs)
        current_state_path = persist_current_owner_inputs(run, owner_inputs, depiction_key=inputs.depiction_key,
            authoring_reference=authoring_ref, review_artifacts=reviewed_ref, current_state_path=current_state_path)
        artifacts = progress_row(run, selection.page_id, {**artifacts, "owner_input_state": current_state_path})
    checks["source_review"] = "passed" if checked.source_review.disposition == "pass" else "failed"
    checks["distinct_view_reader_reviews"] = "passed" if len(checked.reader_reviews) == 6 and all(
        item.review.disposition == "pass" for item in checked.reader_reviews) else "failed"
    passed = checked.passed and basis.ready
    if entries.cast is not None:
        from pipeline.research.guide_cast import validate_cast_publication

        checks["cast_validation"] = "stopped"
        if passed:
            verified = validate_cast_publication(cast(InstanceGuideV2, authored.prepared.page), entries.cast,
                field_proofs=cast_field_proofs(authored.bound.draft,
                    metadata_proofs=character_metadata_proofs(selection, entries)), library=run.library,
                offered_evidence_ids=offered | set(checked.offered_evidence_ids),
                offered_documents={run.library.record(eid)["document_id"] for eid in offered | set(checked.offered_evidence_ids)},
                semantic_review=checked.cast_semantic_review)
            run.save("correction/cast-publication.json", verified.model_dump(mode="json"))
            passed = verified.disposition == "pass"
            checks["cast_validation"] = "passed" if passed else "failed"
    checks["publication_scope"] = "passed" if passed else "failed"
    return {**artifacts, "complete": passed, "status": "preview_ready" if passed else "incomplete",
        "review_pending": False, "human_approval": False, "review": review_path,
        "blockers": list(dict.fromkeys([*basis.blockers, *checked.gaps])),
        "source_disposition": checked.source_review.disposition,
        "reader_dispositions": [item.review.disposition for item in checked.reader_reviews]}, checks


def _authored_return(run: _Run, inputs: LoadedCorrectionInputs, **kwargs: Any) -> tuple[dict[str, Any], dict[Check, str]]:
    try:
        return _compose_authored_return(run, inputs, **kwargs)
    except (ResearchRuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
        page_id = kwargs["selection"].page_id
        progress = current_progress(run, page_id)
        if not progress.saved_outputs and not progress.partial_artifacts:
            raise
        row = record_stage_failure(run, page_id, getattr(run, "guide_output_stage", "correction_authoring"), exc)
        return row, {"plan_finalization": "passed", "draft_preservation": "stopped",
                     "link_compilation": "stopped", "source_review": "stopped",
                     "distinct_view_reader_reviews": "stopped", "publication_scope": "stopped"}


def _entry_return_payload(entries: GuideEntries, *, retained_owner: Any = None) -> Any:
    """Keep the exact declared producer bytes for an unchanged accepted owner."""
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_owner_inputs import owner_state
    from pipeline.research.runtime import canonical_bytes

    if retained_owner is None:
        return TypeAdapter(GuideEntries).dump_python(entries, mode="json")
    retained_owner.validate()
    if retained_owner.provenance is None or owner_state(retained_owner.entries) != owner_state(entries):
        raise ValueError("Retained entry artifact differs from its accepted owner")
    original = verify_artifact_binding(retained_owner.provenance.producers.entries,
        retained_owner.artifact_roots).value
    if owner_state(TypeAdapter(GuideEntries).validate_json(canonical_bytes(original))) != owner_state(entries):
        raise ValueError("Retained entry producer differs from its qualified entries")
    return original


def _execute_child(run: _Run, inputs: LoadedCorrectionInputs, request: GuideCorrectionRequest,
                   admission: GuideCorrectionAdmission,
                   retained_source: RetainedEntrySourceResult | None = None,
                   accepted_checkpoint: QualifiedAcceptedEntryCheckpoint | None = None,
                   component_work: Any = None) -> dict[str, Any]:
    exclude_current_output(Path(run.directory))
    run.save("correction/request.json", request.model_dump(mode="json"))
    if supports_decision_context(request):
        run.save("correction/decision-context.json", request.decision_context.model_dump(mode="json"))
    run.save("correction/import.json", {"schema_version": "guide_correction_import.v1",
        "request_sha256": admission.request_sha256, "import_specification_sha256": admission.import_specification_sha256,
        "parent_manifest": inputs.parent_manifest.model_dump(mode="json"),
        "inputs": [role.model_dump(mode="json") for role in inputs.artifact_roles],
        "sources": inputs.source_bindings.model_dump(mode="json"), "import_sha256": inputs.import_sha256,
        "classification": "saved_research_correction_not_normal_discovery"})
    before = {(row.target_key, row.field_name): row.canonical_sha256 for row in admission.parent_records}
    after = dict(before)
    statuses: dict[Check, str] = {}
    row: dict[str, Any] = {"status": "incomplete", "complete": False, "blockers": []}
    owner_accepted = False
    rank_component = request.schema_version == "guide_correction_request.v8" and request.kind == "rank_coverage_return"
    prose_changed = False
    report = {"schema_version": "guide_correction_report.v2", "route": "research-guide-correction",
        "operation": "guide_correction", "catalog_state": "not_assembled",
        "run_id": run.run_id, "frozen_digest": run.manifest["frozen_digest"],
        "lineage": run.manifest["frozen"]["guide_correction_lineage"], "human_approval": False,
        "complete": False, "status": "incomplete", "pages": {request.page_id: row},
        "correction_receipt": "correction/successor.json", "backend": "codex_subscription"}
    run.state.transition("researching")
    try:
        from pipeline.research.guide_owner_inputs import persist_current_owner_inputs

        entries = inputs.entries
        retained_entries_owner = (accepted_checkpoint.owner_inputs
            if request.owner == "entries" and accepted_checkpoint is not None
            and accepted_checkpoint.next_stage in {"selection", "writing", "review"} else None)
        planning_public = None
        rank_requirement_effects = None
        caption_result = None
        public_return = None
        cast_role_result = None
        from pipeline.research.guide_correction_contracts import (
            CaptionReturnScope,
            CastRoleReturnScope,
            GuideCorrectionRequestV8,
            OwnerProseReturnScope,
            PublicAssessmentReturnScope,
            PublicSelectionReturnScope,
            SourceCoverageReturnScope,
        )

        if isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, SourceCoverageReturnScope):
            from pipeline.research.guide_owner_inputs import (
                owner_producer_binding,
                qualified_source_coverage_owner_inputs,
            )
            from pipeline.research.guide_source_coverage_revision import run_source_coverage_return

            component_request = owner_producer_binding(run, "correction/request.json")
            result = run_source_coverage_return(run, inputs.owner_inputs, request.work_scope,
                authority_binding=component_request, child_guides=inputs.child_guides,
                retained_source=component_work.retained_source)
            entries, proposal, selection = result.entries, inputs.selection_proposal, result.selection
            run.save(f"editorial/{request.page_id}/guide-entries.json", _entry_return_payload(entries))
            run.save(f"editorial/{request.page_id}/guide-selection.json", selection.model_dump(mode="json"))
            selected_owner_inputs = qualified_source_coverage_owner_inputs(run, inputs.owner_inputs, result,
                authority_binding=component_request, child_guides=inputs.child_guides,
                artifact_roots=component_work.artifact_roots, retained_source=component_work.retained_source)
            after.update(entry_owner_records(entries, page_id=request.page_id, include_coverage=True))
            statuses.update({"owner_validation": "passed", "source_qualification": "passed", "map_qualification": "passed"})
            owner_accepted = True
        elif isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, CastRoleReturnScope):
            from pipeline.research.guide_cast_role_return import (
                qualified_cast_role_owner_inputs,
                role_state_sha256,
                run_cast_role_return,
            )
            from pipeline.research.guide_owner_inputs import owner_producer_binding

            component_request = owner_producer_binding(run, "correction/request.json")
            from pipeline.research.guide_owner_inputs import _qualified_rank_component_from_bundle
            retained_rank = _qualified_rank_component_from_bundle(inputs.owner_inputs.provenance, inputs)
            role_rank_discharge = retained_rank.rank_discharge if retained_rank is not None else None
            cast_role_result = run_cast_role_return(run, inputs.owner_inputs, request.work_scope,
                authority_binding=component_request, rank_discharge=role_rank_discharge)
            entries, proposal, selection = cast_role_result.entries, inputs.selection_proposal, cast_role_result.selection
            run.save("correction/cast-role-return.json", cast_role_result.receipt.model_dump(mode="json"))
            run.save(f"editorial/{request.page_id}/guide-entries.json", _entry_return_payload(entries))
            run.save(f"editorial/{request.page_id}/guide-selection.json", selection.model_dump(mode="json"))
            selected_owner_inputs = qualified_cast_role_owner_inputs(run, inputs.owner_inputs, cast_role_result,
                authority_binding=component_request, artifact_roots=component_work.artifact_roots,
                rank_discharge=role_rank_discharge)
            after.update({(actor.id, "roles"): role_state_sha256(actor) for actor in entries.cast.actors
                if actor.id in request.work_scope.actor_role_revisions})
            statuses.update({"owner_validation": "passed", "source_qualification": "passed",
                "map_qualification": "passed", "selection_finalization": "passed"})
            owner_accepted = True
        elif isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, PublicAssessmentReturnScope):
            from pipeline.research.guide_component_checkpoints import (
                persist_accepted_component_checkpoint,
                run_public_assessment_return,
                validate_public_assessment_scope,
            )
            from pipeline.research.guide_owner_inputs import owner_producer_binding

            entries, proposal, selection = inputs.entries, inputs.selection_proposal, inputs.selection
            selected_owner_inputs = retained_entries_owner = inputs.owner_inputs
            run.save(f"editorial/{request.page_id}/guide-entries.json",
                _entry_return_payload(entries, retained_owner=selected_owner_inputs))
            run.save(f"editorial/{request.page_id}/guide-selection.json", selection.model_dump(mode="json"))
            _, assignment, _, _ = validate_public_assessment_scope(inputs, request.work_scope,
                roots=component_work.artifact_roots)
            persist_accepted_component_checkpoint(run, selected_owner_inputs,
                depiction_key=inputs.depiction_key, assignment=assignment)
            public_return = run_public_assessment_return(run, inputs, request.work_scope,
                authority_binding=owner_producer_binding(run, "correction/request.json"),
                artifact_roots=component_work.artifact_roots)
            public_return.validate()
            planning_public = public_return.public
            after[request.page_id, "public_selection"] = digest(planning_public.selection.model_dump(mode="json"))
            statuses.update({"owner_validation": "passed", "source_qualification": "passed", "selection_finalization": "passed"})
            if "map_qualification" in request.required_checks:
                statuses["map_qualification"] = "passed"
            owner_accepted = True
        elif isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, OwnerProseReturnScope):
            from pipeline.research.guide_owner_prose import owner_prose_correction_checkpoint

            _, checkpoint, _ = owner_prose_correction_checkpoint(inputs, request.work_scope, roots=component_work.artifact_roots)
            entries, proposal, selection = inputs.entries, inputs.selection_proposal, inputs.selection
            selected_owner_inputs = retained_entries_owner = checkpoint.owner_inputs
            statuses.update({"owner_validation": "failed", "source_qualification": "passed"})
        elif isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, PublicSelectionReturnScope):
            # Accepted source/selection must survive a settled rejected public pair.
            from pipeline.research.guide_component_checkpoints import (
                persist_accepted_component_checkpoint,
            )
            from pipeline.research.guide_owner_inputs import owner_producer_binding
            from pipeline.research.guide_public_selection_io import (
                _public_return_basis,
                public_selection_assignment_from_owner,
                run_public_selection_return,
            )
            run.save(f"editorial/{request.page_id}/guide-entries.json",
                _entry_return_payload(inputs.entries, retained_owner=inputs.owner_inputs))
            run.save(f"editorial/{request.page_id}/guide-selection.json", inputs.selection.model_dump(mode="json"))
            assignment = public_selection_assignment_from_owner(inputs.owner_inputs,
                basis=_public_return_basis(inputs), selection=inputs.selection, library=run.library)
            persist_accepted_component_checkpoint(run, inputs.owner_inputs,
                depiction_key=inputs.depiction_key, assignment=assignment)
            public_return = run_public_selection_return(run, inputs, request.work_scope,
                authority_binding=owner_producer_binding(run, "correction/request.json"),
                artifact_roots=component_work.artifact_roots)
            public_return.validate()
            entries, proposal, selection = inputs.entries, inputs.selection_proposal, inputs.selection
            selected_owner_inputs = retained_entries_owner = inputs.owner_inputs
            run.save(f"editorial/{request.page_id}/guide-entries.json",
                _entry_return_payload(entries, retained_owner=selected_owner_inputs))
            run.save(f"editorial/{request.page_id}/guide-selection.json", selection.model_dump(mode="json"))
            planning_public = public_return.public
            after[request.page_id, "public_selection"] = digest(planning_public.selection.model_dump(mode="json"))
            statuses.update({"owner_validation": "passed", "source_qualification": "passed",
                "selection_finalization": "passed"})
            if "map_qualification" in request.required_checks:
                statuses["map_qualification"] = "passed"
            owner_accepted = True
        elif isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, CaptionReturnScope):
            from pipeline.research.guide_caption import run_caption_return
            from pipeline.research.guide_owner_inputs import owner_producer_binding

            caption_result = run_caption_return(run, inputs, request.work_scope,
                authority_binding=owner_producer_binding(run, "correction/request.json"))
            entries, proposal, selection = inputs.entries, inputs.selection_proposal, inputs.selection
            retained_entries_owner = inputs.owner_inputs
            run.save(f"editorial/{request.page_id}/guide-entries.json",
                _entry_return_payload(entries, retained_owner=retained_entries_owner))
            run.save(f"editorial/{request.page_id}/guide-selection.json", selection.model_dump(mode="json"))
            # The caption owns no source or selector change. Preserve the exact
            # already qualified capability and original producer paths.
            selected_owner_inputs = retained_entries_owner
            statuses.update({"owner_validation": "stopped", "source_qualification": "passed"})
            if "map_qualification" in request.required_checks:
                statuses["map_qualification"] = "passed"
            owner_accepted = False
        elif isinstance(request, GuideCorrectionRequestV8):
            from pipeline.research.guide_owner_inputs import (
                owner_producer_binding,
                qualified_rank_component_owner_inputs,
            )
            from pipeline.research.guide_selection_corrections import run_rank_coverage_return

            component_request = owner_producer_binding(run, "correction/request.json")
            ranked = component_work.retained_rank if component_work is not None else None
            native_authority = component_request
            if ranked is None:
                ranked = run_rank_coverage_return(run, inputs, request.work_scope, authority_binding=component_request)
            else:
                from pipeline.research.guide_correction_contracts import (
                    ComponentWorkAuthorization,
                    verify_artifact_binding,
                )
                from pipeline.research.guide_selection_corrections import RankHostCompletionReceipt
                permission = ComponentWorkAuthorization.model_validate_json(canonical_bytes(
                    verify_artifact_binding(request.work_authorization, component_work.artifact_roots).value))
                native_authority = permission.transition.native_authority
                link = RankHostCompletionReceipt(native_derivation=permission.transition.rank_pair.derivation,
                    native_authority=native_authority, host_authority=component_request,
                    derivation_sha256=digest(ranked.receipt.model_dump(mode="json")))
                run.save("correction/rank-host-completion.json", link.model_dump(mode="json"))
            entries, proposal, selection = ranked.entries, ranked.proposal, ranked.selection
            rank_requirement_effects = ranked.requirement_effects
            run.save("correction/rank-selection-derivation.json", ranked.receipt.model_dump(mode="json"))
            run.save(f"editorial/{request.page_id}/guide-entries.json", _entry_return_payload(entries))
            run.save(f"editorial/{request.page_id}/guide-selection.json", selection.model_dump(mode="json"))
            selected_owner_inputs = qualified_rank_component_owner_inputs(run, inputs, ranked, authority_binding=component_request,
                native_authority_binding=native_authority)
            for coverage in proposal.coverage:
                after[coverage.section, "coverage"] = digest(coverage.model_dump(mode="json"))
            statuses.update({"owner_validation": "stopped", "source_qualification": "passed"})
            # The native pair is durable; the owned metadata return commits only
            # after its actual unchanged-body binding and authored state persist.
            owner_accepted = False
        elif isinstance(request, GuideProseCorrectionRequestV6):
            scope, checkpoint, _ = prose_correction_checkpoint(inputs)
            if scope != request.prose_scope:
                raise CorrectionContractProblem("correction_prose_checkpoint_stale")
            proposal, selection = inputs.selection_proposal, inputs.selection
            selected_owner_inputs = retained_entries_owner = checkpoint.owner_inputs
            statuses.update({"owner_validation": "failed", "source_qualification": "passed"})
        elif isinstance(request, GuidePublicReassessmentRequestV6):
            from pipeline.research.guide_public_selection import reassess_public_selection
            from pipeline.research.guide_public_selection_io import (
                public_selection_context_from_owner,
                public_selection_producer_receipt,
                qualify_public_selection,
            )

            scope, assignment, proposer = prewriting_public_reassessment_checkpoint(inputs)
            if scope != request.public_reassessment:
                raise CorrectionContractProblem("correction_public_reassessment_stale")
            proposal, selection = inputs.selection_proposal, inputs.selection
            selected_owner_inputs = retained_entries_owner = inputs.owner_inputs
            statuses.update({"owner_validation": "failed", "source_qualification": "passed"})
            accepted, prefix = reassess_public_selection(run, assignment=assignment, proposer=proposer,
                current_selection_context=public_selection_context_from_owner(selected_owner_inputs, selection=selection))
            receipt = public_selection_producer_receipt(run, assignment=assignment, selection_result=accepted,
                phase_prefix=prefix, proposal_binding=scope.prior_proposal)
            from pipeline.research.guide_owner_inputs import _current_root

            current = _current_root(run)
            planning_public = qualify_public_selection(receipt, owner=selected_owner_inputs,
                basis=authoring_basis_with_entry_dispositions(inputs.basis, proposal.questions,
                    library=run.library, offered_evidence_ids=set(selected_owner_inputs.authorized_original_ids),
                    entries=entries, selection=selection), selection=selection, library=run.library,
                roots={**inputs.artifact_roots, current.root_id: current.path},
                native_origins=selected_owner_inputs.provenance.native_origins)
            run.save(f"editorial/{request.page_id}/guide-public-selection-producers.json", receipt.model_dump(mode="json"))
            after[request.page_id, "public_selection"] = digest(receipt.model_dump(mode="json"))
            owner_accepted = True
            statuses["owner_validation"] = "passed"
        elif isinstance(request, GuideCorrectionRequestV6):
            scope, planning_public = prewriting_planning_checkpoint(inputs)
            if scope != request.planning_scope:
                raise CorrectionContractProblem("correction_planning_checkpoint_stale")
            proposal, selection = inputs.selection_proposal, inputs.selection
            selected_owner_inputs = retained_entries_owner = inputs.owner_inputs
            statuses.update({"owner_validation": "stopped", "source_qualification": "passed"})
            run.save("correction/prior-planning-checkpoint.json", {"schema_version": "planning_correction_checkpoint.v1",
                "request_sha256": admission.request_sha256, "scope": scope.model_dump(mode="json"),
                "historical_advisory_only": True, "fresh_normal_planner": True})
        elif request.owner == "selection":
            selected = _rank_return(run, inputs, request)
            proposal, selection = selected.proposal, selected.selection
            selected_owner_inputs = selected.owner_inputs
            for coverage in proposal.coverage:
                after[coverage.section, "coverage"] = digest(coverage.model_dump(mode="json"))
            statuses.update({"owner_validation": "passed", "source_qualification": "passed"})
        else:
            predecessor_options = {}
            scope_revisit = None
            if accepted_checkpoint is not None and accepted_checkpoint.next_stage == "entry_scope":
                from pipeline.research.guide_owner_inputs import owner_state
                from pipeline.research.guide_selection_proposals import SelectionPredecessor

                accepted_checkpoint.validate()
                scope_revisit = accepted_checkpoint.scope_revisit
                scope_revisit.validate(owner_inputs=inputs.owner_inputs, request=request)
                run.save("correction/retained-entry-owner.json", {"schema_version": "retained_entry_owner.v1",
                    "request_sha256": admission.request_sha256, "next_stage": "entry_scope", "fresh_native_entry": False,
                    "accepted_checkpoint": accepted_checkpoint.state.model_dump(mode="json"),
                    "accepted_successor": accepted_checkpoint.successor.model_dump(mode="json"),
                    "original_owner_check": accepted_checkpoint.owner_check.model_dump(mode="json"),
                    "entries_sha256": digest(owner_state(entries)), "checks": dict(accepted_checkpoint.checks)})
                run.save("correction/entry-scope-revisit.json", {"schema_version": "entry_scope_revisit.v1",
                    "request_sha256": admission.request_sha256, "recipe_sha256": scope_revisit._digest,
                    "candidate": scope_revisit.candidate_binding.model_dump(mode="json"),
                    "prior_scope": scope_revisit.scope_binding.model_dump(mode="json"),
                    "fresh_source_followup": False, "fresh_native_partition": False,
                    "fresh_scope_judgment_required": True})
                predecessor = accepted_checkpoint.selection_predecessor_bindings
                predecessor_options["selection_predecessor"] = SelectionPredecessor(proposal=predecessor["selection_proposal"],
                    entries=predecessor["entries"], selection=predecessor["selection"])
            if accepted_checkpoint is None or scope_revisit is not None:
                root = Path(__file__).resolve().parents[1] / "data/maps"
                maps = MapCatalog.load(root / "catalog-12.1.5.70961.json", root / "UiMap-12.1.5.70961.csv")
                corrected = run_entry_correction(run, inputs, request, map_catalog=maps,
                    source_followup=request.kind in {"missing_entry", "source_universe_growth"}
                        and retained_source is None and scope_revisit is None
                        and not is_map_only_entry_correction(inputs, request),
                    retained_source=retained_source, max_turns=run.config.targeted_research_turns,
                    **({"scope_revisit": scope_revisit} if scope_revisit is not None else {}))
                entries = corrected.entries
                for key in entry_owner_records(inputs.entries, page_id=request.page_id,
                        include_coverage=isinstance(request, GuideCorrectionRequestV7)
                            and isinstance(request.requalification_scope, ZoneEntryRequalificationScope)):
                    after.pop(key, None)
                after.update(entry_owner_records(entries, page_id=request.page_id,
                    include_coverage=isinstance(request, GuideCorrectionRequestV7)
                        and isinstance(request.requalification_scope, ZoneEntryRequalificationScope)))
                statuses.update({cast(Check, key): value for key, value in corrected.checks.items()})
                entry_inputs = corrected.owner_inputs
            else:
                from pipeline.research.guide_owner_inputs import owner_state
                from pipeline.research.guide_selection_proposals import SelectionPredecessor

                accepted_checkpoint.validate()
                if owner_state(inputs.entries) != owner_state(accepted_checkpoint.owner_inputs.entries):
                    raise CorrectionContractProblem("accepted_entry_checkpoint_changed")
                statuses.update({cast(Check, key): accepted_checkpoint.checks[key]
                    for key in ("owner_validation", "source_qualification", "map_qualification")})
                run.save("correction/retained-entry-owner.json", {"schema_version": "retained_entry_owner.v1",
                    "request_sha256": admission.request_sha256, "next_stage": accepted_checkpoint.next_stage, "fresh_native_entry": False,
                    "accepted_checkpoint": accepted_checkpoint.state.model_dump(mode="json"),
                    "accepted_successor": accepted_checkpoint.successor.model_dump(mode="json"),
                    "original_owner_check": accepted_checkpoint.owner_check.model_dump(mode="json"),
                    "entries_sha256": digest(owner_state(entries)), "checks": dict(accepted_checkpoint.checks)})
                if accepted_checkpoint.next_stage == "selection":
                    predecessor = accepted_checkpoint.selection_predecessor_bindings
                    predecessor_options["selection_predecessor"] = SelectionPredecessor(proposal=predecessor["selection_proposal"],
                        entries=predecessor["entries"], selection=predecessor["selection"])
                else:
                    statuses["plan_finalization"] = "passed"
                    run.save("correction/retained-guide-plan.json", {"schema_version": "retained_guide_plan.v1",
                        "request_sha256": admission.request_sha256, "fresh_native_plan": False,
                        "producer": accepted_checkpoint.planning_inputs.producer.model_dump(mode="json"),
                        "prepared_plan": accepted_checkpoint.planning_inputs.prepared_plan_binding.model_dump(mode="json"),
                        "plan_sha256": accepted_checkpoint.planning_inputs.plan.plan_sha256})
                    if accepted_checkpoint.next_stage == "review":
                        review = accepted_checkpoint.review_inputs
                        recipe = review.protected_authoring.recipe
                        run.save("correction/retained-author-draft.json", {
                            "schema_version": "retained_author_draft.v1", "request_sha256": admission.request_sha256,
                            "fresh_native_writer": False, "fresh_native_linker": False,
                            "recipe_sha256": digest(recipe.model_dump(mode="json")),
                            "author_draft": recipe.author_draft.model_dump(mode="json"),
                            "prepared_draft": recipe.prepared_draft.model_dump(mode="json"),
                            "native_payload_sha256": digest(review.raw_author_payload.model_dump(mode="json")),
                            "page_sha256": review.prepared_draft.page_sha256})
                entry_inputs = accepted_checkpoint.owner_inputs
            # Qualification of the owning decision is independent of later prose/review.
            owner_accepted = statuses["owner_validation"] == "passed"
            if entry_inputs is None:
                raise CorrectionContractProblem("correction_entry_return_missing_qualified_inputs")
            run.save(f"editorial/{request.page_id}/guide-entries.json",
                _entry_return_payload(entries, retained_owner=retained_entries_owner))
            if accepted_checkpoint is None or scope_revisit is not None:
                from pipeline.research.guide_owner_inputs import verified_current_owner_inputs

                # The owner returned its qualified native-derived state before
                # this host artifact existed. Bind the exact saved successor to
                # that seal before the selector consumes its producer recipe.
                entry_inputs = verified_current_owner_inputs(run, inputs.basis, entries, retained=entry_inputs)
            if accepted_checkpoint is None or (accepted_checkpoint.next_stage not in {"writing", "review"}
                    and accepted_checkpoint.selection_reconciliation is None):
                persist_current_owner_inputs(run, entry_inputs, depiction_key=inputs.depiction_key)
            if accepted_checkpoint is not None and accepted_checkpoint.next_stage in {"writing", "review"}:
                proposal, selection = entry_inputs.selection_proposal, entry_inputs.selection
                selected_owner_inputs = entry_inputs
            else:
                selected = selection_phase(run, inputs.basis, entries, child_guides=inputs.child_guides,
                    phase_name="correction-entry-selection", max_turns=run.config.targeted_research_turns,
                    retained_selection_questions=tuple(inputs.selection_proposal.questions) if inputs.selection_proposal else (),
                    decision_context_sha256=(digest(request.decision_context.model_dump(mode="json"))
                        if supports_decision_context(request) else None),
                    owner_inputs=entry_inputs, retained_owner_inputs=inputs.owner_inputs,
                    **({"selection_reconciliation_scope": accepted_checkpoint.selection_reconciliation}
                       if accepted_checkpoint is not None and accepted_checkpoint.selection_reconciliation is not None else {}),
                    **predecessor_options)
                proposal, selection = selected.proposal, selected.selection
                selected_owner_inputs = selected.owner_inputs
        if accepted_checkpoint is not None and accepted_checkpoint.selection_reconciliation is not None:
            if (not selection.inventory_complete or selection.inventory_gaps
                    or proposal == inputs.selection_proposal or selection == inputs.selection):
                raise CorrectionContractProblem("accepted_selection_reconciliation_unresolved_or_unchanged")
        owner_accepted = statuses["owner_validation"] == "passed"
        run.save(f"editorial/{request.page_id}/guide-entries.json",
            _entry_return_payload(entries, retained_owner=retained_entries_owner))
        run.save(f"editorial/{request.page_id}/guide-selection.json", selection.model_dump(mode="json"))
        run.save("correction/selection-proposal.json", proposal.model_dump(mode="json"))
        statuses["selection_finalization"] = "passed"
        owner_inputs = selected_owner_inputs
        if owner_inputs is None:
            raise CorrectionContractProblem("correction_owner_return_missing_qualified_inputs")
        if caption_result is None and cast_role_result is None and not rank_component:
            persist_current_owner_inputs(run, owner_inputs, depiction_key=inputs.depiction_key)
        if isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, SourceCoverageReturnScope) and not result.ready:
            raise CorrectionContractProblem("component_source_coverage_still_required")
        if isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, SourceCoverageReturnScope) and component_work.metadata["public_pairs_remaining"] < 1:
            raise CorrectionContractProblem("component_work_public_allowance_exhausted")
        basis = authoring_basis_with_entry_dispositions(inputs.basis, proposal.questions,
            library=run.library, offered_evidence_ids=set(owner_inputs.authorized_original_ids),
            entries=entries, selection=selection)
        row, author_checks = _authored_return(run, inputs, basis=basis, entries=entries, request=request,
            selection=selection, proposal=proposal, owner_inputs=owner_inputs,
            rank_requirement_effects=rank_requirement_effects, caption_return=caption_result, cast_role_return=cast_role_result,
            **({"planning_inputs": accepted_checkpoint.planning_inputs}
               if accepted_checkpoint is not None and accepted_checkpoint.next_stage in {"writing", "review"} else {}),
            **({"review_inputs": accepted_checkpoint.review_inputs}
               if accepted_checkpoint is not None and accepted_checkpoint.next_stage == "review" else {}),
            **({"public_selection_max_pairs": 0 if public_return is not None else component_work.metadata["public_pairs_remaining"]}
               if component_work is not None else {}),
            **({"public_selection_max_pairs": 1}
               if accepted_checkpoint is not None and accepted_checkpoint.selection_reconciliation is not None else {}),
            **({"public_selection_receipt": planning_public.receipt} if planning_public is not None else {}))
        report["pages"][request.page_id] = row
        statuses.update(author_checks)
        if rank_component:
            owner_accepted = statuses.get("owner_validation") == "passed"
        if caption_result is not None:
            owner_accepted = statuses.get("owner_validation") == "passed"
            if owner_accepted:
                from pipeline.research.guide_caption import caption_body_display_view

                current_prepared = _saved_prepared(run, row)
                if current_prepared is None:
                    raise CorrectionContractProblem("caption_return_committed_page_missing")
                after[request.page_id, "caption"] = digest(caption_result.prepared_caption.model_dump(mode="json"))
                after[request.page_id, "body_page"] = digest(caption_body_display_view(current_prepared.page))
        if isinstance(request, GuideProseCorrectionRequestV6) or (isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, OwnerProseReturnScope)):
            owner_accepted = row.get("complete") is True
            statuses["owner_validation"] = "passed" if owner_accepted else "failed"
            fresh = _saved_prepared(run, row)
            if fresh is not None:
                from pipeline.research.guide_authoring import authored_fields

                after.update({(path, "prose"): digest(text) for path, text in authored_fields(fresh.page).items()})
        if isinstance(request, GuideCorrectionRequestV6):
            owner_accepted = statuses.get("owner_validation") == "passed"
            if owner_accepted:
                prefix = f"editorial/{request.page_id}/"
                after[request.page_id, "plan_proposal"] = digest(json.loads((run.directory / (prefix + "guide-plan-0.json")).read_bytes())["payload"])
                after[request.page_id, "prepared_plan"] = digest(json.loads((run.directory / (prefix + "prepared-guide-plan.json")).read_bytes()))
        # Report the manifested manuscript before a later owner-state write can
        # fail. This records saved prose, independently of review acceptance.
        current_draft = _saved_prepared(run, row)
        if cast_role_result is not None and current_draft is not None:
            from pipeline.research.guide_authoring import (
                BoundAuthorProse,
                decode_prepared_guide_plan,
            )
            from pipeline.research.guide_cast_role_return import role_preserved_records
            prefix = f"editorial/{request.page_id}/"
            bound = BoundAuthorProse.model_validate_json((run.directory / (prefix + "guide-bound-prose-0.json")).read_bytes())
            plan = decode_prepared_guide_plan(json.loads((run.directory / (prefix + "prepared-guide-plan.json")).read_bytes()))
            preserved = role_preserved_records(entries, selection, bound.draft, inputs.plan_proposal,
                plan, request.work_scope.actor_role_revisions)
            after.update({(request.page_id, "retained_author_payload" if key == "raw_author_payload" else key): value
                for key, value in preserved.items()})
        if inputs.bound_prose is None:
            prose_changed = current_draft is not None
        elif current_draft is not None:
            from pipeline.research.guide_authoring import authored_fields
            from pipeline.research.guide_correction_authoring import _stable_field

            prior_page = inputs.bound_prose.draft.page
            prose_changed = ({_stable_field(prior_page, path): text for path, text in authored_fields(prior_page).items()}
                != {_stable_field(current_draft.page, path): text for path, text in authored_fields(current_draft.page).items()})
        if row.get("owner_input_state"):
            persist_current_owner_inputs(run, owner_inputs, depiction_key=inputs.depiction_key,
                current_state_path=row["owner_input_state"])
    except (ResearchRuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
        row = record_stage_failure(run, request.page_id, getattr(run, "guide_output_stage", "correction_owner"), exc, row)
        report["pages"][request.page_id] = row
        row["blockers"] = list(dict.fromkeys([*row.get("blockers", []), str(exc)]))
        row.update(status="incomplete", complete=False, error_type=type(exc).__name__)
        run.save("correction/stop.json", {"error_type": type(exc).__name__, "reason": str(exc),
            "owner_accepted": owner_accepted})
    if request.kind in {"public_selection_return", "public_assessment_return"}:
        from pipeline.research.guide_component_checkpoints import persist_component_attempt
        persist_component_attempt(run, request, owner_accepted=owner_accepted,
            stop_reason="; ".join(row.get("blockers", [])) or None)
    run.save("correction/source-return.json", {"schema_version": "guide_correction_source_return.v1",
        "prior_source_bindings": inputs.source_bindings.model_dump(mode="json"),
        "result_reader_view_digest": run.library.view_digest,
        "result_reader": run.library.manifest(),
        "original_import_sha256": inputs.import_sha256})
    checks = tuple(_check(run, name, statuses.get(name, "stopped"), details={
        "request_sha256": admission.request_sha256, "page": row.get("page"), "review": row.get("review"),
        "owning_result": "accepted" if owner_accepted else "blocked",
        **({"retained_entry_owner_receipt": "correction/retained-entry-owner.json"}
            if accepted_checkpoint is not None else {})}) for name in request.required_checks)
    unfinished_checks = [item.check for item in checks if item.status != "passed"]
    if row.get("complete") is True and unfinished_checks:
        row.update(complete=False, status="incomplete", blockers=list(dict.fromkeys([
            *row.get("blockers", []), "Requested correction checks remain unfinished: " + ", ".join(unfinished_checks)])))
        report["pages"][request.page_id] = row
    from pipeline.research.guide_correction_contracts import GuideComponentChange

    change_model = (GuideComponentChange if isinstance(request, GuideCorrectionRequestV8)
        else GuideProseChange if isinstance(request, GuideProseCorrectionRequestV6)
        else GuidePublicReassessmentChange if isinstance(request, GuidePublicReassessmentRequestV6)
        else GuidePlanningChange if isinstance(request, GuideCorrectionRequestV6) else GuideCorrectionChange)
    changes = tuple(change_model(target_key=key[0], field_name=cast(MutationField, key[1]),
        before_sha256=before.get(key), after_sha256=after.get(key)) for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key))
    output_paths = [value for key, value in row.items() if key in {"page", "prepared_draft", "review"} and isinstance(value, str)]
    from pipeline.research.guide_correction_contracts import GuideComponentSuccessorV3

    successor_model = (GuideComponentSuccessorV3 if isinstance(request, GuideCorrectionRequestV8)
        else GuideProseSuccessorV2 if isinstance(request, GuideProseCorrectionRequestV6)
        else GuidePublicReassessmentSuccessorV2 if isinstance(request, GuidePublicReassessmentRequestV6)
        else GuideDecisionSuccessorV2 if isinstance(request, GuideCorrectionRequestV6) else GuideDecisionSuccessor)
    receipt = successor_model(request_sha256=admission.request_sha256,
        import_specification_sha256=admission.import_specification_sha256, parent_run_id=request.parent_run_id,
        correction_root_run_id=request.correction_root_run_id, child_run_id=run.run_id, page_id=request.page_id,
        owner=request.owner, kind=request.kind, owner_decision="accepted" if owner_accepted else "blocked",
        selected_result="successor" if owner_accepted else "parent", changes=changes,
        preserved_records=request.preserved_records, source_additions=(_artifact(run, "correction/source-return.json"),), reuse_receipts=tuple(
            _artifact(run, name) for name in ("correction/retained-entry-owner.json", "correction/rank-selection-receipt.json", "correction/authoring-receipt.json",
                "correction/retained-entry-source-reuse.json", "correction/implementation-retest-authority.json",
                "correction/implementation-retest-accounting.json", "correction/retest-map-source-audit.json",
                "correction/map-source-audit.json", "correction/map-offer-witness-reconciliation.json")
            if name in run.manifest["artifacts"]), output_artifacts=tuple(_artifact(run, name) for name in output_paths),
        checks=checks, prose_changed=prose_changed,
        binding_only_revalidation=row.get("binding_only_revalidation", request.kind == "rank_coverage_reconciliation"))
    try:
        validate_decision_successor(receipt, request, admission=admission,
            roots={**inputs.artifact_roots, "child": run.directory}, before_records=before, after_records=after)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        # A rejected receipt is diagnostic data, never an accepted successor.
        # Preserve the original stage failure and still settle the stopped run.
        run.save("correction/successor-validation-failed.json", {
            "error_type": type(exc).__name__, "reason": str(exc), "candidate_receipt": receipt.model_dump(mode="json"),
            "original_stop": "correction/stop.json" if "correction/stop.json" in run.manifest["artifacts"] else None})
        row.update(complete=False, status="incomplete", blockers=list(dict.fromkeys([
            *row.get("blockers", []), "Successor receipt validation failed: " + str(exc)])))
        report.update(complete=False, status="incomplete", source_view_digest=run.library.view_digest)
        report["pages"][request.page_id] = row
        run.save("guide-report.json", report)
        raise
    run.save("correction/successor.json", receipt.model_dump(mode="json"))
    report.update(complete=row.get("complete") is True, status=row["status"], source_view_digest=run.library.view_digest)
    run.save("guide-report.json", report)
    run.state.transition("preview_ready" if report["complete"] else "incomplete")
    return report


@historical_verification_operation
def execute_guide_correction(request_path: Path, parent_root: Path, seed_root: Path, *,
        settings: AISettings, campaign_root: Path,
        lineage_roots: Mapping[str, Path] | None = None,
        implementation_retest: Path | None = None,
        development_cycle: Path | None = None,
        authorized_continuation: Path | None = None,
        owner_input_bundle: Path | None = None) -> ResearchExecutionResult:
    """Validate before dispatch, then recover only the identical original child."""
    from pipeline.research.archive_read_context import require_live_archive_access

    require_live_archive_access()
    request = parse_correction_request_json(Path(request_path).read_bytes())
    from pipeline.research.guide_correction_contracts import (
        CaptionReturnScope,
        CastRoleReturnScope,
        GuideCorrectionRequestV8,
        OwnerProseReturnScope,
        PublicAssessmentReturnScope,
        PublicSelectionReturnScope,
        SourceCoverageReturnScope,
    )
    if sum(value is not None for value in (implementation_retest, development_cycle, authorized_continuation)) > 1:
        raise CorrectionContractProblem("correction_execution_authorities_mutually_exclusive")
    if isinstance(request, GuideCorrectionRequestV8) and any(value is not None for value in (
            implementation_retest, development_cycle, authorized_continuation)):
        raise CorrectionContractProblem("component_work_has_its_own_current_permission")
    config = request.execution.configuration
    if config["publication_format"] != "guide-v2" or config["compare_direct"]:
        raise CorrectionContractProblem("correction_requires_scoped_guide_v2")
    directory = Path(request.execution.output_path).resolve()
    runtime_path = directory / "runtime-state.json"
    if runtime_path.is_file() and json.loads(runtime_path.read_bytes()).get("state") in {
            "complete", "incomplete", "preview_ready", "superseded"}:
        raise ResearchRuntimeError("Correction is terminal; inspect its saved result rather than resetting the child")
    campaign_path = Path(campaign_root) / f"{request.execution.campaign_id}.json"
    campaign = json.loads(campaign_path.read_bytes())
    if (campaign.get("schema_version") != "codex_subscription_ledger.v1"
            or campaign.get("campaign_id") != request.execution.campaign_id
            or campaign.get("max_calls") != request.execution.campaign_max_calls
            or campaign.get("max_tokens") != request.execution.campaign_max_tokens):
        raise CorrectionContractProblem("correction_existing_campaign_mismatch")
    if campaign.get("blocked") or any(row.get("status") in {"dispatched", "outcome_unknown"}
            for row in campaign.get("operations", {}).values()):
        raise ResearchRuntimeError("Existing campaign has an unresolved execution; correction dispatch blocked")
    if isinstance(request, GuideCorrectionRequestV8):
        # Fail malformed launch envelopes before reconstructing saved research.
        component_work_artifact_roots(request, request_path,
            roots=lineage_roots or {}, lineage_roots=lineage_roots, resolve_transitions=False)
    input_options: dict[str, Any] = {"owner_input_bundle": owner_input_bundle} if owner_input_bundle is not None else {}
    if isinstance(request, GuideCorrectionRequestV8):
        from pipeline.research.guide_correction_inputs import load_accepted_component_inputs

        if owner_input_bundle is not None:
            raise CorrectionContractProblem("component_work_requires_its_exact_accepted_input_recipe")
        inputs = load_accepted_component_inputs(parent_root, request.page_id, seed_root=seed_root,
            lineage_roots=lineage_roots or {}, work_scope=request.work_scope)
    else:
        inputs = load_parent_inputs(parent_root, request.page_id, seed_root=seed_root,
            lineage_roots=lineage_roots or {}, **input_options)
    snapshot = inputs.correction_snapshot(request.owner, campaign_id=request.execution.campaign_id,
        campaign_max_calls=request.execution.campaign_max_calls, campaign_max_tokens=request.execution.campaign_max_tokens,
        include_entry_coverage=isinstance(request, GuideCorrectionRequestV8) or isinstance(request, GuideCorrectionRequestV7)
            and isinstance(request.requalification_scope, ZoneEntryRequalificationScope),
        component_work_scope=request.work_scope if isinstance(request, GuideCorrectionRequestV8) else None)
    roots = dict(inputs.artifact_roots)
    sidecar_roots = {request.justification_artifact.root_id, request.adjudication_artifact.root_id}
    if isinstance(request, GuideCorrectionRequestV8):
        current_id = request.work_authorization.root_id
        roots, current_permission = component_work_artifact_roots(request, request_path,
            roots=roots, lineage_roots=lineage_roots)
    elif authorized_continuation is None or sidecar_roots == {"authorization"}:
        # Ordinary requests and legacy continuations use this current sidecar
        # alias. New continuations declare authorized-continuation separately,
        # so their historical authorization root must remain unchanged.
        roots["authorization"] = Path(request_path).resolve().parent
    elif "authorization" in sidecar_roots:
        raise CorrectionContractProblem("authorized_continuation_mixed_authorization_namespace")
    continuation = None
    accepted_checkpoint = None
    if authorized_continuation is not None:
        continuation_authority = parse_authorized_continuation_authority_json(Path(authorized_continuation).read_bytes())
        continuation_roots = {**roots, **authorized_continuation_roots(Path(authorized_continuation), campaign_path, request,
            predecessor=continuation_authority.predecessor)}
        selected_bundle = continuation_authority.owner_input_bundle
        if owner_input_bundle is None or (Path(continuation_roots[selected_bundle.root_id]) / selected_bundle.path).resolve() != Path(owner_input_bundle).resolve():
            raise CorrectionContractProblem("authorized_continuation_owner_bundle_changed")
        if isinstance(continuation_authority, AuthorizedContinuationAuthorityV3):
            accepted_checkpoint = qualify_accepted_entry_checkpoint(inputs)
        continuation = qualify_authorized_continuation(continuation_authority, request=request,
            campaign_path=campaign_path, roots=continuation_roots, work_checkpoint=accepted_checkpoint)
        # Qualification authenticates one complete historical/current namespace.
        # Admission and later archive consumers must use that same namespace.
        roots = dict(continuation.artifact_roots)
    component_work = None
    if isinstance(request, GuideCorrectionRequestV8):
        from types import SimpleNamespace

        from pipeline.research.guide_correction_cycle import qualify_component_work
        from pipeline.research.guide_source_coverage_revision import (
            validate_source_coverage_return_scope,
        )

        component_sources = (SimpleNamespace(coordinate_observation=lambda key: inputs.provider_index.coordinate_observation(key, inputs.library),
            quest_start_observation=lambda key: inputs.provider_index.quest_start_observation(key, inputs.library))
            if isinstance(request.work_scope, SourceCoverageReturnScope) else None)
        component_work = qualify_component_work(request, owner_inputs=inputs.owner_inputs,
            campaign_path=campaign_path, roots=roots, sources=component_sources,
            component_inputs=inputs)
        if isinstance(request.work_scope, SourceCoverageReturnScope):
            sources = SimpleNamespace(coordinate_observation=lambda key: inputs.provider_index.coordinate_observation(key, inputs.library),
                quest_start_observation=lambda key: inputs.provider_index.quest_start_observation(key, inputs.library))
            validate_source_coverage_return_scope(inputs.owner_inputs, request.work_scope, sources=sources)
            if current_permission.transition is not None and current_permission.transition.kind == "finish_accepted_native":
                from dataclasses import replace

                from pipeline.research.guide_source_coverage_revision import (
                    qualify_accepted_source_return,
                )

                accepted = qualify_accepted_source_return(inputs.owner_inputs, current_permission.transition.native_authority,
                    current_permission.transition.source_phase, roots=roots, library=inputs.library, sources=sources,
                    native_origins=inputs.owner_inputs.provenance.native_origins)
                accepted.validate(request, request.work_scope)
                component_work = replace(component_work, retained_source=accepted)
        elif isinstance(request.work_scope, CastRoleReturnScope):
            from pipeline.research.guide_cast_role_return import validate_cast_role_return_scope
            validate_cast_role_return_scope(inputs.owner_inputs, request.work_scope, library=inputs.library)
        elif isinstance(request.work_scope, PublicAssessmentReturnScope):
            from pipeline.research.guide_component_checkpoints import (
                validate_public_assessment_scope,
            )
            validate_public_assessment_scope(inputs, request.work_scope, roots=roots)
        elif isinstance(request.work_scope, OwnerProseReturnScope):
            from pipeline.research.guide_owner_prose import owner_prose_correction_checkpoint
            owner_prose_correction_checkpoint(inputs, request.work_scope, roots=roots)
        elif isinstance(request.work_scope, PublicSelectionReturnScope):
            from pipeline.research.guide_public_selection_io import (
                validate_public_selection_return_scope,
            )

            validate_public_selection_return_scope(inputs, request.work_scope, roots=roots)
        elif isinstance(request.work_scope, CaptionReturnScope):
            from pipeline.research.guide_caption import validate_caption_return_scope

            validate_caption_return_scope(inputs, request.work_scope, authority_binding=GuideArtifactBinding(
                root_id=current_id, path=Path(request_path).name, raw_sha256=sha256(Path(request_path).read_bytes()).hexdigest(),
                canonical_payload_sha256=digest(request.model_dump(mode="json"))))
        else:
            from pipeline.research.guide_selection_corrections import (
                validate_rank_coverage_return_scope,
            )

            # Domain validation binds its real source review, plan/body and
            # exact warning targets; the manifested request is checked at run.
            validate_rank_coverage_return_scope(inputs, request.work_scope, authority_binding=GuideArtifactBinding(
                root_id=current_id, path=Path(request_path).name, raw_sha256=sha256(Path(request_path).read_bytes()).hexdigest(),
                canonical_payload_sha256=digest(request.model_dump(mode="json"))))
    ordinary_review_inputs = None
    if (continuation is None and inputs.raw_review is None and inputs.prepared_draft is not None
            and request.owner == "entries" and request.parent_run_id == request.correction_root_run_id):
        from pipeline.research.guide_correction_contracts import verify_artifact_binding
        from pipeline.research.guide_owner_inputs import qualified_loaded_review_inputs

        parent_manifest = verify_artifact_binding(request.parent_manifest, roots).value
        if "guide_correction_lineage" not in parent_manifest["frozen"]:
            ordinary_review_inputs = qualified_loaded_review_inputs(inputs)
    admission = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=time.time(),
        authorized_continuation=continuation, protected_authoring=inputs.protected_authoring,
        ordinary_review_inputs=ordinary_review_inputs, component_work=component_work)
    if request.owner == "entries" and accepted_checkpoint is None and component_work is None:
        prepare_entry_correction(inputs, request, source_followup=request.kind in {"missing_entry", "source_universe_growth"})
    elif supports_decision_context(request):
        # The same resolver used by admission fixes the selection owner's baseline.
        if build_decision_context(inputs, request.owner).context != request.decision_context:
            raise CorrectionContractProblem("correction_decision_context_stale")
    cycle = None
    if development_cycle is not None:
        cycle_authority = DevelopmentCycleAuthority.model_validate_json(Path(development_cycle).read_bytes())
        cycle_roots = {**roots, **development_cycle_roots(Path(development_cycle), campaign_path, request,
            predecessor=cycle_authority.predecessor)}
        cycle = qualify_development_cycle(cycle_authority, request=request, campaign_path=campaign_path, roots=cycle_roots)
    if not settings.provider_ready:
        raise ResearchRuntimeError("Qualified Codex subscription execution is unavailable")
    ledger = CodexCampaignLedger(campaign_path, request.execution.campaign_id,
        max_calls=request.execution.campaign_max_calls, max_tokens=request.execution.campaign_max_tokens, require_existing=True)
    client = CodexResearchClient(ledger, executable=settings.codex_executable,
        model=request.execution.profile.model, reasoning_effort=request.execution.profile.reasoning_effort,
        timeout_seconds=request.execution.profile.request_timeout_seconds,
        max_input_tokens=admission.configuration.max_input_tokens,
        max_output_tokens=admission.configuration.max_output_tokens,
        input_counter=CodexTokenEstimate(request.execution.profile.model))
    if execution_profile(client) != request.execution.profile:
        raise CorrectionContractProblem("correction_qualified_execution_profile_changed")
    retest = None
    retained_source = None
    if cycle is not None and cycle.authority.retained_source_checkpoint is not None:
        retained_source = load_cycle_entry_source(inputs, cycle)
    if implementation_retest is not None:
        authority = ImplementationRetestAuthority.model_validate_json(Path(implementation_retest).read_bytes())
        retest_roots = {**roots, **implementation_retest_roots(Path(implementation_retest), campaign_path, request,
            authority=authority)}
        retest = qualify_implementation_retest(authority, request=request, campaign_path=campaign_path, roots=retest_roots,
            original_owner=inputs.owner_inputs)
        if request.owner != "entries":
            raise CorrectionContractProblem("implementation_retest_requires_supported_entry_source_reuse")
        if retest.metadata.get("original_accepted_owner_only") is None:
            retained_source = (load_cycle_retest_entry_source(inputs, retest)
                if retest.metadata.get("inherited_development_cycle") is not None else
                load_retained_entry_source(inputs, Path(retest.metadata["original_output_path"]), retest))
    if retained_source is not None:
        validate_retained_map_audit_context(request, retained_source, before_view=inputs.library.source_view,
            registry_sha256=inputs.source_bindings.registry_sha256)
    shared_allocation = component_work.metadata["shared_original_allocation"] if component_work is not None else None
    if component_work is None and retest is None and cycle is None and continuation is None and inputs.owner_inputs is not None:
        from pipeline.research.guide_correction_runtime import _claim_directory

        ordinary_claim = _claim_directory(campaign_path, request) / "claim.json"
        # Historical claims keep their exact old bootstrap recipe. Every new
        # ordinary complete-owner claim uses the original pool, even when this
        # is its first child and no group has been registered yet.
        if not ordinary_claim.is_file() or "shared_original_allocation" in json.loads(ordinary_claim.read_bytes()):
            shared_allocation = shared_original_correction_allocation(inputs.owner_inputs, request, campaign_path)
            if any(request.execution.configuration[name] > limit for name, limit in shared_allocation["remaining"].items()):
                raise CorrectionContractProblem("correction_shared_original_allocation_expanded")
    claim = claim_correction(request, admission, campaign_path=campaign_path, execution_record=_settings(client),
        retest_authority=retest, development_cycle=cycle, authorized_continuation=continuation,
        shared_original_allocation=shared_allocation, component_work=component_work)
    # Only a previously authenticated prefix allocation opts this root in.
    if shared_allocation is not None:
        ledger.bind_shared_allocation(shared_allocation["parent_manifest_sha256"],
            ancestor_run_id=shared_allocation["ancestor_run_id"],
            members=[*shared_allocation["linked_roots"], request.execution.child_run_id],
            max_calls=shared_allocation["original_max_calls"], max_tokens=shared_allocation["original_max_tokens"],
            active_child_run_id=request.execution.child_run_id)
    else:
        ledger.join_shared_allocation(request.execution.child_run_id, request.root_manifest.raw_sha256,
            authenticated_parent_run_id=inputs.parent_run_id)
    directory = admission.canonical_output_path
    verify_correction_output_paths(directory)
    with run_lock(directory / "stage-ownership"):
        current = json.loads(campaign_path.read_bytes())
        bootstrap = claim.bootstrap()
        from pipeline.research.guide_correction_contracts import verify_artifact_binding

        parent_quality = verify_artifact_binding(request.parent_manifest, roots).value["frozen"].get("guide_quality_policy")
        quality_options = {"quality_contract": parent_quality} if parent_quality is not None else {}
        prepared = _preparation_inputs(inputs.source_seed_path.parent, directory, client, ledger,
            request.execution.child_run_id, admission.configuration, bootstrap, **quality_options)
        finish_correction_bootstrap(directory, frozen=prepared.frozen, source_manifest=prepared.manifest_bytes,
            snapshot_name=prepared.snapshots.name, snapshot_bytes=prepared.snapshots.read_bytes(),
            ledger_run_present=request.execution.child_run_id in current.get("runs", {}),
            ledger_operation_present=any(op.get("run") == request.execution.child_run_id
                for op in current.get("operations", {}).values()))
        run = _prepare(inputs.source_seed_path.parent, directory, client, ledger, request.execution.child_run_id,
            admission.configuration, resume=True, correction=bootstrap, **quality_options)
        try:
            if component_work is not None:
                # Reuse the exact admitted namespace throughout execution and export.
                run.qualified_artifact_roots = dict(component_work.artifact_roots)
            restore_parent_inputs(run.sources, inputs)
            if getattr(inputs, "accepted_component_normalization", None) is not None:
                run.save("correction/accepted-component-inputs.json", inputs.accepted_component_normalization)
            if component_work is not None:
                from pipeline.research.guide_correction_contracts import (
                    ComponentWorkAuthorization,
                    verify_artifact_binding,
                )

                for binding, name in ((request.work_authorization, "correction/component-work-authority.json"),
                        (request.work_review, "correction/component-work-review.json")):
                    verify_artifact_binding(binding, roots)
                    run.save_exact(name, (Path(roots[binding.root_id]) / binding.path).read_bytes())
                run.save("correction/component-work-accounting.json", component_work.metadata)
                if request.kind == "public_assessment_return":
                    binding = request.work_scope.assessment_permission
                    verify_artifact_binding(binding, roots)
                    run.save_exact("correction/public-assessment-permission.json",
                        (Path(roots[binding.root_id]) / binding.path).read_bytes())
                if request.kind == "public_selection_return":
                    binding = request.work_scope.new_pair_permission
                    verify_artifact_binding(binding, roots)
                    run.save_exact("correction/public-pair-permission.json",
                        (Path(roots[binding.root_id]) / binding.path).read_bytes())
                permission = ComponentWorkAuthorization.model_validate_json((run.directory / "correction/component-work-authority.json").read_bytes())
                if permission.transition is not None:
                    binding = permission.transition.diagnosis
                    verify_artifact_binding(binding, roots)
                    run.save_exact("correction/component-technical-diagnosis.json", (Path(roots[binding.root_id]) / binding.path).read_bytes())
                if permission.deadline.kind == "explicit_extension":
                    binding = permission.deadline.permission
                    verify_artifact_binding(binding, roots)
                    run.save_exact("correction/component-deadline-permission.json", (Path(roots[binding.root_id]) / binding.path).read_bytes())
            if shared_allocation is not None:
                run.save("correction/shared-original-allocation.json", shared_allocation)
            if isinstance(request, GuideCorrectionRequestV3) and request.authoring_approval is not None:
                from pipeline.research.guide_correction_authoring import (
                    archive_targeted_authoring_approval,
                )

                archive_targeted_authoring_approval(run, request, roots=roots)
            if continuation is not None:
                run.save("correction/authorized-continuation-authority.json", continuation.authority.model_dump(mode="json"))
                run.save("correction/authorized-continuation-accounting.json", continuation.metadata)
            if retest is not None:
                run.save("correction/implementation-retest-authority.json", retest.authority.model_dump(mode="json"))
                run.save("correction/implementation-retest-accounting.json", retest.metadata)
                if retest.metadata.get("inherited_development_cycle") is not None:
                    original = Path(retest.artifact_roots["original-attempt"])
                    # Keep the original cycle's declaration under its original
                    # request identity; this child is authorized by the retest.
                    run.save("correction/development-cycle-authority.json", json.loads(
                        (original / "correction/development-cycle-authority.json").read_bytes()))
                    run.save("correction/development-cycle-accounting.json", retest.metadata["inherited_development_cycle"])
                    run.save("correction/implementation-retest-parent-request.json", json.loads(
                        (original / "correction/request.json").read_bytes()))
            if cycle is not None:
                run.save("correction/development-cycle-authority.json", cycle.authority.model_dump(mode="json"))
                run.save("correction/development-cycle-accounting.json", cycle.metadata)
            checkpoint_options = {"accepted_checkpoint": accepted_checkpoint} if accepted_checkpoint is not None else {}
            if component_work is not None:
                checkpoint_options["component_work"] = component_work
            report = _execute_child(run, inputs, request, admission, retained_source, **checkpoint_options)
        except (ResearchRuntimeError, ValueError, KeyError, TypeError, OSError):
            # Completed operations stay charged. Unknown/dispatched operations
            # remain protected by the ledger's existing blocked-run guard.
            _close_known_failed_run(run, ledger)
            raise
        finally:
            run.sources.close()
    if not ledger.summary()["blocked"]:
        ledger.close_run(request.execution.child_run_id, "complete" if report["complete"] else "incomplete")
    # Exercise the same cold reader used by evaluation and operator status.
    # A successful in-memory result cannot conceal a missing archive binding.
    return read_research_result(directory)
