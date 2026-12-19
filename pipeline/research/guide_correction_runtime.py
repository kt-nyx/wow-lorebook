"""Durable ownership of one explicitly allocated linked correction.

Admission lives beside the existing campaign. It never reopens a parent run or
releases an occupied root/page slot. Source import and model work belong to the
coordinator; this module only freezes identity and initializes prescribed files.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionContractProblem,
    CorrectionModel,
    GuideArtifactBinding,
    GuideCorrectionAdmission,
    GuideCorrectionRequest,
    GuideDecisionSuccessor,
    Text,
    verify_artifact_binding,
)
from pipeline.research.runtime import atomic_bytes, canonical_bytes, digest, run_lock, safe_id

if TYPE_CHECKING:
    from pipeline.research.guide_correction_cycle import (
        QualifiedAuthorizedContinuation,
        QualifiedDevelopmentCycle,
    )


def write_identical_or_new(path: Path, value: bytes) -> None:
    """Called under the owning lock; never replace different retained bytes."""
    if path.exists():
        if path.read_bytes() != value:
            raise CorrectionContractProblem("correction_retained_bytes_changed")
        return
    atomic_bytes(path, value)


def _claim_directory(campaign_path: Path, request: GuideCorrectionRequest) -> Path:
    slot = digest({"root_manifest": request.root_manifest.raw_sha256, "page": request.page_id})
    parent = Path(campaign_path).resolve().parent
    directory = (parent / "guide-correction-admissions" / slot).resolve()
    if not directory.is_relative_to(parent):
        raise CorrectionContractProblem("correction_claim_path_escape")
    return directory




def component_work_position(campaign_path: Path, request: Any) -> int:
    """Read immutable claim positions; aliases and new approval IDs create no slots."""
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV8,
        component_work_identity,
        parse_correction_request_json,
    )

    directory = _claim_directory(campaign_path, request) / "component-work"
    positions = {}
    own_identity = component_work_identity(request)
    for path in sorted(directory.glob("*/claim.json")):
        record = json.loads(path.read_bytes())
        saved = parse_correction_request_json((path.parent / "request.json").read_bytes())
        if (not isinstance(saved, GuideCorrectionRequestV8) or path.parent.name != component_work_identity(saved)
                or saved.root_manifest.raw_sha256 != request.root_manifest.raw_sha256 or saved.page_id != request.page_id
                or record.get("binding", {}).get("request_sha256") != digest(saved.model_dump(mode="json"))
                or record.get("component_work", {}).get("correction_ordinal") != saved.correction_ordinal):
            raise CorrectionContractProblem("component_work_claim_history_changed")
        positions[path.parent.name] = saved.correction_ordinal
    if len(set(positions.values())) != len(positions) or sorted(positions.values()) != list(range(2, 2 + len(positions))):
        raise CorrectionContractProblem("component_work_claim_positions_invalid")
    return positions.get(own_identity, 2 + len(positions))


def verify_correction_output_paths(directory: Path) -> None:
    """Check the known writable children before acquiring the ordinary stage lock."""
    root = Path(directory).resolve()
    for relative in ("stage-ownership", "inputs", "inputs/capture-input.json", "inputs/source_snapshots.json",
                     "source_manifest.json", "run-manifest.json", "runtime-state.json"):
        if not (root / relative).resolve().is_relative_to(root):
            raise CorrectionContractProblem("correction_bootstrap_path_escape")


@dataclass(frozen=True)
class GuideCorrectionClaim:
    path: Path
    payload: dict[str, Any]

    @property
    def sha256(self) -> str:
        return digest(self.payload)

    def bootstrap(self) -> GuideCorrectionBootstrap:
        from pipeline.research.archive_read_context import require_live_archive_access

        require_live_archive_access()
        binding = self.payload["binding"]
        return GuideCorrectionBootstrap(
            child_run_id=binding["child_run_id"],
            output_path=Path(binding["output_path"]),
            page_id=binding["page_id"],
            configuration_sha256=binding["configuration_sha256"],
            absolute_deadline_unix=binding["absolute_deadline_unix"],
            lineage={
                "schema_version": "guide_correction_lineage.v1",
                "root_run_id": binding["root_run_id"],
                "root_manifest_raw_sha256": binding["root_manifest_raw_sha256"],
                "parent_run_id": binding["parent_run_id"],
                "parent_manifest_raw_sha256": binding["parent_manifest_raw_sha256"],
                "page_id": binding["page_id"],
                "request_sha256": binding["request_sha256"],
                "import_specification_sha256": binding["import_specification_sha256"],
                "claim_sha256": self.sha256,
                "absolute_deadline_unix": binding["absolute_deadline_unix"],
                **({"development_cycle_id": binding["development_cycle_id"],
                    "development_cycle_authority_sha256": binding["development_cycle_authority_sha256"]}
                    if "development_cycle_id" in binding else {}),
            },
            implementation_retest=self.payload.get("implementation_retest"),
            remaining_role_limits=(self.payload.get("authorized_continuation")
                or self.payload.get("implementation_retest") or self.payload.get("shared_original_allocation")
                or {}).get("remaining_role_limits"),
            development_cycle=(self.payload.get("development_cycle")
                or (self.payload.get("implementation_retest") or {}).get("inherited_development_cycle")),
            authorized_continuation=self.payload.get("authorized_continuation"),
            shared_original_allocation=self.payload.get("shared_original_allocation"),
            component_work=self.payload.get("component_work"),
        )


@dataclass(frozen=True)
class GuideCorrectionBootstrap:
    child_run_id: str
    output_path: Path
    page_id: str
    configuration_sha256: str
    absolute_deadline_unix: float
    lineage: dict[str, Any]
    implementation_retest: dict[str, Any] | None = None
    remaining_role_limits: dict[str, int] | None = None
    development_cycle: dict[str, Any] | None = None
    authorized_continuation: dict[str, Any] | None = None
    shared_original_allocation: dict[str, Any] | None = None
    component_work: dict[str, Any] | None = None

    def verify(self, directory: Path, run_id: str, configuration: Mapping[str, Any]) -> None:
        if (directory.resolve() != self.output_path.resolve() or run_id != self.child_run_id
                or digest(dict(configuration)) != self.configuration_sha256
                or self.lineage.get("page_id") != self.page_id
                or self.lineage.get("absolute_deadline_unix") != self.absolute_deadline_unix):
            raise CorrectionContractProblem("correction_bootstrap_identity_changed")


class ImplementationRetestDiagnosis(CorrectionModel):
    """Selected independent review of this particular implementation failure."""

    schema_version: Literal["implementation_retest_diagnosis.v1"] = "implementation_retest_diagnosis.v1"
    author_kind: Literal["agent"] = "agent"
    implementer_id: Text
    reviewer_id: Text
    disposition: Literal["accepted"]
    original_claim_sha256: SHA256
    terminal_failure_sha256: SHA256
    previous_code_sha256: SHA256
    reviewed_code_sha256: SHA256
    policy_raw_sha256: SHA256
    review_artifacts: tuple[GuideArtifactBinding, ...]
    reason: Text


class ImplementationRetestAuthority(CorrectionModel):
    """One recorded exception; a parsed record alone cannot claim a retest."""

    schema_version: Literal["implementation_retest_authority.v1"] = "implementation_retest_authority.v1"
    policy: GuideArtifactBinding
    diagnosis: GuideArtifactBinding
    original_claim: GuideArtifactBinding
    original_request: GuideArtifactBinding
    terminal_manifest: GuideArtifactBinding
    terminal_runtime: GuideArtifactBinding
    terminal_successor: GuideArtifactBinding
    terminal_report: GuideArtifactBinding
    terminal_failure: GuideArtifactBinding
    source_artifacts: tuple[GuideArtifactBinding, ...]
    native_artifacts: tuple[GuideArtifactBinding, ...]
    original_accounting_sha256: SHA256
    new_request_sha256: SHA256


class OriginalOwnerMapRetestPolicy(CorrectionModel):
    """One reviewed retry which restores no source authority from the failure."""

    schema_version: Literal["original_owner_map_retest_policy.v1"] = "original_owner_map_retest_policy.v1"
    owner_authorization: GuideArtifactBinding
    accepted_owner_snapshot_sha256: SHA256
    source_bindings_sha256: SHA256
    publication_approval: Literal[False] = False
    scope: Literal["original accepted complete owner; maps and derived gaps only; failed research is evidence/accounting only"]


class OriginalOwnerStoryRetestPolicy(CorrectionModel):
    """A declared source-free retry of an already admitted story-group return."""

    schema_version: Literal["original_owner_story_retest_policy.v2"] = "original_owner_story_retest_policy.v2"
    owner_authorization: GuideArtifactBinding
    accepted_owner_snapshot_sha256: SHA256
    source_bindings_sha256: SHA256
    publication_approval: Literal[False] = False
    scope: Literal["original accepted complete owner; source-free V3 story-group reconciliation only; failed work is evidence/accounting only"]


class OwnerTechnicalRetestAuthorization(CorrectionModel):
    """A current coordinator decision under owner authority, not a historical cycle."""

    schema_version: Literal["owner_technical_retest_authorization.v1"] = "owner_technical_retest_authorization.v1"
    authority_kind: Literal["coordinator_under_owner_standing_authority"]
    approver_id: Text
    authority_basis: Text
    correction_root_run_id: Text
    root_manifest_raw_sha256: SHA256
    page_id: Text
    original_child_run_id: Text
    original_request_sha256: SHA256
    terminal_failure_sha256: SHA256
    new_request_sha256: SHA256
    reviewed_profile_sha256: SHA256
    approved_attempts: Literal[1] = 1
    publication_approval: Literal[False] = False


class OriginalOwnerTechnicalRetestPolicy(CorrectionModel):
    """One exact prewriting retry; failed proposals supply no accepted authority."""

    schema_version: Literal["original_owner_technical_retest_policy.v3"] = "original_owner_technical_retest_policy.v3"
    owner_authorization: GuideArtifactBinding
    accepted_owner_snapshot_sha256: SHA256
    source_bindings_sha256: SHA256
    original_request_sha256: SHA256
    terminal_failure_sha256: SHA256
    publication_approval: Literal[False] = False
    scope: Literal["exact prewriting technical retry from original accepted owner; failed work is evidence/accounting only"]


def original_owner_story_retest_scope(owner: Any, request: GuideCorrectionRequest) -> bool:
    """Recognize existing retirement-only rights, never grant new research rights.

    Full ordinary admission still authenticates the request's source and decision
    context. This additional retry gate checks its actual retained owner domain.
    """
    from types import SimpleNamespace

    from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV3
    from pipeline.research.guide_correction_entries import entry_owner_records
    from pipeline.research.guide_decision_context import entry_question_state
    from pipeline.research.guide_story_reconciliation import validate_reconciliation_admission

    if (not isinstance(request, GuideCorrectionRequestV3) or request.owner != "entries"
            or request.kind != "story_group_reconciliation" or owner.entries.story_decisions is None
            or any(row.field_name == "questions" for row in request.allowed_mutations)):
        return False
    context = request.decision_context
    records = entry_owner_records(owner.entries, page_id=request.page_id)
    state = entry_question_state(owner.entries)
    if (context.owner != request.owner or context.page_id != request.page_id
            or context.depiction_key != request.depiction_key or context.parent_manifest != request.parent_manifest
            or context.sources != request.sources
            or context.owner_records_sha256 != digest([{"target_key": k[0], "field_name": k[1], "sha256": v}
                for k, v in sorted(records.items())])
            or request.question_revisions != {q.key: digest(q.model_dump(mode="json")) for q in state.effective_questions}):
        return False
    try:
        validate_reconciliation_admission(request, SimpleNamespace(record_hashes=records), owner.artifact_roots)
    except (ValueError, KeyError):
        return False
    return True


@dataclass(frozen=True)
class QualifiedImplementationRetest:
    authority: ImplementationRetestAuthority
    artifact_roots: Mapping[str, Path]
    metadata: dict[str, Any]
    remaining_role_limits: dict[str, int]
    original_owner: Any = None


def implementation_retest_accounting(campaign_path: Path, run_id: str) -> dict[str, Any]:
    """Read only this child's actual or reserved charge, never reopen a ledger."""
    from pipeline.research.codex_runtime import CodexCampaignLedger

    data = json.loads(Path(campaign_path).read_bytes())
    if data.get("schema_version") != "codex_subscription_ledger.v1":
        raise CorrectionContractProblem("implementation_retest_campaign_schema")
    operations = {key: row for key, row in data["operations"].items() if row.get("run") == run_id}
    calls, tokens = CodexCampaignLedger._totals(data, run_id)
    return {"campaign_id": data["campaign_id"], "max_calls": data["max_calls"], "max_tokens": data["max_tokens"],
        "run": data["runs"].get(run_id), "operations": operations, "used_calls": calls, "used_tokens": tokens}


