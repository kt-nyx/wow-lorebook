"""Validated v2 payloads and the shared, disclosure-safe reader view.

The runtime payload deliberately contains revealable records. Only the projected
view is suitable for default previews or a visible text/reference inventory.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from pipeline.contracts.guide_v2 import InstanceGuideV2, ViewContext, ZoneGuideV2

GuidePage = ZoneGuideV2 | InstanceGuideV2
GuideInput = GuidePage | Mapping[str, Any]


def validate_guide(page: GuideInput) -> GuidePage:
    """Require an explicit v2 marker; never infer or migrate historical input."""
    raw = page.model_dump(mode="json") if isinstance(page, (ZoneGuideV2, InstanceGuideV2)) else dict(page)
    if raw.get("schema_version") == "zone_guide.v2":
        return ZoneGuideV2.model_validate(raw)
    if raw.get("schema_version") == "instance_guide.v2":
        return InstanceGuideV2.model_validate(raw)
    raise ValueError("Expected an explicit zone_guide.v2 or instance_guide.v2 schema_version")


def runtime_page_payload(page: GuideInput) -> dict[str, Any]:
    """Return the full conditional public record, including runtime lookup keys.

    Do not use this as a reader preview: it includes opt-in revealable portraits.
    Nullable fields are preserved so the underlying page can be round-tripped.
    """
    parsed = validate_guide(page)
    payload = parsed.model_dump(mode="json")
    payload["id"] = parsed.zone_id if isinstance(parsed, ZoneGuideV2) else parsed.instance_id
    payload["kind"] = "zone" if isinstance(parsed, ZoneGuideV2) else "instance"
    return payload


def _eligible(scope: str, context: ViewContext) -> bool:
    return scope == "shared" or scope == context.faction.casefold()


def _used_references(value: Any) -> set[str]:
    """Find links only after the conditional records have been removed."""
    if isinstance(value, list):
        return set().union(*(_used_references(item) for item in value)) if value else set()
    if isinstance(value, dict):
        used = {value["reference_id"]} if isinstance(value.get("reference_id"), str) else set()
        for child in value.values():
            used.update(_used_references(child))
        return used
    return set()


def project_guide(page: GuideInput, context: ViewContext) -> dict[str, Any]:
    """Produce the actual visible page for one faction and disclosure setting.

    Ineligible and concealed cards disappear before collecting references or
    images. The result carries no alternate portrait, protection flag, concealed
    identity/count, or future relationship. An unknown relationship stays absent.
    """
    parsed = validate_guide(page)
    # Revalidate mutable inputs too; a previously validated object can be edited.
    context = ViewContext.model_validate(context.model_dump(mode="json"))
    visible = runtime_page_payload(parsed)
    references = visible.pop("references")
    if isinstance(parsed, ZoneGuideV2):
        visible["story_invitations"] = [
            entry.model_dump(mode="json") for entry in parsed.story_invitations if _eligible(entry.faction, context)
        ]
    else:
        characters = []
        for entry in parsed.characters:
            if not _eligible(entry.audience, context):
                continue
            portrait = entry.portrait_for_view(context)
            if portrait is None:
                continue
            card = {"id": entry.id, "audience": entry.audience, **portrait.model_dump(mode="json")}
            if role := entry.initial_roles.for_view(context):
                card["role"] = role.capitalize()
            characters.append(card)
        visible["characters"] = characters
    used = _used_references(visible)
    visible["references"] = [reference for reference in references if reference["id"] in used]
    return visible


def _markdown_text(value: str) -> str:
    # Literal source text cannot introduce Markdown links, HTML or formatting.
    return re.sub(r"([\\`*_{\[\]}()#+.!|>~-])", r"\\\1", html.escape(value, quote=False))


def _markdown_url(value: str) -> str:
    return quote(value, safe=":/#%")


def _rich_markdown(value: Mapping[str, Any], references: Mapping[str, str]) -> str:
    if not value["segments"]:
        return _markdown_text(value["text"])
    rendered = []
    for segment in value["segments"]:
        text = _markdown_text(segment["text"])
        reference_id = segment.get("reference_id")
        if reference_id:
            # Angle-bracket destinations preserve parentheses in wiki titles.
            text = f"[{text}](<{_markdown_url(references[reference_id])}>)"
        rendered.append(text)
    return "".join(rendered)


def _guide_markdown_link(label: str, target: str, guide_urls: Mapping[str, str] | None) -> str:
    if guide_urls is None:
        return f"[{label}](#{target})"
    if target in guide_urls:
        return f"[{label}](<{_markdown_url(guide_urls[target])}>)"
    return label + " (guide unavailable)"


def format_guide(page: GuideInput, context: ViewContext | None = None, *,
                 guide_urls: Mapping[str, str] | None = None) -> str:
    """Render every visible lore section as Markdown, concealed by default.

    Map coordinates, asset paths and internal icon categories remain structured
    interaction data; they are not inserted into the in-world prose.
    Canonical review input uses logical guide fragments. A separate human-file
    exporter can supply explicit destinations without changing those defaults.
    """
    visible = project_guide(page, context or ViewContext())
    references = {entry["id"]: entry["wiki_url"] for entry in visible["references"]}
    parts = [f"# {_markdown_text(visible['name'])}", "## At a Glance", _rich_markdown(visible["at_a_glance"], references)]
    is_zone = visible["kind"] == "zone"
    parts.extend(["## Currently" if is_zone else "## Overview",
                  _rich_markdown(visible["currently"] if is_zone else visible["overview"], references), "## History"])
    for chapter in visible["history_sections"]:
        parts.extend([f"### {_markdown_text(chapter['heading'])}", _rich_markdown(chapter["body"], references)])
    if is_zone:
        parts.append("## Landmarks")
        for entry in visible["landmarks"]:
            name = _markdown_text(entry["name"])
            if entry["target_guide_id"]:
                name = _guide_markdown_link(name, entry["target_guide_id"], guide_urls)
            elif entry["wiki_url"]:
                name = f"[{name}](<{_markdown_url(entry['wiki_url'])}>)"
            parts.extend([f"### {name} — {_markdown_text(entry['type_label'])}", _rich_markdown(entry["summary"], references)])
        if visible["story_invitations"]:
            parts.append("## Local Affairs")
        for entry in visible["story_invitations"]:
            parts.extend([f"### {_markdown_text(entry['title'])}", _rich_markdown(entry["call_to_action"], references)])
            if entry["giver_name"]:
                parts.append(f"**Contact:** {_markdown_text(entry['giver_name'])}")
    else:
        parts.append("## Characters")
        for entry in visible["characters"]:
            label = _markdown_text(entry["name"])
            if entry["wiki_url"]:
                label = f"[{label}](<{_markdown_url(entry['wiki_url'])}>)"
            if entry.get("role"):
                label += f" — {entry['role']}"
            parts.extend([f"### {label}", _rich_markdown(entry["description"], references)])
        parts.append(_guide_markdown_link("Region guide", visible["parent_zone_id"], guide_urls))
    return "\n\n".join(parts) + "\n"
