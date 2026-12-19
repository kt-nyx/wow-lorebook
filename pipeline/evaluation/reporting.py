"""Offline, create-only local reports with an explicit public text whitelist.

Public exports contain literal concealed text and aggregate enum statuses only.
Private exports are deliberately separate artifacts; nothing is fetched/rendered.
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from pipeline.evaluation.models import CollectionRecord, ReviewResult, ViewSnapshot, record_digest
from pipeline.evaluation.rubric import READER_DIMENSIONS, SOURCE_DIMENSIONS
from pipeline.evaluation.store import CaseStore, create_only

CRITERIA = set(READER_DIMENSIONS + SOURCE_DIMENSIONS)
STATES = {"pass", "fail", "not_evaluable", "not_applicable"}


def load_store(directory: str | Path, collection_id: str) -> tuple[CaseStore, CollectionRecord]:
    """Bootstrap through the collection, then restore its explicit archive roots."""
    collection = CaseStore(directory).get_collection(collection_id)
    return CaseStore(directory, archives=collection.archives), collection


def selected_results(
    store: CaseStore, collection: CollectionRecord, evaluation_id: str | None = None
) -> tuple[ReviewResult, ...]:
    """Select an exact evaluation's result IDs, never a best historical grade."""
    if evaluation_id is None:
        return tuple(item for item in store.list_results() if item.case_id in collection.case_ids)
    manifest_path = store._confined(
        "collection", f"evaluations/{evaluation_id}/evaluation-manifest.json"
    )
    manifest = json.loads(manifest_path.read_bytes())
    if manifest["binding"]["config"]["evaluation_id"] != evaluation_id:
        raise ValueError("Evaluation identity mismatch")
    expected = {
        manifest["run_id"] + "-" + record_digest(item)[:40] for item in manifest["binding"]["plan"]
    }
    return tuple(
        item
        for item in store.list_results()
        if item.result_id in expected and item.case_id in collection.case_ids
    )


def _public_view(view: ViewSnapshot) -> dict[str, str]:
    return {"faction": view.context.faction, "display_sha256": view.display_sha256}


def _grade_rows(
    results: tuple[ReviewResult, ...], views: tuple[ViewSnapshot, ...]
) -> list[dict[str, Any]]:
    rows = []
    for result in results:
        view = next(
            (
                view
                for view in views
                if view.public_export_allowed
                and (view.key, view.display_sha256, view.variant_id, view.origin)
                == (result.view_key, result.view_sha256, result.view_variant_id, result.view_origin)
            ),
            None,
        )
        source_only = result.role == "source_intent" and result.view_key is None
        if view is None and not source_only:
            continue
        criteria = []
        for item in (result.payload or {}).get("criteria", []) if view else []:
            if (
                isinstance(item, dict)
                and item.get("criterion") in CRITERIA
                and item.get("state") in STATES
            ):
                criteria.append({"criterion": item["criterion"], "state": item["state"]})
        rows.append(
            {
                "role": result.role,
                "execution": result.execution_status,
                "criteria": criteria,
                "grade_provenance": "new_development_assessment",
                **({"view": _public_view(view)} if view else {"scope": "source_only"}),
            }
        )
    return rows


def public_summary(
    store: CaseStore, collection: CollectionRecord, evaluation_id: str | None = None
) -> dict[str, Any]:
    results = selected_results(store, collection, evaluation_id)
    planned = None
    run_id = None
    if evaluation_id is not None:
        manifest = json.loads(
            store._confined(
                "collection", f"evaluations/{evaluation_id}/evaluation-manifest.json"
            ).read_bytes()
        )
        planned = manifest["binding"]["plan"]
        run_id = manifest["run_id"]
    rows = []
    public_execution_counts: Counter[str] = Counter()
    public_planned_roles = 0
    public_missing_roles = 0
    for index, case in enumerate(store.collection_cases(collection.collection_id), 1):
        if case is None:
            rows.append(
                {"row": index, "status": "case_unavailable", "new_assessments": [], "views": []}
            )
            continue
        assessments = tuple(
            result
            for result in results
            if result.case_id == case.case_id and result.case_sha256 == case.digest
        )
        grades = _grade_rows(assessments, case.views)
        public_execution_counts.update(grade["execution"] for grade in grades)
        if planned is not None:
            assert run_id is not None
            result_prefix = run_id + "-"
            existing = {result.result_id for result in assessments}
            for item in planned:
                if item["case_id"] != case.case_id:
                    continue
                view = next(
                    (
                        view
                        for view in case.views
                        if view.public_export_allowed
                        and item["view"] == f"{view.origin}/{view.variant_id}/{view.key}"
                    ),
                    None,
                )
                source_only = item["role"] == "source_intent" and item["view"] is None
                if view is None and not source_only:
                    continue
                public_planned_roles += 1
                if result_prefix + record_digest(item)[:40] in existing:
                    continue
                public_missing_roles += 1
                grades.append(
                    {
                        "role": item["role"],
                        "execution": "not_evaluated",
                        "criteria": [],
                        "grade_provenance": "new_development_assessment",
                        **({"view": _public_view(view)} if view else {"scope": "source_only"}),
                    }
                )
        # Case/view IDs, origins, source notes and raw error strings never enter
        # this object. Only exact matched concealed projections are eligible.
        rows.append(
            {
                "row": index,
                "status": "recorded",
                "classification": case.classification,
                "completion": case.completion.model_dump(mode="json", exclude={"schema_version"}),
                "legacy": {
                    "grade_provenance": "imported_legacy",
                    "status": case.completion.legacy_review,
                    "binding_statuses": [item.binding_status for item in case.legacy_results],
                },
                "new_assessments": grades,
                "new_grade_status": "present"
                if any(row["criteria"] for row in grades)
                else "absent",
                "views": [
                    {**_public_view(view), "text": view.markdown}
                    for view in case.views
                    if view.public_export_allowed
                ],
            }
        )
    return {
        "schema_version": "public_review_summary.v1",
        "planned_cases": len(collection.case_ids),
        "recorded_cases": sum(row["status"] == "recorded" for row in rows),
        "planned_roles": public_planned_roles if planned is not None else None,
        "missing_role_records": public_missing_roles if planned is not None else None,
        "new_execution_counts": dict(public_execution_counts),
        "publication_authority": "none",
        "rows": rows,
    }


