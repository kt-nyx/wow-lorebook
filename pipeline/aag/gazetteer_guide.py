"""Bind independently qualified Retail subjects to a shared creative group.

Only neutral members enter creative generation. Scope evidence stays private.
A completed edit alone never clears any member for a guide.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from pipeline.aag.contracts import (
    SHA,
    AagModel,
    AagReportedSource,
    AagSafetyContext,
    AagSubject,
    AagTask,
)
from pipeline.research.runtime import ResearchRuntimeError, digest, run_lock

POLICY = "aag_gazetteer.v1"
RESULT = "aag_gazetteer_result.v1"
DEPICTION = "persistent-retail-opening"


@contextmanager
def campaign_owner(path: Path, run_id: str, *, resume: bool) -> Iterator[None]:
    """Serialize the entire guide against standalone and comparison work."""
    path = path.resolve(strict=True)
    with run_lock(path.with_name(path.name + ".aag-comparison-owner")):
        state = json.loads(path.read_bytes())
        if (state["blocked"] or any(op["status"] in {"reserved", "dispatched", "outcome_unknown"}
                and op["run"] != run_id for op in state["operations"].values())
                or any(r["status"] == "active" and key != run_id for key, r in state["runs"].items())):
            raise ResearchRuntimeError("Gazetteer campaign is blocked or occupied by another run")
        existing = state["runs"].get(run_id)
        if resume and (not existing or existing["status"] != "active"):
            raise ValueError("Gazetteer continuation requires its original active run")
        if not resume and existing is not None:
            raise ValueError("Gazetteer run already exists. Use an exact resume")
        yield


class _Member(AagModel):
    id: str
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    name: str
    kind: Literal["outdoor", "dungeon"]
    parent_zone_id: str | None = Field(pattern=r"^zone-[a-z0-9]+(?:-[a-z0-9]+)*$")


class _Qualification(AagModel):
    member: _Member
    depiction_id: Literal["persistent-retail-opening"]
    sources: list[AagReportedSource] = Field(min_length=1)


class _Selection(AagModel):
    schema_version: Literal["aag_gazetteer.v1"]
    members: list[_Member] = Field(min_length=1)
    evidence: dict[str, _Qualification]


class SectionReference(AagModel):
    directory: str
    identity_sha256: SHA
    report_sha256: SHA


def section_reference(directory: Path) -> dict[str, str]:
    """Resolve the mutable report alias once. Every restart uses the frozen snapshot."""
    root = directory.resolve(strict=True)
    execution = json.loads((root / "aag-execution.json").read_bytes())
    report = json.loads((root / "section-report.json").read_bytes())
    return SectionReference(directory=str(root), identity_sha256=execution["identity_sha256"],
        report_sha256=digest(report)).model_dump(mode="json")


def section_results(reference: dict[str, str], selection: dict[str, Any], ledger: Any, run_id: str,
        *, copy_to: Any = None) -> dict[str, Any]:
    """Verify just the selected intact families before any new guide work."""
    from pipeline.aag.gazetteer import (
        GazetteerResult,
        groups_for,
        implementation_sha256,
        verify_result,
    )
    from pipeline.aag.prompts import policy_sha256

    ref = SectionReference.model_validate(reference)
    root = Path(ref.directory).resolve(strict=True)
    record = json.loads((root / "aag-execution.json").read_bytes())
    identity = record["identity"]
    report = json.loads((root / "snapshots" / f"section-report-{ref.report_sha256}.json").read_bytes())
    if (identity["schema_version"] != "aag_gazetteer_section.v1" or identity["directory"] != str(root)
            or record["identity_sha256"] != ref.identity_sha256 or digest(identity) != ref.identity_sha256
            or digest(report) != ref.report_sha256 or report["schema_version"] != "aag_gazetteer_section_report.v1"
            or report["run_id"] != identity["run_id"] or report["run_id"] == run_id
            or report["campaign_id"] != identity["campaign_id"] or ledger.campaign_id != identity["campaign_id"]
            or identity["ledger_path"] != str(ledger.path.resolve())
            or identity["policy_sha256"] != policy_sha256(POLICY)
            or identity["implementation_sha256"] != implementation_sha256()):
        raise ValueError("Incompatible Gazetteer section identity, policy or campaign")
    source = validate_selection(identity["selection"])
    original_groups = groups_for(source["members"])
    rows = {row["page_id"]: row for row in report["rows"]}
    if len(rows) != len(report["rows"]) or rows.keys() != source["evidence"].keys():
        raise ValueError("Incomplete or duplicate Gazetteer section rows")
    results = {}
    copied = set()
    for members in groups_for(selection["members"]):
        if members not in original_groups:
            raise ValueError("The guide must select complete original Gazetteer groups")
        relative = Path("editorial") / "aag-gazetteer" / digest(members)
        base = root / relative
        if base.resolve() != base:
            raise ValueError("Unconfined Gazetteer group")
        ensure_open(base)
        group = json.loads((base / "group.json").read_bytes())
        if (group["members"] != members or group["ledger_path"] != identity["ledger_path"]
                or group["run_id"] != identity["run_id"] or group["deadline"] != identity["deadline"]
                or group["execution"] != identity["client_profiles"]["creative"]):
            raise ValueError("Gazetteer group does not match the standalone execution")
        for member in members:
            key = member["id"]
            evidence = selection["evidence"][key]
            if source["evidence"][key] != evidence:
                raise ValueError("Gazetteer scope evidence changed since standalone research")
            row = rows[key]
            path = base / "snapshots" / f"result-{row['result_sha256']}.json"
            if (path.resolve() != path or str(path) != row["result_json"]
                    or str(base / "group.json") != row["group_json"]):
                raise ValueError("Gazetteer section references a different proof root")
            result = GazetteerResult.model_validate_json(path.read_bytes())
            if (result.result_sha256 != row["result_sha256"] or result.group != group
                    or result.run_id != identity["run_id"] or result.previous_result is not None
                    or result.implementation_sha256 != identity["implementation_sha256"]
                    or result.task != build_task(member, evidence) or result.deadline != identity["deadline"]
                    or result.safety_context != AagSafetyContext.model_validate(identity["contexts"][key])
                    or result.client_profiles != {s: identity["client_profiles"][s] for s in ("reader", "checker")}
                    or (row["text"], row["state"], row["ready"]) != (result.text, result.state, result.ready)
                    or row["draft"] != group["drafts"][key]["description"]
                    or row["edit"] != group["edits"][key]["description"]):
                raise ValueError("Gazetteer section member differs from its original report")
            verify_result(result, base_dir=base)
            if copy_to is not None:
                for proof in _proof_paths(base, result):
                    if relative / proof in copied:
                        continue
                    if (base / proof).resolve() != base / proof:
                        raise ValueError("Unconfined Gazetteer member proof")
                    copy_to.save_exact((relative / proof).as_posix(), (base / proof).read_bytes())
                    copied.add(relative / proof)
            results[key] = result
    return results


def validate_selection(value: dict[str, Any]) -> dict[str, Any]:
    """Accept prior source classifications or separately researched AAG scope evidence."""
    from pipeline.aag.editor import _public_url

    selection = _Selection.model_validate(value)
    ids = {m.id for m in selection.members}
    if (len(ids) != len(selection.members) or len({m.slug for m in selection.members}) != len(ids)
            or ids != set(selection.evidence)):
        raise ValueError("Gazetteer requires unique IDs and slugs and one qualification per member")
    for m in selection.members:
        AagSubject(id=m.id, name=m.name, kind="zone" if m.kind == "outdoor" else "instance")
        if m.kind == "outdoor" and m.parent_zone_id is not None:
            raise ValueError("Outdoor pages cannot have a parent zone")
        proof = selection.evidence[m.id]
        if proof.member != m:
            raise ValueError(f"Scope evidence disagrees with requested identity, kind or link for {m.id}")
        for source in proof.sources:
            if not _public_url(source.url):
                raise ValueError("Gazetteer scope evidence requires public source URLs without credentials")
    return selection.model_dump(mode="json", exclude_unset=True)


def build_task(member: dict[str, Any], evidence: dict[str, Any]) -> AagTask:
    """Construct the same neutral task as a checked guide basis."""
    proof = _Qualification.model_validate(evidence)
    if proof.member != _Member.model_validate(member):
        raise ValueError("Gazetteer qualification covers a different subject")
    kind = "zone" if member["kind"] == "outdoor" else "instance"
    return AagTask.model_validate({
        "subject": {"id": member["id"], "name": member["name"], "kind": kind},
        "depiction": {"id": proof.depiction_id,
            "label": f"The currently available persistent Retail version of this {kind}.", "status": "confirmed"},
        "purpose_policy": POLICY,
    })


def frozen_selection(run: Any) -> dict[str, Any] | None:
    frozen = run.manifest["frozen"]
    value = frozen.get("aag_gazetteer_selection")
    if value is None:
        return None
    if (frozen.get("aag_pipeline") != "aag_web.v1"
            or "aag_trial_selection" in frozen or "aag_image_selection" in frozen):
        raise ValueError("Gazetteer guide requires one explicit selection")
    return validate_selection(value)


def _group_for(selection: dict[str, Any], page_id: str) -> list[dict[str, Any]]:
    from pipeline.aag.gazetteer import groups_for

    for group in groups_for(selection["members"]):
        if any(member["id"] == page_id for member in group):
            return group
    raise ValueError(f"Page {page_id} is absent from the frozen Gazetteer selection")


def _group_dir(run: Any, group: list[dict[str, Any]]) -> Path:
    return Path(run.directory) / "editorial" / "aag-gazetteer" / digest(group)


def _check_identity(member: dict[str, Any], page: Any, *, require_type: bool = False) -> None:
    kind = "zone" if member["kind"] == "outdoor" else "instance"
    if (member["id"], member["name"], kind, member["parent_zone_id"]) != (
            page.id, page.name, page.kind, page.parent_zone_id):
        raise ValueError(f"Gazetteer identity or parent differs from the guide for {page.id}")
    scope = getattr(page, "instance_type", None)
    if kind == "instance" and (require_type or scope is not None) and scope != member["kind"]:
        raise ValueError(f"Guide evidence does not confirm the requested instance type for {page.id}")


def preflight(run: Any, metadata: dict[str, Any]) -> None:
    """Check the whole catalog before the first call. Never infer a sibling."""
    from pipeline.aag.editor import members_from_catalog
    from pipeline.aag.gazetteer import groups_for, protect_groups
    from pipeline.aag.gazetteer_clients import build_clients

    selection = frozen_selection(run)
    if selection is None:
        return
    members = {m["id"]: m for m in selection["members"]}
    if set(members) != set(metadata):
        raise ValueError("Gazetteer selection must cover exactly the requested guide pages")
    for page in metadata.values():
        _check_identity(members[page.id], page)
    catalog_groups = members_from_catalog(run.catalog, {key: page.name for key, page in metadata.items()},
        {key: member["kind"] for key, member in members.items()},
        {key: member["slug"] for key, member in members.items()})
    groups = groups_for(selection["members"])
    if sorted(map(digest, groups)) != sorted(map(digest, catalog_groups)):
        raise ValueError("Gazetteer selection conflicts with catalog membership or links")
    imported = run.manifest["frozen"].get("aag_gazetteer_section")
    if imported is not None:
        run.gazetteer_results = section_results(imported, selection, run.ledger,
            run.manifest["frozen"]["run_id"], copy_to=run)
        run.save("editorial/aag-gazetteer/import.json", imported)
    run.gazetteer_clients = build_clients(run.ledger)
    run.save("editorial/aag-gazetteer/clients.json",
        {key: client.execution_record() for key, client in run.gazetteer_clients.items()})
    run.save("editorial/aag-gazetteer/selection.json", selection)
    if imported is None:
        protect_groups(run.ledger, run.manifest["frozen"]["run_id"], groups)


def _hold(run: Any, members: list[dict[str, Any]], error: str) -> None:
    path = _group_dir(run, members) / "hold.json"
    if not path.exists():
        run.save(path.relative_to(run.directory).as_posix(), {"members": members, "reason": error})
    raise ValueError(error)


def ensure_open(base: Path) -> None:
    if (base / "hold.json").exists():
        raise ValueError("Gazetteer group is on hold pending a new qualification")


def check_children(run: Any, page_id: str, children: list[Any]) -> None:
    selection = frozen_selection(run)
    if selection is None:
        return
    members = _group_for(selection, page_id)
    actual = {child.id: child for child in children}
    for member in members:
        if member["parent_zone_id"] != page_id:
            continue
        if member["id"] not in actual:
            _hold(run, members, "A linked member is missing from guide classification")
        try:
            _check_identity(member, actual[member["id"]], require_type=True)
        except ValueError as exc:
            _hold(run, members, str(exc))


def mark_held_pages(run: Any, pages: dict[str, Any]) -> None:
    selection = frozen_selection(run)
    if selection is None:
        return
    for page_id, page in pages.items():
        if (_group_dir(run, _group_for(selection, page_id)) / "hold.json").is_file():
            message = "Linked Gazetteer identity or version requires fresh qualification"
            blockers = list(page.get("blockers", []))
            if message not in blockers:
                blockers.append(message)
            page.update(complete=False, status="incomplete", blockers=blockers)


def _archive_group(run: Any, base: Path) -> None:
    from pipeline.aag.guide_adapter import _register_immutable_aag

    _register_immutable_aag(run, base)
    for path in (base / "group-intent.json", base / "group.json", *(base / "invalid").glob("*.json")):
        if path.is_file():
            run.save_exact(path.relative_to(run.directory).as_posix(), path.read_bytes())


def finalize_member(run: Any, basis: Any, *, prior_component: Any = None,
        correction_feedback: list[str] | None = None, defer_corrections: bool = False) -> Any:
    """Prepare a family once, then check one member with its own local opening."""
    from pipeline.aag.editor import prepare_group, verify_group
    from pipeline.aag.gazetteer import check_member
    from pipeline.aag.gazetteer_clients import build_clients
    from pipeline.aag.guide_adapter import (
        build_aag_task,
        make_web_component,
        validate_web_component,
    )
    from pipeline.aag.service import parse_aag_result, result_snapshot_path, verify_aag_result

    selection = frozen_selection(run)
    if selection is None:
        raise ValueError("Missing Gazetteer selection")
    page = basis.metadata
    members = _group_for(selection, page.id)
    member = next(m for m in members if m["id"] == page.id)
    base = _group_dir(run, members)
    ensure_open(base)
    task, safety = build_aag_task(basis, purpose_policy=POLICY)
    try:
        _check_identity(member, page)
        if task != build_task(member, selection["evidence"][page.id]):
            raise ValueError("Checked guide depiction differs from the qualified Gazetteer member")
    except ValueError as exc:
        _hold(run, members, str(exc))
    prior = None
    if prior_component is not None:
        validate_web_component(prior_component, root=Path(run.directory))
        prior = parse_aag_result(prior_component.web_result)
        if (prior.schema_version != RESULT or prior.task != task or prior.group["members"] != members
                or prior_component.result_base_dir != base.relative_to(run.directory).as_posix()):
            raise ValueError("Gazetteer recheck requires the same qualified group and member")
        if not correction_feedback and safety == prior.safety_context:
            validate_web_component(prior_component, basis=basis)
            return prior_component
    elif correction_feedback:
        raise ValueError("Gazetteer correction requires its exact prior component")
    elif run.manifest["frozen"].get("aag_gazetteer_section") is not None:
        prior = getattr(run, "gazetteer_results", {}).get(page.id)
        if prior is None or prior.task != task or prior.group["members"] != members:
            raise ValueError("Missing verified Gazetteer import. Creative regeneration is disabled")
    run_id = run.manifest["frozen"]["run_id"]
    deadline = run.state.data["deadline"]
    clients = getattr(run, "gazetteer_clients", None) or build_clients(run.ledger)
    with run_lock(base):
        if prior is None:
            group = prepare_group(members, client=clients["creative"], run_dir=base,
                run_id=run_id, deadline=deadline)
        else:
            group = json.loads((base / "group.json").read_bytes())
            if group != prior.group:
                raise ValueError("Gazetteer correction lost its immutable group")
            verify_group(group, base_dir=base)
        _archive_group(run, base)
        if prior is not None and prior.ready and safety == prior.safety_context and not correction_feedback:
            result = prior
        else:
            result = check_member(task, safety, group=group, clients=clients, ledger=run.ledger,
                run_id=run_id, run_dir=base, deadline=deadline, prior_result=prior,
                correction_feedback=correction_feedback or (), defer_corrections=defer_corrections)
        verify_aag_result(result, base_dir=base)
        if result.group != group or result.task != task or result.safety_context != safety:
            raise ValueError("Gazetteer member lacks the current guide task, group or checked opening")
        _archive_group(run, base)
        snapshot = result_snapshot_path(result, base)
        component = make_web_component(basis=basis, result=result,
            result_path=snapshot.relative_to(run.directory).as_posix(), result_raw=snapshot.read_bytes(),
            result_base_dir=base.relative_to(run.directory).as_posix())
        run.save(component.component_path, component.model_dump(mode="json"))
        prefix = f"editorial/{page.id}"
        run.save(f"{prefix}/aag-web-inputs/{task.task_sha256}.json", task.model_dump(mode="json"))
        run.save(f"{prefix}/aag-web-safety/{safety.context_sha256}.json", safety.model_dump(mode="json"))
        if prior_component is None:
            run.save(f"{prefix}/aag-gazetteer-initial.json", {"component": component.component_path})
        run.prepared_aag_stages = {**getattr(run, "prepared_aag_stages", {}), page.id: component}
        return component


def _proof_paths(base: Path, result: Any) -> list[Path]:
    """Only the creative proof and this member's complete correction history."""
    from pipeline.aag.service import parse_aag_result

    paths = [Path("group.json"), Path("group-intent.json")]
    operations = [op["operation_id"] for op in result.group["operations"]]
    while True:
        paths.append(Path("snapshots") / f"result-{result.result_sha256}.json")
        operations.extend(result.executions_started)
        if not result.previous_result:
            break
        path = base / "snapshots" / f"result-{result.previous_result}.json"
        result = parse_aag_result(json.loads(path.read_bytes()))
    for operation in operations:
        folder = Path("model-operations") / operation
        paths.extend(path.relative_to(base) for path in sorted((base / folder).glob("codex-*.json")))
        if (base / "invalid" / f"{operation}.json").is_file():
            paths.append(Path("invalid") / f"{operation}.json")
    return paths


