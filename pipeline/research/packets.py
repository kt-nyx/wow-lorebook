"""Choose original passages for a role without forwarding its entire reading history.

The caller chooses which artifacts and original orientation are relevant. This
module only selects their exact source records; it neither summarizes sources nor
approves their claims. A mandatory source set that is too large is returned intact
with an explicit overflow, so the host can stop rather than silently lose context.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from pydantic import BaseModel

from pipeline.research.models import ProjectedTextUnit
from pipeline.research.runtime import digest
from pipeline.research.wire import compact_source_records


class EvidenceReader(Protocol):
    def record(self, evidence_id: str) -> dict[str, Any]: ...


def _payload(value: BaseModel | Mapping[str, Any]) -> dict[str, Any]:
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else deepcopy(dict(value))


def _audited_field(paths: Iterable[str], field: str) -> bool:
    return any(path == field or path.endswith(".registry_metadata." + field) for path in paths)


def _without_unaudited_defaults(value: Mapping[str, Any], paths: Iterable[str]) -> dict[str, Any]:
    result = deepcopy(dict(value))
    paths = tuple(paths)
    # These are existing host conventions, not source claims or missing prose.
    # Keep nondefault facts and any value in the actual source-audit inventory.
    for field, default in (("parent_continent", "Unknown"), ("expansion_context", "retail")):
        if result.get(field) == default and not _audited_field(paths, field):
            result.pop(field)
    return result


def editor_review_view(
    *,
    subject: Mapping[str, Any],
    brief: BaseModel | Mapping[str, Any],
    boundary: BaseModel | Mapping[str, Any],
    draft: BaseModel | Mapping[str, Any],
    text_units: Sequence[ProjectedTextUnit | Mapping[str, Any]],
    registry_targets: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Present the editor's actual obligations without turning every lead into one.

    This is a copied model-facing view, never a replacement PageBrief/Boundary or
    a completeness decision. The host retains and validates the full artifacts.
    Every actual projected text unit, including hidden metadata, remains intact.
    Retained account/constraint/boundary objects and their evidence IDs are not
    paraphrased. Original-source packet assembly and context qualifiers remain
    the separate responsibility of ``select_source_packet`` and the reader.

    Optional questions and nonblocking writer gaps remain visible as explicitly
    nonfactual research opportunities. Their prose never grants source handles;
    the host supplies verified discovered-source leads separately. An unanswered
    optional detail does not become indispensable just because its parent account
    is important. Material questions, essential omissions, all protected/material
    constraints and missing essential meaning remain visible and blocking under
    the existing full-artifact host checks.

    Only conventional, non-audited ``Unknown`` continent/``retail`` context fields
    are omitted from copied subject/catalog presentation. Known facts, identity,
    ownership, type, source proofs and all provisional registry data are retained.
    Apply the returned keys last when assembling a review packet, so raw full
    artifacts do not accidentally overwrite this view.
    """
    original_brief, original_boundary, original_draft = _payload(brief), _payload(boundary), _payload(draft)
    brief_view, boundary_view = deepcopy(original_brief), deepcopy(original_boundary)
    actual_texts = [deepcopy(dict(unit)) if isinstance(unit, Mapping) else asdict(unit) for unit in text_units]
    used_accounts = {key for unit in original_draft["units"] for key in unit["account_keys"]}
    accounts = {account["key"]: account for account in original_brief["accounts"]}
    if missing := used_accounts - accounts.keys():
        raise ValueError("Draft references unknown accounts: " + ", ".join(sorted(missing)))
    retained_accounts = [account for account in original_brief["accounts"]
                         if account["essential"] or account["key"] in used_accounts]
    brief_view["accounts"] = deepcopy(retained_accounts)
    constraint_keys = {key for account in retained_accounts for key in account["constraint_keys"]}

    def retained_constraint(constraint: Mapping[str, Any]) -> bool:
        return bool(constraint["material"] or constraint["disposition"] == "protected"
                    or constraint["key"] in constraint_keys)

    opportunities: list[dict[str, Any]] = []
    for origin, view in (("brief", brief_view), ("boundary", boundary_view)):
        view["constraints"] = [item for item in view["constraints"] if retained_constraint(item)]
        questions = view["open_questions"]
        view["open_questions"] = [item for item in questions if item["material"]]
        for question in questions:
            if not question["material"]:
                opportunities.append({
                    "origin": origin, "key": question["key"], "question": question["question"],
                    "affected_keys": deepcopy(question["affected_keys"]), "status": question["status"],
                    "next_discriminating_source_or_null": question["next_discriminating_source_or_null"],
                    "factual_authority": False, "coverage_required": False,
                })
    brief_view["omissions"] = [item for item in brief_view["omissions"] if item["essential"]]
    boundary_view["safe_material_to_retain"] = [
        item for item in boundary_view["safe_material_to_retain"] if item["essential"]
    ]
    required_gaps = []
    for gap in original_draft["writer_gaps"]:
        if gap["account_key"] not in accounts:
            raise ValueError("Writer gap references an unknown account: " + gap["account_key"])
        explicit_gap = {**gap, "essential_meaning_missing": gap.get("essential_meaning_missing", True)}
        if accounts[gap["account_key"]]["essential"] and explicit_gap["essential_meaning_missing"]:
            required_gaps.append(deepcopy(explicit_gap))
        else:
            opportunities.append({
                "origin": "writer_gap", **deepcopy(explicit_gap),
                "factual_authority": False, "coverage_required": False,
            })
    result: dict[str, Any] = {
        "subject": _without_unaudited_defaults(subject, (unit["field_path"] for unit in actual_texts)),
        "brief": brief_view,
        "boundary": boundary_view,
        "writer_gaps": required_gaps,
        "projected_text_units": actual_texts,
        "optional_research_opportunities": opportunities,
        "editor_view": {
            "policy": "focused_editor_view.v1",
            "original_payload_digests": {"brief": digest(original_brief), "boundary": digest(original_boundary),
                                         "draft": digest(original_draft)},
            "required_account_keys": [item["key"] for item in retained_accounts if item["essential"]],
            "required_safe_material_keys": [item["key"] for item in boundary_view["safe_material_to_retain"]],
            "note": (
                "The full artifacts remain saved. Coverage is required for the listed essential meanings; "
                "every actual projected text unit still needs factual, applicability and disclosure audit. "
                "Optional questions and unwritten details are research opportunities, not facts or unmet "
                "essential meaning. Keep unanswered precision unknown. Source handles are granted only by "
                "the host's explicit source records/discovery leads, never by prose in these questions. "
                "Conventional nonrendered host metadata is not a prose defect or a writer repair task."
            ),
        },
    }
    if registry_targets is not None:
        presented = {}
        for key, target in registry_targets.items():
            copied = deepcopy(dict(target))
            # Provisional fields and proofs receive their own hidden text audit;
            # do not sanitize either the live registry or this factual evidence.
            if not copied.get("provisional") and "registry_proof" not in copied:
                paths = [unit["field_path"] for unit in actual_texts
                         if unit.get("target_ref_or_null") in {key, copied.get("id")}]
                if copied.get("id") == subject.get("id"):
                    paths.extend(unit["field_path"] for unit in actual_texts
                                 if unit.get("target_ref_or_null") is None)
                copied = _without_unaudited_defaults(copied, paths)
                if isinstance(copied.get("metadata"), Mapping):
                    copied["metadata"] = _without_unaudited_defaults(copied["metadata"], paths)
            presented[key] = copied
        result["registry_targets"] = presented
    return result


