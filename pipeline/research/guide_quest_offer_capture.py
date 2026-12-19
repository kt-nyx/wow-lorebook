"""Capture a retained Live quest's initial offer before qualifying its route.

Raw offsets are half-open Unicode-character ranges in the decoded UTF-8 body.
JSON strings are decoded as data. Description HTML is parsed with html.parser,
its visible text joined with spaces, then whitespace collapsed. Admission and
replay must rederive this capture; normalized-text hashes alone are insufficient.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Literal

from bs4 import BeautifulSoup

from pipeline.research.captures import (
    BlockRecord,
    ContextOrigin,
    FieldRecord,
    HeadingRecord,
    SourceCaptureV1,
    SourceIdentity,
    VersionMarker,
)
from pipeline.research.guide_quest_coordinates import (
    _DECODER,
    CURRENT_PAGE_ENVIRONMENT,
    LEGACY_PAGE_ENVIRONMENT,
    _sidebar_start_npc,
    parse_wowhead_quest_identity,
)

LEGACY_OFFER_CAPTURE_POLICY = "retained_live_quest_offer_capture.v1"
OFFER_CAPTURE_POLICY = "retained_live_quest_offer_capture.v2"
Faction = Literal["alliance", "horde", "shared", "unknown"]


@dataclass(frozen=True)
class RetainedQuestOffer:
    source_url: str
    quest_id: int
    quest_name: str
    raw_sha256: str
    observed_utc: str
    live_version: str
    start_npc_id: int | None
    start_npc_name: str | None
    faction: Faction
    description: str | None
    issues: tuple[str, ...]
    capture: SourceCaptureV1
    raw_bytes: bytes = field(repr=False)


def _plain_html(fragment: str) -> str:
    return " ".join(BeautifulSoup(fragment, "html.parser").get_text(" ", strip=True).split())


def parse_wowhead_quest_offer(
    raw_bytes: bytes, *, source_url: str, expected_sha256: str, quest_id: int,
    expected_quest_name: str, observed_utc: str,
    page_environment_policy: str = CURRENT_PAGE_ENVIRONMENT,
) -> RetainedQuestOffer:
    """Admit a verified quest identity even when giver/faction/map cannot qualify.

