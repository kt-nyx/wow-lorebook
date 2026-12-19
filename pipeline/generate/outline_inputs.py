"""Select bounded, inspectable source inputs for a page outline."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from pipeline.common.io import read_json
from pipeline.common.run_context import RunContext
from pipeline.common.text_ids import slugify
from pipeline.discovery.entity_typing import is_instance_list_block
from pipeline.discovery.lore_sources import classify_lore_retail_eligibility
from pipeline.generate.page_outline import Section
from pipeline.generate.saved_evidence import SavedCapture, SavedEvidence, SavedExcerpt

_IGNORE = (
    "reference",
    "patch_change",
    "gallery",
    "loot",
    "reward",
    "achievement",
    "external_link",
    "in_the_rpg",
    "media",
    "battle_pet",
    "notes_and_trivia",
    "resources",
    "see_also",
    "videos",
)
_QUEST_INPUT_LIMIT = 12
_RELATED_QUEST_LIMIT = 6
_ACTIVITY_INPUT_LIMIT = 4
_QUEST_CONTEXT_LIMIT = 3
_PROFILE_CONTEXT_LIMIT = 4
_BREADCRUMB = re.compile(r"^(?:optional\s+)?(?:breadcrumbs?|lead[- ]in)\s*:", re.IGNORECASE)
_ACTIVITY_DESCRIPTION = re.compile(
    r"\b(?:an? (?:public|outdoor|open[- ]world|world) (?:event|activity)|"
    r"(?:annual|seasonal) (?:festival|celebration)|mini[- ]?game)\b",
    re.IGNORECASE,
)
_ACTIVITY_SECTION = re.compile(
    r"\b(?:(?:public|outdoor|open world|world) (?:events?|activities)|player (?:operated|managed) )",
    re.IGNORECASE,
)
_ACTIVITY_DETAILS = re.compile(
    r"\b(?:dail(?:y|ies)|repeatable|unlock(?:s|ed|ing)?|start(?:s|ing)? with)\b", re.IGNORECASE
)
_PARTICIPATION = re.compile(r"\b(?:interact|follow|help|defend|plant|harvest)\b", re.IGNORECASE)
_UNLOCKS = re.compile(r"\b(?:unlock(?:s|ed)|grants? access to)\b", re.IGNORECASE)


@dataclass
class OutlineInputs:
    root: SavedCapture
    sources: dict[str, SavedExcerpt] = field(default_factory=dict)
    targets: dict[str, dict[str, Any]] = field(default_factory=dict)
    scope_anchors: list[str] = field(default_factory=list)
    related_quests: list[dict[str, Any]] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    activities: list[dict[str, Any]] = field(default_factory=list)

    def add(self, evidence: SavedEvidence, capture: SavedCapture, coordinate: str) -> str | None:
        try:
            excerpt = evidence.excerpt(capture, coordinate)
        except (ValueError, KeyError, TypeError):
            return None
        for alias, known in self.sources.items():
            if known.pointer == excerpt.pointer:
                return alias
        alias = f"e{len(self.sources) + 1}"
        self.sources[alias] = excerpt
        return alias


def wiki_key(href: str) -> str:
    path = urlsplit(href).path if href.startswith("/") or "://" in href else href
    return unquote(path.removeprefix("/wiki/")).replace("_", " ").strip().casefold()


def _title(capture: SavedCapture) -> str:
    title = unquote(urlsplit(capture.url).path.removeprefix("/wiki/")).replace("_", " ")
    return title.removesuffix(" (instance)")


def _blocks(
    capture: SavedCapture, *, allowed: tuple[str, ...] = ()
) -> list[tuple[int, dict[str, Any]]]:
    selected = []
    for index, block in enumerate(capture.snapshot.get("section_blocks", [])):
        if not isinstance(block, dict) or not isinstance(block.get("text"), str):
            continue
        section = f"{block.get('parent_section_role', '')} {block.get('section_role', '')}".lower()
        if block["text"].strip().lower().startswith("this section concerns content"):
            continue
        if any(marker in section for marker in _IGNORE):
            continue
        if allowed and not any(marker in section for marker in allowed):
            continue
        structural = any(
            marker in section
            for marker in ("quest_guide", "subregion", "encounter", "boss", "npcs", "instances")
        )
        minimum_length = 1 if is_instance_list_block(block) else (4 if structural else 36)
        if len(block["text"].strip()) >= minimum_length:
            selected.append((index, block))
    return selected


def _read_list(context: RunContext, relative: str, key: str) -> list[dict[str, Any]]:
    path = context.data_dir / relative
    if not path.exists():
        return []
    data = read_json(path)
    return data[key] if isinstance(data, dict) and isinstance(data.get(key), list) else []


def _canonical_links(capture: SavedCapture) -> dict[str, str]:
    canonical: dict[str, set[str]] = {}
    for link in capture.snapshot.get("structured_links", []):
        if not isinstance(link, dict):
            continue
        source = wiki_key(str(link.get("href") or ""))
        target = wiki_key(str(link.get("canonical_path") or ""))
        if source and target:
            canonical.setdefault(source, set()).add(target)
    return {
        source: next(iter(targets)) for source, targets in canonical.items() if len(targets) == 1
    }


def _canonical_key(key: str, canonical: dict[str, str]) -> str:
    # Structured links can record the character article while the corresponding
    # encounter cell still links to that character's tactics page.
    underlying = key.removesuffix(" (tactics)")
    return canonical.get(key, canonical.get(underlying, underlying))


def _lore_blocks(capture: SavedCapture) -> list[int]:
    blocks = _blocks(capture)
    if any(
        "may refer to:" in block["text"].casefold()
        or "refers to multiple things" in block["text"].casefold()
        for _, block in blocks[:1]
    ):
        return []
    # Quest dialogue from a linked lore source can explain motives and events.
    # Keep it ahead of objective lists and never take completion dialogue here.
    return [
        index
        for index, block in blocks
        if str(block.get("section_role", "")).startswith(
            ("description", "lead", "history", "background", "adventure_guide")
        )
        or str(block.get("parent_section_role", "")).startswith(("history", "background"))
    ]


def _linked_instance_lore(
    context: RunContext, evidence: SavedEvidence, root: SavedCapture, owned: list[SavedCapture]
) -> Iterable[SavedCapture]:
    roles = {"parent_lore", "instance_lore", "related_lore"}
    captured = {
        wiki_key(capture.url): capture
        for capture in owned
        if capture.snapshot.get("auxiliary_role") in roles
    }
    requested: set[str] = set()
    for path in ("lore_traversal_targets.json", "instance_lore_source_map.json"):
        file = context.data_dir / "discovery" / path
        if not file.is_file():
            continue
        rows = read_json(file)
        if not isinstance(rows, list):
            continue
        requested.update(
            wiki_key(row["source_link"])
            for row in rows
            if isinstance(row, dict)
            and row.get("instance_id") == root.snapshot["entity_id"]
            and (
                row.get("candidate_kind") in {"parent", "related"}
                or row.get("lore_source") == "linked_lore_page"
            )
            and isinstance(row.get("source_link"), str)
        )
    for capture in evidence.captures:
        key = wiki_key(capture.url)
        if (
            key in requested
            and key not in captured
            and capture != root
            and urlsplit(capture.url).netloc == urlsplit(root.url).netloc
            and classify_lore_retail_eligibility(str(capture.snapshot.get("body", "")))
            == "eligible"
        ):
            captured[key] = capture
    return captured.values()


def _add_target(
    inputs: OutlineInputs,
    key: str,
    section: Section,
    name: str,
    url: str,
    anchors: Sequence[str | None],
    **extra: Any,
) -> None:
    refs = list(dict.fromkeys(alias for alias in anchors if alias))
    if refs and key and name:
        inputs.targets[key] = {
            "section": section,
            "name": name,
            "url": url,
            "anchors": refs,
            **extra,
        }


def collect_inputs(
    context: RunContext, evidence: SavedEvidence, root: SavedCapture
) -> OutlineInputs:
    inputs = OutlineInputs(root)
    page_id = root.snapshot["entity_id"]
    is_zone = root.snapshot["entity_type"] == "zone"
    owned = [
        capture for capture in evidence.captures if capture.snapshot.get("entity_id") == page_id
    ]
    main_blocks = _blocks(root)
    main_links: dict[str, list[int]] = {}
    canonical = _canonical_links(root)
    counts: Counter[str] = Counter()
    seen: set[tuple[str, str]] = set()
    for index, block in main_blocks:
        role = str(block.get("section_role", ""))
        if role == "quest_guide_edit":
            limit = 32
        elif block.get("parent_section_role") == "history_edit" or role == "lead":
            limit = 12
        else:
            limit = 7
        pair = (role, " ".join(block["text"].split()).casefold())
        if counts[role] < limit and len(inputs.sources) < 118 and pair not in seen:
            inputs.add(evidence, root, f"block:{index}")
            counts[role] += 1
            seen.add(pair)
        keys = _block_keys(block)
        for key in sorted(keys | {_canonical_key(value, canonical) for value in keys}):
            main_links.setdefault(key, []).append(index)
    for name in (
        "Type",
        "Location",
        "Major settlements",
        "Minor settlements",
        "Affiliation",
        "Heroic lvl",
    ):
        if root.snapshot.get("infobox", {}).get(name):
            inputs.add(evidence, root, f"field:infobox:{name}")

    for capture in owned:
        role = str(capture.snapshot.get("auxiliary_role") or "")
        if role in {"storyline", "adventure_guide", "related_lore"}:
            for index, _ in _blocks(capture)[: (24 if role == "storyline" else 7)]:
                alias = inputs.add(evidence, capture, f"block:{index}")
                if (
                    alias
                    and role in {"storyline", "adventure_guide"}
                    and len(inputs.scope_anchors) < 8
                ):
                    inputs.scope_anchors.append(alias)

    if not is_zone:
        _instance_scope_anchors(inputs, evidence, root)
        _roster_targets(inputs, evidence, root, canonical)
        _instance_quest_sources(inputs, evidence)
        for capture in _linked_instance_lore(context, evidence, root, owned):
            if capture.snapshot.get("auxiliary_role") == "related_lore" and capture in owned:
                continue  # Already admitted by the general auxiliary source path above.
            for index in _lore_blocks(capture)[:7]:
                inputs.add(evidence, capture, f"block:{index}")
    profiles: Counter[str] = Counter()
    for capture in owned:
        role = str(capture.snapshot.get("auxiliary_role") or "")
        target = str(capture.snapshot.get("auxiliary_target_id", ""))
        indices = main_links.get(wiki_key(capture.url), [])
        section: Section
        if role == "location_profile" and is_zone:
            section = "location"
        elif role == "faction_profile":
            section = "faction"
        else:
            continue
        if not indices or profiles[section] >= 12:
            continue
        root_refs = [inputs.add(evidence, root, f"block:{i}") for i in indices[:3]]
        profile_refs = [
            inputs.add(evidence, capture, f"block:{i}")
            for i, _ in _blocks(capture, allowed=("lead",))[:2]
        ]
        if any(root_refs) and any(profile_refs):
            _add_target(
                inputs,
                target,
                section,
                _title(capture),
                capture.url,
                root_refs + profile_refs,
                direct_anchors=[alias for alias in root_refs if alias],
            )
            profiles[section] += 1

    if is_zone:
        _instance_targets(inputs, evidence, root, main_links)
        _quest_targets(context, inputs, evidence, owned)
        _direct_place_targets(context, inputs, evidence, root, main_links)
        _zone_activity_sources(inputs, evidence, owned)
    return inputs


def _instance_scope_anchors(
    inputs: OutlineInputs, evidence: SavedEvidence, root: SavedCapture
) -> None:
    for index, block in enumerate(root.snapshot.get("section_blocks", [])):
        text = str(block.get("text", "")).casefold()
        role = str(block.get("section_role", ""))
        update = any(
            phrase in text
            for phrase in ("replaced the original", "dungeon was updated", "revamped", "redesigned")
        )
        direct_entry = role in {"adventure_guide_edit", "quest_guide_edit"} and (
            "automatic" in text
            or "alliance quests" in text
            or "horde quests" in text
            or role == "adventure_guide_edit"
        )
        if update or direct_entry:
            if alias := inputs.add(evidence, root, f"block:{index}"):
                inputs.scope_anchors.append(alias)
        if len(inputs.scope_anchors) >= 20:
            break


def _roster_targets(
    inputs: OutlineInputs,
    evidence: SavedEvidence,
    root: SavedCapture,
    canonical: dict[str, str],
) -> None:
    prefix = f"source:{root.snapshot['source_id']}:section:"
    blocks = root.snapshot.get("section_blocks", [])
    narrative = {index for index in _lore_blocks(root)}
    linked: dict[str, list[tuple[int, set[str]]]] = {}
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        roles = {str(block.get(field, "")) for field in ("section_role", "parent_section_role")}
        for key in {_canonical_key(value, canonical) for value in _block_keys(block)}:
            linked.setdefault(key, []).append((index, roles))
    profiles = {
        _canonical_key(wiki_key(capture.url), canonical): capture
        for capture in evidence.captures
        if capture.snapshot.get("auxiliary_role") == "character_profile"
    }
    roster = root.snapshot.get("instance_participant_evidence", [])
    for entry in roster:
        if (
            entry.get("entity_kind") != "named_actor"
            or not entry.get("instance_presence_evidence")
            or entry.get("retail_scope") != "retail_confirmed"
        ):
            continue
        path = str(entry["canonical_path"])
        identity = _canonical_key(wiki_key(path), canonical)
        recorded_roles = {
            value.removeprefix(prefix)
            for value in entry["instance_presence_evidence"]
            if isinstance(value, str) and value.startswith(prefix)
        }
        eligible = [index for index, roles in linked.get(identity, []) if roles & recorded_roles]
        if not eligible:
            continue
        direct = [
            alias
            for index in eligible[:4]
            if (alias := inputs.add(evidence, root, f"block:{index}"))
        ]
        if not direct:
            continue
        refs: list[str | None] = [*direct]
        relevant = [
            index for index, _ in linked[identity] if index in narrative and index not in eligible
        ]
        refs.extend(inputs.add(evidence, root, f"block:{index}") for index in relevant[:2])
        if profile := profiles.get(identity):
            refs.extend(
                inputs.add(evidence, profile, f"block:{index}")
                for index in _lore_blocks(profile)[:_PROFILE_CONTEXT_LIMIT]
            )
        _add_target(
            inputs,
            entry["candidate_id"],
            "character",
            entry["candidate_name"],
            urljoin(root.url, path),
            refs,
            direct_anchors=direct,
            participant_relations=entry.get("encounter_relation_evidence", []),
        )


def _direct_place_targets(
    context: RunContext,
    inputs: OutlineInputs,
    evidence: SavedEvidence,
    root: SavedCapture,
    main_links: dict[str, list[int]],
) -> None:
    cache_path = context.data_dir / "ingest" / "link_category_cache.json"
    if not cache_path.is_file():
        return
    entries = read_json(cache_path).get("entries", {})
    zone_category = f"{root.snapshot['name']} subzones".casefold()
    direct_count = 0
    for key, indices in main_links.items():
        entry = entries.get(key, {})
        signal = entry.get("signal", {})
        if signal.get("bucket") != "place" or signal.get("disposition") != "strong_include":
            continue
        if zone_category not in {category.casefold() for category in entry.get("categories", [])}:
            continue
        direct = [
            i
            for i in indices
            if any(
                term in root.snapshot["section_blocks"][i].get("section_role", "")
                for term in ("subregion", "geography", "location", "lead", "settlement")
            )
        ]
        if not direct or not entry.get("hrefs"):
            continue
        title = str(entry["title"])
        path = str(entry["hrefs"][0])
        url = urljoin(root.url, path)
        target_id = f"location-{slugify(title)}"
        if target_id not in inputs.targets:
            aliases = [inputs.add(evidence, root, f"block:{i}") for i in (direct[:2] + indices[:2])]
            _add_target(
                inputs,
                target_id,
                "location",
                title,
                url,
                aliases,
                direct_anchors=[alias for alias in aliases[: min(len(direct), 2)] if alias],
            )
            direct_count += 1
        if direct_count >= 12:
            return


def _instance_targets(
    inputs: OutlineInputs,
    evidence: SavedEvidence,
    root: SavedCapture,
    main_links: dict[str, list[int]],
) -> None:
    for capture in evidence.captures:
        snap = capture.snapshot
        role = snap.get("auxiliary_role")
        if role != "related_instance" and not (snap.get("entity_type") == "instance" and not role):
            continue
        box = snap.get("infobox", {})
        keys = dict.fromkeys(
            wiki_key(value) for value in (capture.url, str(box.get("_title", ""))) if value
        )
        indices = sorted({index for key in keys for index in main_links.get(key, [])})
        if not indices:
            continue
        blocks = root.snapshot["section_blocks"]
        listed_indices = [index for index in indices if is_instance_list_block(blocks[index])]
        instance_type = str(box.get("Type", "")).strip().lower()
        type_anchor = (
            inputs.add(evidence, capture, "field:infobox:Type")
            if instance_type in {"dungeon", "raid"}
            else None
        )
        typed_identity = {"instance_type": instance_type} if type_anchor else {}
        if role == "related_instance":
            if not listed_indices or type_anchor is None:
                continue
            target_id = snap["auxiliary_target_id"]
            name = _title(capture)
        else:
            target_id = snap["entity_id"]
            name = snap["name"]
        listed = [inputs.add(evidence, root, f"block:{i}") for i in listed_indices[:3]]
        direct = [alias for alias in listed if alias]
        location = wiki_key(str(box.get("Location", "")))
        same_location = location == wiki_key(str(root.snapshot["name"]))
        if role != "related_instance":
            other_indices = [index for index in indices if index not in listed_indices]
            if type_anchor and not listed_indices and not same_location:
                mapped = _mapped_instance_site(root, capture, other_indices, location)
                if mapped is not None:
                    other_indices.remove(mapped)
                    other_indices.insert(0, mapped)
                    same_location = True
            for index in other_indices[: 3 - len(direct)]:
                if alias := inputs.add(evidence, root, f"block:{index}"):
                    direct.append(alias)
        aliases = [*direct, type_anchor]
        location_anchor = None
        if same_location:
            location_anchor = inputs.add(evidence, capture, "field:infobox:Location")
            aliases.append(location_anchor)
        aliases.extend(
            inputs.add(evidence, capture, f"block:{i}")
            for i, _ in _blocks(capture, allowed=("lead",))[:2]
        )
        _add_target(
            inputs,
            target_id,
            "instance",
            name,
            capture.url,
            aliases,
            direct_anchors=direct,
            listed_anchors=[alias for alias in listed if alias],
            location_anchor=location_anchor,
            **typed_identity,
        )


def _mapped_instance_site(
    root: SavedCapture, instance: SavedCapture, indices: list[int], location: str
) -> int | None:
    # Older captures store infobox text without its link labels. Check the shortened
    # location against the canonical zone link and the independently mapped site.
    if (
        not location
        or not wiki_key(str(root.snapshot["name"])).startswith(f"{location} ")
        or instance.snapshot.get("parent_zone_id") != root.snapshot["entity_id"]
        or urlsplit(instance.url).netloc != urlsplit(root.url).netloc
    ):
        return None
    canonical = _canonical_links(instance)
    site_keys = set()
    zone_link = False
    for link in instance.snapshot.get("structured_links", []):
        if not isinstance(link, dict):
            continue
        url = urlsplit(urljoin(instance.url, str(link.get("href") or "")))
        if url.netloc != urlsplit(root.url).netloc or not url.path.startswith("/wiki/"):
            continue
        key = _canonical_key(wiki_key(url.path), canonical)
        if key == wiki_key(root.url):
            zone_link = True
        if "adventure_guide" in str(link.get("section_role", "")):
            site_keys.add(key)
    if not zone_link or not site_keys:
        return None
    return next(
        (
            index
            for index in indices
            if any(
                role in str(root.snapshot["section_blocks"][index].get("section_role", ""))
                for role in ("subregion", "subzone", "settlement")
            )
            and site_keys.intersection(_block_keys(root.snapshot["section_blocks"][index]))
        ),
        None,
    )


def _quest_targets(
    context: RunContext, inputs: OutlineInputs, evidence: SavedEvidence, owned: list[SavedCapture]
) -> None:
    quest_rows = _read_list(context, "discovery/zone_questline_card_metadata.json", "metadata")
    by_quest = _captured_quests(owned)
    by_title: dict[str, set[str]] = {}
    for anchor, quest_capture in by_quest.items():
        record = quest_capture.snapshot["quest_record"]
        for key in {wiki_key(quest_capture.url), wiki_key(record["quest_title"])}:
            by_title.setdefault(key, set()).add(anchor)
    storyline = [
        capture for capture in owned if capture.snapshot.get("auxiliary_role") == "storyline"
    ]
    story_links = (
        _quest_link_index(storyline)
        if storyline
        else _quest_link_index([inputs.root], section_markers=("quest", "storyline", "campaign"))
    )
    offered: set[str] = set()
    for row in quest_rows:
        if row.get("zone_id") != inputs.root.snapshot["entity_id"]:
            continue
        chain = row.get("chain_refs", [])
        anchor = next(
            (ref for ref in [row.get("start_anchor_ref"), *chain] if ref in by_quest),
            "",
        )
        capture = by_quest.get(anchor)
        if capture is None:
            continue
        _add_quest_target(
            inputs,
            evidence,
            capture,
            anchor,
            row["card_id"],
            _record_links(capture, story_links),
            arc_title=row.get("base_title", ""),
            story_records=_quest_story_context(by_quest, by_title, capture, chain),
        )
        offered.add(anchor)

    # Pick a representative for each source section before filling additional slots.
    # Source position gives stable candidate diversity and carries no precedence claim.
    candidates: list[
        tuple[tuple[int, int, str], str, str, SavedCapture, list[tuple[SavedCapture, int]]]
    ] = []
    for anchor, capture in by_quest.items():
        if anchor in offered:
            continue
        linked = _record_links(capture, story_links)
        if not linked:
            continue
        source, position = linked[0]
        block = source.snapshot["section_blocks"][position]
        rank = (int(bool(_BREADCRUMB.match(block["text"].strip()))), position, anchor)
        candidates.append((rank, str(block.get("section_role", "")), anchor, capture, linked))
    candidates.sort(key=lambda row: row[0])
    selected_sections: set[str] = set()
    selected: list[tuple[str, SavedCapture, list[tuple[SavedCapture, int]]]] = []
    extras: list[tuple[str, SavedCapture, list[tuple[SavedCapture, int]]]] = []
    for _, section, anchor, capture, linked in candidates:
        bucket = extras if section in selected_sections else selected
        bucket.append((anchor, capture, linked))
        selected_sections.add(section)
    for anchor, capture, linked in (selected + extras)[:_QUEST_INPUT_LIMIT]:
        _add_quest_target(
            inputs,
            evidence,
            capture,
            anchor,
            f"ql-{anchor}",
            linked,
            supplemental=True,
            story_records=_quest_story_context(by_quest, by_title, capture, []),
        )
    if len(candidates) > _QUEST_INPUT_LIMIT:
        inputs.gaps.append(
            f"{len(candidates) - _QUEST_INPUT_LIMIT} directly linked quest candidates were deferred at the outline input limit."
        )


def _captured_quests(captures: Iterable[SavedCapture]) -> dict[str, SavedCapture]:
    return {
        capture.snapshot["auxiliary_target_id"]: capture
        for capture in captures
        if capture.snapshot.get("auxiliary_role") == "quest"
        and capture.snapshot.get("auxiliary_target_id")
        and capture.snapshot.get("quest_record", {}).get("has_questbox")
        and capture.snapshot["quest_record"].get("quest_title")
    }


def _block_keys(block: dict[str, Any]) -> set[str]:
    return {
        wiki_key(value)
        for link in block.get("links", [])
        if isinstance(link, dict)
        for value in (link.get("canonical_path"), link.get("href"))
        if isinstance(value, str) and value
    }


def _quest_link_index(
    captures: Iterable[SavedCapture], *, section_markers: tuple[str, ...] = ()
) -> dict[str, list[tuple[SavedCapture, int]]]:
    linked: dict[str, list[tuple[SavedCapture, int]]] = {}
    for capture in captures:
        for index, block in enumerate(capture.snapshot.get("section_blocks", [])):
            section = (
                f"{block.get('parent_section_role', '')} {block.get('section_role', '')}".casefold()
            )
            if any(marker in section for marker in _IGNORE):
                continue
            if section_markers and not any(marker in section for marker in section_markers):
                continue
            for key in _block_keys(block):
                linked.setdefault(key, []).append((capture, index))
    return linked


def _record_links(
    capture: SavedCapture, index: dict[str, list[tuple[SavedCapture, int]]]
) -> list[tuple[SavedCapture, int]]:
    source_link = capture.snapshot["quest_record"].get("source_link") or capture.url
    return index.get(wiki_key(capture.url)) or index.get(wiki_key(source_link), [])


def _activity_section(block: dict[str, Any]) -> str:
    return str(block.get("section_role", "")).removesuffix("_edit").replace("_", " ")


def _zone_activity_sources(
    inputs: OutlineInputs, evidence: SavedEvidence, owned: list[SavedCapture]
) -> None:
    """Offer outdoor activity evidence alongside, and independently of, quest cards."""
    story = [capture for capture in owned if capture.snapshot.get("auxiliary_role") == "storyline"]
    linked = _quest_link_index([inputs.root, *story])
    quests = {wiki_key(capture.url): capture for capture in _captured_quests(owned).values()}
    unlocks: dict[str, list[tuple[SavedCapture, int]]] = {}
    for quest in quests.values():
        if not _record_links(quest, linked):
            continue
        for index, block in _blocks(quest, allowed=("lead", "notes")):
            if _UNLOCKS.search(block["text"]):
                for key in _block_keys(block):
                    unlocks.setdefault(key, []).append((quest, index))

    zone = re.escape(re.sub(r"^the\s+", "", inputs.root.snapshot["name"], flags=re.IGNORECASE))
    local_event = re.compile(rf"\b(?:in|within)\s+(?:the\s+)?{zone}\b", re.IGNORECASE)
    seen: set[str] = set()
    for capture in owned:
        role = capture.snapshot.get("auxiliary_role")
        if not role or role in {"storyline", "related_instance"}:
            continue
        key = wiki_key(capture.url)
        if key in seen or key in quests:
            continue
        blocks = _blocks(capture)
        definition = next(
            (
                (index, block)
                for index, block in blocks
                if _ACTIVITY_SECTION.match(_activity_section(block))
                or (
                    _activity_section(block) == "lead"
                    and _ACTIVITY_DESCRIPTION.search(block["text"])
                )
            ),
            None,
        )
        if definition is None:
            continue
        index, defining_block = definition
        relations = linked.get(key, [])
        if not relations and not local_event.search(defining_block["text"]):
            continue

        name = _title(capture)
        own_section = _activity_section(defining_block)
        own_positions = [
            position
            for position, block in blocks
            if position >= index and _activity_section(block) == own_section
        ]
        refs = [
            inputs.add(evidence, capture, f"block:{position}") for position in own_positions[:5]
        ]
        refs.extend(
            inputs.add(evidence, capture, f"block:{position}")
            for position, _ in _blocks(capture, allowed=("description",))[:2]
        )
        interactions = [
            position
            for position, block in blocks
            if block.get("parent_section_role") == "event_edit"
            and _PARTICIPATION.search(block["text"])
        ]
        refs.extend(
            inputs.add(evidence, capture, f"block:{position}") for position in interactions[:2]
        )
        starter = None
        relation_blocks: dict[str, tuple[SavedCapture, list[int]]] = {}
        for source, position in relations:
            relation_blocks.setdefault(source.digest, (source, []))[1].append(position)
        for source, points in list(relation_blocks.values())[:2]:
            section_blocks = source.snapshot["section_blocks"]
            first = next(
                (
                    position
                    for position in points
                    if _ACTIVITY_DETAILS.search(section_blocks[position]["text"])
                ),
                points[0],
            )
            window = [section_blocks[first]]
            activity_context = _ACTIVITY_DETAILS.search(window[0]["text"])
            if activity_context:
                role = window[0].get("section_role")
                parent = window[0].get("parent_section_role")
                for followup in section_blocks[first + 1 : first + 3]:
                    if (
                        followup.get("section_role") != role
                        or followup.get("parent_section_role") != parent
                    ):
                        break
                    window.append(followup)
            for position, block in enumerate(window, start=first):
                refs.append(inputs.add(evidence, source, f"block:{position}"))
                if activity_context and source is not inputs.root and starter is None:
                    starter = next(
                        (
                            quests[link_key]
                            for link in block.get("links", [])
                            if isinstance(link, dict)
                            and (link_key := wiki_key(str(link.get("href", "")))) in quests
                        ),
                        None,
                    )
        if starter is not None:
            refs.extend(_quest_refs(inputs, evidence, starter)[:4])
        unlocks_activity = re.compile(
            rf"{_UNLOCKS.pattern}[^.!?]*\b{re.escape(name)}\b", re.IGNORECASE
        )
        for quest, position in unlocks.get(key, [])[:2]:
            alias = inputs.add(evidence, quest, f"block:{position}")
            if alias and unlocks_activity.search(inputs.sources[alias].text):
                refs.append(alias)
        aliases = list(dict.fromkeys(ref for ref in refs if ref))
        if aliases:
            inputs.activities.append({"name": name, "url": capture.url, "evidence": aliases})
            seen.add(key)
        if len(inputs.activities) == _ACTIVITY_INPUT_LIMIT:
            break


def _quest_refs(inputs: OutlineInputs, evidence: SavedEvidence, capture: SavedCapture) -> list[str]:
    record = capture.snapshot["quest_record"]
    refs = [
        inputs.add(evidence, capture, f"block:{i}")
        for i, _ in _blocks(capture, allowed=("description",))[:2]
        + _blocks(capture, allowed=("lead", "objectives"))[:2]
    ]
    refs.extend(
        inputs.add(evidence, capture, f"field:quest_record:{name}")
        for name in ("quest_title", "start_npc", "start_location", "description")
        if record.get(name)
    )
    return [alias for alias in refs if alias]


def _quest_story_context(
    by_quest: dict[str, SavedCapture],
    by_title: dict[str, set[str]],
    capture: SavedCapture,
    chain: list[str],
) -> list[tuple[str, str, SavedCapture]]:
    record = capture.snapshot["quest_record"]
    anchors: dict[str, str] = {}
    for relation in ("previous", "next"):
        for title in record.get(relation, []):
            matches = by_title.get(wiki_key(title), set())
            if len(matches) == 1:
                anchors[next(iter(matches))] = relation
    for anchor in chain:
        anchors.setdefault(anchor, "same_arc")
    return [
        (anchor, relation, related)
        for anchor, relation in anchors.items()
        if (related := by_quest.get(anchor)) is not None
        and related != capture
        and related.snapshot["quest_record"].get("faction", "shared")
        in {"shared", record.get("faction", "shared")}
    ][:_QUEST_CONTEXT_LIMIT]


def _linked_quest_refs(
    inputs: OutlineInputs,
    evidence: SavedEvidence,
    capture: SavedCapture,
    linked: list[tuple[SavedCapture, int]],
) -> list[str]:
    """Require the named quest to survive clipping in a cited relationship block."""
    name = capture.snapshot["quest_record"]["quest_title"].split(" (", 1)[0].casefold()
    refs = []
    for source, i in linked:
        raw, _ = source.value(f"block:{i}")
        if name not in raw[:940].casefold():
            continue
        alias = inputs.add(evidence, source, f"block:{i}")
        if alias and name in inputs.sources[alias].text.casefold():
            refs.append(alias)
        if len(refs) >= 2:
            break
    return refs


def _add_quest_target(
    inputs: OutlineInputs,
    evidence: SavedEvidence,
    capture: SavedCapture,
    anchor: str,
    card_id: str,
    linked: list[tuple[SavedCapture, int]],
    *,
    arc_title: str = "",
    supplemental: bool = False,
    story_records: Sequence[tuple[str, str, SavedCapture]] = (),
) -> None:
    record = capture.snapshot["quest_record"]
    direct = _linked_quest_refs(inputs, evidence, capture, linked)
    if supplemental and not direct:
        return
    quest_refs = _quest_refs(inputs, evidence, capture)
    story_context: list[dict[str, Any]] = [
        {
            "quest_ref": ref,
            "relation": relation,
            "faction": related.snapshot["quest_record"].get("faction", "shared"),
            "evidence": _quest_refs(inputs, evidence, related),
        }
        for ref, relation, related in story_records
    ]
    previous = record.get("previous", [])
    extra = {
        "direct_anchors": direct,
        "faction": record.get("faction", "shared"),
        "previous": previous,
        "previous_mode": record.get("previous_mode", "unknown"),
        "arc_title": arc_title,
        "anchor_ref": anchor,
        "story_context": story_context,
    }
    if supplemental and previous:
        extra["allowed_entry_kinds"] = ["join"]
    _add_target(
        inputs,
        card_id,
        "quest",
        record["quest_title"],
        capture.url,
        direct + quest_refs + [alias for row in story_context for alias in row["evidence"]],
        **extra,
    )


def _instance_quest_sources(inputs: OutlineInputs, evidence: SavedEvidence) -> None:
    """Feed related quest excerpts to setup or activity prose without promising game access."""
    guide_links = _quest_link_index([inputs.root], section_markers=("quest",))
    instance_key = wiki_key(inputs.root.url)
    name = re.escape(_title(inputs.root).strip())
    entry_phrase = re.compile(
        rf"\b(?:(?:inside|within|into|enter)\s+(?:the\s+)?{name}\b|"
        rf"(?:dungeon|instance)\s+lead-in quest for\s+(?:the\s+)?{name}\b)",
        re.IGNORECASE,
    )
    for capture in _captured_quests(evidence.captures).values():
        guide_refs = _linked_quest_refs(
            inputs, evidence, capture, _record_links(capture, guide_links)
        )
        quest_links = _quest_link_index([capture], section_markers=("lead", "objectives"))
        objective_refs = [
            alias
            for source, index in quest_links.get(instance_key, [])[:2]
            if entry_phrase.search(source.value(f"block:{index}")[0][:940])
            and (alias := inputs.add(evidence, source, f"block:{index}"))
            and entry_phrase.search(inputs.sources[alias].text)
        ]
        direct_refs = guide_refs + objective_refs
        if not direct_refs:
            continue
        record = capture.snapshot["quest_record"]
        quest_name = record["quest_title"]
        own_refs = _quest_refs(inputs, evidence, capture)
        qualifiers = [inputs.sources[alias].text for alias in direct_refs + own_refs]
        optional = any(
            re.search(
                rf"\b{re.escape(quest_name)}\s*\(optional\)|\bis an? optional (?:dungeon )?(?:lead-in |breadcrumb )?quest\b",
                text,
                re.IGNORECASE,
            )
            for text in qualifiers
        )
        inputs.related_quests.append(
            {
                "name": quest_name,
                "url": capture.url,
                "faction": record.get("faction", "shared"),
                "optional": True if optional else None,
                "evidence": list(dict.fromkeys(direct_refs + own_refs)),
            }
        )
        if len(inputs.related_quests) >= _RELATED_QUEST_LIMIT:
            break
    if guide_links and not inputs.related_quests:
        inputs.gaps.append(
            "Instance quest guide links were captured, but no linked quest record established usable guidance."
        )
