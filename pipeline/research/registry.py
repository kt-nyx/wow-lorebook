"""Propose typed cards and missing catalog metadata from read original sources.

Registration checks identity, evidence ownership and required data mechanically.
Every accepted entry remains provisional: the independent source editor must
check its meaning, local applicability and disclosure before a page can pass.
Catalog field proposals preserve the original page identity and all known facts.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from copy import deepcopy
from typing import Annotated, Any, Literal, Self
from urllib.parse import unquote, urljoin, urlsplit

from pydantic import Field, model_validator

from pipeline.contracts.models import LocationType
from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.library import SourceLibrary
from pipeline.research.models import EditorialModel, Text
from pipeline.research.runtime import digest

Kind = Literal["faction", "location", "character", "instance", "quest"]
MetadataField = Literal["location_type", "significance_tag", "instance_type", "role", "faction", "start_anchor", "chain_refs"]
Evidence = Annotated[list[Text], Field(min_length=1, max_length=20)]


class RegistryFieldProof(EditorialModel):
    field: MetadataField
    evidence_ids: Evidence


class RegistryProposal(EditorialModel):
    document_id: Text
    kind: Kind
    identity_evidence_ids: Evidence
    type_evidence_ids: Evidence
    local_relation: Annotated[str, Field(min_length=1, max_length=1200)]
    local_relation_evidence_ids: Evidence
    location_type: LocationType | None = Field(default=None, strict=False)
    significance_tag: Text | None = None
    instance_type: Literal["dungeon", "raid"] | None = None
    role: Literal["ally", "enemy", "neutral", "uncertain"] | None = None
    faction: Literal["alliance", "horde", "shared"] | None = None
    start_anchor: Text | None = None
    chain_refs: list[Text] = Field(default_factory=list, max_length=40)
    metadata_fields: list[RegistryFieldProof] = Field(default_factory=list, max_length=7)

    @model_validator(mode="after")
    def unique_proofs(self) -> Self:
        names = [proof.field for proof in self.metadata_fields]
        if len(names) != len(set(names)):
            raise ValueError("Each registry metadata field has one explicit evidence set")
        return self


class RegistrationBatch(EditorialModel):
    subject_page_id: Text
    proposals: list[RegistryProposal] = Field(min_length=1, max_length=8)


class RegistryProof(EditorialModel):
    document_id: Text
    subject_page_id: Text
    identity_evidence_ids: Evidence
    type_evidence_ids: Evidence
    local_relation_evidence_ids: Evidence
    local_relation: Text
    metadata_fields: list[RegistryFieldProof]


class RegisteredTarget(EditorialModel):
    id: Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]
    kind: Kind
    name: Text
    wiki_url: Text
    identity_key: Text
    provisional: Literal[True] = True
    registry_proof: RegistryProof
    metadata_evidence_ids: Annotated[list[Text], Field(min_length=1, max_length=200)]
    zone_id: Text | None = None
    parent_zone_id: Text | None = None
    location_type: str | None = None
    significance_tag: Text | None = None
    instance_type: Literal["dungeon", "raid"] | None = None
    role: Literal["ally", "enemy", "neutral", "uncertain"] | None = None
    faction: Literal["alliance", "horde", "shared"] | None = None
    start_anchor: Text | None = None
    chain_refs: list[Text] | None = None


class RegistryWithdrawalTarget(EditorialModel):
    target_id: Text
    expected_entry_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class WithdrawRegistryTargets(EditorialModel):
    subject_page_id: Text
    finding_key: Text
    targets: list[RegistryWithdrawalTarget] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def targets_unique(self) -> Self:
        if len({item.target_id for item in self.targets}) != len(self.targets):
            raise ValueError("Duplicate registry withdrawal target")
        return self


class RetiredRegistryEntry(EditorialModel):
    target: RegisteredTarget
    finding_key: Text
    entry_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class CatalogMetadataBaseline(EditorialModel):
    """Stable catalog facts, without reader-view-dependent evidence handles."""

    id: Text
    kind: Literal["instance"]
    name: Text
    wiki_url: Text
    parent_zone_id: Text | None = None
    instance_type: None = None
    parent_continent: str = "Unknown"
    expansion_context: str = "retail"


class CatalogMetadataEnrichment(EditorialModel):
    subject_page_id: Text
    target_id: Text
    document_id: Text
    identity_key: Text
    catalog_baseline: CatalogMetadataBaseline
    instance_type: Literal["dungeon", "raid"]
    identity_evidence_ids: Evidence
    evidence_ids: Evidence

    @model_validator(mode="after")
    def catalog_identity(self) -> Self:
        if self.target_id != self.catalog_baseline.id:
            raise ValueError("Catalog enrichment target differs from its fixed identity")
        _url_identity(self.catalog_baseline.wiki_url)
        return self


class RetiredCatalogMetadataEnrichment(EditorialModel):
    enrichment: CatalogMetadataEnrichment
    finding_key: Text
    entry_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class RegistryState(EditorialModel):
    schema_version: Literal["entity_registry.v1"] = "entity_registry.v1"
    entries: list[RegisteredTarget] = Field(default_factory=list)
    retired_entries: list[RetiredRegistryEntry] = Field(default_factory=list)
    catalog_enrichments: list[CatalogMetadataEnrichment] = Field(default_factory=list)
    retired_catalog_enrichments: list[RetiredCatalogMetadataEnrichment] = Field(default_factory=list)


def _url_identity(url: str) -> str:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in {"warcraft.wiki.gg", "wowpedia.fandom.com"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or not parsed.path.startswith("/wiki/") or any(c.isspace() for c in url)):
        raise ValueError("Registry identity requires an observed approved wiki article URL")
    title = unquote(parsed.path.removeprefix("/wiki/")).replace("_", " ").strip()
    if not title:
        raise ValueError("Empty observed wiki article title")
    return f"{parsed.netloc}/wiki/{title}"


def _normalized_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("_", " ")).strip().casefold()


def _catalog_baseline(target: Mapping[str, Any]) -> CatalogMetadataBaseline:
    values = {**target, **target.get("metadata", {})}
    return CatalogMetadataBaseline.model_validate(
        {key: values[key] for key in CatalogMetadataBaseline.model_fields if key in values}
    )


def strip_catalog_metadata_enrichment(target: dict[str, Any]) -> dict[str, Any]:
    """Withhold a researcher's field proposal while preserving catalog identity."""
    result = deepcopy(target)
    if result.pop("catalog_metadata_enrichment", None) is not None:
        result["instance_type"] = None
        if isinstance(result.get("metadata"), dict):
            result["metadata"]["instance_type"] = None
    return result


