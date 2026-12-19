"""Opt-in source-backed research preview; no installation or release change.

The run copies its inputs, freezes code/settings, and saves each completed phase.
Unfinished phases replay the client's durable operation IDs. Source text is data;
only the fixed host source tools and terminal submission can execute.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaValidationError
from pydantic import BaseModel, ValidationError

from pipeline.aag.retirement import reject_legacy_aag_generation
from pipeline.addon.package_runtime import project_page
from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.ai.turns import build_response_body
from pipeline.common.page_catalog import PageCatalog, PageLink, load_page_catalog
from pipeline.contracts.models import InstancePage, SourcePointer, ZonePage
from pipeline.research import prompts
from pipeline.research.authoring import derive_author_artifacts, validate_authoring
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.context_window import ReadRestriction, ReadWindow, original_result_present
from pipeline.research.corrections import (
    BoundaryDependencyReceipt,
    ResearchCorrectionPayload,
    boundary_receipt_current,
    make_boundary_receipt,
    validate_research_correction,
)
from pipeline.research.guide_delivery import (
    ORIGINAL_DELIVERY_POLICY,
    history_original_records,
    merge_original_records,
    original_delivery_receipt,
    packet_original_records,
    validate_original_records,
)
from pipeline.research.library import SourceLibrary

if TYPE_CHECKING:
    from pipeline.research.guide_correction_runtime import GuideCorrectionBootstrap
    from pipeline.research.inputs import LoadedCaptureInput
from pipeline.research.models import (
    AuthoringPayload,
    BoundaryCheckPayload,
    BriefRepairPayload,
    EditorialDraftPayload,
    PageBriefPayload,
    ProjectedTextUnit,
    Question,
    SourceReviewPayload,
    compute_completeness,
    schema_for_model,
    validate_brief_repair,
    validate_evidence_references,
    validate_reference_keys,
    validate_review_submission,
    validate_source_review,
)
from pipeline.research.packets import editor_review_view, referenced_evidence, select_source_packet
from pipeline.research.projection import (
    PageMetadata,
    Projection,
    catalog_metadata_audit_unit,
    project_draft,
)
from pipeline.research.proposals import (
    ProposalAdapter,
    ProposalReconsiderationRequired,
    ProposalSession,
)
from pipeline.research.registry import (
    RegistrationBatch,
    _url_identity,
    strip_catalog_metadata_enrichment,
)
from pipeline.research.runtime import (
    ResearchRuntimeError,
    RunState,
    atomic_bytes,
    atomic_json,
    canonical_bytes,
    digest,
    run_lock,
    safe_id,
)
from pipeline.research.wire import compact_source_records, expand_source_records

_EMPTY_SCHEMA = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
_Model = TypeVar("_Model", bound=BaseModel)
_PLACE_SOURCE_TOOLS = frozenset({
    "search_sources", "read_source", "read_context", "list_source_links", "source_fields",
    "find_in_source", "version_signals", "reread_evidence", "inspect_media",
    "wiki_search", "capture_wiki_page",
})
ResearchTransport = CodexResearchClient
ResearchLedger = CodexCampaignLedger


@dataclass(frozen=True)
class ResearchConfiguration:
    codex_run_max_calls: int = 100
    codex_run_max_tokens: int = 3000000
    orientation_chars: int = 12000
    read_chars: int = 6000
    research_turns: int = 24
    boundary_turns: int = 8
    writer_turns: int = 4
    review_turns: int = 8
    initial_research_turns: int = 10
    targeted_research_turns: int = 6
    boundary_check_turns: int = 4
    review_check_turns: int = 4
    max_revisits: int = 2
    guide_revision_limit: int = 1
    deadline_seconds: int = 5400
    research_input_target: int = 36000
    editorial_input_target: int = 40000
    max_output_tokens: int = 6000
    max_input_tokens: int = 48000
    publication_format: Literal["legacy-v1", "guide-v2"] = "legacy-v1"
    coordinate_provider: Literal["none", "live-wowhead"] = "none"
    author_variant: Literal["separate", "combined", "integrated"] = "combined"
    compare_direct: bool = False
    live_sources: bool = False
    acquisition_mode: Literal["revision_wikitext", "rendered_html"] = "revision_wikitext"
    source_max_actions: int = 200
    source_max_attempts: int = 50

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> ResearchConfiguration:
        """Decode a complete frozen configuration without historical default guesses."""
        if cls is ResearchConfiguration and isinstance(record, Mapping) and "aag_gazetteer_section" in record:
            base = cls.from_record({key: value for key, value in record.items() if key != "aag_gazetteer_section"})
            if not isinstance(base, AagGazetteerResearchConfiguration):
                raise ValueError("Importing a Gazetteer section requires its explicit guide selection")
            return ImportedGazetteerResearchConfiguration(**asdict(base), aag_gazetteer_section=record["aag_gazetteer_section"])
        if cls is ResearchConfiguration and isinstance(record, Mapping) and "aag_gazetteer_selection" in record:
            if "aag_image_selection" in record or "aag_trial_selection" in record:
                raise ValueError("Gazetteer AAG cannot be combined with another AAG selection")
            base = cls.from_record({key: value for key, value in record.items() if key != "aag_gazetteer_selection"})
            return AagGazetteerResearchConfiguration(**asdict(base),
                aag_gazetteer_selection=record["aag_gazetteer_selection"])
        if cls is ResearchConfiguration and isinstance(record, Mapping) and "aag_image_selection" in record:
            if "aag_trial_selection" in record:
                raise ValueError("Image AAG and editorial trials are separate explicit modes")
            base = cls.from_record({key: value for key, value in record.items() if key != "aag_image_selection"})
            return AagImageResearchConfiguration(**asdict(base), aag_image_selection=record["aag_image_selection"])
        if cls is ResearchConfiguration and isinstance(record, Mapping) and "aag_trial_selection" in record:
            base = cls.from_record({key: value for key, value in record.items() if key != "aag_trial_selection"})
            return AagTrialResearchConfiguration(**asdict(base), aag_trial_selection=record["aag_trial_selection"])
        expected = {field.name: field for field in fields(cls)}
        if not isinstance(record, Mapping) or set(record) != set(expected):
            missing = sorted(set(expected) - set(record)) if isinstance(record, Mapping) else sorted(expected)
            unknown = sorted(set(record) - set(expected)) if isinstance(record, Mapping) else []
            raise ValueError(f"saved_configuration_not_exact: missing={missing}, unknown={unknown}")
        for name, field in expected.items():
            if type(record[name]) is not type(field.default):
                raise ValueError(f"saved_configuration_invalid_type: {name}")
        return cls(**record)

    def __post_init__(self) -> None:
        if not 1 <= self.orientation_chars <= 16000 or not 1 <= self.read_chars <= 16000:
            raise ValueError("Source orientation/read caps must be between 1 and 16000 characters")
        if self.research_turns < 2 or min(self.boundary_turns, self.writer_turns, self.review_turns) < 1:
            raise ValueError("Roles require positive turns and research must reserve reconciliation")
        if min(self.initial_research_turns, self.targeted_research_turns,
               self.boundary_check_turns, self.review_check_turns) < 1:
            raise ValueError("Individual research and check scopes require positive turns")
        if not 0 <= self.max_revisits <= 2 or self.deadline_seconds <= 0:
            raise ValueError("At most two revisits and a positive original deadline are required")
        if type(self.guide_revision_limit) is not int or not 0 <= self.guide_revision_limit <= 3:
            raise ValueError("Guide editorial revision limit must be an integer between zero and three")
        if self.author_variant not in {"separate", "combined", "integrated"}:
            raise ValueError("Unknown author variant")
        if self.author_variant == "combined" and self.compare_direct:
            raise ValueError("compare_direct requires the explicit separate profile; combined author packets are not a matched direct comparison")
        if min(self.research_input_target, self.editorial_input_target, self.max_output_tokens, self.max_input_tokens) <= 0:
            raise ValueError("Context targets and output allowance must be positive")
        if self.publication_format not in {"legacy-v1", "guide-v2"}:
            raise ValueError("Choose an explicit supported guide publication format")
        if self.coordinate_provider not in {"none", "live-wowhead"}:
            raise ValueError("Choose an explicit supported coordinate provider")
        if self.coordinate_provider != "none" and (self.publication_format != "guide-v2" or not self.live_sources):
            raise ValueError("External coordinate retrieval requires explicit live guide-v2 research")
        if min(self.codex_run_max_calls, self.codex_run_max_tokens) <= 0:
            raise ValueError("Codex call/token guards must be positive")
        if self.acquisition_mode not in {"revision_wikitext", "rendered_html"}:
            raise ValueError("Choose one explicit source acquisition format")
        if min(self.source_max_actions, self.source_max_attempts) <= 0:
            raise ValueError("Source lifetime limits must be positive")


@dataclass(frozen=True)
class AagTrialResearchConfiguration(ResearchConfiguration):
    """Trial-only configuration; ordinary saved configuration bytes stay exact."""
    aag_trial_selection: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        from pipeline.aag.contracts import AagTrialSelection

        selection = AagTrialSelection.model_validate(self.aag_trial_selection)
        if self.publication_format != "guide-v2":
            raise ValueError("AAG editorial trial requires the guide-v2 route")
        object.__setattr__(self, "aag_trial_selection", selection.model_dump(mode="json"))


@dataclass(frozen=True)
class AagGazetteerResearchConfiguration(ResearchConfiguration):
    """Only explicitly selected guide runs use the paired writer and editor."""
    aag_gazetteer_selection: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        from pipeline.aag.gazetteer_guide import validate_selection

        if self.publication_format != "guide-v2" or self.aag_gazetteer_selection is None:
            raise ValueError("Gazetteer AAG requires a guide-v2 selection")
        object.__setattr__(self, "aag_gazetteer_selection", validate_selection(self.aag_gazetteer_selection))


@dataclass(frozen=True)
class ImportedGazetteerResearchConfiguration(AagGazetteerResearchConfiguration):
    """Bind a particular standalone report without changing ordinary C runs."""
    aag_gazetteer_section: dict[str, str] | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        from pipeline.aag.gazetteer_guide import SectionReference

        ref = SectionReference.model_validate(self.aag_gazetteer_section)
        object.__setattr__(self, "aag_gazetteer_section", ref.model_dump(mode="json"))


@dataclass(frozen=True)
class AagImageResearchConfiguration(ResearchConfiguration):
    """Explicit image collection/caption mode; ordinary configuration stays exact."""
    aag_image_selection: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        from pipeline.aag.contracts import AagImageSelection

        selection = AagImageSelection.model_validate(self.aag_image_selection)
        if self.publication_format != "guide-v2":
            raise ValueError("Image AAG requires the guide-v2 route")
        object.__setattr__(self, "aag_image_selection", selection.model_dump(mode="json"))


@dataclass
class _Phase:
    payload: BaseModel
    history: list[dict[str, Any]]
    offered: set[str]
    operation_id: str
    artifact_path: str | None = None
    actual_originals: dict[str, dict[str, Any]] | None = None


def _hash_file(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _gazetteer_code() -> dict[str, str]:
    from pipeline.aag.gazetteer import implementation_sha256

    adapter = Path(__file__).resolve().parents[1] / "aag" / "gazetteer_guide.py"
    return {"service": implementation_sha256(), "adapter": _hash_file(adapter)}


LEGACY_CODE_PROFILE = "research_active_code.v1"
HISTORICAL_V2_CODE_PROFILE = "research_active_code.v2"
HISTORICAL_V3_CODE_PROFILE = "research_active_code.v3"
HISTORICAL_V4_CODE_PROFILE = "research_active_code.v4"
HISTORICAL_V5_CODE_PROFILE = "research_active_code.v5"
HISTORICAL_V6_CODE_PROFILE = "research_active_code.v6"
HISTORICAL_V7_CODE_PROFILE = "research_active_code.v7"
CURRENT_CODE_PROFILE = "research_active_code.v8"
ACTIVE_CODE_V8_ADDITIONS = (
    "pipeline/research/historical_verification.py",
    "pipeline/ai/codex_web_client.py", "pipeline/aag/__init__.py",
    "pipeline/aag/contracts.py", "pipeline/aag/prompts.py", "pipeline/aag/author.py",
    "pipeline/aag/review.py", "pipeline/aag/service.py", "pipeline/aag/guide_adapter.py",
    "pipeline/aag/commands.py", "pipeline/aag/execution.py",
    "pipeline/aag/retirement.py",
    "pipeline/aag/compatibility.py", "pipeline/aag/guide_return.py",
)
ACTIVE_CODE_V7_ADDITIONS = ("pipeline/research/place_research.py",)
ACTIVE_CODE_V6_ADDITIONS = (
    "pipeline/research/visual_evidence.py", "pipeline/research/visual_acquisition.py",
    "pipeline/research/guide_aag_visual_inputs.py",
)
ACTIVE_CODE_V4_ADDITIONS = ("pipeline/research/guide_source_coverage_revision.py",)
ACTIVE_CODE_V5_ADDITIONS = (
    "pipeline/research/guide_aag_contracts.py", "pipeline/research/guide_aag_research.py",
    "pipeline/research/guide_aag_caption.py", "pipeline/research/guide_aag_review.py",
    "pipeline/research/guide_aag_inputs.py", "pipeline/research/guide_aag_stage.py",
    "pipeline/research/guide_aag_commands.py", "pipeline/research/guide_aag_archive.py",
    "pipeline/evaluation/aag.py",
)
# Extend this explicit active dependency registry when a new shared helper is
# introduced. Historical v1 membership and dictionary hash domains stay intact.
ACTIVE_CODE_V2_ADDITIONS = (
    "pipeline/research/guide_story_reconciliation.py",
    "pipeline/research/guide_editorial_policy.py",
    "pipeline/research/guide_entry_prefix.py",
    "pipeline/research/guide_entry_prefix_service.py",
    "pipeline/research/guide_selection_resume.py",
    "pipeline/research/guide_role_views.py",
    "pipeline/research/guide_history_experiment.py",
    "pipeline/research/guide_source_fidelity.py",
    "pipeline/research/guide_history_style.py",
    "pipeline/research/guide_landmarks.py",
    "pipeline/research/source_links.py",
    "pipeline/research/guide_authoring_artifacts.py",
    "pipeline/research/guide_correction_output.py",
    "pipeline/research/guide_correction_assembly.py",
    "pipeline/discovery/quest_record.py",
    "pipeline/evaluation/importers.py", "pipeline/evaluation/source_headers.py",
    "pipeline/evaluation/evidence.py", "pipeline/evaluation/store.py", "pipeline/evaluation/models.py",
    "pipeline/addon/approval.py", "pipeline/addon/authoring_receipt.py",
    "pipeline/addon/guide_catalog.py", "pipeline/research/archive_read_context.py",
    "tests/lua/wow_stubs.lua",
    "pipeline/common/io.py", "pipeline/common/run_context.py",
)

ACTIVE_CODE_V3_ADDITIONS = (
    "pipeline/research/guide_quality_policy.py",
    "pipeline/research/guide_caption.py",
    "pipeline/research/guide_body.py",
    "pipeline/research/guide_public_selection.py",
    "pipeline/research/guide_question_dependencies.py",
    "pipeline/research/guide_descriptive.py",
    "pipeline/research/guide_public_selection_io.py",
    "pipeline/research/guide_owned_results.py",
    "pipeline/research/guide_owned_handoff.py",
)


def _code_profile(frozen: Mapping[str, Any] | None = None) -> str:
    """Select current execution or its exact recorded membership recipe."""
    profile = CURRENT_CODE_PROFILE if frozen is None else frozen.get("code_profile", LEGACY_CODE_PROFILE)
    if profile not in (LEGACY_CODE_PROFILE, HISTORICAL_V2_CODE_PROFILE, HISTORICAL_V3_CODE_PROFILE,
            HISTORICAL_V4_CODE_PROFILE, HISTORICAL_V5_CODE_PROFILE, HISTORICAL_V6_CODE_PROFILE,
            HISTORICAL_V7_CODE_PROFILE, CURRENT_CODE_PROFILE):
        raise ValueError(f"Unknown research code profile: {profile!r}")
    return cast(str, profile)


def recorded_code_identity(frozen: Mapping[str, Any]) -> dict[str, str]:
    """Describe recorded evidence without comparing it with today's code bytes."""
    return {"code_profile": _code_profile(frozen), "code_sha256": digest(frozen.get("code", {}))}


