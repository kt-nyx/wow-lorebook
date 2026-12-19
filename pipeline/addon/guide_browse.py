"""Standalone human inspection copies, separate from canonical review and release.

Only already validated public pages are projected. Relative file navigation is
an export convenience; it does not requalify sources, reviews or approval.
"""

from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from pipeline.addon.guide_v2 import (
    GuideInput,
    GuidePage,
    _markdown_text,
    format_guide,
    validate_guide,
)
from pipeline.contracts.guide_v2 import ViewContext, ZoneGuideV2

_FACTIONS = ("Alliance", "Horde", "unknown")
_NOTICE = "Human inspection copy. Source qualification, content approval and release eligibility are not assessed here."


def _outside(output: Path, roots: list[Path]) -> None:
    for root in roots:
        resolved = root.resolve()
        if output.is_relative_to(resolved) or resolved.is_relative_to(output):
            raise ValueError("Browse output must not overlap its catalog or source inputs")


def export_guide_browse(pages: Mapping[str, GuideInput], output_dir: Path) -> dict[str, Any]:
    """Write a new inspection tree from an explicit page selection.

    Each context has its own index and links only to pages in that same context.
    The root opens concealed views; revealed views have a separate opt-in index.
    Existing directories are never modified, including partially written exports.
    """
    if not pages:
        raise ValueError("Browse export requires at least one available guide")
    parsed: dict[str, GuidePage] = {}
    for page_id, value in pages.items():
        page = validate_guide(value)
        actual = page.zone_id if isinstance(page, ZoneGuideV2) else page.instance_id
        if page_id != actual:
            raise ValueError("Browse page mapping differs from its actual guide identity")
        parsed[page_id] = page
    output = Path(output_dir).resolve()
    if output.exists():
        raise ValueError("Choose a new browse output directory; existing files are immutable")

    files: dict[str, str] = {}
    for disclosure in ("concealed", "revealed"):
        for faction in _FACTIONS:
            prefix = f"{disclosure}/{faction.lower()}"
            context = ViewContext.model_validate({"faction": faction, "disclosure": disclosure})
            destinations = {page_id: f"{page_id}.md" for page_id in parsed}
            lines = ["# Guide index", _NOTICE]
            for page_id, page in parsed.items():
                lines.append(f"- [{_markdown_text(page.name)}](<{destinations[page_id]}>)")
                body = format_guide(page, context, guide_urls=destinations)
                files[f"{prefix}/{page_id}.md"] = (
                    _NOTICE + "\n\n" + body + "\n[Guide index](<index.md>)\n"
                )
            files[f"{prefix}/index.md"] = "\n\n".join(lines) + "\n"
    files["index.md"] = "\n\n".join([
        "# Guide inspection", _NOTICE,
        *[f"- [{faction}](<concealed/{faction.lower()}/index.md>)" for faction in _FACTIONS],
    ]) + "\n"
    files["revealed/index.md"] = "\n\n".join([
        "# Deliberately revealed guide inspection", _NOTICE,
        "These views deliberately reveal protected character identities or presence.",
        *[f"- [{faction}](<{faction.lower()}/index.md>)" for faction in _FACTIONS],
    ]) + "\n"

    # Build and validate everything before the create-only filesystem boundary.
    output.mkdir(parents=True, exist_ok=False)
    for relative, text in files.items():
        path = output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    return {
        "status": "written", "purpose": "human_inspection_only", "approval": "not_assessed",
        "source_qualification": "not_rechecked", "output": str(output),
        "index": str(output / "index.md"), "revealed_index": str(output / "revealed/index.md"),
        "guide_count": len(parsed),
    }


def export_catalog_browse(authoring_receipt: Path, output_dir: Path) -> dict[str, Any]:
    """Read exact receipt-bound pages without claiming source or release approval.

    This is deliberately not ``verify_guide_authoring_receipt``. It checks local
    receipt/page identities and hashes, then creates an external inspection copy.
    Qualified runtime packages and all source/canonical files remain untouched.
    """
    from pipeline.addon.guide_catalog import (
        AuthoringReceiptV2,
        GuideCatalogRequestV1,
        _read_ref,
    )

    receipt_path = Path(authoring_receipt).resolve(strict=True)
    raw_receipt = receipt_path.read_bytes()
    receipt = AuthoringReceiptV2.model_validate_json(raw_receipt)
    root, output = receipt_path.parent, Path(output_dir).resolve()
    request = GuideCatalogRequestV1.model_validate(_read_ref(root, receipt.catalog_request))
    if request.catalog_id != receipt.catalog_id or request.expected_pages != receipt.expected_pages:
        raise ValueError("Browse receipt differs from its frozen catalog request")
    protected = [root]
    for selection in request.pages.values():
        if selection is not None:
            protected.extend(Path(path) for path in (selection.source_run, *selection.roots.values()))
            protected.extend(Path(row.original_root) for row in selection.additional_roots)
    _outside(output, protected)
    pages = {}
    for page_id, row in receipt.pages.items():
        if row.page is None:
            continue
        page = validate_guide(_read_ref(root, row.page))
        kind = "zone" if isinstance(page, ZoneGuideV2) else "instance"
        if row.kind != kind or receipt.expected_pages[page_id] != kind:
            raise ValueError("Browse page kind differs from its declared selection")
        pages[page_id] = page
    result = export_guide_browse(pages, output)
    return {**result, "source_receipt": str(receipt_path),
            "source_receipt_sha256": sha256(raw_receipt).hexdigest()}