The capture contains only identity, sidebar facts and the full initial
Description. No Completion, Progress, outcome or comments are imported.
"""
    identity = parse_wowhead_quest_identity(raw_bytes, source_url=source_url, expected_sha256=expected_sha256,
        quest_id=quest_id, expected_quest_name=expected_quest_name, allow_unrelated_gatherers=True,
        page_environment_policy=page_environment_policy)
    text = identity.text
    capture_policy = LEGACY_OFFER_CAPTURE_POLICY if page_environment_policy == LEGACY_PAGE_ENVIRONMENT else OFFER_CAPTURE_POLICY
    fields: list[FieldRecord] = []
    blocks: list[BlockRecord] = []
    issues: list[str] = []

    def origin(start: int, stop: int, value: str, transform: str) -> tuple[ContextOrigin, ...]:
        # A common raw-body locator allows CaptureLibrary to prove that fields
        # belong to their enclosing original block. normalized_field names the
        # deterministic extraction, not a claim that the raw substring is prose.
        return (ContextOrigin(raw_sha256=expected_sha256, locator_kind="dom", locator="decoded-utf8-body",
            start=start, stop=stop, normalized_field=transform, normalized_start=0, normalized_stop=len(value),
            normalized_sha256=sha256(value.encode("utf-8")).hexdigest(), parser_version=capture_policy),)

    def add_field(identifier: str, name: str, value: str, start: int, stop: int, transform: str) -> None:
        fields.append(FieldRecord(id=identifier, group="quest_offer", name=name, text=value,
            origins=origin(start, stop, value, transform)))

    for identifier, index, start, stop in (
        ("quest:identity", 0, identity.page_start, identity.page_stop),
        ("quest:record", 3, identity.record_start, identity.record_stop),
        ("quest:gatherer", 4, identity.gatherer_start, identity.gatherer_stop),
    ):
        value = text[start:stop]
        blocks.append(BlockRecord(id=identifier, index=index, kind="provider_identity", text=value,
            origins=origin(start, stop, value, "literal-original-JSON-span")))
        field_id = identifier if index else "quest:page"
        add_field(field_id, field_id.removeprefix("quest:"), value, start, stop, "literal-original-JSON-span")
    add_field("quest:id", "id", str(quest_id), identity.page_start, identity.page_stop, "json-object/typeId/int-to-decimal")
    add_field("quest:name", "name", identity.quest_name, identity.page_start, identity.page_stop, "json-object/name/string")

    # Keep environment, version and canonical observations readable as ordinary
    # source fields, rather than leaving these identity checks only in metadata.
    version = re.search(r"Currently viewing the Live \(([^)]+)\) version", text)
    canonical = next(match for match in re.finditer(r'''<link\b(?:[^>"']|"[^"]*"|'[^']*')*>''', text, re.IGNORECASE)
                     if BeautifulSoup(match[0], "html.parser").find("link", rel="canonical") is not None)
    assert version is not None  # Identity parser verified these exact observations.
    environment_text = text[identity.environment_start:identity.environment_stop]
    blocks.append(BlockRecord(id="quest:environment", index=5, kind="provider_identity", text=environment_text,
        origins=origin(identity.environment_start, identity.environment_stop, environment_text, "literal-original-span")))
    add_field("quest:environment", "environment", environment_text, identity.environment_start,
              identity.environment_stop, "literal-original-span")
    for identifier, index, match, value, transform in (
        ("quest:version", 6, version, identity.live_version, "regex-Live-version-group"),
        ("quest:canonical", 7, canonical, source_url, "html.parser/canonical-link/href"),
    ):
        blocks.append(BlockRecord(id=identifier, index=index, kind="provider_identity", text=match[0],
            origins=origin(match.start(), match.end(), match[0], "literal-original-span")))
        add_field(identifier, identifier.removeprefix("quest:"), value, match.start(), match.end(), transform)

    facts: list[tuple[str, int, int]] = []
    malformed_facts = False
    for match in re.finditer(r"\bWH\.markup\.printHtml\(\s*", text):
        try:
            value, stop = _DECODER.raw_decode(text, match.end())
        except ValueError:
            malformed_facts = True
            continue
        if isinstance(value, str) and re.match(r'\s*,\s*"infobox-contents-0"', text[stop:]):
            facts.append((value, match.end(), stop))
    start_npc_id = None
    start_npc_name = None
    faction: Faction = "unknown"
    if len(facts) != 1:
        issues.append("Original sidebar facts are missing or ambiguous")
    else:
        sidebar, sidebar_start, sidebar_stop = facts[0]
        blocks.append(BlockRecord(id="quest:sidebar", index=1, kind="provider_sidebar", text=sidebar,
            origins=origin(sidebar_start, sidebar_stop, sidebar, "json-string-decode")))
        add_field("quest:sidebar", "sidebar", sidebar, sidebar_start, sidebar_stop, "json-string-decode")
        items = re.findall(r"\[li\](.*?)\[/li\]", sidebar, re.DOTALL)
        start_match = _sidebar_start_npc(sidebar)
        if start_match is None:
            issues.append("Original sidebar has no unique supported NPC Start role")
        else:
            start_npc_id, start_npc_name = start_match
            add_field("quest:start", "start", start_npc_name, sidebar_start, sidebar_stop,
                "json-string-decode/unique-Start-NPC-link-label/strip")
        sides = [item for item in items if re.search(r"\bSide:", item)]
        side_label = None
        if len(sides) == 1 and len(re.findall(r"\bSide:", sidebar)) == 1:
            side = re.fullmatch(r"\s*Side:\s*(Alliance|Horde|Both)\s*", sides[0])
            if side is not None:
                side_label = side[1]
            else:
                decorated = re.fullmatch(r"\s*Side:\s*\[span class=icon-(alliance|horde)\](Alliance|Horde)\[/span\]\s*", sides[0])
                if decorated is not None and decorated[1] == decorated[2].casefold():
                    side_label = decorated[2]
        if side_label is None:
            issues.append("Original sidebar faction is absent or unsupported")
        else:
            factions: dict[str, Faction] = {"Alliance": "alliance", "Horde": "horde", "Both": "shared"}
            faction = factions[side_label]
            # Keep a contradictory sidebar available to read, but never turn it
            # into a qualified faction by preferring one provider representation.
            declared = [value for value in (identity.record.get("side"), identity.gatherer[str(quest_id)].get("_side"))
                        if value is not None]
            expected_side = {"alliance": 1, "horde": 2, "shared": 3}[faction]
            if any(type(value) is not int or value != expected_side for value in declared):
                issues.append("Original sidebar faction conflicts with quest identity metadata")
                faction = "unknown"
            else:
                add_field("quest:faction", "faction", side_label, sidebar_start, sidebar_stop,
                    "json-string-decode/unique-Side-label")
    if malformed_facts:
        issues.append("A provider markup call could not be decoded as JSON data")

    headings = list(re.finditer(r"<h2\b[^>]*>.*?</h2\s*>", text, re.IGNORECASE | re.DOTALL))
    descriptions = [(index, heading) for index, heading in enumerate(headings)
                    if _plain_html(heading[0]) == "Description"]
    description = None
    capture_headings: tuple[HeadingRecord, ...] = ()
    if len(descriptions) != 1 or descriptions[0][0] + 1 >= len(headings):
        issues.append("Initial Description lacks one complete heading-delimited original region")
    else:
        index, heading = descriptions[0]
        start, stop = heading.end(), headings[index + 1].start()
        fragment = text[start:stop]
        # A new script/container-level section inside the candidate region would
        # require a different extractor; do not silently truncate or append it.
        if re.search(r"<(?:script|style|h[1-6])\b", fragment, re.IGNORECASE):
            issues.append("Initial Description has unsupported embedded section context")
        else:
            description = _plain_html(fragment)
            if not description:
                description = None
                issues.append("Initial Description is empty")
            else:
                capture_headings = (HeadingRecord(id="quest:description-heading", parent_id=None, level=2,
                    text="Description", order=0, origins=origin(heading.start(), heading.end(), "Description", "html-visible-text/space-collapse")),)
                blocks.append(BlockRecord(id="quest:description", index=2, kind="quest_description",
                    section_id="quest:description-heading", text=description,
                    origins=origin(start, stop, description, "html.parser-visible-text/space-collapse")))
                add_field("quest:description", "description", description, start, stop,
                    "html.parser-visible-text/space-collapse")

    capture = SourceCaptureV1(
        identity=SourceIdentity(wiki_id="wowhead_live_retail", page_id=None, revision_id=None,
            canonical_title=identity.quest_name, canonical_url=source_url,
            legacy_source_id=f"wowhead:quest:{quest_id}", legacy_revision_id=f"sha256:{expected_sha256}"),
        acquisition_format="rendered_html", parser_version=capture_policy,
        normalization_version=capture_policy, content_status="partial",
        context_warnings=("Only identity, sidebar and initial Description retained; later quest text is excluded.",
                          "Original offsets are decoded UTF-8 Unicode characters, not byte offsets.", *issues),
        missing_capabilities=("quest_completion_and_outcomes_intentionally_excluded",),
        fields=tuple(fields), blocks=tuple(blocks), headings=capture_headings,
        version_markers=(VersionMarker(id="quest:live-version", value=identity.live_version,
            origins=origin(version.start(), version.end(), identity.live_version, "regex-Live-version-group")),),
        raw_object_refs=(expected_sha256,),
    )
    return RetainedQuestOffer(source_url=source_url, quest_id=quest_id, quest_name=identity.quest_name,
        raw_sha256=expected_sha256, observed_utc=observed_utc, live_version=identity.live_version,
        start_npc_id=start_npc_id, start_npc_name=start_npc_name, faction=faction,
        description=description, issues=tuple(issues), capture=capture, raw_bytes=raw_bytes)


def verify_wowhead_quest_offer(offer: RetainedQuestOffer) -> None:
    """Reconstruct all normalized facts/capture coordinates from retained bytes."""
    checked = parse_wowhead_quest_offer(offer.raw_bytes, source_url=offer.source_url, expected_sha256=offer.raw_sha256,
        quest_id=offer.quest_id, expected_quest_name=offer.quest_name, observed_utc=offer.observed_utc,
        page_environment_policy=offer_page_environment_policy(offer.capture))
    if checked != offer:
        raise ValueError("Retained quest offer or capture differs from its original response")


def offer_page_environment_policy(capture: SourceCaptureV1) -> str:
    """Replay the extraction version recorded by an authenticated capture."""
    policies = {LEGACY_OFFER_CAPTURE_POLICY: LEGACY_PAGE_ENVIRONMENT, OFFER_CAPTURE_POLICY: CURRENT_PAGE_ENVIRONMENT}
    if capture.parser_version != capture.normalization_version or capture.parser_version not in policies:
        raise ValueError("Unknown retained quest-offer deterministic extraction policy")
    return policies[capture.parser_version]
