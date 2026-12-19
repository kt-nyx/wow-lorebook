"""Explicit boundary between fresh web AAG and the existing guide body.

Nothing in the author task comes from story selection or old descriptive notes.
The wrapper carries a separate proof owner; it never manufactures wiki pointers.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from pipeline.aag.contracts import AagTrialSelection
from pipeline.aag.service import parse_aag_result
from pipeline.research.runtime import digest

WEB_AAG_PIPELINE = "aag_web.v1"
WEB_AAG_COMPONENT: Literal["aag_web_component.v1"] = "aag_web_component.v1"


class AagWebAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["aag_web_assignment.v1"] = "aag_web_assignment.v1"
    page_id: str
    depiction_key: str
    checked_opening: dict[str, Any]
    checked_boundary_sha256: str
    task: dict[str, Any]
    safety_context: dict[str, Any]

    @property
    def source_records(self) -> list[Any]:
        return []

    @property
    def approved_lore_targets(self) -> list[Any]:
        # The author is not supplied a selected glossary or compelled to name it.
        return []


class AagWebPublicCaption(BaseModel):
    """Convenience view for body assembly, not a legacy CaptionResult phase."""
    model_config = ConfigDict(extra="forbid")
    page_id: str
    text: str | None
    lore_links: list[Any] = Field(default_factory=list)
    writer_gaps: list[Any] = Field(default_factory=list)


class AagWebComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["aag_web_component.v1"] = WEB_AAG_COMPONENT
    assignment: AagWebAssignment
    web_result: dict[str, Any]
    result_path: str
    result_raw_sha256: str
    result_base_dir: str
    compatibility: dict[str, Any] | None = None
    component_sha256: str

    @property
    def result(self) -> AagWebPublicCaption:

        result = parse_aag_result(self.web_result)
        return AagWebPublicCaption(page_id=self.assignment.page_id, text=result.text)

    @property
    def page_id(self) -> str:
        return self.assignment.page_id

    @property
    def component_path(self) -> str:
        return f"editorial/{self.page_id}/aag-web-components/{self.component_sha256}.json"

    @property
    def ready(self) -> bool:
        from pipeline.aag.contracts import fact_assessment_type
        from pipeline.aag.review import assessment_passes

        result = parse_aag_result(self.web_result)
        if not result.ready:
            return False
        if self.compatibility is None:
            return True
        assessment = fact_assessment_type(result.task.purpose_policy).model_validate(self.compatibility["assessment"])
        return bool(self.compatibility["ready"]) and assessment_passes(assessment,
            role="checker", candidate_id=result.latest_round.candidate_id)

    @property
    def field_evidence(self) -> list[Any]:
        # Wiki AuthorFieldEvidence requires real original IDs. Web ownership is
        # represented by the separate field binding, never an empty/fake ID row.
        return []

    @property
    def field_sources(self) -> dict[str, list[Any]]:
        return {"/at_a_glance/text": []}

    @property
    def caption(self) -> AagWebComponent:
        return self

    @property
    def brief(self) -> AagWebAssignment:
        return self.assignment

    @property
    def report(self) -> dict[str, Any]:
        return {"schema_version": "aag_web_section_report.v1", "page_id": self.page_id,
            "pipeline": WEB_AAG_PIPELINE,
            "status": "needs_revision" if self.compatibility is not None and not self.ready else self.web_result["state"],
            "complete": self.ready, "whole_guide_approval": False,
            "human_approval": False, "result_path": self.result_path,
            "component_sha256": self.component_sha256}


def web_aag_enabled(run: Any) -> bool:
    return bool(getattr(run, "manifest", {}).get("frozen", {}).get("aag_pipeline") == WEB_AAG_PIPELINE)


def frozen_trial_selection(run: Any) -> AagTrialSelection | None:
    """Read only the explicit frozen selector; a task policy never opts in."""
    value = getattr(run, "manifest", {}).get("frozen", {}).get("aag_trial_selection")
    return AagTrialSelection.model_validate(value) if value is not None else None


def result_trial_selection(result: Any) -> AagTrialSelection | None:
    """Reconstruct a saved trial from its exact execution profile and task."""
    from pipeline.aag.service import trial_selection_for_result

    if result.schema_version == "aag_gazetteer_result.v1":
        return None
    return trial_selection_for_result(result)


def build_aag_task(basis: Any, *, depiction_key: str | None = None,
        purpose_policy: str | None = None) -> tuple[Any, Any]:
    """Construct allowlisted inputs; never restore the old research source seed."""
    from pipeline.aag.contracts import AagSafetyContext, AagTask
    from pipeline.aag.prompts import DEFAULT_PURPOSE_POLICY

    depiction = basis.brief.depiction
    if (not basis.reconciled or depiction.status != "supported" or basis.boundary.disposition != "pass"
            or depiction.local_situation != basis.boundary.entry_situation):
        raise ValueError("Full-guide AAG requires the reconciled checked depiction and local opening")
    depiction_key = depiction_key or basis.inventory.depiction_key
    task = AagTask.model_validate({
        "subject": {"id": basis.metadata.id, "name": basis.metadata.name, "kind": basis.metadata.kind},
        "depiction": {"id": depiction_key,
            "label": f"The currently available persistent Retail version of this {basis.metadata.kind}.",
            "status": "confirmed" if depiction.status == "supported" else "unresolved"},
        "identity_urls": [basis.metadata.wiki_url] if purpose_policy != "aag_gazetteer.v1" and basis.metadata.wiki_url else [],
        "purpose_policy": purpose_policy or DEFAULT_PURPOSE_POLICY,
    })
    constraints = [row.model_dump(mode="json") for row in [*basis.brief.constraints, *basis.boundary.constraints]]
    safety = AagSafetyContext.model_validate({"subject_id": basis.metadata.id,
        "depiction_id": depiction_key, "status": "resolved" if basis.reconciled else "minimal",
        "local_opening": basis.boundary.entry_situation,
        "constraints": [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in constraints],
        "unresolved": list(basis.blockers),
        "origin": {"kind": "checked_guide_basis", "phase_paths": list(basis.phase_paths),
            "checked_depiction": depiction.model_dump(mode="json"),
            "checked_opening_sha256": digest(depiction.model_dump(mode="json")),
            "checked_boundary_sha256": digest(basis.boundary.model_dump(mode="json"))}})
    return task, safety


def web_component_hash(component: AagWebComponent) -> str:
    # Absent optional compatibility remains byte-equivalent in the old semantic
    # hash domain; existing initial components do not acquire a null proof key.
    return digest(component.model_dump(mode="json", exclude={"component_sha256"}, exclude_none=True))


def web_field_binding(component: AagWebComponent) -> dict[str, Any]:
    value = {"schema_version": WEB_AAG_COMPONENT,
        "component_sha256": component.component_sha256,
        "result_sha256": digest(component.web_result),
        "task_sha256": digest(component.assignment.task),
        "safety_context_sha256": digest(component.assignment.safety_context),
        "text_sha256": digest(component.result.text),
        "result_path": component.result_path, "result_raw_sha256": component.result_raw_sha256}
    if component.compatibility is not None:
        value["compatibility_sha256"] = component.compatibility["compatibility_sha256"]
    return value


def web_review_context(component: AagWebComponent) -> dict[str, Any]:

    validate_web_component(component)
    result = parse_aag_result(component.web_result)
    row = next(item for item in result.rounds if item.candidate_id == result.last_verified_candidate_id)
    if row.factual is None or row.checker_operation is None:
        raise ValueError("Fresh AAG whole-guide context requires its completed factual check")
    assessment = component.compatibility["assessment"] if component.compatibility is not None else row.factual.model_dump(mode="json")
    operation = (dict(component.compatibility["operation"]) if component.compatibility is not None
        else row.checker_operation.model_dump(mode="json"))
    operation.pop("source_events", None)
    return {"schema_version": "aag_web_whole_review.v1", "binding": web_field_binding(component),
        "public_text": row.candidate.text,
        "author_reported_support": [item.model_dump(mode="json") for item in row.candidate.source_account],
        "independent_source_assessment": assessment,
        "independent_check_operation": operation,
        "provenance_limit": "Independent source-reading AI judgment; source reports are not captured original pages.",
        "field_path": "/at_a_glance/text"}


def validate_web_component(component: AagWebComponent, *, basis: Any = None,
        root: Path | None = None, verify_native: bool = True) -> None:
    from pipeline.aag.service import verify_aag_result

    if component.component_sha256 != web_component_hash(component):
        raise ValueError("Fresh AAG component changed after checking")
    result = parse_aag_result(component.web_result)
    proof_base = (root / component.result_base_dir).resolve() if root is not None else None
    if result.schema_version == "aag_gazetteer_result.v1":
        from pipeline.aag.gazetteer_guide import ensure_open

        if component.compatibility is not None:
            raise ValueError("Gazetteer compatibility must be checked by the Gazetteer service")
        if proof_base is not None and root is not None:
            if not proof_base.is_relative_to(root.resolve()):
                raise ValueError("Gazetteer group is outside its declared archive")
            ensure_open(proof_base)
            if json.loads((proof_base / "group.json").read_bytes()) != result.group:
                raise ValueError("Gazetteer component differs from the archived group")
    verify_aag_result(result, verify_native=False, base_dir=proof_base)
    compatibility = None
    if component.compatibility is not None:
        from pipeline.aag.compatibility import AagSafetyCompatibility, verify_aag_compatibility

        compatibility = AagSafetyCompatibility.model_validate(component.compatibility)
        verify_aag_compatibility(compatibility, result, verify_native=False, base_dir=proof_base)
    checked_safety = compatibility.safety_context if compatibility is not None else result.safety_context
    if (not result.ready or result.task.model_dump(mode="json") != component.assignment.task
            or not component.ready
            or checked_safety.model_dump(mode="json") != component.assignment.safety_context
            or result.task.subject.id != component.page_id
            or result.task.depiction.id != component.assignment.depiction_key):
        raise ValueError("Fresh AAG component differs from its checked task or safety context")
    if basis is not None:
        task, safety = build_aag_task(basis, depiction_key=component.assignment.depiction_key,
                                     purpose_policy=component.assignment.task["purpose_policy"])
        if (task.model_dump(mode="json") != component.assignment.task
                or safety.model_dump(mode="json") != component.assignment.safety_context
                or component.assignment.checked_opening != basis.brief.depiction.model_dump(mode="json")
                or component.assignment.checked_boundary_sha256 != digest(basis.boundary.model_dump(mode="json"))):
            raise ValueError("Fresh AAG safety context or depiction needs an explicit compatibility check")
    if root is not None:
        from hashlib import sha256

        path = (root / component.result_path).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise ValueError("Fresh AAG result is outside its declared archive")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != component.result_raw_sha256 or json.loads(raw) != component.web_result:
            raise ValueError("Fresh AAG saved result differs from its bound component")
        if verify_native:
            base = (root / component.result_base_dir).resolve()
            if not base.is_relative_to(root.resolve()) or not path.is_relative_to(base):
                raise ValueError("Fresh AAG native proof is outside its declared archive")
            verify_aag_result(result, base_dir=base)
            if compatibility is not None:
                verify_aag_compatibility(compatibility, result, base_dir=base)


def make_web_component(*, basis: Any, result: Any, result_path: str,
        result_raw: bytes, result_base_dir: str, depiction_key: str | None = None,
        compatibility: Any = None) -> AagWebComponent:
    from hashlib import sha256

    task, safety = build_aag_task(basis, depiction_key=depiction_key,
                                 purpose_policy=result.task.purpose_policy)
    component = AagWebComponent(assignment=AagWebAssignment(page_id=basis.metadata.id,
        depiction_key=task.depiction.id, checked_opening=basis.brief.depiction.model_dump(mode="json"),
        checked_boundary_sha256=digest(basis.boundary.model_dump(mode="json")),
        task=task.model_dump(mode="json"), safety_context=safety.model_dump(mode="json")),
        web_result=result.model_dump(mode="json"), result_path=result_path,
        result_raw_sha256=sha256(result_raw).hexdigest(), result_base_dir=result_base_dir,
        compatibility=compatibility.model_dump(mode="json") if compatibility is not None else None,
        component_sha256="0" * 64)
    component.component_sha256 = web_component_hash(component)
    return component


def run_aag_for_basis(run: Any, basis: Any, *, correction_feedback: list[str] | None = None,
        prior_component: AagWebComponent | None = None,
        purpose_policy: str | None = None,
        trial_selection: AagTrialSelection | None = None,
        image_selection: Any = None, image_pack: Any = None,
        defer_corrections: bool = False) -> AagWebComponent:
    """The full guide uses exactly the same task and service as isolated AAG."""
    from pipeline.aag.execution import build_aag_clients
    from pipeline.aag.service import generate_aag, result_snapshot_path, verify_aag_result

    frozen = run.manifest.get("frozen", {})
    if frozen.get("aag_gazetteer_selection") is not None:
        from pipeline.aag.gazetteer_guide import POLICY, finalize_member

        if purpose_policy not in {None, POLICY} or any(item is not None for item in (
                trial_selection, image_selection, image_pack)):
            raise ValueError("Gazetteer AAG cannot use a different policy, trial, or image input")
        return finalize_member(run, basis, correction_feedback=correction_feedback,
            prior_component=prior_component, defer_corrections=defer_corrections)
    if purpose_policy == "aag_gazetteer.v1" or (prior_component is not None
            and prior_component.web_result.get("schema_version") == "aag_gazetteer_result.v1"):
        raise ValueError("Gazetteer AAG requires its original frozen selection")
    frozen_image = frozen.get("aag_image_selection")
    if image_selection is None and frozen_image is not None:
        image_selection = frozen_image
    if image_pack is None and image_selection is not None:
        from pipeline.aag.image_contracts import FrozenImagePack
        chosen = frozen.get("aag_image_packs", {}).get(basis.metadata.id)
        if chosen is not None:
            image_pack = FrozenImagePack.model_validate_json(Path(chosen).read_bytes())
    if image_selection is not None:
        from pipeline.aag.contracts import AagImageSelection
        image_selection = AagImageSelection.model_validate(image_selection)
        if trial_selection is not None or frozen_trial_selection(run) is not None:
            raise ValueError("Image guide AAG cannot also select an editorial trial")
        if purpose_policy not in {None, image_selection.purpose_policy}:
            raise ValueError("Image guide AAG policy differs from its selector")
        purpose_policy = image_selection.purpose_policy
    frozen_trial = frozen_trial_selection(run)
    if trial_selection is not None and frozen_trial is not None and trial_selection != frozen_trial:
        raise ValueError("AAG trial selection differs from the frozen guide settings")
    trial_selection = trial_selection or frozen_trial
    prior = (prior_component or getattr(run, "prepared_aag_stages", {}).get(basis.metadata.id)) if correction_feedback else None
    if isinstance(prior, AagWebComponent):
        recorded_policy = prior.assignment.task["purpose_policy"]
        if purpose_policy is not None and purpose_policy != recorded_policy:
            raise ValueError("A different AAG purpose policy requires a new explicit experiment")
        purpose_policy = recorded_policy
        prior_result = parse_aag_result(prior.web_result)
        if prior_result.schema_version == "aag_image_result.v1":
            if image_selection is not None and image_selection != prior_result.image_selection:
                raise ValueError("Image guide correction must preserve its selector")
            if image_pack is not None and image_pack.pack_sha256 != prior_result.image_pack_sha256:
                raise ValueError("Changed guide images require fresh evidence work")
            image_selection, image_pack = prior_result.image_selection, prior_result.image_pack
            purpose_policy = prior_result.task.purpose_policy
        prior_trial = result_trial_selection(prior_result)
        if trial_selection is not None and trial_selection != prior_trial:
            raise ValueError("A different AAG trial selection requires new named work")
        trial_selection = prior_trial
    if trial_selection is not None:
        if purpose_policy is not None and purpose_policy != trial_selection.purpose_policy:
            raise ValueError("AAG task policy and trial selection disagree")
        purpose_policy = trial_selection.purpose_policy
    task, safety = build_aag_task(basis, purpose_policy=purpose_policy)
    child = Path(run.directory) / "editorial" / basis.metadata.id / "aag-web"
    if image_selection is not None:
        from pipeline.aag.contracts import AagImageExecutionConfig
        from pipeline.aag.execution import build_image_aag_clients
        base = run.client
        web, reader, writer = build_image_aag_clients(run.ledger, executable=base.executable,
            model=base.model, reasoning_effort=base.reasoning_effort,
            max_input_tokens=base.max_input_tokens, max_output_tokens=base.max_output_tokens)
    else:
        web, reader = (build_aag_clients(run, trial_selection=trial_selection)
            if trial_selection is not None else build_aag_clients(run))
    options: dict[str, Any] = {}
    if trial_selection is not None:
        options["trial_selection"] = trial_selection
    if image_selection is not None:
        if image_pack is None:
            from pipeline.aag.image_workflow import collect_image_pack
            from pipeline.ai.codex_web_client import (
                TRIAL_PROFILE,
                TRIAL_WEB_EXECUTION_PROFILE,
                CodexWebClient,
            )
            discovery = CodexWebClient(run.ledger, executable=base.executable, model=base.model,
                reasoning_effort=base.reasoning_effort, max_input_tokens=base.max_input_tokens,
                max_output_tokens=base.max_output_tokens, timeout_seconds=300, allow_web=True,
                execution_profile=TRIAL_WEB_EXECUTION_PROFILE, trial_profile=TRIAL_PROFILE)
            image_pack = collect_image_pack(task, safety, discovery_client=discovery, image_client=writer, selection_client=reader,
                ledger=run.ledger, run_id=run.manifest["frozen"]["run_id"], run_dir=child / "collection")
        options.update(image_selection=image_selection, image_pack=image_pack, image_writer_client=writer,
            config=AagImageExecutionConfig(), defer_corrections=defer_corrections)
    if correction_feedback:
        if not isinstance(prior, AagWebComponent):
            raise ValueError("Fresh AAG correction requires its exact prior component")
        options.update(correction_feedback=correction_feedback,
            correction_from_result_sha256=prior.web_result["result_sha256"])
    run_state = getattr(run, "state", None)
    result = generate_aag(task, safety, web_client=web, reader_client=reader,
        ledger=run.ledger, run_id=run.manifest["frozen"]["run_id"], run_dir=child,
        deadline=run_state.data["deadline"] if run_state is not None else None,
        **options)
    verify_aag_result(result, base_dir=child)
    snapshot = result_snapshot_path(result, child)
    # Only immutable native operations and result snapshots enter the enclosing
    # create-only manifest. Mutable resume state/latest aliases stay child-owned.
    _register_immutable_aag(run, child)
    component = make_web_component(basis=basis, result=result,
        result_path=snapshot.relative_to(run.directory).as_posix(), result_raw=snapshot.read_bytes(),
        result_base_dir=child.relative_to(run.directory).as_posix())
    run.save(component.component_path, component.model_dump(mode="json"))
    # Export the exact minimal task for standalone parity, without any prose.
    task_path = f"editorial/{basis.metadata.id}/aag-web-inputs/{task.task_sha256}.json"
    run.save(task_path, task.model_dump(mode="json"))
    safety_path = f"editorial/{basis.metadata.id}/aag-web-safety/{safety.context_sha256}.json"
    run.save(safety_path, safety.model_dump(mode="json"))
    return component


def _register_immutable_aag(run: Any, child: Path) -> None:
    for folder in (child / "model-operations", child / "snapshots", child / "accepted-operations", child / "compatibility", child / "image-evidence"):
        if not folder.exists():
            continue
        for path in sorted(folder.rglob("*")):
            if path.is_file() and not path.name.endswith(".lock"):
                relative = path.relative_to(run.directory).as_posix()
                run.save_exact(relative, path.read_bytes())
    if (child / "image-pack.json").is_file():
        path = child / "image-pack.json"
        run.save_exact(path.relative_to(run.directory).as_posix(), path.read_bytes())


def ensure_web_component_for_basis(run: Any, basis: Any, component: AagWebComponent) -> AagWebComponent:
    """Recheck changed material local context without restarting discovery."""
    from pipeline.aag.compatibility import check_aag_compatibility
    from pipeline.aag.execution import build_aag_clients

    validate_web_component(component, root=Path(run.directory))
    result = parse_aag_result(component.web_result)
    is_gazetteer = result.schema_version == "aag_gazetteer_result.v1"
    if is_gazetteer != (run.manifest.get("frozen", {}).get("aag_gazetteer_selection") is not None):
        raise ValueError("Gazetteer components require their original frozen selection")
    if is_gazetteer:
        from pipeline.aag.gazetteer_guide import finalize_member

        return finalize_member(run, basis, prior_component=component)
    selection = result_trial_selection(result)
    if frozen_trial_selection(run) != selection:
        raise ValueError("A different AAG trial selection requires new named work")
    task, safety = build_aag_task(basis, depiction_key=component.assignment.depiction_key,
                                 purpose_policy=component.assignment.task["purpose_policy"])
    if task.model_dump(mode="json") != component.assignment.task:
        raise ValueError("A different AAG subject/depiction requires a new explicit task")
    if (safety.model_dump(mode="json") == component.assignment.safety_context
            and component.assignment.checked_opening == basis.brief.depiction.model_dump(mode="json")
            and component.assignment.checked_boundary_sha256 == digest(basis.boundary.model_dump(mode="json"))):
        return component
    if result.schema_version == "aag_image_result.v1":
        from pipeline.aag.execution import build_image_aag_clients
        base = run.client
        web, _, _ = build_image_aag_clients(run.ledger, executable=base.executable,
            model=base.model, reasoning_effort=base.reasoning_effort,
            max_input_tokens=base.max_input_tokens, max_output_tokens=base.max_output_tokens)
    else:
        web, _ = (build_aag_clients(run, trial_selection=selection)
            if selection is not None else build_aag_clients(run))
    child = Path(run.directory) / component.result_base_dir
    checked = check_aag_compatibility(result, safety, web_client=web, ledger=run.ledger, run_dir=child)
    snapshot = Path(run.directory) / component.result_path
    revised = make_web_component(basis=basis, result=result, result_path=component.result_path,
        result_raw=snapshot.read_bytes(), result_base_dir=component.result_base_dir,
        depiction_key=component.assignment.depiction_key, compatibility=checked)
    _register_immutable_aag(run, child)
    run.save(revised.component_path, revised.model_dump(mode="json"))
    retained = dict(getattr(run, "prepared_aag_stages", {}))
    retained[basis.metadata.id] = revised
    run.prepared_aag_stages = retained
    return revised