def import_component(run: Any, parent: Any) -> Any:
    """Import only manifested immutable proof for an explicitly authorized continuation."""
    from pipeline.aag.guide_adapter import AagWebComponent, validate_web_component
    from pipeline.aag.service import parse_aag_result

    selection = frozen_selection(run)
    if selection is None:
        return None
    root = Path(parent.parent_root).resolve()
    raw = (root / "run-manifest.json").read_bytes()
    if sha256(raw).hexdigest() != parent.parent_manifest.raw_sha256:
        raise ValueError("Parent Gazetteer manifest changed")
    manifest = json.loads(raw)
    if manifest["frozen"].get("aag_gazetteer_selection") != selection:
        raise ValueError("Missing or different Gazetteer selection in continuation")

    def read(relative: str) -> bytes:
        path = (root / relative).resolve()
        if (not path.is_relative_to(root) or path.relative_to(root).as_posix() != relative
                or relative not in manifest["artifacts"]):
            raise ValueError("Missing or unconfined Gazetteer proof")
        data = path.read_bytes()
        if sha256(data).hexdigest() != manifest["artifacts"][relative]:
            raise ValueError("Changed Gazetteer parent proof")
        return data

    page_id = parent.page_id
    pointer = f"editorial/{page_id}/aag-gazetteer-initial.json"
    component_path = json.loads(read(pointer))["component"]
    component = AagWebComponent.model_validate_json(read(component_path))
    members = _group_for(selection, page_id)
    base = _group_dir(run, members).relative_to(run.directory).as_posix()
    if (component.page_id != page_id or component.component_path != component_path
            or component.result_base_dir != base or component.web_result.get("schema_version") != RESULT):
        raise ValueError("Parent Gazetteer component belongs to a different selection")
    validate_web_component(component, root=root)
    result = parse_aag_result(component.web_result)
    if (result.group["members"] != members or result.group != json.loads(read(base + "/group.json"))
            or result.group["ledger_path"] != str(run.ledger.path.resolve())
            or result.campaign_id != run.ledger.campaign_id):
        raise ValueError("Continuation lost the original Gazetteer group or campaign")
    for key in [pointer, component_path, *(base + "/" + p.as_posix() for p in _proof_paths(root / base, result))]:
        run.save_exact(key, read(key))
    run.save("editorial/aag-gazetteer/selection.json", selection)
    run.save(f"editorial/{page_id}/aag-gazetteer-parent.json", {
        "manifest_sha256": parent.parent_manifest.raw_sha256, "parent_run": manifest["frozen"]["run_id"],
        "group_run": result.group["run_id"], "campaign": result.campaign_id,
        "ledger_path": result.group["ledger_path"], "component": component_path})
    validate_web_component(component, root=run.directory)
    run.prepared_aag_stages = {**getattr(run, "prepared_aag_stages", {}), page_id: component}
    return component