def referenced_evidence(*payloads: Any) -> set[str]:
    """Collect evidence references only, never entity IDs or model prose.

    Works on saved JSON or editorial models. Deliberately does not inspect text
    for handle-like strings: a handle mentioned in prose is not a typed reference.
    """
    result: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, BaseModel):
            visit(value.model_dump(mode="json"))
        elif isinstance(value, Mapping):
            for key, item in value.items():
                if key == "evidence_id" and isinstance(item, str):
                    result.add(item)
                elif isinstance(key, str) and key.endswith("evidence_ids") and isinstance(item, (list, tuple)):
                    result.update(entry for entry in item if isinstance(entry, str))
                else:
                    visit(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item)

    for payload in payloads:
        visit(payload)
    return result


@dataclass(frozen=True)
class SourcePacketSelection:
    """Bounded source selection plus an honest record of what was left out."""

    source_records: dict[str, Any]
    selected_ids: tuple[str, ...]
    mandatory_ids: tuple[str, ...]
    omitted_ids: tuple[str, ...]
    omitted_by_document: tuple[tuple[str, int], ...]
    serialized_chars: int
    max_chars: int
    max_records: int
    overflow: bool

    def manifest(self) -> dict[str, Any]:
        return {
            "policy": "original_passages.v1",
            "mandatory_evidence_ids": list(self.mandatory_ids),
            "selected_evidence_ids": list(self.selected_ids),
            "omitted_evidence_ids": list(self.omitted_ids),
            "omitted_documents": [
                {"document_id": doc, "previously_read_passages_omitted": count}
                for doc, count in self.omitted_by_document
            ],
            "source_serialized_chars": self.serialized_chars,
            "source_max_chars": self.max_chars,
            "source_max_records": self.max_records,
            "mandatory_overflow": self.overflow,
            "note": (
                "Original passages and applicable context are unchanged. Omitted previously read "
                "passages remain available through source tools; this is not a complete source "
                "inventory or approval of every statement in the selected passages. The host "
                "checks the full request token size separately. The source character target "
                "is an assembly preference: mandatory_overflow means required originals were "
                "preserved above that target, not that the model context limit was exceeded."
            ),
        }

    def packet(self) -> dict[str, Any]:
        return {"source_records": deepcopy(self.source_records), "source_selection": self.manifest()}


