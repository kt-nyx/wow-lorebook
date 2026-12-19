"""Fixed source actions with exact durable results and explicitly growing views.

The model chooses a question and an offered handle. This service controls which
source it may open, saves the actual answer before the next model turn, and can
replay that answer without querying a newer article. It is not a browser agent.
"""

from __future__ import annotations

import json
import time
from collections.abc import Collection, Mapping
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError

from pipeline.contracts.models import SourcePointer
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceView, import_legacy_file
from pipeline.research.models import schema_for_model
from pipeline.research.observations import (
    INSPECTION_TOOLS,
    OBSERVATION_POLICY,
    inspect_quest_fields,
    inspect_source,
)
from pipeline.research.registry import EntityRegistry, RegistrationBatch, WithdrawRegistryTargets
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, digest, run_lock, safe_id
from pipeline.research.wiki import Mode, WikiCandidate, WikiClient, WikiUnavailable

if TYPE_CHECKING:
    from pipeline.research.guide_coordinates import LiveWowheadNPCClient
    from pipeline.research.guide_quest_coordinates import RetainedQuestStart


class SourceSessionError(ResearchRuntimeError):
    """A changed source request or interrupted result cannot be guessed."""


def _tool(name: str, properties: dict[str, Any], description: str) -> dict[str, Any]:
    return {"type": "function", "name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}


class SourceSession:
    """Run-owned source journal; restart starts at the same immutable base view.

    Replay source actions in their original order when rebuilding model history.
    Files present in the object store do not automatically join the active view.
    """

    def __init__(self, directory: Path, snapshots: Path | None = None, *,
                 base_view: SourceView | None = None,
                 bindings: Mapping[str, CaptureBinding | dict[str, Any]] | None = None,
                 live: bool = False, acquisition_mode: Mode = "revision_wikitext",
                 read_cap: int = 6000, max_actions: int = 200,
                 max_source_attempts: int = 50, deadline: float | None = None,
                 wiki_client: WikiClient | None = None, guide_v2: bool = False,
                 coordinate_provider: bool = False, coordinate_http_client: Any = None) -> None:
        if min(read_cap, max_actions, max_source_attempts) <= 0:
            raise ValueError("Positive source action/read/acquisition limits required")
        if acquisition_mode not in {"revision_wikitext", "rendered_html"}:
            raise ValueError("Select one explicit source acquisition format")
        if coordinate_provider and (not guide_v2 or not live):
            raise ValueError("Coordinate retrieval requires explicit live guide-v2 source policy")
        self.directory, self.read_cap, self.live = directory, read_cap, live
        self.guide_v2 = guide_v2
        self.coordinate_provider = coordinate_provider
        self.max_source_attempts = max_source_attempts
        self._coordinate_operations: dict[str, dict[str, Any]] = {}
        self._offer_variants: dict[str, Any] = {}
        self._provider_operations: dict[str, str] = {}
        self.retained_provider_index: Any = None
        self.max_actions, self.deadline, self.acquisition_mode = max_actions, deadline, acquisition_mode
        self.store = CaptureStore(directory / "objects")
        self.bindings = {key: (value if isinstance(value, CaptureBinding)
                              else CaptureBinding.model_validate(value)) for key, value in (bindings or {}).items()}
        if base_view is None:
            if snapshots is None:
                raise ValueError("Saved snapshots or an explicit source view are required")
            imported = import_legacy_file(snapshots, self.store)
            selections = []
            for key in sorted({entry.key for entry in imported.entries}):
                try:
                    selections.append(imported.select(key))
                except ValueError:
                    pass  # Ambiguous wrappers remain readable context, never citeable.
            base_view = SourceView(capture_digests=tuple(dict.fromkeys(e.capture_digest for e in imported.entries)),
                                   legacy_resolvers=tuple(selections))
        self.view = base_view
        self.store.put_view(base_view)
        self.library = CaptureLibrary(self.store, self.view, bindings=self.bindings)
        self.wiki = wiki_client or WikiClient(self.store, max_attempts=max_source_attempts,
                                             deadline=deadline, acquisition_dir=directory / "acquisitions",
                                             allow_templates=guide_v2,
                                             claim_attempt=(lambda operation: self._claim_http_attempt("wiki-" + operation))
                                             if coordinate_provider else None)
        if self.wiki.store.root != self.store.root:
            raise ValueError("Wiki acquisition must use the session's capture store")
        self._owns_wiki = wiki_client is None
        self.coordinate_client: LiveWowheadNPCClient | None = None
        if coordinate_provider:
            from pipeline.research.guide_coordinates import LiveWowheadNPCClient

            self.coordinate_client = LiveWowheadNPCClient(
                directory / "coordinates", deadline=deadline, client=coordinate_http_client,
                claim_attempt=lambda operation: self._claim_http_attempt("npc-" + operation),
            )
            # Injected test/wiki clients must participate in the same guard too.
            self.wiki.claim_attempt = lambda operation: self._claim_http_attempt("wiki-" + operation)
        self.candidates: dict[str, WikiCandidate] = {}
        self.registry = EntityRegistry()
        self._discovered_documents: dict[str, dict[str, str]] = {}
        self._discovered_wiki_candidates: dict[str, dict[str, Any]] = {}
        self._captured_candidate_handles: set[str] = set()
        self._applied: set[str] = set()
        policy = {"base_view": base_view.digest, "bindings": {k: v.model_dump(mode="json") for k, v in self.bindings.items()},
                  "live": live, "acquisition_mode": acquisition_mode, "read_cap": read_cap,
                  "max_actions": max_actions, "max_source_attempts": max_source_attempts, "deadline": deadline,
                  "wiki_origin": self.wiki.origin, "wiki_id": self.wiki.wiki_id}
        if guide_v2:
            policy["guide_source_observations"] = OBSERVATION_POLICY
        if coordinate_provider:
            policy["coordinate_provider"] = "retained_live_wowhead_npc.v1"
            policy["shared_source_guard"] = "source_http.v1"
        policy_path = directory / "policy.json"
        if policy_path.exists():
            if json.loads(policy_path.read_text(encoding="utf-8")) != policy:
                raise SourceSessionError("Source session policy changed during resume")
        else:
            atomic_json(policy_path, policy)

    def close(self) -> None:
        if self._owns_wiki:
            self.wiki.close()
        if self.coordinate_client is not None:
            self.coordinate_client.close()

    def _claim_http_attempt(self, operation_id: str) -> None:
        """Share one recorded HTTP ceiling across wiki and coordinate sources."""
        folder = self.directory / "http-budget"
        policy = {"version": "source_http.v1", "max_attempts": self.max_source_attempts, "deadline": self.deadline}
        with run_lock(folder):
            path = folder / "state.json"
            state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
                "policy": policy, "attempts": 0, "operations": [],
            }
            if state["policy"] != policy:
                raise SourceSessionError("Shared source HTTP policy changed")
            if state["attempts"] >= self.max_source_attempts or (self.deadline is not None and time.time() >= self.deadline):
                raise WikiUnavailable("Shared source HTTP attempt/deadline limit reached")
            state["attempts"] += 1
            state["operations"].append({"operation_id": operation_id, "started_at": time.time()})
            atomic_json(path, state)

    def _coordinate_identity(self, args: dict[str, Any], offered: Collection[str]) -> str:
        return validate_npc_coordinate_identity(self.library, args, offered)

    def _fetch_provider(self, kind: Literal["npc", "quest", "offer"], entity_id: int,
                        expected_name: str, *, operation_id: str,
                        expected_giver_name: str | None = None) -> tuple[Any, str]:
        """Reuse successful responses within this session, retaining their provenance.

        Callers must still authorize the current role's original identity first.
        The provider reparses and verifies the original receipt and bytes, using
        its current policy. Existing operation receipts always take precedence:
        replay must not replace a recorded failure or change historical output.
        """
        if self.coordinate_client is None:
            raise ValueError("The coordinate provider is not enabled")
        key = digest({"kind": kind, "entity_id": entity_id, "expected_name": expected_name,
                      "expected_giver_name": expected_giver_name, "policy": self.coordinate_client.policy})
        retained = (operation_id if self.coordinate_client.receipt_path(operation_id).exists()
                    else self._provider_operations.get(key, operation_id))
        result: Any
        if kind == "npc":
            result = self.coordinate_client.fetch(entity_id, expected_name=expected_name, operation_id=retained)
        elif kind == "quest":
            result = self.coordinate_client.fetch_quest_start(entity_id, expected_name, expected_giver_name or "",
                                                               operation_id=retained)
        else:
            result = self.coordinate_client.fetch_quest_offer(entity_id, expected_name, operation_id=retained)
        # A failed or interrupted fetch never becomes a reusable response.
        self._provider_operations.setdefault(key, retained)
        return result, retained

    def coordinate_observation(self, identifier: str) -> Any:
        """Reverify the retained primary response whenever a map consumes it."""
        if self.retained_provider_index is not None and self.retained_provider_index.has_coordinate(identifier):
            if identifier in self._coordinate_operations:
                raise ValueError("Coordinate handle has conflicting retained and child owners")
            return self.retained_provider_index.coordinate_observation(identifier, self.library)
        if self.coordinate_client is None or identifier not in self._coordinate_operations:
            raise ValueError("Coordinate observation was not acquired by this source session")
        operation = self._coordinate_operations[identifier]
        return self.coordinate_client.fetch(operation["npc_id"], expected_name=operation["name"],
                                            operation_id=operation["operation_id"])

    def quest_start_observation(self, identifier: str) -> RetainedQuestStart | None:
        """Reverify the separate quest-start proof; NPC-only handles have none."""
        if self.retained_provider_index is not None and self.retained_provider_index.has_coordinate(identifier):
            if identifier in self._coordinate_operations:
                raise ValueError("Coordinate handle has conflicting retained and child owners")
            return cast("RetainedQuestStart | None", self.retained_provider_index.quest_start_observation(identifier, self.library))
        if self.coordinate_client is None or identifier not in self._coordinate_operations:
            raise ValueError("Coordinate observation was not acquired by this source session")
        operation = self._coordinate_operations[identifier]
        if "quest_operation_id" not in operation:
            return None
        if "offer_operation_id" in operation:
            from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start
            from pipeline.research.guide_quest_offer_capture import offer_page_environment_policy

            offer = self.coordinate_client.fetch_quest_offer(operation["quest_id"], operation["quest_name"],
                operation_id=operation["offer_operation_id"])
            return parse_wowhead_quest_start(offer.raw_bytes, source_url=offer.source_url,
                expected_sha256=offer.raw_sha256, quest_id=offer.quest_id, expected_quest_name=offer.quest_name,
                expected_giver_name=operation["quest_giver_name"], observed_utc=offer.observed_utc,
                allow_unrelated_gatherers=True, page_environment_policy=offer_page_environment_policy(offer.capture))
        return self.coordinate_client.fetch_quest_start(
            operation["quest_id"], operation["quest_name"], operation["quest_giver_name"],
            operation_id=operation["quest_operation_id"],
        )

    def _quest_start_identity(self, args: dict[str, Any], offered: Collection[str]) -> str:
        from pipeline.research.guide_quest_fields import validate_quest_start_identity

        return validate_quest_start_identity(self.library, args, offered)

    def quest_offer_variants(self, offered: Collection[str]) -> list[Any]:
        """Expose only candidates whose anchor and provider originals were delivered."""
        from pipeline.research.guide_quest_offer_capture import (
            offer_page_environment_policy,
            parse_wowhead_quest_offer,
        )
        from pipeline.research.guide_quest_offers import make_offer_variant

        result = (self.retained_provider_index.quest_offer_variants(offered, self.library)
                  if self.retained_provider_index is not None else [])
        if {variant.id for variant in result} & self._offer_variants.keys():
            raise ValueError("Offer handle has conflicting retained and child owners")
        for variant in self._offer_variants.values():
            if set(variant.evidence_ids) - set(offered):
                continue
            extra = {eid for eid in offered if self.library.record(eid)["document_id"] == variant.provider_document_id
                     or (self.library.record(eid)["document_id"] == variant.document_id
                         and self.library.record(eid).get("field_name", "").casefold() in {"side", "faction"})}
            offer = parse_wowhead_quest_offer(self.store.get_raw(variant.raw_sha256), source_url=variant.source_url,
                expected_sha256=variant.raw_sha256, quest_id=variant.quest_id, expected_quest_name=variant.quest_name,
                observed_utc=variant.observed_utc,
                page_environment_policy=offer_page_environment_policy(self.library._captures[variant.provider_document_id]))
            result.append(make_offer_variant(self.library, variant.anchor_arguments, offer,
                provider_document_id=variant.provider_document_id, evidence_ids=set(variant.evidence_ids) | extra,
                snapshot=variant.snapshot, external_coordinate_id=variant.external_coordinate_id))
        return result

    def _quest_offer_result(self, args: dict[str, Any], operation_id: str,
                            offered: Collection[str]) -> dict[str, Any]:
        """Admit identity-valid originals even when later binding or maps disagree."""
        from pipeline.research.guide_coordinates import CoordinatesUnavailable
        from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start
        from pipeline.research.guide_quest_offer_capture import offer_page_environment_policy
        from pipeline.research.guide_quest_offers import (
            make_offer_variant,
            offer_anchor_evidence_ids,
            validate_offer_anchor,
        )

        if self.coordinate_client is None:
            raise ValueError("The coordinate provider is not enabled")
        title, _ = validate_offer_anchor(self.library, args, offered)
        anchors = offer_anchor_evidence_ids(self.library, args, offered)
        offer_operation = operation_id + "-offer"
        try:
            offer, offer_operation = self._fetch_provider("offer", args["quest_id"], title, operation_id=offer_operation)
        except CoordinatesUnavailable as exc:
            raise WikiUnavailable(exc.reason, exc.receipt_id) from exc
        # The deterministic adapter has already checked the original's identity.
        # Store it before any giver/faction/marker/NPC qualification can fail.
        self.store.put_raw(offer.raw_bytes, expected_sha256=offer.raw_sha256)
        self.store.put_capture(offer.capture)
        if offer.capture.digest not in self.view.capture_digests:
            view = self.view.model_copy(update={"capture_digests": (*self.view.capture_digests, offer.capture.digest)})
            self.store.put_view(view)
            self._extend(view)
        document = next(doc for doc, cap in self.library._captures.items() if cap.digest == offer.capture.digest)
        units, unread = [], 0
        for field in offer.capture.fields:
            if field.text:
                read = self.library.read(document, selection="field:" + field.id, max_chars=self.read_cap)
                units.extend(read["units"])
                unread += read.get("unread", 0)
        # Already read scope fields remain proof, never an implicit new read.
        scope = {eid for eid in offered if self.library.record(eid)["document_id"] == args["document_id"]
                 and self.library.record(eid).get("field_name", "").casefold() in {"faction", "side"}}
        proof = anchors | scope | {row["evidence_id"] for row in units}
        snapshot = self.coordinate_client.snapshot_metadata(offer_operation)
        variant = make_offer_variant(self.library, args, offer, provider_document_id=document,
                                     evidence_ids=proof, snapshot=snapshot)
        coordinate_id, map_issue = None, None
        if variant.status == "qualified":
            try:
                start = parse_wowhead_quest_start(offer.raw_bytes, source_url=offer.source_url,
                    expected_sha256=offer.raw_sha256, quest_id=offer.quest_id, expected_quest_name=title,
                    expected_giver_name=args["giver_name"], observed_utc=offer.observed_utc,
                    allow_unrelated_gatherers=True, page_environment_policy=offer_page_environment_policy(offer.capture))
                npc_operation = operation_id + "-npc"
                mapper, npc_operation = self._fetch_provider("npc", start.npc_id, start.npc_name,
                                                              operation_id=npc_operation)
                coordinate_id = "coordinate-" + digest({"offer": offer.capture.digest, "npc": mapper.raw_sha256})[:24]
                self._coordinate_operations[coordinate_id] = {"npc_id": mapper.npc_id, "name": start.npc_name,
                    "operation_id": npc_operation, "quest_operation_id": offer_operation,
                    "offer_operation_id": offer_operation, "quest_id": offer.quest_id,
                    "quest_name": title, "quest_giver_name": args["giver_name"]}
            except (ValueError, CoordinatesUnavailable) as exc:
                map_issue = str(exc)
        variant = variant.model_copy(update={"external_coordinate_id": coordinate_id})
        self._offer_variants[variant.id] = variant
        return {"status": "partial" if unread or variant.status == "unresolved" else "accepted",
            "document": self.library.documents[document], "units": units, "unread": unread, "next_start": None,
            "source_view_ref": self.view.digest, "acquisition": {"status": "captured", "snapshot": snapshot},
            "binding": variant.model_dump(mode="json"), "map_issue": map_issue,
            "interpretation": "Provider originals and a provisional source-identity binding. Principal story selection requires the full introductory Description and independent review; no universal character availability is asserted."}

    def _coordinate_result(self, args: dict[str, Any], operation_id: str, offered: Collection[str]) -> dict[str, Any]:
        from pipeline.research.guide_coordinates import CoordinatesUnavailable

        if self.coordinate_client is None:
            raise ValueError("The coordinate provider is not enabled")
        name = self._coordinate_identity(args, offered)
        try:
            mapper, operation_id = self._fetch_provider("npc", args["npc_id"], name, operation_id=operation_id)
        except CoordinatesUnavailable as exc:
            raise WikiUnavailable(exc.reason, exc.receipt_id) from exc
        identifier = "coordinate-" + digest({"npc_id": mapper.npc_id, "raw": mapper.raw_sha256})[:24]
        self._coordinate_operations[identifier] = {"npc_id": mapper.npc_id, "name": name, "operation_id": operation_id}
        return self._mapper_result(mapper, operation_id, identifier)

    def _mapper_result(self, mapper: Any, operation_id: str, identifier: str) -> dict[str, Any]:
        assert self.coordinate_client is not None
        locations = [
            {"provider_map_key": key, "ui_map_id": location.get("uiMapId"), "map_name": location.get("uiMapName"),
             "count": location.get("count"), "coordinates": location["coords"][:8]
             if isinstance(location.get("coords"), list) else None,
             "qualifier_fields": sorted(set(location) - {"uiMapId", "uiMapName", "count", "coords"})}
            for key, items in json.loads(mapper.mapper_json).items() if isinstance(items, list)
            for location in items if isinstance(location, dict)
        ]
        return {
            "status": "accepted", "id": identifier, "source_kind": "retained_live_wowhead_npc_mapper",
            "npc_id": mapper.npc_id, "name": mapper.name, "live_version": mapper.live_version,
            "source_url": mapper.source_url, "raw_sha256": mapper.raw_sha256,
            "json_start": mapper.json_start, "json_stop": mapper.json_stop,
            "snapshot": self.coordinate_client.snapshot_metadata(operation_id),
            "locations": locations[:8], "locations_total": len(locations),
            "preview_truncated": len(locations) > 8 or any(
                isinstance(items, list) and any(isinstance(location, dict) and isinstance(location.get("coords"), list)
                                               and len(location["coords"]) > 8
                                               for location in items)
                for items in json.loads(mapper.mapper_json).values()
            ),
            "interpretation": "Original retained NPC position metadata, not a verified quest opening, faction, incarnation or safe map action. Use only with independently supported entry/giver/frame proofs and the qualified map catalog; provider map keys are not UiMapIDs.",
        }

    def _quest_coordinate_result(self, args: dict[str, Any], operation_id: str,
                                 offered: Collection[str]) -> dict[str, Any]:
        from pipeline.research.guide_coordinates import CoordinatesUnavailable

        if self.coordinate_client is None:
            raise ValueError("The coordinate provider is not enabled")
        quest_name = self._quest_start_identity(args, offered)
        quest_operation, npc_operation = operation_id + "-quest", operation_id + "-npc"
        try:
            start, quest_operation = self._fetch_provider("quest", args["quest_id"], quest_name,
                expected_giver_name=args["giver_name"], operation_id=quest_operation)
            mapper, npc_operation = self._fetch_provider("npc", start.npc_id, start.npc_name,
                                                          operation_id=npc_operation)
        except CoordinatesUnavailable as exc:
            raise WikiUnavailable(exc.reason, exc.receipt_id) from exc
        identifier = "coordinate-" + digest({"npc_id": mapper.npc_id, "npc_raw": mapper.raw_sha256,
            "quest_id": start.quest_id, "quest_raw": start.raw_sha256, "giver": start.npc_name})[:24]
        self._coordinate_operations[identifier] = {"npc_id": mapper.npc_id, "name": start.npc_name,
            "operation_id": npc_operation, "quest_operation_id": quest_operation,
            "quest_id": start.quest_id, "quest_name": quest_name, "quest_giver_name": args["giver_name"]}
        result = self._mapper_result(mapper, npc_operation, identifier)
        result["source_kind"] = "retained_live_wowhead_quest_start_and_npc_mapper"
        result["interpretation"] = "The retained quest declares this giver and start marker. Alternative NPC positions are not phase-filtered; apply independent principal-route, faction, depiction and qualified-map checks. Provider map keys are not UiMapIDs."
        result["quest_start"] = {key: getattr(start, key) for key in (
            "source_url", "quest_id", "quest_name", "npc_id", "npc_name", "provider_area_key", "zone",
            "level_index", "x", "y", "raw_sha256", "observed_utc", "live_version", "json_start", "json_stop")}
        result["quest_start"].update(snapshot=self.coordinate_client.snapshot_metadata(quest_operation),
            document_id=args["document_id"],
            quest_evidence_id=args["quest_evidence_id"], quest_name_evidence_id=args["quest_name_evidence_id"],
            giver_evidence_id=args["giver_evidence_id"])
        return result

    @property
    def discovered_documents(self) -> dict[str, dict[str, str]]:
        """Detached reading leads from verified tool results, never lore claims."""
        return deepcopy(self._discovered_documents)

    def discovery_leads(self, limit: int = 24) -> dict[str, Any]:
        """Offer a bounded cross-role directory without exposing unread facts."""
        if not 1 <= limit <= 24:
            raise ValueError("Discovery lead packet limit must be between 1 and 24")
        documents = list(self._discovered_documents.values())
        captured_pages = {cap.identity.page_id for cap in self.library._captures.values()
                          if cap.acquisition_format != "legacy_snapshot" and cap.identity.wiki_id == self.wiki.wiki_id}
        candidates = [value for key, value in self._discovered_wiki_candidates.items()
                      if key not in self._captured_candidate_handles
                      and (value["page_id"] is None or value["page_id"] not in captured_pages)]
        if candidates:
            selected_documents: list[dict[str, str]] = []
            selected_candidates: list[dict[str, Any]] = []
            # Both kinds share the existing directory bound. A new candidate
            # cannot disappear merely because old document leads filled it.
            for index in range(max(len(documents), len(candidates))):
                if index < len(documents) and len(selected_documents) + len(selected_candidates) < limit:
                    selected_documents.append(documents[index])
                if index < len(candidates) and len(selected_documents) + len(selected_candidates) < limit:
                    selected_candidates.append(candidates[index])
                if len(selected_documents) + len(selected_candidates) == limit:
                    break
            return {
                "documents": deepcopy(selected_documents), "total": len(documents),
                "omitted_count": len(documents) - len(selected_documents),
                "wiki_candidates": deepcopy(selected_candidates), "wiki_candidate_total": len(candidates),
                "omitted_wiki_candidate_count": len(candidates) - len(selected_candidates),
                "directory_total": len(documents) + len(candidates),
                "directory_omitted_count": len(documents) + len(candidates) - len(selected_documents) - len(selected_candidates),
                "note": "Verified discovery leads only, not factual evidence. Wiki candidate titles/page IDs are observed lookup metadata; capture verifies canonical identity and original text. Read originals before citing them. Omitted leads remain searchable.",
            }
        return {"documents": deepcopy(documents[:limit]), "total": len(documents),
                "omitted_count": max(0, len(documents) - limit),
                "note": "Verified source-discovery leads only. Read a document before using its contents as evidence; additional omitted leads remain searchable."}

    def _remember_discovery(self, name: str, result: dict[str, Any], arguments: dict[str, Any] | None = None) -> None:
        if result.get("status") in {"invalid_request", "unavailable"}:
            return
        if name in {"wiki_search", "list_source_links"} or name in INSPECTION_TOOLS:
            rows = ([link for observation in result.get("observations", []) for link in observation.get("links", [])]
                    if name in INSPECTION_TOOLS else result.get("results" if name == "wiki_search" else "links", []))
            batch = {}
            for row in rows:
                handle = row.get("candidate_handle") if isinstance(row, dict) else None
                candidate = self.candidates.get(handle) if isinstance(handle, str) else None
                if candidate is None:
                    continue
                batch[candidate.handle] = {"candidate_handle": candidate.handle,
                                           "title": candidate.title, "page_id": candidate.page_id}
            # Recent verified batches take priority without reversing their
            # search ranking/link order or changing existing document ordering.
            self._discovered_wiki_candidates = {**batch, **{key: value for key, value in self._discovered_wiki_candidates.items() if key not in batch}}
            return
        if name == "search_sources":
            rows = result.get("results", [])
        elif name == "capture_wiki_page":
            rows = [result.get("document", {})]
        else:
            return  # Author prose, snippets, candidate URLs and arbitrary refs grant no document access.
        headers = self.library.documents
        for row in rows:
            doc = row.get("document_id") if isinstance(row, dict) else None
            if not isinstance(doc, str) or doc not in headers:
                continue
            observed_name = headers[doc].get("name")
            if isinstance(observed_name, str) and observed_name.strip():
                self._discovered_documents[doc] = {"document_id": doc, "name": observed_name}
                if name == "capture_wiki_page" and arguments is not None:
                    handle = arguments.get("candidate_handle")
                    if handle in self._discovered_wiki_candidates:
                        self._captured_candidate_handles.add(handle)

    def tool_schemas(self, *, allow_registry: bool = False,
                     authorized_registry_corrections: Mapping[str, Collection[str]] | None = None) -> list[dict[str, Any]]:
        string = {"type": "string"}
        query = {"type": "string", "minLength": 1, "maxLength": 256}
        count = {"type": "integer", "minimum": 1, "maximum": 20}
        start = {"type": "integer", "minimum": 0}
        chars = {"type": "integer", "minimum": 1, "maximum": self.read_cap}
        document = {"document_id": string}
        tools = [
            _tool("search_sources", {"query": query, "limit": count},
                  "Discover captured documents; snippets are leads, not factual evidence. Read the result."),
            _tool("read_source", {**document, "selection": {"type": ["string", "null"]}, "start": start, "max_chars": chars},
                  "Read coherent original prose, a heading or field:<id>, retaining scoped context. Resume with next_start."),
            _tool("read_context", {"handle": string, "start": start, "max_chars": chars},
                  "Open an offered original source notice, attribution, version label or reference."),
            _tool("list_source_links", {**document, "start": start, "limit": count},
                  "List typed original link occurrences. Approved wiki links can lead to a new capture; links prove no lore."),
            _tool("source_fields", {**document, "start": start, "limit": count},
                  "List original field names, then read field:<id>. A field name does not establish its value."),
            _tool("find_in_source", {**document, "query": query, "limit": count},
                  "Locate a phrase within original blocks; read the returned block selection for citeable context."),
            _tool("version_signals", {**document, "start": start, "limit": count},
                  "Inspect original version labels, categories and their scoped contexts. These do not establish a local story opening."),
            _tool("quest_structure", {**document, "start": start, "limit": count},
                  "Inspect available quest-field names without guessing sequence. Read original fields; absent edges prove nothing."),
            _tool("reread_evidence", {"evidence_id": string}, "Reopen exact previously offered evidence, including its source context."),
        ]
        if self.guide_v2:
            tools.append(_tool("inspect_quest_fields", {**document, "start": start, "limit": count, "max_chars": chars},
                               "Read up to20 literal Questbox fields in one total character allowance, with exact original pointers/scopes. start indexes fields; next_start resumes the inventory. Partial fields remain explicit; no inferred faction/grouping/entry."))
            for name, purpose in [
                ("inspect_roster", "Read original roster/list/table cells with headings, column coordinates, scoped labels and observed links; encounter membership is not hostility or current presence."),
                ("inspect_story_structure", "Read original story/quest structure with field, table, version and link scope; no inferred quest grouping, sequence, entry or significance."),
                ("inspect_media", "Read retained original media/file/filename leads with exact scope and explicit image metadata gaps; no download, depiction or rights approval."),
            ]:
                tools.append(_tool(name, {**document, "selection": {"type": ["string", "null"]},
                                          "start": start, "max_chars": chars},
                                   purpose + " Resume with continuation/next_start; use find_in_source and source_fields to locate selections."))
        if self.live:
            tools.extend([
                _tool("wiki_search", {"query": query, "limit": count},
                      "Discover ordinary articles only, not templates. For templates use an observed template/transclusion handle from inspect_roster, inspect_story_structure or list_source_links with capture_wiki_page. Without an observed handle retain the gap. Search snippets are not factual evidence."),
                _tool("capture_wiki_page", {"candidate_handle": string, "revision_id": {"type": ["integer", "null"], "minimum": 1}},
                      "Capture an offered approved-wiki candidate in the run's frozen acquisition format. Returns an original bounded read, with missing context explicit."),
            ])
        if self.coordinate_provider:
            tools.append(_tool("inspect_npc_coordinates", {
                "document_id": string, "npc_id": {"type": "integer", "minimum": 1}, "evidence_id": string,
            }, "Retrieve retained Live NPC map metadata from a positively read original NPC identity. Supply its NPC article document and original ID/Elinks-npc evidence, or an exact observed Elinks-NPC2 member. Membership permits lookup, not a current-ID choice by template order; a name or unread lead is insufficient. Coordinates remain subject to giver, faction, depiction and map checks. This does not retrieve lore or infer an initial story entry."))
            tools.append(_tool("inspect_quest_start_coordinates", {
                "document_id": string, "quest_id": {"type": "integer", "minimum": 1},
                "quest_evidence_id": string, "quest_name_evidence_id": string,
                "giver_evidence_id": string, "giver_name": string,
            }, "Retrieve an exact Live quest's declared starting NPC and start marker, then its retained NPC map metadata. Use when a general NPC article has an ambiguous or unrelated numeric identity. First read the complete original Questbox ID, name and start/giver fields belonging to the same quest template; provide an exact original giver name or link label. The quest name comes from its name field, not the wiki article title. External quest/NPC provenance is not wiki evidence, and faction, route, local opening and map qualification remain independent checks."))
            tools.append(_tool("inspect_quest_offer_variant", {
                "document_id": string, "quest_id": {"type": "integer", "minimum": 1},
                "quest_evidence_id": string, "quest_name_evidence_id": string,
                "giver_evidence_id": string, "giver_name": string,
            }, "Inspect one observed member of a complete original Wiki Questbox ID list. Provide complete ID/name/start fields from one template and an exact original giver candidate. An exact same-article Elinks-quest member may supply quest_evidence_id when that article has one Questbox with no ID field, or when its external ID disagrees with every existing Questbox ID claim. For a disagreement, first read every complete original Questbox ID field; all competing claims remain required proof. Keep whole name/start fields from that unique Questbox. Membership authorizes reading only; the provider must prove the exact offer/giver/faction. Identity-valid originals remain readable even if binding is unresolved. Read its full initial Description before judging a principal campaign/local offer; this does not prove universal availability."))
        if allow_registry:
            tools.append({"type": "function", "name": "register_targets", "strict": True,
                          "parameters": schema_for_model(RegistrationBatch),
                          "description": "Propose useful typed cards from actually read original identity, type and local-role evidence. For an existing requested instance whose instance_type is unknown, the same proposal can fill only that missing field while retaining its catalog identity/parent. Read explicit dungeon/raid evidence, including a relevant supporting article when needed; 'instance', title, level and player count do not establish it. All proposals remain provisional for independent source-editor review. Unknown card metadata stays in sourced prose; do not invent it or register a minor story merely to fill a card."})
            if authorized_registry_corrections:
                tools.append({"type": "function", "name": "withdraw_registry_targets", "strict": True,
                              "parameters": schema_for_model(WithdrawRegistryTargets),
                              "description": "Retire exact provisional targets or catalog field proposals identified by an offered saved-review finding, using the host-provided entry digest. Only authorized finding/target pairs can change. Withdrawing catalog metadata removes only its provisional field overlay, never the catalog page/identity. Originals remain in history; corrected proposals need fresh independent review."})
        return tools

    def _permission(self, name: str, args: dict[str, Any], documents: set[str], references: set[str]) -> None:
        if "document_id" in args and args["document_id"] not in documents:
            raise ValueError("Source document was not offered to this role")
        for key in ("handle", "candidate_handle", "evidence_id", "quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id"):
            if key in args and args[key] not in references:
                raise ValueError("Source handle was not offered to this role")
        if name == "capture_wiki_page" and args["candidate_handle"] not in self._discovered_wiki_candidates:
            raise ValueError("Wiki candidate has no successful discovery receipt in this run; replay/search the lead first")
        if name == "register_targets":
            # Check nested handles before receipt lookup too. A globally issued
            # record or another role's completed registration grants no access.
            for proposal in args["proposals"]:
                if proposal["document_id"] not in documents:
                    raise ValueError("Registry document was not offered to this role")
                ids = [*proposal["identity_evidence_ids"], *proposal["type_evidence_ids"],
                       *proposal["local_relation_evidence_ids"],
                       *(eid for field in proposal["metadata_fields"] for eid in field["evidence_ids"])]
                if set(ids) - references:
                    raise ValueError("Registry evidence was not offered to this role")

    def _extend(self, view: SourceView) -> None:
        if view.digest == self.view.digest:
            return
        if (view.capture_digests[:len(self.view.capture_digests)] != self.view.capture_digests
                or view.legacy_resolvers != self.view.legacy_resolvers
                or view.parser_policy_version != self.view.parser_policy_version
                or view.interpretation_policy_version != self.view.interpretation_policy_version):
            raise SourceSessionError("Source admission must extend the selected view without changing old meaning")
        old = self.library
        reader = CaptureLibrary(self.store, view, bindings=self.bindings)
        # Handles depend on immutable capture/range identity. Carry issued records
        # across an append so prior citations remain available to later roles.
        reader._records.update(deepcopy(old._records))
        reader._handle_digests.update(old._handle_digests)
        # Imported records retain their authenticated historical issue contexts
        # across the same ordinary append that preserves their evidence handles.
        if hasattr(old, "_retained_reader_views"):
            setattr(reader, "_retained_reader_views", dict(getattr(old, "_retained_reader_views")))
        self.view, self.library = view, reader

    def execute(self, name: str, args: dict[str, Any], *, operation_id: str, role: str,
                documents: set[str], references: set[str], allow_registry: bool = False,
                subject_id: str | None = None, offered_evidence_ids: set[str] | None = None,
                authorized_registry_corrections: Mapping[str, Collection[str]] | None = None) -> dict[str, Any]:
        """Save the exact helper result before it can enter a model conversation."""
        authority = {key: sorted(set(values)) for key, values in (authorized_registry_corrections or {}).items()}
        selected = next((tool for tool in self.tool_schemas(allow_registry=allow_registry,
                                                         authorized_registry_corrections=authority) if tool["name"] == name), None)
        permission_error = None
        registry_evidence: set[str] = set()
        offer_identity_evidence: set[str] = set()
        try:
            if selected is None:
                raise ValueError("Source action is not enabled")
            Draft202012Validator(selected["parameters"]).validate(args)
            self._permission(name, args, documents, references)
            if name == "inspect_npc_coordinates":
                self._coordinate_identity(args, offered_evidence_ids or set())
            if name == "inspect_quest_start_coordinates":
                self._quest_start_identity(args, offered_evidence_ids or set())
            if name == "inspect_quest_offer_variant":
                from pipeline.research.guide_quest_offers import offer_anchor_evidence_ids

                offer_identity_evidence = offer_anchor_evidence_ids(self.library, args, offered_evidence_ids or set())
            if name == "register_targets":
                for proposal in args["proposals"]:
                    registry_evidence.update([*proposal["identity_evidence_ids"], *proposal["type_evidence_ids"],
                                              *proposal["local_relation_evidence_ids"],
                                              *(eid for field in proposal["metadata_fields"] for eid in field["evidence_ids"])])
                if registry_evidence - (offered_evidence_ids or set()):
                    raise ValueError("Registry evidence was not actually read/offered to this role; reread the source lead first")
            if name in {"register_targets", "withdraw_registry_targets"}:
                if not role.endswith("-research") or not allow_registry:
                    raise ValueError("Registry proposals are available only in enabled research phases")
                if subject_id is None or args["subject_page_id"] != subject_id or subject_id not in references:
                    raise ValueError("Registry subject must match this phase's actually offered page")
            if name == "withdraw_registry_targets":
                if args["finding_key"] not in references:
                    raise ValueError("Registry withdrawal finding was not offered to this research role")
                target_ids = {target["target_id"] for target in args["targets"]}
                if target_ids - references or target_ids - set(authority.get(args["finding_key"], ())):
                    raise ValueError("Registry withdrawal targets need offered saved-finding authority")
        except (ValueError, SchemaError) as exc:
            permission_error = str(exc)[:1800]
        request: dict[str, Any] = {"name": name, "arguments": args, "role": role, "permission_error": permission_error}
        if name == "inspect_npc_coordinates":
            request["actually_offered_coordinate_evidence"] = sorted(
                {args.get("evidence_id")} & (offered_evidence_ids or set())
            )
        if name in {"inspect_quest_start_coordinates", "inspect_quest_offer_variant"}:
            request["actually_offered_coordinate_evidence"] = sorted(
                {args.get(key) for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
                & (offered_evidence_ids or set())
            )
        if name == "inspect_quest_offer_variant":
            request["actually_offered_offer_identity"] = sorted(offer_identity_evidence)
            request["actually_offered_offer_scope"] = sorted(eid for eid in offered_evidence_ids or set()
                if self.library.record(eid)["document_id"] == args.get("document_id")
                and self.library.record(eid).get("field_name", "").casefold() in {"side", "faction"})
        if name == "register_targets":
            request.update(allow_registry=allow_registry, subject_id=subject_id,
                           actually_offered_registry_evidence=sorted(registry_evidence & (offered_evidence_ids or set())))
        if name == "withdraw_registry_targets":
            request.update(allow_registry=allow_registry, subject_id=subject_id, authorized_registry_corrections=authority)
        fingerprint = digest(request)
        path = self.directory / "results" / f"{safe_id(operation_id)}.json"
        with run_lock(self.directory / "journal-lock"):
            if path.exists():
                receipt = json.loads(path.read_text(encoding="utf-8"))
                if receipt["fingerprint"] != fingerprint:
                    raise SourceSessionError("Source operation request/permission changed during replay")
                if receipt["status"] != "completed":
                    raise SourceSessionError("Source helper was interrupted before durable result; do not redispatch it")
                if receipt["result_hash"] != digest(receipt["result"]):
                    raise SourceSessionError("Saved source helper result changed")
                if operation_id not in self._applied:
                    if receipt["before_view"] != self.view.digest:
                        raise SourceSessionError("Source results must replay in their original view order")
                    before_registry = receipt.get("before_registry")
                    if before_registry is not None and before_registry != digest(self.registry.export_state()):
                        raise SourceSessionError("Registry effects must replay in their original order")
                    self._extend(self.store.get_view(receipt["after_view"]))
                    self._restore_receipt(receipt)
                    self._remember_discovery(name, receipt["result"], args)
                    self._applied.add(operation_id)
                if name in {"inspect_npc_coordinates", "inspect_quest_start_coordinates"} and receipt["result"].get("status") == "accepted":
                    restore = self._coordinate_result if name == "inspect_npc_coordinates" else self._quest_coordinate_result
                    restored = restore(args, operation_id, offered_evidence_ids or set())
                    if restored != receipt["result"]:
                        raise SourceSessionError("Retained coordinate response differs from its journaled metadata")
                if name == "inspect_quest_offer_variant" and receipt["result"].get("status") in {"accepted", "partial"}:
                    restored = self._quest_offer_result(args, operation_id, offered_evidence_ids or set())
                    if restored != receipt["result"]:
                        raise SourceSessionError("Retained offer capture/binding differs from its journaled originals")
                return deepcopy(receipt["result"])
            state_path = self.directory / "action-state.json"
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"attempts": 0}
            if state["attempts"] >= self.max_actions or (self.deadline is not None and time.time() >= self.deadline):
                raise SourceSessionError("Source action/deadline limit reached")
            state["attempts"] += 1
            atomic_json(state_path, state)
            before = self.view.digest
            receipt = {"schema_version": "source_tool_result.v1", "request": request, "fingerprint": fingerprint,
                       "status": "dispatching", "before_view": before,
                       "before_registry": digest(self.registry.export_state())}
            atomic_json(path, receipt)
            prior_records = set(self.library._records)
            try:
                result = ({"status": "invalid_request", "error": permission_error} if permission_error
                          else self._dispatch(name, args, operation_id, documents, references, offered_evidence_ids, authority))
            except WikiUnavailable as exc:
                result = {"status": "unavailable", "reason": exc.reason, "receipt_id": exc.receipt_id}
                if exc.reason == "article_search_scope_excludes_templates":
                    result["guidance"] = ("Article search excludes templates. Use an already observed template/transclusion "
                        "handle from inspect_roster, inspect_story_structure or list_source_links with capture_wiki_page; "
                        "if none was observed, retain the gap rather than inventing a handle.")
            except (ValueError, SchemaError) as exc:
                result = {"status": "invalid_request", "error": str(exc)[:1800]}
            records = {key: self._json_record(value) for key, value in self.library._records.items()
                       if key not in prior_records}
            receipt.update(status="completed", result=result, result_hash=digest(result), after_view=self.view.digest,
                           issued_records=records, candidates={k: asdict(v) for k, v in self.candidates.items()},
                           registry_state=self.registry.export_state())
            receipt["effects_hash"] = digest({key: receipt[key] for key in ("after_view", "issued_records", "candidates", "registry_state")})
            atomic_json(path, receipt)
            self._remember_discovery(name, result, args)
            self._applied.add(operation_id)
            return deepcopy(result)

    @staticmethod
    def _json_record(record: dict[str, Any]) -> dict[str, Any]:
        result = deepcopy(record)
        if isinstance(result.get("pointer"), SourcePointer):
            result["pointer"] = result["pointer"].model_dump(mode="json")
        return result

    def _restore_receipt(self, receipt: dict[str, Any]) -> None:
        keys = ["after_view", "issued_records", "candidates"]
        if "registry_state" in receipt:
            keys.append("registry_state")
        if receipt["effects_hash"] != digest({key: receipt[key] for key in keys}):
            raise SourceSessionError("Saved source helper effects changed")
        for key, row in receipt["issued_records"].items():
            record = deepcopy(row)
            if record.get("pointer") is not None:
                record["pointer"] = SourcePointer.model_validate(record["pointer"])
                if self.library.resolve(record["pointer"], document_id=record["document_id"])["text"] != record["text"]:
                    raise SourceSessionError("Replayed source record no longer resolves exactly")
            if record["document_id"] not in self.library.documents:
                raise SourceSessionError("Replayed evidence is outside the admitted view")
            self.library._records[key] = record
        for key, value in receipt["candidates"].items():
            candidate = self.wiki.register(value["title"], page_id=value["page_id"], snippet=value["snippet"])
            if candidate.handle != key:
                raise SourceSessionError("Replayed wiki candidate identity changed")
            self.candidates[key] = candidate
        if "registry_state" in receipt:
            self.registry.restore_state(receipt["registry_state"])

    def _candidate_result(self, candidate: WikiCandidate) -> dict[str, Any]:
        self.candidates[candidate.handle] = candidate
        return {"candidate_handle": candidate.handle, "title": candidate.title,
                "page_id": candidate.page_id, "snippet": candidate.snippet}

    def _dispatch(self, name: str, args: dict[str, Any], operation_id: str,
                  documents: set[str] | None = None, references: set[str] | None = None,
                  offered_evidence_ids: set[str] | None = None,
                  authorized_registry_corrections: Mapping[str, Collection[str]] | None = None) -> dict[str, Any]:
        reader = self.library
        if name == "inspect_npc_coordinates":
            return self._coordinate_result(args, operation_id, offered_evidence_ids or set())
        if name == "inspect_quest_start_coordinates":
            return self._quest_coordinate_result(args, operation_id, offered_evidence_ids or set())
        if name == "inspect_quest_offer_variant":
            return self._quest_offer_result(args, operation_id, offered_evidence_ids or set())
        if name == "withdraw_registry_targets":
            return self.registry.withdraw(args, authorized_corrections=authorized_registry_corrections or {})
        if name == "register_targets":
            return self.registry.admit(args, library=reader, offered_evidence_ids=offered_evidence_ids or set(),
                                       offered_documents=documents or set(),
                                       catalog_targets=reader.registry_targets(args["subject_page_id"]))
        if name == "search_sources":
            keys = ("document_id", "block_index", "name", "url", "source_role", "snippet", "score")
            return {"results": [{k: hit[k] for k in keys if k in hit} for hit in reader.search(args["query"], args["limit"])],
                    "snippets_are_evidence": False}
        if name == "read_source":
            return reader.read(**args)
        if name == "inspect_quest_fields":
            return inspect_quest_fields(reader, **args, whole_field_cap=self.read_cap)
        if name in INSPECTION_TOOLS:
            result = inspect_source(reader, name, **args)
            if self.live:
                for observation in result["observations"]:
                    for link in observation["links"]:
                        if not isinstance(link["url"], str) or not link["url"].startswith(("http://", "https://")):
                            continue
                        try:
                            link.update(self._candidate_result(self.wiki.register(link["url"])))
                        except ValueError:
                            continue  # Unsupported/external URLs remain observations, never capture capabilities.
                    for gap in observation["transclusion_gaps"]:
                        link = next((link for link in observation["links"]
                                     if link.get("target_title") == gap["template_title"]
                                     and link.get("candidate_handle")), None)
                        if link:
                            gap.update({key: link[key] for key in ("candidate_handle", "title", "page_id")})
            return result
        if name == "read_context":
            return reader.read_context(**args)
        if name == "reread_evidence":
            row = reader.record(args["evidence_id"])
            return {"units": [{k: v for k, v in row.items() if k != "pointer"}], "unread": 0, "next_start": None}
        if name == "wiki_search":
            return {"results": [self._candidate_result(c) for c in self.wiki.search(**args, operation_id=operation_id)],
                    "snippets_are_evidence": False}
        if name == "capture_wiki_page":
            acquisition = self.wiki.capture(args["candidate_handle"], mode=self.acquisition_mode,
                                            revision_id=args["revision_id"], operation_id=operation_id)
            cap = acquisition.capture
            if cap.digest not in self.view.capture_digests:
                view = self.view.model_copy(update={"capture_digests": (*self.view.capture_digests, cap.digest)})
                self.store.put_view(view)
                self._extend(view)
            document_id = next(doc for doc, item in self.library.documents.items() if item["capture_digest"] == cap.digest)
            return {"document": self.library.documents[document_id], "receipt_id": acquisition.receipt_id,
                    "source_view_ref": self.view.digest, **self.library.read(document_id, max_chars=self.read_cap)}
        document_id = args["document_id"]
        if name in {"source_fields", "quest_structure"}:
            result = reader.field_inventory(document_id, args["start"], args["limit"])
            if name == "quest_structure":
                result["relation_semantics"] = "unknown; field names and absent edges establish no ordering, ANY/ALL, or opening"
                result["note"] = "Original field inventory; read Description, Progress, Completion, sequence/faction fields with their scopes."
            return result
        if name == "list_source_links":
            links = reader.list_links(document_id)
            rows = []
            for link in links[args["start"]:args["start"] + args["limit"]]:
                row = deepcopy(link)
                if self.live and isinstance(link["url"], str) and link["url"].startswith(("http://", "https://")):
                    try:
                        row.update(self._candidate_result(self.wiki.register(link["url"])))
                    except ValueError:
                        pass  # External links remain visible, but are not capture capabilities.
                rows.append(row)
            stop = args["start"] + len(rows)
            return {"document_id": document_id, "links": rows, "total": len(links),
                    "next_start": stop if stop < len(links) else None, "links_are_evidence": False}
        if name == "version_signals":
            cap = reader._captures[document_id]
            # Coordinates for raw bodies stay in the capture store. Returning
            # all origins made an actual 41-category saved page exceed 16k
            # characters before a single passage was read.
            all_items = [
                {"kind": "version_marker", "id": v.id, "value": v.value,
                 "scope": [scope.model_dump(mode="json") for scope in v.scope]} for v in cap.version_markers
            ] + [{"kind": "category", "value": c.value, "provenance": c.provenance} for c in cap.categories]
            stop = min(len(all_items), args["start"] + args["limit"])
            return {"document_id": document_id, "items": all_items[args["start"]:stop],
                    "total": len(all_items), "next_start": stop if stop < len(all_items) else None,
                    "result_complete": stop >= len(all_items),
                    "context_handles": reader.documents[document_id]["context_handles"],
                    "limitations": list(cap.context_warnings), "content_status": cap.content_status,
                    "note": "Scoped observations, not a resolved local timeline or disclosure decision."}
        if name == "find_in_source":
            matches = []
            query = args["query"].casefold()
            for unit in reader._units[document_id]:
                at = unit["text"].casefold().find(query)
                if at >= 0:
                    matches.append({"selection": unit["block_id"], "headings": unit["headings"],
                                    "snippet": unit["text"][max(0, at - 100):at + len(args["query"]) + 160]})
            return {"document_id": document_id, "matches": matches[:args["limit"]], "total": len(matches),
                    "snippets_are_evidence": False}
        raise ValueError("Unknown source tool")


