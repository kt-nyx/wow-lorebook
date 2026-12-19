"""Pure readers for the selected engine output; never acquire or import evidence."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Any, cast

from pipeline.research.archive_read_context import (
    archive_identity_path,
    archive_is_file,
    archive_read_bytes,
)
from pipeline.research.runtime import digest


def confined_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative:
        raise ValueError("Invalid saved artifact path")
    path = archive_identity_path(root / relative)
    if Path(relative).is_absolute() or not path.is_relative_to(archive_identity_path(root)) or path == archive_identity_path(root):
        raise ValueError("Saved artifact path escapes run directory")
    return path


def read_manifest(root: Path) -> dict[str, Any]:
    manifest = json.loads(archive_read_bytes(root / "run-manifest.json"))
    if (not isinstance(manifest, dict) or manifest.get("schema_version") != "research_run.v1"
            or not isinstance(manifest.get("artifacts"), dict)):
        raise ValueError("Invalid saved run manifest")
    frozen = manifest.get("frozen")
    if not isinstance(frozen, dict) or manifest.get("frozen_digest") != digest(frozen):
        raise ValueError("Saved frozen manifest binding changed")
    from pipeline.research.stage import _code_profile

    # Historical evidence is bound to its recorded bytes, not today's code.
    # Validate only that its recipe is understood; absence denotes legacy v1.
    _code_profile(frozen)
    for relative, expected in manifest["artifacts"].items():
        if sha256(archive_read_bytes(confined_path(root, relative))).hexdigest() != expected:
            raise ValueError(f"Saved artifact changed: {relative}")
    return manifest


@dataclass(frozen=True)
class ResearchExecutionResult:
    report: dict[str, Any]
    route: str
    report_path: Path
    bundle_path: Path | None
    pages: dict[str, Any]

    @property
    def schema_version(self) -> str:
        return cast(str, self.report["schema_version"])

    @property
    def complete(self) -> bool:
        return self.report.get("complete") is True

    @property
    def status(self) -> str:
        return cast(str, self.report.get("status", "incomplete"))


def resolve_research_result(root: Path, report: dict[str, Any], *, publication_format: str,
                            allow_saved_diagnostic: bool = False) -> ResearchExecutionResult:
    if (not isinstance(report, dict) or type(report.get("complete")) is not bool
            or not isinstance(report.get("status", "incomplete"), str)):
        raise ValueError("Invalid engine result completion/status")
    pair = (report.get("schema_version"), report.get("route"))
    if pair == ("research_report.v1", "research-preview") and publication_format == "legacy-v1":
        route, name, bundle = "research-preview", "research-report.json", root / "bundle"
    elif pair in {("guide_preview_report.v2", "research-guide-preview"), ("guide_preview_report.v3", "research-guide-preview")} and publication_format == "guide-v2":
        route, name, bundle = "research-guide-preview", "guide-report.json", None
    elif pair == ("guide_preview_report.v3", "saved-owner-selection-continuation") and publication_format == "guide-v2":
        route, name, bundle = "saved-owner-selection-continuation", "guide-report.json", None
    elif pair == ("guide_preview_report.v3", "interrupted-guide-finish") and publication_format == "guide-v2":
        route, name, bundle = "interrupted-guide-finish", "guide-report.json", None
    elif pair in {("guide_correction_report.v1", "research-guide-correction"), ("guide_correction_report.v2", "research-guide-correction")} and publication_format == "guide-v2":
        route, name, bundle = "research-guide-correction", "guide-report.json", None
    elif (allow_saved_diagnostic and pair == ("saved_pilot_diagnostic_report.v3", None)
          and publication_format == "guide-v2"):
        route, name, bundle = "saved-research-continuation", "guide-report.json", None
    else:
        raise ValueError("Saved report route/schema conflicts with publication format")
    path = root / name
    if json.loads(archive_read_bytes(path)) != report:
        raise ValueError("Engine result differs from its saved report")
    rows = report.get("pages")
    if not isinstance(rows, dict) or any(not isinstance(row, dict) for row in rows.values()):
        raise ValueError("Invalid selected page inventory")
    pages = {}
    current = report.get("schema_version") in {"guide_preview_report.v3", "guide_correction_report.v2"}
    if current and (report.get("operation") != ("guide_correction" if pair[1] == "research-guide-correction" else "guide_generation")
            or report.get("catalog_state") != "not_assembled" or report.get("human_approval") is not False):
        raise ValueError("Current guide report operation/approval contract changed")
    manifest = read_manifest(root) if current else None
    if route == "saved-owner-selection-continuation":
        from pipeline.research.guide_selection_resume import (
            SelectionResumeRequestV2,
            SelectionResumeRequestV5,
            parse_selection_resume_request,
            selection_resume_boundary,
            selection_resume_version,
        )

        assert manifest is not None
        lineage = manifest["frozen"].get("guide_selection_resume_lineage", {})
        for relative in ("selection-resume/request.json", "selection-resume/claim.json"):
            if relative not in manifest["artifacts"]:
                raise ValueError("Saved selection continuation omitted its bound request or claim")
        request = parse_selection_resume_request(json.loads(archive_read_bytes(root / "selection-resume/request.json")))
        claim = json.loads(archive_read_bytes(root / "selection-resume/claim.json"))
        version = selection_resume_version(request)
        if (lineage.get("schema_version") != "guide_selection_resume_lineage." + version
                or report.get("lineage") != lineage or report.get("normal_discovery_run") is not False
                or report.get("initial_research_rerun") is not False
                or request.execution.child_run_id != manifest["frozen"]["run_id"]
                or lineage.get("request_sha256") != digest(request.model_dump(mode="json"))
                or lineage.get("claim_sha256") != digest(claim)
                or lineage.get("parent_manifest_raw_sha256") != request.parent_manifest.raw_sha256
                or lineage.get("owner_snapshot_sha256") != request.owner_snapshot_sha256
                or lineage.get("page_id") != request.page_id
                or lineage.get("absolute_deadline_unix") != request.execution.absolute_deadline_unix):
            raise ValueError("Saved selection continuation lineage changed")
        if isinstance(request, (SelectionResumeRequestV2, SelectionResumeRequestV5)) and (claim.get("schema_version") != "guide_selection_resume_claim." + version or any(
                lineage.get(name) != value or claim.get(name) != value
                for name, value in selection_resume_boundary(request).items())):
            raise ValueError("Saved public-selection continuation changed its accepted boundary")
        if isinstance(request, SelectionResumeRequestV5) and (
                claim.get("parent_run_id") != lineage.get("parent_run_id")
                or claim.get("allocation_root_run_id") != lineage.get("allocation_root_run_id")
                or claim.get("allocation_manifest_sha256") != request.allocation_manifest.raw_sha256
                or lineage.get("allocation_manifest_sha256") != request.allocation_manifest.raw_sha256):
            raise ValueError("Saved public revision changed its original allocation ancestry")
    for page_id, row in rows.items():
        if manifest is not None:
            from types import SimpleNamespace

            from pipeline.research.guide_authoring_artifacts import progress_row

            expected_progress = manifest.get("guide_page_progress", {}).get(page_id)
            if row.get("output_progress") != expected_progress:
                raise ValueError("Report does not identify its exact saved output progress")
            if expected_progress is not None:
                run = SimpleNamespace(directory=root, manifest=manifest, run_id=manifest["frozen"]["run_id"])
                exact = progress_row(run, page_id, row)
                if any(row.get(key) != exact.get(key) for key in ("page", "prepared_draft", "review", "views", "page_sha256")):
                    raise ValueError("Report selected manuscript/review differs from saved progress")
                row = exact
        selected = row.get("page")
        exists = archive_is_file(confined_path(root, selected)) if selected is not None else False
        pages[page_id] = {**row, "manuscript_available": exists,
                          "saved_candidate_available": bool(row.get("saved_candidate")) if current else exists}
    return ResearchExecutionResult(report, route, path, bundle if bundle is not None and bundle.is_dir() else None, pages)


def _verify_correction_result(root: Path, manifest: dict[str, Any], report: dict[str, Any]) -> None:
    """Verify local correction lineage without guessing any external parent root."""
    from pipeline.research.guide_correction_contracts import (
        parse_correction_request_json,
        supports_decision_context,
        verify_artifact_binding,
    )

    frozen = manifest["frozen"]
    lineage = frozen.get("guide_correction_lineage")
    required = {"schema_version", "root_run_id", "root_manifest_raw_sha256", "parent_run_id",
                "parent_manifest_raw_sha256", "page_id", "request_sha256", "import_specification_sha256",
                "claim_sha256", "absolute_deadline_unix"}
    cycle = frozen.get("guide_development_cycle")
    if cycle is not None:
        required |= {"development_cycle_id", "development_cycle_authority_sha256"}
    if (not isinstance(lineage, dict) or set(lineage) != required
            or lineage.get("schema_version") != "guide_correction_lineage.v1"
            or report.get("lineage") != lineage or report.get("human_approval") is not False):
        raise ValueError("Saved correction lineage binding changed")
    if any(not re.fullmatch(r"[a-f0-9]{64}", str(lineage[key])) for key in required if key.endswith("sha256")):
        raise ValueError("Saved correction lineage digest is invalid")
    deadline = lineage["absolute_deadline_unix"]
    if type(deadline) not in {int, float} or not isfinite(deadline) or deadline <= 0:
        raise ValueError("Saved correction deadline binding is invalid")
    if (report.get("correction_receipt") != "correction/successor.json"
            or any(path not in manifest["artifacts"] for path in (
                "correction/request.json", "correction/successor.json", "guide-report.json"))):
        raise ValueError("Saved correction request, receipt or report is not manifested")
    request = parse_correction_request_json(archive_read_bytes(confined_path(root, "correction/request.json")))
    if supports_decision_context(request):
        context_path = "correction/decision-context.json"
        if (context_path not in manifest["artifacts"]
                or json.loads(archive_read_bytes(confined_path(root, context_path))) != request.decision_context.model_dump(mode="json")):
            raise ValueError("Saved correction decision context is missing or changed")
    if (digest(request.model_dump(mode="json")) != lineage["request_sha256"]
            or request.execution.child_run_id != frozen["run_id"]
            or request.parent_run_id != lineage["parent_run_id"]
            or request.parent_manifest.raw_sha256 != lineage["parent_manifest_raw_sha256"]
            or request.correction_root_run_id != lineage["root_run_id"]
            or request.root_manifest.raw_sha256 != lineage["root_manifest_raw_sha256"]
            or request.page_id != lineage["page_id"]
            or request.execution.absolute_deadline_unix != deadline
            or request.execution.configuration != frozen.get("configuration")
            or not isinstance(report.get("pages"), dict) or set(report["pages"]) != {request.page_id}):
        raise ValueError("Saved correction request identity changed")
    from pipeline.research.guide_correction_contracts import parse_decision_successor_json

    successor = parse_decision_successor_json(archive_read_bytes(confined_path(root, "correction/successor.json")))
    if ((successor.request_sha256, successor.import_specification_sha256, successor.child_run_id,
         successor.parent_run_id, successor.correction_root_run_id, successor.page_id, successor.owner, successor.kind)
            != (lineage["request_sha256"], lineage["import_specification_sha256"], request.execution.child_run_id,
                request.parent_run_id, request.correction_root_run_id, request.page_id, request.owner, request.kind)
            or successor.preserved_records != request.preserved_records
            or {item.check for item in successor.checks} != set(request.required_checks)
            or {(item.target_key, item.field_name) for item in successor.changes}
            - {(item.target_key, item.field_name) for item in request.allowed_mutations}):
        raise ValueError("Saved correction successor binding changed")
    if report.get("complete") is True and (successor.owner_decision != "accepted"
            or successor.selected_result != "successor" or any(row.status != "passed" for row in successor.checks)):
        raise ValueError("Saved correction completion contradicts its receipt")
    component = frozen.get("guide_component_work")
    from pipeline.research.guide_correction_contracts import (
        ComponentDeadlineExtension,
        ComponentDeadlinePermission,
        ComponentWorkAuthorization,
        ComponentWorkReview,
        GuideCorrectionRequestV8,
        component_work_identity,
    )

    if isinstance(request, GuideCorrectionRequestV8):
        names = ("correction/component-work-authority.json", "correction/component-work-review.json",
            "correction/component-work-accounting.json")
        if (not isinstance(component, dict) or component.get("schema_version") != "qualified_component_work.v1"
                or any(name not in manifest["artifacts"] for name in names)
                or any(frozen.get(key) is not None for key in (
                    "guide_authorized_continuation", "guide_implementation_retest", "guide_development_cycle"))):
            raise ValueError("Saved component work lacks its distinct current authority")
        auth = ComponentWorkAuthorization.model_validate_json(archive_read_bytes(confined_path(root, names[0])))
        review = ComponentWorkReview.model_validate_json(archive_read_bytes(confined_path(root, names[1])))
        identity, scope_hash = component_work_identity(request), digest(request.work_scope.model_dump(mode="json"))
        execution_hash = digest(request.execution.model_dump(mode="json"))
        additional = 0
        if request.kind == "public_assessment_return":
            from pipeline.research.guide_component_checkpoints import (
                PublicAssessmentReturnReceipt,
                assessment_scope_core,
            )
            from pipeline.research.guide_correction_contracts import PublicAssessmentOnlyPermission
            path = "correction/public-assessment-permission.json"
            if path not in manifest["artifacts"]:
                raise ValueError("Saved assessment return lost its explicit one-check permission")
            permission = PublicAssessmentOnlyPermission.model_validate_json(archive_read_bytes(confined_path(root, path)))
            if (digest(permission.model_dump(mode="json")) != request.work_scope.assessment_permission.canonical_payload_sha256
                    or permission.scope_core_sha256 != assessment_scope_core(request.work_scope)
                    or permission.page_id != request.page_id or auth.max_public_pairs != 0
                    or auth.transition is not None
                    or (permission.authorizer_id, permission.reviewer_id, permission.implementer_id)
                        != (auth.authorizer_id, review.reviewer_id, auth.implementer_id)
                    or component.get("assessment_turns") != 1
                    or component.get("assessment_permission") != request.work_scope.assessment_permission.model_dump(mode="json")
                    or component.get("accepted_checkpoint") != request.work_scope.accepted_checkpoint.model_dump(mode="json")):
                raise ValueError("Saved assessment return changed its one-check authority")
            if successor.owner_decision == "accepted":
                path = "correction/public-assessment-return.json"
                if path not in manifest["artifacts"]:
                    raise ValueError("Saved assessment was accepted without its committed actual check")
                committed = PublicAssessmentReturnReceipt.model_validate_json(archive_read_bytes(confined_path(root, path)))
                if (committed.scope_sha256 != scope_hash or committed.assessment_permission != request.work_scope.assessment_permission
                        or committed.accepted_checkpoint != request.work_scope.accepted_checkpoint
                        or committed.producers.proposal != request.work_scope.prior_proposal
                        or committed.authority.path != "correction/request.json"
                        or committed.authority.raw_sha256 != manifest["artifacts"]["correction/request.json"]):
                    raise ValueError("Saved assessment changed its committed unchanged proposal")
        if request.kind == "public_selection_return":
            from pipeline.research.guide_correction_contracts import PublicSelectionPairPermission
            path = "correction/public-pair-permission.json"
            if path not in manifest["artifacts"]:
                raise ValueError("Saved public return lacks its separately authorized additional pair")
            permission = PublicSelectionPairPermission.model_validate_json(archive_read_bytes(confined_path(root, path)))
            retained_pair = auth.transition is not None and auth.transition.kind == "retry_unaccepted"
            if (digest(permission.model_dump(mode="json")) != request.work_scope.new_pair_permission.canonical_payload_sha256
                    or permission.scope_core_sha256 != digest(request.work_scope.model_dump(mode="json", exclude={"new_pair_permission"}))
                    or permission.page_id != request.page_id
                    or (not retained_pair and (permission.authorizer_id,permission.reviewer_id,permission.implementer_id)
                        != (auth.authorizer_id,review.reviewer_id,auth.implementer_id))
                    or auth.inherited_public_pairs_remaining != (1 if retained_pair else 0) or auth.max_public_pairs != 1
                    or component.get("additional_public_pairs") != (0 if retained_pair else 1)
                    or component.get("new_public_pair_permission") != request.work_scope.new_pair_permission.model_dump(mode="json")):
                raise ValueError("Saved public return changed its exact additional-pair permission")
            # Original semantic grant parties are requalified against the exact
            # predecessor; a technical successor has its own current reviewer.
            additional = 0 if retained_pair else permission.additional_pairs
            if successor.owner_decision == "accepted":
                from pipeline.research.guide_public_selection_io import PublicSelectionReturnReceipt
                path = "correction/public-selection-return.json"
                if path not in manifest["artifacts"]:
                    raise ValueError("Saved public return was accepted without a committed actual pair")
                committed = PublicSelectionReturnReceipt.model_validate_json(archive_read_bytes(confined_path(root,path)))
                if (committed.scope_sha256 != scope_hash or committed.assignment_identity_sha256 != request.work_scope.assignment_identity_sha256
                        or committed.new_pair_permission != request.work_scope.new_pair_permission
                        or committed.authority.path != "correction/request.json"
                        or committed.authority.raw_sha256 != manifest["artifacts"]["correction/request.json"]):
                    raise ValueError("Saved public return changed its committed actual pair")
        if ((manifest["artifacts"][names[0]], manifest["artifacts"][names[1]])
                != (request.work_authorization.raw_sha256, request.work_review.raw_sha256)
                or json.loads(archive_read_bytes(confined_path(root, names[2]))) != component
                or component.get("request_sha256") != lineage["request_sha256"]
                or component.get("correction_ordinal") != request.correction_ordinal
                or component.get("work_identity_sha256") != identity or component.get("scope_sha256") != scope_hash
                or component.get("parent_manifest_raw_sha256") != request.parent_manifest.raw_sha256
                or component.get("absolute_deadline_unix") != deadline
                or component.get("authority_raw_sha256") != request.work_authorization.raw_sha256
                or component.get("review_raw_sha256") != request.work_review.raw_sha256
                or component.get("shared_original_allocation") != frozen.get("guide_shared_original_allocation")
                or (auth.work_identity_sha256, auth.work_scope_sha256, auth.execution_sha256, auth.parent_manifest)
                != (identity, scope_hash, execution_hash, request.parent_manifest)
                or (review.authorization_raw_sha256, review.work_identity_sha256, review.work_scope_sha256,
                    review.execution_sha256, review.implementer_id, review.verdict)
                != (request.work_authorization.raw_sha256, identity, scope_hash, execution_hash, auth.implementer_id, "GO")
                or auth.inherited_public_pairs_remaining != component.get("inherited_public_pairs_available")
                or auth.max_public_pairs != component.get("public_pairs_remaining")
                or auth.max_public_pairs > auth.inherited_public_pairs_remaining + additional
                or request.kind in {"rank_coverage_return", "caption_return", "public_assessment_return", "owner_prose_return", "cast_role_return"} and auth.max_public_pairs != 0
                or auth.deadline.prior_deadline_unix != component.get("inherited_deadline_unix")):
            raise ValueError("Saved component work permission or original spending history changed")
        transition = component.get("transition")
        if auth.transition is None:
            if transition is not None:
                raise ValueError("Saved component invented a technical transition")
        else:
            path = "correction/component-technical-diagnosis.json"
            if (not isinstance(transition, dict) or manifest["artifacts"].get(path) != auth.transition.diagnosis.raw_sha256
                    or any(transition.get(key) != value for key, value in {
                        "kind": auth.transition.kind, "prior_claim_raw_sha256": auth.transition.prior_claim_raw_sha256,
                        "prior_attempt_manifest": auth.transition.prior_attempt_manifest.model_dump(mode="json"),
                        "prior_request_sha256": auth.transition.prior_request_sha256,
                        "prior_runtime_sha256": auth.transition.prior_runtime_sha256,
                        "diagnosis_raw_sha256": auth.transition.diagnosis.raw_sha256}.items())):
                raise ValueError("Saved component technical predecessor changed")
        if isinstance(auth.deadline, ComponentDeadlineExtension):
            path = "correction/component-deadline-permission.json"
            if manifest["artifacts"].get(path) != auth.deadline.permission.raw_sha256:
                raise ValueError("Saved component deadline extension is not manifested")
            permission = ComponentDeadlinePermission.model_validate_json(archive_read_bytes(confined_path(root, path)))
            if ((permission.work_identity_sha256, permission.parent_manifest_raw_sha256,
                    permission.prior_deadline_unix, permission.new_deadline_unix)
                    != (identity, request.parent_manifest.raw_sha256, auth.deadline.prior_deadline_unix, deadline)
                    or auth.deadline.new_deadline_unix != deadline or deadline <= auth.deadline.prior_deadline_unix):
                raise ValueError("Saved component deadline permission changed")
        elif deadline > auth.deadline.prior_deadline_unix:
            raise ValueError("Saved component silently extended its deadline")
    elif component is not None:
        raise ValueError("Historical correction cannot claim new component work rights")
    continuation = frozen.get("guide_authorized_continuation")
    if continuation is not None:
        from pipeline.research.guide_correction_cycle import (
            parse_authorized_continuation_authority_json,
        )

        names = ("correction/authorized-continuation-authority.json", "correction/authorized-continuation-accounting.json")
        if not isinstance(continuation, dict) or any(name not in manifest["artifacts"] for name in names):
            raise ValueError("Saved authorized continuation authority/accounting is missing")
        continuation_authority = parse_authorized_continuation_authority_json(archive_read_bytes(confined_path(root, names[0])))
        if (continuation.get("schema_version") not in {"qualified_authorized_continuation.v1", "qualified_authorized_continuation.v2", "qualified_authorized_continuation.v3"}
                or continuation.get("authority_sha256") != digest(continuation_authority.model_dump(mode="json"))
                or continuation_authority.new_request_sha256 != lineage["request_sha256"]
                or continuation.get("new_request_sha256") != lineage["request_sha256"]
                or continuation.get("original_root_run_id") != lineage["root_run_id"]
                or continuation.get("original_root_manifest_raw_sha256") != lineage["root_manifest_raw_sha256"]
                or continuation.get("parent_manifest_raw_sha256") != lineage["parent_manifest_raw_sha256"]
                or continuation.get("work_parent_run_id", continuation.get("predecessor_child_run_id")) != lineage["parent_run_id"]
                or continuation.get("page_id") != lineage["page_id"]
                or continuation.get("absolute_deadline_unix") != deadline
                or json.loads(archive_read_bytes(confined_path(root, names[1]))) != continuation):
            raise ValueError("Saved authorized continuation identity/accounting changed")
        if continuation.get("schema_version") == "qualified_authorized_continuation.v3":
            name = "correction/retained-entry-owner.json"
            if name not in manifest["artifacts"]:
                raise ValueError("Saved checkpoint continuation omitted its retained-owner receipt")
            retained_owner = json.loads(archive_read_bytes(confined_path(root, name)))
            if (retained_owner.get("schema_version") != "retained_entry_owner.v1"
                    or retained_owner.get("request_sha256") != lineage["request_sha256"]
                    or retained_owner.get("fresh_native_entry") is not False
                    or continuation.get("next_stage") not in {"selection", "writing", "review", "entry_scope"}
                    or retained_owner.get("next_stage") != continuation.get("next_stage")
                    or retained_owner.get("accepted_checkpoint") != continuation.get("accepted_entry_checkpoint")
                    or retained_owner.get("checks") != continuation.get("accepted_entry_source_checks")):
                raise ValueError("Saved checkpoint continuation changed its retained-owner provenance")
            if continuation.get("next_stage") in {"writing", "review"}:
                name = "correction/retained-guide-plan.json"
                if name not in manifest["artifacts"]:
                    raise ValueError("Saved writing checkpoint omitted its retained-plan receipt")
                planning = json.loads(archive_read_bytes(confined_path(root, name)))
                if (planning.get("schema_version") != "retained_guide_plan.v1"
                        or planning.get("request_sha256") != lineage["request_sha256"]
                        or planning.get("fresh_native_plan") is not False
                        or planning.get("producer") != continuation.get("accepted_planning_producer")
                        or planning.get("prepared_plan") != continuation.get("accepted_prepared_plan")):
                    raise ValueError("Saved writing checkpoint changed its retained-plan provenance")
            if continuation.get("next_stage") == "review":
                name = "correction/retained-author-draft.json"
                if name not in manifest["artifacts"]:
                    raise ValueError("Saved review checkpoint omitted its retained-manuscript receipt")
                authored = json.loads(archive_read_bytes(confined_path(root, name)))
                if (authored.get("schema_version") != "retained_author_draft.v1"
                        or authored.get("request_sha256") != lineage["request_sha256"]
                        or authored.get("fresh_native_writer") is not False or authored.get("fresh_native_linker") is not False
                        or authored.get("recipe_sha256") != continuation.get("accepted_authoring_recipe_sha256")
                        or authored.get("author_draft") != continuation.get("accepted_author_draft")
                        or authored.get("prepared_draft") != continuation.get("accepted_prepared_draft")):
                    raise ValueError("Saved review checkpoint changed its original manuscript provenance")
            if continuation.get("next_stage") == "entry_scope":
                name = "correction/entry-scope-revisit.json"
                if name not in manifest["artifacts"]:
                    raise ValueError("Saved owner reconsideration omitted its exact retained candidate")
                revisit = json.loads(archive_read_bytes(confined_path(root, name)))
                if (revisit.get("schema_version") != "entry_scope_revisit.v1"
                        or revisit.get("request_sha256") != lineage["request_sha256"]
                        or revisit.get("recipe_sha256") != continuation.get("entry_scope_revisit_sha256")
                        or revisit.get("candidate") != continuation.get("retained_entry_candidate")
                        or revisit.get("prior_scope") != continuation.get("prior_scope_producer")
                        or revisit.get("fresh_source_followup") is not False
                        or revisit.get("fresh_native_partition") is not False
                        or revisit.get("fresh_scope_judgment_required") is not True):
                    raise ValueError("Saved owner reconsideration changed its exact old work or fresh judgment requirement")
    if cycle is not None:
        from pipeline.research.guide_correction_cycle import CYCLE_ID, DevelopmentCycleAuthority

        names = ("correction/development-cycle-authority.json", "correction/development-cycle-accounting.json")
        if (not isinstance(cycle, dict) or cycle.get("schema_version") != "qualified_development_cycle.v1"
                or any(name not in manifest["artifacts"] for name in names)):
            raise ValueError("Saved development cycle authority/accounting is missing")
        cycle_authority = DevelopmentCycleAuthority.model_validate_json(archive_read_bytes(confined_path(root, names[0])))
        cycle_request_sha256 = lineage["request_sha256"]
        retest_context = frozen.get("guide_implementation_retest")
        if isinstance(retest_context, dict) and retest_context.get("inherited_development_cycle") is not None:
            parent_name = "correction/implementation-retest-parent-request.json"
            if retest_context["inherited_development_cycle"] != cycle or parent_name not in manifest["artifacts"]:
                raise ValueError("Saved retest lost its inherited cycle request context")
            parent_request = parse_correction_request_json(archive_read_bytes(confined_path(root, parent_name)))
            cycle_request_sha256 = digest(parent_request.model_dump(mode="json"))
            if (cycle_request_sha256 != retest_context.get("original_request_sha256")
                    or parent_request.execution.child_run_id != retest_context.get("original_child_run_id")
                    or parent_request.execution.absolute_deadline_unix != deadline
                    or {key: value for key, value in parent_request.model_dump(mode="json").items() if key != "execution"}
                    != {key: value for key, value in request.model_dump(mode="json").items() if key != "execution"}):
                raise ValueError("Saved retest inherited a different cycle request")
        if (cycle.get("cycle_id") != CYCLE_ID or lineage["development_cycle_id"] != CYCLE_ID
                or digest(cycle_authority.model_dump(mode="json")) != cycle.get("authority_sha256")
                or lineage["development_cycle_authority_sha256"] != cycle.get("authority_sha256")
                or cycle_authority.new_request_sha256 != cycle_request_sha256
                or cycle.get("new_request_sha256") != cycle_request_sha256
                or cycle.get("absolute_deadline_unix") != deadline
                or json.loads(archive_read_bytes(confined_path(root, names[1]))) != cycle
                or frozen["run_id"] in {cycle.get("original_child_run_id"), cycle.get("predecessor_child_run_id")}):
            raise ValueError("Saved development cycle identity/accounting changed")
        if cycle_authority.retained_source_checkpoint is not None:
            name = "correction/retained-entry-source-reuse.json"
            if any(row.check == "source_qualification" and row.status == "passed" for row in successor.checks) and name not in manifest["artifacts"]:
                raise ValueError("Saved development cycle omitted its qualified source checkpoint receipt")
    bindings = [*successor.source_additions, *successor.reuse_receipts, *successor.output_artifacts,
                *(row.artifact for row in successor.checks if row.artifact is not None)]
    for binding in bindings:
        if (binding.root_id != "child" or binding.path not in manifest["artifacts"]
                or manifest["artifacts"][binding.path] != binding.raw_sha256):
            raise ValueError("Saved correction local receipt artifact is not manifested or changed")
        verify_artifact_binding(binding, {"child": root})
    retest = frozen.get("guide_implementation_retest")
    if retest is not None:
        from pipeline.research.guide_correction_runtime import ImplementationRetestAuthority

        names = ("correction/implementation-retest-authority.json", "correction/implementation-retest-accounting.json")
        if (not isinstance(retest, dict) or any(name not in manifest["artifacts"] for name in names)
                or retest.get("schema_version") != "qualified_implementation_retest.v1"):
            raise ValueError("Saved implementation retest authority or reuse evidence is missing")
        authority = ImplementationRetestAuthority.model_validate_json(archive_read_bytes(confined_path(root, names[0])))
        if (digest(authority.model_dump(mode="json")) != retest.get("authority_sha256")
                or authority.new_request_sha256 != lineage["request_sha256"]
                or json.loads(archive_read_bytes(confined_path(root, names[1]))) != retest
                or retest.get("absolute_deadline_unix") != deadline
                or retest.get("original_child_run_id") == frozen["run_id"]):
            raise ValueError("Saved implementation retest identity/accounting changed")
        original_owner = retest.get("original_accepted_owner_only")
        if original_owner is not None:
            # This mode intentionally restores no failed research. Its frozen
            # qualified context and local authority bind that choice; full owner
            # import still checks the actual source/native producer evidence.
            story_retry = original_owner.get("schema_version") == "original_owner_story_retest.v2" if isinstance(original_owner, dict) else False
            technical_retry = original_owner.get("schema_version") == "original_owner_technical_retest.v3" if isinstance(original_owner, dict) else False
            if technical_retry:
                _verify_original_owner_technical_retest(root, manifest, report, request, retest, authority)
            elif story_retry:
                _verify_original_owner_story_retest(root, manifest, report, request, successor, retest, authority)
            else:
                routes = {item.target_key for item in request.allowed_mutations if item.field_name == "map_resolutions"}
                if (not isinstance(original_owner, dict)
                        or set(original_owner) != {"accepted_owner_snapshot_sha256", "source_bindings_sha256",
                            "failed_source_authority_reused"}
                        or original_owner.get("failed_source_authority_reused") is not False
                        or not re.fullmatch(r"[a-f0-9]{64}", str(original_owner.get("accepted_owner_snapshot_sha256")))
                        or original_owner.get("source_bindings_sha256") != digest(request.sources.model_dump(mode="json"))
                        or authority.policy.raw_sha256 != retest.get("policy_raw_sha256")
                        or retest.get("inherited_development_cycle") is not None
                        or request.owner != "entries" or request.kind != "missing_entry" or not routes
                        or any(item.field_name != "map_resolutions"
                            and (item.field_name != "gaps" or item.target_key != request.page_id)
                            for item in request.allowed_mutations)
                        or "correction/retained-entry-source-reuse.json" in manifest["artifacts"]
                        or "correction/retest-map-source-audit.json" in manifest["artifacts"]):
                    raise ValueError("Saved original-owner retest source policy changed")
                if any(check.check == "source_qualification" and check.status == "passed" for check in successor.checks):
                    name = "correction/map-source-audit.json"
                    receipts = [binding for binding in successor.reuse_receipts if binding.path == name]
                    if len(receipts) != 1:
                        raise ValueError("Saved original-owner retest omitted its fresh map source audit")
                    audit = verify_artifact_binding(receipts[0], {"child": root}).value
                    phase = audit.get("phase", {})
                    if (audit.get("schema_version") != "guide_correction_map_sources.v2"
                            or audit.get("request_sha256") != lineage["request_sha256"]
                            or audit.get("page_id") != request.page_id
                            or set(audit.get("authorized_routes", [])) != routes
                            or audit.get("before_capture_view_sha256") != request.sources.capture_view_sha256
                            or audit.get("before_reader_view_sha256") != request.sources.reader_view_sha256
                            or audit.get("before_registry_sha256") != request.sources.registry_sha256
                            or audit.get("after_reader_view_sha256") != report.get("source_view_digest")
                            or phase.get("root_id") != "child"
                            or phase.get("path") != f"editorial/{request.page_id}/correction-entry-maps.json"):
                        raise ValueError("Saved original-owner retest fresh map source audit changed")
                    from pipeline.research.guide_correction_contracts import GuideArtifactBinding

                    verify_artifact_binding(GuideArtifactBinding.model_validate(phase), {"child": root})
        elif any(check.check == "source_qualification" and check.status == "passed" for check in successor.checks):
            if "correction/retained-entry-source-reuse.json" not in manifest["artifacts"]:
                raise ValueError("Saved implementation retest omitted its qualified source reuse receipt")
            if (f"editorial/{request.page_id}/correction-entry-maps.json" in manifest["artifacts"]
                    and "correction/retest-map-source-audit.json" not in manifest["artifacts"]):
                raise ValueError("Saved implementation retest omitted its map acquisition scope audit")


def _verify_original_owner_technical_retest(root, manifest, report, request, retest, authority) -> None:
    """Read the explicit retry marker without granting failed proposals authority."""
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV5,
        GuideCorrectionRequestV7,
    )

    original = retest["original_accepted_owner_only"]
    if (set(original) != {"schema_version", "scope_kind", "accepted_owner_snapshot_sha256",
                "source_bindings_sha256", "failed_source_authority_reused", "original_request_sha256",
                "terminal_failure_sha256", "current_authorization_raw_sha256", "reviewed_profile_sha256"}
            or original["scope_kind"] != "exact_prewriting_technical_retry"
            or original["failed_source_authority_reused"] is not False
            or any(not re.fullmatch(r"[a-f0-9]{64}", str(original[key])) for key in (
                "accepted_owner_snapshot_sha256", "current_authorization_raw_sha256"))
            or original["source_bindings_sha256"] != digest(request.sources.model_dump(mode="json"))
            or original["original_request_sha256"] != retest.get("original_request_sha256")
            or original["terminal_failure_sha256"] != authority.terminal_failure.raw_sha256
            or original["reviewed_profile_sha256"] != digest(request.execution.profile.model_dump(mode="json"))
            or authority.policy.raw_sha256 != retest.get("policy_raw_sha256")
            or retest.get("inherited_development_cycle") is not None
            or request.owner != "entries" or not (
                isinstance(request, GuideCorrectionRequestV5) and request.kind == "roster_question_relevance"
                or isinstance(request, GuideCorrectionRequestV7) and request.kind == "entry_requalification")
            or any(name in manifest["artifacts"] for name in (
                "correction/retained-entry-source-reuse.json", "correction/retest-map-source-audit.json"))):
        raise ValueError("Saved original-owner technical retest policy changed")
    name = "correction/source-return.json"
    if name not in manifest["artifacts"]:
        raise ValueError("Saved original-owner technical retest omitted its source return")
    source = json.loads(archive_read_bytes(confined_path(root, name)))
    if (source.get("schema_version") != "guide_correction_source_return.v1"
            or source.get("prior_source_bindings") != request.sources.model_dump(mode="json")
            or source.get("result_reader_view_digest") != request.sources.reader_view_sha256
            or source.get("result_reader", {}).get("view_digest") != request.sources.reader_view_sha256
            or report.get("source_view_digest") != request.sources.reader_view_sha256):
        raise ValueError("Saved original-owner technical retest changed source authority")


def _verify_original_owner_story_retest(root, manifest, report, request, successor, retest, authority) -> None:
    """Require the existing source-free decision proof instead of a map audit."""
    from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV3
    from pipeline.research.guide_story_reconciliation import KIND

    original = retest["original_accepted_owner_only"]
    if (set(original) != {"schema_version", "scope_kind", "accepted_owner_snapshot_sha256",
                "source_bindings_sha256", "failed_source_authority_reused"}
            or original["scope_kind"] != "source_free_story_group_reconciliation"
            or original["failed_source_authority_reused"] is not False
            or not re.fullmatch(r"[a-f0-9]{64}", str(original["accepted_owner_snapshot_sha256"]))
            or original["source_bindings_sha256"] != digest(request.sources.model_dump(mode="json"))
            or authority.policy.raw_sha256 != retest.get("policy_raw_sha256")
            or retest.get("inherited_development_cycle") is not None
            or not isinstance(request, GuideCorrectionRequestV3) or request.owner != "entries" or request.kind != KIND
            or any(item.field_name == "questions" for item in request.allowed_mutations)
            or any(name in manifest["artifacts"] for name in (
                "correction/retained-entry-source-reuse.json", "correction/retest-map-source-audit.json",
                "correction/map-source-audit.json"))):
        raise ValueError("Saved original-owner story retest source policy changed")
    source_name = "correction/source-return.json"
    if source_name not in manifest["artifacts"]:
        raise ValueError("Saved source-free story retest omitted its source return")
    source = json.loads(archive_read_bytes(confined_path(root, source_name)))
    if (source.get("schema_version") != "guide_correction_source_return.v1"
            or source.get("prior_source_bindings") != request.sources.model_dump(mode="json")
            or source.get("result_reader_view_digest") != request.sources.reader_view_sha256
            or source.get("result_reader", {}).get("view_digest") != request.sources.reader_view_sha256
            or report.get("source_view_digest") != request.sources.reader_view_sha256):
        raise ValueError("Saved source-free story retest changed source authority")
    if any(check.check == "source_qualification" and check.status == "passed" for check in successor.checks):
        name = "correction/story-group-reconciliation.json"
        if name not in manifest["artifacts"]:
            raise ValueError("Saved source-free story retest omitted its reconciliation receipt")
        receipt = json.loads(archive_read_bytes(confined_path(root, name)))
        phase = receipt.get("decision_phase")
        if (receipt.get("schema_version") != "story_group_reconciliation.v1"
                or receipt.get("request_sha256") != digest(request.model_dump(mode="json"))
                or receipt.get("source_discovery") is not False
                or receipt.get("parent_entries") not in [binding.model_dump(mode="json")
                    for role in request.inputs if role.role == "entries" for binding in role.artifacts]
                or phase != f"editorial/{request.page_id}/correction-entry-decision.json"
                or phase not in manifest["artifacts"]
                or successor.preserved_records != request.preserved_records
                or not all(re.fullmatch(r"[a-f0-9]{64}", str(receipt.get(key)))
                    for key in ("before_story_sha256", "after_story_sha256"))):
            raise ValueError("Saved source-free story retest reconciliation proof changed")


def read_research_result(root: Path) -> ResearchExecutionResult:
    """Read a frozen run, selecting its route rather than guessing from file order."""
    root = Path(root)
    manifest = read_manifest(root)
    frozen = manifest["frozen"]
    format = frozen.get("configuration", {}).get("publication_format", "legacy-v1")
    if format not in {"legacy-v1", "guide-v2"}:
        raise ValueError("Unknown saved publication format")
    name = "guide-report.json" if format == "guide-v2" else "research-report.json"
    other = "research-report.json" if format == "guide-v2" else "guide-report.json"
    if archive_is_file(root / other):
        raise ValueError("Conflicting saved result route markers")
    report = json.loads(archive_read_bytes(root / name))
    saved_diagnostic = report.get("schema_version") == "saved_pilot_diagnostic_report.v3" and "route" not in report
    if report.get("run_id") != frozen.get("run_id"):
        raise ValueError("Saved report run binding changed")
    if saved_diagnostic:
        relative = "checkpoint-lineage.json"
        if relative not in manifest["artifacts"]:
            raise ValueError("Saved diagnostic checkpoint lineage is not manifested")
        lineage = json.loads(archive_read_bytes(confined_path(root, relative)))
        if (lineage.get("schema_version") != "saved_pilot_diagnostic_protocol.v3"
                or not isinstance(report.get("classification"), str) or not report["classification"].strip()
                or lineage.get("run_id") != report.get("run_id")
                or lineage.get("classification") != report["classification"]
                or not re.fullmatch(r"[a-f0-9]{64}", str(report.get("checkpoint_manifest_sha256", "")))
                or lineage.get("checkpoint_manifest_sha256") != report["checkpoint_manifest_sha256"]
                or lineage.get("route", "saved-research-continuation") != "saved-research-continuation"):
            raise ValueError("Saved diagnostic checkpoint lineage binding changed")
        if "frozen_digest" in report and report["frozen_digest"] != manifest["frozen_digest"]:
            raise ValueError("Saved report frozen binding changed")
    elif report.get("frozen_digest") != manifest["frozen_digest"]:
        raise ValueError("Saved report frozen binding changed")
    correction = report.get("schema_version") in {"guide_correction_report.v1", "guide_correction_report.v2"}
    if correction or "guide_correction_lineage" in frozen:
        if not correction:
            raise ValueError("Correction child cannot report an ordinary preview route")
        _verify_correction_result(root, manifest, report)
    if report.get("route") == "interrupted-guide-finish" or "guide_interrupted_finish" in frozen:
        from pipeline.research.guide_interrupted_finish import verify_saved_finish_result
        verify_saved_finish_result(root, manifest, report)
    result = resolve_research_result(root, report, publication_format=format, allow_saved_diagnostic=True)
    for row in result.pages.values():
        selected = row.get("page")
        if selected is not None and row["manuscript_available"] and selected not in manifest["artifacts"]:
            raise ValueError("Selected manuscript is not manifested")
    return result