def _sort_key(record: dict[str, Any]) -> tuple[str, int, str, int, int, str]:
    block = record.get("block_index")
    return (
        str(record.get("document_id", "")),
        block if isinstance(block, int) else -1,
        str(record.get("field_id", record.get("context_handle", ""))),
        record.get("start", 0) if isinstance(record.get("start", 0), int) else 0,
        record.get("end", 0) if isinstance(record.get("end", 0), int) else 0,
        record["evidence_id"],
    )


def _wire(records: Mapping[str, dict[str, Any]], ids: Iterable[str]) -> dict[str, Any]:
    return compact_source_records(sorted((records[key] for key in ids), key=_sort_key))


def _size(wire: dict[str, Any]) -> int:
    return len(json.dumps(wire, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _neighbor_distance(candidate: dict[str, Any], anchor: dict[str, Any]) -> int | None:
    """Offer adjacent already-read blocks with matching structural surroundings."""
    if candidate.get("document_id") != anchor.get("document_id"):
        return None
    left, right = candidate.get("block_index"), anchor.get("block_index")
    if not isinstance(left, int) or not isinstance(right, int):
        return None
    distance = abs(left - right)
    # A different heading/phase is a different account, even if one block away.
    if distance > 1 or candidate.get("headings") != anchor.get("headings"):
        return None
    if candidate.get("phase") != anchor.get("phase"):
        return None
    return distance


def _covered(candidate: dict[str, Any], selected: Iterable[dict[str, Any]]) -> bool:
    """Avoid spending optional room on a previously supplied identical passage.

    Differing phases, notes or arbitrary extensions remain distinct. A plain
    subrange may be omitted only when the larger record has exactly the same
    surroundings and contains its exact text. Scoped inline contexts are kept
    conservatively rather than attempting to rebase their range annotations.
    Mandatory referenced records are never deduplicated at all.
    """
    fields = {key: value for key, value in candidate.items() if key != "evidence_id"}
    for record in selected:
        if fields == {key: value for key, value in record.items() if key != "evidence_id"}:
            return True
        if candidate.get("context_spans") or record.get("context_spans"):
            continue
        ignored = {"evidence_id", "text", "start", "end"}
        if ({key: value for key, value in candidate.items() if key not in ignored}
                != {key: value for key, value in record.items() if key not in ignored}):
            continue
        start, end = candidate.get("start"), candidate.get("end")
        outer_start, outer_end = record.get("start"), record.get("end")
        if not all(isinstance(value, int) for value in (start, end, outer_start, outer_end)):
            continue
        assert isinstance(start, int) and isinstance(end, int)
        assert isinstance(outer_start, int) and isinstance(outer_end, int)
        if outer_start <= start <= end <= outer_end:
            if record["text"][start - outer_start:end - outer_start] == candidate.get("text"):
                return True
    return False


def _with_context(records: Mapping[str, dict[str, Any]], ids: set[str]) -> set[str]:
    selected, pending = set(ids), set(ids)
    while pending:
        handles = {handle for key in pending for handle in records[key].get("context_handles", [])}
        attached = {key for key, record in records.items()
                    if record.get("context_handle") in handles} - selected
        selected |= attached
        pending = attached
    return selected


def select_source_packet(
    library: EvidenceReader,
    *,
    required_ids: Iterable[str],
    orientation_ids: Iterable[str] = (),
    available_ids: Iterable[str] | None = None,
    max_chars: int = 32000,
    max_records: int = 256,
) -> SourcePacketSelection:
    """Retain cited sources and independent orientation, then nearby original text.

    ``available_ids`` must be this run's actually read records, not global capture
    contents. Selection never performs new reads or changes evidence coordinates.
    Already-read notes/tabs attached to mandatory passages are mandatory as well.
    Optional additions are only adjacent blocks in the same structural account;
    unused room is not filled with unrelated research history.

    ``max_chars`` bounds serialized source material, not model tokens. It reserves
    space for the brief/draft/tool schemas, but the host must still measure the
    entire transformed model request. Mandatory overflow is always explicit.
    """
    if max_chars <= 0 or max_records <= 0:
        raise ValueError("Source packet bounds must be positive")
    required = set(required_ids) | set(orientation_ids)
    available = set(available_ids or ()) | required
    records = {
        key: {field: value for field, value in library.record(key).items() if field != "pointer"}
        for key in sorted(available)
    }
    if any(record.get("evidence_id") != key for key, record in records.items()):
        raise ValueError("Source record identity does not match its evidence handle")

    # Side conditions read separately (for example a long citation note) must not
    # disappear when their associated passage is forwarded. Follow local context
    # links only, never discover new context or recursively crawl cited works.
    required = _with_context(records, required)

    selected = set(required)
    source_wire = _wire(records, selected)
    overflow = len(selected) > max_records or _size(source_wire) > max_chars
    if not overflow:
        candidates: list[tuple[int, tuple[str, int, str, int, int, str], str]] = []
        for key in available - selected:
            distances = [_neighbor_distance(records[key], records[anchor]) for anchor in required]
            nearby = [distance for distance in distances if distance is not None]
            if nearby:
                candidates.append((min(nearby), _sort_key(records[key]), key))
        for _, _, key in sorted(candidates):
            if len(selected) >= max_records:
                break
            if _covered(records[key], (records[chosen] for chosen in selected)):
                continue
            trial_ids = _with_context(records, selected | {key})
            trial = _wire(records, trial_ids)
            if len(trial_ids) <= max_records and _size(trial) <= max_chars:
                selected = trial_ids
                source_wire = trial

    ordered = tuple(record["evidence_id"] for record in sorted(
        (records[key] for key in selected), key=_sort_key))
    omitted = tuple(sorted(available - selected))
    omitted_docs = Counter(str(records[key].get("document_id", "")) for key in omitted)
    return SourcePacketSelection(
        source_records=source_wire,
        selected_ids=ordered,
        mandatory_ids=tuple(sorted(required)),
        omitted_ids=omitted,
        omitted_by_document=tuple(sorted(omitted_docs.items())),
        serialized_chars=_size(source_wire),
        max_chars=max_chars,
        max_records=max_records,
        overflow=overflow,
    )
