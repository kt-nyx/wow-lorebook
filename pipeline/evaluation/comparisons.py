"""Deterministic offline blind text comparison; identity mapping stays private."""

from __future__ import annotations

import difflib
import html
import json
import random
from typing import Any

from pipeline.evaluation.models import CaseRecord, ViewSnapshot, record_digest
from pipeline.evaluation.reporting import _literal, _page
from pipeline.evaluation.store import CaseStore, create_only


def select_view(case: CaseRecord, selector: str) -> ViewSnapshot:
    matches = [
        view
        for view in case.views
        if selector in {view.key, f"{view.origin}/{view.variant_id}/{view.key}"}
    ]
    if len(matches) != 1:
        raise ValueError("Select one exact view using origin/variant/key")
    if not matches[0].public_export_allowed:
        raise ValueError("Offline public comparison requires matched concealed views")
    return matches[0]


def write_comparison(
    store: CaseStore,
    left: CaseRecord,
    right: CaseRecord,
    left_selector: str,
    right_selector: str,
    *,
    seed: int = 0,
) -> dict[str, Any]:
    views = [select_view(left, left_selector), select_view(right, right_selector)]
    order = [0, 1]
    random.Random(seed).shuffle(order)
    cases = [left, right]
    mapping = {
        label: {
            "case_id": cases[index].case_id,
            "case_sha256": cases[index].digest,
            "view_sha256": views[index].display_sha256,
            "markdown_sha256": views[index].markdown_sha256,
            "selector": f"{views[index].origin}/{views[index].variant_id}/{views[index].key}",
        }
        for label, index in zip(("A", "B"), order, strict=True)
    }
    private = {
        "schema_version": "blind_text_comparison.v1",
        "seed": seed,
        "mapping": mapping,
        "interpretation": "Descriptive text comparison; changed sources/settings/judges do not establish causal improvement.",
        "source_binding_equal": left.evidence == right.evidence,
        "route_equal": left.route == right.route,
    }
    identity = record_digest(private)[:24]
    a, b = (views[index].markdown for index in order)
    # Public bytes include only the A/B labels, visible text and a literal diff.
    # No origin in title, hidden HTML, comments, attributes or footer.
    diff = "\n".join(
        difflib.unified_diff(a.splitlines(), b.splitlines(), fromfile="A", tofile="B", lineterm="")
    )
    markdown = (
        "# A / B\n\n## A\n"
        + _literal(a)
        + "\n## B\n"
        + _literal(b)
        + "\n## Text differences\n"
        + _literal(diff)
    )
    body = (
        "<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody><tr>"
        f"<td><pre>{html.escape(a)}</pre></td><td><pre>{html.escape(b)}</pre></td>"
        f"</tr></tbody></table><h2>Text differences</h2><pre>{html.escape(diff)}</pre>"
    )
    paths = {
        "markdown": store._confined("collection", f"comparisons/public/pair-{identity}.md"),
        "html": store._confined("collection", f"comparisons/public/pair-{identity}.html"),
        "private_mapping": store._confined(
            "collection", f"comparisons/restricted/pair-{identity}.json"
        ),
    }
    for key, content in (
        ("markdown", markdown),
        ("html", _page("A / B", body)),
        ("private_mapping", json.dumps(private, ensure_ascii=False, sort_keys=True, indent=2)),
    ):
        create_only(paths[key], content.encode())
    return {"status": "written", "paths": {key: str(value) for key, value in paths.items()}}
