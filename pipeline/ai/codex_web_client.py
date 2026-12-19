"""Direct, subscription-backed structured web sessions for fresh AAG work.

This is deliberately separate from the one-host-action research bridge. Native
search is real tool activity, and aggregate session usage is not prompt usage.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from pipeline.ai.codex_image_inputs import (
    PREPARED_IMAGE_SCHEMA,
    image_delivery,
    image_payload,
    retain_images,
    verify_retained_images,
)
from pipeline.ai.codex_research_client import (
    AAG_COMPARISON_CLI_SHA256,
    AAG_COMPARISON_CLI_VERSION,
    AAG_COMPARISON_EFFORT,
    CODEX_MODEL,
    DEFAULT_TOOL_ISOLATION_SETTINGS,
    EXPERIMENTAL_WRITER_MODEL,
    QUALIFIED_DESKTOP_CLI_VERSION,
    WRITER_MODEL_EXPERIMENT,
    CodexResearchClient,
    _redacted,
    qualified_cli_builds,
)
from pipeline.ai.research_tokens import CodexTokenEstimate, codex_image_token_estimate
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import (
    OutcomeUnknown,
    ResearchRuntimeError,
    atomic_bytes,
    atomic_json,
    canonical_bytes,
    digest,
    run_lock,
    safe_id,
)
from pipeline.research.visual_evidence import image_input_profile

WEB_EXECUTION_PROFILE = "aag_web_execution.v1"
TRIAL_WEB_EXECUTION_PROFILE = "aag_web_execution.v2"
TRIAL_PROFILE = "aag_editorial_alignment_trial.v1"
TRIAL_RECEIPT_SCHEMA = "aag_web_receipt.v2"
SOURCE_URL_SANITATION = "completed_web_search_result_thumbnail_images_openai_static_rsc_1.v1"
SOURCE_URL_OMISSION = "__AAG_SOURCE_URL_OMITTED_V2__"
READER_EXECUTION_PROFILE = "aag_reader_execution.v1"
IMAGE_EXECUTION_PROFILE = "aag_image_execution.v1"
IMAGE_WEB_EXECUTION_PROFILE = "aag_image_web_execution.v1"
IMAGE_RECEIPT_SCHEMA = "aag_image_receipt.v1"
WEB_SESSION_RESERVATION = 500_000
EXPERIMENTAL_WRITER_ROLES = ("diagnostic_writer", "diagnostic_correction_writer")
AAG_COMPARISON_RESPONSE_FORMATS = ("prose", "json")
AAG_COMPARISON_WEB_PROFILES = (TRIAL_WEB_EXECUTION_PROFILE, IMAGE_WEB_EXECUTION_PROFILE)
GAZETTEER_CHECKER_PROFILE = "aag_gazetteer_checker.v1"
GAZETTEER_READER_PROFILE = "aag_gazetteer_reader.v1"
GAZETTEER_STRUCTURED_PROFILES = (GAZETTEER_CHECKER_PROFILE, GAZETTEER_READER_PROFILE)


def _image_profile(profile: str) -> bool:
    return profile in {IMAGE_EXECUTION_PROFILE, IMAGE_WEB_EXECUTION_PROFILE}


def _sanitized_profile(profile: str) -> bool:
    return profile in {TRIAL_WEB_EXECUTION_PROFILE, IMAGE_WEB_EXECUTION_PROFILE, GAZETTEER_CHECKER_PROFILE}


def _has_omission_marker(value: Any) -> bool:
    if isinstance(value, str):
        return SOURCE_URL_OMISSION in value
    if isinstance(value, dict):
        return any(_has_omission_marker(key) or _has_omission_marker(item) for key, item in value.items())
    return isinstance(value, list) and any(_has_omission_marker(item) for item in value)


def _bytes_have_omission_marker(raw: bytes) -> bool:
    if SOURCE_URL_OMISSION.encode() in raw:
        return True
    # Decode JSON escapes too: returned text must not smuggle an existing marker.
    for line in raw.splitlines():
        try:
            if _has_omission_marker(json.loads(line)):
                return True
        except (ValueError, UnicodeError):
            continue
    return False


def _qualified_thumbnail_event(event: dict[str, Any]) -> bool:
    """The installed CLI's observed shape, not a recursive URL exemption."""
    if set(event) != {"type", "item"} or event.get("type") != "item.completed":
        return False
    item = event.get("item")
    if (not isinstance(item, dict) or item.get("type") != "web_search"
            or not isinstance(item.get("id"), str) or not re.fullmatch(r"call_[0-9a-f]{32}", item["id"])
            or not {"id", "type", "action", "results"} <= set(item)
            or not set(item) <= {"id", "type", "action", "query", "results"}
            or not isinstance(item["results"], list)):
        return False
    action = item["action"]
    if not isinstance(action, dict):
        return False
    expected = {"search": {"type", "query"}, "open_page": {"type", "url"}}
    single_action = (isinstance(action.get("type"), str) and set(action) == expected.get(action["type"])
        and all(isinstance(value, str) for value in action.values()))
    queries = action.get("queries")
    batch_search = (action.get("type") == "search" and set(action) == {"type", "queries"}
        and isinstance(queries, list) and bool(queries)
        and all(isinstance(query, str) and query.strip() for query in queries))
    if not (single_action or batch_search) or ("query" in item and not isinstance(item["query"], str)):
        return False
    keys = {"type", "ref_id", "url", "title", "snippet", "domain", "thumbnail_url"}
    return all(isinstance(result, dict) and result.get("type") == "text_result"
               and {"type", "ref_id", "url", "title", "snippet", "domain"} <= set(result)
               and set(result) <= keys and all(isinstance(value, str) for value in result.values())
               for result in item["results"])


def _eligible_thumbnail(value: str) -> bool:
    # A single opaque asset segment rules out controls, escapes, user information,
    # encoded authority tricks, queries and fragments before URL parsing.
    if not re.fullmatch(r"https://images[.]openai[.]com(?::443)?/static-rsc-1/[A-Za-z0-9_-]+", value):
        return False
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.hostname != "images.openai.com" or parsed.port not in {None, 443}
            or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment):
        return False
    asset = parsed.path.removeprefix("/static-rsc-1/").encode()
    credential_match = rb"sk-[A-Za-z0-9_-]{12,}"
    return bool(re.search(credential_match, asset)) and not _redacted(re.sub(credential_match, b"", asset))[1]


