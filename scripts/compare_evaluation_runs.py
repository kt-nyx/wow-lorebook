"""Compare saved run inputs, page coverage, and diagnostics without calling a model."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from pipeline.common.io import read_json

_MATRIX = Path(__file__).resolve().parents[1] / "evaluation" / "outline_matrix.json"
_CONTENT_KEYS = ("body", "section_blocks", "infobox", "quest_record", "parse_html")


def _json_if_present(path: Path) -> Any:
    return read_json(path) if path.is_file() else None


def _jsonl_rows(path: Path) -> Iterator[dict[str, Any]]:
    if path.is_file():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line)


def _digest_json(value: Any) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return sha256(body).hexdigest()


def _wiki_page(url: str) -> str:
    parts = urlsplit(url)
    page_path = unquote(parts.path).replace(" ", "_")
    return f"{parts.netloc.lower()}{page_path}"


def _captures(run: Path) -> dict[str, set[str]]:
    captures: dict[str, set[str]] = {}
    rows = _json_if_present(run / "data" / "ingest" / "source_snapshots.json") or []
    for row in rows:
        if not row.get("url"):
            continue
        page = _wiki_page(row["url"])
        content = {key: row.get(key) for key in ("revision_id", "auxiliary_role", *_CONTENT_KEYS)}
        captures.setdefault(page, set()).add(_digest_json(content))
    return captures


def _drafts(run: Path, expected: list[str]) -> dict[str, Any]:
    pages: dict[str, Any] = {}
    counts: Counter[str] = Counter()
    for kind, setup_key in (("zone", "currently"), ("instance", "overview")):
        for path in sorted((run / "data" / "drafts" / f"{kind}_page").glob("*.json")):
            row = read_json(path)
            page_id = row[f"{kind}_id"]
            counts[page_id] += 1
            pages[page_id] = {
                "kind": kind,
                "instance_type": row.get("instance_type"),
                "has_overview": bool(row.get("at_a_glance")),
                "has_setup": bool(row.get(setup_key)),
                "item_counts": {
                    key: len(row[key])
                    for key in (
                        "history_sections",
                        "major_questlines",
                        "location_cards",
                        "key_characters",
                        "major_factions",
                        "instance_links",
                    )
                    if isinstance(row.get(key), list)
                },
            }
    return {
        "pages": pages,
        "missing": sorted(set(expected) - pages.keys()),
        "unexpected": sorted(pages.keys() - set(expected)),
        "duplicate_ids": sorted(page_id for page_id, count in counts.items() if count > 1),
    }


def _discovery_summary(run: Path, capture_reports: Path) -> dict[str, Any]:
    discovery = run / "data" / "discovery"
    decisions = run / "data" / "decisions"
    locations = _json_if_present(decisions / "location_selection_decisions.json") or {}
    entities = _json_if_present(decisions / "entity_kind_decisions.json") or {}
    arcs = _json_if_present(discovery / "questline_arc_selection.json") or {}
    quest_cards = _json_if_present(discovery / "zone_questline_card_metadata.json") or {}
    traversal = _json_if_present(run / "data" / "ingest" / "traversal_report.json") or {}
    return {
        "classification_kinds": dict(Counter(row["kind"] for row in entities.get("decisions", []))),
        "location_decision_states": dict(
            Counter(row["state"] for row in locations.get("decisions", []))
        ),
        "quest_traversal_statuses": dict(
            Counter(
                row["status"] for row in traversal.get("entries", []) if row.get("role") == "quest"
            )
        ),
        "quest_records": sum(1 for _ in _jsonl_rows(discovery / "quest_records.jsonl")),
        "quest_card_metadata_rows": len(quest_cards.get("metadata", [])),
        "quest_arc_exclusion_reasons": dict(
            Counter(
                code for row in arcs.get("exclusions", []) for code in row.get("reason_codes", [])
            )
        ),
        "recorded_source_result_counts": dict(
            Counter(
                str(row.get("status", row.get("transport_failure", "unknown")))
                for row in _jsonl_rows(capture_reports / "sources.jsonl")
            )
        ),
    }


def _run_details(run: Path, expected: list[str], captures: dict[str, set[str]]) -> dict[str, Any]:
    manifest = run / "source_manifest.json"
    seeds = {_wiki_page(row["source_url"]) for row in _json_if_present(manifest) or []}
    capture_reports = run / "reports" / "request_capture"
    outline = _json_if_present(run / "reports" / "outline_report.json")
    legacy = _json_if_present(run / "reports" / "validate" / "validation_report.json")
    return {
        "run_id": run.name,
        "manifest_sha256": sha256(manifest.read_bytes()).hexdigest()
        if manifest.is_file()
        else None,
        "drafts": _drafts(run, expected),
        "captured_seed_pages": sorted(seeds.intersection(captures)),
        "captured_nonseed_pages": sorted(captures.keys() - seeds),
        "discovery": _discovery_summary(run, capture_reports),
        "configuration": _json_if_present(capture_reports / "run.json"),
        "requests": _json_if_present(capture_reports / "requests.json")
        or _json_if_present(run / "request-capture" / "requests.json"),
        "outline_complete": outline.get("complete") if outline else None,
        "legacy_validation_passed": legacy.get("passed") if legacy else None,
    }


def compare_runs(case: dict[str, Any], baseline: Path, candidate: Path) -> dict[str, Any]:
    baseline_captures = _captures(baseline)
    candidate_captures = _captures(candidate)
    before = _run_details(baseline, case["pages"], baseline_captures)
    after = _run_details(candidate, case["pages"], candidate_captures)
    new_nonseed = set(after["captured_nonseed_pages"]) - baseline_captures.keys()
    same_seeds = (
        before["manifest_sha256"] is not None
        and before["manifest_sha256"] == after["manifest_sha256"]
    )
    return {
        "case": case["id"],
        "group": case["group"],
        "expected_pages": case["pages"],
        "same_seed_manifest": same_seeds,
        "same_saved_capture_material": bool(baseline_captures)
        and baseline_captures == candidate_captures,
        "changed_shared_pages": sorted(
            page
            for page in baseline_captures.keys() & candidate_captures.keys()
            if baseline_captures[page] != candidate_captures[page]
        ),
        "baseline_only_captures": sorted(baseline_captures.keys() - candidate_captures.keys()),
        "candidate_only_captures": sorted(candidate_captures.keys() - baseline_captures.keys()),
        "newly_captured_nonseed_pages": sorted(new_nonseed),
        "baseline": before,
        "candidate": after,
        "review_note": (
            "Capture additions record retrieval. Assess discovery on the zone-only probe. "
            "Use the same independent source review on both drafts to judge selection and prose."
        ),
    }


def main() -> None:
    cases = {case["id"]: case for case in read_json(_MATRIX)["cases"]}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=cases)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    for run in (args.baseline, args.candidate):
        if not run.is_dir():
            parser.error(f"run directory does not exist: {run}")
    print(json.dumps(compare_runs(cases[args.case], args.baseline, args.candidate), indent=2))


if __name__ == "__main__":
    main()
