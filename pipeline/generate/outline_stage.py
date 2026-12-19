"""Produce preview pages from one shared outline per expected guide subject."""

from __future__ import annotations

from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from typing import Any

from pipeline.aag.retirement import reject_legacy_aag_generation
from pipeline.addon.build_bundle import build_addon_bundle
from pipeline.addon.package_runtime import project_page
from pipeline.ai.config import load_ai_settings
from pipeline.common.io import read_json, write_json
from pipeline.common.page_catalog import expected_page_types
from pipeline.common.run_context import RunContext, write_stage_manifest
from pipeline.contracts.models import InstancePage, ZonePage
from pipeline.generate.outline_authoring import (
    Author,
    build_outline,
    displayed_context,
    game_language,
    model_author,
    prompt_fingerprints,
    review_note_timing,
    verify_displayed_page,
    verify_linked_pages,
    verify_outline,
    visible_title,
    write_outline,
)
from pipeline.generate.outline_inputs import OutlineInputs, collect_inputs
from pipeline.generate.page_outline import (
    CatalogVerdict,
    FinalPageVerdict,
    PageOutline,
    PageVerdicts,
    WrittenItem,
)
from pipeline.generate.saved_evidence import SavedEvidence, content_digest
from pipeline.ingest.snapshots import load_source_snapshots

_SECTION_ARRAYS = {
    "activity": "story_activities",
    "history": "history_sections",
    "location": "location_cards",
    "faction": "major_factions",
    "character": "key_characters",
    "instance": "instance_links",
    "quest": "major_questlines",
}


def expected_pages(context: RunContext) -> dict[str, str]:
    """Compatibility entry point for the historical outline page-set contract."""
    return expected_page_types(read_json(context.root_dir / "source_manifest.json"))


def _reviewed_ids(verdicts: PageVerdicts) -> set[str]:
    ids = [item.id for item in verdicts.items]
    return {
        item.id
        for item in verdicts.items
        if ids.count(item.id) == 1
        and item.support == "supported"
        and item.scope == "applicable"
        and item.disclosure == "safe"
        and item.voice == "in_world"
    }