def _omission_marker(entry: dict[str, Any]) -> str:
    return SOURCE_URL_OMISSION + ":" + digest({key: entry[key] for key in (
        "event_index", "item_id", "json_pointer", "reason", "original_byte_sha256")})


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate native JSON member")
        result[key] = value
    return result


@dataclass(frozen=True)
class _NativeJsonObject:
    """Keep object pairs until the one qualified CLI ID envelope is resolved."""
    pairs: list[tuple[str, Any]]


def _strict_native_value(value: Any) -> Any:
    if isinstance(value, _NativeJsonObject):
        return _unique_json_object([(key, _strict_native_value(item)) for key, item in value.pairs])
    if isinstance(value, list):
        return [_strict_native_value(item) for item in value]
    return value


def _trial_native_event(raw: bytes) -> Any:
    """Normalize only observed ordered item_N/call_hex web-search IDs in V2.

    The CLI repeats its wrapper ID and native call ID in the same item object.
    Every other member remains pair-preserving until strict recursive decoding.
    """
    value = json.loads(raw, object_pairs_hook=_NativeJsonObject)
    if not isinstance(value, _NativeJsonObject) or len(value.pairs) != 2 or set(key for key, _ in value.pairs) != {"type", "item"}:
        return _strict_native_value(value)
    outer = dict(value.pairs)
    kind, item = outer["type"], outer["item"]
    keys = [key for key, _ in item.pairs] if isinstance(item, _NativeJsonObject) else []
    expected = ["id", "type", "id", "query", "action"]
    if kind == "item.completed":
        expected = [*expected, "results"]
    if not isinstance(kind, str) or kind not in {"item.started", "item.completed"} or keys != expected:
        return _strict_native_value(value)
    assert isinstance(item, _NativeJsonObject)
    wrapper_id, item_type, call_id, query, action = [part for _, part in item.pairs[:5]]
    if (item_type != "web_search" or not isinstance(wrapper_id, str)
            or not re.fullmatch(r"item_(?:0|[1-9][0-9]*)", wrapper_id)
            or not isinstance(call_id, str) or not re.fullmatch(r"call_[0-9a-f]{32}", call_id)
            or not isinstance(query, str) or _sensitive_decoded_strings(wrapper_id)
            or _has_omission_marker(wrapper_id)):
        return _strict_native_value(value)
    action = _strict_native_value(action)
    if not isinstance(action, dict):
        return _strict_native_value(value)
    if kind == "item.completed":
        results = item.pairs[-1][1]
        if not isinstance(results, list) or not all(isinstance(part, _NativeJsonObject) for part in results):
            return _strict_native_value(value)
    # Action semantics do not affect the safe ID discard. Retain the entire
    # action object for strict decoding/scanning; URL exceptions are qualified
    # separately by _qualified_thumbnail_event, never by this envelope repair.
    # The only discarded value is a scanned, grammar-constrained native wrapper
    # ID. Retain call_id, query, action and every result for unchanged scanning.
    normalized = _NativeJsonObject(item.pairs[1:])
    return _strict_native_value(_NativeJsonObject([(key, normalized if key == "item" else part)
                                                  for key, part in value.pairs]))


def _sensitive_decoded_strings(value: Any) -> bool:
    if isinstance(value, str):
        return _redacted(value.encode("utf-8"))[1]
    if isinstance(value, dict):
        return any(_sensitive_decoded_strings(key) or _sensitive_decoded_strings(item) for key, item in value.items())
    return isinstance(value, list) and any(_sensitive_decoded_strings(item) for item in value)


def _trial_json_rejected(raw: str | bytes) -> bool:
    """Check embedded JSON before ordinary parsing can discard members."""
    try:
        # First distinguish ordinary prose from JSON. The second decode must
        # reject repeated members, including escaped spellings of the same key.
        json.loads(raw)
    except (ValueError, UnicodeError):
        return False
    try:
        value = json.loads(raw, object_pairs_hook=_unique_json_object)
        return _has_omission_marker(value) or _redacted(canonical_bytes(value))[1] or _sensitive_decoded_strings(value)
    except (ValueError, UnicodeError):
        return True


def _trial_message_json_rejected(event: Any) -> bool:
    if not isinstance(event, dict) or not str(event.get("type", "")).startswith("item."):
        return False
    item = event.get("item")
    return (isinstance(item, dict) and item.get("type") == "agent_message"
            and isinstance(item.get("text"), str) and _trial_json_rejected(item["text"]))


def _sanitize_trial_stdout(raw: bytes) -> tuple[bytes, dict[str, Any], bool]:
    """Drop an entire eligible leaf; original URLs never enter the receipt."""
    entries: list[dict[str, Any]] = []
    transformed: list[bytes] = []
    rejected = _bytes_have_omission_marker(raw)
    event_index = -1
    for line in raw.splitlines(keepends=True):
        if not line.strip():
            transformed.append(line)
            continue
        event_index += 1
        try:
            event = _trial_native_event(line)
            # Normalize the qualified native IDs and escapes before the unchanged
            # scanner. Other duplicates/nonfinite values/invalid Unicode fail.
            canonical_bytes(event)
        except (ValueError, UnicodeError):
            rejected = True
            transformed.append(line)
            continue
        rejected = rejected or _trial_message_json_rejected(event)
        changed: list[dict[str, Any]] = []
        if not rejected and isinstance(event, dict) and _qualified_thumbnail_event(event):
            for index, result in enumerate(event["item"]["results"]):
                url = result.get("thumbnail_url")
                if isinstance(url, str) and _eligible_thumbnail(url):
                    entry = {"event_index": event_index, "item_id": event["item"]["id"],
                        "json_pointer": f"/item/results/{index}/thumbnail_url", "reason": SOURCE_URL_SANITATION,
                        "original_byte_sha256": sha256(url.encode("utf-8")).hexdigest()}
                    result["thumbnail_url"] = _omission_marker(entry)
                    changed.append(entry)
        if changed:
            for entry in changed:
                entry["transformed_event_sha256"] = digest(event)
            entries.extend(changed)
        transformed.append(canonical_bytes(event) + b"\n")
    stdout = b"".join(transformed)
    return stdout, {"schema_version": "aag_source_url_sanitation.v1", "rule": SOURCE_URL_SANITATION,
        "entries": entries, "transformed_stdout_sha256": sha256(stdout).hexdigest()}, rejected