def _code_fingerprints(profile: str = CURRENT_CODE_PROFILE, *, root: Path | None = None) -> dict[str, str]:
    profile = _code_profile({"code_profile": profile})
    root = root if root is not None else Path(__file__).resolve().parents[2]
    names = [
        "pipeline/research/stage.py", "pipeline/research/models.py", "pipeline/research/projection.py",
        "pipeline/research/library.py", "pipeline/research/runtime.py", "pipeline/research/prompts.py",
        "pipeline/ai/turns.py", "pipeline/common/page_catalog.py",
        "pipeline/contracts/models.py", "pipeline/addon/package_runtime.py", "addon/Core.lua",
        "pipeline/generate/saved_evidence.py", "schemas/v1/zone_page.schema.json", "schemas/v1/instance_page.schema.json",
        "pipeline/ai/research_tokens.py", "pyproject.toml", "uv.lock", "pipeline/research/commands.py",
        "pipeline/research/wire.py",
        "pipeline/research/proposals.py", "pipeline/research/guide_roster_proposals.py",
        "pipeline/research/guide_delivery.py",
        "pipeline/research/guide_owner_inputs.py",
        "pipeline/research/captures.py", "pipeline/research/capture_library.py",
        "pipeline/research/normalization.py", "pipeline/research/wiki.py",
        "pipeline/research/tools.py", "pipeline/research/packets.py",
        "pipeline/research/registry.py",
        "pipeline/research/corrections.py", "pipeline/research/context_window.py",
        "pipeline/research/inputs.py",
        "pipeline/research/authoring.py",
        "pipeline/research/service.py",
        "pipeline/research/results.py",
    ]
    if (root / "pipeline/research/comparison.py").is_file():
        names.append("pipeline/research/comparison.py")
    for name in (
        "pipeline/ai/config.py", "pipeline/ai/codex_research_client.py", "pipeline/research/codex_runtime.py",
        "pipeline/contracts/guide_v2.py", "pipeline/addon/guide_v2.py", "addon/GuideV2.lua",
        "pipeline/research/guide_models.py", "pipeline/research/guide_inventory.py",
        "pipeline/research/observations.py", "pipeline/research/guide_prompts.py",
        "pipeline/research/guide_stories.py", "pipeline/research/guide_maps.py", "pipeline/research/guide_cast.py",
        "pipeline/research/guide_coordinates.py",
        "pipeline/research/guide_quest_coordinates.py",
        "pipeline/research/guide_quest_offers.py", "pipeline/research/guide_quest_offer_capture.py",
        "pipeline/research/guide_research.py", "pipeline/research/guide_authoring.py",
        "pipeline/research/guide_entries.py", "pipeline/research/guide_selection_proposals.py",
        "pipeline/research/guide_review.py",
        "pipeline/research/guide_quest_fields.py",
        "pipeline/research/guide_workflow.py", "pipeline/research/guide_writer_context.py",
        "pipeline/research/guide_source_review_context.py",
        "pipeline/research/guide_pending_scope.py",
        "pipeline/research/guide_prose_repair.py",
        "pipeline/research/guide_correction_contracts.py", "pipeline/research/guide_correction_runtime.py",
        "pipeline/research/guide_component_checkpoints.py", "pipeline/research/guide_owner_prose.py",
        "pipeline/research/guide_interrupted_finish.py",
        "pipeline/research/guide_cast_role_return.py", "pipeline/research/guide_retained_authoring.py",
        "pipeline/research/guide_correction_cycle.py", "pipeline/research/guide_decision_context.py",
        "pipeline/research/guide_entry_proposals.py",
        "pipeline/research/guide_map_witnesses.py",
        "pipeline/research/guide_correction_inputs.py", "pipeline/research/guide_provider_reuse.py",
        "pipeline/research/guide_entry_scope.py", "pipeline/research/guide_selection_corrections.py",
        "pipeline/research/guide_correction_entries.py", "pipeline/research/guide_correction_authoring.py",
        "pipeline/research/guide_corrections.py",
    ):
        if (root / name).is_file():
            names.append(name)
    names.extend(path.relative_to(root).as_posix() for path in sorted((root / "schemas/v2").glob("*.schema.json")))
    names.extend(path.relative_to(root).as_posix() for path in sorted((root / "pipeline/data/maps").glob("*")) if path.is_file())
    if profile in (HISTORICAL_V2_CODE_PROFILE, HISTORICAL_V3_CODE_PROFILE, HISTORICAL_V4_CODE_PROFILE,
            HISTORICAL_V5_CODE_PROFILE, HISTORICAL_V6_CODE_PROFILE, HISTORICAL_V7_CODE_PROFILE, CURRENT_CODE_PROFILE):
        names.extend(ACTIVE_CODE_V2_ADDITIONS)
    if profile in (HISTORICAL_V3_CODE_PROFILE, HISTORICAL_V4_CODE_PROFILE, HISTORICAL_V5_CODE_PROFILE, HISTORICAL_V6_CODE_PROFILE, HISTORICAL_V7_CODE_PROFILE, CURRENT_CODE_PROFILE):
        names.extend(ACTIVE_CODE_V3_ADDITIONS)
    if profile in (HISTORICAL_V4_CODE_PROFILE, HISTORICAL_V5_CODE_PROFILE, HISTORICAL_V6_CODE_PROFILE, HISTORICAL_V7_CODE_PROFILE, CURRENT_CODE_PROFILE):
        names.extend(ACTIVE_CODE_V4_ADDITIONS)
    if profile in (HISTORICAL_V5_CODE_PROFILE, HISTORICAL_V6_CODE_PROFILE, HISTORICAL_V7_CODE_PROFILE, CURRENT_CODE_PROFILE):
        names.extend(ACTIVE_CODE_V5_ADDITIONS)
    if profile in (HISTORICAL_V6_CODE_PROFILE, HISTORICAL_V7_CODE_PROFILE, CURRENT_CODE_PROFILE):
        names.extend(ACTIVE_CODE_V6_ADDITIONS)
    if profile in (HISTORICAL_V7_CODE_PROFILE, CURRENT_CODE_PROFILE):
        names.extend(ACTIVE_CODE_V7_ADDITIONS)
    if profile == CURRENT_CODE_PROFILE:
        names.extend(ACTIVE_CODE_V8_ADDITIONS)
    return {name: _hash_file(root / name) for name in names}


def _settings(client: ResearchTransport) -> dict[str, Any]:
    counter_record = getattr(client.input_counter, "record", None)
    result = {
        "endpoint": client.endpoint, "model": client.model, "reasoning_effort": client.reasoning_effort,
        "service_tier": client.service_tier, "max_input_tokens": client.max_input_tokens,
        "max_output_tokens": client.max_output_tokens,
        "input_count_mode": "qualified_counter" if client.input_counter else "utf8_bytes_plus_4096",
        "input_counter": counter_record() if callable(counter_record) else {"mode": "custom_counter" if client.input_counter else "utf8_bytes_plus_4096"},
    }
    result["execution"] = client.execution_record()
    result["backend"] = "codex_subscription"
    return result


def _snapshot_path(source_run: Path) -> Path:
    for name in ("data/ingest/source_snapshots.json", "data/raw/source_snapshots.ndjson", "source_snapshots.json"):
        if (source_run / name).is_file():
            return source_run / name
    raise ValueError("Source run has no saved source snapshots")


def _records(library: SourceLibrary, ids: set[str]) -> dict[str, Any]:
    rows = [library.record(eid) for eid in ids]
    rows.sort(key=lambda row: (row["document_id"], row.get("block_index") if isinstance(row.get("block_index"), int) else -1,
                               row.get("start", 0), row["evidence_id"]))
    return compact_source_records([{key: value for key, value in row.items() if key != "pointer"} for row in rows])


def _source_result(result: dict[str, Any]) -> dict[str, Any]:
    """Use the same lossless source layout for orientation and tool results."""
    return {**result, "units": compact_source_records([
        {key: value for key, value in row.items() if key != "pointer"} for row in result["units"]
    ])}


def _packet_with_sources(packet: dict[str, Any], library: SourceLibrary, ids: set[str],
                         *, required_ids: set[str] | None = None) -> dict[str, Any]:
    """Include coherent originals, keeping omitted readings discoverable."""
    orientation = packet["orientation"]
    if "units" in orientation:
        units = orientation["units"]
        orientation_ids = [unit["evidence_id"] for unit in
                           (expand_source_records(units) if isinstance(units, dict) else units)]
    else:
        orientation_ids = orientation["evidence_ids"]
    selection = select_source_packet(library, required_ids=ids if required_ids is None else required_ids,
                                     orientation_ids=orientation_ids, available_ids=ids)
    # Mandatory passages are never silently truncated. The complete transformed
    # request is measured by phase(); an overflow remains explicit in the packet.
    result = {**packet, "orientation": {
        **{key: value for key, value in orientation.items() if key != "units"},
        "evidence_ids": orientation_ids,
    }, **selection.packet()}
    result.pop("registry_evidence", None)  # Its original records are in source_records.
    return result


def _offered(packet: Any) -> tuple[set[str], set[str], set[str]]:
    evidence: set[str] = set()
    documents: set[str] = set()
    references: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("evidence_id", "document_id", "context_handle", "candidate_handle", "representation_ref", "key", "id", "source_id"):
                item = value.get(key)
                if isinstance(item, str):
                    references.add(item)
                    if key == "evidence_id":
                        evidence.add(item)
                    if key == "document_id":
                        documents.add(item)
            references.update(item for item in value.get("context_handles", []) if isinstance(item, str))
            # Omitted originals are rereadable leads, not supplied factual proof.
            references.update(item for item in value.get("omitted_evidence_ids", []) if isinstance(item, str))
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(packet)
    return evidence, documents, references


def _history_reference_keys(history: Sequence[Mapping[str, Any]]) -> set[str]:
    """Decode only host input/output envelopes, never model arguments or prose."""
    refs: set[str] = set()
    for item in history:
        value = (item.get("content") if item.get("role") == "user" else
            item.get("output") if item.get("type") == "function_call_output" else None)
        if value is not None:
            refs.update(_offered(json.loads(value) if isinstance(value, str) else value)[2])
    return refs


def _host_question_target_keys(packet: dict[str, Any]) -> set[str]:
    """Keep retained semantic addresses available without granting source proof.

    Only the initial host packet uses this projection. Source results, raw
    history and model submissions must never acquire this authority. Traverse
    the named semantic wrappers only, not arbitrary source/provider dictionaries.
    """
    collections = {"prior_source_questions", "context_source_questions", "source_questions",
                   "questions", "source_gaps", "open_questions"}
    containers = {"brief", "research", "reconciled_research", "boundary", "independent_boundary",
                  "checked_basis", "checked_research", "entries", "guide_entries", "frozen_cast", "cast",
                  "story_decisions", "prior_story_decisions", "retained_story_decisions",
                  "provisional_story_decisions"}
    targets: set[str] = set()

    def visit(value: Any) -> None:
        if not isinstance(value, dict):
            return
        for key, item in value.items():
            if key in collections and isinstance(item, list):
                for row in item:
                    try:
                        question = Question.model_validate(row)
                    except ValidationError:
                        continue  # A similar-looking source/metadata row grants nothing.
                    targets.update(question.affected_keys)
            elif key in containers:
                visit(item)

    visit(packet)
    return targets


def _error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return json.dumps(exc.errors(include_input=False, include_url=False), default=str)[:1800]
    return str(exc)[:1800]