def _literal(text: str) -> str:
    # A variable code fence prevents archived Markdown/HTML from becoming links,
    # images, raw HTML or a fence breakout in Markdown viewers.
    fence = "`" * (max((len(part) for part in re.findall(r"`+", text)), default=2) + 1)
    return f"{fence}text\n{text}\n{fence}\n"


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        f"<title>{html.escape(title)}</title><style>body{{font:16px system-ui;margin:2rem;max-width:100rem}}"
        "pre{white-space:pre-wrap;overflow-wrap:anywhere}table{border-collapse:collapse;width:100%}"
        "td,th{border:1px solid #888;padding:.5rem;vertical-align:top}td{width:50%}"
        "@media(prefers-color-scheme:dark){body{background:#17191c;color:#eee}}</style>"
        f"<body><h1>{html.escape(title)}</h1>{body}</body></html>"
    )


def write_report(
    store: CaseStore,
    collection: CollectionRecord,
    *,
    evaluation_id: str | None = None,
    private: bool = False,
) -> dict[str, str]:
    summary = public_summary(store, collection, evaluation_id)
    markdown = [
        "# Saved guide review\n",
        "Separate completion states and saved grades; this report grants no publication approval.\n",
        f"Planned pages: {summary['planned_cases']}; recorded pages: {summary['recorded_cases']}.\n",
    ]
    body = [
        f"<p>Planned pages: {summary['planned_cases']}; recorded pages: {summary['recorded_cases']}. "
        "Separate completion states; no publication approval.</p>"
    ]
    for row in summary["rows"]:
        heading = f"Page {row['row']}"
        statuses = {key: value for key, value in row.items() if key not in {"row", "views"}}
        literal = json.dumps(statuses, ensure_ascii=False, indent=2)
        markdown += [f"\n## {heading}\n", _literal(literal)]
        body += [f"<h2>{heading}</h2><pre>{html.escape(literal)}</pre>"]
        for view in row["views"]:
            markdown += [
                f"\n### Concealed view ({view['faction']})\n",
                f"Display SHA256: {view['display_sha256']}\n",
                _literal(view["text"]),
            ]
            body += [
                f"<h3>Concealed view ({html.escape(view['faction'])})</h3>"
                f"<p>Display SHA256: <code>{view['display_sha256']}</code></p>"
                f"<pre>{html.escape(view['text'])}</pre>"
            ]
    fingerprint = record_digest(summary)[:20]
    base = store._confined("collection", f"reports/public/review-{fingerprint}")
    outputs = {"markdown": str(base.with_suffix(".md")), "html": str(base.with_suffix(".html"))}
    create_only(Path(outputs["markdown"]), "\n".join(markdown).encode())
    create_only(Path(outputs["html"]), _page("Saved guide review", "".join(body)).encode())
    if private:
        # Explicit selection produces separately named restricted detail files.
        detail = {
            "schema_version": "restricted_review_report.v1",
            "collection": collection.model_dump(mode="json"),
            "cases": [
                case.model_dump(mode="json") if case else None
                for case in store.collection_cases(collection.collection_id)
            ],
            "results": [
                item.model_dump(mode="json")
                for item in selected_results(store, collection, evaluation_id)
            ],
            "annotations": [
                item.model_dump(mode="json")
                for item in store.list_annotations()
                if item.case_id in collection.case_ids
            ],
        }
        private_base = store._confined(
            "collection", f"reports/restricted/private-review-{record_digest(detail)[:20]}"
        )
        text = json.dumps(detail, ensure_ascii=False, indent=2)
        outputs["private_markdown"] = str(private_base.with_suffix(".md"))
        outputs["private_html"] = str(private_base.with_suffix(".html"))
        create_only(
            Path(outputs["private_markdown"]),
            ("# Restricted source-aware review\n\n" + _literal(text)).encode(),
        )
        create_only(
            Path(outputs["private_html"]),
            _page("Restricted source-aware review", f"<pre>{html.escape(text)}</pre>").encode(),
        )
    return outputs
