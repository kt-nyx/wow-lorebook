"""Bind human review to exact catalog bytes and their authoring route."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from pipeline.addon.authoring_receipt import ArtifactRef, Kind, NavigationEdge, RelativePath, Sha256
from pipeline.addon.package_runtime import guide_runtime_profile, runtime_review_fingerprint
from pipeline.common.io import read_json, write_json
from pipeline.common.run_context import RunContext
from pipeline.generate.outline_stage import expected_pages
from pipeline.generate.saved_evidence import content_digest


def bundle_files(bundle: Path) -> dict[str, str]:
    files = {}
    for path in sorted(bundle.rglob("*")):
        if path.is_symlink():
            raise ValueError("Bundle cannot include symbolic links")
        if path.is_file():
            with path.open("rb") as source:
                files[path.relative_to(bundle).as_posix()] = file_digest(
                    source, "sha256"
                ).hexdigest()
    return files


def _fingerprint(files: dict[str, str]) -> str:
    return sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _bundle_route(bundle: Path) -> str:
    manifest = read_json(bundle / "manifest.json")
    if not isinstance(manifest, dict):
        raise ValueError("Bundle manifest must identify its authoring route")
    version, route = manifest.get("schema_version"), manifest.get("route")
    if version == "guide_bundle.v2" and route is None:
        return "research-guide-v2"
    if version == "research_preview_bundle.v1" and route == "research-preview":
        return "research-preview"
    if version == "v1" and route in (None, "outline-preview"):
        return "outline-preview"
    raise ValueError("Unknown or contradictory bundle authoring route/version")


def verify_bundle_approval(bundle: Path, approval: Path) -> dict[str, Any]:
    if approval.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("Bundle approval must be stored outside the reviewed bundle")
    data = read_json(approval)
    if isinstance(data, dict) and data.get("schema_version") == "bundle_approval.v4":
        return verify_guide_bundle_approval(bundle, approval)
    if isinstance(data, dict) and data.get("schema_version") == "bundle_approval.v3":
        return verify_research_bundle_approval(bundle, approval)
    files = bundle_files(bundle)
    if not isinstance(data, dict) or data.get("schema_version") != "bundle_approval.v2":
        raise ValueError("Expected a bundle approval written by outline-approve")
    if _bundle_route(bundle) != "outline-preview" or data.get("route") not in (None, "outline-preview"):
        raise ValueError("Legacy bundle approval cannot certify a research bundle")
    if not files or files != data.get("files") or _fingerprint(files) != data.get("content_sha256"):
        raise ValueError("Bundle bytes differ from the approved catalog")
    if not data.get("reviewer") or not data.get("reviewed_at"):
        raise ValueError("Bundle has no written editorial approval")
    if runtime_review_fingerprint(bundle) != data.get("runtime_sha256"):
        raise ValueError("Guide data or renderer differs from the approved display")
    return data


_EDITORIAL_CHECKS = frozenset({"story_coverage", "grounding", "timeline", "spoiler_safety", "in_world_voice", "readability"})
_RESEARCH_APPROVAL_FIELDS = frozenset({
    "schema_version", "route", "files", "content_sha256", "runtime_sha256", "expected_pages",
    "required_internal_links", "authoring_receipt", "editorial_review", "reviewer", "reviewed_at",
})


class GuideReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


HumanVerdict = Literal["pending", "pass", "revise"]


class GuideEditorialCriteriaV1(GuideReviewModel):
    story_coverage: HumanVerdict = "pending"
    grounding: HumanVerdict = "pending"
    timeline: HumanVerdict = "pending"
    spoiler_safety: HumanVerdict = "pending"
    in_world_voice: HumanVerdict = "pending"
    readability: HumanVerdict = "pending"


class GuideEditorialViewV1(GuideReviewModel):
    json_artifact: ArtifactRef | None
    formatted: ArtifactRef | None
    display_sha256: Sha256 | None
    disposition: HumanVerdict = "pending"


class GuideEditorialPageV1(GuideReviewModel):
    criteria: GuideEditorialCriteriaV1
    views: dict[str, GuideEditorialViewV1]


class GuideEditorialReviewV1(GuideReviewModel):
    schema_version: Literal["guide_editorial_review.v1"] = "guide_editorial_review.v1"
    route: Literal["research-guide-v2"] = "research-guide-v2"
    authoring_receipt_sha256: Sha256
    bundle_sha256: Sha256 | None
    runtime_sha256: Sha256 | None
    runtime_profile: ArtifactRef | None
    pages: dict[str, GuideEditorialPageV1]


class GuideBundleApprovalV4(GuideReviewModel):
    schema_version: Literal["bundle_approval.v4"] = "bundle_approval.v4"
    route: Literal["research-guide-v2"] = "research-guide-v2"
    files: dict[RelativePath, Sha256]
    content_sha256: Sha256
    runtime_sha256: Sha256
    runtime_profile: ArtifactRef
    expected_pages: dict[str, Kind]
    required_internal_links: list[NavigationEdge]
    authoring_receipt: ArtifactRef
    editorial_review: ArtifactRef
    reviewer: str
    reviewed_at: str
    actual_client: Literal["not_run"] = "not_run"


def _guide_reference(parent: Path, reference: Any) -> Path:
    parsed = ArtifactRef.model_validate(reference)
    path = _package_reference(parent, parsed.model_dump(mode="json"))
    relative = path.relative_to(parent)
    if any((parent / Path(*relative.parts[:index])).is_junction() for index in range(1, len(relative.parts) + 1)):
        raise ValueError("Guide approval cannot follow junctions")
    return path


def guide_editorial_review_template(receipt_path: Path) -> dict[str, Any]:
    """Prepare written-review blanks; no criteria or view is marked passed."""
    from pipeline.addon.guide_catalog import AuthoringReceiptV2

    receipt = AuthoringReceiptV2.model_validate_json(receipt_path.read_bytes())
    views = [f"{faction}-{mode}" for faction in ("alliance", "horde", "unknown") for mode in ("concealed", "revealed")]
    pages = {}
    for page_id, page in receipt.pages.items():
        pages[page_id] = {"criteria": GuideEditorialCriteriaV1().model_dump(mode="json"),
            "views": {key: {**(page.views[key].model_dump(mode="json") if key in page.views else
                {"json_artifact": None, "formatted": None, "display_sha256": None}), "disposition": "pending"}
                for key in views}}
    return GuideEditorialReviewV1.model_validate_json(json.dumps({
        "authoring_receipt_sha256": sha256(receipt_path.read_bytes()).hexdigest(),
        "bundle_sha256": receipt.bundle_sha256, "runtime_sha256": receipt.runtime_sha256,
        "runtime_profile": receipt.runtime_profile.model_dump(mode="json") if receipt.runtime_profile else None,
        "pages": pages})).model_dump(mode="json")


def _guide_evidence(bundle: Path, receipt_path: Path) -> tuple[Any, dict[str, str]]:
    from pipeline.addon.authoring_receipt import verify_authoring_receipt
    from pipeline.addon.guide_catalog import AuthoringReceiptV2

    if _bundle_route(bundle) != "research-guide-v2":
        raise ValueError("Guide approval requires guide_bundle.v2")
    receipt = verify_authoring_receipt(receipt_path)
    if (not isinstance(receipt, AuthoringReceiptV2) or not receipt.complete or receipt.issues
            or receipt.bundle_path is None or receipt.runtime_profile is None):
        raise ValueError("Incomplete guide inspection cannot receive human release approval")
    if bundle.resolve() != (receipt_path.parent / receipt.bundle_path).resolve():
        raise ValueError("Guide bundle differs from its exact authoring receipt")
    files = bundle_files(bundle)
    if _fingerprint(files) != receipt.bundle_sha256:
        raise ValueError("Guide catalog bytes changed after inspection")
    profile = read_json(_guide_reference(receipt_path.parent, receipt.runtime_profile.model_dump(mode="json")))
    if profile != guide_runtime_profile(bundle, interface=profile["interface"]) or profile["runtime_sha256"] != receipt.runtime_sha256:
        raise ValueError("Guide TOC, interface, data, renderer or assets changed after inspection")
    return receipt, files


def _check_guide_human_review(value: Any, *, receipt_path: Path, receipt: Any) -> GuideEditorialReviewV1:
    if (not isinstance(value, dict) or value.get("schema_version") != "guide_editorial_review.v1"
            or value.get("route") != "research-guide-v2"):
        raise ValueError("Human guide review must explicitly identify its version and authoring route")
    reviewed = GuideEditorialReviewV1.model_validate(value)
    if (reviewed.authoring_receipt_sha256 != sha256(receipt_path.read_bytes()).hexdigest()
            or reviewed.bundle_sha256 != receipt.bundle_sha256 or reviewed.runtime_sha256 != receipt.runtime_sha256
            or reviewed.runtime_profile != receipt.runtime_profile or set(reviewed.pages) != set(receipt.expected_pages)):
        raise ValueError("Human guide review must bind this exact full catalog and renderer")
    keys = {f"{faction}-{mode}" for faction in ("alliance", "horde", "unknown") for mode in ("concealed", "revealed")}
    for page_id, page in reviewed.pages.items():
        actual = receipt.pages[page_id]
        if (set(page.views) != keys or set(actual.views) != keys
                or any(verdict != "pass" for verdict in page.criteria.model_dump().values())):
            raise ValueError("Human review must pass all six criteria and include all six actual views")
        for key, view in page.views.items():
            if (view.disposition != "pass" or view.model_dump(mode="json", exclude={"disposition"})
                    != actual.views[key].model_dump(mode="json")):
                raise ValueError("Human review must explicitly pass each exact faction/disclosure view")
    return reviewed


def verify_guide_bundle_approval(bundle: Path, approval: Path) -> dict[str, Any]:
    """Repeat machine/source checks before trusting an exact written human review."""
    if approval.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("Guide approval must be outside the reviewed bundle")
    raw = approval.read_bytes()
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get("schema_version") != "bundle_approval.v4"
            or value.get("route") != "research-guide-v2"):
        raise ValueError("Expected an explicit research-guide-v2 bundle_approval.v4")
    data = GuideBundleApprovalV4.model_validate_json(raw)
    if not data.reviewer.strip() or not data.reviewed_at.strip():
        raise ValueError("Guide approval requires a named human reviewer and review time")
    receipt_path = _guide_reference(approval.parent, data.authoring_receipt.model_dump(mode="json"))
    receipt, files = _guide_evidence(bundle, receipt_path)
    if (files != data.files or _fingerprint(files) != data.content_sha256 or data.runtime_sha256 != receipt.runtime_sha256
            or data.runtime_profile != receipt.runtime_profile or data.expected_pages != receipt.expected_pages
            or data.required_internal_links != receipt.required_internal_links):
        raise ValueError("Guide approval differs from its qualified catalog/runtime")
    review_path = _guide_reference(approval.parent, data.editorial_review.model_dump(mode="json"))
    _check_guide_human_review(read_json(review_path), receipt_path=receipt_path, receipt=receipt)
    return data.model_dump(mode="json")


def approve_guide_bundle(review_package: Path, bundle: Path, *, reviewer: str, reviewed_sha256: str,
                         editorial_review: Path) -> Path:
    """Record only explicitly supplied human passes after complete machine checks."""
    if not reviewer.strip():
        raise ValueError("Provide the person who reviewed the exact guide catalog")
    review_package, bundle = review_package.resolve(), bundle.resolve()
    if review_package.is_relative_to(bundle):
        raise ValueError("Guide review records must be outside the bundle")
    receipt_path = review_package / "authoring-receipt.json"
    receipt, files = _guide_evidence(bundle, receipt_path)
    if reviewed_sha256 != _fingerprint(files):
        raise ValueError("Supplied human review fingerprint differs from the guide bundle")
    review_bytes = editorial_review.read_bytes()
    _check_guide_human_review(json.loads(review_bytes), receipt_path=receipt_path, receipt=receipt)
    out, retained = review_package / "bundle_approval.json", review_package / "editorial-review.json"
    if out.exists() or (retained.exists() and retained.read_bytes() != review_bytes):
        raise ValueError("The guide package already contains a different or completed human review")
    if not retained.exists():
        with retained.open("xb") as stream:
            stream.write(review_bytes)
    final_receipt, final_files = _guide_evidence(bundle, receipt_path)
    if final_receipt != receipt or final_files != files:
        raise ValueError("Guide source/catalog/runtime changed during approval")
    value = GuideBundleApprovalV4.model_validate_json(json.dumps({
        "files": files, "content_sha256": _fingerprint(files), "runtime_sha256": receipt.runtime_sha256,
        "runtime_profile": receipt.runtime_profile.model_dump(mode="json"),
        "expected_pages": receipt.expected_pages,
        "required_internal_links": [edge.model_dump(mode="json") for edge in receipt.required_internal_links],
        "authoring_receipt": {"path": receipt_path.name, "sha256": sha256(receipt_path.read_bytes()).hexdigest()},
        "editorial_review": {"path": retained.name, "sha256": sha256(review_bytes).hexdigest()},
        "reviewer": reviewer.strip(), "reviewed_at": datetime.now(UTC).isoformat()}))
    with out.open("xb") as stream:
        stream.write(json.dumps(value.model_dump(mode="json"), indent=2).encode("utf-8") + b"\n")
    return out


def _package_reference(parent: Path, reference: Any) -> Path:
    """Resolve a retained review file, never an absolute or escaping reference."""
    if not isinstance(reference, dict) or reference.keys() != {"path", "sha256"}:
        raise ValueError("Research approval requires an exact retained file reference")
    name = reference["path"]
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts):
        raise ValueError("Research approval file references must stay inside the review package")
    path = parent / name
    if not path.resolve().is_relative_to(parent.resolve()):
        raise ValueError("Research approval file reference escapes the review package")
    relative = path.relative_to(parent)
    if any((parent / Path(*relative.parts[:index])).is_symlink() for index in range(1, len(relative.parts) + 1)):
        raise ValueError("Research approval cannot follow symbolic links")
    if not path.is_file() or sha256(path.read_bytes()).hexdigest() != reference["sha256"]:
        raise ValueError("Retained research approval evidence changed or is missing")
    return path


def _research_evidence(bundle: Path, receipt_path: Path) -> tuple[dict[str, Any], dict[str, str]]:
    from pipeline.addon.authoring_receipt import verify_authoring_receipt

    if _bundle_route(bundle) != "research-preview":
        raise ValueError("Research approval requires an explicitly identified research bundle")
    receipt = verify_authoring_receipt(receipt_path).model_dump(mode="json")
    if (receipt["schema_version"] != "AuthoringReceipt.v1" or receipt["route"] != "research-preview"
            or receipt["complete"] is not True or receipt["issues"]):
        raise ValueError("Incomplete research preview cannot receive release approval")
    if "zone" not in receipt["expected_pages"].values():
        raise ValueError("Research release approval requires at least one zone page")
    reachable = {edge["instance_id"] for edge in receipt["required_internal_links"]}
    if {key for key, kind in receipt["expected_pages"].items() if kind == "instance"} - reachable:
        raise ValueError("A packaged research instance cannot be opened from the zone catalog")
    if bundle.resolve() != (receipt_path.parent / receipt["bundle_path"]).resolve():
        raise ValueError("Research approval bundle differs from its retained authoring receipt")
    files = bundle_files(bundle)
    if not files or _fingerprint(files) != receipt["bundle_sha256"]:
        raise ValueError("Research bundle bytes differ from their authoring receipt")
    if runtime_review_fingerprint(bundle) != receipt["runtime_sha256"]:
        raise ValueError("Research guide data or renderer differs from its authoring receipt")
    return receipt, files


def _check_research_human_review(review: Any, *, receipt_sha256: str, receipt: dict[str, Any]) -> None:
    if not isinstance(review, dict):
        raise ValueError("Research editorial review must be an object")
    pages = review.get("pages")
    if (review.get("bundle_sha256") != receipt["bundle_sha256"]
            or review.get("runtime_sha256") != receipt["runtime_sha256"]
            or review.get("authoring_receipt_sha256") != receipt_sha256
            or not isinstance(pages, dict) or set(pages) != set(receipt["expected_pages"])
            or any(not isinstance(row, dict) or any(row.get(check) != "pass" for check in _EDITORIAL_CHECKS)
                   for row in pages.values())):
        raise ValueError("Research editorial review must pass every expected page for these exact sources and display")


def verify_research_bundle_approval(bundle: Path, approval: Path) -> dict[str, Any]:
    """Verify human approval plus retained source closure, without model calls.

    Archived generation fingerprints remain provenance. The current renderer and
    every retained source/page/projection dependency must still match the review.
    """
    if approval.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("Bundle approval must be stored outside the reviewed bundle")
    data = read_json(approval)
    if (not isinstance(data, dict) or data.keys() != _RESEARCH_APPROVAL_FIELDS
            or data.get("schema_version") != "bundle_approval.v3" or data.get("route") != "research-preview"):
        raise ValueError("Expected an explicit research bundle_approval.v3 receipt")
    if (not isinstance(data["reviewer"], str) or not data["reviewer"].strip()
            or not isinstance(data["reviewed_at"], str) or not data["reviewed_at"].strip()):
        raise ValueError("Research bundle has no written human editorial approval")
    receipt_path = _package_reference(approval.parent, data["authoring_receipt"])
    receipt, files = _research_evidence(bundle, receipt_path)
    if (files != data["files"] or _fingerprint(files) != data["content_sha256"]
            or receipt["runtime_sha256"] != data["runtime_sha256"]
            or receipt["expected_pages"] != data["expected_pages"]
            or receipt["required_internal_links"] != data["required_internal_links"]):
        raise ValueError("Research approval contradicts its checked catalog or display")
    review_path = _package_reference(approval.parent, data["editorial_review"])
    _check_research_human_review(read_json(review_path), receipt_sha256=data["authoring_receipt"]["sha256"], receipt=receipt)
    return data


def approve_research_bundle(
    review_package: Path, bundle: Path, *, reviewer: str, reviewed_sha256: str, editorial_review: Path,
) -> Path:
    """Record an explicitly supplied human review in a new relocatable package.

    This never approves a generation run automatically or modifies its archive.
    The caller must supply the reviewed bundle fingerprint and every page's six
    human checks, bound to this package's exact original-source receipt.
    """
    if not reviewer.strip():
        raise ValueError("Provide the person who reviewed this exact research catalog")
    review_package, bundle = review_package.resolve(), bundle.resolve()
    if review_package.is_relative_to(bundle):
        raise ValueError("Research review records must stay outside the reviewed bundle")
    receipt_path = review_package / "authoring-receipt.json"
    receipt_reference = {"path": receipt_path.name, "sha256": sha256(receipt_path.read_bytes()).hexdigest()}
    _package_reference(review_package, receipt_reference)
    receipt, files = _research_evidence(bundle, receipt_path)
    if reviewed_sha256 != _fingerprint(files):
        raise ValueError("The supplied review fingerprint does not match this research bundle")
    review_bytes = editorial_review.read_bytes()
    review = json.loads(review_bytes.decode("utf-8"))
    _check_research_human_review(review, receipt_sha256=receipt_reference["sha256"], receipt=receipt)
    out, retained_review = review_package / "bundle_approval.json", review_package / "editorial-review.json"
    if out.exists():
        raise ValueError("This research review package already has a recorded approval")
    if retained_review.exists() and retained_review.read_bytes() != review_bytes:
        raise ValueError("The retained research editorial review already contains different bytes")
    if not retained_review.exists():
        retained_review.write_bytes(review_bytes)
    review_reference = {"path": retained_review.name, "sha256": sha256(review_bytes).hexdigest()}
    # Check source closure again before recording the release boundary; this is
    # independent of the installed generator's current implementation hashes.
    final_receipt, final_files = _research_evidence(bundle, _package_reference(review_package, receipt_reference))
    _package_reference(review_package, review_reference)
    if final_receipt != receipt or final_files != files:
        raise ValueError("Research source evidence or catalog changed during approval")
    write_json(out, {
        "schema_version": "bundle_approval.v3", "route": "research-preview", "files": files,
        "content_sha256": _fingerprint(files), "runtime_sha256": receipt["runtime_sha256"],
        "expected_pages": receipt["expected_pages"], "required_internal_links": receipt["required_internal_links"],
        "authoring_receipt": receipt_reference, "editorial_review": review_reference,
        "reviewer": reviewer.strip(), "reviewed_at": datetime.now(UTC).isoformat(),
    })
    return out


def approve_outline_bundle(
    context: RunContext,
    bundle: Path,
    *,
    reviewer: str,
    reviewed_sha256: str,
    editorial_review: Path,
) -> Path:
    if not reviewer.strip():
        raise ValueError("Provide the person who reviewed this exact catalog")
    if _bundle_route(bundle) != "outline-preview":
        raise ValueError("Outline approval cannot certify a research bundle")
    report = read_json(context.reports_dir / "outline_report.json")
    expected = expected_pages(context)
    if (
        report.get("schema_version") != "outline_report.v3"
        or report.get("complete") is not True
        or report.get("catalog_coherence") != "coherent"
        or "zone" not in expected.values()
        or report.get("expected") != expected
        or set(report.get("pages", {})) != set(expected)
    ):
        raise ValueError("Expected catalog lacks a complete outline verification report")
    snapshots = context.data_dir / "ingest" / "source_snapshots.json"
    if not snapshots.is_file():
        raise ValueError("The verified source snapshots are missing")
    with snapshots.open("rb") as capture:
        if file_digest(capture, "sha256").hexdigest() != report.get("source_snapshots_sha256"):
            raise ValueError("Source snapshots differ from those used for outline verification")
    files = bundle_files(bundle)
    actual_digest = _fingerprint(files)
    if actual_digest != reviewed_sha256:
        raise ValueError("The supplied review fingerprint does not match this bundle")
    runtime_sha256 = runtime_review_fingerprint(bundle)
    review = read_json(editorial_review)
    reviewed_pages = review.get("pages", {})
    checks = {"story_coverage", "grounding", "timeline", "spoiler_safety", "in_world_voice", "readability"}
    if (
        review.get("bundle_sha256") != actual_digest
        or review.get("runtime_sha256") != runtime_sha256
        or set(reviewed_pages) != set(expected)
        or any(
            not all(row.get(check) == "pass" for check in checks) for row in reviewed_pages.values()
        )
    ):
        raise ValueError(
            "Editorial review must pass coverage and player-facing checks for every expected page"
        )
    page_paths = {
        f"{'zones' if kind == 'zone' else 'instances'}/{key}.json": key
        for key, kind in expected.items()
    }
    actual = {name for name in files if name.startswith(("zones/", "instances/"))}
    if actual != set(page_paths):
        raise ValueError("Bundle page set differs from the expected catalog")
    expected_edges: set[tuple[str, str]] = set()
    for relative, page_id in page_paths.items():
        page_report = report["pages"][page_id]
        kind = expected[page_id]
        page = read_json(bundle / relative)
        if page_report.get("complete") is not True or page_report.get("kind") != kind:
            raise ValueError(f"Missing completed verification for {page_id}")
        verification = page_report.get("final_verification", {})
        if (
            verification.get("situation") != "supported"
            or verification.get("coherence") != "coherent"
            or verification.get("coverage") != "adequate"
        ):
            raise ValueError(f"Missing verified in-world situation, timeline, or essential story for {page_id}")
        if page.get(f"{kind}_id") != page_id or content_digest(page) != page_report.get(
            "draft_sha256"
        ):
            raise ValueError(f"Packaged page {page_id} differs from checked text")
        outline_path = context.data_dir / "outlines" / f"{page_id}.json"
        if content_digest(read_json(outline_path)) != page_report.get("outline_sha256"):
            raise ValueError(f"Outline for {page_id} differs from the reviewed input")
        if kind == "zone":
            for link in page.get("instance_links", []):
                if expected.get(link["id"]) == "instance":
                    expected_edges.add((page_id, link["id"]))
                elif not link.get("wiki_url"):
                    raise ValueError(f"Unresolved instance link on {page_id}")
    navigation = read_json(bundle / "nav" / "index.json")
    edges = [(edge["zone_id"], edge["instance_id"]) for edge in navigation]
    if len(edges) != len(expected_edges) or set(edges) != expected_edges:
        raise ValueError("Navigation differs from the checked page links")
    if {page_id for page_id, kind in expected.items() if kind == "instance"} - {
        target for _, target in edges
    }:
        raise ValueError("A packaged instance cannot be opened from the zone catalog")
    out = context.reports_dir / "bundle_approval.json"
    if out.exists():
        raise ValueError("This run already has a recorded approval")
    if bundle_files(bundle) != files or runtime_review_fingerprint(bundle) != runtime_sha256:
        raise ValueError("Bundle or renderer changed while approval was being checked")
    write_json(
        out,
        {
            "schema_version": "bundle_approval.v2",
            "files": files,
            "content_sha256": actual_digest,
            "runtime_sha256": runtime_sha256,
            "reviewer": reviewer.strip(),
            "reviewed_at": datetime.now(UTC).isoformat(),
            "editorial_review_sha256": content_digest(review),
        },
    )
    return out


def bundle_fingerprint(bundle: Path) -> str:
    return _fingerprint(bundle_files(bundle))
