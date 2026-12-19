"""Finish one original-source reading opportunity near the context preference.

The soft target is a preference for keeping later decisions useful; it is not
the hard input ceiling. This small controller prevents discovery from being
immediately followed by forced submission without reading its result. It owns no
budget, token counter or I/O. The host still measures every complete prospective
request, journals the exact delivered result, and enforces all existing limits.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal

from pipeline.research.wire import expand_source_records

WindowMode = Literal["normal", "await_original", "retry_smaller", "must_submit"]
OriginalTool = Literal["read_source", "read_context", "reread_evidence", "capture_wiki_page",
                       "inspect_roster", "inspect_story_structure", "inspect_media", "inspect_quest_fields",
                       "inspect_quest_offer_variant"]
_DOCUMENT_READ_TOOLS = frozenset({"read_source", "inspect_roster", "inspect_story_structure", "inspect_media"})
_ORIGINAL_TOOLS = _DOCUMENT_READ_TOOLS | {"read_context", "reread_evidence", "capture_wiki_page", "inspect_quest_fields",
                                         "inspect_quest_offer_variant"}
_LEAD_COLLECTIONS = {
    "search_sources": "results", "wiki_search": "results", "list_source_links": "links",
    "source_fields": "items", "quest_structure": "items", "find_in_source": "matches",
    "version_signals": "items",
}
_SUCCESS_STATUSES = frozenset({"accepted", "ok", "complete", "partial"})


def _usable_result(result: Mapping[str, Any]) -> bool:
    status = result.get("status")
    return status is None or isinstance(status, str) and status in _SUCCESS_STATUSES


def original_result_present(result: Mapping[str, Any]) -> bool:
    """Actual original text must have been delivered, not a snippet or hidden read."""
    if not _usable_result(result):
        return False
    units = result.get("units")
    if isinstance(units, dict) and "documents" in units:
        units = expand_source_records(units)
    return isinstance(units, list) and any(
        isinstance(unit, dict) and isinstance(unit.get("evidence_id"), str)
        and isinstance(unit.get("text"), str) and bool(unit["text"].strip())
        for unit in units
    )


def lead_result_present(name: str, result: Mapping[str, Any]) -> bool:
    """Recognize only fixed discovery shapes; their snippets remain non-evidence."""
    if not _usable_result(result) or name not in _LEAD_COLLECTIONS:
        return False
    values = result.get(_LEAD_COLLECTIONS[name])
    return bool(isinstance(values, list) and values) or (
        name == "version_signals" and bool(result.get("context_handles"))
    )


@dataclass(frozen=True)
class ReadRestriction:
    """Host-owned coordinates for the one permitted smaller retry.

    ``target`` is an original document ID or a context handle. Capture/reread
    callers construct this from their admitted capture or retained exact record;
    the model cannot supply a replacement target through its retry arguments.
    """

    tool_name: Literal["read_source", "read_context"]
    target: str
    start: int
    max_chars: int
    original_max_chars: int
    selection: str | None = None
    allow_selection_change: bool = False

    def __post_init__(self) -> None:
        if (self.tool_name not in {"read_source", "read_context"}
                or not isinstance(self.target, str) or not self.target.strip()
                or type(self.start) is not int or self.start < 0
                or type(self.max_chars) is not int or type(self.original_max_chars) is not int
                or not 0 < self.max_chars < self.original_max_chars
                or (self.selection is not None and not isinstance(self.selection, str))
                or type(self.allow_selection_change) is not bool
                or (self.tool_name == "read_context" and self.selection is not None)):
            raise ValueError("A smaller retry requires fixed original coordinates and a smaller positive allowance")

    @classmethod
    def from_read(cls, name: str, arguments: Mapping[str, Any], *, max_chars: int) -> ReadRestriction:
        if name not in _DOCUMENT_READ_TOOLS | {"read_context"}:
            raise ValueError("Capture and exact-reread retries require host-resolved original coordinates")
        return cls(
            tool_name="read_source" if name in _DOCUMENT_READ_TOOLS else "read_context",
            target=arguments["document_id" if name in _DOCUMENT_READ_TOOLS else "handle"],
            start=arguments["start"], max_chars=max_chars, original_max_chars=arguments["max_chars"],
            selection=arguments.get("selection") if name in _DOCUMENT_READ_TOOLS else None,
        )

    def validate_call(self, name: str, arguments: Mapping[str, Any]) -> None:
        target_key = "document_id" if self.tool_name == "read_source" else "handle"
        keys = {target_key, "start", "max_chars"} | ({"selection"} if self.tool_name == "read_source" else set())
        if (name != self.tool_name or arguments.keys() != keys or arguments.get(target_key) != self.target
                or arguments.get("start") != self.start or type(arguments.get("start")) is not int
                or (self.tool_name == "read_source" and arguments.get("selection") != self.selection)
                or type(arguments.get("max_chars")) is not int
                or not 0 < arguments["max_chars"] <= self.max_chars):
            raise ValueError("Smaller retry must use the offered original coordinates and reduced allowance")

    def tool_schema(self, original: Mapping[str, Any]) -> dict[str, Any]:
        result = deepcopy(dict(original))
        if result.get("name") != self.tool_name:
            raise ValueError("Smaller retry schema does not match its original read tool")
        properties = result["parameters"]["properties"]
        key = "document_id" if self.tool_name == "read_source" else "handle"
        properties[key] = {"type": "string", "enum": [self.target]}
        properties["start"] = {"type": "integer", "minimum": self.start, "maximum": self.start}
        properties["max_chars"] = {"type": "integer", "minimum": 1,
                                   "maximum": min(self.max_chars, properties["max_chars"].get("maximum", self.max_chars))}
        if self.tool_name == "read_source":
            properties["selection"] = ({"type": "null"} if self.selection is None
                                       else {"type": "string", "enum": [self.selection]})
        return result


@dataclass(frozen=True)
class ReadWindow:
    """Phase-local state reconstructed from the same delivered source actions.

    ``turns_remaining`` passed to ``tools`` includes the next decision; when
    passed to ``observe`` it excludes the just-completed decision. Neither
    method extends the host's phase or lifetime allowance.
    """

    mode: WindowMode = "normal"
    retry_used: bool = False
    restriction: ReadRestriction | None = None

    def __post_init__(self) -> None:
        if self.mode not in {"normal", "await_original", "retry_smaller", "must_submit"}:
            raise ValueError("Unknown original-reading window state")
        if (self.mode == "retry_smaller") != (self.restriction is not None):
            raise ValueError("A smaller-retry state requires its exact original restriction")
        if self.mode == "retry_smaller" and not self.retry_used:
            raise ValueError("A smaller-retry state must retain its consumed retry allowance")

    def force_submit(self) -> ReadWindow:
        return ReadWindow("must_submit", retry_used=self.retry_used)

    def tools(
        self, sources: Sequence[dict[str, Any]], terminal: dict[str, Any], *,
        above_soft: bool, turns_remaining: int,
    ) -> tuple[ReadWindow, list[dict[str, Any]]]:
        """Select schemas only; the full restricted request still needs admission."""
        if type(turns_remaining) is not int or turns_remaining <= 0:
            raise ValueError("No allocated model decision remains")
        window = self
        if turns_remaining == 1:
            window = self.force_submit()
        elif above_soft and self.mode == "normal":
            window = ReadWindow("await_original", retry_used=self.retry_used)
        if window.mode == "must_submit":
            return window, [deepcopy(terminal)]
        if window.mode == "normal":
            return window, deepcopy([*sources, terminal])
        if window.mode == "retry_smaller":
            assert window.restriction is not None
            selected = [window.restriction.tool_schema(tool) for tool in sources
                        if tool.get("name") == window.restriction.tool_name]
        else:
            selected = [deepcopy(tool) for tool in sources if tool.get("name") in _ORIGINAL_TOOLS]
        if not selected:
            return window.force_submit(), [deepcopy(terminal)]
        return window, [*selected, deepcopy(terminal)]

    def validate_call(self, name: str, arguments: Mapping[str, Any]) -> None:
        """Enforce source-call restrictions; terminal validation stays with host."""
        if self.mode == "must_submit":
            raise ValueError("Only terminal submission remains enabled")
        if self.mode == "await_original" and name not in _ORIGINAL_TOOLS:
            raise ValueError("Only original-source reading remains enabled")
        if self.mode == "retry_smaller":
            assert self.restriction is not None
            self.restriction.validate_call(name, arguments)

    def observe(
        self, name: str, arguments: Mapping[str, Any], result: Mapping[str, Any], *,
        offered: bool, oversized: bool, above_soft: bool, turns_remaining: int,
        smaller_retry: ReadRestriction | None = None,
    ) -> ReadWindow:
        """Advance from the exact delivered result, on live execution or replay.

        A durable oversized capture may have admitted a document, but its small
        delivered lead/error contains no factual source text. The host supplies
        retry coordinates for that same capture, rather than capturing it again.
        """
        if type(turns_remaining) is not int or turns_remaining < 0:
            raise ValueError("Remaining allocated model decisions must be nonnegative")
        if self.mode == "must_submit":
            return self
        if self.mode != "normal" and name not in _ORIGINAL_TOOLS:
            return self.force_submit()
        if name in _ORIGINAL_TOOLS:
            if oversized:
                if (not self.retry_used and smaller_retry is not None and turns_remaining >= 2):
                    if name in _DOCUMENT_READ_TOOLS | {"read_context"}:
                        # An ordinary retry cannot switch its document, context,
                        # selection or offset. Capture/reread coordinates come
                        # from the host's retained original result/record.
                        expected_tool = "read_source" if name in _DOCUMENT_READ_TOOLS else "read_context"
                        if (smaller_retry.tool_name != expected_tool
                                or smaller_retry.target != arguments.get("document_id" if name in _DOCUMENT_READ_TOOLS else "handle")
                                or smaller_retry.start != arguments.get("start")
                                or (name in _DOCUMENT_READ_TOOLS and not smaller_retry.allow_selection_change
                                    and smaller_retry.selection != arguments.get("selection"))
                                or smaller_retry.original_max_chars != arguments.get("max_chars")):
                            raise ValueError("Smaller retry changes the original read coordinates")
                    return ReadWindow("retry_smaller", retry_used=True, restriction=smaller_retry)
                return self.force_submit()
            if self.mode != "normal" or above_soft:
                # Success, empty and unavailable all consume this one attempt.
                # Only actual delivered originals can supply factual support.
                return self.force_submit()
            return self
        if above_soft:
            if offered and lead_result_present(name, result) and turns_remaining >= 2:
                return ReadWindow("await_original", retry_used=self.retry_used)
            return self.force_submit()
        return self
