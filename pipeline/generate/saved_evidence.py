"""Resolve evidence to immutable excerpts in the source material captured for a run."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from pipeline.contracts.models import SourcePointer

_LOCATOR = re.compile(r"capture:([a-f0-9]{64})/(block:\d+|field:.+):(\d+):(\d+)$")
_QUEST_FACTION = re.compile(r"^(Alliance|Horde|Neutral) quests\s*$", re.I)
_EXPANSION_MARKER = re.compile(r"^This section concerns content related to (.+?)\s*\.$", re.I)


def content_digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


@dataclass(frozen=True)
class SavedCapture:
    snapshot: dict[str, Any]
    digest: str

    @property
    def url(self) -> str:
        return str(self.snapshot["url"])

    def value(self, coordinate: str) -> tuple[str, str]:
        if coordinate.startswith("block:"):
            index = int(coordinate.removeprefix("block:"))
            blocks = self.snapshot["section_blocks"]
            block = blocks[index]
            role = str(block.get("section_role", ""))
            parent = str(block.get("parent_section_role", ""))
            context = list(dict.fromkeys(part for part in (parent, role) if part))
            expansion = faction = None
            for prior in reversed(blocks[: index + 1]):
                if (
                    prior.get("section_role", "") != role
                    or prior.get("parent_section_role", "") != parent
                ):
                    break
                text = str(prior.get("text", "")).strip()
                if expansion is None and (marker := _EXPANSION_MARKER.fullmatch(text)):
                    expansion = marker[1]
                if (
                    faction is None
                    and "quest_guide" in role
                    and (marker := _QUEST_FACTION.fullmatch(text))
                ):
                    faction = marker[1]
            if expansion:
                context.append(f"expansion marker: {expansion}")
            if faction:
                context.append(f"{faction} quests")
            return block["text"], " / ".join(context)
        _, group, name = coordinate.split(":", 2)
        item = self.snapshot[group][name]
        if not isinstance(item, str):
            raise ValueError(f"Captured field {coordinate} is not text")
        return item, f"{group} / {name}"

    def linked_names(self, coordinate: str, excerpt: str) -> str:
        if not coordinate.startswith("block:"):
            return ""
        block = self.snapshot["section_blocks"][int(coordinate.removeprefix("block:"))]
        role = str(block.get("section_role", ""))
        if not any(term in role for term in ("denizens", "encounters", "bosses", "quest_guide")):
            return ""
        names = dict.fromkeys(
            link["anchor_text"]
            for link in block.get("links", [])
            if isinstance(link.get("anchor_text"), str) and link["anchor_text"] in excerpt
        )
        return " | ".join(list(names)[:12])


@dataclass(frozen=True)
class SavedExcerpt:
    pointer: SourcePointer
    text: str
    section: str
    url: str
    source_role: str
    linked_names: str


class SavedEvidence:
    def __init__(self, snapshots: list[dict[str, Any]]) -> None:
        self.captures: list[SavedCapture] = []
        self._by_key: dict[tuple[str, str, str], SavedCapture] = {}
        for snapshot in snapshots:
            source_id = str(snapshot.get("source_id", ""))
            revision = str(snapshot.get("revision_id", ""))
            if not source_id or not revision or not snapshot.get("url"):
                continue
            material = {
                key: snapshot.get(key)
                for key in (
                    "url",
                    "revision_id",
                    "body",
                    "section_blocks",
                    "infobox",
                    "quest_record",
                    "parse_html",
                )
            }
            digest = content_digest(material)
            capture = SavedCapture(snapshot, digest)
            if (source_id, revision, digest) not in self._by_key:
                self.captures.append(capture)
            self._by_key[source_id, revision, digest] = capture

    def excerpt(self, capture: SavedCapture, coordinate: str, *, limit: int = 960) -> SavedExcerpt:
        raw, section = capture.value(coordinate)
        left = len(raw) - len(raw.lstrip())
        right = len(raw.rstrip())
        if right - left > limit:
            prefix = raw[left : left + limit]
            boundaries = list(re.finditer(r"[.!?](?=\s)", prefix))
            right = left + (boundaries[-1].end() if boundaries else prefix.rfind(" "))
        if right <= left:
            raise ValueError(f"No usable text at {coordinate}")
        excerpt = raw[left:right]
        return SavedExcerpt(
            pointer=SourcePointer(
                source_id=capture.snapshot["source_id"],
                revision_id=capture.snapshot["revision_id"],
                locator=f"capture:{capture.digest}/{coordinate}:{left}:{right}",
                excerpt_hash=f"sha256:{sha256(excerpt.encode()).hexdigest()}",
            ),
            text=excerpt,
            section=section,
            url=capture.url,
            source_role=str(capture.snapshot.get("auxiliary_role") or "primary"),
            linked_names=capture.linked_names(coordinate, excerpt),
        )

    def resolve(self, pointer: SourcePointer) -> SavedExcerpt:
        match = _LOCATOR.fullmatch(pointer.locator)
        if not match:
            raise ValueError("Expected a capture-owned evidence locator")
        digest, coordinate, start, stop = match.groups()
        try:
            capture = self._by_key[pointer.source_id, pointer.revision_id, digest]
            raw, section = capture.value(coordinate)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError("Evidence capture or location is unavailable") from exc
        if not 0 <= int(start) < int(stop) <= len(raw):
            raise ValueError("Evidence span is outside its captured source")
        excerpt = raw[int(start) : int(stop)]
        if pointer.excerpt_hash != f"sha256:{sha256(excerpt.encode()).hexdigest()}":
            raise ValueError("Evidence excerpt does not match its fingerprint")
        return SavedExcerpt(
            pointer,
            excerpt,
            section,
            capture.url,
            str(capture.snapshot.get("auxiliary_role") or "primary"),
            capture.linked_names(coordinate, excerpt),
        )

    def narrow(self, pointer: SourcePointer, quote: str) -> SourcePointer:
        """Find a unique quote, retaining the capture's original whitespace and quote marks."""
        saved = self.resolve(pointer)
        quote = quote.strip()
        words = [re.escape(word) for word in quote.split()]
        pattern = r"\s+".join(words)
        pattern = re.sub("['’]", "['’]", pattern)
        pattern = re.sub('[“”"]', '["“”]', pattern)
        matches = list(re.finditer(pattern, saved.text)) if pattern else []
        if len(matches) != 1:
            raise ValueError("Reviewed quote must occur exactly once in the cited excerpt")
        match = matches[0]
        prefix, offset, _ = pointer.locator.rsplit(":", 2)
        left = int(offset) + match.start()
        text = match.group()
        return pointer.model_copy(
            update={
                "locator": f"{prefix}:{left}:{left + len(text)}",
                "excerpt_hash": f"sha256:{sha256(text.encode()).hexdigest()}",
            }
        )