def shared_original_correction_allocation(owner_inputs: Any, request: GuideCorrectionRequest,
        campaign_path: Path) -> dict[str, Any]:
    """Adapt an actual qualified ancestor to the existing shared-pool counter."""
    from types import SimpleNamespace

    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
    from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs

    if not isinstance(owner_inputs, VerifiedGuideOwnerInputs):
        raise CorrectionContractProblem("correction_shared_allocation_qualified_owner_required")
    owner_inputs.validate()
    campaign = json.loads(Path(campaign_path).read_bytes())
    groups = campaign.get("shared_allocations", {})
    selected = [(key, value) for key, value in groups.items()
        if key == request.root_manifest.raw_sha256 or request.parent_run_id in value["members"]]
    if len(selected) > 1:
        raise CorrectionContractProblem("correction_shared_allocation_ambiguous_ancestor")
    root_hash, ancestor_id = ((selected[0][0], selected[0][1]["ancestor_run_id"]) if selected
        else (request.root_manifest.raw_sha256, request.correction_root_run_id))
    candidates = {}
    for root_id, raw_path in owner_inputs.artifact_roots.items():
        path = Path(raw_path).resolve()
        manifest_path = path / "run-manifest.json"
        if not manifest_path.is_file() or not (path / "runtime-state.json").is_file():
            continue
        raw = manifest_path.read_bytes()
        if sha256(raw).hexdigest() != root_hash:
            continue
        manifest = json.loads(raw)
        if (manifest.get("schema_version") != "research_run.v1"
                or manifest.get("frozen", {}).get("run_id") != ancestor_id):
            continue
        candidates[path] = GuideArtifactBinding(root_id=root_id, path="run-manifest.json",
            raw_sha256=root_hash, canonical_payload_sha256=digest(manifest))
    if len(candidates) != 1:
        raise CorrectionContractProblem("correction_shared_allocation_ancestor_not_qualified")
    path, manifest_binding = next(iter(candidates.items()))
    adapter = SimpleNamespace(parent_root=path, parent_run_id=ancestor_id, parent_manifest=manifest_binding,
        page_id=request.page_id, campaign_id=request.execution.campaign_id)
    return entry_prefix_allocation(adapter, Path(campaign_path), child_run_id=request.execution.child_run_id)