def _render(
    outline: PageOutline,
    inputs: OutlineInputs,
    verified: dict[str, WrittenItem],
    excluded_links: set[str],
) -> tuple[dict[str, Any], dict[str, str]]:
    snap = inputs.root.snapshot
    is_zone = outline.page_type == "zone"
    setup_key = "currently" if is_zone else "overview"
    fact_header = "at_a_glance" if is_zone else "identity_header"
    fact_setup = "currently" if is_zone else "story_context"
    provenance: dict[str, Any] = {}
    payload: dict[str, Any] = {
        f"{outline.page_type}_id": outline.page_id,
        "name": snap["name"],
        "wiki_url": inputs.root.url,
        "expansion_context": "retail",
        "provenance": provenance,
        "field_status": {},
    }
    box = snap.get("infobox", {})
    if is_zone:
        payload["parent_continent"] = str(box.get("Location") or "Unknown")
    else:
        instance_type = str(box.get("Type", "")).strip().lower()
        if instance_type not in {"raid", "dungeon"}:
            raise ValueError("Captured infobox does not establish a supported instance type")
        payload["instance_type"] = instance_type
        payload["parent_zone_id"] = snap["parent_zone_id"]

    source_entries = {}
    display_items: dict[str, str] = {}
    for item in outline.selection.items:
        draft = verified.get(item.id)
        if not draft or (item.section == "instance" and item.target in excluded_links):
            continue
        pointers = [outline.evidence[alias].model_dump() for alias in dict.fromkeys(draft.evidence)]
        for alias in draft.evidence:
            ref = outline.evidence[alias]
            source_entries[ref.source_id] = {
                "source_id": ref.source_id,
                "revision_id": ref.revision_id,
                "url": inputs.sources[alias.split("-", 1)[0]].url,
            }
        if array := _SECTION_ARRAYS.get(item.section):
            display_items[f"{array}.{len(payload.get(array, []))}"] = item.id
        if item.section == "at_a_glance":
            display_items["at_a_glance"] = item.id
            payload["at_a_glance"] = draft.text
            provenance[fact_header] = pointers
        elif item.section == "setup":
            display_items[setup_key] = item.id
            payload[setup_key] = draft.text
            provenance[fact_setup] = pointers
        elif item.section == "activity":
            payload.setdefault("story_activities", []).append(
                {"text": draft.text, "source_refs": pointers}
            )
        elif item.section == "history":
            payload.setdefault("history_sections", []).append(
                {
                    "heading": visible_title(item, outline) or "Background",
                    "body": draft.text,
                    "source_refs": pointers,
                }
            )
        elif item.target:
            target = outline.targets[item.target]
            card = {"id": item.target, "name": target["name"], "summary": draft.text}
            if item.section == "location":
                payload.setdefault("location_cards", []).append(
                    {
                        **card,
                        "wiki_url": target["url"],
                        "location_type": "major_location",
                        "zone_id": outline.page_id,
                        "significance_tag": "story",
                        "provenance": pointers,
                    }
                )
            elif item.section == "faction":
                payload.setdefault("major_factions", []).append({**card, "wiki_url": target["url"]})
                provenance.setdefault("major_factions", {})[item.target] = pointers
            elif item.section == "character":
                payload.setdefault("key_characters", []).append({**card, "wiki_ref": target["url"]})
                provenance.setdefault("key_characters", {})[item.target] = pointers
            elif item.section == "instance":
                payload.setdefault("instance_links", []).append({**card, "wiki_url": target["url"]})
                provenance.setdefault("instances", {})[item.target] = pointers
            elif item.section == "quest":
                faction = (
                    target["faction"] if target["faction"] in {"alliance", "horde"} else "shared"
                )
                payload.setdefault("major_questlines", []).append(
                    {
                        "id": item.target,
                        "title": visible_title(item, outline),
                        "faction": faction,
                        "cta_hook": draft.text,
                        "start_anchor": target["name"],
                        "chain_refs": target.get("chain_refs") or [target["anchor_ref"]],
                        "include_decision": "include",
                        "wiki_refs": [target["url"]],
                    }
                )
                provenance.setdefault(f"major_questlines_{faction}", {})[item.target] = pointers

    for key in ("at_a_glance", setup_key):
        payload["field_status"][key] = "ok" if key in payload else "no_evidence"
    if is_zone:
        _preserve_reviewable_links(inputs, payload, source_entries, excluded_links=excluded_links)
    payload["sources"] = list(source_entries.values())
    page = ZonePage.model_validate(payload) if is_zone else InstancePage.model_validate(payload)
    output = page.model_dump(mode="json")
    return {key: value for key, value in output.items() if value is not None}, display_items


def _preserve_reviewable_links(
    inputs: OutlineInputs,
    payload: dict[str, Any],
    sources: dict[str, Any],
    *,
    excluded_links: set[str] | None = None,
) -> None:
    """Keep navigation backed by article structure independently of its optional lore prose."""
    links = payload.setdefault("instance_links", [])
    existing = {link["id"] for link in links} | (excluded_links or set())
    for key, target in inputs.targets.items():
        if (
            target["section"] != "instance"
            or key in existing
            or not target.get("instance_type")
            or game_language(target["name"])
        ):
            continue
        refs = list(target.get("listed_anchors", []))
        if not refs and target.get("direct_anchors") and target.get("location_anchor"):
            refs = [target["direct_anchors"][0], target["location_anchor"]]
        if not refs:
            continue
        links.append({"id": key, "name": target["name"], "wiki_url": target["url"]})
        pointers = []
        for alias in refs:
            source = inputs.sources[alias]
            pointer = source.pointer
            sources[pointer.source_id] = {
                "source_id": pointer.source_id,
                "revision_id": pointer.revision_id,
                "url": source.url,
            }
            pointers.append(pointer.model_dump())
        payload["provenance"].setdefault("instances", {})[key] = pointers


def _display_field_exists(projected: dict[str, Any], path: list[str]) -> bool:
    value: Any = projected
    for part in path:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif (
            isinstance(value, list) and part.isascii() and part.isdigit() and int(part) < len(value)
        ):
            value = value[int(part)]
        else:
            return False
    return isinstance(value, (str, dict))