class EntityRegistry:
    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], RegisteredTarget] = {}
        self._retired: list[RetiredRegistryEntry] = []
        self._catalog_enrichments: dict[tuple[str, str], CatalogMetadataEnrichment] = {}
        self._retired_catalog_enrichments: list[RetiredCatalogMetadataEnrichment] = []

    def export_state(self) -> dict[str, Any]:
        result = RegistryState(entries=[self._entries[key] for key in sorted(self._entries)],
                               retired_entries=self._retired,
                               catalog_enrichments=[self._catalog_enrichments[key] for key in sorted(self._catalog_enrichments)],
                               retired_catalog_enrichments=self._retired_catalog_enrichments).model_dump(mode="json")
        if not self._retired:
            result.pop("retired_entries")  # Preserve earlier empty/base journal state hashes.
        if not self._catalog_enrichments:
            result.pop("catalog_enrichments")
        if not self._retired_catalog_enrichments:
            result.pop("retired_catalog_enrichments")
        return result

    def restore_state(self, state: dict[str, Any]) -> None:
        restored = RegistryState.model_validate(state)
        entries: dict[tuple[str, str], RegisteredTarget] = {}
        identities: dict[str, str] = {}
        for target in restored.entries:
            key = target.registry_proof.subject_page_id, target.id
            if key in entries or target.id != f"entity-{digest(target.identity_key)[:24]}":
                raise ValueError("Registry state contains duplicate or noncanonical target IDs")
            if target.identity_key in identities and identities[target.identity_key] != target.kind:
                raise ValueError("Registry state contains conflicting entity kinds")
            _url_identity(target.wiki_url)
            entries[key] = target
            identities[target.identity_key] = target.kind
        for retired in restored.retired_entries:
            if retired.entry_digest != digest(retired.target.model_dump(mode="json", exclude_none=True)):
                raise ValueError("Retired registry entry digest changed")
            if retired.target.id != f"entity-{digest(retired.target.identity_key)[:24]}":
                raise ValueError("Retired registry target has a noncanonical ID")
            _url_identity(retired.target.wiki_url)
        enrichments: dict[tuple[str, str], CatalogMetadataEnrichment] = {}
        by_target: dict[str, CatalogMetadataEnrichment] = {}
        for enrichment in restored.catalog_enrichments:
            key = enrichment.subject_page_id, enrichment.target_id
            previous = by_target.get(enrichment.target_id)
            if key in enrichments or (previous is not None and (
                previous.catalog_baseline != enrichment.catalog_baseline
                or previous.identity_key != enrichment.identity_key
                or previous.instance_type != enrichment.instance_type
            )):
                raise ValueError("Catalog enrichment state has duplicate or conflicting metadata")
            enrichments[key] = enrichment
            by_target[enrichment.target_id] = enrichment
        for retired_enrichment in restored.retired_catalog_enrichments:
            if retired_enrichment.entry_digest != digest(retired_enrichment.enrichment.model_dump(mode="json")):
                raise ValueError("Retired catalog enrichment digest changed")
        self._entries = entries
        self._retired = restored.retired_entries
        self._catalog_enrichments = enrichments
        self._retired_catalog_enrichments = restored.retired_catalog_enrichments

    def withdraw(self, request: WithdrawRegistryTargets | dict[str, Any], *,
                 authorized_corrections: Mapping[str, Collection[str]]) -> dict[str, Any]:
        """Retire exact active proposals under host-owned saved-review authority.

        A new proposal may then correct their type or metadata. The old entry
        remains in journal/state history. Withdrawing a catalog field proposal
        removes only its overlay; the catalog page itself is never retired.
        """
        batch = request if isinstance(request, WithdrawRegistryTargets) else WithdrawRegistryTargets.model_validate(request)
        allowed = set(authorized_corrections.get(batch.finding_key, ()))
        if not allowed or {item.target_id for item in batch.targets} - allowed:
            raise ValueError("Registry withdrawal lacks saved-finding authority for these targets")
        selected = []
        selected_enrichments = []
        for item in batch.targets:
            target = self._entries.get((batch.subject_page_id, item.target_id))
            if target is None:
                enrichment = self._catalog_enrichments.get((batch.subject_page_id, item.target_id))
                if enrichment is None:
                    raise ValueError("Only this subject's active provisional targets or field proposals can be withdrawn; catalog targets cannot be withdrawn")
                actual = digest(enrichment.model_dump(mode="json"))
                if item.expected_entry_digest != actual:
                    raise ValueError("Catalog enrichment withdrawal expected-entry digest is stale")
                selected_enrichments.append(RetiredCatalogMetadataEnrichment(
                    enrichment=enrichment, finding_key=batch.finding_key, entry_digest=actual))
                continue
            actual = digest(target.model_dump(mode="json", exclude_none=True))
            if item.expected_entry_digest != actual:
                raise ValueError("Registry withdrawal expected-entry digest is stale")
            selected.append(RetiredRegistryEntry(target=target, finding_key=batch.finding_key, entry_digest=actual))
        # All expected entries/permissions are checked before any active change.
        for retired in selected:
            target = retired.target
            del self._entries[(batch.subject_page_id, target.id)]
            self._retired.append(retired)
        for retired_enrichment in selected_enrichments:
            enrichment = retired_enrichment.enrichment
            del self._catalog_enrichments[(batch.subject_page_id, enrichment.target_id)]
            self._retired_catalog_enrichments.append(retired_enrichment)
        return {"subject_page_id": batch.subject_page_id, "finding_key": batch.finding_key,
                "withdrawn_targets": [{"target_id": item.target.id, "entry_digest": item.entry_digest} for item in selected]
                + [{"target_id": item.enrichment.target_id, "entry_digest": item.entry_digest} for item in selected_enrichments],
                "note": "Only provisional proposals retired. Their originals remain in the source journal; corrected proposals require fresh independent review."}

    def targets_for(self, subject_page_id: str) -> dict[str, dict[str, Any]]:
        return {target.id: target.model_dump(mode="json", exclude_none=True)
                for (subject, _), target in self._entries.items() if subject == subject_page_id}

    def proofs_for(self, subject_page_id: str) -> dict[str, dict[str, Any]]:
        return {key: value["registry_proof"] for key, value in self.targets_for(subject_page_id).items()}

    def correction_entry_digests_for(self, subject_page_id: str) -> dict[str, str]:
        result = {key: digest(value) for key, value in self.targets_for(subject_page_id).items()}
        result.update({target: digest(value.model_dump(mode="json"))
                       for (subject, target), value in self._catalog_enrichments.items() if subject == subject_page_id})
        return result

    def apply_catalog_enrichments(self, subject_page_id: str,
                                  catalog_targets: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Fill an unknown field after proof checks, without replacing a page.

        This is still a provisional candidate for independent source review.
        Evidence handles in a fresh reader view do not change the stable catalog
        precondition, and all historical proof handles remain in the run journal.
        """
        result = deepcopy(catalog_targets)
        for (subject, target_id), enrichment in self._catalog_enrichments.items():
            if subject != subject_page_id:
                continue
            target = result.get(target_id)
            if target is None or _catalog_baseline(target) != enrichment.catalog_baseline:
                raise ValueError("Catalog enrichment no longer matches the fixed identity/known metadata")
            target["instance_type"] = enrichment.instance_type
            if isinstance(target.get("metadata"), dict):
                target["metadata"]["instance_type"] = enrichment.instance_type
            target["metadata_evidence_ids"] = list(dict.fromkeys([
                *target.get("metadata_evidence_ids", []), *enrichment.identity_evidence_ids, *enrichment.evidence_ids]))
            target["catalog_metadata_enrichment"] = {
                "subject_page_id": subject, "target_id": target_id, "document_id": enrichment.document_id,
                "field": "instance_type", "value": enrichment.instance_type,
                "identity_evidence_ids": list(enrichment.identity_evidence_ids),
                "evidence_ids": list(enrichment.evidence_ids),
                "catalog_baseline_digest": digest(enrichment.catalog_baseline.model_dump(mode="json")),
                "entry_digest": digest(enrichment.model_dump(mode="json")),
            }
        return result

    def _enrich_catalog(self, subject: str, alias: dict[str, Any], proposal: RegistryProposal,
                        target: RegisteredTarget, library: SourceLibrary,
                        catalog_targets: dict[str, dict[str, Any]]) -> dict[str, Any]:
        baseline = _catalog_baseline(alias)
        assert proposal.instance_type is not None  # _target already checks this required value/proof.
        proof_ids = next(proof.evidence_ids for proof in proposal.metadata_fields if proof.field == "instance_type")
        if not any(re.search(rf"\b{proposal.instance_type}s?\b", library.record(eid)["text"], re.IGNORECASE) for eid in proof_ids):
            raise ValueError("Catalog instance_type needs explicit dungeon/raid source wording; instance, level or player count is insufficient")
        enrichment = CatalogMetadataEnrichment(
            subject_page_id=subject, target_id=baseline.id, document_id=proposal.document_id,
            identity_key=target.identity_key, catalog_baseline=baseline, instance_type=proposal.instance_type,
            identity_evidence_ids=proposal.identity_evidence_ids, evidence_ids=proof_ids)
        if any(previous.target_id == enrichment.target_id and (
            previous.catalog_baseline != baseline or previous.identity_key != target.identity_key
            or previous.instance_type != enrichment.instance_type
        ) for previous in self._catalog_enrichments.values()):
            raise ValueError("Catalog metadata conflicts with an active proposal from this or another subject")
        key = subject, enrichment.target_id
        previous = self._catalog_enrichments.get(key)
        if previous is not None and previous != enrichment:
            raise ValueError("Existing catalog enrichment differs; no silent proof or metadata overwrite")
        self.apply_catalog_enrichments(subject, catalog_targets)  # Check every existing precondition before mutation.
        self._catalog_enrichments[key] = enrichment
        return self.apply_catalog_enrichments(subject, catalog_targets)[baseline.id]

    def admit(self, batch: RegistrationBatch | dict[str, Any], *, library: SourceLibrary,
              offered_evidence_ids: set[str], offered_documents: set[str],
              catalog_targets: dict[str, dict[str, Any]]) -> dict[str, Any]:
        request = batch if isinstance(batch, RegistrationBatch) else RegistrationBatch.model_validate(batch)
        accepted: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        fallback: list[dict[str, Any]] = []
        existing: list[dict[str, Any]] = []
        enrichments: list[dict[str, Any]] = []
        for proposal in request.proposals:
            try:
                target = self._target(request.subject_page_id, proposal, library,
                                      offered_evidence_ids, offered_documents)
                alias = next((row for row in catalog_targets.values()
                              if _url_identity(row["wiki_url"]) == _url_identity(target.wiki_url)), None)
                if alias is not None:
                    if alias["kind"] != target.kind:
                        raise ValueError("Proposed entity kind conflicts with the fixed page catalog")
                    if target.kind == "instance":
                        known_type = {**alias, **alias.get("metadata", {})}.get("instance_type")
                        if known_type is None:
                            enrichments.append(self._enrich_catalog(request.subject_page_id, alias, proposal, target, library, catalog_targets))
                            continue
                        if known_type != proposal.instance_type:
                            raise ValueError("Proposed instance_type conflicts with known catalog metadata")
                    existing.append(deepcopy(alias))
                    continue  # Catalog ownership/metadata is not overwritten by a proposal.
                siblings = [entry for entry in self._entries.values() if entry.identity_key == target.identity_key]
                if any(entry.kind != target.kind for entry in siblings):
                    raise ValueError("Proposed entity kind conflicts with an existing registration")
                key = request.subject_page_id, target.id
                previous = self._entries.get(key)
                if previous is not None and previous != target:
                    raise ValueError("Existing entity registration differs; no silent metadata or local-role overwrite")
                self._entries[key] = target
                accepted.append(target.model_dump(mode="json", exclude_none=True))
            except ValueError as exc:
                destination = conflicts if "conflict" in str(exc) or "overwrite" in str(exc) else fallback
                destination.append({"document_id": proposal.document_id, "reason": str(exc)})
        return {"subject_page_id": request.subject_page_id, "provisional_targets": accepted,
                "provisional_catalog_metadata": enrichments,
                "existing_catalog_targets": existing, "conflicts": conflicts, "prose_fallbacks": fallback,
                "note": "Mechanical registration only. Original evidence and every type/local-role/metadata claim require independent source-editor approval; prose remains available when a card is unavailable."}

    @staticmethod
    def _target(subject: str, proposal: RegistryProposal, library: SourceLibrary,
                offered: set[str], documents: set[str]) -> RegisteredTarget:
        if proposal.document_id not in documents or proposal.document_id not in library.documents:
            raise ValueError("Proposed entity document was not offered to this research role")
        header = library.documents[proposal.document_id]
        name, url = header["name"], header["url"]
        observed_identity = _url_identity(url)
        allowed = {"location": {"location_type", "significance_tag"}, "instance": {"instance_type"},
                   "quest": {"faction", "start_anchor", "chain_refs"},
                   "character": {"role"} if proposal.role not in {None, "uncertain"} else set(), "faction": set()}[proposal.kind]
        positive = {field for field in ("location_type", "significance_tag", "instance_type", "role", "faction", "start_anchor", "chain_refs")
                    if getattr(proposal, field) not in (None, [], "uncertain")}
        if positive - allowed or {p.field for p in proposal.metadata_fields} - allowed:
            raise ValueError("Registry metadata/proof is incompatible with the proposed card kind")
        proof_groups = [proposal.identity_evidence_ids, proposal.type_evidence_ids,
                        proposal.local_relation_evidence_ids, *(p.evidence_ids for p in proposal.metadata_fields)]
        ids = list(dict.fromkeys(eid for group in proof_groups for eid in group))
        if set(ids) - offered:
            raise ValueError("Registry evidence was not actually offered to this research role")
        records = {}
        for eid in ids:
            record = library.record(eid)
            pointer = library.pointer_for(eid)
            if pointer is None or record.get("pointer_status") != "resolved":
                raise ValueError("Registry metadata requires resolved original source passages")
            if library.resolve(pointer, document_id=record["document_id"])["text"] != record["text"]:
                raise ValueError("Registry source pointer does not resolve to its original text")
            records[eid] = record
        identity_records = [records[eid] for eid in proposal.identity_evidence_ids]
        if any(row["document_id"] != proposal.document_id for row in identity_records):
            raise ValueError("Entity identity evidence must come from its captured article")
        if not isinstance(name, str) or not any(_normalized_text(name) in _normalized_text(row["text"]) for row in identity_records):
            raise ValueError("Observed entity name has not been read in original identity evidence")
        fields = {p.field: p.evidence_ids for p in proposal.metadata_fields}
        required: dict[str, Any] = {}
        if proposal.kind == "location":
            required = {"location_type": proposal.location_type, "significance_tag": proposal.significance_tag}
        elif proposal.kind == "instance":
            required = {"instance_type": proposal.instance_type}
        elif proposal.kind == "quest":
            required = {"faction": proposal.faction, "start_anchor": proposal.start_anchor, "chain_refs": proposal.chain_refs}
        elif proposal.kind == "character" and proposal.role not in {None, "uncertain"}:
            required = {"role": proposal.role}
        missing = [field for field, value in required.items() if not value or field not in fields]
        if missing:
            raise ValueError("Use sourced prose: required card values/evidence are missing: " + ", ".join(missing))
        if proposal.kind == "quest":
            for field in ("faction", "start_anchor", "chain_refs"):
                def derived(eid: str) -> bool:
                    row = records[eid]
                    if row.get("source_provenance") == "legacy_derived_parser_observation":
                        return True
                    return (isinstance(library, CaptureLibrary)
                            and library._captures[row["document_id"]].acquisition_format == "legacy_snapshot"
                            and row.get("field_group") == "quest_record")

                if all(derived(eid) for eid in fields[field]):
                    raise ValueError(f"Use sourced prose: {field} needs an original positive source; legacy derived quest_record alone establishes no faction, entry or chain membership")
            # Original guide lists can establish a chain without fetching every
            # quest. References still have to be observed links, not invented IDs.
            links = set()
            for eid in fields["chain_refs"]:
                row = records[eid]
                block_index = row.get("block_index")
                if block_index is None:
                    continue
                block = next((unit for unit in library._units[row["document_id"]]
                              if unit.get("block_index") == block_index), None)
                for link in library.list_links(row["document_id"]):
                    if link.get("block_index") != block_index:
                        continue
                    left, right = link.get("start"), link.get("stop")
                    if left is not None and right is not None:
                        if not row["start"] <= left <= right <= row["end"]:
                            continue
                    elif block is None or row["start"] != 0 or row["end"] != len(block["text"]):
                        continue  # Unknown link offsets require the whole offered block.
                    href = (link.get("url") or link.get("href")) if isinstance(link, dict) else None
                    if not isinstance(href, str):
                        continue
                    observed = urlsplit(urljoin(row["url"], href))._replace(fragment="").geturl().replace(" ", "%20")
                    try:
                        links.add(_url_identity(observed))
                    except ValueError:
                        pass  # Unrelated external/non-article links prove no quest identity.
            if any(_url_identity(ref) not in links for ref in proposal.chain_refs):
                raise ValueError("Quest chain references must be observed article links in their offered original evidence")
        identity_key = observed_identity
        if isinstance(library, CaptureLibrary):
            capture = library._captures[proposal.document_id]
            if capture.acquisition_format != "legacy_snapshot" and capture.identity.page_id is not None:
                identity_key = capture.identity.source_id
        target_id = f"entity-{digest(identity_key)[:24]}"
        proof = RegistryProof(document_id=proposal.document_id, subject_page_id=subject,
                              identity_evidence_ids=proposal.identity_evidence_ids,
                              type_evidence_ids=proposal.type_evidence_ids,
                              local_relation_evidence_ids=proposal.local_relation_evidence_ids,
                              local_relation=proposal.local_relation, metadata_fields=proposal.metadata_fields)
        values: dict[str, Any] = {"id": target_id, "kind": proposal.kind, "name": name, "wiki_url": url,
                                  "identity_key": identity_key, "registry_proof": proof, "metadata_evidence_ids": ids}
        if proposal.kind == "location":
            assert proposal.location_type is not None  # Required fields checked above.
            values.update(zone_id=subject, location_type=proposal.location_type.value, significance_tag=proposal.significance_tag)
        elif proposal.kind == "instance":
            values.update(parent_zone_id=subject, instance_type=proposal.instance_type)
        elif proposal.kind == "character":
            values["role"] = proposal.role or "uncertain"
        elif proposal.kind == "quest":
            values.update(faction=proposal.faction, start_anchor=proposal.start_anchor, chain_refs=proposal.chain_refs)
        return RegisteredTarget.model_validate(values)