def implementation_retest_roots(authority_path: Path, campaign_path: Path,
        request: GuideCorrectionRequest, *, authority: ImplementationRetestAuthority | None = None) -> dict[str, Path]:
    """Select the recorded original slot and child, without a new roots mapping."""
    directory = _claim_directory(campaign_path, request)
    if authority is not None:
        from hashlib import sha256

        from pipeline.research.guide_correction_cycle import CYCLE_DIRECTORY

        candidates = [candidate for candidate in (directory, directory / CYCLE_DIRECTORY)
            if (candidate / "claim.json").is_file()
            and sha256((candidate / "claim.json").read_bytes()).hexdigest() == authority.original_claim.raw_sha256
            and (candidate / "request.json").is_file()
            and sha256((candidate / "request.json").read_bytes()).hexdigest() == authority.original_request.raw_sha256]
        if len(candidates) != 1:
            raise CorrectionContractProblem("implementation_retest_original_claim_path")
        directory = candidates[0]
    claim = json.loads((directory / "claim.json").read_bytes())
    return {"implementation-retest": Path(authority_path).resolve().parent,
        "original-admission": directory, "original-attempt": Path(claim["binding"]["output_path"]).resolve()}


def _claimed_retest_allocation(request: GuideCorrectionRequest, authority: ImplementationRetestAuthority,
        campaign_path: Path) -> dict[str, Any] | None:
    """Read a historical grant only from this exact terminal, already-owned slot."""
    from pipeline.research.results import read_manifest

    directory = _claim_directory(campaign_path, request) / "implementation-retest"
    claim_path = directory / "claim.json"
    if not claim_path.is_file():
        return None
    claim = json.loads(claim_path.read_bytes())
    binding = claim.get("binding", {})
    if (binding.get("request_sha256") != authority.new_request_sha256
            or binding.get("child_run_id") != request.execution.child_run_id
            or binding.get("output_path") != str(Path(request.execution.output_path).resolve())):
        return None
    output = Path(request.execution.output_path).resolve()
    state_path = output / "runtime-state.json"
    if not state_path.is_file():
        return None
    runtime = json.loads(state_path.read_bytes())
    if runtime.get("state") not in {"incomplete", "preview_ready", "complete"}:
        return None
    manifest = read_manifest(output)
    frozen = manifest["frozen"]
    metadata = claim.get("implementation_retest")
    if (json.loads((directory / "request.json").read_bytes()) != request.model_dump(mode="json")
            or binding.get("campaign_path") != str(Path(campaign_path).resolve())
            or frozen.get("run_id") != request.execution.child_run_id
            or frozen.get("configuration") != request.execution.configuration
            or runtime.get("configuration_hash") != manifest["frozen_digest"]
            or runtime.get("deadline") != request.execution.absolute_deadline_unix
            or frozen.get("guide_correction_lineage", {}).get("request_sha256") != authority.new_request_sha256
            or digest(frozen.get("code")) != request.execution.profile.code_sha256
            or frozen.get("guide_correction_lineage", {}).get("claim_sha256") != digest(claim)
            or not isinstance(metadata, dict) or metadata != frozen.get("guide_implementation_retest")
            or metadata.get("new_request_sha256", authority.new_request_sha256) != authority.new_request_sha256
            or metadata.get("authority_sha256") != digest(authority.model_dump(mode="json"))
            or "correction/implementation-retest-accounting.json" not in manifest["artifacts"]
            or json.loads((output / "correction/implementation-retest-accounting.json").read_bytes()) != metadata
            or json.loads((output / "correction/implementation-retest-authority.json").read_bytes()) != authority.model_dump(mode="json")):
        raise CorrectionContractProblem("implementation_retest_historical_claim_changed")
    allocation = metadata.get("original_shared_allocation")
    if not isinstance(allocation, dict):
        raise CorrectionContractProblem("implementation_retest_historical_allocation_missing")
    return allocation


