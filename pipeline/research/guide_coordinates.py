"""Acquire source-identified Live Wowhead NPC/quest data with exact replay.

The host must first verify the entity ID/name from delivered wiki evidence. This
client performs no discovery, inference, authentication or provider fallback.
Every actual HTTP dispatch claims the host's shared source allowance; this class
has no independent spending allowance to reset when another client is created.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from pipeline.research.guide_maps import RetainedMapper, parse_wowhead_mapper
from pipeline.research.guide_quest_coordinates import (
    CURRENT_PAGE_ENVIRONMENT,
    LEGACY_PAGE_ENVIRONMENT,
    RetainedQuestStart,
    parse_wowhead_quest_start,
)
from pipeline.research.guide_quest_offer_capture import (
    RetainedQuestOffer,
    parse_wowhead_quest_offer,
)
from pipeline.research.runtime import atomic_bytes, atomic_json, digest, run_lock, safe_id

ORIGIN = "https://www.wowhead.com"
POLICY = "retained_live_npc_coordinates.v1"
QUEST_POLICY = "retained_live_quest_start.v1"
OFFER_POLICY = "retained_live_quest_offer.v1"
CURRENT_POLICY = "retained_live_npc_coordinates.v2"
CURRENT_QUEST_POLICY = "retained_live_quest_start.v2"
CURRENT_OFFER_POLICY = "retained_live_quest_offer.v2"
_RECEIPT_POLICIES = {"npc": (POLICY, CURRENT_POLICY), "quest": (QUEST_POLICY, CURRENT_QUEST_POLICY),
                     "offer": (OFFER_POLICY, CURRENT_OFFER_POLICY)}
_MAX_BYTES = 2_000_000
_MAX_REDIRECTS = 2
_USER_AGENT = "Lorebook/0.1 (lore research)"
_HEADERS = {"content-type", "location", "etag", "last-modified", "date"}


class CoordinatesUnavailable(ValueError):
    def __init__(self, reason: str, receipt_id: str) -> None:
        super().__init__(reason)
        self.reason, self.receipt_id = reason, receipt_id


def _live_url(url: str, entity_id: int, kind: Literal["npc", "quest"] = "npc") -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "www.wowhead.com"
        and not parsed.query
        and not parsed.fragment
        and re.fullmatch(rf"/{kind}={entity_id}(?:/[^/\s]+)?", parsed.path) is not None
        and not any(ord(char) < 32 for char in url)
    )


def _name(value: str) -> str:
    return " ".join(value.split()).casefold()


def _mapper_metadata(mapper: RetainedMapper) -> dict[str, Any]:
    return {
        "source_url": mapper.source_url,
        "npc_id": mapper.npc_id,
        "name": mapper.name,
        "raw_sha256": mapper.raw_sha256,
        "observed_utc": mapper.observed_utc,
        "live_version": mapper.live_version,
        "mapper_json_sha256": sha256(mapper.mapper_json.encode()).hexdigest(),
        "json_start": mapper.json_start,
        "json_stop": mapper.json_stop,
    }


def _result_metadata(result: RetainedMapper | RetainedQuestStart | RetainedQuestOffer, *,
                     page_environment_policy: str = CURRENT_PAGE_ENVIRONMENT) -> dict[str, Any]:
    if isinstance(result, RetainedMapper):
        metadata = _mapper_metadata(result)
    elif isinstance(result, RetainedQuestOffer):
        metadata = {**{key: getattr(result, key) for key in (
            "source_url", "quest_id", "quest_name", "raw_sha256", "observed_utc", "live_version",
            "start_npc_id", "start_npc_name", "faction")}, "capture_digest": result.capture.digest}
    else:
        fields = ("source_url", "quest_id", "quest_name", "npc_id", "npc_name", "provider_area_key", "zone", "level_index",
                  "x", "y", "raw_sha256", "observed_utc", "live_version", "json_start", "json_stop", "mapper_json_start", "mapper_json_stop")
        metadata = {**{key: getattr(result, key) for key in fields},
            "mapper_json_sha256": sha256(result.mapper_json.encode()).hexdigest(),
            "start_json_sha256": sha256(result.start_json.encode()).hexdigest()}
    if page_environment_policy == CURRENT_PAGE_ENVIRONMENT:
        metadata.update(page_environment_policy=page_environment_policy, page_environment_version=result.live_version)
    elif page_environment_policy != LEGACY_PAGE_ENVIRONMENT:
        raise ValueError("Unknown provider page-environment policy")
    return metadata


def provider_receipt_kind(schema_version: str) -> Literal["npc", "quest", "offer"]:
    for kind, policies in _RECEIPT_POLICIES.items():
        if schema_version in policies:
            return cast(Literal["npc", "quest", "offer"], kind)
    raise ValueError("Unsupported retained provider policy")


class LiveWowheadNPCClient:
    """One fixed read-only endpoint over a mandatory shared attempt guard.

    ``claim_attempt`` must atomically claim a source attempt or raise before
    returning. Its token identifies this exact operation/hop. Replay never calls
    the guard or HTTP. The persistent diagnostic attempt count is not a ceiling.
    """

    def __init__(
        self,
        directory: Path,
        *,
        claim_attempt: Callable[[str], None],
        deadline: float | None = None,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory)
        self.claim_attempt, self.deadline, self.clock = claim_attempt, deadline, clock
        self.client = client or httpx.Client(timeout=20, follow_redirects=False)
        self._owns_client = client is None
        self.directory.mkdir(parents=True, exist_ok=True)
        self.policy = {
            "policy": POLICY,
            "origin": ORIGIN,
            "deadline": deadline,
            "max_bytes": _MAX_BYTES,
            "max_redirects": _MAX_REDIRECTS,
            "user_agent": _USER_AGENT,
        }
        with run_lock(self.directory):
            policy_path = self.directory / "policy.json"
            if (
                policy_path.exists()
                and json.loads(policy_path.read_text(encoding="utf-8")) != self.policy
            ):
                raise ValueError("Coordinate acquisition policy changed during resume")
            if not policy_path.exists():
                atomic_json(policy_path, self.policy)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def receipt_path(self, operation_id: str) -> Path:
        return self.directory / "operations" / (safe_id(operation_id) + ".json")

    def raw_path(self, raw_sha256: str) -> Path:
        if re.fullmatch(r"[a-f0-9]{64}", raw_sha256) is None:
            raise ValueError("Invalid coordinate response digest")
        return self.directory / "raw" / (raw_sha256 + ".bin")

    @property
    def attempt_count(self) -> int:
        return sum(
            len(json.loads(path.read_text(encoding="utf-8"))["requests"])
            for path in (self.directory / "operations").glob("*.json")
        )

    def snapshot_metadata(self, operation_id: str) -> dict[str, Any]:
        """External provenance paths relative to this client's directory."""
        receipt = json.loads(self.receipt_path(operation_id).read_text(encoding="utf-8"))
        return retained_provider_snapshot(receipt, operation_id)

    def _replay(
        self, receipt: dict[str, Any], fingerprint: str, operation_id: str, kind: Literal["npc", "quest", "offer"]
    ) -> RetainedMapper | RetainedQuestStart | RetainedQuestOffer:
        return verify_retained_provider_receipt(self.directory, self.policy, receipt, fingerprint, operation_id, kind)

    def fetch(self, npc_id: int, expected_name: str, *, operation_id: str) -> RetainedMapper:
        """Acquire only after host verification of the observed wiki NPC ID/name."""
        return cast(RetainedMapper, self._fetch("npc", npc_id, expected_name, operation_id=operation_id))

    def fetch_quest_start(self, quest_id: int, expected_quest_name: str, expected_giver_name: str,
                          *, operation_id: str) -> RetainedQuestStart:
        """Read a fixed quest page only after the host proves its ID/name/giver."""
        if not expected_giver_name.strip():
            raise ValueError("A source-observed quest giver name is required")
        return cast(RetainedQuestStart, self._fetch("quest", quest_id, expected_quest_name,
                    operation_id=operation_id, expected_giver_name=expected_giver_name))

    def fetch_quest_offer(self, quest_id: int, expected_quest_name: str, *, operation_id: str) -> RetainedQuestOffer:
        """Admit an identity-valid original before judging its giver or map."""
        return cast(RetainedQuestOffer, self._fetch("offer", quest_id, expected_quest_name,
                                                   operation_id=operation_id))

    @staticmethod
    def _parse(raw: bytes, source_url: str, raw_sha256: str, observed_utc: str, kind: Literal["npc", "quest", "offer"],
               entity_id: int, expected_name: str, expected_giver_name: str | None, *,
               page_environment_policy: str = CURRENT_PAGE_ENVIRONMENT) -> RetainedMapper | RetainedQuestStart | RetainedQuestOffer:
        if kind == "offer":
            return parse_wowhead_quest_offer(raw, source_url=source_url, expected_sha256=raw_sha256,
                quest_id=entity_id, expected_quest_name=expected_name, observed_utc=observed_utc,
                page_environment_policy=page_environment_policy)
        if kind == "quest":
            return parse_wowhead_quest_start(raw, source_url=source_url, expected_sha256=raw_sha256,
                quest_id=entity_id, expected_quest_name=expected_name, expected_giver_name=expected_giver_name or "",
                observed_utc=observed_utc, allow_unrelated_gatherers=True, page_environment_policy=page_environment_policy)
        mapper = parse_wowhead_mapper(raw, source_url=source_url, expected_sha256=raw_sha256,
                                      npc_id=entity_id, observed_utc=observed_utc, page_environment_policy=page_environment_policy)
        if _name(mapper.name) != _name(expected_name):
            raise ValueError("Mapper name disagrees with observed wiki NPC")
        return mapper

    def _fetch(self, kind: Literal["npc", "quest", "offer"], entity_id: int, expected_name: str, *, operation_id: str,
               expected_giver_name: str | None = None) -> RetainedMapper | RetainedQuestStart | RetainedQuestOffer:
        if type(entity_id) is not int or entity_id <= 0 or not expected_name.strip():
            raise ValueError("A verified positive entity ID and observed name are required")
        operation_id = safe_id(operation_id)
        entity_kind = "quest" if kind == "offer" else kind
        initial_url = f"{ORIGIN}/{entity_kind}={entity_id}"
        path = self.receipt_path(operation_id)
        with run_lock(self.directory):
            retained = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
            legacy = retained is not None and retained.get("schema_version") == _RECEIPT_POLICIES[kind][0]
            schema_version = _RECEIPT_POLICIES[kind][0 if legacy else 1]
            request = {
                entity_kind + "_id": entity_id,
                "expected_name": expected_name,
                "url": initial_url,
                "policy": self.policy,
            }
            if not legacy:
                request["page_environment_policy"] = CURRENT_PAGE_ENVIRONMENT
            if kind == "quest":
                request["expected_giver_name"] = expected_giver_name
                request["quest_start_policy"] = schema_version
            if kind == "offer":
                request["quest_offer_policy"] = schema_version
            fingerprint = digest(request)
            if retained is not None:
                return self._replay(
                    retained, fingerprint, operation_id, kind
                )
            receipt: dict[str, Any] = {
                "schema_version": schema_version,
                "id": operation_id,
                "fingerprint": fingerprint,
                entity_kind + "_id": entity_id,
                "expected_name": expected_name,
                "status": "pending",
                "requests": [],
            }
            if kind == "quest":
                receipt["expected_giver_name"] = expected_giver_name

            def unavailable(reason: str) -> None:
                receipt.update(status=reason, ended_at=self.clock())
                atomic_json(path, receipt)
                raise CoordinatesUnavailable(reason, operation_id)

            url, visited = initial_url, set()
            for hop in range(_MAX_REDIRECTS + 1):
                if self.deadline is not None and self.clock() >= self.deadline:
                    unavailable("deadline_exhausted")
                if url in visited:
                    unavailable("redirect_loop")
                visited.add(url)
                try:
                    self.claim_attempt(f"wowhead:{operation_id}:{hop}")
                except Exception as exc:
                    receipt["guard_error_type"] = type(exc).__name__
                    unavailable("source_attempt_limit")
                exchange: dict[str, Any] = {
                    "url": url,
                    "method": "GET",
                    "started_at": self.clock(),
                    "headers": {"User-Agent": _USER_AGENT, "Accept-Language": "en-US"},
                }
                receipt["requests"].append(exchange)
                receipt["status"] = "dispatching"
                atomic_json(path, receipt)
                try:
                    response = self.client.get(
                        url, headers=exchange["headers"], follow_redirects=False
                    )
                except httpx.HTTPError as exc:
                    exchange["error_type"] = type(exc).__name__
                    unavailable("transport_failure")
                raw = response.content
                body_sha256 = sha256(raw).hexdigest()
                body_path = self.raw_path(body_sha256)
                if body_path.exists() and sha256(body_path.read_bytes()).hexdigest() != body_sha256:
                    unavailable("retained_response_changed")
                if not body_path.exists():
                    atomic_bytes(body_path, raw)
                exchange.update(
                    http_status=response.status_code,
                    response_url=str(response.url),
                    bytes=len(raw),
                    raw_sha256=body_sha256,
                    response_headers={
                        key: value
                        for key, value in response.headers.items()
                        if key.lower() in _HEADERS
                    },
                    ended_at=self.clock(),
                )
                atomic_json(path, receipt)
                if not _live_url(str(response.url), entity_id, entity_kind):
                    unavailable("response_identity_mismatch")
                if len(raw) > _MAX_BYTES:
                    unavailable("response_too_large")
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if location is None:
                        unavailable("redirect_missing_location")
                    target = urljoin(url, location)
                    if not _live_url(target, entity_id, entity_kind):
                        unavailable("redirect_identity_mismatch")
                    if hop == _MAX_REDIRECTS:
                        unavailable("redirect_limit")
                    url = target
                    continue
                if response.status_code != 200:
                    unavailable(f"http_{response.status_code}")
                observed_utc = (
                    datetime.fromtimestamp(self.clock(), UTC)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z")
                )
                try:
                    canonicals = BeautifulSoup(raw.decode("utf-8"), "html.parser").find_all(
                        "link", rel="canonical"
                    )
                    canonical = canonicals[0].get("href") if len(canonicals) == 1 else None
                    if not isinstance(canonical, str) or not _live_url(canonical, entity_id, entity_kind):
                        raise ValueError("Unqualified canonical entity destination")
                    result = self._parse(raw, canonical, body_sha256, observed_utc, kind, entity_id,
                                         expected_name, expected_giver_name)
                except (ValueError, TypeError, KeyError) as exc:
                    receipt["parse_error_type"] = type(exc).__name__
                    unavailable({"npc": "invalid_live_mapper", "quest": "invalid_live_quest_start",
                                 "offer": "invalid_live_quest_offer"}[kind])
                receipt.update(
                    status="acquired",
                    **_result_metadata(result),
                    result_sha256=digest(_result_metadata(result)),
                    ended_at=self.clock(),
                )
                atomic_json(path, receipt)
                return result
        raise AssertionError("Bounded acquisition must return or record an unavailable outcome")