def correct_saved_member(parent: Any, safety: Any, *, prior_path: Path, parent_base: Path, ledger: Any,
        run_id: str, run_dir: Path, deadline: float, feedback: str) -> Any:
    """Retain the creative proof, charge only checks and any necessary limited repair."""
    from pipeline.aag.contracts import AagParentBinding
    from pipeline.aag.editor import verify_group
    from pipeline.aag.gazetteer import check_member
    from pipeline.aag.gazetteer_clients import build_clients
    from pipeline.research.runtime import atomic_bytes

    ensure_open(parent_base)
    group = parent.group
    if (run_id == parent.run_id or str(ledger.path.resolve()) != group["ledger_path"]
            or json.loads((parent_base / "group.json").read_bytes()) != group):
        raise ValueError("A saved Gazetteer correction requires a separate run on the same campaign and group")
    verify_group(group, base_dir=parent_base)
    binding = AagParentBinding(result_path=str(prior_path.resolve()), result_sha256=parent.result_sha256,
        task_execution_id=parent.task_execution_id, run_id=parent.run_id, campaign_id=parent.campaign_id,
        feedback=[feedback])
    with run_lock(run_dir):
        for relative in _proof_paths(parent_base, parent):
            source, target = (parent_base / relative).resolve(), (run_dir / relative).resolve()
            if not source.is_relative_to(parent_base.resolve()) or not target.is_relative_to(run_dir.resolve()):
                raise ValueError("Unconfined Gazetteer proof")
            data = source.read_bytes()
            if target.exists():
                if target.read_bytes() != data:
                    raise ValueError("Saved Gazetteer creative evidence changed")
            else:
                atomic_bytes(target, data)
        verify_group(group, base_dir=run_dir)
        return check_member(parent.task, safety, group=group, clients=build_clients(ledger), ledger=ledger,
            run_id=run_id, run_dir=run_dir, deadline=deadline, correction_feedback=[feedback],
            prior_result=parent, initial_parent=binding)