def qualify_implementation_retest(authority: ImplementationRetestAuthority, *, request: GuideCorrectionRequest,
        campaign_path: Path, roots: Mapping[str, Path], now_unix: float | None = None,
        original_owner: Any = None) -> QualifiedImplementationRetest:
    """Authenticate the manual exception and subtract the failed attempt's use."""
    from pipeline.research.archive_read_context import require_live_archive_access

    require_live_archive_access()
    from pipeline.research.results import read_manifest

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise CorrectionContractProblem("implementation_retest_" + reason)

    authority = ImplementationRetestAuthority.model_validate_json(authority.model_dump_json())
    require(authority.new_request_sha256 == digest(request.model_dump(mode="json")), "request_changed")
    fields = ("policy", "diagnosis", "original_claim", "original_request", "terminal_manifest", "terminal_runtime",
              "terminal_successor", "terminal_report", "terminal_failure")
    values = {name: verify_artifact_binding(getattr(authority, name), roots).value for name in fields}
    for binding in (*authority.source_artifacts, *authority.native_artifacts):
        verify_artifact_binding(binding, roots)
    from pipeline.research.guide_correction_contracts import parse_correction_request_json

    old = parse_correction_request_json(canonical_bytes(values["original_request"]))
    original_owner_policy = None
    policy_schema = values["policy"].get("schema_version") if isinstance(values["policy"], dict) else None
    technical_retry = policy_schema == "original_owner_technical_retest_policy.v3"
    require(not (isinstance(policy_schema, str) and policy_schema.startswith("original_owner_")
        and policy_schema not in {"original_owner_map_retest_policy.v1", "original_owner_story_retest_policy.v2",
            "original_owner_technical_retest_policy.v3"}),
        "original_owner_policy_unknown")
    story_owner_retry = isinstance(values["policy"], dict) and values["policy"].get("schema_version") == "original_owner_story_retest_policy.v2"
    if isinstance(values["policy"], dict) and values["policy"].get("schema_version") in {
            "original_owner_map_retest_policy.v1", "original_owner_story_retest_policy.v2", "original_owner_technical_retest_policy.v3"}:
        from types import SimpleNamespace

        from pipeline.research.guide_correction_entries import is_map_only_entry_correction
        from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs

        original_owner_policy = (OriginalOwnerTechnicalRetestPolicy.model_validate(values["policy"]) if technical_retry else
            OriginalOwnerStoryRetestPolicy.model_validate(values["policy"]) if story_owner_retry
            else OriginalOwnerMapRetestPolicy.model_validate(values["policy"]))
        require(isinstance(original_owner, VerifiedGuideOwnerInputs), "original_owner_capability_required")
        original_owner.validate()
        require(original_owner.provenance is not None and original_owner.basis.ready
            and original_owner.basis.metadata.id == request.page_id
            and original_owner.provenance.parent_manifest.raw_sha256 == request.parent_manifest.raw_sha256
            and original_owner.provenance.depiction_key == request.depiction_key
            and original_owner.snapshot_sha256 == original_owner_policy.accepted_owner_snapshot_sha256
            and digest(request.sources.model_dump(mode="json")) == original_owner_policy.source_bindings_sha256
            and original_owner.library.view_digest == request.sources.reader_view_sha256
            and original_owner.library.source_view_ref == request.sources.capture_view_sha256
            and (request.owner == "entries" and request.kind in {"roster_question_relevance", "entry_requalification"} if technical_retry else
                original_owner_story_retest_scope(original_owner, request) if story_owner_retry
                else is_map_only_entry_correction(SimpleNamespace(entries=original_owner.entries, owner_inputs=original_owner), request)),
            "original_owner_or_map_scope_changed")
        approved = verify_artifact_binding(original_owner_policy.owner_authorization, roots).value
        if technical_retry:
            approval = OwnerTechnicalRetestAuthorization.model_validate(approved)
            require(approval.correction_root_run_id == request.correction_root_run_id
                and approval.root_manifest_raw_sha256 == request.root_manifest.raw_sha256
                and approval.page_id == request.page_id and approval.original_child_run_id == old.execution.child_run_id
                and approval.original_request_sha256 == original_owner_policy.original_request_sha256 == digest(old.model_dump(mode="json"))
                and approval.terminal_failure_sha256 == original_owner_policy.terminal_failure_sha256 == authority.terminal_failure.raw_sha256
                and approval.new_request_sha256 == authority.new_request_sha256
                and approval.reviewed_profile_sha256 == digest(request.execution.profile.model_dump(mode="json")),
                "technical_retry_current_authorization_changed")
        else:
            require(approved.get("schema_version") == "owner_cycle_design_authorization.v1"
            and approved.get("scope") == "current editorial/completeness/recovery cycle only"
            and approved.get("publication_approval") is False
            and "preserve evidence and accounting" in approved.get("retained_restrictions", []),
                "original_owner_mode_not_authorized")
    from pipeline.research.guide_correction_cycle import (
        CYCLE_DIRECTORY,
        CYCLE_ID,
        DevelopmentCycleAuthority,
    )

    base_directory = _claim_directory(campaign_path, old)
    def selected_path(binding: GuideArtifactBinding) -> Path:
        return (Path(roots[binding.root_id]) / binding.path).resolve()
    original_directory = selected_path(authority.original_claim).parent
    cycle_directory = base_directory / CYCLE_DIRECTORY
    require(original_directory in {base_directory, cycle_directory}
        and original_directory.resolve().is_relative_to(base_directory), "original_claim_path")
    is_cycle = original_directory == cycle_directory
    require(original_owner_policy is None or not is_cycle, "original_owner_mode_requires_ordinary_attempt")
    require(selected_path(authority.original_claim) == original_directory / "claim.json"
        and selected_path(authority.original_request) == original_directory / "request.json", "original_claim_path")
    original_claim = values["original_claim"]
    require(original_claim.get("schema_version") == "guide_correction_claim.v1"
        and original_claim["binding"]["request_sha256"] == digest(old.model_dump(mode="json"))
        and original_claim["binding"].get("campaign_path") == str(Path(campaign_path).resolve()), "original_claim_changed")
    child = Path(old.execution.output_path).resolve()
    for name, expected in (("terminal_manifest", "run-manifest.json"), ("terminal_runtime", "runtime-state.json"),
            ("terminal_successor", "correction/successor.json"), ("terminal_report", "guide-report.json")):
        require(selected_path(getattr(authority, name)) == child / expected, "terminal_path")
    manifest = read_manifest(child)
    require(values["terminal_manifest"] == manifest, "manifest_changed")
    require(manifest["frozen"].get("run_id") == old.execution.child_run_id
        and manifest["frozen"].get("configuration") == old.execution.configuration
        and manifest["frozen"].get("guide_correction_lineage", {}).get("claim_sha256") == digest(original_claim),
        "original_execution_changed")
    inherited_cycle = None
    if is_cycle:
        cycle_path = "correction/development-cycle-authority.json"
        require(cycle_path in manifest["artifacts"], "cycle_authority_missing")
        cycle_authority = DevelopmentCycleAuthority.model_validate_json((child / cycle_path).read_bytes())
        inherited_cycle = manifest["frozen"].get("guide_development_cycle")
        lineage = manifest["frozen"].get("guide_correction_lineage", {})
        require(isinstance(inherited_cycle, dict)
            and inherited_cycle.get("schema_version") == "qualified_development_cycle.v1"
            and inherited_cycle.get("cycle_id") == CYCLE_ID
            and original_claim.get("development_cycle") == inherited_cycle
            and original_claim["binding"].get("development_cycle_id") == CYCLE_ID
            and original_claim["binding"].get("development_cycle_authority_sha256") == inherited_cycle.get("authority_sha256")
            and lineage.get("development_cycle_id") == CYCLE_ID
            and cycle_authority.new_request_sha256 == digest(old.model_dump(mode="json"))
            and inherited_cycle.get("new_request_sha256") == cycle_authority.new_request_sha256
            and inherited_cycle.get("authority_sha256") == digest(cycle_authority.model_dump(mode="json"))
            and lineage.get("development_cycle_authority_sha256") == inherited_cycle.get("authority_sha256")
            and inherited_cycle.get("absolute_deadline_unix") == old.execution.absolute_deadline_unix,
            "cycle_identity_changed")
    runtime, successor, report, failure = (values[name] for name in
        ("terminal_runtime", "terminal_successor", "terminal_report", "terminal_failure"))
    GuideDecisionSuccessor.model_validate_json(canonical_bytes(successor))
    require(selected_path(authority.terminal_failure).is_relative_to(child)
        and manifest["artifacts"].get(selected_path(authority.terminal_failure).relative_to(child).as_posix())
            == authority.terminal_failure.raw_sha256,
        "failure_not_manifested")
    require(runtime.get("state") == "incomplete" and runtime.get("configuration_hash") == manifest["frozen_digest"]
        and runtime.get("deadline") == old.execution.absolute_deadline_unix, "old_runtime_not_terminal")
    require(successor.get("owner_decision") in {"blocked", "rejected"} and successor.get("selected_result") == "parent"
        and successor.get("request_sha256") == digest(old.model_dump(mode="json")), "old_owner_accepted")
    require(report.get("complete") is False and report.get("status") == "incomplete"
        and report.get("run_id") == old.execution.child_run_id
        and report.get("frozen_digest") == manifest["frozen_digest"]
        and report.get("lineage") == manifest["frozen"].get("guide_correction_lineage")
        and set(report.get("pages", {})) == {old.page_id}, "old_report_changed")
    require(not any(row.get("page") or row.get("prepared_draft") for row in report["pages"].values())
        and not any((child / "guides").glob("**/page.json"))
        and not any(path.endswith("/page.json") or "guide-bound-prose-" in path for path in manifest["artifacts"]),
        "old_manuscript_exists")
    if is_cycle:
        require(selected_path(authority.terminal_failure) == child / "correction/stop.json"
            and failure.get("owner_accepted") is False
            and failure.get("reason") in report["pages"][old.page_id].get("blockers", []), "cycle_stop_changed")
    else:
        if original_owner_policy is None:
            require(report.get("source_view_digest") == old.sources.reader_view_sha256
                and failure.get("source_view_digest") == old.sources.reader_view_sha256
                and failure.get("frozen_digest") == manifest["frozen_digest"], "old_source_changed")
        else:
            require(selected_path(authority.terminal_failure) == child / "correction/stop.json"
                and failure.get("owner_accepted") is False
                and failure.get("reason") in report["pages"][old.page_id].get("blockers", []),
                "original_owner_failure_record_changed")
            source_return_path = "correction/source-return.json"
            require(source_return_path in manifest["artifacts"], "original_owner_failed_source_return_missing")
            source_return = json.loads((child / source_return_path).read_bytes())
            require(source_return.get("schema_version") == "guide_correction_source_return.v1"
                and source_return.get("prior_source_bindings") == old.sources.model_dump(mode="json")
                and source_return.get("result_reader_view_digest") == report.get("source_view_digest")
                and source_return.get("result_reader", {}).get("view_digest") == report.get("source_view_digest"),
                "original_owner_failed_source_record_changed")
            if story_owner_retry or technical_retry:
                require(report.get("source_view_digest") == old.sources.reader_view_sha256
                    and source_return.get("result_reader") == original_owner.library.manifest(),
                    "source_free_story_failure_changed_sources")
    before, after = old.model_dump(mode="json"), request.model_dump(mode="json")
    require({k:v for k,v in before.items() if k != "execution"} == {k:v for k,v in after.items() if k != "execution"},
        "scope_changed")
    require(old.execution.child_run_id != request.execution.child_run_id and child != Path(request.execution.output_path).resolve(),
        "same_child")
    output = Path(request.execution.output_path).resolve()
    require(all(not output.is_relative_to(Path(root).resolve()) and not Path(root).resolve().is_relative_to(output)
        for root in roots.values()), "output_overlaps_retained_inputs")
    require(old.execution.campaign_id == request.execution.campaign_id
        and old.execution.campaign_max_calls == request.execution.campaign_max_calls
        and old.execution.campaign_max_tokens == request.execution.campaign_max_tokens
        and old.execution.absolute_deadline_unix == request.execution.absolute_deadline_unix, "lifetime_changed")
    prior_profile, new_profile = old.execution.profile.model_dump(mode="json"), request.execution.profile.model_dump(mode="json")
    require(prior_profile["code_sha256"] != new_profile["code_sha256"], "no_implementation_change")
    implementation_fields = {"code_sha256", "prompts_sha256", "schemas_sha256"} if technical_retry else {"code_sha256"}
    require({k:v for k,v in prior_profile.items() if k not in implementation_fields}
        == {k:v for k,v in new_profile.items() if k not in implementation_fields}, "execution_profile_changed")
    diagnosis = ImplementationRetestDiagnosis.model_validate_json(canonical_bytes(values["diagnosis"]))
    require(diagnosis.implementer_id != diagnosis.reviewer_id and bool(diagnosis.review_artifacts)
        and diagnosis.original_claim_sha256 == authority.original_claim.raw_sha256
        and diagnosis.terminal_failure_sha256 == authority.terminal_failure.raw_sha256
        and diagnosis.previous_code_sha256 == prior_profile["code_sha256"]
        and diagnosis.reviewed_code_sha256 == new_profile["code_sha256"]
        and diagnosis.policy_raw_sha256 == authority.policy.raw_sha256, "diagnosis_changed")
    for binding in diagnosis.review_artifacts:
        verify_artifact_binding(binding, roots)
    map_growth_proof = None
    if is_cycle and report.get("source_view_digest") != old.sources.reader_view_sha256:
        from pipeline.research.guide_correction_inputs import audit_saved_correction_maps

        proofs = [(binding, verify_artifact_binding(binding, roots).value) for binding in diagnosis.review_artifacts
            if binding.json_member is None]
        proofs = [(binding, value) for binding, value in proofs
            if isinstance(value, dict) and value.get("schema_version") == "guide_correction_map_sources.v2"]
        require(len(proofs) == 1, "map_growth_proof_required")
        binding, recorded = proofs[0]
        recomputed = audit_saved_correction_maps(child)
        require(recorded == recomputed
            and recorded.get("child_manifest_raw_sha256") == authority.terminal_manifest.raw_sha256
            and recorded.get("request_sha256") == digest(old.model_dump(mode="json"))
            and recorded.get("before_reader_view_sha256") == old.sources.reader_view_sha256
            and recorded.get("after_reader_view_sha256") == report.get("source_view_digest"), "map_growth_proof_changed")
        map_growth_proof = binding.model_dump(mode="json")
    campaign = json.loads(Path(campaign_path).read_bytes())
    require(not campaign.get("blocked") and not any(row.get("status") in {"dispatched", "outcome_unknown"}
        for row in campaign.get("operations", {}).values()), "campaign_unresolved")
    if technical_retry:
        require(not any(row.get("status") == "reserved" for row in campaign.get("operations", {}).values()),
            "campaign_unresolved")
        own_claim_path = base_directory / "implementation-retest" / "claim.json"
        own_claim = json.loads(own_claim_path.read_bytes()) if own_claim_path.is_file() else {}
        own_binding = own_claim.get("binding", {})
        same_child = (own_binding.get("request_sha256") == authority.new_request_sha256
            and own_binding.get("child_run_id") == request.execution.child_run_id
            and own_binding.get("output_path") == str(Path(request.execution.output_path).resolve()))
        require(all(row.get("status") in {"complete", "incomplete", "superseded"}
            or (run_id == request.execution.child_run_id and row.get("status") == "active" and same_child)
            for run_id, row in campaign.get("runs", {}).items()), "campaign_active_run")
    accounting = implementation_retest_accounting(campaign_path, old.execution.child_run_id)
    require(digest(accounting) == authority.original_accounting_sha256, "accounting_changed")
    require(accounting["campaign_id"] == old.execution.campaign_id
        and accounting["max_calls"] == old.execution.campaign_max_calls
        and accounting["max_tokens"] == old.execution.campaign_max_tokens
        and isinstance(accounting["run"], dict) and accounting["run"].get("status") == "incomplete"
        and accounting["run"].get("max_calls") == old.execution.configuration["codex_run_max_calls"]
        and accounting["run"].get("max_tokens") == old.execution.configuration["codex_run_max_tokens"], "campaign_changed")
    require(not any(row.get("remaining", 0) for row in accounting["run"].get("protected_calls", {}).values()),
        "original_reserve_not_closed")
    operations = accounting["operations"]
    require((bool(operations) or story_owner_retry or technical_retry) and all(row.get("status") == "completed" for row in operations.values()), "uncertain_native_operation")
    counted = {operation for rows in runtime["counted_operations"].values() for operation in rows}
    ledger_roles: dict[str, set[str]] = {}
    for row in operations.values():
        ledger_roles.setdefault(row["role"], set()).add(row["id"])
    require(counted == {row["id"] for row in operations.values()}
        and {role: set(rows) for role, rows in runtime["counted_operations"].items() if rows} == ledger_roles
        and all(len(rows) == len(set(rows)) for rows in runtime["counted_operations"].values())
        and all(runtime["counters"].get(role, 0) == len(rows) for role, rows in runtime["counted_operations"].items()),
        "runtime_accounting_changed")
    native_files = {path.relative_to(child).as_posix() for path in (child / "model-operations").glob("*/*.json")}
    native_directory = child / "model-operations"
    # A pre-dispatch source-free failure never created a native archive. The
    # already verified empty ledger/counters and the exact native file check
    # below still require an actually empty attempt, not missing spent work.
    native_operations = (set() if (story_owner_retry or technical_retry) and not operations and not native_directory.exists()
        else {path.name for path in native_directory.iterdir() if path.is_dir()})
    require(native_operations == {row["id"] for row in operations.values()}, "native_operation_set_changed")
    require({selected_path(b).relative_to(child).as_posix() for b in authority.native_artifacts} == native_files,
        "native_artifacts_incomplete")
    for row in operations.values():
        folder = child / "model-operations" / safe_id(row["id"])
        native_request = json.loads((folder / "codex-request.json").read_bytes())
        receipt = json.loads((folder / "codex-response-receipt.json").read_bytes())
        dispatch = json.loads((folder / "codex-dispatch.json").read_bytes())
        require(digest(native_request) == row["fingerprint"] == receipt.get("request_fingerprint")
            == dispatch.get("request_fingerprint") and receipt.get("returncode") == 0 and receipt.get("redacted") is False,
            "native_receipt_changed")
        require(native_request.get("run_id") == old.execution.child_run_id
            and native_request.get("operation_id") == row["id"] and native_request.get("role") == row["role"],
            "native_identity_changed")
    source_files = {path.relative_to(child).as_posix() for path in (child / "sources/results").glob("*.json")}
    for name in ("sources/action-state.json", "sources/http-budget/state.json", "sources/acquisitions/state.json"):
        if (child / name).exists():
            source_files.add(name)
    require({selected_path(b).relative_to(child).as_posix() for b in authority.source_artifacts} == source_files,
        "source_artifacts_incomplete")
    def attempts(name: str) -> int:
        return json.loads((child / name).read_bytes())["attempts"] if (child / name).exists() else 0
    journals = [json.loads(path.read_bytes()) for path in (child / "sources/results").glob("*.json")]
    require(all(j.get("status") == "completed" and j.get("fingerprint") == digest(j["request"])
        and j.get("result_hash") == digest(j["result"]) for j in journals), "uncertain_source_operation")
    actions = attempts("sources/action-state.json")
    require(actions >= len(journals), "source_count_regressed")
    source_attempts = max(attempts("sources/http-budget/state.json"), attempts("sources/acquisitions/state.json"))
    expected_roles = {old.page_id + "-" + role: old.execution.configuration[field] for role, field in (
        ("research", "research_turns"), ("boundary", "boundary_turns"), ("writer", "writer_turns"),
        ("review", "review_turns"), ("revisits", "max_revisits"), ("direct-review", "review_turns"))}
    expected_roles[old.page_id + "-direct-writer"] = 2
    require(not set(runtime["counters"]) - expected_roles.keys(), "role_allocation_changed")
    if original_owner_policy is None:
        require(runtime["limits"] == expected_roles, "role_allocation_changed")
    else:
        require(set(runtime["limits"]) == set(expected_roles)
            and all(type(value) is int and 0 <= value <= expected_roles[role] for role, value in runtime["limits"].items()),
            "role_allocation_changed")
        expected_roles = dict(runtime["limits"])
    role_limits = {role: cap - runtime["counters"].get(role, 0) for role, cap in expected_roles.items()}
    require(all(value >= 0 for value in role_limits.values()), "role_count_exceeded")
    caps = {"codex_run_max_calls": old.execution.configuration["codex_run_max_calls"] - accounting["used_calls"],
        "codex_run_max_tokens": old.execution.configuration["codex_run_max_tokens"] - accounting["used_tokens"],
        "source_max_actions": old.execution.configuration["source_max_actions"] - actions,
        "source_max_attempts": old.execution.configuration["source_max_attempts"] - source_attempts}
    original_allocation = None
    if original_owner_policy is not None:
        original_allocation = _claimed_retest_allocation(request, authority, Path(campaign_path))
        if original_allocation is None:
            original_allocation = shared_original_correction_allocation(original_owner, request, Path(campaign_path))
        caps = {name: min(value, original_allocation["remaining"][name]) for name, value in caps.items()}
        role_limits = {role: min(value, original_allocation["remaining_role_limits"][role]) for role, value in role_limits.items()}
    for name, value in request.execution.configuration.items():
        require(type(value) is int and 0 < value <= caps[name] if name in caps
                else value == old.execution.configuration[name], "allocation_changed")
    now = time.time() if now_unix is None else now_unix
    require(now < old.execution.absolute_deadline_unix, "deadline_expired")
    metadata = {"schema_version": "qualified_implementation_retest.v1", "authority_sha256": digest(authority.model_dump(mode="json")),
        "policy_raw_sha256": authority.policy.raw_sha256, "original_claim_raw_sha256": authority.original_claim.raw_sha256,
        "original_child_run_id": old.execution.child_run_id, "original_output_path": str(child),
        "original_request_sha256": digest(before),
        "original_accounting_sha256": authority.original_accounting_sha256,
        "used_calls": accounting["used_calls"], "used_tokens": accounting["used_tokens"],
        "used_role_counts": runtime["counters"], "used_source_actions": actions, "used_source_attempts": source_attempts,
        "remaining_caps": caps, "remaining_role_limits": role_limits,
        "absolute_deadline_unix": old.execution.absolute_deadline_unix}
    if inherited_cycle is not None:
        metadata.update(inherited_development_cycle=inherited_cycle, original_admission_path=str(original_directory),
            map_growth_proof=map_growth_proof)
    if original_owner_policy is not None:
        metadata["original_accepted_owner_only"] = {
            "accepted_owner_snapshot_sha256": original_owner.snapshot_sha256,
            "source_bindings_sha256": original_owner_policy.source_bindings_sha256,
            "failed_source_authority_reused": False}
        if story_owner_retry:
            metadata["original_accepted_owner_only"].update(
                schema_version="original_owner_story_retest.v2", scope_kind="source_free_story_group_reconciliation")
        if technical_retry:
            metadata["original_accepted_owner_only"].update(schema_version="original_owner_technical_retest.v3",
                scope_kind="exact_prewriting_technical_retry", original_request_sha256=digest(before),
                terminal_failure_sha256=authority.terminal_failure.raw_sha256,
                current_authorization_raw_sha256=original_owner_policy.owner_authorization.raw_sha256,
                reviewed_profile_sha256=digest(new_profile))
        metadata["original_shared_allocation"] = original_allocation
    return QualifiedImplementationRetest(authority, dict(roots), metadata, role_limits,
        original_owner if original_owner_policy is not None else None)