def validate_npc_coordinate_identity(library: Any, args: dict[str, Any], offered: Collection[str]) -> str:
    """Validate the original identity anchor for live or retained NPC proof."""
    evidence_id = args["evidence_id"]
    if evidence_id not in offered:
        raise ValueError("NPC identity evidence was not actually delivered to this role")
    row = library.record(evidence_id)
    pointer = library.pointer_for(evidence_id)
    if (row["document_id"] != args["document_id"] or pointer is None
            or row.get("source_provenance") == "legacy_derived_parser_observation"
            or library.resolve(pointer)["text"] != row["text"]):
        raise ValueError("NPC lookup needs a resolved original identity from this document")
    identifier = str(args["npc_id"])
    field = row.get("field_name", "").strip().casefold()
    group = row.get("field_group", "").strip().casefold()
    numeric_field = row["text"].strip() == identifier and (
        (field in {"id", "npc id", "npcid"} and group in {"npcbox", "creaturebox", "infobox npc", "infobox character"})
        or (group == "elinks-npc" and field in {"1", "id"})
    )
    from pipeline.research.guide_maps import original_npc_template_identity

    numeric_field = numeric_field or original_npc_template_identity(library, row, args["npc_id"])
    observed_link = False
    if not numeric_field:
        from pipeline.research.guide_inventory import _links_in_excerpt

        for link in _links_in_excerpt(library, row):
            parsed = urlsplit(link.get("url", link.get("href", "")))
            if (parsed.scheme == "https" and parsed.netloc in {"www.wowhead.com", "wowhead.com"}
                    and (parsed.path == "/npc=" + identifier or parsed.path.startswith("/npc=" + identifier + "/"))):
                observed_link = True
    if not numeric_field and not observed_link:
        raise ValueError("NPC numeric identity is not positively bound by the offered original field/link")
    name = library.documents[args["document_id"]]["name"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError("NPC identity needs an observed canonical name")
    return name