def _validate_sanitation_map(stdout: bytes, receipt: dict[str, Any]) -> None:
    evidence = receipt.get("source_url_sanitation")
    if (not isinstance(evidence, dict) or set(evidence) != {"schema_version", "rule", "entries", "transformed_stdout_sha256"}
            or evidence.get("schema_version") != "aag_source_url_sanitation.v1"
            or evidence.get("rule") != SOURCE_URL_SANITATION
            or evidence.get("transformed_stdout_sha256") != sha256(stdout).hexdigest()
            or receipt.get("source_url_sanitation_sha256") != digest(evidence)
            or not isinstance(evidence.get("entries"), list)):
        raise ResearchRuntimeError("Saved source URL sanitation map changed")
    # Independently repeat V2 outer-event checks: the recorded rejection flag
    # cannot prove that permissive JSON decoding discarded no earlier member.
    events: list[dict[str, Any]] = []
    try:
        for line in stdout.decode("utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line, object_pairs_hook=_unique_json_object)
            if (not isinstance(event, dict) or _redacted(canonical_bytes(event))[1]
                    or _sensitive_decoded_strings(event)):
                raise ValueError("Invalid or sensitive native event")
            events.append(event)
    except (ValueError, UnicodeError) as exc:
        raise ResearchRuntimeError("Saved native event contains ambiguous JSON or prohibited decoded material") from exc
    if any(_trial_message_json_rejected(event) for event in events):
        raise ResearchRuntimeError("Native agent message contains ambiguous JSON or prohibited decoded material")
    seen: set[tuple[int, str]] = set()
    reconstructed = deepcopy(events)
    for entry in evidence["entries"]:
        if (not isinstance(entry, dict) or set(entry) != {"event_index", "item_id", "json_pointer", "reason",
                "original_byte_sha256", "transformed_event_sha256"}
                or type(entry.get("event_index")) is not int or not 0 <= entry["event_index"] < len(events)
                or entry.get("reason") != SOURCE_URL_SANITATION
                or not isinstance(entry.get("original_byte_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["original_byte_sha256"])
                or not isinstance(entry.get("json_pointer"), str)):
            raise ResearchRuntimeError("Saved source URL sanitation entry is invalid")
        pointer = re.fullmatch(r"/item/results/(0|[1-9][0-9]*)/thumbnail_url", entry["json_pointer"])
        event = events[entry["event_index"]]
        if (pointer is None or not _qualified_thumbnail_event(event)
                or entry["item_id"] != event["item"]["id"] or entry["transformed_event_sha256"] != digest(event)
                or (entry["event_index"], entry["json_pointer"]) in seen):
            raise ResearchRuntimeError("Saved source URL sanitation event binding changed")
        result_index = int(pointer[1])
        if (result_index >= len(event["item"]["results"])
                or event["item"]["results"][result_index].get("thumbnail_url") != _omission_marker(entry)):
            raise ResearchRuntimeError("Saved source URL sanitation leaf binding changed")
        seen.add((entry["event_index"], entry["json_pointer"]))
        reconstructed[entry["event_index"]]["item"]["results"][result_index]["thumbnail_url"] = "omitted"
    if _has_omission_marker(reconstructed):
        raise ResearchRuntimeError("Native output contains an unbound source URL omission marker")


@dataclass(frozen=True)
class WebSessionResult:
    value: dict[str, Any]
    usage: dict[str, int]
    receipt_path: Path
    request_fingerprint: str
    source_events: tuple[dict[str, Any], ...]
    replayed: bool
    image_delivery: dict[str, Any] | None = None


class WebSessionOutputError(ResearchRuntimeError):
    """Acknowledged usage is known even when the response is unusable."""

    def __init__(self, message: str, usage: dict[str, int], *, receipt_path: Path | None = None,
                 repairable: bool = False) -> None:
        super().__init__(message)
        self.usage = usage
        self.receipt_path = receipt_path
        self.repairable = repairable


def _decode_events(raw: bytes) -> tuple[list[dict[str, Any]], list[str]]:
    events: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeError as exc:
        raise OutcomeUnknown("Native event stream is not complete UTF-8") from exc
    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("nonobject event")
            events.append(event)
        except ValueError:
            errors.append("Native stream contains an invalid JSON event")
    return events, errors


def _terminal_usage(events: list[dict[str, Any]]) -> dict[str, int]:
    complete = [event for event in events if event.get("type") == "turn.completed"]
    if len(complete) != 1:
        raise OutcomeUnknown("Native session has no unique completed-turn usage acknowledgement")
    value = complete[0].get("usage") or {}
    if not isinstance(value, dict):
        raise OutcomeUnknown("Native session has invalid terminal usage object")
    result: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "cached_input_tokens"):
        item = value.get(key, 0 if key == "cached_input_tokens" else None)
        if type(item) is not int or item < 0:
            raise OutcomeUnknown("Native session has invalid or missing terminal usage")
        result[key] = item
    if result["cached_input_tokens"] > result["input_tokens"]:
        raise OutcomeUnknown("Native cached usage exceeds reported input")
    for key in ("cache_write_input_tokens", "reasoning_output_tokens"):
        if key in value:
            item = value[key]
            ceiling = result["input_tokens"] if key == "cache_write_input_tokens" else result["output_tokens"]
            if type(item) is not int or not 0 <= item <= ceiling:
                raise OutcomeUnknown("Native detailed token usage is invalid")
            result[key] = item
    return result


def parse_web_exec_jsonl(raw: bytes, *, allow_web: bool, execution_profile: str = WEB_EXECUTION_PROFILE,
                        plain_final: bool = False
                        ) -> tuple[dict[str, Any], dict[str, int], tuple[dict[str, Any], ...]]:
    """Parse content only after recovering independently acknowledged usage.

    Errors after a known terminal usage event are content/execution failures,
    rather than a claim that the invocation's token charge is unknown.
    """
    events, errors = _decode_events(raw)
    usage = _terminal_usage(events)

    def fail(message: str, *, repairable: bool = False) -> NoReturn:
        raise WebSessionOutputError(message, usage, repairable=repairable)

    if errors:
        fail(errors[0])
    completed_index = next(i for i, e in enumerate(events) if e.get("type") == "turn.completed")
    source_items: dict[str, dict[str, Any]] = {}
    # The comparison CLI can emit a bare webrun marker before its actual web
    # actions. It carries no source evidence and cannot authorize other tools.
    comparison_web = allow_web and (
        (plain_final and execution_profile in AAG_COMPARISON_WEB_PROFILES)
        or (not plain_final and execution_profile == GAZETTEER_CHECKER_PROFILE))
    completed_search = comparison_web and any(
        e.get("type") == "item.completed" and isinstance(e.get("item"), dict)
        and e["item"].get("type") == "web_search" for e in events[:completed_index]
    )
    allowed_events = {"thread.started", "turn.started", "turn.completed", "item.started", "item.updated", "item.completed"}
    for index, event in enumerate(events):
        kind = event.get("type")
        item = event.get("item", {})
        fallback = (kind == "item.completed" and isinstance(item, dict) and item.get("type") == "error"
                    and str(item.get("message", "")).startswith("Falling back from WebSockets to HTTPS transport."))
        if kind == "error" or fallback:
            message = str(item.get("message", "") if fallback else event.get("message", ""))
            if (index < completed_index and (fallback or "reconnecting" in message.casefold())
                    and not re.search(r"quota|credit|billing|auth|permission|forbidden", message, re.I)):
                continue
            fail("Native session reported an unresolved error")
        if kind not in allowed_events:
            fail(f"Unexpected native event type: {kind}")
        if str(kind).startswith("item."):
            if not isinstance(item, dict):
                fail("Native item is not an object")
            item_kind = item.get("type")
            if item_kind == "web_search" and allow_web:
                identity = item.get("id")
                if not isinstance(identity, str) or not identity:
                    fail("Native web event has no stable item identity")
                # Started/updated/completed are one native action, not three.
                source_items[identity] = ({**deepcopy(item), "origin": "native_observed_event"}
                    if _sanitized_profile(execution_profile) else {"origin": "native_observed_event", **deepcopy(item)})
            elif (completed_search and kind == "item.completed" and index < completed_index
                  and set(event) == {"type", "item"} and set(item) == {"id", "type", "tool"}
                  and item_kind == "tool_call" and item["tool"] == "webrun"
                  and isinstance(item["id"], str) and item["id"].strip()):
                continue
            elif item_kind not in {"agent_message", "reasoning"}:
                fail(f"Native session attempted an unqualified tool: {item_kind}")
    messages = [e["item"].get("text") for e in events if e.get("type") == "item.completed"
                and isinstance(e.get("item"), dict) and e["item"].get("type") == "agent_message"]
    if not messages or not isinstance(messages[-1], str):
        fail("Native session completed without a final structured message")
    if plain_final:
        if not messages[-1].strip():
            fail("Native session completed with empty prose")
        return {"response": messages[-1]}, usage, tuple(source_items.values())
    try:
        value = json.loads(messages[-1])
    except (ValueError, TypeError):
        fail("Native final message is not valid JSON", repairable=True)
    if not isinstance(value, dict):
        fail("Native final JSON is not an object", repairable=True)
    return value, usage, tuple(source_items.values())


def _receipt_bytes(receipt: dict[str, Any], key: str) -> bytes | None:
    encoded = receipt.get(f"{key}_base64")
    if encoded is None:
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ResearchRuntimeError("Saved native receipt encoding changed") from exc
    if sha256(raw).hexdigest() != receipt.get(f"{key}_sha256"):
        raise ResearchRuntimeError("Saved native receipt bytes changed")
    return raw


def _validate_recorded_result(request: dict[str, Any], receipt: dict[str, Any], receipt_path: Path,
                              *, replayed: bool) -> WebSessionResult:
    fingerprint = digest(request)
    if receipt.get("request_fingerprint") != fingerprint:
        raise ResearchRuntimeError("Saved web response belongs to another request")
    stdout = _receipt_bytes(receipt, "stdout")
    stderr = _receipt_bytes(receipt, "stderr")
    final = _receipt_bytes(receipt, "final")
    if stdout is None or stderr is None:
        raise OutcomeUnknown("Native response has no complete output receipt")
    events, _ = _decode_events(stdout)
    usage = _terminal_usage(events)

    def fail(message: str, *, repairable: bool = False) -> NoReturn:
        raise WebSessionOutputError(message, usage, receipt_path=receipt_path, repairable=repairable)

    if receipt.get("redacted") or receipt.get("returncode") != 0 or receipt.get("timeout"):
        fail("Native invocation completed with a process/redaction failure")
    execution = request["execution"]
    if _sanitized_profile(execution.get("profile")):
        trial = execution["profile"] == TRIAL_WEB_EXECUTION_PROFILE
        if ((trial and execution.get("trial_profile") != TRIAL_PROFILE)
                or (not trial and "trial_profile" in execution)
                or execution.get("source_url_sanitation") != SOURCE_URL_SANITATION
                or execution.get("allow_web") is not True
                or receipt.get("schema_version") != (IMAGE_RECEIPT_SCHEMA if _image_profile(execution["profile"])
                                                     else TRIAL_RECEIPT_SCHEMA)
                or type(receipt.get("sanitation_rejected")) is not bool):
            fail("Native trial execution/receipt profile is unqualified")
        if (receipt["sanitation_rejected"] or _bytes_have_omission_marker(stderr)
                or (final is not None and (_bytes_have_omission_marker(final) or _trial_json_rejected(final)))):
            fail("Native output contains an unsupported sanitation shape or preexisting source URL omission marker")
        _validate_sanitation_map(stdout, receipt)
        if any(_redacted(raw)[1] for raw in (stdout, stderr, final or b"", canonical_bytes(request))) or _has_omission_marker(request):
            fail("Native trial receipt contains credential-shaped material or an input omission marker")
    elif receipt.get("schema_version") == TRIAL_RECEIPT_SCHEMA:
        fail("Native trial receipt does not match the requested execution profile")
    if _image_profile(execution.get("profile")):
        try:
            verify_retained_images(request.get("input_images"), receipt_path.parent)
            expected_delivery = image_delivery(request)
            if receipt.get("image_delivery") != expected_delivery:
                raise ValueError("Native image acknowledgement differs from bound bytes")
        except (ValueError, OSError) as exc:
            raise ResearchRuntimeError("Saved direct image delivery changed") from exc
    elif "input_images" in request or "image_delivery" in receipt:
        fail("Image records require an explicit direct image profile")
    if re.search(rb"insufficient_quota|credit_balance_exhausted|invalid_api_key|authentication failed|rate_limit_exceeded", stderr, re.I):
        fail("Native session reported an authentication/quota failure")
    if final is None:
        fail("Native structured result has no final-file acknowledgement")
    if not execution["allow_web"] and (usage["input_tokens"] > execution["max_input_tokens"]
                                       or usage["output_tokens"] > execution["max_output_tokens"]):
        fail("Native reader exceeded its individual input/output token ceiling")
    if usage["input_tokens"] + usage["output_tokens"] > request["session_token_reservation"]:
        fail("Native session exceeded its aggregate token allowance")
    plain_final = execution.get("comparison_response_format") is not None
    value, usage, sources = parse_web_exec_jsonl(stdout, allow_web=execution["allow_web"],
        execution_profile=execution["profile"], plain_final=plain_final)
    if _sanitized_profile(execution["profile"]) and _redacted(canonical_bytes(value))[1]:
        fail("Native final object contains credential-shaped material")
    if plain_final:
        try:
            final_text = final.decode("utf-8")
        except UnicodeError:
            fail("Native text acknowledgement is not UTF-8")
        if final_text.rstrip("\r\n") != value["response"].rstrip("\r\n"):
            fail("Native final file differs from the completed text")
    else:
        try:
            if json.loads(final) != value:
                fail("Native final file differs from completed structured message")
        except ValueError:
            fail("Native final-file acknowledgement is not valid JSON")
        if list(Draft202012Validator(request["output_schema"]).iter_errors(value)):
            fail("Native final object violates its frozen output schema", repairable=True)
    return WebSessionResult(value, usage, receipt_path, fingerprint, sources, replayed,
        receipt.get("image_delivery"))


def _dispatch_argv(request: dict[str, Any], work: Path) -> list[str]:
    """Derive the actual command solely from its frozen request profile."""
    execution = request["execution"]
    argv = [execution["executable"], "--no-daemon", "exec", "--ignore-user-config", "--ignore-rules",
            "--strict-config", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
            "--color", "never", "--json", "--cd", str(work)]
    comparison_format = execution.get("comparison_response_format")
    if comparison_format is None:
        argv.extend(["--output-schema", str(work / "output.schema.json")])
    argv.extend(["--output-last-message", str(work / "final.json"), "--model", execution["requested_model"]])
    settings = {**execution["isolation_settings"], "model_reasoning_effort": execution["reasoning_effort"],
                "model_catalog_json": (work / "model-catalog.json").as_posix()}
    if comparison_format is None:
        settings["model_instructions_file"] = (work / "instructions.md").as_posix()
    for key, value in sorted(settings.items()):
        argv.extend(["-c", f"{key}={json.dumps(value, ensure_ascii=False)}"])
    for row in request.get("input_images", []):
        argv.extend(["-i", str(work / Path(row["retained_path"]).name)])
    return [*argv, "-"]


def _validate_dispatch(request: dict[str, Any], dispatch: dict[str, Any], receipt: dict[str, Any]) -> None:
    work = dispatch.get("working_directory")
    try:
        valid = (isinstance(work, str) and Path(work).is_absolute()
            and dispatch.get("argv") == _dispatch_argv(request, Path(work))
            and receipt.get("dispatch_sha256") == digest(dispatch))
    except (TypeError, ValueError, KeyError):
        valid = False
    if not valid:
        raise ResearchRuntimeError("Saved native dispatch differs from its exact execution profile/receipt")
    if _image_profile(request["execution"].get("profile")):
        try:
            expected = image_delivery(request)
        except (TypeError, ValueError, KeyError) as exc:
            raise ResearchRuntimeError("Saved native image dispatch record changed") from exc
        if dispatch.get("image_delivery") != expected or receipt.get("image_delivery") != expected:
            raise ResearchRuntimeError("Saved native image dispatch differs from its delivery receipt")
    elif "image_delivery" in dispatch:
        raise ResearchRuntimeError("Saved native dispatch contains unqualified images")


def verify_saved_web_session(receipt_path: Path, *, expected_request_fingerprint: str) -> WebSessionResult:
    """Cold-verify actual saved native production and ledger acknowledgement."""
    receipt_path = Path(receipt_path)
    folder = receipt_path.parent
    request = json.loads((folder / "codex-request.json").read_bytes())
    dispatch = json.loads((folder / "codex-dispatch.json").read_bytes())
    receipt = json.loads(receipt_path.read_bytes())
    if (digest(request) != expected_request_fingerprint or dispatch.get("request_fingerprint") != expected_request_fingerprint
            or dispatch.get("dispatched_at") != receipt.get("dispatched_at")):
        raise ResearchRuntimeError("Saved web producer request/dispatch identity changed")
    _validate_dispatch(request, dispatch, receipt)
    execution = request["execution"]
    allow_web = execution.get("allow_web")
    expected_settings = {**DEFAULT_TOOL_ISOLATION_SETTINGS, "web_search": "live" if allow_web else "disabled"}
    allowed_profiles = ({WEB_EXECUTION_PROFILE, TRIAL_WEB_EXECUTION_PROFILE, IMAGE_WEB_EXECUTION_PROFILE,
                         GAZETTEER_CHECKER_PROFILE}
                        if allow_web else {READER_EXECUTION_PROFILE, IMAGE_EXECUTION_PROFILE, GAZETTEER_READER_PROFILE})
    experiment = execution.get("writer_model_experiment")
    if "writer_model_experiment" in execution:
        if (experiment != WRITER_MODEL_EXPERIMENT or allow_web is not False
                or execution.get("profile") != READER_EXECUTION_PROFILE
                or execution.get("requested_model") != EXPERIMENTAL_WRITER_MODEL
                or "image_input" in execution or request.get("role") not in EXPERIMENTAL_WRITER_ROLES):
            raise ResearchRuntimeError("Saved producer has an unqualified writer model experiment")
    elif execution.get("requested_model") != CODEX_MODEL:
        raise ResearchRuntimeError("Saved producer requires an explicit writer model experiment")
    comparison_format = execution.get("comparison_response_format")
    if comparison_format is not None:
        _comparison_brief(request["role"], request["payload"], request["output_schema"], comparison_format)
        build_matches = (execution.get("cli_version") == AAG_COMPARISON_CLI_VERSION
                         and execution.get("executable_sha256") == AAG_COMPARISON_CLI_SHA256
                         and execution.get("profile") in AAG_COMPARISON_WEB_PROFILES
                         and execution.get("response_schema_enforced") is False
                         and execution.get("reasoning_effort") == AAG_COMPARISON_EFFORT)
    elif execution.get("profile") in GAZETTEER_STRUCTURED_PROFILES:
        build_matches = (execution.get("cli_version") == AAG_COMPARISON_CLI_VERSION
                         and execution.get("executable_sha256") == AAG_COMPARISON_CLI_SHA256
                         and execution.get("reasoning_effort") == AAG_COMPARISON_EFFORT
                         and execution.get("response_schema_enforced") is True
                         and "comparison_response_format" not in execution and "trial_profile" not in execution
                         and "writer_model_experiment" not in execution
                         and execution.get("endpoint") == "codex-exec://chatgpt/direct-structured"
                         and execution.get("auth_mode") == "chatgpt")
    else:
        build_matches = (execution.get("cli_version") == QUALIFIED_DESKTOP_CLI_VERSION
                         and qualified_cli_builds().get(execution.get("executable_sha256")) == execution.get("cli_version"))
    if (type(allow_web) is not bool or execution.get("profile") not in allowed_profiles
            or execution.get("isolation_settings") != expected_settings
            or not build_matches):
        raise ResearchRuntimeError("Saved web producer has an unqualified execution profile")
    is_image = _image_profile(execution["profile"])
    if is_image:
        if (execution.get("image_input") != image_input_profile()
                or execution.get("prepared_image_schema") != PREPARED_IMAGE_SCHEMA):
            raise ResearchRuntimeError("Saved image producer has an unqualified input profile")
    elif "image_input" in execution or "prepared_image_schema" in execution:
        raise ResearchRuntimeError("Saved text producer contains an unqualified image profile")
    result = _validate_recorded_result(request, receipt, receipt_path, replayed=True)
    ledger = json.loads(Path(request["ledger_path"]).read_bytes())
    operation = ledger.get("operations", {}).get(f"{request['run_id']}/{request['operation_id']}")
    if (not isinstance(operation, dict) or operation.get("fingerprint") != expected_request_fingerprint
            or operation.get("role") != request["role"] or operation.get("input_tokens") != result.usage["input_tokens"]
            or operation.get("output_tokens") != result.usage["output_tokens"]
            or operation.get("cached_tokens") != result.usage["cached_input_tokens"]
            or operation.get("status") != "completed"):
        raise ResearchRuntimeError("Saved web producer has no matching settled native operation")
    recorded = json.loads((folder / "codex-web-result.json").read_bytes())
    if recorded != {"request_fingerprint": result.request_fingerprint, "value": result.value,
                    "usage": result.usage, "source_events": list(result.source_events)}:
        raise ResearchRuntimeError("Saved normalized web result changed")
    return result


def _comparison_brief(role: str, payload: dict[str, Any], schema: dict[str, Any], response_format: str) -> str:
    if (role != "author" or response_format not in AAG_COMPARISON_RESPONSE_FORMATS
            or set(payload) != {"user_brief"} or not isinstance(payload["user_brief"], str)
            or not payload["user_brief"].strip() or schema != {}):
        raise ValueError("Invalid fresh AAG comparison author request")
    return payload["user_brief"]


class CodexWebClient:
    """A bounded native session with a verified final response."""

    accounting = "codex_subscription"

    def __init__(self, ledger: CodexCampaignLedger, *, executable: Path | None = None,
                 model: str = CODEX_MODEL, reasoning_effort: str = "medium", timeout_seconds: int = 1800,
                 max_input_tokens: int = 48_000, max_output_tokens: int = 10_000,
                 allow_web: bool = True, runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
                 execution_profile: str | None = None, trial_profile: str | None = None,
                 writer_model_experiment: str | None = None,
                 comparison_response_format: str | None = None) -> None:
        if type(allow_web) is not bool:
            raise ValueError("allow_web must be an explicit boolean")
        if writer_model_experiment is not None and allow_web:
            raise ValueError("Experimental writer models must disable native web access")
        if execution_profile is None:
            execution_profile = WEB_EXECUTION_PROFILE if allow_web else READER_EXECUTION_PROFILE
        structured = execution_profile in GAZETTEER_STRUCTURED_PROFILES
        if structured:
            if (allow_web != (execution_profile == GAZETTEER_CHECKER_PROFILE) or trial_profile is not None
                    or writer_model_experiment is not None or comparison_response_format is not None):
                raise ValueError("Gazetteer checks require their exact structured profile and web capability")
        elif execution_profile == TRIAL_WEB_EXECUTION_PROFILE:
            if not allow_web or trial_profile != TRIAL_PROFILE:
                raise ValueError("The trial web profile requires the explicit editorial alignment trial selector")
        elif _image_profile(execution_profile):
            if (trial_profile is not None or writer_model_experiment is not None
                    or allow_web != (execution_profile == IMAGE_WEB_EXECUTION_PROFILE)):
                raise ValueError("Direct image profiles require their explicit web capability and normal model")
        elif execution_profile != (WEB_EXECUTION_PROFILE if allow_web else READER_EXECUTION_PROFILE) or trial_profile is not None:
            raise ValueError("Unqualified AAG execution/trial profile combination")
        if comparison_response_format is not None and (
            comparison_response_format not in AAG_COMPARISON_RESPONSE_FORMATS
            or execution_profile not in AAG_COMPARISON_WEB_PROFILES
        ):
            raise ValueError("The AAG comparison requires the native live web profile")
        self.comparison_response_format = comparison_response_format
        self.execution_profile, self.trial_profile = execution_profile, trial_profile
        self.image_enabled = _image_profile(execution_profile)
        # This object supplies only metadata/authentication/profile primitives.
        # Its one-action prompt, parser and dispatch are never used here.
        self._base = CodexResearchClient(ledger, executable=executable, model=model, reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds, max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens, runner=runner,
            writer_model_experiment=writer_model_experiment,
            comparison_author=comparison_response_format is not None, aag_structured=structured)
        expected_version = (AAG_COMPARISON_CLI_VERSION if comparison_response_format is not None or structured
                            else QUALIFIED_DESKTOP_CLI_VERSION)
        if self._base.cli_version != expected_version:
            raise ResearchRuntimeError("Fresh web execution requires the qualified desktop CLI build")
        self.ledger, self.allow_web = ledger, allow_web
        self.model, self.reasoning_effort = model, reasoning_effort
        self.timeout_seconds = timeout_seconds
        self.max_input_tokens, self.max_output_tokens = max_input_tokens, max_output_tokens
        self.runner = self._base.runner
        self.input_counter = CodexTokenEstimate(model)
        self.isolation_settings = {**DEFAULT_TOOL_ISOLATION_SETTINGS, "web_search": "live" if allow_web else "disabled"}
        self._execution_digest = digest(self.execution_record())

    def execution_record(self) -> dict[str, Any]:
        result = self._base.execution_record()
        result.update({"profile": self.execution_profile,
            "requested_model": self.model, "reasoning_effort": self.reasoning_effort,
            "max_output_tokens": self.max_output_tokens,
            "endpoint": "codex-exec://chatgpt/direct-structured", "allow_web": self.allow_web,
            "isolation_settings": deepcopy(self.isolation_settings),
            "native_tool_surface": "Native web search/open/find only" if self.allow_web else "No native source or mutation tools",
            "input_counter": self.input_counter.record(), "max_initial_prompt_tokens": self.max_input_tokens,
            "aggregate_token_policy": "500000 default reserved per web session; post-completion check, not provider hard cap",
            "request_policy": {"request_timeout_seconds": self.timeout_seconds, "deadline_policy": "clamp_to_original_absolute_deadline"},
            "host_retry_policy": "No automatic redispatch; exact saved response replay only", "daemon": False})
        if self.execution_profile == TRIAL_WEB_EXECUTION_PROFILE:
            result.update({"trial_profile": self.trial_profile, "source_url_sanitation": SOURCE_URL_SANITATION})
        if self.image_enabled:
            result.update({"image_input": image_input_profile(), "prepared_image_schema": PREPARED_IMAGE_SCHEMA})
        if self.execution_profile in GAZETTEER_STRUCTURED_PROFILES:
            result["response_schema_enforced"] = True
        if self.execution_profile in {IMAGE_WEB_EXECUTION_PROFILE, GAZETTEER_CHECKER_PROFILE}:
            result["source_url_sanitation"] = SOURCE_URL_SANITATION
        if self.comparison_response_format is not None:
            result["comparison_response_format"] = self.comparison_response_format
            result["response_schema_enforced"] = False
            result["trusted_instruction_channel"] = "built-in Codex instructions plus plain user brief"
            result["endpoint"] = "codex-exec://chatgpt/direct"
        return result

    def _current(self) -> None:
        self._base._current()
        expected = {**DEFAULT_TOOL_ISOLATION_SETTINGS, "web_search": "live" if self.allow_web else "disabled"}
        if digest(self.execution_record()) != self._execution_digest or self.isolation_settings != expected:
            raise ResearchRuntimeError("Frozen direct web execution profile changed")

    def run_json(self, *, run_id: str, operation_id: str, role: str, instructions: str, payload: dict[str, Any],
                 output_schema: dict[str, Any], run_dir: Path, deadline: float | None = None,
                 timeout_seconds: int | None = None, reservation_tokens: int | None = None,
                 input_images: list[dict[str, Any]] | None = None) -> WebSessionResult:
        run_id, operation_id = safe_id(run_id), safe_id(operation_id)
        run_dir = Path(run_dir)
        with run_lock(run_dir / "web-execution-owner"):
            return self._run_json(run_id=run_id, operation_id=operation_id, role=role, instructions=instructions,
                payload=payload, output_schema=output_schema, run_dir=run_dir, deadline=deadline,
                timeout_seconds=timeout_seconds, reservation_tokens=reservation_tokens, input_images=input_images)

    def _run_json(self, *, run_id: str, operation_id: str, role: str, instructions: str, payload: dict[str, Any],
                  output_schema: dict[str, Any], run_dir: Path, deadline: float | None,
                  timeout_seconds: int | None, reservation_tokens: int | None,
                  input_images: list[dict[str, Any]] | None = None) -> WebSessionResult:
        self._current()
        if (self._base.writer_model_experiment is not None
                and role not in EXPERIMENTAL_WRITER_ROLES):
            raise ValueError("Experimental writer models require an explicit diagnostic writer role")
        Draft202012Validator.check_schema(output_schema)
        if not isinstance(instructions, str) or not instructions.strip() or not isinstance(payload, dict):
            raise ValueError("A direct web session needs trusted instructions and an object assignment")
        if (input_images is not None) != self.image_enabled:
            raise ValueError("Actual prepared images require an explicit direct image profile")
        folder = run_dir / "model-operations" / operation_id
        frozen_images = retain_images(input_images, folder) if self.image_enabled else None
        prompt_request = {"payload": payload, **({"input_images": frozen_images} if frozen_images is not None else {})}
        actual_payload = payload if self.comparison_response_format is not None else image_payload(prompt_request)
        if self.comparison_response_format is not None:
            stdin = _comparison_brief(role, actual_payload, output_schema, self.comparison_response_format).encode("utf-8")
        else:
            stdin = canonical_bytes(actual_payload)
        initial = self.input_counter({"instructions": instructions, "payload": actual_payload, "output_schema": output_schema})
        if frozen_images is not None:
            initial += codex_image_token_estimate(len(frozen_images))
        if initial > self.max_input_tokens:
            raise ResearchRuntimeError("Initial web-session prompt/schema exceeds its input guard")
        reservation = reservation_tokens if reservation_tokens is not None else (
            WEB_SESSION_RESERVATION if self.allow_web else (
                self.max_input_tokens + self.max_output_tokens if self.image_enabled else initial + self.max_output_tokens))
        if type(reservation) is not int or reservation < initial:
            raise ValueError("Session reservation must cover its initial estimated input")
        if self.image_enabled and reservation < self.max_input_tokens + self.max_output_tokens:
            raise ValueError("Image session reservation must cover its full input and output guard")
        request = {"schema_version": "codex_web_request.v1", "run_id": run_id, "operation_id": operation_id,
            "role": role, "instructions": instructions, "payload": payload, "output_schema": output_schema,
            "execution": self.execution_record(), "initial_prompt_token_estimate": initial,
            "session_token_reservation": reservation, "ledger_path": str(self.ledger.path.resolve()),
            "absolute_deadline": deadline, "requested_timeout_seconds": timeout_seconds or self.timeout_seconds}
        if frozen_images is not None:
            request["input_images"] = frozen_images
        fingerprint = digest(request)
        folder.mkdir(parents=True, exist_ok=True)
        request_path = folder / "codex-request.json"
        receipt_path = folder / "codex-response-receipt.json"
        safe, sensitive = _redacted(canonical_bytes(request) + b"\n")
        if sensitive or (_sanitized_profile(self.execution_profile) and _has_omission_marker(request)):
            raise ResearchRuntimeError("Native web request contains credential-shaped material")
        if request_path.exists() and request_path.read_bytes() != safe:
            raise ResearchRuntimeError("Direct web operation request/settings changed")
        atomic_bytes(request_path, safe)
        operation = self.ledger.reserve(run_id, operation_id, fingerprint, role, input_tokens=reservation, output_tokens=0,
            metadata={"execution": self.execution_record(), "reservation_kind": "aggregate_native_session",
                      "initial_prompt_token_estimate": initial})
        replayed = receipt_path.is_file()
        if replayed:
            receipt = json.loads(receipt_path.read_bytes())
        else:
            if operation["status"] != "reserved":
                raise OutcomeUnknown("Native web execution has no durable acknowledgement; no redispatch")
            self._base._check_auth()
            timeout = float(min(self.timeout_seconds, timeout_seconds or self.timeout_seconds))
            if deadline is not None:
                timeout = min(timeout, deadline - time.time())
            if timeout <= 0:
                raise ResearchRuntimeError("Original AAG execution deadline reached")
            self.ledger.mark_dispatched(run_id, operation_id)
            dispatched_at = datetime.now(UTC).isoformat()
            started = time.perf_counter()
            with tempfile.TemporaryDirectory(prefix="lorebook-aag-web-") as temporary:
                work = Path(temporary)
                atomic_json(work / "model-catalog.json", self._base.catalog)
                if self.comparison_response_format is None:
                    atomic_json(work / "output.schema.json", output_schema)
                    atomic_bytes(work / "instructions.md", instructions.encode("utf-8"))
                final_path = work / "final.json"
                if frozen_images is not None:
                    verify_retained_images(frozen_images, folder)
                    for row in frozen_images:
                        data = (folder / row["retained_path"]).read_bytes()
                        staged = work / Path(row["retained_path"]).name
                        atomic_bytes(staged, data)
                        if staged.read_bytes() != data:
                            raise ResearchRuntimeError("Staged direct image differs from retained bytes")
                argv = _dispatch_argv(request, work)
                dispatch = {"argv": argv, "working_directory": str(work),
                            "request_fingerprint": fingerprint, "dispatched_at": dispatched_at}
                if frozen_images is not None:
                    dispatch["image_delivery"] = image_delivery(request)
                atomic_json(folder / "codex-dispatch.json", dispatch)
                timed_out = False
                try:
                    result = self.runner(argv, input=stdin, capture_output=True, env=self._base.environment,
                        timeout=timeout, shell=False, cwd=str(work), creationflags=self._base.process_creation_flags)
                    returncode, out, err = result.returncode, result.stdout, result.stderr
                except subprocess.TimeoutExpired as exc:
                    timed_out = True
                    returncode, out, err = None, exc.stdout or b"", exc.stderr or b""
                except OSError as exc:
                    atomic_json(folder / "codex-dispatch-error.json", {"error": type(exc).__name__,
                        "request_fingerprint": fingerprint, "received_at": datetime.now(UTC).isoformat()})
                    self.ledger.stop(run_id, operation_id, "Codex execution outcome unknown", unknown=True)
                    raise OutcomeUnknown("Native web process failed after dispatch; no redispatch") from exc
                out = out.encode() if isinstance(out, str) else out
                err = err.encode() if isinstance(err, str) else err
                final = final_path.read_bytes() if final_path.is_file() else None
                sanitation: dict[str, Any] | None = None
                sanitation_rejected = False
                if _sanitized_profile(self.execution_profile):
                    out, sanitation, sanitation_rejected = _sanitize_trial_stdout(out)
                stdout, out_secret = _redacted(out)
                stderr, err_secret = _redacted(err)
                final_safe, final_secret = _redacted(final) if final is not None else (None, False)
                receipt = {"request_fingerprint": fingerprint, "returncode": returncode, "timeout": timed_out,
                    "dispatch_sha256": digest(dispatch),
                    "redacted": out_secret or err_secret or final_secret, "dispatched_at": dispatched_at,
                    "received_at": datetime.now(UTC).isoformat(), "elapsed_seconds": time.perf_counter() - started}
                if frozen_images is not None:
                    receipt.update({"schema_version": IMAGE_RECEIPT_SCHEMA, "image_delivery": image_delivery(request)})
                if sanitation is not None:
                    receipt.update({"schema_version": (IMAGE_RECEIPT_SCHEMA if self.image_enabled else TRIAL_RECEIPT_SCHEMA), "source_url_sanitation": sanitation,
                        "source_url_sanitation_sha256": digest(sanitation), "sanitation_rejected": sanitation_rejected})
                for name, raw in (("stdout", stdout), ("stderr", stderr), ("final", final_safe)):
                    receipt[name + "_base64"] = base64.b64encode(raw).decode() if raw is not None else None
                    receipt[name + "_sha256"] = sha256(raw).hexdigest() if raw is not None else None
                atomic_json(receipt_path, receipt)
        # Bind the acknowledgement before assigning any reported usage to this
        # operation. Content rejection happens only after its charge is known.
        dispatch = json.loads((folder / "codex-dispatch.json").read_bytes())
        if (receipt.get("request_fingerprint") != fingerprint
                or dispatch.get("request_fingerprint") != fingerprint
                or dispatch.get("dispatched_at") != receipt.get("dispatched_at")):
            raise ResearchRuntimeError("Native web acknowledgement identity changed")
        _validate_dispatch(request, dispatch, receipt)
        # Recover and settle valid terminal usage BEFORE interpreting output or
        # tool success. Invalid prose/tools do not erase an acknowledged charge.
        try:
            raw = _receipt_bytes(receipt, "stdout")
            if raw is None:
                raise OutcomeUnknown("Native response has no stdout acknowledgement")
            events, _ = _decode_events(raw)
            usage = _terminal_usage(events)
        except OutcomeUnknown:
            self.ledger.stop(run_id, operation_id, "Codex execution outcome unknown", unknown=True)
            raise
        self.ledger.settle(run_id, operation_id, input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"], cached_tokens=usage["cached_input_tokens"])
        try:
            completed = _validate_recorded_result(request, receipt, receipt_path, replayed=replayed)
        except WebSessionOutputError as exc:
            exc.receipt_path = receipt_path
            atomic_json(folder / "codex-web-failure.json", {"request_fingerprint": fingerprint,
                "error": str(exc), "usage": usage, "known_usage": True})
            if "unqualified tool" in str(exc) or "authentication/quota" in str(exc):
                self.ledger.stop(run_id, operation_id, str(exc), unknown=False)
            raise
        atomic_json(folder / "codex-web-result.json", {"request_fingerprint": fingerprint, "value": completed.value,
            "usage": completed.usage, "source_events": list(completed.source_events)})
        return completed