def claim_correction(
    request: GuideCorrectionRequest, admission: GuideCorrectionAdmission, *,
    campaign_path: Path, execution_record: Mapping[str, Any], now_unix: float | None = None,
    retest_authority: QualifiedImplementationRetest | None = None,
    development_cycle: QualifiedDevelopmentCycle | None = None,
    authorized_continuation: QualifiedAuthorizedContinuation | None = None,
    shared_original_allocation: dict[str, Any] | None = None,
    component_work: Any = None,
) -> GuideCorrectionClaim:
    """Claim once, or recognize the identical child after an interruption.

    The coordinator must already have verified parent inputs and qualified the
    full execution record. A request/code/new-ID change cannot acquire this slot.
    """
    from pipeline.research.archive_read_context import require_live_archive_access

    require_live_archive_access()
    now = time.time() if now_unix is None else now_unix
    if shared_original_allocation is not None and any(value is not None for value in (
            retest_authority, development_cycle, authorized_continuation)):
        raise CorrectionContractProblem("correction_shared_allocation_requires_ordinary_claim")
    if admission.request_sha256 != digest(request.model_dump(mode="json")):
        raise CorrectionContractProblem("correction_admission_request_changed")
    safe_id(request.execution.child_run_id)
    if now >= admission.absolute_deadline_unix:
        raise CorrectionContractProblem("correction_child_deadline_expired")
    binding = {
        "root_run_id": request.correction_root_run_id,
        "root_manifest_raw_sha256": request.root_manifest.raw_sha256,
        "parent_run_id": request.parent_run_id,
        "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256,
        "page_id": request.page_id,
        "request_sha256": admission.request_sha256,
        "import_specification_sha256": admission.import_specification_sha256,
        "child_run_id": request.execution.child_run_id,
        "output_path": str(admission.canonical_output_path),
        "campaign_path": str(Path(campaign_path).resolve()),
        "campaign_id": request.execution.campaign_id,
        "configuration_sha256": digest(asdict(admission.configuration)),
        "execution_profile_sha256": digest(request.execution.profile.model_dump(mode="json")),
        "execution_record_sha256": digest(dict(execution_record)),
        "absolute_deadline_unix": admission.absolute_deadline_unix,
    }
    directory = _claim_directory(campaign_path, request)
    original_directory = directory
    if component_work is not None:
        from pipeline.research.guide_correction_cycle import (
            QualifiedComponentWork,
            qualify_component_work,
        )

        if (not isinstance(component_work, QualifiedComponentWork)
                or any(value is not None for value in (retest_authority, development_cycle, authorized_continuation))):
            raise CorrectionContractProblem("component_work_requires_exclusive_qualified_intake")
        checked_work = qualify_component_work(request, owner_inputs=component_work.owner_inputs,
            campaign_path=campaign_path, roots=component_work.artifact_roots, now_unix=now, sources=component_work.sources, component_inputs=component_work.component_inputs)
        if checked_work.metadata != component_work.metadata:
            raise CorrectionContractProblem("component_work_qualified_context_changed")
        directory = original_directory / "component-work" / component_work.metadata["work_identity_sha256"]
        transition = component_work.metadata.get("transition")
        if transition is not None:
            directory = directory / "technical-transitions" / transition["prior_claim_raw_sha256"]
    qualified = None
    cycle = None
    continuation = None
    if authorized_continuation is not None:
        from pipeline.research.guide_correction_cycle import (
            CONTINUATION_DIRECTORY,
            STANDING_CONTINUATION_DIRECTORY,
            AuthorizedContinuationAuthorityV2,
            QualifiedAuthorizedContinuation,
            qualify_authorized_continuation,
        )

        if retest_authority is not None or development_cycle is not None:
            raise CorrectionContractProblem("correction_execution_authorities_mutually_exclusive")
        if not isinstance(authorized_continuation, QualifiedAuthorizedContinuation):
            raise CorrectionContractProblem("authorized_continuation_requires_qualified_authority")
        continuation = qualify_authorized_continuation(authorized_continuation.authority, request=request,
            campaign_path=campaign_path, roots=authorized_continuation.artifact_roots, now_unix=now,
            work_checkpoint=authorized_continuation.work_checkpoint)
        if continuation.metadata != authorized_continuation.metadata:
            raise CorrectionContractProblem("authorized_continuation_qualified_context_changed")
        directory = (original_directory / STANDING_CONTINUATION_DIRECTORY / admission.request_sha256
            if isinstance(continuation.authority, AuthorizedContinuationAuthorityV2) else
            original_directory / CONTINUATION_DIRECTORY)
    if development_cycle is not None:
        from pipeline.research.guide_correction_cycle import (
            CYCLE_DIRECTORY,
            QualifiedDevelopmentCycle,
            qualify_development_cycle,
        )

        if retest_authority is not None:
            raise CorrectionContractProblem("development_cycle_conflicts_with_retest")
        if not isinstance(development_cycle, QualifiedDevelopmentCycle):
            raise CorrectionContractProblem("development_cycle_requires_qualified_authority")
        cycle = qualify_development_cycle(development_cycle.authority, request=request,
            campaign_path=campaign_path, roots=development_cycle.artifact_roots, now_unix=now)
        if cycle.metadata != development_cycle.metadata:
            raise CorrectionContractProblem("development_cycle_qualified_context_changed")
        binding["development_cycle_authority_sha256"] = cycle.metadata["authority_sha256"]
        binding["development_cycle_id"] = cycle.metadata["cycle_id"]
        directory = directory / CYCLE_DIRECTORY
    if retest_authority is not None:
        if not isinstance(retest_authority, QualifiedImplementationRetest):
            raise CorrectionContractProblem("implementation_retest_requires_qualified_authority")
        qualified = qualify_implementation_retest(retest_authority.authority, request=request,
            campaign_path=campaign_path, roots=retest_authority.artifact_roots, now_unix=now,
            original_owner=retest_authority.original_owner)
        if qualified.metadata != retest_authority.metadata or qualified.remaining_role_limits != retest_authority.remaining_role_limits:
            raise CorrectionContractProblem("implementation_retest_qualified_context_changed")
        binding["implementation_retest_authority_sha256"] = qualified.metadata["authority_sha256"]
        binding["implementation_retest_policy_sha256"] = qualified.metadata["policy_raw_sha256"]
        inherited_cycle = qualified.metadata.get("inherited_development_cycle")
        if inherited_cycle is not None:
            from pipeline.research.guide_correction_cycle import CYCLE_DIRECTORY

            directory = original_directory / CYCLE_DIRECTORY
            if qualified.metadata.get("original_admission_path") != str(directory):
                raise CorrectionContractProblem("implementation_retest_original_claim_path")
            binding["development_cycle_authority_sha256"] = inherited_cycle["authority_sha256"]
            binding["development_cycle_id"] = inherited_cycle["cycle_id"]
        directory = directory / "implementation-retest"
    for name in ("ownership", "claim.json", "request.json", "execution.json"):
        if not (directory / name).resolve().is_relative_to(directory):
            raise CorrectionContractProblem("correction_claim_path_escape")
    with run_lock((original_directory if cycle is not None or continuation is not None or component_work is not None else directory) / "ownership"):
        if component_work is not None:
            checked_work = qualify_component_work(request, owner_inputs=component_work.owner_inputs,
                campaign_path=campaign_path, roots=component_work.artifact_roots, now_unix=now, sources=component_work.sources, component_inputs=component_work.component_inputs)
            if checked_work.metadata != component_work.metadata:
                raise CorrectionContractProblem("component_work_qualified_context_changed")
        if continuation is not None:
            checked_continuation = qualify_authorized_continuation(continuation.authority, request=request,
                campaign_path=campaign_path, roots=continuation.artifact_roots, now_unix=now,
                work_checkpoint=continuation.work_checkpoint)
            if checked_continuation.metadata != continuation.metadata:
                raise CorrectionContractProblem("authorized_continuation_qualified_context_changed")
        if cycle is not None:
            checked = qualify_development_cycle(cycle.authority, request=request,
                campaign_path=campaign_path, roots=cycle.artifact_roots, now_unix=now)
            if checked.metadata != cycle.metadata:
                raise CorrectionContractProblem("development_cycle_qualified_context_changed")
        path = directory / "claim.json"
        if path.exists():
            payload = json.loads(path.read_bytes())
            if (set(payload) != {"schema_version", "created_at_unix", "binding", *( ["implementation_retest"] if qualified else []),
                    *(["development_cycle"] if cycle is not None else []),
                    *(["authorized_continuation"] if continuation is not None else []),
                    *(["shared_original_allocation"] if shared_original_allocation is not None else []),
                    *(["component_work"] if component_work is not None else [])}
                    or payload["schema_version"] != "guide_correction_claim.v1"
                    or payload["binding"] != binding):
                raise CorrectionContractProblem("correction_root_page_already_claimed")
            if component_work is not None and payload.get("component_work") != component_work.metadata:
                raise CorrectionContractProblem("component_work_retained_context_changed")
            if qualified is not None and payload.get("implementation_retest") != qualified.metadata:
                raise CorrectionContractProblem("implementation_retest_retained_context_changed")
            if cycle is not None and payload.get("development_cycle") != cycle.metadata:
                raise CorrectionContractProblem("development_cycle_retained_context_changed")
            if continuation is not None and payload.get("authorized_continuation") != continuation.metadata:
                raise CorrectionContractProblem("authorized_continuation_retained_context_changed")
            if shared_original_allocation is not None and payload.get("shared_original_allocation") != shared_original_allocation:
                raise CorrectionContractProblem("correction_shared_allocation_retained_context_changed")
        else:
            payload = {"schema_version": "guide_correction_claim.v1", "created_at_unix": now, "binding": binding}
            if component_work is not None:
                payload["component_work"] = component_work.metadata
            if shared_original_allocation is not None:
                payload["shared_original_allocation"] = shared_original_allocation
            if qualified is not None:
                payload["implementation_retest"] = qualified.metadata
                write_identical_or_new(directory / "authority.json", canonical_bytes(qualified.authority.model_dump(mode="json")))
            if cycle is not None:
                payload["development_cycle"] = cycle.metadata
                write_identical_or_new(directory / "authority.json", canonical_bytes(cycle.authority.model_dump(mode="json")))
            if continuation is not None:
                payload["authorized_continuation"] = continuation.metadata
                write_identical_or_new(directory / "authority.json", canonical_bytes(continuation.authority.model_dump(mode="json")))
            # Retain the complete exact request before publishing its claim.
            write_identical_or_new(directory / "request.json", canonical_bytes(request.model_dump(mode="json")))
            write_identical_or_new(directory / "execution.json", canonical_bytes(dict(execution_record)))
            write_identical_or_new(path, canonical_bytes(payload))
        write_identical_or_new(directory / "request.json", canonical_bytes(request.model_dump(mode="json")))
        write_identical_or_new(directory / "execution.json", canonical_bytes(dict(execution_record)))
        if qualified is not None:
            write_identical_or_new(directory / "authority.json", canonical_bytes(qualified.authority.model_dump(mode="json")))
        if cycle is not None:
            write_identical_or_new(directory / "authority.json", canonical_bytes(cycle.authority.model_dump(mode="json")))
        if continuation is not None:
            write_identical_or_new(directory / "authority.json", canonical_bytes(continuation.authority.model_dump(mode="json")))
    return GuideCorrectionClaim(path, payload)


