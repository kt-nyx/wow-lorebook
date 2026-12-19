"""Build addon-ingestible data bundle from generated drafts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.common.io import read_json, write_json
from pipeline.common.run_context import RunContext, append_trace_event
from pipeline.glossary.run_terms import load_run_terms, run_terms_metadata_map


def _load_json(path: Path) -> Any:
    return read_json(path)


# Prose fields that may be null when live synthesis failed (recorded in the page's field_status).
_NULLABLE_PROSE_FIELDS = ("at_a_glance", "currently", "overview")


def _omit_failed_prose_fields(payload: Any) -> Any:
    """Drop null prose fields so the addon renders nothing for a failed section.

    The draft failure contract emits ``null`` + a ``field_status`` reason for a field whose live
    synthesis failed; the addon must omit that section entirely — never render placeholder text.
    ``field_status`` stays in the payload for auditability.
    """
    if not isinstance(payload, dict):
        return payload
    return {
        key: value
        for key, value in payload.items()
        if not (key in _NULLABLE_PROSE_FIELDS and value is None)
    }


def _load_glossary_term_metadata(context: RunContext) -> dict[str, dict[str, Any]]:
    metadata = run_terms_metadata_map(load_run_terms(context))
    if metadata:
        return metadata
    # No run-derived terms exist for this run: glossary refs ship metadata-less
    # (no static dictionary fallback — Slice 11). Record the degraded path.
    append_trace_event(
        context,
        stage_name="addon_bundle",
        attempt=1,
        status="degraded",
        details={
            "glossary": "metadata_less_refs",
            "reason": "run_terms_empty",
        },
    )
    return {}


def _metadata_for_ref(
    ref: dict[str, Any],
    *,
    metadata: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    term_id = str(ref.get("term_id", "")).strip()
    if not term_id:
        return {}
    base = dict(metadata.get(term_id, {"term_id": term_id}))
    label = str(ref.get("label", "")).strip()
    wiki_url = str(ref.get("wiki_url", "")).strip()
    if label:
        base["label"] = label
    if wiki_url:
        base["wiki_url"] = wiki_url
    base.setdefault("term_id", term_id)
    return base


def build_addon_bundle(context: RunContext, *, output_root: Path | None = None,
                       checked_drafts: list[Path] | None = None) -> Path:
    output_root = output_root or context.root_dir / "build" / "lua"
    zones_dir = output_root / "zones"
    instances_dir = output_root / "instances"
    lookup_dir = output_root / "lookup"
    nav_dir = output_root / "nav"
    for directory in (zones_dir, instances_dir, lookup_dir, nav_dir):
        directory.mkdir(parents=True, exist_ok=True)

    draft_root = context.data_dir / "drafts"
    if checked_drafts is None:
        zone_pages = sorted((draft_root / "zone_page").glob("*.json"))
        instance_pages = sorted((draft_root / "instance_page").glob("*.json"))
        packaged_instances = None
    else:
        zone_pages = sorted(path for path in checked_drafts if path.parent.name == "zone_page")
        instance_pages = sorted(path for path in checked_drafts if path.parent.name == "instance_page")
        packaged_instances = {path.stem for path in instance_pages}
    location_cards: dict[str, dict[str, Any]] = {}
    glossary_refs: dict[str, dict[str, Any]] = {}
    glossary_term_metadata = _load_glossary_term_metadata(context)
    nav_edges: list[dict[str, str]] = []

    for zone_path in zone_pages:
        payload = _omit_failed_prose_fields(_load_json(zone_path))
        zone_id = str(payload.get("zone_id", zone_path.stem))
        write_json((zones_dir / f"{zone_id}.json"), payload)
        for location in payload.get("location_cards", []):
            if not isinstance(location, dict):
                continue
            location_id = str(location.get("id", "")).strip()
            if location_id:
                location_cards[location_id] = location
        for instance in payload.get("instance_links", []):
            if not isinstance(instance, dict):
                continue
            instance_id = str(instance.get("id", "")).strip()
            if packaged_instances is not None and instance_id not in packaged_instances:
                continue
            nav_edges.append(
                {
                    "zone_id": zone_id,
                    "instance_id": instance_id,
                }
            )
        for ref in payload.get("glossary_refs", []):
            if not isinstance(ref, dict):
                continue
            term_id = str(ref.get("term_id", "")).strip()
            if term_id:
                glossary_refs[term_id] = _metadata_for_ref(
                    ref,
                    metadata=glossary_term_metadata,
                )

    for instance_path in instance_pages:
        payload = _omit_failed_prose_fields(_load_json(instance_path))
        instance_id = str(payload.get("instance_id", instance_path.stem))
        write_json((instances_dir / f"{instance_id}.json"), payload)
        for ref in payload.get("glossary_refs", []):
            if not isinstance(ref, dict):
                continue
            term_id = str(ref.get("term_id", "")).strip()
            if term_id:
                glossary_refs[term_id] = _metadata_for_ref(
                    ref,
                    metadata=glossary_term_metadata,
                )

    write_json((lookup_dir / "location_cards.json"), location_cards)
    write_json((lookup_dir / "glossary_refs.json"), glossary_refs)
    write_json((lookup_dir / "glossary_terms.json"), glossary_refs)
    write_json((nav_dir / "index.json"), nav_edges)

    manifest = {
        "schema_version": "v1",
        "zone_count": len(zone_pages),
        "instance_count": len(instance_pages),
        "location_card_count": len(location_cards),
        "glossary_ref_count": len(glossary_refs),
    }
    write_json((output_root / "manifest.json"), manifest)
    validation_report = {"passed": False, "issues": ["validate_report_missing"]}
    validate_report_path = context.reports_dir / "validate" / "validation_report.json"
    if checked_drafts is not None:
        validation_report = {"status": "preview", "release_certified": False}
    elif validate_report_path.exists():
        loaded_report = _load_json(validate_report_path)
        if isinstance(loaded_report, dict):
            if loaded_report.get("release_certified") is True:
                loaded_report["release_certified"] = False
            validation_report = loaded_report
    write_json((output_root / "validation_report.json"), validation_report)
    return output_root