def _projection_rejections(
    verdict: FinalPageVerdict,
    output: dict[str, Any],
    projected: dict[str, Any],
    display_items: dict[str, str],
) -> tuple[set[str], set[str], set[str]]:
    """Translate concrete display findings into stable unit and navigation IDs."""
    units: set[str] = set()
    links: set[str] = set()
    fixed_labels: set[str] = set()
    for issue in verdict.issues:
        path = issue.path.split(".")
        if not _display_field_exists(projected, path):
            # A missing field is a coverage issue. It cannot make existing text unsafe.
            continue
        if path[0] in {"name", "wiki_url", "instance_type"}:
            raise ValueError(f"Page identity failed the display safety review: {issue.path}")
        root = ".".join(path[:2]) if path[0] in _SECTION_ARRAYS.values() else path[0]
        if root in display_items:
            unit = display_items[root]
            units.add(unit)
            if len(path) > 1 and path[-1] in {
                "heading",
                "title",
                "name",
                "faction",
                "wiki_url",
                "target_id",
            }:
                fixed_labels.add(unit)
        if path[0] == "instance_links" and path[2:] != ["summary"]:
            links.add(output["instance_links"][int(path[1])]["id"])
    if not (units or links) and (
        verdict.coherence == "conflict" or verdict.situation == "conflict"
    ):
        # A safety finding without a usable location cannot certify an affected subset.
        units.update(display_items.values())
        links.update(link["id"] for link in output.get("instance_links", []))
        fixed_labels.update(units)
    return units, links, units - fixed_labels