def finish_correction_bootstrap(
    directory: Path, *, frozen: dict[str, Any], source_manifest: bytes,
    snapshot_name: str, snapshot_bytes: bytes, ledger_run_present: bool,
    ledger_operation_present: bool,
) -> None:
    """Complete only expected initial files while the child stage lock is held.

    This initializes the ordinary run manifest, not a copied parent runtime. Once
    execution has evidence, missing runtime state cannot be reconstructed as zero.
    """
    from pipeline.research.archive_read_context import require_live_archive_access

    require_live_archive_access()
    directory = Path(directory)
    verify_correction_output_paths(directory)
    if Path(snapshot_name).name != snapshot_name or snapshot_name not in {"capture-input.json", "source_snapshots.json"}:
        raise CorrectionContractProblem("correction_bootstrap_snapshot_invalid")
    if not isinstance(frozen.get("guide_correction_lineage"), dict):
        raise CorrectionContractProblem("correction_bootstrap_lineage_missing")
    from hashlib import sha256

    core = {"source_manifest.json": source_manifest, f"inputs/{snapshot_name}": snapshot_bytes}
    expected: dict[str, Any] = {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen),
        "artifacts": {name: sha256(data).hexdigest() for name, data in core.items()}}
    manifest_path = directory / "run-manifest.json"
    runtime_path = directory / "runtime-state.json"
    if not runtime_path.is_file() and (ledger_run_present or ledger_operation_present):
        raise CorrectionContractProblem("correction_runtime_missing_after_execution")
    if manifest_path.exists():
        existing = json.loads(manifest_path.read_bytes())
        if (existing.get("schema_version") != expected["schema_version"]
                or existing.get("frozen") != frozen or existing.get("frozen_digest") != expected["frozen_digest"]
                or any(existing.get("artifacts", {}).get(name) != value for name, value in expected["artifacts"].items())):
            raise CorrectionContractProblem("correction_bootstrap_manifest_changed")
        if not runtime_path.is_file() and set(existing["artifacts"]) != set(core):
            raise CorrectionContractProblem("correction_runtime_missing_after_execution")
    else:
        allowed = {*core, "run-manifest.json"}
        for path in directory.rglob("*") if directory.exists() else ():
            if not path.is_file() or path.is_relative_to(directory / "stage-ownership"):
                continue
            if path.relative_to(directory).as_posix() not in allowed:
                raise CorrectionContractProblem("correction_bootstrap_unrecognized_file")
        for name, data in core.items():
            write_identical_or_new(directory / name, data)
        write_identical_or_new(manifest_path, canonical_bytes(expected) + b"\n")
    for name, data in core.items():
        if (directory / name).read_bytes() != data:
            raise CorrectionContractProblem("correction_bootstrap_input_changed")