def _smaller_read(name: str, args: dict[str, Any], result: dict[str, Any],
                  library: SourceLibrary, read_cap: int) -> ReadRestriction | None:
    if name == "inspect_quest_fields":
        units = result.get("units", [])
        if isinstance(units, dict):
            units = expand_source_records(units)
        for unit in units:
            if unit.get("field_id") is None or not isinstance(unit.get("start"), int):
                continue
            size = unit["end"] - unit["start"]
            if size > 1:
                return ReadRestriction("read_source", unit["document_id"], unit["start"],
                                       max(1, size // 2), size, f"field:{unit['field_id']}")
        return None
    if name in {"inspect_roster", "inspect_story_structure", "inspect_media"}:
        size = args["max_chars"]
        return (ReadRestriction.from_read("read_source", args, max_chars=max(1, size // 2))
                if size > 1 else None)
    if name in {"read_source", "read_context"}:
        size = args["max_chars"]
        return ReadRestriction.from_read(name, args, max_chars=max(1, size // 2)) if size > 1 else None
    if name in {"capture_wiki_page", "inspect_quest_offer_variant"}:
        document = result.get("document", {})
        identifier = document.get("document_id")
        if isinstance(identifier, str) and read_cap > 1:
            return ReadRestriction("read_source", identifier, 0, max(1, read_cap // 2), read_cap)
    if name == "reread_evidence":
        row = library.record(args["evidence_id"])
        size = len(row["text"])
        if size > 1 and row.get("context_handle") and isinstance(row.get("start"), int):
            return ReadRestriction("read_context", row["context_handle"], row["start"],
                                   max(1, size // 2), size)
        selection = (f"field:{row['field_id']}" if row.get("field_id") else row.get("block_id"))
        if size > 1 and selection is not None and isinstance(row.get("start"), int):
            return ReadRestriction("read_source", row["document_id"], row["start"],
                                   max(1, size // 2), size, selection)
    return None


def _source_tools(read_cap: int) -> list[dict[str, Any]]:
    def tool(name: str, properties: dict[str, Any], description: str) -> dict[str, Any]:
        return {"type": "function", "name": name, "description": description, "strict": True,
                "parameters": {"type": "object", "properties": properties,
                               "required": list(properties), "additionalProperties": False}}
    return [
        tool("search_sources", {"query": {"type": "string", "minLength": 1, "maxLength": 256},
                                "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
             "Discover saved source documents. Snippets are not factual evidence; read a result."),
        tool("read_source", {"document_id": {"type": "string"}, "selection": {"type": ["string", "null"]},
                             "start": {"type": "integer", "minimum": 0},
                             "max_chars": {"type": "integer", "minimum": 1, "maximum": read_cap}},
             "Read coherent original saved text. Resume with next_start when unread text remains."),
        tool("read_context", {"handle": {"type": "string"}, "start": {"type": "integer", "minimum": 0},
                              "max_chars": {"type": "integer", "minimum": 1, "maximum": read_cap}},
             "Read an offered original notice, source reference, infobox, tab or speaker context."),
    ]


class _Run:
    def __init__(self, directory: Path, client: ResearchTransport, ledger: ResearchLedger,
                 run_id: str, config: ResearchConfiguration, library: SourceLibrary,
                 catalog: PageCatalog, manifest: dict[str, Any], state: RunState,
                 sources: Any = None) -> None:
        self.directory, self.client, self.ledger, self.run_id = directory, client, ledger, run_id
        self.config, self._library, self.catalog, self.manifest, self.state = config, library, catalog, manifest, state
        self.sources = sources

    @property
    def library(self) -> SourceLibrary:
        return self.sources.library if self.sources is not None else self._library

    def integrity_current(self) -> bool:
        frozen = self.manifest["frozen"]
        try:
            return bool(
                frozen["code"] == _code_fingerprints(_code_profile(frozen))
                and ("aag_gazetteer_selection" not in frozen or frozen["aag_gazetteer_code"] == _gazetteer_code())
                and _hash_file(self.directory / "source_manifest.json") == frozen["source_manifest_sha256"]
                and _hash_file(self.directory / "inputs" / frozen["source_snapshots_name"]) == frozen["source_snapshots_sha256"]
            )
        except OSError:
            return False

    def save(self, relative: str, payload: Any) -> None:
        _Run.save_exact(self, relative, canonical_bytes(payload) + b"\n")

    def save_exact(self, relative: str, data: bytes) -> None:
        """Retain original artifact bytes without changing their hash domain."""
        path = self.directory / relative
        if path.exists() and path.read_bytes() != data:
            raise ResearchRuntimeError(f"Saved artifact changed: {relative}")
        atomic_bytes(path, data)
        self.manifest["artifacts"][relative] = _hash_file(path)
        atomic_json(self.directory / "run-manifest.json", self.manifest)

    def request_body(self, instruction: str, history: list[dict[str, Any]],
                     tools: list[dict[str, Any]], *, terminal: str | None = None,
                     image_attachments: Sequence[Mapping[str, Any]] = (),
                     policy_profile: Literal["standard", "caption", "aag_draft", "aag_review", "place_research"] = "standard") -> dict[str, Any]:
        """Use one complete request envelope for preflight and real decisions."""
        policy = prompts.POLICY
        if policy_profile not in {"standard", "caption", "aag_draft", "aag_review", "place_research"}:
            raise ValueError("Unknown research instruction profile")
        if self.config.publication_format == "guide-v2":
            from pipeline.research.guide_prompts import (
                AAG_DRAFT_BASE_POLICY,
                CAPTION_BASE_POLICY,
                POLICY,
            )

            policy = CAPTION_BASE_POLICY if policy_profile == "caption" else POLICY
            if policy_profile == "aag_draft":
                policy = AAG_DRAFT_BASE_POLICY
            elif policy_profile == "place_research":
                from pipeline.research.place_research import PLACE_RESEARCH_BASE_POLICY

                policy = PLACE_RESEARCH_BASE_POLICY
            elif policy_profile == "aag_review":
                from pipeline.evaluation.aag import AAG_REVIEW_BASE_POLICY

                policy = AAG_REVIEW_BASE_POLICY
        elif policy_profile != "standard":
            raise ValueError("Caption instructions belong to the guide-v2 route")
        body = build_response_body(
            instructions=policy + "\n\n" + instruction,
            input_items=history, response_schema=_EMPTY_SCHEMA, schema_name="function_only",
            tools=tools, max_output_tokens=min(self.config.max_output_tokens, self.client.max_output_tokens),
            model=self.client.model, reasoning_effort=self.client.reasoning_effort,
            service_tier=self.client.service_tier,
        )
        body["tool_choice"] = {"type": "function", "name": terminal} if terminal else "required"
        body["stream"] = False
        if image_attachments:
            from pipeline.research.visual_evidence import parse_image_attachments

            body["input_images"] = [item.model_dump(mode="json")
                for item in parse_image_attachments(image_attachments)]
        return body

    def required_metadata_gaps(self, packet: dict[str, Any]) -> list[dict[str, Any]]:
        """Reconcile fixed catalog fields with active proposals, without reads."""
        if self.sources is None or not isinstance(packet.get("subject"), dict):
            return []
        fixed = {key: strip_catalog_metadata_enrichment(value)
                 for key, value in packet.get("registry_targets", {}).items()
                 if not value.get("provisional") and value.get("kind") in {"zone", "instance"}}
        targets = self.sources.registry.apply_catalog_enrichments(packet["subject"]["id"], fixed)
        return _required_metadata_gaps(packet, targets)

    def research_closeout_tools(self, window: ReadWindow, selected: list[dict[str, Any]],
                               sources: list[dict[str, Any]], packet: dict[str, Any], *,
                               enabled: bool, turns_remaining: int) -> list[dict[str, Any]]:
        # This action only processes already offered proof; it neither reopens
        # original-source retrieval nor adds a decision to the phase allowance.
        if enabled and window.mode == "must_submit" and turns_remaining >= 2 and self.required_metadata_gaps(packet):
            register = next((tool for tool in sources if tool["name"] == "register_targets"), None)
            if register is not None:
                closing = {**register, "description": (
                    "Close only outstanding required fixed-catalog instance_type fields using already offered original identity "
                    "and explicit dungeon/raid proof. Do not add optional cards or fetch sources. Preserve catalog identity "
                    "and known fields; proposals remain provisional for independent review. If unresolved, submit a material "
                    "budget_limited/source_unavailable question affecting the exact required target."
                )}
                return [closing, *selected]
        return selected

    def validate_metadata_closeout(self, arguments: dict[str, Any], packet: dict[str, Any]) -> None:
        batch = RegistrationBatch.model_validate(arguments)
        if batch.subject_page_id != packet["subject"]["id"]:
            raise ValueError("Metadata closeout must belong to this research subject")
        pending = {gap["target_id"] for gap in self.required_metadata_gaps(packet)}
        targets = packet.get("registry_targets", {})
        seen = set()
        headers = self.library.documents
        for proposal in batch.proposals:
            header = headers.get(proposal.document_id)
            target = next((key for key in pending if header is not None
                           and _url_identity(header["url"]) == _url_identity(targets[key]["wiki_url"])), None)
            if (target is None or target in seen or proposal.kind != "instance"
                    or proposal.instance_type not in {"dungeon", "raid"}
                    or [proof.field for proof in proposal.metadata_fields] != ["instance_type"]
                    or proposal.location_type is not None or proposal.significance_tag is not None
                    or proposal.role is not None or proposal.faction is not None
                    or proposal.start_anchor is not None or proposal.chain_refs):
                raise ValueError("Metadata closeout permits only one instance_type proposal per outstanding required fixed catalog target")
            seen.add(target)
        # SourceSession still validates actual offered originals, source identity,
        # role/subject permissions and the unknown-only catalog precondition.

    def validate_metadata_pause(self, payload: BaseModel, packet: dict[str, Any]) -> None:
        pending = self.required_metadata_gaps(packet)
        if not pending:
            return
        brief = payload if isinstance(payload, PageBriefPayload) else getattr(payload, "brief", None)
        questions = getattr(brief, "open_questions", ())
        missing = [gap["target_id"] for gap in pending if not any(
            question.material and gap["target_id"] in question.affected_keys
            and question.status in {"budget_limited", "source_unavailable"} for question in questions)]
        if missing:
            raise ValueError("Required instance_type remains unresolved for " + ", ".join(missing)
                             + "; register its already-read proof or explicitly pause with a material budget_limited/source_unavailable question affecting that exact target")

    def source_delivery(self, operation_id: str, helper_result: dict[str, Any],
                        delivered_result: dict[str, Any], *, original_offered: bool) -> str:
        """Commit exactly what the role receives, including a bounded error.

        The source journal owns capture/read side effects. This separate receipt
        records model-facing packing/admission, so an oversized capture can grant
        a document lead without granting its undisplayed factual evidence.
        """
        relative = f"source-deliveries/{safe_id(operation_id)}.json"
        self.save(relative, {"schema_version": "source_delivery.v1",
                             "helper_result_digest": digest(helper_result),
                             "delivered_result": delivered_result,
                             "delivered_result_digest": digest(delivered_result),
                             "original_evidence_offered": original_offered})
        return relative

    def phase_attempts(self, role: str, name: str) -> int:
        prefix = name + "-"
        return sum(operation.startswith(prefix) and operation[len(prefix):].isdigit()
                   for operation in self.state.data.get("counted_operations", {}).get(role, []))

    def remaining_before_phase(self, role: str, name: str) -> int:
        """Recover the original allocation while replaying an unfinished phase."""
        used = self.state.data.get("counters", {}).get(role, 0)
        return int(self.state.data["limits"][role]) - int(used) + self.phase_attempts(role, name)

    def validate(self, model: type[_Model], value: dict[str, Any], offered: set[str], refs: set[str]) -> _Model:
        payload = model.model_validate_json(canonical_bytes(value))
        validate_evidence_references(payload, offered)
        validate_reference_keys(payload, refs)
        self.library.validate_evidence(sorted(offered), allowed_ids=offered)
        return payload

    def source_tool(self, name: str, args: dict[str, Any], docs: set[str], refs: set[str],
                    *, operation_id: str | None = None, role: str | None = None,
                    subject_id: str | None = None, offered_evidence_ids: set[str] | None = None,
                    authorized_registry_corrections: Mapping[str, list[str]] | None = None) -> Any:
        # JSON Schema validation precedes this dispatch, including every bound.
        if self.sources is not None:
            if operation_id is None or role is None:
                raise ResearchRuntimeError("Source tools need a stable operation and role")
            result = self.sources.execute(name, args, operation_id=operation_id, role=role,
                                          documents=docs, references=refs, subject_id=subject_id,
                                          allow_registry=(role.endswith("-research")
                                                          and self.config.publication_format == "legacy-v1"),
                                          offered_evidence_ids=offered_evidence_ids,
                                          authorized_registry_corrections=authorized_registry_corrections)
            return _source_result(result) if "units" in result else result
        if name == "search_sources":
            hits = self.library.search(args["query"], args["limit"])
            keys = ("document_id", "block_index", "name", "url", "source_role", "snippet", "score")
            return {"results": [{key: hit[key] for key in keys if key in hit} for hit in hits],
                    "snippets_are_evidence": False}
        if name == "read_source":
            if args["document_id"] not in docs:
                raise ValueError("Source document was not offered to this role")
            return _source_result(self.library.read(**args))
        if name == "read_context":
            if args["handle"] not in refs:
                raise ValueError("Source context was not offered to this role")
            return _source_result(self.library.read_context(**args))
        raise ValueError("Unknown local source tool")

    def phase(self, page_id: str, name: str, role: str, model: type[_Model], instruction: str,
              packet: dict[str, Any], *, terminal: str, max_turns: int,
              source_tools: bool = True, source_profile: Literal["standard", "place"] = "standard", prior_history: list[dict[str, Any]] | None = None,
              invalid_terminal_extra_turns: int = 0,
              terminal_invalid_limit: int | None = None,
              completed_artifact: str | None = None,
              frozen_packet: dict[str, Any] | None = None,
              completed_originals: Mapping[str, dict[str, Any]] | None = None,
              authorized_registry_corrections: Mapping[str, list[str]] | None = None,
              semantic_validator: Callable[[BaseModel, set[str]], None] | None = None,
              proposal_adapter: ProposalAdapter | None = None,
              image_attachments: Sequence[Mapping[str, Any]] = (),
              visual_evidence_ids: Collection[str] = (),
              policy_profile: Literal["standard", "caption", "aag_draft", "aag_review", "place_research"] = "standard") -> _Phase:
        if source_profile not in {"standard", "place"}:
            raise ResearchRuntimeError("Unknown phase source profile")
        if source_profile == "place" and (not source_tools or policy_profile != "place_research"
                or packet.get("source_profile") != "place"):
            raise ResearchRuntimeError("Place research needs its explicit frozen source profile")
        if policy_profile == "place_research":
            from pipeline.research.place_research import PLACE_RESEARCH_BASE_POLICY

            if source_tools and source_profile != "place":
                raise ResearchRuntimeError("Place research cannot inherit the general source profile")
            if (self.config.publication_format != "guide-v2" or packet.get("generation_policy") != {
                    "profile": "place_research", "sha256": digest(PLACE_RESEARCH_BASE_POLICY)}):
                raise ResearchRuntimeError("Place research requires its exact policy envelope")
        elif packet.get("generation_policy", {}).get("profile") == "place_research":
            raise ResearchRuntimeError("Place research packet requires its role policy")
        if image_attachments:
            from pipeline.research.visual_evidence import parse_image_attachments

            attached = parse_image_attachments(image_attachments)
            if packet.get("image_assets") != [item.asset.model_dump(mode="json") for item in attached]:
                raise ResearchRuntimeError("Phase image assets differ from its explicit attachment manifest")
        if policy_profile not in {"standard", "caption", "aag_draft", "aag_review", "place_research"}:
            raise ResearchRuntimeError("Unknown phase policy profile")
        visual_ids = set(visual_evidence_ids)
        if visual_ids:
            visible_visual_ids = {row["id"] for row in packet.get("visual_observations", [])}
            section_review = policy_profile in {"aag_draft", "aag_review"} and not source_tools
            whole_source_review = (policy_profile == "standard" and terminal == "submit_guide_source_review"
                and model.__name__ == "GuideSourceReview" and bool(image_attachments)
                and packet.get("aag_visual_review", {}).get("schema_version") == "aag_whole_source_review.v1")
            if (not (section_review or whole_source_review)
                    or semantic_validator is None or visual_ids != visible_visual_ids
                    or visual_ids & packet_original_records(packet).keys()):
                raise ResearchRuntimeError("Typed AAG references require their exact delivered visual set and validator")
        if packet.get("generation_policy", {}).get("profile") == "caption" and policy_profile != "caption":
            raise ResearchRuntimeError("Caption packet requires its actual caption policy envelope")
        if policy_profile == "caption":
            from pipeline.research.guide_prompts import CAPTION_BASE_POLICY

            if (self.config.publication_format != "guide-v2" or packet.get("generation_policy") != {
                    "profile": "caption", "sha256": digest(CAPTION_BASE_POLICY)}):
                raise ResearchRuntimeError("Caption phase requires its exact closed host policy profile")
        if policy_profile in {"aag_draft", "aag_review"}:
            from pipeline.research.guide_prompts import AAG_DRAFT_BASE_POLICY

            policy = AAG_DRAFT_BASE_POLICY
            if policy_profile == "aag_review":
                from pipeline.evaluation.aag import AAG_REVIEW_BASE_POLICY

                policy = AAG_REVIEW_BASE_POLICY
            if (self.config.publication_format != "guide-v2" or source_tools
                    or packet.get("generation_policy") != {"profile": policy_profile, "sha256": digest(policy)}):
                raise ResearchRuntimeError("AAG phase requires its exact tool-free role policy")
        elif packet.get("generation_policy", {}).get("profile") in {"aag_draft", "aag_review"}:
            raise ResearchRuntimeError("AAG packet requires its actual role policy envelope")
        from pipeline.research.guide_quality_policy import guide_quality_enabled

        owned_handoffs = guide_quality_enabled(self) and prior_history is None and authorized_registry_corrections is None
        if owned_handoffs and proposal_adapter is None and model.__name__ in {"StoryDecisionPayload", "CastResearchPayload"}:
            from pipeline.research.guide_owned_results import OwnedResultAdapter

            owner = "story" if model.__name__ == "StoryDecisionPayload" else "cast"
            packet = {**packet, "owned_result_domain": {"schema_version": "owned_result.v1", "owner": owner}}
            proposal_adapter = OwnedResultAdapter(owner=owner, context=packet)
            instruction += "\nUse the supplied owned proposal protocol: submit the complete initial result once, then small typed repairs. Stored decisions remain provisional until the host accepts the complete result."
        proposals = ProposalSession(proposal_adapter, model) if proposal_adapter is not None else None
        owned_handoffs = owned_handoffs and ("owned_result_domain" in packet or "roster_unit_evidence_ids" in packet)
        if proposals is not None:
            packet = {**packet, "proposal_protocol": proposals.feedback()}
        feedback_state = deepcopy(proposals.state) if proposals is not None else None
        relative = completed_artifact or f"editorial/{page_id}/{name}.json"
        path = self.directory / relative
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        guide_delivery = self.config.publication_format == "guide-v2"
        frozen_delivery = self.manifest["frozen"].get("guide_original_delivery_policy")
        if frozen_delivery not in {None, ORIGINAL_DELIVERY_POLICY}:
            raise ResearchRuntimeError("Unknown frozen actual-original delivery policy")
        if saved is not None and frozen_delivery is not None and "original_delivery" not in saved:
            raise ResearchRuntimeError("Saved guide phase omitted its actual-original delivery receipt")
        # Historical artifacts retain their original validation/replay rule.
        # Their separately reconstructed literals remain available to new owners.
        literal_policy = guide_delivery and (saved is None or "original_delivery" in saved)
        if completed_originals is not None and not (completed_artifact is not None and frozen_packet is not None
                and literal_policy and saved is not None and saved.get("schema_version") == "repaired_guide_research.v2"):
            raise ResearchRuntimeError("Verified completed originals require the known effective research derivation")
        if completed_artifact is not None:
            if not path.is_file() or frozen_packet is None:
                raise ResearchRuntimeError("An effective phase requires its existing artifact and exact original packet")
            before = {key: value for key, value in packet.items() if key != "source_discovery_leads"}
            retained = {key: value for key, value in frozen_packet.items() if key != "source_discovery_leads"}
            if before != retained:
                raise ResearchRuntimeError("Effective phase input changed; create a fresh attempt")
            packet = frozen_packet
        elif source_tools and self.sources is not None and source_profile != "place":
            # These durable helper-derived handles permit reading, never factual
            # approval. Free-text research notes cannot grant document access.
            packet = {**packet, "source_discovery_leads": self.sources.discovery_leads()}
        input_hash = digest({"packet": packet, "prior_history": prior_history,
                             "authorized_registry_corrections": authorized_registry_corrections})
        original_packet = deepcopy(packet)
        owned_checkpoints: list[dict[str, Any]] = []
        retained_originals: dict[str, dict[str, Any]] = {}
        raw_offered, docs, refs = _offered(packet)
        refs |= _host_question_target_keys(packet)
        if prior_history:
            previous_evidence, previous_docs, previous_refs = _offered(prior_history)
            raw_offered |= previous_evidence
            docs |= previous_docs
            refs |= previous_refs
        history = list(prior_history or []) + [{"role": "user", "content": canonical_bytes(packet).decode()}]
        actual_originals = history_original_records(history) if guide_delivery else None
        offered = set(actual_originals or {}) if literal_policy else set(raw_offered)
        if literal_policy:
            validate_original_records(self.library, actual_originals or {})

        retained_references = getattr(proposal_adapter, "validate_assembled_references", None)
        if callable(retained_references) and not literal_policy:
            raise ResearchRuntimeError("Retained proposal authority requires actual-original guide delivery")

        def validate_command(proposal: BaseModel, prefix: list[dict[str, Any]] | None = None) -> None:
            current_ids, current_refs = offered, refs
            if prefix is not None:
                originals = history_original_records(prefix)
                validate_original_records(self.library, originals)
                current_ids = set(originals)
                current_refs = _history_reference_keys(prefix) | _host_question_target_keys(packet)
            command_references = getattr(proposal_adapter, "command_reference_keys", None)
            if callable(command_references):
                current_refs = current_refs | command_references(proposals.state)
            validate_evidence_references(proposal, current_ids)
            validate_reference_keys(proposal, current_refs)

        def validate_payload(value: dict[str, Any]) -> _Model:
            assembly_ids = offered | retained_originals.keys()
            assembly_refs = refs | _host_question_target_keys(original_packet)
            if visual_ids:
                payload = model.model_validate_json(canonical_bytes(value))
                validate_evidence_references(payload, assembly_ids | visual_ids)
                validate_reference_keys(payload, assembly_refs)
                self.library.validate_evidence(sorted(assembly_ids), allowed_ids=assembly_ids)
                return payload
            if not callable(retained_references):
                return self.validate(model, value, assembly_ids, assembly_refs)
            payload = model.model_validate_json(canonical_bytes(value))
            # The adapter checks exact locked fields against sealed historical
            # owners. Their IDs never join the current native citation pool.
            retained_references(payload, assembly_ids, assembly_refs)
            self.library.validate_evidence(sorted(offered), allowed_ids=offered)
            return payload

        def receive_sources(result: dict[str, Any]) -> None:
            nonlocal actual_originals
            new_evidence, new_docs, new_refs = _offered(result)
            if guide_delivery:
                delivered = packet_original_records(result)
                if literal_policy:
                    validate_original_records(self.library, delivered)
                actual_originals = merge_original_records(actual_originals or {}, delivered)
            raw_offered.update(new_evidence)
            docs.update(new_docs)
            refs.update(new_refs)
            offered.update(packet_original_records(result) if literal_policy else new_evidence)

        source_reads: list[dict[str, Any]] = []
        metadata_closeout = (source_tools and role.endswith("-research") and self.sources is not None
                             and self.config.publication_format == "legacy-v1")
        if saved is not None:
            if saved["header"]["input_hashes"]["packet"] != input_hash:
                raise ResearchRuntimeError("Completed phase input changed; create a fresh attempt")
            for action in saved["source_reads"]:
                if source_profile == "place" and action["name"] not in _PLACE_SOURCE_TOOLS:
                    raise ResearchRuntimeError("Source action is outside the place-research profile")
                if action.get("metadata_closeout"):
                    self.validate_metadata_closeout(action["arguments"], packet)
                result = self.source_tool(action["name"], action["arguments"], docs, refs,
                                          operation_id=action.get("operation_id"), role=role, subject_id=page_id,
                                          offered_evidence_ids=offered,
                                          authorized_registry_corrections=authorized_registry_corrections)
                if action.get("delivery_path") is not None:
                    delivery = json.loads((self.directory / action["delivery_path"]).read_text(encoding="utf-8"))
                    if (delivery["helper_result_digest"] != digest(result)
                            or delivery["delivered_result_digest"] != digest(delivery["delivered_result"])):
                        raise ResearchRuntimeError("Saved source delivery differs from its exact helper result")
                    result = delivery["delivered_result"]
                    delivered_ids = (set(packet_original_records(result)) if literal_policy else _offered(result)[0])
                    if not delivery["original_evidence_offered"] and delivered_ids:
                        raise ResearchRuntimeError("A source error envelope cannot grant undisplayed evidence")
                    receive_sources(result)
                    continue
                if not action.get("offered", True):
                    continue
                receive_sources(result)
            if completed_originals is not None:
                # Journal replay restores captures/cache, including a prepared
                # failed-phase tail. Only the owner's verified terminal input
                # prefixes establish factual delivery of this host derivation.
                actual_originals = merge_original_records(completed_originals)
                validate_original_records(self.library, actual_originals)
                offered = set(actual_originals)
            if literal_policy and saved["original_delivery"] != original_delivery_receipt(actual_originals or {}):
                raise ResearchRuntimeError("Saved actual-original delivery changed")
            if proposals is not None:
                saved_history = saved["history"]
                if saved.get("schema_version") == "owned_phase_result.v1":
                    from pipeline.research.guide_correction_inputs import _Root
                    from pipeline.research.guide_owned_handoff import verify_owned_phase_result

                    replay_root = _Root("owned-phase", self.directory)
                    originals, saved_history = verify_owned_phase_result(replay_root, saved, library=self.library)
                    actual_originals = originals
                    offered = set(originals)
                proposals.verify_completed(saved["proposal_audit"], saved_history, terminal=terminal,
                    payload=saved["payload"],
                    reference_validator=validate_command if callable(retained_references) and saved.get("schema_version") != "owned_phase_result.v1" else None)
            payload = validate_payload(saved["payload"])
            if semantic_validator is not None:
                semantic_validator(payload, offered | visual_ids)
            if metadata_closeout:
                self.validate_metadata_pause(payload, packet)
            return _Phase(payload, saved["history"], offered, saved["header"]["model_operation_id"], relative,
                          actual_originals)
        tools = (self.sources.tool_schemas(allow_registry=(role.endswith("-research")
                                                         and self.config.publication_format == "legacy-v1"),
                                          authorized_registry_corrections=authorized_registry_corrections)
                 if self.sources is not None else _source_tools(self.config.read_chars)) if source_tools else []
        if source_profile == "place":
            tools = [tool for tool in tools if tool["name"] in _PLACE_SOURCE_TOOLS]
        terminal_tool = {"type": "function", "name": terminal, "strict": True,
                         "description": ("Propose owned records or a small correction. Python retains protected records and validates the complete result."
                                         if proposals is not None else "Submit the complete validated semantic artifact and end this phase."),
                         "parameters": schema_for_model(proposals.wire_model_for_current_state() if proposals is not None else model)}
        window = ReadWindow() if source_tools else ReadWindow().force_submit()
        terminal_invalid = False
        invalid_terminals = 0
        last_error = "No terminal submission was received"
        last_terminal: dict[str, Any] | None = None

        def owned_record_tools(selected: list[dict[str, Any]], remaining: int) -> list[dict[str, Any]]:
            read = getattr(proposal_adapter, "read_owned_record", None)
            if not (owned_handoffs and proposals is not None and proposals.state.get("initialized")
                    and callable(read) and remaining > 1):
                return selected
            return [*selected, {"type": "function", "name": "read_owned_record", "strict": True,
                "description": "Inspect one exact host-held provisional record. This is unapproved decision context; evidence handles are not delivered source passages.",
                "parameters": {"type": "object", "additionalProperties": False,
                    "properties": {"collection": {"type": "string", "enum": ["groups", "actors", "rows"]},
                        "index": {"type": "integer", "minimum": 0},
                        "expected_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"}},
                    "required": ["collection", "index", "expected_sha256"]}}]

        def save_failure(stop_kind: str) -> None:
            self.save(relative.removesuffix(".json") + "-failed.json", {
                "input_digest": input_hash, "history": history, "source_reads": source_reads,
                "offered_evidence_ids": sorted(raw_offered), "last_error": last_error,
                **({"original_delivery": original_delivery_receipt(actual_originals or {})} if literal_policy else {}),
                "offered_reference_keys": sorted(refs),
                "stop_kind": stop_kind,
                "frozen_digest": self.manifest["frozen_digest"],
                "source_view_digest": self.library.view_digest,
                "terminal": terminal, "last_terminal": last_terminal,
                "phase_packet": packet,
                **({"proposal_audit": proposals.audit()} if proposals is not None else {}),
                **({"schema_version": "owned_phase_failure.v1", "original_phase_packet": original_packet,
                    "owned_checkpoints": owned_checkpoints,
                    "logical_work_budget": {"max_turns": max_turns, "extra_turns": invalid_terminal_extra_turns}}
                    if owned_checkpoints else {}),
            })

        target = self.config.research_input_target if role.endswith("research") else self.config.editorial_input_target
        for index in range(max_turns + invalid_terminal_extra_turns):
            if index >= max_turns and not terminal_invalid and not window.retry_used:
                break
            if not self.integrity_current():
                raise ResearchRuntimeError("Frozen code/schema/renderer or retained input bytes changed; no further model dispatch is allowed")
            if proposals is not None:
                terminal_tool = {**terminal_tool, "parameters": schema_for_model(proposals.wire_model_for_current_state())}
            decisions_remaining = max(1, max_turns - index +
                                      (invalid_terminal_extra_turns if window.retry_used else 0))
            window, selected_tools = window.tools(tools, terminal_tool, above_soft=False,
                                                   turns_remaining=decisions_remaining)
            selected_tools = self.research_closeout_tools(window, selected_tools, tools, packet,
                                                         enabled=metadata_closeout, turns_remaining=decisions_remaining)
            selected_tools = owned_record_tools(selected_tools, decisions_remaining)
            final_turn = selected_tools == [terminal_tool]
            operation_id = safe_id(f"{page_id}-{name}-{index + 1}")
            body = self.request_body(instruction, history, selected_tools, terminal=terminal if final_turn else None,
                **({"image_attachments": image_attachments} if image_attachments else {}),
                **({"policy_profile": policy_profile} if policy_profile != "standard" else {}))
            estimate = self.client.input_counter(body) if self.client.input_counter else len(canonical_bytes(body)) + 4096
            if not final_turn and estimate >= target:
                window, body["tools"] = window.tools(tools, terminal_tool, above_soft=True,
                                                       turns_remaining=decisions_remaining)
                body["tools"] = self.research_closeout_tools(window, body["tools"], tools, packet,
                                                            enabled=metadata_closeout, turns_remaining=decisions_remaining)
                final_turn = body["tools"] == [terminal_tool]
                body["tool_choice"] = {"type": "function", "name": terminal} if final_turn else "required"
                estimate = self.client.input_counter(body) if self.client.input_counter else len(canonical_bytes(body)) + 4096
            if estimate > self.client.max_input_tokens and not final_turn:
                window = window.force_submit()
                body["tools"] = [terminal_tool]
                body["tool_choice"] = {"type": "function", "name": terminal}
                estimate = self.client.input_counter(body) if self.client.input_counter else len(canonical_bytes(body)) + 4096
            if estimate > self.client.max_input_tokens:
                if owned_handoffs and proposals is not None and proposals.commands and literal_policy:
                    from pipeline.research.guide_owned_handoff import owned_handoff_packet

                    checkpoint_path = relative.removesuffix(".json") + f"-owned-checkpoint-{len(owned_checkpoints)}.json"
                    checkpoint = {"schema_version": "owned_proposal_checkpoint.v1", "episode": len(owned_checkpoints),
                        "decision_status": "provisional", "frozen_digest": self.manifest["frozen_digest"],
                        "original_packet_sha256": digest(original_packet), "history": history,
                        "source_reads": deepcopy(source_reads), "last_error": last_error,
                        "proposal_audit": proposals.audit(), "original_delivery": original_delivery_receipt(actual_originals or {}),
                        "logical_work_budget": {"max_turns": max_turns, "extra_turns": invalid_terminal_extra_turns},
                        "predecessor_checkpoints": deepcopy(owned_checkpoints)}
                    self.save(checkpoint_path, checkpoint)
                    checkpoint_ref = {"path": checkpoint_path, "raw_sha256": _hash_file(self.directory / checkpoint_path),
                        "payload_sha256": digest(checkpoint)}
                    owned_checkpoints.append(checkpoint_ref)
                    retained_originals = merge_original_records(retained_originals, actual_originals or {})
                    packet = owned_handoff_packet(original_packet=original_packet, session=proposals,
                        error=last_error, originals=retained_originals, checkpoint=checkpoint_ref)
                    history = [{"role": "user", "content": canonical_bytes(packet).decode()}]
                    actual_originals = packet_original_records(packet)
                    offered = set(actual_originals)
                    _, new_docs, new_refs = _offered(packet)
                    docs.update(new_docs)
                    refs.update(new_refs)
                    operation_id = safe_id(f"{page_id}-{name}-owned-repair-{len(owned_checkpoints)}-{index + 1}")
                    window = ReadWindow() if source_tools else ReadWindow().force_submit()
                    window, selected_tools = window.tools(tools, terminal_tool, above_soft=False,
                        turns_remaining=max(1, max_turns - index))
                    selected_tools = owned_record_tools(selected_tools, max(1, max_turns - index))
                    final_turn = selected_tools == [terminal_tool]
                    body = self.request_body(instruction, history, selected_tools, terminal=terminal if final_turn else None,
                        **({"image_attachments": image_attachments} if image_attachments else {}),
                        **({"policy_profile": policy_profile} if policy_profile != "standard" else {}))
                    estimate = self.client.input_counter(body) if self.client.input_counter else len(canonical_bytes(body)) + 4096
                if estimate <= self.client.max_input_tokens:
                    pass
                else:
                    save_failure("context")
                    raise ResearchRuntimeError("paused_context: frozen full request exceeds input ceiling")
            turn = self.client.perform_model_turn(body, operation_id=operation_id, run_id=self.run_id,
                                                   run_dir=self.directory, role=role, state=self.state)
            history.extend(turn.output)  # Keep every opaque provider item, unchanged.
            if not turn.function_calls:
                raise ResearchRuntimeError("failed_output: required terminal/source function was not called")
            terminal_invalid = False
            for call_index, call in enumerate(turn.function_calls):
                proposal_count = len(proposals.commands) if proposals is not None else 0
                try:
                    if len(turn.function_calls) != 1:
                        raise ValueError("Only one function call is permitted per turn")
                    args = json.loads(call["arguments"])
                    if not isinstance(args, dict):
                        raise ValueError("Function arguments must be an object")
                    selected = next((tool for tool in body["tools"] if tool["name"] == call["name"]), None)
                    if selected is None:
                        raise ValueError("Function is not enabled for this turn")
                    Draft202012Validator(selected["parameters"]).validate(args)
                    if call["name"] == terminal:
                        last_terminal = {"operation_id": operation_id, "call_id": call["call_id"],
                                         "arguments": args}
                        assembled = (proposals.apply(args, operation_id=operation_id, call_id=call["call_id"],
                            reference_validator=validate_command if callable(retained_references) else None).model_dump(mode="json")
                                     if proposals is not None else args)
                        payload = validate_payload(assembled)
                        if semantic_validator is not None:
                            semantic_validator(payload, offered | retained_originals.keys() | visual_ids)
                        if metadata_closeout:
                            self.validate_metadata_pause(payload, packet)
                        result = {"status": "accepted"}
                        history.append({"type": "function_call_output", "call_id": call["call_id"], "output": json.dumps(result)})
                        saved = {"header": {
                            "schema_version": f"{model.__name__.removesuffix('Payload')}.v1",
                            "artifact_id": f"{page_id}:{name}", "subject_id": page_id, "revision": 1,
                            "input_hashes": {"packet": input_hash, "source_view": self.library.view_digest,
                                             "configuration": self.manifest["frozen_digest"],
                                             "boundary_check": digest(packet.get("boundary") or packet.get("independent_boundary"))},
                            "created_at": datetime.now(UTC).isoformat(), "model_operation_id": operation_id,
                        }, "payload": payload.model_dump(mode="json"), "history": history,
                            "source_reads": source_reads, "offered_evidence_ids": sorted(raw_offered),
                            **({"original_delivery": original_delivery_receipt(merge_original_records(retained_originals, actual_originals or {}))} if literal_policy else {}),
                            **({"proposal_audit": proposals.audit()} if proposals is not None else {})}
                        if owned_checkpoints:
                            saved.update(schema_version="owned_phase_result.v1", phase_packet=original_packet,
                                owned_checkpoints=owned_checkpoints, owned_terminal=terminal,
                                logical_work_budget={"max_turns": max_turns, "extra_turns": invalid_terminal_extra_turns})
                        self.save(relative, saved)
                        return _Phase(payload, history, offered | retained_originals.keys(), operation_id, relative,
                            merge_original_records(retained_originals, actual_originals or {}))
                    if call["name"] == "read_owned_record" and proposals is not None:
                        result = proposal_adapter.read_owned_record(deepcopy(proposals.state), **args)
                        history.append({"type": "function_call_output", "call_id": call["call_id"],
                            "output": canonical_bytes(result).decode()})
                        continue
                    source_operation_id = f"{operation_id}-source-{call_index + 1}"
                    closing = metadata_closeout and window.mode == "must_submit" and call["name"] == "register_targets"
                    if closing:
                        self.validate_metadata_closeout(args, packet)
                    else:
                        window.validate_call(call["name"], args)
                    if source_profile == "place" and call["name"] not in _PLACE_SOURCE_TOOLS:
                        raise ResearchRuntimeError("Source action is outside the place-research profile")
                    result = self.source_tool(call["name"], args, docs, refs,
                                              operation_id=source_operation_id, role=role, subject_id=page_id,
                                              offered_evidence_ids=offered,
                                              authorized_registry_corrections=authorized_registry_corrections)
                    source_action = {"name": call["name"], "arguments": args,
                                     "operation_id": source_operation_id, "offered": False}
                    if closing:
                        source_action["metadata_closeout"] = True
                    source_reads.append(source_action)
                    helper_result = result
                    # Count the complete prospective request, including returned
                    # passages, call output and opaque continuation. Characters
                    # are not tokens; source length alone cannot decide admission.
                    candidate = {**body, "input": [*history, {
                        "type": "function_call_output", "call_id": call["call_id"],
                        "output": canonical_bytes(result).decode(),
                    }]}
                    next_estimate = (self.client.input_counter(candidate) if self.client.input_counter
                                     else len(canonical_bytes(candidate)) + 4096)
                    above_soft = estimate >= target or next_estimate >= target
                    # Original text is admissible only if a complete following
                    # submission fits. This does not remove a pending read from
                    # the next request merely because discovery crossed a soft
                    # preference; ReadWindow controls that bounded opportunity.
                    candidate["tools"] = [terminal_tool]
                    candidate["tool_choice"] = {"type": "function", "name": terminal}
                    terminal_estimate = (self.client.input_counter(candidate) if self.client.input_counter
                                         else len(canonical_bytes(candidate)) + 4096)
                    oversized = terminal_estimate > self.client.max_input_tokens
                    restriction = _smaller_read(call["name"], args, helper_result, self.library,
                                                 self.config.read_chars) if oversized else None
                    if oversized:
                        result = {"status": "invalid_request", "error": "Read result exceeds input ceiling; request the smaller original passage or submit explicit gaps",
                                  "original_text_offered": False}
                        if restriction is not None:
                            key = "document_id" if restriction.tool_name == "read_source" else "handle"
                            retry: dict[str, Any] = {key: restriction.target, "start": restriction.start,
                                     "max_chars": restriction.max_chars}
                            if restriction.tool_name == "read_source":
                                retry["selection"] = restriction.selection
                            else:
                                result["context_handle"] = restriction.target
                            result["smaller_read"] = {"tool": restriction.tool_name, "arguments": retry}
                        candidate["input"][-1]["output"] = canonical_bytes(result).decode()
                        error_estimate = (self.client.input_counter(candidate) if self.client.input_counter
                                          else len(canonical_bytes(candidate)) + 4096)
                        if error_estimate > self.client.max_input_tokens:
                            raise ResearchRuntimeError("paused_context: even the bounded source error cannot fit a submission")
                    receive_sources(result)
                    source_action["offered"] = not oversized
                    source_action["delivery_path"] = self.source_delivery(
                        source_operation_id, helper_result, result, original_offered=original_result_present(result))
                    window = window.observe(call["name"], args, result, offered=not oversized,
                                             oversized=oversized, above_soft=above_soft,
                                             turns_remaining=max(0, max_turns + invalid_terminal_extra_turns - index - 1),
                                             smaller_retry=restriction)
                except ProposalReconsiderationRequired as exc:
                    # This is a valid scoped finding, not a malformed answer
                    # the model may erase on another repair turn. The command
                    # and monotonic adapter state have already been retained.
                    last_error = _error(exc)
                    history.append({"type": "function_call_output", "call_id": call["call_id"],
                        "output": canonical_bytes({"status": "reconsideration_required", "error": last_error}).decode()})
                    save_failure("reconsideration_required")
                    raise ResearchRuntimeError(f"paused_reconsideration: {last_error}") from exc
                except (ValueError, ValidationError, SchemaValidationError) as exc:
                    last_error = _error(exc)
                    result = {"status": "invalid_request", "error": last_error}
                    if proposals is not None and call.get("name") == terminal:
                        feedback_error = exc
                        # An invalid command does not erase the stored draft's
                        # failures. Recheck it rather than caching row indices
                        # that could become stale after other edits/source reads.
                        if (proposals.commands and len(proposals.commands) == proposal_count
                                and callable(getattr(proposal_adapter, "error_feedback", None))):
                            try:
                                current = validate_payload(proposals.adapter.assemble(deepcopy(proposals.state)))
                                if semantic_validator is not None:
                                    semantic_validator(current, offered | retained_originals.keys() | visual_ids)
                            except (ValueError, ValidationError, SchemaValidationError) as draft_error:
                                feedback_error = draft_error
                        protocol = proposals.feedback(previous_state=feedback_state, error=feedback_error)
                        if feedback_error is not exc:
                            protocol["active_validation_error"] = _error(feedback_error)
                        result["proposal_protocol"] = protocol
                        result["draft_status"] = protocol.get("draft_status", "provisional")
                        feedback_state = deepcopy(proposals.state)
                    terminal_invalid |= call.get("name") == terminal
                    if call.get("name") == terminal:
                        invalid_terminals += 1
                history.append({"type": "function_call_output", "call_id": call["call_id"],
                                "output": canonical_bytes(result).decode()})
            if terminal_invalid_limit is not None and invalid_terminals >= terminal_invalid_limit:
                save_failure("invalid_terminals")
                raise ResearchRuntimeError(f"failed_output: bounded terminal correction exhausted; {last_error}")
        save_failure("phase_allowance")
        raise ResearchRuntimeError(f"failed_output: no valid {terminal} within phase allowance; {last_error}")

    def project(self, metadata: PageMetadata, draft: EditorialDraftPayload, offered: set[str],
                targets: dict[str, dict[str, Any]], reviewed: Mapping[str, list[str]] | None = None) -> Projection:
        if not self.integrity_current():
            raise ResearchRuntimeError("Frozen code or retained input bytes changed; public projection is not current")
        pointers: dict[str, SourcePointer | None] = {}
        urls: dict[str, str] = {}
        for eid in offered:
            record = self.library.record(eid)
            pointer = self.library.pointer_for(eid)
            if pointer is not None:
                self.library.resolve(pointer, document_id=record["document_id"])
            pointers[eid], urls[eid] = pointer, record["url"]
        instances = {page.entity_id for page in self.catalog.pages if page.entity_type == "instance"}
        own_target = targets.get(metadata.id)
        if metadata.kind == "instance" and metadata.instance_type is None and own_target is not None:
            audit = catalog_metadata_audit_unit(metadata, own_target, owner_path="catalog_metadata",
                                                evidence_pointers=pointers)
            if audit is not None:
                metadata = replace(metadata, instance_type=cast(Literal["dungeon", "raid"], own_target["instance_type"]))
        initial = project_draft(metadata, draft, pointers, targets, instances, source_urls=urls)
        base_ids = {text.id for text in initial.text_units}
        projection = (project_draft(metadata, draft, pointers, targets, instances, source_urls=urls,
                                    reviewed_evidence_by_text_unit={key: ids for key, ids in reviewed.items() if key in base_ids})
                      if reviewed is not None else initial)
        page = projection.page
        texts = list(projection.text_units)
        for link in self.catalog.required_internal_links:
            if link.zone_id != metadata.id or any(row["id"] == link.instance_id for row in page.get("instance_links", [])):
                continue
            target = targets.get(link.instance_id)
            if target is None or target.get("instance_type") not in {"dungeon", "raid"}:
                raise ValueError("Requested navigation target lacks supported typed metadata")
            rows = page.setdefault("instance_links", [])
            field = f"instance_links.{len(rows)}.name"
            text_id = f"{metadata.id}:{field}"
            evidence = reviewed.get(text_id, []) if reviewed is not None else target["metadata_evidence_ids"]
            refs = [pointer.model_dump() for eid in evidence if (pointer := pointers.get(eid)) is not None]
            if not refs:
                raise ValueError("Required navigation name has no citeable metadata evidence")
            rows.append({"id": link.instance_id, "name": target["name"], "wiki_url": target["wiki_url"]})
            page["provenance"].setdefault("instances", {})[link.instance_id] = refs
            texts.append(ProjectedTextUnit(text_id, field, target["name"], None, link.instance_id, True))
            audit = catalog_metadata_audit_unit(metadata, target, owner_path=field.rsplit(".", 1)[0],
                                                evidence_pointers=pointers)
            if audit is not None:
                audit_unit, proof_ids = audit
                texts.append(audit_unit)
                audit_evidence = reviewed.get(audit_unit.id, []) if reviewed is not None else proof_ids
                audit_refs = [pointer.model_dump() for eid in audit_evidence if (pointer := pointers.get(eid)) is not None]
                if not audit_refs:
                    raise ValueError("Required navigation type has no citeable reviewed metadata evidence")
                refs.extend(ref for ref in audit_refs if ref not in refs)
                evidence = list(dict.fromkeys(list(evidence) + list(audit_evidence)))
            for eid in evidence:
                pointer = pointers.get(eid)
                if pointer is not None:
                    source = {"source_id": pointer.source_id, "revision_id": pointer.revision_id, "url": urls[eid]}
                    if source not in page["sources"]:
                        page["sources"].append(source)
        if reviewed is not None and set(reviewed) != {text.id for text in texts}:
            raise ValueError("Reviewed text inventory differs from final displayed inventory")
        page["sources"] = sorted(page["sources"], key=lambda row: (row["source_id"], row["revision_id"]))
        (ZonePage if metadata.kind == "zone" else InstancePage).model_validate(page)
        schema_path = Path(__file__).resolve().parents[2] / "schemas" / "v1" / f"{metadata.kind}_page.schema.json"
        Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8"))).validate(page)
        return Projection(page, project_page(page, metadata.id, instance_targets=instances), tuple(texts), projection.unit_to_projection)


def _format_projection(display: dict[str, Any]) -> str:
    lines = [f"# {display['name']}", ""]
    for field, title in (("at_a_glance", "At a glance"), ("currently", "Currently"), ("overview", "Overview")):
        if display.get(field):
            lines.extend([f"## {title}", "", display[field], ""])
    for text in display.get("story_activities", []):
        lines.extend([text, ""])
    for chapter in display.get("history_sections", []):
        lines.extend([f"## {chapter.get('heading', 'History')}", "", chapter.get("body", ""), ""])
    for array in ("major_questlines", "major_factions", "location_cards", "key_characters", "instance_links"):
        for card in display.get(array, []):
            lines.extend([f"## {card.get('name') or card.get('title')}", "", card.get("summary") or card.get("cta_hook") or "", ""])
    return "\n".join(lines)


def _run_limits(catalog: PageCatalog, config: ResearchConfiguration,
                page_ids: Collection[str] | None = None) -> dict[str, int]:
    selected = set(page_ids) if page_ids is not None else {page.entity_id for page in catalog.pages}
    if (page_ids is not None and not selected) or selected - {page.entity_id for page in catalog.pages}:
        raise ValueError("Run scope must select existing catalog pages")
    return {f"{page.entity_id}-{role}": limit for page in catalog.pages if page.entity_id in selected
            for role, limit in (("research", config.research_turns), ("boundary", config.boundary_turns),
                                ("writer", config.writer_turns), ("review", config.review_turns),
                                ("revisits", config.max_revisits), ("direct-writer", 2), ("direct-review", config.review_turns))}


@dataclass(frozen=True)
class _PreparationInputs:
    source_run: Path
    directory: Path
    typed: LoadedCaptureInput | None
    snapshots: Path
    manifest_bytes: bytes
    frozen: dict[str, Any]


def _preparation_inputs(source_run: Path, directory: Path, client: ResearchTransport, ledger: ResearchLedger,
                        run_id: str, config: ResearchConfiguration,
                        correction: GuideCorrectionBootstrap | None = None, *,
                        code_profile_record: Mapping[str, Any] | None = None,
                        entry_prefix: Any = None, selection_resume: Any = None,
                        quality_contract: str | None = None, section_scope: str | None = None,
                        section_page_id: str | None = None) -> _PreparationInputs:
    """Derive the identical normal bootstrap bytes without creating run state."""
    if sum(value is not None for value in (correction, entry_prefix, selection_resume)) > 1:
        raise ValueError("Saved-owner, prefix and correction bootstraps are distinct")
    if section_scope is not None or section_page_id is not None:
        if (section_scope not in {"at-a-glance", "aag-basis"} or not section_page_id
                or config.publication_format != "guide-v2"
                or any(value is not None for value in (correction, entry_prefix, selection_resume))):
            raise ValueError("Isolated AAG preparation requires its own page and ordinary guide-v2 bootstrap")
    source_run, directory = source_run.resolve(), directory.resolve()
    if source_run == directory:
        raise ValueError("A research preview needs a fresh directory separate from its source run")
    from pipeline.research.inputs import load_capture_input

    capture_input = source_run / "capture-input.json"
    typed = load_capture_input(capture_input) if capture_input.is_file() else None
    source_manifest = source_run / "source_manifest.json"
    snapshots = capture_input if typed is not None else _snapshot_path(source_run)
    manifest_bytes = (canonical_bytes(typed.source_manifest()) + b"\n"
                      if typed is not None else source_manifest.read_bytes())
    configuration = asdict(config)
    profile = _code_profile(code_profile_record)
    frozen = {"run_id": run_id, "source_run": str(source_run), "source_manifest_sha256": sha256(manifest_bytes).hexdigest(),
              "source_snapshots_sha256": _hash_file(snapshots), "source_snapshots_name": snapshots.name,
              "configuration": configuration, "client": _settings(client), "code": _code_fingerprints(profile),
              "prompts": prompts.prompt_fingerprints(), "campaign_id": ledger.campaign_id}
    if section_scope is not None:
        frozen.update(section_scope=section_scope, section_page_id=section_page_id)
    if code_profile_record is None or "code_profile" in code_profile_record:
        frozen["code_profile"] = profile
    if config.publication_format == "guide-v2":
        frozen["guide_original_delivery_policy"] = ORIGINAL_DELIVERY_POLICY
        from pipeline.research.guide_prompts import POLICY

        frozen["guide_policy_sha256"] = digest(POLICY)
        from pipeline.research.guide_quality_policy import GUIDE_QUALITY_POLICY

        recorded_quality = code_profile_record.get("guide_quality_policy") if code_profile_record else None
        quality = quality_contract if quality_contract is not None else recorded_quality
        if quality not in {None, GUIDE_QUALITY_POLICY}:
            raise ValueError("Unknown guide-quality execution contract")
        if recorded_quality is not None and quality != recorded_quality:
            raise ValueError("A continuation cannot silently change its guide-quality contract")
        if quality is not None:
            frozen["guide_quality_policy"] = quality
        # Fresh AAG owns every new guide's card description, including runs
        # without optional whole-guide prose-quality work. Recorded archives
        # keep their own profiles; they are never silently upgraded.
        aag_pipeline = (code_profile_record.get("aag_pipeline")
            if code_profile_record is not None else "aag_web.v1")
        if aag_pipeline is not None:
            if aag_pipeline != "aag_web.v1" or (code_profile_record or {}).get("aag_stage_profile"):
                raise ValueError("Unknown or mixed fresh At-a-Glance pipeline")
            frozen["aag_pipeline"] = aag_pipeline
        trial = getattr(config, "aag_trial_selection", None)
        recorded_trial = code_profile_record.get("aag_trial_selection") if code_profile_record is not None else None
        if code_profile_record is not None and trial != recorded_trial:
            raise ValueError("A continuation cannot change its frozen AAG trial selection")
        if trial is not None:
            from pipeline.aag.contracts import AagTrialSelection

            if aag_pipeline != "aag_web.v1" or correction is not None:
                raise ValueError("A cross-policy AAG trial requires new named work")
            frozen["aag_trial_selection"] = AagTrialSelection.model_validate(trial).model_dump(mode="json")
        image_selection = getattr(config, "aag_image_selection", None)
        recorded_image = code_profile_record.get("aag_image_selection") if code_profile_record is not None else None
        if code_profile_record is not None and image_selection != recorded_image:
            raise ValueError("A continuation cannot change its frozen image AAG selection")
        if image_selection is not None:
            from pipeline.aag.contracts import AagImageSelection

            if aag_pipeline != "aag_web.v1" or trial is not None or correction is not None:
                raise ValueError("Image AAG requires new named guide work without another trial")
            frozen["aag_image_selection"] = AagImageSelection.model_validate(image_selection).model_dump(mode="json")
        gazetteer = getattr(config, "aag_gazetteer_selection", None)
        if code_profile_record is not None and gazetteer != code_profile_record.get("aag_gazetteer_selection"):
            raise ValueError("A continuation cannot change its frozen Gazetteer selection")
        if gazetteer is not None:
            from pipeline.aag.gazetteer_guide import validate_selection

            if (aag_pipeline != "aag_web.v1" or trial is not None or image_selection is not None
                    or correction is not None):
                raise ValueError("Gazetteer AAG requires a separate guide run")
            frozen["aag_gazetteer_selection"] = validate_selection(gazetteer)
            frozen["aag_gazetteer_ledger"] = str(ledger.path.resolve(strict=True))
            frozen["aag_gazetteer_code"] = _gazetteer_code()
            section = getattr(config, "aag_gazetteer_section", None)
            if section is not None:
                frozen["aag_gazetteer_section"] = section
                if entry_prefix is None and selection_resume is None:
                    from pipeline.aag.gazetteer_guide import section_results

                    section_results(section, gazetteer, ledger, run_id)
        aag_profile = (code_profile_record.get("aag_stage_profile")
            if code_profile_record is not None else None)
        if aag_profile is not None:
            if aag_profile not in {"descriptive_aag_stage.v1", "descriptive_aag_stage.v2", "descriptive_aag_stage.v3"}:
                raise ValueError("Unknown frozen At-a-Glance stage profile")
            frozen["aag_stage_profile"] = aag_profile
            place_profile = (code_profile_record.get("place_research_profile")
                if code_profile_record is not None else
                "place_character_research.v2" if aag_profile == "descriptive_aag_stage.v3" else None)
            if place_profile is not None:
                if (aag_profile != "descriptive_aag_stage.v3"
                        or place_profile not in {"place_character_research.v1", "place_character_research.v2"}):
                    raise ValueError("Unknown frozen place-research profile")
                frozen["place_research_profile"] = place_profile
            writer_profile = (code_profile_record.get("aag_writer_profile")
                if code_profile_record is not None else
                "aag_place_writer.v2" if aag_profile == "descriptive_aag_stage.v3" else None)
            if writer_profile is not None:
                if (aag_profile != "descriptive_aag_stage.v3"
                        or writer_profile not in {"aag_place_writer.v1", "aag_place_writer.v2"}):
                    raise ValueError("Unknown frozen AAG writer profile")
                frozen["aag_writer_profile"] = writer_profile
    elif quality_contract is not None:
        raise ValueError("The new quality contract belongs to the guide-v2 route")
    if correction is not None:
        correction.verify(directory, run_id, configuration)
        frozen["guide_correction_lineage"] = dict(correction.lineage)
        if getattr(correction, "component_work", None) is not None:
            frozen["guide_component_work"] = dict(correction.component_work)
        frozen["guide_authoring_approval_archive_policy"] = "scoped_exact_authoring_approval_archive.v1"
        if correction.shared_original_allocation is not None:
            frozen["guide_shared_original_allocation"] = dict(correction.shared_original_allocation)
        if correction.implementation_retest is not None:
            frozen["guide_implementation_retest"] = dict(correction.implementation_retest)
        if correction.development_cycle is not None:
            frozen["guide_development_cycle"] = dict(correction.development_cycle)
        if correction.authorized_continuation is not None:
            frozen["guide_authorized_continuation"] = dict(correction.authorized_continuation)
    if entry_prefix is not None:
        entry_prefix.verify(directory, run_id, configuration)
        frozen["guide_entry_prefix_lineage"] = dict(entry_prefix.lineage)
    if selection_resume is not None:
        selection_resume.verify(directory, run_id, configuration)
        frozen["guide_selection_resume_lineage"] = dict(selection_resume.lineage)
    return _PreparationInputs(source_run, directory, typed, snapshots, manifest_bytes, frozen)


def _prepare(source_run: Path, directory: Path, client: ResearchTransport, ledger: ResearchLedger,
             run_id: str, config: ResearchConfiguration, resume: bool, *,
             correction: GuideCorrectionBootstrap | None = None, entry_prefix: Any = None,
             selection_resume: Any = None, quality_contract: str | None = None,
             section_scope: str | None = None, section_page_id: str | None = None) -> _Run:
    manifest_path = directory / "run-manifest.json"
    existing = json.loads(manifest_path.read_text(encoding="utf-8")) if resume and manifest_path.exists() else None
    prepared = _preparation_inputs(source_run, directory, client, ledger, run_id, config, correction,
                                   code_profile_record=existing["frozen"] if existing is not None else None,
                                   entry_prefix=entry_prefix, selection_resume=selection_resume,
                                   quality_contract=quality_contract, section_scope=section_scope,
                                   section_page_id=section_page_id)
    source_run, directory, typed = prepared.source_run, prepared.directory, prepared.typed
    snapshots, manifest_bytes, frozen = prepared.snapshots, prepared.manifest_bytes, prepared.frozen
    from pipeline.research.inputs import load_capture_input

    if manifest_path.exists():
        if not resume:
            raise FileExistsError("Research run already exists; explicitly resume it or choose a new directory")
        manifest = existing
        assert manifest is not None
        if manifest["frozen"] != frozen:
            raise ResearchRuntimeError("Source/code/prompt/settings changed; create a fresh attempt")
        for relative, expected in manifest["artifacts"].items():
            if _hash_file(directory / relative) != expected:
                raise ResearchRuntimeError(f"Saved artifact changed: {relative}")
    else:
        if resume:
            raise FileNotFoundError("No saved research run to resume")
        if directory.exists() and any(path.name != "stage-ownership" for path in directory.iterdir()):
            raise FileExistsError("Choose an empty fresh research run directory")
        directory.mkdir(parents=True, exist_ok=True)
        atomic_bytes(directory / "source_manifest.json", manifest_bytes)
        snapshot_copy = directory / "inputs" / snapshots.name
        atomic_bytes(snapshot_copy, snapshots.read_bytes())
        manifest = {"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen),
                    "artifacts": {"source_manifest.json": _hash_file(directory / "source_manifest.json"),
                                  f"inputs/{snapshots.name}": _hash_file(snapshot_copy)}}
        atomic_json(manifest_path, manifest)
    catalog = load_page_catalog(directory / "source_manifest.json")
    bootstrap = correction if correction is not None else entry_prefix if entry_prefix is not None else selection_resume
    if section_scope is not None and section_page_id not in {page.entity_id for page in catalog.pages}:
        raise ValueError("Isolated AAG page is absent from the actual catalog")
    selected_pages = ((section_page_id,) if section_scope is not None else
        (bootstrap.page_id,) if bootstrap is not None else None)
    limits = _run_limits(catalog, config, selected_pages)
    if bootstrap is not None and bootstrap.remaining_role_limits is not None:
        remaining = bootstrap.remaining_role_limits
        if (set(remaining) != set(limits) or any(type(value) is not int or value < 0 or value > limits[key]
                for key, value in remaining.items())):
            raise ResearchRuntimeError("Implementation retest cannot expand the original remaining role allowances")
        limits = dict(remaining)
    state = RunState(directory, frozen, limits, deadline_seconds=config.deadline_seconds,
                     absolute_deadline_unix=bootstrap.absolute_deadline_unix if bootstrap is not None else None)
    from pipeline.research.tools import SourceSession

    if typed is not None:
        typed = load_capture_input(snapshots, destination_store=directory / "sources" / "objects")
    sources = SourceSession(
        directory / "sources", directory / "inputs" / snapshots.name if typed is None else None,
        base_view=typed.view if typed is not None else None,
        bindings=typed.request.bindings if typed is not None else None,
        live=config.live_sources, acquisition_mode=config.acquisition_mode,
        read_cap=config.read_chars, max_actions=config.source_max_actions,
        max_source_attempts=config.source_max_attempts, deadline=state.data["deadline"],
        guide_v2=config.publication_format == "guide-v2",
        coordinate_provider=config.coordinate_provider == "live-wowhead",
    )
    library = sources.library
    if not isinstance(client, CodexResearchClient) or not isinstance(ledger, CodexCampaignLedger):
        raise ValueError("Research requires the Codex subscription transport and accounting")
    ledger.attach_run(run_id, max_calls=config.codex_run_max_calls, max_tokens=config.codex_run_max_tokens)
    per_call_tokens = client.max_input_tokens + client.max_output_tokens
    for page in catalog.pages:
        if section_scope is not None:
            if section_scope == "aag-basis" and page.entity_id == section_page_id:
                ledger.protect(run_id, f"{page.entity_id}-boundary", 1, tokens_per_call=per_call_tokens)
            continue
        if bootstrap is not None and page.entity_id != bootstrap.page_id:
            continue
        if entry_prefix is None and selection_resume is None:
            ledger.protect(run_id, f"{page.entity_id}-boundary", 1, tokens_per_call=per_call_tokens)
        review_reserve = {"descriptive_aag_stage.v1": 9, "descriptive_aag_stage.v2": 11, "descriptive_aag_stage.v3": 15}.get(
            frozen.get("aag_stage_profile"), 7)
        ledger.protect(run_id, f"{page.entity_id}-review", review_reserve if config.publication_format == "guide-v2" else 2,
                       tokens_per_call=per_call_tokens)
    if config.compare_direct and section_scope is None:
        ledger.protect(run_id, f"{catalog.pages[0].entity_id}-direct-review", 2, tokens_per_call=per_call_tokens)
    run = _Run(directory, client, ledger, run_id, config, library, catalog, manifest, state, sources=sources)
    if "source-view.json" not in manifest["artifacts"]:
        run.save("source-view.json", library.manifest())
    return run


def _brief_basis_blockers(brief: PageBriefPayload) -> list[str]:
    blockers = (["Reconciled depiction remains unsupported"] if brief.depiction.status != "supported" else [])
    blockers.extend(f"Unresolved material constraint: {item.key}" for item in brief.constraints
                    if item.material and item.disposition == "unresolved")
    blockers.extend(f"Unresolved material question: {item.key}" for item in brief.open_questions
                    if item.material and item.status != "resolved")
    blockers.extend(f"Essential omission in brief: {item.subject}" for item in brief.omissions if item.essential)
    return blockers


def _refresh_targets(run: _Run, page_id: str, packet: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    raw = run.library.registry_targets(page_id)
    targets = {key: {**value, **value.get("metadata", {})} for key, value in raw.items()}
    if run.sources is not None:
        targets = run.sources.registry.apply_catalog_enrichments(page_id, targets)
        for key, value in run.sources.registry.targets_for(page_id).items():
            if key in targets:
                raise ResearchRuntimeError("Provisional metadata cannot replace a catalog target")
            targets[key] = value
    ids = {eid for target in targets.values() for eid in target.get("metadata_evidence_ids", [])}
    packet["registry_targets"] = targets
    packet["registry_evidence"] = _records(run.library, ids)
    packet["required_metadata_gaps"] = _required_metadata_gaps(packet, targets)
    return targets, ids


def _required_metadata_gaps(packet: dict[str, Any], targets: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]]:
    required = {packet["subject"]["id"]} | {link["instance_id"] for link in packet.get("required_internal_links", [])}
    return [{"target_id": key, "field": "instance_type", "allowed_values": ["dungeon", "raid"],
             "resolution": "Read an explicit original classification and use register_targets with its field proof. An unresolved required type remains incomplete."}
            for key, target in targets.items() if key in required and target.get("kind") == "instance"
            and target.get("instance_type") not in {"dungeon", "raid"}]


def _neutral_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Keep the independent boundary free of the researcher's role judgments."""
    targets = {key: strip_catalog_metadata_enrichment(target)
               for key, target in packet["registry_targets"].items() if not target.get("provisional")}
    subject = dict(packet["subject"])
    if packet["registry_targets"].get(subject["id"], {}).get("catalog_metadata_enrichment"):
        subject["instance_type"] = None
    result = {**packet, "subject": subject, "registry_targets": targets}
    result["required_metadata_gaps"] = _required_metadata_gaps(result, targets)
    return result


def _boundary_policy(run: _Run, page_id: str) -> dict[str, Any]:
    fingerprints = prompts.prompt_fingerprints()
    return {"subject_id": page_id, "requested_depiction": "initial persistent Retail local situation",
            "policy": fingerprints["policy"], "boundary_prompt": fingerprints["boundary"],
            "interpretation_policy": (run.sources.view.interpretation_policy_version if run.sources is not None
                                      else "legacy_saved_source.v1")}


def _frame_findings(review: SourceReviewPayload) -> bool:
    return any(finding.severity == "material" and any(
        target.kind in {"depiction", "constraint"} for target in finding.targets
    ) for finding in review.findings)


def _registry_authority(review: SourceReviewPayload, projection: Projection,
                        targets: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    text_targets = {text.id: text.target_ref_or_null for text in projection.text_units}
    metadata_ids = {text.id for text in projection.text_units if ".registry_metadata." in text.field_path
                    or (text.field_path == "instance_type" and text.target_ref_or_null is not None
                        and targets.get(text.target_ref_or_null, {}).get("catalog_metadata_enrichment"))}
    assertion_text = {assertion.key: assertion.text_unit_id for assertion in review.assertions}
    result = {}
    for finding in review.findings:
        if finding.severity != "material":
            continue
        allowed = set()
        for target in finding.targets:
            text_id = assertion_text.get(target.key, target.key) if target.kind == "assertion" else target.key
            if target.kind != "registry_field" and text_id not in metadata_ids:
                continue  # A wording issue does not authorize changing card metadata.
            identifier = target.key if target.kind == "registry_field" and target.key in targets else text_targets.get(text_id)
            if identifier is not None:
                candidate = targets.get(identifier, {})
                if candidate.get("catalog_metadata_enrichment"):
                    if target.field_or_null not in {None, "instance_type"}:
                        continue  # A fixed catalog field cannot authorize withdrawing another field.
                    allowed.add(identifier)
                elif candidate.get("provisional"):
                    allowed.add(identifier)
        if allowed:
            result[finding.key] = sorted(allowed)
    return result


def _path_headroom(run: _Run, calls: int, roles: set[str]) -> bool:
    summary = run.ledger.summary()
    if summary["blocked"]:
        return False
    own = summary["runs"][run.run_id]
    operations = [op for op in summary["operations"] if op["run"] == run.run_id]
    used_tokens = sum((op["input_tokens"] + op["output_tokens"]
                      if op.get("input_tokens") is not None and op.get("output_tokens") is not None
                      else op["reserved_tokens"]) for op in operations)
    held = [(role, item) for role, item in own["protected_calls"].items() if role not in roles]
    held_calls = sum(item["remaining"] for _, item in held)
    held_tokens = sum(item["remaining"] * item["tokens_per_call"] for _, item in held)
    campaign_held = [item for identifier, row in summary["runs"].items()
                     for role, item in row["protected_calls"].items()
                     if identifier != run.run_id or role not in roles]
    campaign_held_calls = sum(item["remaining"] for item in campaign_held)
    campaign_held_tokens = sum(item["remaining"] * item["tokens_per_call"] for item in campaign_held)
    tokens = calls * (run.client.max_input_tokens + run.client.max_output_tokens)
    return bool(len(operations) + held_calls + calls <= own["max_calls"]
                and used_tokens + held_tokens + tokens <= own["max_tokens"]
                and summary["charged_or_reserved_calls"] + campaign_held_calls + calls <= summary["max_calls"]
                and summary["reported_or_reserved_tokens"] + campaign_held_tokens + tokens <= summary["max_tokens"])


@dataclass
class _CorrectedBasis:
    brief: PageBriefPayload
    boundary: BoundaryCheckPayload
    receipt: BoundaryDependencyReceipt
    brief_path: str
    evidence: set[str]
    targets: dict[str, dict[str, Any]]
    blockers: list[str]
    boundary_path: str | None = None
    boundary_basis_path: str | None = None


def _correct_basis(run: _Run, page_id: str, revision: int, packet: dict[str, Any],
                   brief: PageBriefPayload, boundary: BoundaryCheckPayload,
                   receipt: BoundaryDependencyReceipt, review: SourceReviewPayload,
                   projection: Projection, evidence: set[str], targets: dict[str, dict[str, Any]],
                   brief_path: str) -> _CorrectedBasis:
    """One bounded source-aware return to research, within the existing run."""
    number = revision + 1
    stem = f"editorial/{page_id}"
    research_name = f"editorial-research-{number}"
    reconcile_name = f"editorial-reconcile-{number}"
    boundary_name = f"editorial-boundary-{number}"
    roles = {role: f"{page_id}-{role}" for role in ("research", "boundary", "writer", "review")}
    review_path = f"{stem}/review-{revision}.json"
    request = {"review_path": review_path, "review_sha256": _hash_file(run.directory / review_path),
               "brief_digest": digest(brief.model_dump(mode="json")),
               "boundary_digest": digest(boundary.model_dump(mode="json"))}
    plan_path = f"{stem}/revisit-plan-{number}.json"
    existing = run.directory / plan_path
    if existing.exists():
        plan = json.loads(existing.read_text(encoding="utf-8"))
        if plan["request"] != request:
            raise ResearchRuntimeError("Saved revisit no longer matches its independent review and brief")
    else:
        research_left = run.remaining_before_phase(roles["research"], f"{page_id}-{research_name}")
        boundary_left = run.remaining_before_phase(roles["boundary"], f"{page_id}-{boundary_name}")
        writer_left = run.remaining_before_phase(roles["writer"], f"{page_id}-draft-{number}")
        reviewer_left = run.remaining_before_phase(roles["review"], f"{page_id}-review-{number}")
        needs_frame = _frame_findings(review)
        blockers = []
        if any(finding.severity == "material" and finding.requested_action == "none" for finding in review.findings):
            blockers.append("A material finding has no actionable correction; preserve it for review")
        if run.state.data["counters"].get(f"{page_id}-revisits", 0) >= run.config.max_revisits:
            blockers.append("Shared editorial revisit allowance exhausted")
        if writer_left < 1 or reviewer_left < 1:
            blockers.append("A research correction requires both a rewrite and a fresh review turn")
        if research_left < (2 if needs_frame else 1) or (needs_frame and boundary_left < 1):
            blockers.append("Insufficient research/boundary turns for the required correction")
        research_allocation = max(1, min(run.config.targeted_research_turns,
                                         research_left - 1 if research_left > 1 else research_left))
        boundary_allocation = min(run.config.boundary_check_turns, boundary_left)
        tail_calls = boundary_allocation + 3 if needs_frame else 2
        while research_allocation > 1 and not _path_headroom(run, research_allocation + tail_calls, set(roles.values())):
            research_allocation -= 1
        if not _path_headroom(run, research_allocation + tail_calls, set(roles.values())):
            blockers.append("Insufficient shared call/token headroom for the minimum correction path")
        plan = {"schema_version": "editorial_revisit_plan.v1", "request": request,
                "research_turns": research_allocation,
                "boundary_turns": boundary_allocation, "reconcile_turns": min(1, max(0, research_left - 1)),
                "frame_required": needs_frame, "blockers": blockers}
        run.save(plan_path, plan)
    outcome = _CorrectedBasis(brief, boundary, receipt, brief_path, set(evidence), targets, list(plan["blockers"]))
    if outcome.blockers:
        return outcome
    counter, revisit_id = f"{page_id}-revisits", f"{page_id}-editorial-revisit-{number}"
    if revisit_id not in run.state.data.get("counted_operations", {}).get(counter, []):
        run.state.consume(counter, revisit_id)
    authority = _registry_authority(review, projection, targets)
    findings = [finding for finding in review.findings if finding.severity == "material" and finding.requested_action != "none"]
    affected_targets = [targets[key] for keys in authority.values() for key in keys]
    correction_packet = {
        **_packet_with_sources(packet, run.library, outcome.evidence,
                              required_ids=referenced_evidence(brief, boundary, findings, affected_targets)),
        "prior_brief": brief.model_dump(mode="json"), "boundary": boundary.model_dump(mode="json"),
        "source_review": {"findings": [finding.model_dump(mode="json") for finding in findings]},
        "parent_review_artifact": request,
        "projected_text_units": [asdict(text) for text in projection.text_units],
        "authorized_registry_corrections": authority,
        "registry_entry_digests": (run.sources.registry.correction_entry_digests_for(page_id)
                                    if run.sources is not None else {}),
    }
    instruction = prompts.RECONCILE + "\n" + (
        "Correct the independent editor's exact material findings through targeted original-source research. "
        "Return ResearchCorrectionPayload, with a disposition for every supplied material actionable finding "
        "and every prior material open question. Preserve the prior depiction unless evidence challenges it. "
        "A narrower/omitted precision remains an optional unanswered question; an unanswered material finding "
        "remains blocking. Do not remove an indispensable explanation merely to make a gap disappear. "
        "Provisional card errors can use the explicitly authorized withdrawal, followed by a supported "
        "registration or useful prose. A changed frame requires a fresh independent check; you cannot approve it."
    )
    corrected_phase = run.phase(
        page_id, research_name, roles["research"], ResearchCorrectionPayload, instruction, correction_packet,
        terminal="submit_research_correction", max_turns=plan["research_turns"],
        authorized_registry_corrections=authority,
        semantic_validator=lambda value, offered: validate_research_correction(
            cast(ResearchCorrectionPayload, value), brief, findings, offered),
    )
    corrected = cast(ResearchCorrectionPayload, corrected_phase.payload)
    outcome.evidence |= corrected_phase.offered
    outcome.targets, target_ids = _refresh_targets(run, page_id, packet)
    outcome.evidence |= target_ids
    outcome.blockers.extend(f"Required instance type remains unresolved after correction: {gap['target_id']}"
                            for gap in _required_metadata_gaps(packet, outcome.targets))
    changed_frame = (corrected.brief.depiction.representation != brief.depiction.representation
                     or corrected.brief.depiction.local_situation != brief.depiction.local_situation)
    needs_frame = plan["frame_required"] or changed_frame or corrected.frame_relation != "compatible"
    assert corrected_phase.artifact_path is not None
    outcome.brief, outcome.brief_path = corrected.brief, corrected_phase.artifact_path
    if needs_frame:
        if plan["boundary_turns"] < 1 or plan["reconcile_turns"] < 1:
            outcome.blockers.append("Changed frame requires independent checking and reconciliation; no allocation remains")
            return outcome
        tail_path = f"{stem}/revisit-tail-{number}.json"
        tail = {"request": request, "correction_digest": digest(corrected.model_dump(mode="json")),
                "minimum_calls": plan["boundary_turns"] + 3, "per_call_ledger_checks_remain_authoritative": True}
        if (run.directory / tail_path).exists():
            if json.loads((run.directory / tail_path).read_text(encoding="utf-8")) != tail:
                raise ResearchRuntimeError("Saved correction tail admission changed")
        else:
            if not _path_headroom(run, tail["minimum_calls"], set(roles.values())):
                outcome.blockers.append("Changed frame has insufficient headroom for checking, reconciliation, rewriting and review")
                return outcome
            run.save(tail_path, tail)
        neutral = {**_packet_with_sources(_neutral_packet(packet), run.library, outcome.evidence),
                   "neutral_questions": [finding.next_question_or_null for finding in findings if finding.next_question_or_null]
                   + ["Re-establish the compatible initial local situation from the original sources; challenge newly exposed chronology/disclosure contradictions."]}
        checked = run.phase(page_id, boundary_name, roles["boundary"], BoundaryCheckPayload,
                            prompts.BOUNDARY, neutral, terminal="submit_boundary_check", max_turns=plan["boundary_turns"])
        outcome.boundary = cast(BoundaryCheckPayload, checked.payload)
        outcome.boundary_path = checked.artifact_path
        outcome.evidence |= checked.offered
        if outcome.boundary.disposition != "pass":
            outcome.blockers.append("Research correction's independent boundary did not pass")
            return outcome
        outcome.receipt = make_boundary_receipt(outcome.boundary, run.library, _boundary_policy(run, page_id))
        outcome.boundary_basis_path = f"{stem}/boundary-basis-{number}.json"
        run.save(outcome.boundary_basis_path, outcome.receipt.model_dump(mode="json"))
        reconciled_packet = {
            **_packet_with_sources(packet, run.library, outcome.evidence,
                                  required_ids=referenced_evidence(corrected, outcome.boundary, findings, affected_targets)),
            "prior_brief": brief.model_dump(mode="json"), "proposed_correction": corrected.model_dump(mode="json"),
            "independent_boundary": outcome.boundary.model_dump(mode="json"),
            "source_review": {"findings": [finding.model_dump(mode="json") for finding in findings]},
            "parent_review_artifact": request,
        }
        reconciled = run.phase(
            page_id, reconcile_name, roles["research"], ResearchCorrectionPayload,
            instruction + "\nReconcile with the newly independent boundary. Return the complete finding/question dispositions again; source evidence remains required.",
            reconciled_packet, terminal="submit_research_correction", max_turns=plan["reconcile_turns"], source_tools=False,
            semantic_validator=lambda value, offered: validate_research_correction(
                cast(ResearchCorrectionPayload, value), brief, findings, offered),
        )
        corrected = cast(ResearchCorrectionPayload, reconciled.payload)
        assert reconciled.artifact_path is not None
        outcome.brief, outcome.brief_path = corrected.brief, reconciled.artifact_path
        outcome.evidence |= reconciled.offered
    outcome.blockers.extend(_brief_basis_blockers(outcome.brief))
    outcome.blockers.extend(f"Unresolved editorial finding: {item.finding_key}"
                            for item in corrected.finding_dispositions if item.action == "unresolved")
    if corrected.frame_relation != "compatible":
        outcome.blockers.append("Research correction remains incompatible with the independently checked frame")
    if not boundary_receipt_current(outcome.receipt, outcome.boundary, run.library, _boundary_policy(run, page_id)):
        outcome.blockers.append("Corrected boundary dependencies are not current")
    return outcome


def _fit_initial_primer(run: _Run, page_id: str, base_packet: dict[str, Any]) -> dict[str, Any]:
    """Bound an initial partial reading before its evidence becomes mandatory.

    Text length alone does not bound a table's coordinates and source context.
    Keep all catalog proof, and ask the existing reader for a smaller coherent
    window when necessary. Rejected sizing trials grant no evidence handles and
    leave no records that could alter later source-journal effects or replay.
    """
    tools = (run.sources.tool_schemas(allow_registry=True) if run.sources is not None
             else _source_tools(run.config.read_chars))
    tools = [*tools, {"type": "function", "name": "submit_notes", "strict": True,
                     "description": "Submit the complete validated semantic artifact and end this phase.",
                     "parameters": schema_for_model(PageBriefPayload)}]
    leads = {"source_discovery_leads": run.sources.discovery_leads()} if run.sources is not None else {}

    def estimate(packet: dict[str, Any]) -> int:
        body = run.request_body(prompts.RESEARCH, [{"role": "user", "content": canonical_bytes({**packet, **leads}).decode()}], tools)
        return run.client.input_counter(body) if run.client.input_counter else len(canonical_bytes(body)) + 4096

    def fits(tokens: int) -> bool:
        # phase() starts its near-capacity reading window at equality, too.
        return tokens < run.config.research_input_target and tokens <= run.client.max_input_tokens

    receipt: dict[str, Any] = {
        "schema_version": "initial_primer_sizing.v1", "subject_id": page_id,
        "configured_orientation_chars": run.config.orientation_chars,
        "research_input_target": run.config.research_input_target,
        "max_input_tokens": run.client.max_input_tokens,
        "mandatory_input_estimate": estimate(base_packet),
        "chosen_orientation_chars": None, "status": "blocked", "attempts": [],
    }
    relative = f"editorial/{page_id}/initial-primer-sizing.json"
    if not fits(receipt["mandatory_input_estimate"]):
        run.save(relative, receipt)
        raise ResearchRuntimeError("paused_context: mandatory first research input exceeds its unchanged input target; original metadata proof was not trimmed")
    allowance = run.config.orientation_chars
    while True:
        retained = dict(run.library._records)
        accepted = False
        try:
            orientation = _source_result(run.library.orientation(page_id, max_chars=allowance))
            records = expand_source_records(orientation["units"])
            if not records:
                raise ValueError("Requested page has no offered source orientation")
            packet = {**base_packet, "orientation": orientation}
            tokens = estimate(packet)
            fitted = fits(tokens)
            receipt["attempts"].append({
                "orientation_chars": allowance, "estimated_input_tokens": tokens,
                "source_records": len(records), "source_text_chars": sum(len(record["text"]) for record in records),
                "orientation_wire_chars": len(canonical_bytes(orientation)), "accepted": fitted,
            })
            if fitted:
                receipt.update(chosen_orientation_chars=allowance, status="fitted")
                run.save(relative, receipt)
                accepted = True
                return packet
        finally:
            if not accepted:
                run.library._records.clear()
                run.library._records.update(retained)
        if allowance == 1:
            run.save(relative, receipt)
            raise ResearchRuntimeError("paused_context: minimum first research primer and mandatory original metadata cannot fit the unchanged input target")
        allowance = max(1, allowance // 2)


def _run_page(run: _Run, page_id: str, expected_kind: str) -> dict[str, Any]:
    config = run.config
    metadata = PageMetadata(**run.library.metadata(page_id))
    if metadata.kind != expected_kind:
        raise ValueError("Requested page type conflicts with saved source metadata")
    catalog_page = next(page for page in run.catalog.pages if page.entity_id == page_id)
    if catalog_page.parent_zone_id is not None and metadata.parent_zone_id != catalog_page.parent_zone_id:
        raise ValueError("Requested ownership conflicts with saved source metadata")
    raw_targets = run.library.registry_targets(page_id)
    targets = {key: {**value, **value.get("metadata", {})} for key, value in raw_targets.items()}
    target_ids = {eid for target in targets.values() for eid in target.get("metadata_evidence_ids", [])}
    packet: dict[str, Any] = {"subject": asdict(metadata), "representation_candidates": [{"representation_ref": f"requested-{page_id}",
              "request": "Establish the initial local situation of the requested persistent Retail depiction."}],
              "registry_targets": targets, "registry_evidence": _records(run.library, target_ids),
              "required_internal_links": [asdict(link) for link in run.catalog.required_internal_links if link.zone_id == page_id]}
    packet["required_metadata_gaps"] = _required_metadata_gaps(packet, targets)
    packet = _fit_initial_primer(run, page_id, packet)
    notes = run.phase(page_id, "research-notes", f"{page_id}-research", PageBriefPayload, prompts.RESEARCH,
                      packet, terminal="submit_notes",
                      max_turns=min(config.initial_research_turns, max(1, config.research_turns - 4)))
    targets, new_target_ids = _refresh_targets(run, page_id, packet)
    target_ids |= new_target_ids
    if packet["required_metadata_gaps"]:
        return {"status": "incomplete", "complete": False,
                "blockers": [f"Required instance type remains unresolved: {gap['target_id']}"
                             for gap in packet["required_metadata_gaps"]],
                "required_metadata_gaps": packet["required_metadata_gaps"],
                "research_notes": f"editorial/{page_id}/research-notes.json", "revisits": 0}
    # Deliberately build a fresh source-first packet, without author notes/history,
    # proposed depiction, confidence, reasoning or author-generated questions.
    boundary_packet = {**_packet_with_sources(_neutral_packet(packet), run.library, notes.offered | target_ids,
                                             required_ids=target_ids), "neutral_questions": [
        "Which version and compatible initial local condition do original sources establish?",
        "Which public causes/early roles must survive, and which specific later relations are protected?",
    ]}
    boundary_phase = run.phase(page_id, "boundary", f"{page_id}-boundary", BoundaryCheckPayload,
                               prompts.BOUNDARY, boundary_packet, terminal="submit_boundary_check",
                               max_turns=max(1, min(config.boundary_check_turns, config.boundary_turns - 1)),
                               invalid_terminal_extra_turns=1 if config.boundary_turns > 1 else 0)
    boundary = cast(BoundaryCheckPayload, boundary_phase.payload)
    author_evidence = notes.offered | boundary_phase.offered | target_ids
    for revisit in range(config.max_revisits):
        actionable_retrieval = any(
            finding.severity == "material" and finding.requested_action == "retrieve" and (
                finding.next_question_or_null or any(
                    question.material and question.status != "resolved" and
                    set(question.affected_keys) & {target.key for target in finding.targets}
                    for question in boundary.open_questions
                )
            ) for finding in boundary.findings
        )
        if boundary.disposition != "revise" and not (boundary.disposition == "blocked" and actionable_retrieval):
            break
        research_remaining = run.remaining_before_phase(f"{page_id}-research", f"{page_id}-boundary-research-{revisit + 1}") - 2
        boundary_remaining = run.remaining_before_phase(f"{page_id}-boundary", f"{page_id}-boundary-recheck-{revisit + 1}")
        resumed_check = (run.directory / f"editorial/{page_id}/boundary-recheck-{revisit + 1}.json").exists()
        next_scope = f"boundary-research-{revisit + 2}"
        later_scope_started = revisit + 1 < config.max_revisits and (
            run.phase_attempts(f"{page_id}-research", f"{page_id}-{next_scope}") > 0
            or (run.directory / f"editorial/{page_id}/{next_scope}.json").exists()
        )
        if not resumed_check and not later_scope_started and (research_remaining < 1 or boundary_remaining < 1):
            break
        revisit_counter, revisit_id = f"{page_id}-revisits", f"{page_id}-boundary-revisit-{revisit + 1}"
        if revisit_id not in run.state.data.get("counted_operations", {}).get(revisit_counter, []):
            run.state.consume(revisit_counter, revisit_id)
        targeted = {**_packet_with_sources(packet, run.library, author_evidence,
                                          required_ids=referenced_evidence(notes.payload, boundary) | target_ids),
                    "research_notes": notes.payload.model_dump(mode="json"),
                    "boundary_questions": boundary.model_dump(mode="json")}
        notes = run.phase(page_id, f"boundary-research-{revisit + 1}", f"{page_id}-research", PageBriefPayload,
                          prompts.RESEARCH + "\nInvestigate the independent check's concrete questions; these remain provisional notes.",
                          targeted, terminal="submit_notes",
                          max_turns=max(1, min(config.targeted_research_turns, research_remaining)))
        targets, new_target_ids = _refresh_targets(run, page_id, packet)
        target_ids |= new_target_ids
        author_evidence |= notes.offered
        author_evidence |= target_ids
        # A soft reading window may end with the requested original still
        # unexamined. Spend the next existing scope before the reserved final
        # check, rather than checking the same gap and stranding research room.
        retrieve_keys = {target.key for finding in boundary.findings
                         if finding.severity == "material" and finding.requested_action == "retrieve"
                         for target in finding.targets}
        retrieve_keys |= {key for question in boundary.open_questions
                          if question.material and set(question.affected_keys) & retrieve_keys
                          for key in question.affected_keys}
        pending_original = any(
            question.material and question.status in {"open", "budget_limited"}
            and question.next_discriminating_source_or_null is not None
            and bool(set(question.affected_keys) & retrieve_keys)
            for question in cast(PageBriefPayload, notes.payload).open_questions
        )
        retrieval_only = actionable_retrieval and all(
            finding.severity != "material" or finding.requested_action == "retrieve"
            for finding in boundary.findings
        )
        check_started = resumed_check or run.phase_attempts(
            f"{page_id}-boundary", f"{page_id}-boundary-recheck-{revisit + 1}") > 0
        next_capacity = run.remaining_before_phase(f"{page_id}-research", f"{page_id}-{next_scope}") - 2
        if not check_started and revisit + 1 < config.max_revisits and (
            later_scope_started or retrieval_only and pending_original and next_capacity >= 2
        ):
            # On resume an acknowledged/attempted later scope fixes this route;
            # its own phase replay recovers the original allocation and journal.
            continue
        # Only original material and neutral checker questions cross this seam.
        # The targeted researcher's new depiction/rationale stays withheld too.
        recheck = {**_packet_with_sources(boundary_packet, run.library, author_evidence,
                                         required_ids=referenced_evidence(notes.payload, boundary) | target_ids),
                   "neutral_questions": [question.question for question in boundary.open_questions]
                   + ["Resolve the original sources' material frame/disclosure disputes."]}
        boundary_phase = run.phase(page_id, f"boundary-recheck-{revisit + 1}", f"{page_id}-boundary",
                                   BoundaryCheckPayload, prompts.BOUNDARY, recheck, terminal="submit_boundary_check",
                                   max_turns=max(1, min(config.boundary_check_turns,
                                       boundary_remaining - (1 if revisit + 1 < config.max_revisits else 0))))
        boundary = cast(BoundaryCheckPayload, boundary_phase.payload)
        author_evidence |= boundary_phase.offered
    if boundary.disposition != "pass":
        return {"status": "incomplete", "complete": False, "blockers": [f"Independent boundary: {boundary.disposition}"],
                "revisits": run.state.data["counters"].get(f"{page_id}-revisits", 0)}
    boundary_basis = make_boundary_receipt(boundary, run.library, _boundary_policy(run, page_id))
    boundary_artifact_relative = boundary_phase.artifact_path
    boundary_basis_relative = f"editorial/{page_id}/boundary-basis.json"
    run.save(boundary_basis_relative, boundary_basis.model_dump(mode="json"))
    final_packet = {**_packet_with_sources(packet, run.library, author_evidence,
                                          required_ids=referenced_evidence(notes.payload, boundary) | target_ids),
                    "provisional_notes": notes.payload.model_dump(mode="json"),
                    "independent_boundary": boundary.model_dump(mode="json")}
    page_slots = (["identity", "present", "history", "activity", "faction", "location", "instance_link", "quest_account"]
                  if metadata.kind == "zone" else ["identity", "present", "history", "activity", "faction", "character"])
    combined_payload: AuthoringPayload | None = None
    combined_phase: _Phase | None = None
    if config.author_variant == "combined":
        author_packet = {**final_packet, "page_slots": page_slots}
        run.save(f"editorial/{page_id}/authoring-input.json", {"packet": author_packet,
                 "packet_digest": digest(author_packet), "settings": _settings(run.client),
                 "source_view_digest": run.library.view_digest})
        prior_notes = cast(PageBriefPayload, notes.payload)
        combined_phase = run.phase(
            page_id, "authoring-0", f"{page_id}-writer", AuthoringPayload, prompts.AUTHOR,
            author_packet, terminal="submit_authoring", max_turns=min(2, config.writer_turns), source_tools=False,
            semantic_validator=lambda value, offered: validate_authoring(
                cast(AuthoringPayload, value), prior_notes, boundary, offered, page_slots=page_slots, targets=targets),
        )
        combined_payload = cast(AuthoringPayload, combined_phase.payload)
        parent_relative = f"editorial/{page_id}/authoring-0.json"
        parent = json.loads((run.directory / parent_relative).read_text(encoding="utf-8"))
        derived_brief, derived_draft = derive_author_artifacts(
            parent, parent_path=parent_relative, parent_sha256=_hash_file(run.directory / parent_relative))
        run.save(f"editorial/{page_id}/reconciled-brief.json", derived_brief)
        run.save(f"editorial/{page_id}/authored-draft-0.json", derived_draft)
        brief_phase = _Phase(combined_payload.brief, combined_phase.history, combined_phase.offered, combined_phase.operation_id,
                             f"editorial/{page_id}/reconciled-brief.json")
    else:
        # Legacy integrated only prepends research history at writing below; it
        # remains a separate-call reference, not the combined author contract.
        brief_phase = run.phase(page_id, "reconciled-brief", f"{page_id}-research", PageBriefPayload,
                                prompts.RECONCILE, final_packet, terminal="submit_brief", max_turns=2)
    targets, new_target_ids = _refresh_targets(run, page_id, packet)
    target_ids |= new_target_ids
    brief = cast(PageBriefPayload, brief_phase.payload)
    author_evidence |= brief_phase.offered | target_ids
    brief_artifact_relative = brief_phase.artifact_path
    assert brief_artifact_relative is not None
    basis_blockers = _brief_basis_blockers(brief)
    repair_frame_blockers: list[str] = ([] if combined_payload is None or combined_payload.frame_relation == "compatible"
                                      else [f"Combined author frame is {combined_payload.frame_relation}; independent recheck required"])
    repair_path = run.directory / f"editorial/{page_id}/brief-repair.json"
    research_remaining = run.remaining_before_phase(f"{page_id}-research", f"{page_id}-brief-repair")
    used_revisits = run.state.data["counters"].get(f"{page_id}-revisits", 0)
    repair_started = bool(run.phase_attempts(f"{page_id}-research", f"{page_id}-brief-repair"))
    writer_after_repair = (combined_payload is None
                           or run.remaining_before_phase(f"{page_id}-writer", f"{page_id}-draft-0") > 0)
    if basis_blockers and not repair_frame_blockers and writer_after_repair and (
        repair_path.exists() or repair_started or (research_remaining > 0 and used_revisits < config.max_revisits)
    ):
        revisit_counter, revisit_id = f"{page_id}-revisits", f"{page_id}-brief-repair"
        if revisit_id not in run.state.data.get("counted_operations", {}).get(revisit_counter, []):
            run.state.consume(revisit_counter, revisit_id)
        prior_brief = brief
        repair_packet = {**_packet_with_sources(packet, run.library, author_evidence,
                                               required_ids=referenced_evidence(prior_brief, boundary) | target_ids),
                         "prior_brief": prior_brief.model_dump(mode="json"),
                         "boundary": boundary.model_dump(mode="json"), "material_issues": basis_blockers,
                         "repair_contract": (
                             "One bounded correction before writing. Read original sources for the material questions, "
                             "or narrow/omit unnecessary precision while retaining a useful supported main account. "
                             "Explain each prior material question's disposition. A narrower/omitted answer remains "
                             "unknown: retain that same question as nonmaterial and unanswered with null resolution. "
                             "A supported answer requires a cited basis and explanation, including an already offered "
                             "passage when it resolves the interpretation. Do not merely stamp unknown resolved. "
                             "If relied-upon evidence materially contradicts the independent frame, report conflicting "
                             "or unresolved frame_relation; this repair cannot approve a replacement frame."
                         )}
        repaired_phase = run.phase(
            page_id, "brief-repair", f"{page_id}-research", BriefRepairPayload,
            prompts.RECONCILE, repair_packet, terminal="submit_brief_repair", max_turns=max(1, min(3, research_remaining)),
            semantic_validator=lambda value, offered: validate_brief_repair(cast(BriefRepairPayload, value), prior_brief),
        )
        repaired = cast(BriefRepairPayload, repaired_phase.payload)
        targets, new_target_ids = _refresh_targets(run, page_id, packet)
        target_ids |= new_target_ids
        brief = repaired.brief
        author_evidence |= repaired_phase.offered | target_ids
        brief_artifact_relative = repaired_phase.artifact_path
        assert brief_artifact_relative is not None
        basis_blockers = _brief_basis_blockers(brief)
        if repaired.frame_relation != "compatible":
            repair_frame_blockers.append(f"Brief repair frame is {repaired.frame_relation}; independent recheck required")
    reconciled_artifact = json.loads((run.directory / brief_artifact_relative).read_text(encoding="utf-8"))
    boundary_reconciled = (reconciled_artifact["header"]["input_hashes"]["boundary_check"]
                           == digest(boundary.model_dump(mode="json")))
    boundary_current = (run.integrity_current() and boundary_receipt_current(
        boundary_basis, boundary, run.library, _boundary_policy(run, page_id)))
    brief_receipt = {"path": brief_artifact_relative, "artifact_sha256": _hash_file(run.directory / brief_artifact_relative),
                     "payload_digest": digest(brief.model_dump(mode="json")),
                     "boundary_digest": digest(boundary.model_dump(mode="json"))}
    if basis_blockers or repair_frame_blockers or not boundary_current or not boundary_reconciled:
        return {"status": "incomplete", "complete": False,
                "blockers": basis_blockers + repair_frame_blockers + (["Independent boundary binding is not current/reconciled"]
                                                if not boundary_current or not boundary_reconciled else []),
                "revisits": run.state.data["counters"].get(f"{page_id}-revisits", 0), "brief_receipt": brief_receipt}
    writer_packet = {**_packet_with_sources(packet, run.library, author_evidence,
                                           required_ids=referenced_evidence(brief, boundary) | target_ids),
                     "brief": brief.model_dump(mode="json"), "boundary": boundary.model_dump(mode="json"),
                     "brief_receipt": brief_receipt,
                     "page_slots": page_slots}
    run.save(f"editorial/{page_id}/writer-packet.json", {"packet": writer_packet, "settings": _settings(run.client),
                                                      "packet_digest": digest(writer_packet), "source_view_digest": run.library.view_digest,
                                                      **({"context_kind": "post_author_rewrite_context"} if combined_payload is not None else {})})
    if combined_payload is not None and combined_phase is not None and brief_artifact_relative == f"editorial/{page_id}/reconciled-brief.json":
        draft_phase = _Phase(combined_payload.draft, combined_phase.history, combined_phase.offered, combined_phase.operation_id,
                             f"editorial/{page_id}/authored-draft-0.json")
    else:
        remaining_writer = run.remaining_before_phase(f"{page_id}-writer", f"{page_id}-draft-0")
        if remaining_writer <= 0:
            return {"status": "incomplete", "complete": False, "blockers": ["Writer allowance exhausted before writing against the latest repaired brief"],
                    "brief_receipt": brief_receipt, "revisits": used_revisits}
        prior = notes.history if config.author_variant == "integrated" else None
        draft_phase = run.phase(page_id, "draft-0", f"{page_id}-writer", EditorialDraftPayload,
                                prompts.WRITE, writer_packet, terminal="submit_draft", max_turns=min(2, remaining_writer),
                                source_tools=False, prior_history=prior)
    draft = cast(EditorialDraftPayload, draft_phase.payload)
    evidence = author_evidence | draft_phase.offered
    projection = run.project(metadata, draft, evidence, targets)
    for revision in range(config.max_revisits + 1):
        boundary_current = run.integrity_current() and boundary_receipt_current(
            boundary_basis, boundary, run.library, _boundary_policy(run, page_id))
        run.save(f"editorial/{page_id}/unreviewed-projection-{revision}.json", {
            "page": projection.page, "display": projection.display,
            "text_units": [asdict(text) for text in projection.text_units],
            "unit_to_projection": projection.unit_to_projection,
            "complete": False, "status": "awaiting_independent_source_review"})
        used_targets = ({unit.target_ref_or_null for unit in draft.units if unit.target_ref_or_null is not None}
                        | {text.target_ref_or_null for text in projection.text_units if text.target_ref_or_null is not None}
                        | {page_id})
        review_base = {**packet, "registry_targets": {key: value for key, value in targets.items() if key in used_targets}}
        review_target_ids = {eid for key in used_targets for eid in targets.get(key, {}).get("metadata_evidence_ids", [])}
        editor_view = editor_review_view(
            subject=packet["subject"], brief=brief, boundary=boundary, draft=draft,
            text_units=projection.text_units, registry_targets=review_base["registry_targets"])
        review_sources = referenced_evidence(draft, editor_view) | review_target_ids
        review_packet = {**_packet_with_sources({**review_base, **editor_view}, run.library, evidence,
                                               required_ids=review_sources),
                         "draft_accounts": [{"key": unit.key, "slot": unit.slot, "account_keys": unit.account_keys}
                                            for unit in draft.units]}
        remaining = run.remaining_before_phase(f"{page_id}-review", f"{page_id}-review-{revision}")
        review_phase = run.phase(page_id, f"review-{revision}", f"{page_id}-review", SourceReviewPayload,
                                 prompts.REVIEW, review_packet, terminal="submit_review",
                                 max_turns=max(1, min(config.review_check_turns, remaining)),
                                 invalid_terminal_extra_turns=1 if remaining > config.review_check_turns else 0,
                                 semantic_validator=lambda value, offered: validate_review_submission(
                                     cast(SourceReviewPayload, value), text_units=projection.text_units,
                                     brief=brief, boundary=boundary, evidence_ids=offered))
        review = cast(SourceReviewPayload, review_phase.payload)
        evidence |= review_phase.offered
        boundary_current = run.integrity_current() and boundary_receipt_current(
            boundary_basis, boundary, run.library, _boundary_policy(run, page_id))
        assessment = validate_source_review(review, text_units=projection.text_units, brief=brief,
                                            boundary=boundary, evidence_ids=review_phase.offered)
        checked: Projection | None = None
        if not assessment.blockers:
            reviewed: dict[str, list[str]] = {text.id: [] for text in projection.text_units}
            for assertion in review.assertions:
                reviewed[assertion.text_unit_id].extend(assertion.evidence_ids)
            checked = run.project(metadata, draft, evidence, targets, reviewed)
            if digest(checked.display) != digest(projection.display):
                raise ValueError("Final evidence overlay changed the reviewed display")
        expected_links = {link for link in run.catalog.required_internal_links if link.zone_id == page_id}
        observed_links = {PageLink(page_id, link["target_id"])
                          for link in (checked or projection).display.get("instance_links", []) if "target_id" in link}
        integrity = bool(checked) and expected_links == observed_links and run.integrity_current()
        result = compute_completeness(brief=brief, boundary=boundary, draft=draft, review=review,
                                      text_units=projection.text_units, evidence_ids=review_phase.offered,
                                      boundary_current=boundary_current, boundary_reconciled=boundary_reconciled,
                                      host_checks_passed=integrity, prior_evidence_ids=author_evidence)
        earlier_phase = bool(_registry_authority(review, projection, targets)) or any(finding.severity == "material" and (
            finding.requested_action in {"retrieve", "revise_brief"}
            or any(target.kind in {"depiction", "constraint", "registry_field"} for target in finding.targets)
        ) for finding in review.findings)
        run.save(f"editorial/{page_id}/projection-{revision}.json", {
            "page": (checked or projection).page, "display": projection.display,
            "text_units": [asdict(text) for text in projection.text_units],
            "unit_to_projection": projection.unit_to_projection,
            "draft_payload_digest": digest(draft.model_dump(mode="json")), "display_digest": digest(projection.display),
            "complete": result.complete, "blockers": result.blockers,
        })
        correction_blockers: list[str] = []
        if earlier_phase and not result.complete and revision < config.max_revisits and review.disposition != "blocked":
            correction = _correct_basis(run, page_id, revision, packet, brief, boundary, boundary_basis,
                                        review, projection, evidence, targets, brief_artifact_relative)
            evidence |= correction.evidence
            correction_blockers = correction.blockers
            if not correction_blockers:
                brief, boundary, boundary_basis = correction.brief, correction.boundary, correction.receipt
                boundary_artifact_relative = correction.boundary_path or boundary_artifact_relative
                boundary_basis_relative = correction.boundary_basis_path or boundary_basis_relative
                brief_artifact_relative = correction.brief_path
                targets = correction.targets
                # Active targets can be withdrawn; historical evidence remains
                # in the audit inventory without keeping retired metadata live.
                target_ids = {eid for target in targets.values() for eid in target.get("metadata_evidence_ids", [])}
                author_evidence |= correction.evidence
                corrected_artifact = json.loads((run.directory / brief_artifact_relative).read_text(encoding="utf-8"))
                boundary_reconciled = corrected_artifact["header"]["input_hashes"]["boundary_check"] == digest(boundary.model_dump(mode="json"))
                boundary_current = run.integrity_current() and boundary_receipt_current(
                    boundary_basis, boundary, run.library, _boundary_policy(run, page_id))
                if not boundary_current or not boundary_reconciled:
                    correction_blockers.append("Corrected brief is not bound to the current independent boundary")
                else:
                    brief_receipt = {"path": brief_artifact_relative,
                                     "artifact_sha256": _hash_file(run.directory / brief_artifact_relative),
                                     "payload_digest": digest(brief.model_dump(mode="json")),
                                     "boundary_digest": digest(boundary.model_dump(mode="json"))}
                    writer_packet = {**writer_packet, **_packet_with_sources(
                        packet, run.library, evidence, required_ids=referenced_evidence(brief, boundary) | target_ids),
                        "brief": brief.model_dump(mode="json"), "boundary": boundary.model_dump(mode="json"),
                        "brief_receipt": brief_receipt}
                    run.save(f"editorial/{page_id}/writer-packet-{revision + 1}.json", {"packet": writer_packet,
                             "settings": _settings(run.client), "packet_digest": digest(writer_packet),
                             "source_view_digest": run.library.view_digest})
                    corrected_draft = run.phase(
                        page_id, f"draft-{revision + 1}", f"{page_id}-writer", EditorialDraftPayload,
                        prompts.REWRITE, {**writer_packet, "previous_draft": draft.model_dump(mode="json"),
                                         "source_review": review.model_dump(mode="json"),
                                         "research_correction": corrected_artifact["payload"]},
                        terminal="submit_draft", max_turns=1, source_tools=False)
                    draft = cast(EditorialDraftPayload, corrected_draft.payload)
                    draft_phase = corrected_draft
                    evidence |= corrected_draft.offered
                    projection = run.project(metadata, draft, evidence, targets)
                    continue  # A new projection always gets its own source review.
        used_revisits = run.state.data["counters"].get(f"{page_id}-revisits", 0)
        saved_rewrite = ((run.directory / f"editorial/{page_id}/draft-{revision + 1}.json").exists()
                         or bool(run.phase_attempts(f"{page_id}-writer", f"{page_id}-draft-{revision + 1}")))
        writer_exhausted = run.state.data["counters"].get(f"{page_id}-writer", 0) >= config.writer_turns
        reviewer_exhausted = run.state.data["counters"].get(f"{page_id}-review", 0) >= config.review_turns
        if (result.complete or revision == config.max_revisits or review.disposition == "blocked"
                or earlier_phase or not boundary_current or not boundary_reconciled
                or not run.integrity_current()
                or (writer_exhausted and not saved_rewrite)
                or (reviewer_exhausted and not saved_rewrite)
                or (used_revisits >= config.max_revisits and not saved_rewrite)):
            final = checked or projection
            folder = "zones" if metadata.kind == "zone" else "instances"
            run.save(f"bundle/{folder}/{page_id}.json", final.page)
            atomic_bytes(run.directory / "formatted" / f"{page_id}.md", _format_projection(final.display).encode())
            run.save(f"editorial/{page_id}/source-view.json", {"view": run.library.manifest(),
                                                              "actually_offered_evidence": run.library.source_manifest(sorted(evidence))})
            outcome = {"status": "preview_ready" if result.complete else "incomplete", "complete": result.complete,
                    "blockers": list(result.blockers)
                    + (["Review requires earlier research/frame/registry correction; writer-only repair is not valid"] if earlier_phase else [])
                    + correction_blockers
                    + (["Writer turn allowance exhausted; latest projection remains incomplete"] if writer_exhausted and not result.complete else []),
                    "revisits": used_revisits, "page": f"bundle/{folder}/{page_id}.json",
                    "projection": f"editorial/{page_id}/projection-{revision}.json", "display_digest": digest(final.display),
                    "public_page_digest": digest(final.page)}
            outcome["brief_receipt"] = brief_receipt
            final_paths = {
                "page": outcome["page"], "projection": outcome["projection"],
                "brief": brief_artifact_relative, "draft": draft_phase.artifact_path,
                "boundary": boundary_artifact_relative, "boundary_basis": boundary_basis_relative,
                "review": review_phase.artifact_path, "source_inventory": f"editorial/{page_id}/source-view.json",
            }
            final_artifacts: dict[str, Any] = {"kind": metadata.kind}
            for field, relative in final_paths.items():
                assert relative is not None
                final_artifacts[field] = {"path": relative, "sha256": _hash_file(run.directory / relative)}
            # A rewritten draft may retain a derived brief. Preserve that joint
            # author's parent without mistaking an obsolete initial draft for final.
            parents = set()
            for field in ("brief", "draft"):
                artifact = json.loads((run.directory / final_artifacts[field]["path"]).read_text(encoding="utf-8"))
                if derived := artifact.get("derived_from"):
                    parents.add((derived["path"], derived["sha256"]))
            if len(parents) > 1:
                raise ValueError("Final combined author children name different parents")
            if parents:
                parent_path, parent_hash = parents.pop()
                if _hash_file(run.directory / parent_path) != parent_hash:
                    raise ValueError("Final combined author parent bytes changed")
                final_artifacts["authoring_parent"] = {"path": parent_path, "sha256": parent_hash}
            outcome["final_artifacts"] = final_artifacts
            if reviewer_exhausted and not result.complete:
                outcome["blockers"].append("Reviewer allowance exhausted; no unreviewable rewrite was dispatched")
            if config.compare_direct and page_id == run.catalog.pages[0].entity_id:
                from pipeline.research.comparison import run_direct_comparison
                try:
                    outcome["direct_comparison"] = run_direct_comparison(
                        run, metadata=metadata, writer_packet=writer_packet, brief=brief, boundary=boundary,
                        targets=targets, evidence_ids=author_evidence, main_page=final.page, main_complete=result.complete,
                        brief_artifact_relative=brief_artifact_relative,
                    )
                except (ResearchRuntimeError, ValueError, KeyError) as exc:
                    outcome["direct_comparison"] = {"status": "incomplete", "complete": False,
                                                    "blockers": [_error(exc)], "error_type": type(exc).__name__}
            return outcome
        revisit_counter, revisit_id = f"{page_id}-revisits", f"{page_id}-revisit-{revision + 1}"
        if revisit_id not in run.state.data.get("counted_operations", {}).get(revisit_counter, []):
            run.state.consume(revisit_counter, revisit_id)
        rewrite_packet = {**writer_packet, "previous_draft": draft.model_dump(mode="json"),
                          "source_review": review.model_dump(mode="json"), "host_blockers": list(result.blockers),
                          **_packet_with_sources(packet, run.library, evidence,
                                                 required_ids=referenced_evidence(draft, brief, boundary, review) | target_ids)}
        draft_phase = run.phase(page_id, f"draft-{revision + 1}", f"{page_id}-writer", EditorialDraftPayload,
                                prompts.REWRITE, rewrite_packet, terminal="submit_draft", max_turns=1, source_tools=False)
        draft = cast(EditorialDraftPayload, draft_phase.payload)
        evidence |= draft_phase.offered
        projection = run.project(metadata, draft, evidence, targets)
    raise AssertionError("Bounded editorial loop did not terminate")


def run_research_preview(
    source_run: Path, run_dir: Path, *, client: ResearchTransport, ledger: ResearchLedger,
    run_id: str, config: ResearchConfiguration = ResearchConfiguration(publication_format="guide-v2"), resume: bool = False,
    quality_contract: str | None = None,
) -> dict[str, Any]:
    """Write an isolated saved-source preview or honest per-page diagnostics.

    A separate outer ownership lock avoids nesting the client's per-call lock.
    No evaluator controls, live wiki acquisition, game/UI actions or shipping run.
    """
    safe_id(run_id)
    if config.publication_format == "legacy-v1":
        reject_legacy_aag_generation()
    if config.publication_format == "guide-v2":
        from pipeline.research.guide_workflow import run_guide_preview

        return run_guide_preview(Path(source_run), Path(run_dir), client=client, ledger=ledger,
                                 run_id=run_id, config=config, resume=resume, quality_contract=quality_contract)
    with run_lock(run_dir / "stage-ownership"):
        run = _prepare(Path(source_run), Path(run_dir), client, ledger, run_id, config, resume)
        run.state.transition("researching")
        pages: dict[str, Any] = {}
        for page in run.catalog.pages:
            try:
                pages[page.entity_id] = _run_page(run, page.entity_id, page.entity_type)
            except (ResearchRuntimeError, ValueError, KeyError, TypeError, SchemaValidationError) as exc:
                pages[page.entity_id] = {"status": "incomplete", "complete": False,
                                         "blockers": [_error(exc)], "error_type": type(exc).__name__}
                prefix = f"editorial/{page.entity_id}/unreviewed-projection-"
                diagnostics = [name for name in run.manifest["artifacts"] if name.startswith(prefix)]
                if diagnostics:
                    relative = max(diagnostics, key=lambda name: int(Path(name).stem.rsplit("-", 1)[1]))
                    saved = json.loads((run.directory / relative).read_text(encoding="utf-8"))
                    revision = Path(relative).stem.rsplit("-", 1)[1]
                    output = f"diagnostics/{page.entity_id}-{revision}.json"
                    run.save(output, saved["page"])
                    formatted = f"diagnostics/{page.entity_id}-{revision}.md"
                    atomic_bytes(run.directory / formatted, _format_projection(saved["display"]).encode())
                    pages[page.entity_id].update(diagnostic_page=output, diagnostic_formatted=formatted,
                                                 diagnostic_status="unapproved; independent source review did not complete")
        navigation: list[PageLink] = []
        actual_types: dict[str, str] = {}
        for page in run.catalog.pages:
            outcome = pages[page.entity_id]
            if "page" not in outcome:
                continue
            actual_types[page.entity_id] = page.entity_type
            if page.entity_type == "zone":
                data = json.loads((run.directory / outcome["page"]).read_text(encoding="utf-8"))
                display = project_page(data, page.entity_id,
                                       instance_targets={item.entity_id for item in run.catalog.pages if item.entity_type == "instance" and "page" in pages[item.entity_id]})
                navigation.extend(PageLink(page.entity_id, link["target_id"]) for link in display.get("instance_links", []) if "target_id" in link)
        catalog_blockers: list[str] = []
        try:
            run.catalog.validate_pages(actual_types)
            run.catalog.validate_internal_links(navigation)
        except ValueError as exc:
            catalog_blockers.append(str(exc))
        complete = all(page["complete"] for page in pages.values()) and not catalog_blockers
        run.save("bundle/nav/index.json", [asdict(link) for link in navigation])
        run.save("bundle/manifest.json", {"schema_version": "research_preview_bundle.v1", "route": "research-preview",
                                          "run_id": run_id, "preview": True, "complete": complete,
                                          "authoring_backend": run.manifest["frozen"]["client"]["backend"],
                                          "expected_pages": run.catalog.page_types})
        report = {"schema_version": "research_report.v1", "route": "research-preview", "run_id": run_id,
                  "backend": run.manifest["frozen"]["client"]["backend"],
                  "status": "preview_ready" if complete else "incomplete", "complete": complete,
                  "pages": pages, "catalog_blockers": catalog_blockers, "source_view_digest": run.library.view_digest,
                  "frozen_digest": run.manifest["frozen_digest"], "cost": ledger.summary(),
                  "human_approval": False}
        atomic_json(run.directory / "research-report.json", report)
        run.state.transition(report["status"])
        if run.sources is not None:
            run.sources.close()
        return report