def _author_page(
    context: RunContext,
    store: SavedEvidence,
    inputs: OutlineInputs,
    author: Author,
    judge: Author,
    expected_instances: set[str],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    outline = build_outline(inputs, author, scope_author=judge)
    review_note_timing(outline, inputs, store, judge)
    directory = context.stage_dir("outlines")
    write_json(directory / f"{outline.page_id}.json", outline.model_dump(mode="json"))
    written = write_outline(outline, inputs, store, author)
    verdicts = verify_outline(outline, written, inputs, store, judge)
    accepted = _reviewed_ids(verdicts)
    initial = {
        "written": {key: item.model_dump() for key, item in written.items()},
        "verification": verdicts.model_dump(),
    }
    realized_by_draft = {
        written[item.id].model_dump_json(): set(item.realized_claim_ids)
        for item in verdicts.items
        if item.id in accepted
    }
    repair_attempts: set[str] = set()

    def repair(ids: set[str], reason: str) -> dict[str, WrittenItem]:
        if not ids:
            return {}
        repair_attempts.update(ids)
        try:
            repaired = write_outline(
                outline,
                inputs,
                store,
                author,
                feedback={key: {"reason": reason} for key in sorted(ids)},
            )
            repaired = {key: item for key, item in repaired.items() if key in ids}
            if not repaired:
                return {}
            repair_verdicts = verify_outline(outline, repaired, inputs, store, judge)
            verdicts.items = [
                item for item in verdicts.items if item.id not in repaired
            ] + repair_verdicts.items
            verified = _reviewed_ids(repair_verdicts)
            for item in repair_verdicts.items:
                if item.id in verified:
                    realized_by_draft.setdefault(
                        repaired[item.id].model_dump_json(), set(item.realized_claim_ids)
                    )
            written.update(repaired)
            return {key: item for key, item in repaired.items() if key in verified}
        except (RuntimeError, ValueError, KeyError) as exc:
            verdicts.reason = f"Repair unavailable: {exc}"[:600]
            return {}

    visible = {key: item for key, item in written.items() if key in accepted}
    visible.update(
        repair({item.id for item in outline.selection.items} - accepted, "Unit review failed.")
    )
    excluded_links: set[str] = set()
    projection_reviews = []
    for attempt in range(3):
        output, display_items = _render(outline, inputs, visible, excluded_links)
        projected = project_page(output, outline.page_id, instance_targets=expected_instances)
        if not display_items and not projected.get("instance_links"):
            final_verdicts = FinalPageVerdict(
                reason="No reviewed prose or navigation is available."
            )
            break
        try:
            final_verdicts = verify_displayed_page(
                outline, inputs, store, projected, visible, judge, display_items=display_items
            )
        except (RuntimeError, ValueError, KeyError) as exc:
            final_verdicts = FinalPageVerdict(reason=f"Final review unavailable: {exc}")
            # Unit checks cover authored links. Labels added without an authored unit need this review.
            excluded_links.update(
                row["id"]
                for index, row in enumerate(output.get("instance_links", []))
                if f"instance_links.{index}" not in display_items
            )
            output, display_items = _render(outline, inputs, visible, excluded_links)
            projected = project_page(output, outline.page_id, instance_targets=expected_instances)
            break
        projection_reviews.append(final_verdicts.model_dump())
        units, links, retryable = _projection_rejections(
            final_verdicts, output, projected, display_items
        )
        retry_ids = retryable | {
            claim.item_id
            for key in final_verdicts.missing_claim_ids
            if (claim := outline.claims.get(key)) is not None and claim.required
        }
        previously_visible = visible.copy()
        for key in units:
            visible.pop(key, None)
        excluded_links.update(links)
        if attempt == 0:
            visible.update(
                {
                    key: item
                    for key, item in repair(
                        retry_ids - repair_attempts, "Display review failed."
                    ).items()
                    if key not in previously_visible or item.text != previously_visible[key].text
                }
            )
        if visible == previously_visible and not links:
            break
    else:
        output, display_items = _render(outline, inputs, visible, excluded_links)
        projected = project_page(output, outline.page_id, instance_targets=expected_instances)
        final_verdicts = FinalPageVerdict(
            reason="Display review found more issues after the bounded repairs."
        )
    required = {"at_a_glance", "currently" if outline.page_type == "zone" else "overview"}
    missing = sorted(key for key in required if output["field_status"].get(key) != "ok")
    missing_story = [
        item.id for item in outline.selection.items if item.essential and item.id not in visible
    ]
    missing_story.extend(
        gap for gap in outline.selection.gaps if gap.startswith("Essential unit excluded")
    )
    displayed_ids = set(display_items.values())
    realized = {
        claim_id
        for unit_id in displayed_ids
        for claim_id in realized_by_draft.get(visible[unit_id].model_dump_json(), set())
    }
    required_claims = {
        claim_id
        for claim_id, claim in outline.claims.items()
        if claim.required and claim.disposition == "approved"
    }
    missing_claims = sorted((required_claims - realized) | set(final_verdicts.missing_claim_ids))
    report = {
        "kind": outline.page_type,
        "complete": (
            not missing
            and not missing_story
            and not final_verdicts.issues
            and not missing_claims
            and final_verdicts.coherence == "coherent"
            and final_verdicts.situation == "supported"
            and final_verdicts.coverage == "adequate"
        ),
        "outline_sha256": content_digest(outline.model_dump(mode="json")),
        "draft_sha256": content_digest(output),
        "missing_fields": missing,
        "missing_essential_units": missing_story,
        "missing_essential_claims": missing_claims,
        "realized_claim_ids": sorted(realized),
        "omissions": outline.selection.gaps,
        "first_pass": initial,
        "written": {key: item.model_dump() for key, item in written.items()},
        "verification": verdicts.model_dump(),
        "final_verification": final_verdicts.model_dump(),
        "projection_reviews": projection_reviews,
        "excluded_display_links": sorted(excluded_links),
        "verified_item_ids": sorted(displayed_ids),
    }
    return output, report, {**displayed_context(outline, store), "projected_guide": projected}


def _review_catalog(
    projected: dict[str, dict[str, Any]], expected: dict[str, str], judge: Author
) -> tuple[str, list[dict[str, Any]]]:
    reviews = []
    reached = set()
    for page_id, page in projected.items():
        for link in page["projected_guide"].get("instance_links", []):
            target = link.get("target_id")
            if target not in projected:
                continue
            reached.add(target)
            try:
                verdict = verify_linked_pages(page, projected[target], judge)
            except (RuntimeError, ValueError, KeyError) as exc:
                verdict = CatalogVerdict(reason=f"Linked review unavailable: {exc}")
            reviews.append({"zone": page_id, "instance": target, **verdict.model_dump()})
    instances = {key for key, kind in expected.items() if kind == "instance"}
    for target in sorted(instances - reached):
        reviews.append(
            {
                "instance": target,
                "coherence": "unverified",
                "reason": "No reviewed zone link reaches this instance.",
            }
        )
    statuses = {review["coherence"] for review in reviews}
    if "conflict" in statuses:
        return "conflict", reviews
    if "unverified" in statuses or projected.keys() != expected.keys():
        return "unverified", reviews
    return "coherent", reviews


def run_outline_stage(
    context: RunContext,
    *,
    author: Author | None = None,
    judge: Author | None = None,
    judge_model: str | None = None,
) -> list[Path]:
    # Refuse before binding a Codex session or reading source/run state. Historical
    # rendering and receipt verification below remain available without inference.
    reject_legacy_aag_generation()
    snapshot_path = context.data_dir / "ingest" / "source_snapshots.json"
    store = SavedEvidence(load_source_snapshots(snapshot_path))
    expected = expected_pages(context)
    configured_model = load_ai_settings().model if author is None or judge is None else None
    with snapshot_path.open("rb") as stream:
        source_sha256 = file_digest(stream, "sha256").hexdigest()
    author = author or model_author()
    judge = judge or model_author(judge_model)
    drafts: list[Path] = []
    outcomes: dict[str, Any] = {}
    projected: dict[str, dict[str, Any]] = {}
    instances = {key for key, kind in expected.items() if kind == "instance"}
    for page_id, kind in expected.items():
        primary = next(
            (
                capture
                for capture in store.captures
                if capture.snapshot.get("entity_id") == page_id
                and not capture.snapshot.get("auxiliary_role")
            ),
            None,
        )
        if primary is None:
            outcomes[page_id] = {"complete": False, "error": "Missing primary capture"}
            continue
        try:
            payload, report, display = _author_page(
                context, store, collect_inputs(context, store, primary), author, judge, instances
            )
        except (RuntimeError, ValueError, KeyError) as exc:
            outcomes[page_id] = {"complete": False, "error": str(exc)}
            continue
        directory = context.stage_dir("drafts") / f"{kind}_page"
        directory.mkdir(exist_ok=True)
        draft = directory / f"{page_id}.json"
        write_json(draft, payload)
        drafts.append(draft)
        outcomes[page_id] = report
        projected[page_id] = display
    catalog_coherence, link_reviews = _review_catalog(projected, expected, judge)
    report_path = context.reports_dir / "outline_report.json"
    write_json(
        report_path,
        {
            "schema_version": "outline_report.v3",
            "expected": expected,
            "pages": outcomes,
            "complete": catalog_coherence == "coherent"
            and all(row["complete"] for row in outcomes.values()),
            "catalog_coherence": catalog_coherence,
            "linked_page_reviews": link_reviews,
            "source_snapshots_sha256": source_sha256,
            "prompt_sha256": prompt_fingerprints(),
            "author_model": configured_model,
            "judge_model": judge_model or configured_model,
        },
    )
    write_stage_manifest(
        context,
        "outline",
        status="ok" if drafts else "failed",
        inputs=[str(snapshot_path)],
        outputs=[str(report_path), *(str(path) for path in drafts)],
    )
    return drafts


def bundle_outline_preview(context: RunContext, drafts: list[Path]) -> Path:
    build = context.root_dir / "build"
    build.mkdir(exist_ok=True)
    destination = build / "outline-preview"
    if destination.exists():
        raise ValueError("An outline preview already exists for this run; use a fresh run ID")
    with TemporaryDirectory(dir=build) as staging:
        completed = build_addon_bundle(
            context, output_root=Path(staging) / "bundle", checked_drafts=drafts
        )
        # On Windows the newly written directory can stay locked briefly during scanning.
        for attempt in range(4):
            try:
                completed.rename(destination)
                break
            except PermissionError:
                if destination.exists() or attempt == 3:
                    raise
                sleep(0.2 * (attempt + 1))
    return destination
