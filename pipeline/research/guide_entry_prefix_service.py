"""One approved instance entry-source prefix, resumed in a new logged run.

This is not a generic checkpoint service. The loader authenticates the accepted
prefix; this module binds its one-use request, finite original allocation and
normal downstream execution.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionModel,
    GuideArtifactBinding,
    GuideCorrectionExecution,
    Text,
    verify_artifact_binding,
)
from pipeline.research.guide_owner_inputs import OwnerSourcePrefix
from pipeline.research.runtime import (
    ResearchRuntimeError,
    atomic_json,
    canonical_bytes,
    digest,
    run_lock,
)


class EntryPrefixContinuationRequest(CorrectionModel):
    schema_version: Literal["guide_entry_prefix_request.v1"] = "guide_entry_prefix_request.v1"
    parent_manifest: GuideArtifactBinding
    page_id: Text
    prefix_sha256: SHA256
    owner_approval: GuideArtifactBinding
    independent_review: GuideArtifactBinding
    execution: GuideCorrectionExecution


class EntryPrefixRetryRequest(EntryPrefixContinuationRequest):
    """One reviewed successor to an exact terminal prefix roster failure."""
    schema_version: Literal["guide_entry_prefix_request.v2"] = "guide_entry_prefix_request.v2"
    predecessor_manifest: GuideArtifactBinding
    predecessor_failed_source: OwnerSourcePrefix


class AcceptedEntryPrefixRequest(EntryPrefixContinuationRequest):
    """Explicit accepted-roster boundary; historical roster-retry scopes stay exact."""

    schema_version: Literal["guide_entry_prefix_request.v3"] = "guide_entry_prefix_request.v3"
    next_owner: Literal["cast", "story_followup"]


class InitialStoryEntryPrefixRequest(AcceptedEntryPrefixRequest):
    """Saved sources before the first accepted story partition."""

    schema_version: Literal["guide_entry_prefix_request.v4"] = "guide_entry_prefix_request.v4"  # type: ignore[assignment]
    next_owner: Literal["story_initial", "roster_initial"]  # type: ignore[assignment]
    accepted_source_prefix: OwnerSourcePrefix


def parse_entry_prefix_request(value: dict[str, Any]) -> EntryPrefixContinuationRequest:
    model = {"guide_entry_prefix_request.v1": EntryPrefixContinuationRequest,
        "guide_entry_prefix_request.v2": EntryPrefixRetryRequest,
        "guide_entry_prefix_request.v3": AcceptedEntryPrefixRequest,
        "guide_entry_prefix_request.v4": InitialStoryEntryPrefixRequest}.get(value.get("schema_version"))
    if model is None:
        raise ValueError("Unknown entry prefix request version")
    return model.model_validate(value)


def entry_prefix_request_scope(request: EntryPrefixContinuationRequest | EntryPrefixRetryRequest) -> str:
    return digest(request.model_dump(mode="json", exclude={"independent_review"}))


class EntryPrefixContinuationReview(CorrectionModel):
    schema_version: Literal["guide_entry_prefix_review.v1"] = "guide_entry_prefix_review.v1"
    request_scope_sha256: SHA256
    reviewer_id: Text
    approved: Literal[True]
    publication_approval: Literal[False] = False
    reason: Text


@dataclass(frozen=True)
class EntryPrefixBootstrap:
    page_id: str
    child_run_id: str
    output_path: Path
    configuration_sha256: str
    absolute_deadline_unix: float
    remaining_role_limits: dict[str, int]
    lineage: dict[str, Any]

    def verify(self, directory: Path, run_id: str, configuration: Any) -> None:
        if (directory.resolve() != self.output_path.resolve() or run_id != self.child_run_id
                or digest(dict(configuration)) != self.configuration_sha256):
            raise ValueError("Entry prefix bootstrap identity changed")


def _attempts(root: Path, relative: str) -> int:
    path = root / relative
    return json.loads(path.read_bytes()).get("attempts", 0) if path.is_file() else 0


def record_saved_replan_accounting(campaign_path: Path, *, preflight: dict[str, Any],
        execution: dict[str, Any], independent_review: dict[str, Any], owner_inputs: Any) -> dict[str, Any]:
    """Record one reviewed diagnostic in its existing original spending pool.

    This supplies accounting ancestry only. It grants no source authority,
    correction successor, checkpoint or publication permission.
    """
    from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs

    if not isinstance(owner_inputs, VerifiedGuideOwnerInputs):
        raise ValueError("Saved replan accounting needs its qualified retained owner")
    owner_inputs.validate()
    if (owner_inputs.selection is None or preflight.get("owner_snapshot_sha256") != owner_inputs.snapshot_sha256
            or preflight.get("selection_sha256") != digest(owner_inputs.selection.model_dump(mode="json"))
            or preflight.get("page_id") != owner_inputs.basis.metadata.id):
        raise ValueError("Saved replan accounting changed its retained owner")
    root_paths = {Path(path).resolve() for path in owner_inputs.artifact_roots.values()}
    if any(Path(preflight[name]).resolve() not in root_paths for name in ("parent", "allocation_root")):
        raise ValueError("Saved replan accounting ancestry is outside its qualified roots")
    claim = _saved_replan_claim(preflight, execution, independent_review, campaign_path)
    directory = (campaign_path.parent / "guide-saved-replan-admissions" / claim["allocation_manifest_sha256"]
        / claim["page_id"] / claim["child_run_id"])
    with run_lock(directory / "ownership"):
        for name, value in (("preflight.json", preflight), ("execution.json", execution),
                            ("independent-review.json", independent_review), ("claim.json", claim)):
            path = directory / name
            if path.exists() and path.read_bytes() != canonical_bytes(value) + b"\n":
                raise ValueError("Saved replan accounting claim already changed")
            if not path.exists():
                atomic_json(path, value)
    return claim


def _saved_replan_claim(preflight: dict[str, Any], execution: dict[str, Any],
        independent_review: dict[str, Any], campaign_path: Path) -> dict[str, Any]:
    """Derive the exact known diagnostic record, never arbitrary lineage text."""
    from pipeline.research.runtime import safe_id

    if (preflight.get("schema_version") != "saved_source_replan_preflight.v1"
            or preflight.get("normal_discovery_run") is not False
            or preflight.get("initial_research_rerun") is not False
            or preflight.get("normal_outer_continuation_claimed") is not False
            or preflight.get("publication_approval") is not False
            or preflight.get("retained_basis_entries_selection") is not True
            or independent_review.get("approved") is not True
            or independent_review.get("preflight_sha256") != digest(preflight)
            or execution.get("preflight_sha256") != digest(preflight)
            or execution.get("helper_hashes") != preflight.get("helper_hashes")
            or execution.get("profile", {}).get("code_sha256") != digest(preflight.get("active_code"))
            or Path(preflight["campaign_path"]).resolve() != campaign_path.resolve()):
        raise ValueError("Saved replan accounting lacks its exact reviewed preflight/execution")
    parent_path, ancestor_path = (Path(preflight[name]).resolve() for name in ("parent", "allocation_root"))
    parent_binding = GuideArtifactBinding.model_validate(preflight["parent_manifest"])
    allocation_binding = GuideArtifactBinding.model_validate(preflight["allocation_manifest"])
    roots = {parent_binding.root_id: parent_path, allocation_binding.root_id: ancestor_path}
    parent = verify_artifact_binding(parent_binding, roots).value
    ancestor = verify_artifact_binding(allocation_binding, roots).value
    run_id, page_id = safe_id(preflight["run_id"]), safe_id(preflight["page_id"])
    output = Path(preflight["output"]).resolve()
    deadline = execution.get("absolute_deadline_unix")
    configuration = preflight["configuration"]
    if (output.name != run_id or any(output.is_relative_to(path) or path.is_relative_to(output)
            for path in (parent_path, ancestor_path))
            or type(deadline) not in {int, float} or deadline <= 0
            or configuration.get("publication_format") != "guide-v2"
            or configuration.get("compare_direct") is not False
            or configuration.get("author_variant") not in {"combined", "separate"}
            or parent["frozen"].get("campaign_id") != ancestor["frozen"].get("campaign_id")):
        raise ValueError("Saved replan accounting changed its output, route or lifetime")
    return {"schema_version": "saved_source_replan_accounting_claim.v1",
        "campaign_path": str(campaign_path.resolve()), "campaign_id": ancestor["frozen"]["campaign_id"],
        "allocation_manifest_sha256": allocation_binding.raw_sha256,
        "allocation_root_run_id": ancestor["frozen"]["run_id"],
        "parent_run_id": parent["frozen"]["run_id"], "parent_manifest_sha256": parent_binding.raw_sha256,
        "page_id": page_id, "child_run_id": run_id, "output_path": str(output),
        "owner_snapshot_sha256": preflight["owner_snapshot_sha256"],
        "preflight_sha256": digest(preflight), "execution_sha256": digest(execution),
        "independent_review_sha256": digest(independent_review), "absolute_deadline_unix": deadline}


def entry_prefix_allocation(prefix: Any, campaign_path: Path, *, child_run_id: str) -> dict[str, Any]:
    """Count the original TWO-page pool and all real linked descendants once."""
    from pipeline.research.codex_runtime import CodexCampaignLedger

    parent = json.loads((prefix.parent_root / "run-manifest.json").read_bytes())
    config = parent["frozen"]["configuration"]
    campaign = json.loads(campaign_path.read_bytes())
    root_hash = prefix.parent_manifest.raw_sha256
    if (campaign.get("schema_version") != "codex_subscription_ledger.v1"
            or campaign.get("campaign_id") != prefix.campaign_id
            or parent["frozen"].get("campaign_id") != prefix.campaign_id
            or prefix.parent_run_id not in campaign["runs"]
            or (campaign["runs"][prefix.parent_run_id]["max_calls"], campaign["runs"][prefix.parent_run_id]["max_tokens"])
                != (config["codex_run_max_calls"], config["codex_run_max_tokens"])):
        raise ValueError("Entry prefix allocation does not belong to its original campaign/run")
    roots = {prefix.parent_run_id: prefix.parent_root}
    # Existing correction claims provide exact output paths; do not guess that
    # a caller placed descendants beside the ordinary parent directory.
    claims = campaign_path.parent / "guide-correction-admissions"
    correction_claims = []
    for path in claims.rglob("claim.json") if claims.is_dir() else ():
        claim = json.loads(path.read_bytes())
        correction_claims.append(claim)
        binding = claim.get("binding", {})
        if (claim.get("schema_version") == "guide_correction_claim.v1"
                and binding.get("root_manifest_raw_sha256") == root_hash
                and binding.get("campaign_path") == str(campaign_path.resolve())):
            run_id, output = binding["child_run_id"], Path(binding["output_path"]).resolve()
            if output.name != run_id:
                raise ValueError("Linked correction output identity changed")
            if run_id in campaign["runs"]:
                manifest = json.loads((output / "run-manifest.json").read_bytes())
                lineage = manifest.get("frozen", {}).get("guide_correction_lineage", {})
                if (lineage.get("root_manifest_raw_sha256") != root_hash
                        or lineage.get("request_sha256") != binding["request_sha256"]
                        or lineage.get("claim_sha256") != digest(claim)):
                    raise ValueError("Linked correction allocation proof changed")
                roots[run_id] = output
    # The opted-in ledger retains known membership. Prefix siblings are not
    # inferred from filenames: their original claim records carry exact paths.
    prefix_claims = campaign_path.parent / "guide-entry-prefix-admissions" / root_hash
    retry_predecessors = {}
    for path in prefix_claims.rglob("claim.json") if prefix_claims.is_dir() else ():
        claim = json.loads(path.read_bytes())
        if claim.get("parent_manifest_sha256") != root_hash:
            raise ValueError("Prefix allocation claim belongs to another parent")
        run_id, output = claim["child_run_id"], Path(claim["output_path"]).resolve()
        version = claim.get("schema_version")
        if version not in {"guide_entry_prefix_claim.v1", "guide_entry_prefix_claim.v2", "guide_entry_prefix_claim.v3", "guide_entry_prefix_claim.v4"} or output.name != run_id:
            raise ValueError("Linked prefix output identity changed")
        if run_id in campaign["runs"]:
            manifest = json.loads((output / "run-manifest.json").read_bytes())
            lineage = manifest.get("frozen", {}).get("guide_entry_prefix_lineage", {})
            if (manifest.get("frozen", {}).get("run_id") != run_id
                    or lineage.get("parent_manifest_raw_sha256") != root_hash
                    or lineage.get("request_sha256") != claim["request_sha256"]
                    or lineage.get("claim_sha256") != digest(claim)):
                raise ValueError("Linked prefix allocation proof changed")
            if version == "guide_entry_prefix_claim.v4" and (
                    lineage.get("schema_version") != "guide_entry_prefix_lineage.v4"
                    or lineage.get("next_owner") not in {"story_initial", "roster_initial"}
                    or claim.get("next_owner") != lineage.get("next_owner")
                    or claim.get("accepted_source_prefix") != lineage.get("accepted_source_prefix")):
                raise ValueError("Linked initial-story continuation boundary changed")
            if version == "guide_entry_prefix_claim.v3" and (
                    lineage.get("schema_version") != "guide_entry_prefix_lineage.v3"
                    or lineage.get("next_owner") not in {"cast", "story_followup"}
                    or claim.get("next_owner") != lineage.get("next_owner")):
                raise ValueError("Linked accepted-prefix allocation changed its next owner")
            if version == "guide_entry_prefix_claim.v2":
                predecessor = GuideArtifactBinding.model_validate(claim["predecessor_manifest"])
                failed = OwnerSourcePrefix.model_validate(claim["predecessor_failed_source"])
                prior_output = Path(claim["predecessor_path"]).resolve()
                prior = json.loads((prior_output / "run-manifest.json").read_bytes())
                prior_claim = json.loads((prior_output / "entry-prefix/claim.json").read_bytes())
                prior_lineage = prior.get("frozen", {}).get("guide_entry_prefix_lineage", {})
                retry_predecessors[run_id] = prior.get("frozen", {}).get("run_id")
                admitted = prefix_claims / claim["page_id"]
                if prior_claim.get("schema_version") == "guide_entry_prefix_claim.v2":
                    admitted = admitted / "retries" / prior_claim["predecessor_manifest"]["raw_sha256"]
                admitted = admitted / "claim.json"
                if (lineage.get("schema_version") != "guide_entry_prefix_lineage.v2"
                        or lineage.get("predecessor_manifest") != claim["predecessor_manifest"]
                        or lineage.get("predecessor_failed_source") != claim["predecessor_failed_source"]
                        or sha256((prior_output / "run-manifest.json").read_bytes()).hexdigest() != predecessor.raw_sha256
                        or prior_lineage.get("schema_version") not in {"guide_entry_prefix_lineage.v1", "guide_entry_prefix_lineage.v2"}
                        or prior_lineage.get("parent_manifest_raw_sha256") != root_hash
                        or prior_lineage.get("claim_sha256") != digest(prior_claim)
                        or json.loads(admitted.read_bytes()) != prior_claim
                        or prior_claim.get("output_path") != str(prior_output)
                        or prior_claim.get("child_run_id") != prior.get("frozen", {}).get("run_id")
                        or sha256((prior_output / failed.artifact.path).read_bytes()).hexdigest() != failed.artifact.raw_sha256
                        or lineage.get("absolute_deadline_unix") != prior_lineage.get("absolute_deadline_unix")
                        or claim.get("absolute_deadline_unix") != prior_lineage.get("absolute_deadline_unix")
                        or path != prefix_claims / claim["page_id"] / "retries" / predecessor.raw_sha256 / "claim.json"):
                    raise ValueError("Linked prefix retry predecessor proof changed")
        if run_id in roots and roots[run_id].resolve() != output:
            raise ValueError("Linked prefix allocation has conflicting output roots")
        roots[run_id] = output
    for run_id in retry_predecessors:
        seen = set()
        current = run_id
        while current in retry_predecessors:
            if current in seen:
                raise ValueError("Linked prefix retry ancestry is cyclic")
            seen.add(current)
            current = retry_predecessors[current]
        if current not in roots:
            raise ValueError("Linked prefix retry predecessor lacks its allocation root")
    # Accepted full-entry continuations share this same original allocation;
    # they are neither fabricated corrections nor entry-source prefixes.
    selection_claims = campaign_path.parent / "guide-selection-resume-admissions" / root_hash
    public_revisions = []
    for path in selection_claims.rglob("claim.json") if selection_claims.is_dir() else ():
        claim = json.loads(path.read_bytes())
        run_id, output = claim["child_run_id"], Path(claim["output_path"]).resolve()
        if claim.get("schema_version") in {"guide_selection_resume_claim.v5", "guide_selection_resume_claim.v6"}:
            if (claim.get("allocation_manifest_sha256") != root_hash
                    or claim.get("allocation_root_run_id") != prefix.parent_run_id or output.name != run_id
                    or claim.get("next_owner") != "public_selection" or claim.get("semantic_revision_pairs") != 1
                    or (claim["schema_version"].endswith(".v6") and claim.get("final_revision_amendment") is not True)):
                raise ValueError("Linked public revision changed its original allocation")
            public_revisions.append(claim)
            continue
        if (claim.get("schema_version") not in {"guide_selection_resume_claim.v1", "guide_selection_resume_claim.v2", "guide_selection_resume_claim.v3", "guide_selection_resume_claim.v4"}
                or claim.get("parent_manifest_sha256") != root_hash
                or output.name != run_id):
            raise ValueError("Linked selection continuation claim changed")
        if run_id in campaign["runs"]:
            manifest = json.loads((output / "run-manifest.json").read_bytes())
            lineage = manifest.get("frozen", {}).get("guide_selection_resume_lineage", {})
            if (manifest.get("frozen", {}).get("run_id") != run_id
                    or lineage.get("parent_manifest_raw_sha256") != root_hash
                    or lineage.get("request_sha256") != claim["request_sha256"]
                    or lineage.get("claim_sha256") != digest(claim)):
                raise ValueError("Linked selection continuation allocation proof changed")
            if claim.get("schema_version") in {"guide_selection_resume_claim.v2", "guide_selection_resume_claim.v3", "guide_selection_resume_claim.v4"}:
                version = claim["schema_version"].rsplit(".", 1)[1]
                fields = ["next_owner", "accepted_selection", "failed_public_selection"]
                if version in {"v3", "v4"}:
                    fields += ["accepted_entries", "coverage_keys"]
                if version == "v4":
                    fields += ["accepted_selection_proposal", "story_requiredness_keys", "question_relevance_keys"]
                if (lineage.get("schema_version") != "guide_selection_resume_lineage." + version
                        or claim.get("next_owner") != ("source_reconciliation" if version == "v4" else "source_coverage" if version == "v3" else "public_selection")
                        or any(lineage.get(name) != claim.get(name) for name in fields)):
                    raise ValueError("Linked public-selection continuation boundary changed")
        if run_id in roots and roots[run_id] != output:
            raise ValueError("Linked allocation has conflicting output roots")
        roots[run_id] = output
    revision_slots = set()
    for claim in sorted(public_revisions, key=lambda row: row["schema_version"]):
        version = claim["schema_version"].rsplit(".", 1)[1]
        slot = ("final" if version == "v6" else claim.get("parent_manifest_sha256"), claim.get("page_id"))
        if slot in revision_slots:
            raise ValueError("Linked public revision repeats an already claimed semantic pair")
        revision_slots.add(slot)
        parent_id, run_id = claim["parent_run_id"], claim["child_run_id"]
        if parent_id not in roots:
            raise ValueError("Linked public revision lacks its admitted predecessor")
        parent_path = roots[parent_id]
        parent_raw = (parent_path / "run-manifest.json").read_bytes()
        parent_manifest = json.loads(parent_raw)
        prior_lineage = parent_manifest.get("frozen", {}).get("guide_selection_resume_lineage")
        allowed = {
                    "guide_selection_resume_lineage.v1", "guide_selection_resume_lineage.v2",
                    "guide_selection_resume_lineage.v3", "guide_selection_resume_lineage.v4"}
        if version == "v6":
            allowed.add("guide_selection_resume_lineage.v5")
        if (sha256(parent_raw).hexdigest() != claim.get("parent_manifest_sha256")
                or (prior_lineage is not None and prior_lineage.get("schema_version") not in allowed)):
            raise ValueError("Linked public revision changed or renewed its predecessor")
        prior_deadline = json.loads((parent_path / "runtime-state.json").read_bytes())["deadline"]
        if claim.get("absolute_deadline_unix") != prior_deadline:
            raise ValueError("Linked public revision renewed its original deadline")
        output = Path(claim["output_path"]).resolve()
        if run_id in campaign["runs"]:
            manifest = json.loads((output / "run-manifest.json").read_bytes())
            lineage = manifest.get("frozen", {}).get("guide_selection_resume_lineage", {})
            request = json.loads((output / "selection-resume/request.json").read_bytes())
            fields = ("next_owner", "accepted_selection", "prior_public_proposal", "prior_public_assessment",
                "allocation_manifest", "semantic_revision_pairs", *(("final_revision_amendment",) if version == "v6" else ()))
            if (manifest.get("frozen", {}).get("run_id") != run_id
                    or lineage.get("schema_version") != "guide_selection_resume_lineage." + version
                    or request.get("schema_version") != "guide_selection_resume_request." + version
                    or digest(request) != claim.get("request_sha256")
                    or lineage.get("request_sha256") != claim.get("request_sha256")
                    or lineage.get("claim_sha256") != digest(claim)
                    or lineage.get("parent_run_id") != parent_id
                    or lineage.get("parent_manifest_raw_sha256") != claim["parent_manifest_sha256"]
                    or request["parent_manifest"]["raw_sha256"] != claim["parent_manifest_sha256"]
                    or request["allocation_manifest"]["raw_sha256"] != root_hash
                    or lineage.get("allocation_manifest_sha256") != root_hash
                    or lineage.get("allocation_root_run_id") != prefix.parent_run_id
                    or any(lineage.get(name) != claim.get(name) or request.get(name) != claim.get(name) for name in fields)):
                raise ValueError("Linked public revision changed its exact family ancestry or review scope")
        if run_id in roots and roots[run_id] != output:
            raise ValueError("Linked public revision has conflicting output roots")
        roots[run_id] = output
    # Corrections can themselves be rooted in a qualified selection child.
    # Traverse only the concrete retained claim paths and their exact manifests;
    # ledger membership or an arbitrary lineage string is not source proof.
    changed = True
    while changed:
        changed = False
        for claim in correction_claims:
            binding = claim.get("binding", {})
            run_id, parent_id, root_id = (binding.get(name) for name in ("child_run_id", "parent_run_id", "root_run_id"))
            if run_id in roots or parent_id not in roots or root_id not in roots or run_id not in campaign["runs"]:
                continue
            if (claim.get("schema_version") != "guide_correction_claim.v1"
                    or binding.get("campaign_path") != str(campaign_path.resolve())
                    or sha256((roots[parent_id] / "run-manifest.json").read_bytes()).hexdigest() != binding.get("parent_manifest_raw_sha256")
                    or sha256((roots[root_id] / "run-manifest.json").read_bytes()).hexdigest() != binding.get("root_manifest_raw_sha256")):
                raise ValueError("Descendant correction allocation ancestry changed")
            output = Path(binding["output_path"]).resolve()
            manifest = json.loads((output / "run-manifest.json").read_bytes())
            lineage = manifest.get("frozen", {}).get("guide_correction_lineage", {})
            if (output.name != run_id or manifest.get("frozen", {}).get("run_id") != run_id
                    or any(lineage.get(name) != binding.get(name) for name in (
                        "root_run_id", "root_manifest_raw_sha256", "parent_run_id", "parent_manifest_raw_sha256", "request_sha256"))
                    or lineage.get("claim_sha256") != digest(claim)):
                raise ValueError("Descendant correction allocation proof changed")
            roots[run_id] = output
            changed = True
    # These diagnostic children are deliberately not source/correction owners.
    # Their exact reviewed accounting claim nevertheless retains their charges
    # when a later sibling computes this same original pair's remainder.
    saved_claims = campaign_path.parent / "guide-saved-replan-admissions" / root_hash
    for path in saved_claims.rglob("claim.json") if saved_claims.is_dir() else ():
        directory = path.parent
        claim = json.loads(path.read_bytes())
        preflight, execution, review = (json.loads((directory / name).read_bytes())
            for name in ("preflight.json", "execution.json", "independent-review.json"))
        expected = _saved_replan_claim(preflight, execution, review, campaign_path)
        run_id, output = claim["child_run_id"], Path(claim["output_path"]).resolve()
        parent_id = claim["parent_run_id"]
        if (claim != expected or claim["allocation_manifest_sha256"] != root_hash
                or claim["allocation_root_run_id"] != prefix.parent_run_id
                or Path(preflight["allocation_root"]).resolve() != prefix.parent_root.resolve()
                or parent_id not in roots or roots[parent_id].resolve() != Path(preflight["parent"]).resolve()
                or sha256((roots[parent_id] / "run-manifest.json").read_bytes()).hexdigest()
                    != claim["parent_manifest_sha256"]):
            raise ValueError("Saved replan accounting ancestry changed")
        if run_id in campaign["runs"]:
            manifest = json.loads((output / "run-manifest.json").read_bytes())
            lineage = manifest.get("frozen", {}).get("guide_correction_lineage", {})
            required = {"schema_version": "saved_source_replan_lineage.v1", "page_id": claim["page_id"],
                "parent_run_id": parent_id, "parent_manifest_raw_sha256": claim["parent_manifest_sha256"],
                "allocation_root_run_id": prefix.parent_run_id, "allocation_root_manifest_raw_sha256": root_hash,
                "preflight_sha256": claim["preflight_sha256"], "execution_sha256": claim["execution_sha256"],
                "accounting_claim_sha256": digest(claim), "owner_snapshot_sha256": claim["owner_snapshot_sha256"],
                "absolute_deadline_unix": claim["absolute_deadline_unix"]}
            if (lineage != required or manifest["frozen"].get("run_id") != run_id
                    or manifest["frozen"].get("configuration") != preflight["configuration"]
                    or manifest["frozen"].get("code") != preflight["active_code"]):
                raise ValueError("Saved replan accounting execution proof changed")
            for name, value in (("saved-replan-protocol.json", preflight), ("saved-replan-execution.json", execution),
                                ("saved-replan-independent-preflight.json", review)):
                raw = (output / name).read_bytes()
                if (manifest.get("artifacts", {}).get(name) != sha256(raw).hexdigest()
                        or json.loads(raw) != value):
                    raise ValueError("Saved replan accounting lost its manifested preparation")
        if run_id in roots and roots[run_id].resolve() != output:
            raise ValueError("Saved replan accounting has conflicting output roots")
        roots[run_id] = output
    # Finish receivers are accounting descendants, never new source owners.
    # A bound retirement witness preserves the interrupted runtime unchanged
    # while allowing its already-paid usage to remain in this same pool.
    retired_finish_parents: set[str] = set()
    finish_claims = campaign_path.parent / "guide-interrupted-finish-admissions" / root_hash
    if finish_claims.is_dir():
        from pipeline.research.guide_interrupted_finish import verify_finish_accounting_claim

        for path in finish_claims.glob("*/claim.json"):
            run_id, output, retired = verify_finish_accounting_claim(path.parent, campaign_path=campaign_path,
                allocation_root_run_id=prefix.parent_run_id, allocation_manifest_sha256=root_hash,
                authenticated_roots=roots, campaign=campaign)
            if run_id in roots and roots[run_id].resolve() != output:
                raise ValueError("Finish accounting has conflicting output roots")
            roots[run_id] = output
            if retired is not None:
                retired_finish_parents.add(retired)
    group = campaign.get("shared_allocations", {}).get(root_hash)
    if group is not None and set(group["members"]) - roots.keys() - {child_run_id}:
        raise ValueError("Shared allocation contains an unbound linked run")
    roles = {role: limit for role, limit in json.loads((prefix.parent_root / "runtime-state.json").read_bytes())["limits"].items()
             if role.startswith(prefix.page_id + "-")}
    used_calls = used_tokens = used_actions = used_attempts = 0
    for run_id, root in roots.items():
        if run_id == child_run_id:
            continue  # Exact recovery retains its initial allocation, not a fresh remainder.
        if run_id not in campaign["runs"]:
            if any(op.get("run") == run_id for op in campaign["operations"].values()):
                raise ValueError("Linked operations have no run allocation")
            continue
        runtime = json.loads((root / "runtime-state.json").read_bytes())
        if runtime.get("state") not in {"complete", "incomplete", "preview_ready", "superseded"} and run_id not in retired_finish_parents:
            raise ValueError("A linked allocation run is still active")
        calls, tokens = CodexCampaignLedger._totals(campaign, run_id)
        used_calls += calls
        used_tokens += tokens
        used_actions += _attempts(root, "sources/action-state.json")
        used_attempts += max(_attempts(root, "sources/http-budget/state.json"), _attempts(root, "sources/acquisitions/state.json"))
        for role in roles:
            roles[role] -= runtime.get("counters", {}).get(role, 0)
    remaining = {"codex_run_max_calls": config["codex_run_max_calls"] - used_calls,
        "codex_run_max_tokens": config["codex_run_max_tokens"] - used_tokens,
        "source_max_actions": config["source_max_actions"] - used_actions,
        "source_max_attempts": config["source_max_attempts"] - used_attempts}
    if any(value < 0 for value in (*remaining.values(), *roles.values())):
        raise ValueError("Original linked allocation is already exceeded")
    return {"ancestor_run_id": prefix.parent_run_id, "parent_manifest_sha256": root_hash,
        "original_max_calls": config["codex_run_max_calls"], "original_max_tokens": config["codex_run_max_tokens"],
        "linked_roots": {run: str(path) for run, path in sorted(roots.items()) if run != child_run_id},
        "used_calls": used_calls, "used_tokens": used_tokens, "used_source_actions": used_actions,
        "used_source_attempts": used_attempts, "remaining": remaining, "remaining_role_limits": roles}


def _validate_request(request: EntryPrefixContinuationRequest | EntryPrefixRetryRequest, prefix: Any, roots: dict[str, Path],
                      campaign_path: Path, *, now: float) -> dict[str, Any]:
    from pipeline.research.stage import ResearchConfiguration

    prefix.validate()
    if isinstance(request, EntryPrefixRetryRequest):
        if (request.predecessor_manifest != prefix.retry_predecessor_manifest
                or request.predecessor_failed_source != prefix.retry_failed_source_prefix
                or request.execution.absolute_deadline_unix != prefix.retry_deadline):
            raise ValueError("Entry prefix retry differs from its terminal predecessor or original deadline")
        verify_artifact_binding(request.predecessor_manifest, roots)
        verify_artifact_binding(request.predecessor_failed_source.artifact, roots)
        admitted = (campaign_path.parent / "guide-entry-prefix-admissions" / prefix.parent_manifest.raw_sha256
            / prefix.page_id)
        if prefix.retry_claim["schema_version"] == "guide_entry_prefix_claim.v2":
            admitted = admitted / "retries" / prefix.retry_claim["predecessor_manifest"]["raw_sha256"]
        admitted = admitted / "claim.json"
        if not admitted.is_file() or json.loads(admitted.read_bytes()) != prefix.retry_claim:
            raise ValueError("Entry prefix retry predecessor lacks its original admission claim")
        campaign = json.loads(campaign_path.read_bytes())
        predecessor_run = prefix.retry_claim["child_run_id"]
        if campaign.get("runs", {}).get(predecessor_run, {}).get("status") != "incomplete":
            raise ValueError("Entry prefix retry predecessor is not a closed failed ledger run")
    elif prefix.retry_predecessor_manifest is not None:
        raise ValueError("A terminal predecessor requires an explicit v2 retry request")
    parent_manifest = verify_artifact_binding(request.parent_manifest, roots).value
    if (request.parent_manifest != prefix.parent_manifest or request.page_id != prefix.page_id
            or request.prefix_sha256 != prefix.snapshot_sha256):
        raise ValueError("Entry prefix request differs from its requalified source prefix")
    for binding in (request.owner_approval, request.independent_review):
        if binding.root_id != "authorization":
            raise ValueError("Prefix approval/review must be explicit authorization artifacts")
    approval = verify_artifact_binding(request.owner_approval, roots).value
    if isinstance(request, InitialStoryEntryPrefixRequest) and request.accepted_source_prefix != prefix.accepted_source_prefix:
        raise ValueError("Accepted-source continuation changed its exact source producer")
    if isinstance(request, AcceptedEntryPrefixRequest):
        if (prefix.next_owner != request.next_owner or not isinstance(approval, dict)
                or approval.get("authorized_plan") != "docs/guide-quality-implementation-plan.md"
                or not isinstance(approval.get("owner_instruction"), str) or not approval["owner_instruction"].strip()
                or approval.get("publication_approval") is not False
                or approval.get("next_owner") != request.next_owner
                or approval.get("scope") != "verified accepted entry checkpoint; unfinished owner and full downstream checks; original shared accounting retained"):
            raise ValueError("Approved guide-quality plan does not authorize this accepted entry boundary")
    elif (not isinstance(approval, dict) or approval.get("answer") != "Approve and implement (Recommended)"
            or approval.get("publication_approval") is not False
            or approval.get("scope") != "verified completed research through entry-sources; fresh roster; full downstream checks; original shared accounting retained"):
        raise ValueError("Entry prefix owner approval does not authorize this boundary")
    review = EntryPrefixContinuationReview.model_validate_json(canonical_bytes(
        verify_artifact_binding(request.independent_review, roots).value))
    if review.request_scope_sha256 != entry_prefix_request_scope(request):
        raise ValueError("Entry prefix independent review belongs to another request")
    config = ResearchConfiguration.from_record(request.execution.configuration)
    parent_config = ResearchConfiguration.from_record(parent_manifest["frozen"]["configuration"])
    gazetteer = getattr(config, "aag_gazetteer_selection", None)
    if gazetteer != getattr(parent_config, "aag_gazetteer_selection", None):
        raise ValueError("Entry prefix continuation must retain the original Gazetteer selection")
    if gazetteer is not None and str(campaign_path.resolve()) != parent_manifest["frozen"]["aag_gazetteer_ledger"]:
        raise ValueError("Entry prefix continuation requires the same Gazetteer campaign file")
    if (config.publication_format != "guide-v2" or config.compare_direct
            or config.author_variant not in {"combined", "separate"}
            or config.author_variant != parent_config.author_variant):
        raise ValueError("Entry prefix continuation requires its original normal complete guide route")
    if any(getattr(config, key) != getattr(parent_config, key) for key in (
            "acquisition_mode", "live_sources", "coordinate_provider")):
        raise ValueError("Entry prefix continuation cannot change its original source permissions")
    campaign = json.loads(campaign_path.read_bytes())
    execution = request.execution
    if (prefix.campaign_id != execution.campaign_id
            or (campaign["campaign_id"], campaign["max_calls"], campaign["max_tokens"])
            != (execution.campaign_id, execution.campaign_max_calls, execution.campaign_max_tokens)):
        raise ValueError("Entry prefix campaign limits changed")
    if (campaign.get("blocked") or any(row["status"] == "active" for key, row in campaign["runs"].items()
            if key != execution.child_run_id)
            or any(op["status"] in {"dispatched", "outcome_unknown"} for op in campaign["operations"].values())):
        raise ResearchRuntimeError("Entry prefix admission requires a serial, settled campaign")
    if not 0 < execution.absolute_deadline_unix - now <= config.deadline_seconds:
        raise ValueError("Entry prefix continuation needs one finite new deadline")
    output = Path(execution.output_path).resolve()
    if output.name != execution.child_run_id or any(output.is_relative_to(path.resolve()) or path.resolve().is_relative_to(output)
            for path in roots.values()):
        raise ValueError("Entry prefix output overlaps retained inputs or authority")
    allocation = entry_prefix_allocation(prefix, campaign_path, child_run_id=execution.child_run_id)
    if any(request.execution.configuration[name] > limit for name, limit in allocation["remaining"].items()):
        raise ValueError("Entry prefix configuration replenishes the original allocation")
    return allocation


def _downstream(run: Any, prefix: Any) -> dict[str, Any]:
    from pydantic import TypeAdapter

    from pipeline.research.guide_authoring_artifacts import record_stage_failure
    from pipeline.research.guide_entries import (
        character_metadata_proofs,
        research_guide_entries,
        resolve_child_metadata,
        selection_phase,
    )
    from pipeline.research.guide_owner_inputs import (
        persist_current_owner_inputs,
        verified_current_owner_inputs,
    )
    from pipeline.research.guide_workflow import (
        authoring_basis_with_entry_dispositions,
        compose_guide,
    )

    basis, page = prefix.basis, prefix.page_id
    report = {"schema_version": "guide_preview_report.v3", "route": "research-guide-preview",
        "operation": "guide_generation", "catalog_state": "not_assembled",
        "run_id": run.run_id, "complete": False, "human_approval": False, "pages": {},
        "frozen_digest": run.manifest["frozen_digest"], "backend": "codex_subscription"}
    row: dict[str, Any] = {}
    run.entry_prefix = prefix
    try:
        run.guide_output_stage = prefix.next_owner
        prepared_aag = None
        if run.manifest["frozen"].get("aag_gazetteer_selection") is not None:
            from pipeline.aag.gazetteer_guide import check_children, import_component

            prepared_aag = import_component(run, prefix)
        children = list(prefix.child_guides)
        maps = None
        if basis.metadata.kind == "zone":
            from pipeline.research.guide_maps import MapCatalog

            map_root = Path(__file__).resolve().parents[1] / "data/maps"
            maps = MapCatalog.load(map_root / "catalog-12.1.5.70961.json", map_root / "UiMap-12.1.5.70961.csv")
        entries = research_guide_entries(run, basis, depiction_key=prefix.depiction_key,
            representation_refs=prefix.representation_refs, retained_prefix=prefix, child_guides=children, map_catalog=maps)
        child_types = resolve_child_metadata(children, entries=entries, library=run.library)
        children, entries = list(child_types.child_guides), child_types.entries
        run.save(f"editorial/{page}/guide-entries.json", TypeAdapter(type(entries)).dump_python(entries, mode="json"))
        run.save(f"editorial/{page}/guide-child-metadata.json", {"child_guides": [asdict(child) for child in children],
            "evidence_ids": sorted(child_types.evidence_ids), "gaps": child_types.gaps})
        if prepared_aag is not None:
            check_children(run, page, children)
        owned = verified_current_owner_inputs(run, basis, entries)
        persist_current_owner_inputs(run, owned, depiction_key=prefix.depiction_key)
        selected = selection_phase(run, basis, entries, child_guides=children, owner_inputs=owned)
        run.save(f"editorial/{page}/guide-selection.json", selected.selection.model_dump(mode="json"))
        persist_current_owner_inputs(run, selected.owner_inputs, depiction_key=prefix.depiction_key)
        authoring = authoring_basis_with_entry_dispositions(basis, selected.proposal.questions,
            library=run.library, offered_evidence_ids=set(selected.owner_inputs.authorized_original_ids),
            entries=entries, selection=selected.selection)
        extras = {"candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
            "selection_proposal": selected.proposal.model_dump(mode="json"), "child_type_evidence_ids": sorted(child_types.evidence_ids),
            "independent_cast": entries.cast.model_dump(mode="json") if entries.cast else None,
            "story_decisions": entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None,
            "qualified_story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
            "map_resolutions": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()}}
        row = compose_guide(run, authoring, selected.selection, depiction_key=prefix.depiction_key,
            offered_evidence_ids=set(selected.offered_evidence_ids), extra_packet=extras, cast=entries.cast,
            character_metadata=character_metadata_proofs(selected.selection, entries), owner_inputs=selected.owner_inputs,
            **({"prepared_aag": prepared_aag} if prepared_aag is not None else {}))
    except (ResearchRuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
        row = record_stage_failure(run, page, getattr(run, "guide_output_stage", "guide_generation"), exc, row)
    report["pages"][page] = row
    report.update(status="preview_ready" if row.get("complete") else "incomplete", complete=bool(row.get("complete")),
        source_view_digest=run.library.view_digest)
    atomic_json(run.directory / "guide-report.json", report)
    return report


def execute_entry_prefix_continuation(request_path: Path, parent_root: Path, seed_root: Path, *,
                                      settings: Any, campaign_root: Path,
                                      predecessor_root: Path | None = None) -> Any:
    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_entry_prefix import load_entry_prefix, restore_entry_prefix
    from pipeline.research.results import resolve_research_result
    from pipeline.research.stage import ResearchConfiguration, _prepare

    raw_request = json.loads(Path(request_path).read_bytes())
    request = parse_entry_prefix_request(raw_request)
    retry = isinstance(request, EntryPrefixRetryRequest)
    if retry != (predecessor_root is not None):
        raise ValueError("A v2 entry-prefix retry requires its exact predecessor root")
    execution = request.execution
    directory = Path(execution.output_path).resolve()
    state_path = directory / "runtime-state.json"
    if state_path.exists() and json.loads(state_path.read_bytes())["state"] in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise ResearchRuntimeError("Prefix child is terminal; inspect the saved result")
    prefix = load_entry_prefix(Path(parent_root), request.page_id, seed_root=Path(seed_root),
        predecessor_root=predecessor_root,
        accepted_boundary=request.next_owner if isinstance(request, AcceptedEntryPrefixRequest) else None)
    roots = {request.parent_manifest.root_id: Path(parent_root), "source-seed": Path(seed_root),
             "authorization": Path(request_path).resolve().parent}
    if retry:
        roots[request.predecessor_manifest.root_id] = Path(predecessor_root)
    campaign_path = Path(campaign_root) / (execution.campaign_id + ".json")
    if "aag_gazetteer_selection" in execution.configuration:
        frozen = verify_artifact_binding(request.parent_manifest, roots).value["frozen"]
        campaign_path = Path(campaign_root) / Path(frozen["aag_gazetteer_ledger"]).name
    allocation = _validate_request(request, prefix, roots, campaign_path, now=time.time())
    if not settings.provider_ready:
        raise ResearchRuntimeError("Qualified Codex subscription execution is unavailable")
    ledger = CodexCampaignLedger(campaign_path, execution.campaign_id,
        max_calls=execution.campaign_max_calls, max_tokens=execution.campaign_max_tokens, require_existing=True)
    client = CodexResearchClient(ledger, executable=settings.codex_executable, model=execution.profile.model,
        reasoning_effort=execution.profile.reasoning_effort, timeout_seconds=execution.profile.request_timeout_seconds,
        max_input_tokens=execution.configuration["max_input_tokens"], max_output_tokens=execution.configuration["max_output_tokens"],
        input_counter=CodexTokenEstimate(execution.profile.model))
    if execution_profile(client) != execution.profile:
        raise ValueError("Prefix continuation execution profile changed")
    config = ResearchConfiguration.from_record(execution.configuration)
    claim_dir = campaign_path.parent / "guide-entry-prefix-admissions" / prefix.parent_manifest.raw_sha256 / prefix.page_id
    if retry:
        claim_dir = claim_dir / "retries" / prefix.retry_predecessor_manifest.raw_sha256
    with run_lock(claim_dir / "ownership"):
        allocation = _validate_request(request, prefix, roots, campaign_path, now=time.time())
        claim = {"schema_version": "guide_entry_prefix_claim.v1", "request_sha256": digest(request.model_dump(mode="json")),
            "parent_manifest_sha256": prefix.parent_manifest.raw_sha256, "prefix_sha256": prefix.snapshot_sha256,
            "page_id": prefix.page_id, "child_run_id": execution.child_run_id, "output_path": str(directory),
            "absolute_deadline_unix": execution.absolute_deadline_unix, "allocation": allocation}
        if isinstance(request, AcceptedEntryPrefixRequest):
            claim.update(schema_version="guide_entry_prefix_claim.v4" if isinstance(request, InitialStoryEntryPrefixRequest)
                else "guide_entry_prefix_claim.v3", next_owner=request.next_owner)
        if isinstance(request, InitialStoryEntryPrefixRequest):
            claim["accepted_source_prefix"] = request.accepted_source_prefix.model_dump(mode="json")
        if retry:
            claim.update(schema_version="guide_entry_prefix_claim.v2",
                predecessor_manifest=request.predecessor_manifest.model_dump(mode="json"),
                predecessor_failed_source=request.predecessor_failed_source.model_dump(mode="json"),
                predecessor_path=str(Path(predecessor_root).resolve()))
        claim_path = claim_dir / "claim.json"
        if claim_path.exists():
            prior = json.loads(claim_path.read_bytes())
            if prior != claim:
                raise ValueError("The original entry-prefix transaction is already claimed or changed")
        else:
            atomic_json(claim_path, claim)
        ledger.bind_shared_allocation(prefix.parent_manifest.raw_sha256, ancestor_run_id=prefix.parent_run_id,
            members=[*allocation["linked_roots"], execution.child_run_id], max_calls=allocation["original_max_calls"],
            max_tokens=allocation["original_max_tokens"], active_child_run_id=execution.child_run_id)
        lineage = {"schema_version": "guide_entry_prefix_lineage.v1", "parent_run_id": prefix.parent_run_id,
             "parent_manifest_raw_sha256": prefix.parent_manifest.raw_sha256, "page_id": prefix.page_id,
             "prefix_sha256": prefix.snapshot_sha256, "request_sha256": digest(request.model_dump(mode="json")),
             "claim_sha256": digest(claim), "absolute_deadline_unix": execution.absolute_deadline_unix}
        if isinstance(request, AcceptedEntryPrefixRequest):
            lineage.update(schema_version="guide_entry_prefix_lineage.v4" if isinstance(request, InitialStoryEntryPrefixRequest)
                else "guide_entry_prefix_lineage.v3", next_owner=request.next_owner,
                accepted_predecessors=[reference.model_dump(mode="json") for reference in prefix.native_phases
                    if reference.path in {phase.path for phase in prefix.accepted_predecessor_phases}
                    and reference.root_id == prefix.parent_manifest.root_id])
            if prefix.identity_requalification is not None:
                lineage["identity_requalification"] = {"path": "entry-prefix/inventory-identity-requalification.json",
                    "payload_sha256": digest(prefix.identity_requalification)}
        if isinstance(request, InitialStoryEntryPrefixRequest):
            lineage["accepted_source_prefix"] = request.accepted_source_prefix.model_dump(mode="json")
        if retry:
            lineage.update(schema_version="guide_entry_prefix_lineage.v2",
                predecessor_manifest=request.predecessor_manifest.model_dump(mode="json"),
                predecessor_failed_source=request.predecessor_failed_source.model_dump(mode="json"))
        bootstrap = EntryPrefixBootstrap(prefix.page_id, execution.child_run_id, directory,
            digest(asdict(config)), execution.absolute_deadline_unix, allocation["remaining_role_limits"], lineage)
    with run_lock(directory / "stage-ownership"):
        run = _prepare(prefix.source_seed_path.parent, directory, client, ledger, execution.child_run_id,
            config, resume=(directory / "run-manifest.json").exists(), entry_prefix=bootstrap,
            **({"quality_contract": "guide_quality.v1"} if isinstance(request, AcceptedEntryPrefixRequest) else {}))
        try:
            run.state.transition("researching")
            restore_entry_prefix(run.sources, prefix)
            run.save("entry-prefix/request.json", request.model_dump(mode="json"))
            run.save("entry-prefix/claim.json", claim)
            run.save("entry-prefix/allocation.json", allocation)
            if prefix.identity_requalification is not None:
                run.save("entry-prefix/inventory-identity-requalification.json", prefix.identity_requalification)
            report = _downstream(run, prefix)
            run.state.transition(report["status"])
        finally:
            run.sources.close()
    if not ledger.summary()["blocked"]:
        ledger.close_run(execution.child_run_id, "complete" if report["complete"] else "incomplete")
    return resolve_research_result(directory, report, publication_format="guide-v2")