def verify_retained_provider_receipt(
    directory: Path, policy: dict[str, Any], receipt: dict[str, Any], fingerprint: str,
    operation_id: str, kind: Literal["npc", "quest", "offer"],
) -> RetainedMapper | RetainedQuestStart | RetainedQuestOffer:
    """Reparse exact original proof without a client, operation cache or fetch."""
    directory = Path(directory).resolve()

    def raw_path(key: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{64}", key):
            raise ValueError("Invalid retained provider raw reference")
        selected = (directory / "raw" / (key + ".bin")).resolve()
        if not selected.is_relative_to(directory):
            raise ValueError("Retained provider raw reference escapes its selected root")
        return selected

    if receipt.get("fingerprint") != fingerprint:
        raise CoordinatesUnavailable("operation_identity_changed", operation_id)
    if receipt["status"] != "acquired":
        reason = "outcome_unknown" if receipt["status"] == "dispatching" else receipt["status"]
        raise CoordinatesUnavailable(reason, operation_id)
    try:
        entity_kind = "quest" if kind == "offer" else kind
        if receipt.get("schema_version") not in _RECEIPT_POLICIES[kind]:
            raise ValueError("Retained coordinate result policy changed")
        legacy = receipt["schema_version"] == _RECEIPT_POLICIES[kind][0]
        environment_policy = LEGACY_PAGE_ENVIRONMENT if legacy else CURRENT_PAGE_ENVIRONMENT
        stored_request = {
            entity_kind + "_id": receipt[entity_kind + "_id"],
            "expected_name": receipt["expected_name"],
            "url": f"{ORIGIN}/{entity_kind}={receipt[entity_kind + '_id']}",
            "policy": policy,
        }
        if not legacy:
            stored_request["page_environment_policy"] = CURRENT_PAGE_ENVIRONMENT
        if kind == "quest":
            stored_request["expected_giver_name"] = receipt["expected_giver_name"]
            stored_request["quest_start_policy"] = receipt["schema_version"]
        if kind == "offer":
            stored_request["quest_offer_policy"] = receipt["schema_version"]
        if digest(stored_request) != fingerprint:
            raise ValueError("Retained operation identity changed")
        for exchange in receipt["requests"]:
            original = raw_path(exchange["raw_sha256"]).read_bytes()
            if sha256(original).hexdigest() != exchange["raw_sha256"]:
                raise ValueError("Retained HTTP exchange changed")
        raw = raw_path(receipt["raw_sha256"]).read_bytes()
        result = LiveWowheadNPCClient._parse(raw, receipt["source_url"], receipt["raw_sha256"], receipt["observed_utc"],
                             kind, receipt[entity_kind + "_id"], receipt["expected_name"], receipt.get("expected_giver_name"),
                             page_environment_policy=environment_policy)
        metadata = _result_metadata(result, page_environment_policy=environment_policy)
        if (
            any(receipt.get(key) != value for key, value in metadata.items())
            or digest(metadata) != receipt["result_sha256"]
        ):
            raise ValueError("Retained mapper result changed")
    except (OSError, ValueError, KeyError) as exc:
        raise CoordinatesUnavailable("retained_response_changed", operation_id) from exc
    return result


def retained_provider_snapshot(receipt: dict[str, Any], operation_id: str) -> dict[str, Any]:
    """Pure original snapshot metadata shared by acquisition and proof reuse."""
    if receipt["status"] != "acquired":
        raise CoordinatesUnavailable(receipt["status"], operation_id)
    kind = provider_receipt_kind(receipt.get("schema_version", ""))
    # Legacy result hashes did not bind these v2 aliases. Do not expose an
    # unverified extension as though it belonged to the original snapshot.
    environment = ({key: receipt[key] for key in ("page_environment_policy", "page_environment_version") if key in receipt}
                   if receipt["schema_version"] == _RECEIPT_POLICIES[kind][1] else {})
    if kind == "offer":
        return {"provider_policy": receipt["schema_version"], "receipt_id": operation_id,
                "receipt_path": "operations/" + operation_id + ".json",
                "raw_path": "raw/" + receipt["raw_sha256"] + ".bin",
                **{key: receipt[key] for key in ("source_url", "quest_id", "quest_name", "raw_sha256",
                    "observed_utc", "live_version", "start_npc_id", "start_npc_name", "faction", "capture_digest")}, **environment}
    if kind == "quest":
        return {"provider_policy": receipt["schema_version"], "receipt_id": operation_id,
                "receipt_path": "operations/" + operation_id + ".json",
                "raw_path": "raw/" + receipt["raw_sha256"] + ".bin",
                **{key: value for key, value in receipt.items() if key in {
                    "source_url", "quest_id", "quest_name", "npc_id", "npc_name", "provider_area_key", "zone", "level_index",
                    "x", "y", "raw_sha256", "observed_utc", "live_version", "json_start", "json_stop", "mapper_json_start",
                    "mapper_json_stop", "mapper_json_sha256", "start_json_sha256"}}, **environment}
    return {
        "provider_policy": receipt["schema_version"],
        "receipt_id": operation_id,
        "receipt_path": "operations/" + operation_id + ".json",
        "raw_path": "raw/" + receipt["raw_sha256"] + ".bin",
        **{
            key: receipt[key]
            for key in (
                "source_url",
                "raw_sha256",
                "observed_utc",
                "npc_id",
                "name",
                "live_version",
                "mapper_json_sha256",
            )
        }, **environment,
    }
