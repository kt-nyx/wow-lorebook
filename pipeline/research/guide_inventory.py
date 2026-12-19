"""Finalize already-read v2 proposals without fetching a biography or source.

``finalize_inventory`` is deliberately independent of a source-action budget. Its
host supplies exactly the documents/evidence delivered to the research role and
the selected depiction/representation keys. The caller must supply known rejected
scope evidence, then independently review semantic applicability and significance;
an intact pointer proves the quotation, not the model's interpretation of it.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from hashlib import sha256
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit

import mwparserfromhell

from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_models import (
    CandidateEvidence,
    FinalizedCandidate,
    FinalizedCoverage,
    GuideCandidate,
    GuideCandidateInventory,
    GuideResearchPayload,
)
from pipeline.research.library import SourceLibrary
from pipeline.research.runtime import digest


class CandidateValidationError(ValueError):
    """All rejected candidate keys and their precise repairable field locations."""

    def __init__(self, issues: list[dict[str, Any]]) -> None:
        self.issues = issues
        self.candidate_keys = tuple(dict.fromkeys(issue["candidate_key"] for issue in issues))
        super().__init__(
            "Candidate validation failed: "
            + "; ".join(
                f"{item['path']} ({item['candidate_key']}): {item['message']}" for item in issues
            )
        )


class _CandidateProblem(ValueError):
    def __init__(self, path: str, message: str, *, evidence_id: str | None = None) -> None:
        self.path = path
        self.evidence_id = evidence_id
        super().__init__(message)


def _normal(value: str) -> str:
    # Smart apostrophes are typography, not a different observed name. Keep
    # this comparison-only: source strings, public prose and URLs stay exact.
    value = value.translate({0x2018: "'", 0x2019: "'"})
    return re.sub(r"\s+", " ", value.replace("_", " ")).strip().casefold()


def _contains(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(_normal(phrase))}(?!\w)", _normal(text)) is not None


def _url(value: str) -> tuple[str, str]:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.netloc not in {"warcraft.wiki.gg", "wowpedia.fandom.com"}
        or parsed.query
        or any(char.isspace() or ord(char) < 32 for char in value)
        or not parsed.path.startswith("/wiki/")
        or not parsed.path.removeprefix("/wiki/")
    ):
        raise ValueError("Candidate destination must be an observed approved wiki article")
    title = unquote(parsed.path.removeprefix("/wiki/")).replace("_", " ")
    return f"{parsed.netloc}/wiki/{title}", parsed._replace(fragment="").geturl()


def _candidate_evidence_ids(candidate: GuideCandidate) -> list[str]:
    return list(
        dict.fromkeys(
            [
                *candidate.identity_evidence_ids,
                *candidate.type_evidence_ids,
                *candidate.local_relation_evidence_ids,
                *candidate.scope.evidence_ids,
                *candidate.qualifier_evidence_ids,
                *candidate.audience_evidence_ids,
                *candidate.required_evidence_ids,
                *(eid for item in candidate.identifiers for eid in item.evidence_ids),
                *(eid for item in candidate.metadata for eid in item.evidence_ids),
            ]
        )
    )


def _literal_values(
    record: dict[str, Any], library: SourceLibrary, groups: Collection[str], parameter: str
) -> list[str]:
    """Read explicit template arguments, never infer a name from a page title."""
    groups = {_normal(group) for group in groups}
    if record.get("field_id") is not None:
        full = (
            getattr(library, "_field_units", {})
            .get(record["document_id"], {})
            .get(record["field_id"], {})
        )
        if (
            record.get("start") == 0
            and record.get("end") == len(full.get("text", ""))
            and _normal(record.get("field_group", "")) in groups
            and _normal(record.get("field_name", "")) == _normal(parameter)
        ):
            return [record["text"].strip()]
        return []
    values = []
    for template in mwparserfromhell.parse(record["text"]).filter_templates():
        if _normal(str(template.name)) not in groups:
            continue
        # Duplicate arguments have ambiguous meaning and are not literal proof.
        arguments = [
            str(item.value).strip()
            for item in template.params
            if _normal(str(item.name)) == _normal(parameter)
        ]
        if len(arguments) == 1:
            values.extend(arguments)
    return values


def _positive_literal_ids(value: str) -> set[int]:
    if not re.fullmatch(r"[0-9]+(?:\s*,\s*[0-9]+)*", value):
        return set()
    return {int(part.strip()) for part in value.split(",") if int(part.strip()) > 0}


def _encoded_observed_link(url: str) -> str:
    """Encode an already observed MediaWiki target; retain the raw href separately."""
    parsed = urlsplit(url)
    if (
        parsed.scheme == "https"
        and parsed.netloc in {"warcraft.wiki.gg", "wowpedia.fandom.com"}
        and parsed.path.startswith("/wiki/")
        and not parsed.query
        and not any(ord(char) < 32 for char in url)
    ):
        # Preserve already-valid transport spelling, including percent escapes
        # and parentheses. Re-encoding those would make a proven destination
        # disagree with an approved literal URI even though the title is equal.
        safe = "/%:@!$&'()*+,;=-._~"
        return parsed._replace(
            path=quote(parsed.path.replace(" ", "_"), safe=safe),
            fragment=quote(parsed.fragment.replace(" ", "_"), safe=safe),
        ).geturl()
    return url


def _links_in_excerpt(library: SourceLibrary, record: dict[str, Any]) -> list[dict[str, Any]]:
    """A page-wide link inventory does not grant unread link/name evidence."""
    links = []
    for link in library.list_links(record["document_id"]):
        destination = link.get("url", link.get("href", ""))
        if not isinstance(destination, str) or not destination:
            # An unresolved observed target is not a link to its source page.
            # urljoin(base, None) would otherwise manufacture that false proof.
            continue
        if (
            link.get("block_index") != record.get("block_index")
            or record.get("block_index") is None
        ):
            continue
        left, right = link.get("start"), link.get("stop")
        if left is not None and right is not None:
            if not record["start"] <= left <= right <= record["end"]:
                continue
        else:
            # Old snapshots lack link offsets; only a complete read block binds
            # those links. Partial name text alone cannot grant its destinations.
            unit = next(
                (
                    unit
                    for unit in library._units[record["document_id"]]
                    if unit.get("block_index") == record["block_index"]
                ),
                None,
            )
            if unit is None or record["start"] != 0 or record["end"] != len(unit["text"]):
                continue
        # Wikitext stores [[Caer Darrow]] as a title containing a space. URL
        # joining alone does not encode that title. This changes transport
        # spelling only, while the original href, label and range remain proof.
        links.append(
            {
                **link,
                "url": _encoded_observed_link(
                    urljoin(record["url"], destination)
                ),
            }
        )
    return links


def _own_character_names(record: dict[str, Any], library: SourceLibrary) -> list[str]:
    """Read own-name declarations from a complete, original lead metadata block.

    A nested/example infobox, a redirect's alternative target, or capture aliases
    are not proof that this article describes the named character.
    """
    cap = getattr(library, "_captures", {}).get(record["document_id"])
    if cap is None or cap.acquisition_format != "revision_wikitext":
        return []
    block = next((item for item in cap.blocks if item.id == record.get("block_id")), None)
    if (
        block is None
        or block.kind != "template"
        or block.section_id is not None
        or record.get("field_id") is not None
        or record.get("start") != 0
        or record.get("end") != len(block.text)
        or record["text"] != block.text
    ):
        return []
    for previous in cap.blocks:
        if previous.id == block.id:
            break
        if previous.text.strip() and (
            previous.kind != "template" or previous.section_id is not None
        ):
            return []  # An unheaded body example is not lead metadata.
    nodes = mwparserfromhell.parse(block.text).nodes
    if any(
        not isinstance(node, (mwparserfromhell.nodes.Template, mwparserfromhell.nodes.Comment))
        and str(node).strip()
        for node in nodes
    ):
        return []
    names = []
    for node in nodes:
        if not isinstance(node, mwparserfromhell.nodes.Template):
            continue
        group = _normal(str(node.name))
        if group in {"npcbox", "infobox npc"}:
            parameter = "name"
        elif group == "redirect":
            parameter = "1"
        else:
            continue
        values = [
            str(item.value).strip() for item in node.params if _normal(str(item.name)) == parameter
        ]
        if len(values) == 1:
            names.extend(values)
    return names


def _observed_destinations(
    candidate: GuideCandidate, records: dict[str, dict[str, Any]], library: SourceLibrary
) -> dict[str, str]:
    destinations = {}
    for eid in candidate.identity_evidence_ids:
        record = records[eid]
        header = library.documents[record["document_id"]]
        if _normal(header["name"]) == _normal(candidate.observed_name) or (
            candidate.kind == "story"
            and any(
                _normal(value) == _normal(candidate.observed_name)
                for value in _literal_values(record, library, {"Questbox"}, "name")
            )
        ) or (
            candidate.kind == "character"
            and any(
                _normal(value) == _normal(candidate.observed_name)
                for value in _own_character_names(record, library)
            )
        ):
            try:
                key, value = _url(header["url"])
            except ValueError:
                pass  # Provider originals establish evidence, not a Wiki destination.
            else:
                destinations[key] = value
        for link in _links_in_excerpt(library, record):
            if _normal(link.get("text", link.get("anchor_text", ""))) != _normal(
                candidate.observed_name
            ):
                continue
            try:
                key, value = _url(urljoin(record["url"], link.get("url", link.get("href", ""))))
            except ValueError:
                continue
            destinations[key] = value
    return destinations


def withheld_public_link_keys(candidate: Any, *, library: SourceLibrary, offered_evidence_ids: Collection[str]) -> set[str]:
    """Keep source identity proof private without turning its article into a public link."""
    from types import SimpleNamespace

    from pipeline.research.guide_models import WITHHELD_PUBLIC_WIKI_URL, CandidateMetadata

    value = candidate.model_dump(mode="json") if hasattr(candidate, "model_dump") else dict(candidate)
    metadata = [CandidateMetadata.model_validate(row) for row in value.get("metadata", [])
                if row["field"] == WITHHELD_PUBLIC_WIKI_URL]
    if not metadata:
        return set()  # Preserve every historical no-marker identity/link choice.
    if len(metadata) != 1:
        raise ValueError("Character repeats its explicit public-link suppression")
    marker = metadata[0]
    required = {*marker.evidence_ids, *value["identity_evidence_ids"]}
    if required - set(offered_evidence_ids):
        raise ValueError("Public-link suppression lacks its delivered original proof")
    observed = set()
    for eid in marker.evidence_ids:
        record = library.record(eid)
        for url in [library.documents[record["document_id"]]["url"],
                    *(link.get("url", "") for link in _links_in_excerpt(library, record))]:
            try:
                observed.add(_url(url)[0])
            except ValueError:
                continue
    key = _url(marker.value)[0]
    if key not in observed:
        raise ValueError("Withheld public article URI was not observed in its cited originals")
    identity = SimpleNamespace(observed_name=value["observed_name"], kind=value.get("kind", "character"),
        identity_evidence_ids=value["identity_evidence_ids"])
    return {key, *_observed_destinations(identity,
        {eid: library.record(eid) for eid in identity.identity_evidence_ids}, library)}


def packet_withheld_public_link_keys(packet: dict, *, library: SourceLibrary,
        offered_evidence_ids: Collection[str]) -> set[str]:
    """Project only explicit candidate publication markers, retaining private originals."""
    blocked = set()
    def visit(value):
        if isinstance(value, dict):
            if "observed_name" in value and "identity_evidence_ids" in value and "metadata" in value:
                blocked.update(withheld_public_link_keys(value, library=library,
                    offered_evidence_ids=offered_evidence_ids))
            else:
                for child in value.values():
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(packet)
    return blocked


def _identifier_observed(
    kind: str, value: int, record: dict[str, Any], library: SourceLibrary
) -> bool:
    text = record["text"]
    # Named original numeric fields and explicit labelled prose are positives;
    # an unlabelled incidental number or old derived quest parser is not.
    if record.get("field_name", "").casefold().replace("_", " ") in {f"{kind} id", kind}:
        if str(value) == text.strip():
            return True
    if re.search(rf"\b{kind}(?:\s*id)?\s*[:=#-]?\s*{value}(?!\d)", text, re.IGNORECASE):
        return True
    groups = {"quest": {"Questbox", "Infobox quest"}, "npc": {"NPCbox", "Infobox NPC"}}
    if kind in groups:
        values = [
            *_literal_values(record, library, groups[kind], "id"),
            *_literal_values(record, library, {"Elinks-" + kind}, "1"),
        ]
        if any(value in _positive_literal_ids(item) for item in values):
            return True
    for link in _links_in_excerpt(library, record):
        href = link.get("url", link.get("href", ""))
        parsed = urlsplit(urljoin(record["url"], href))
        if parsed.netloc in {"www.wowhead.com", "wowhead.com"} and re.search(
            rf"(?:^|/){kind}={value}(?:/|$)", parsed.path
        ):
            return True
    return False


def _finalize_inventory(
    payload: GuideResearchPayload,
    *,
    library: SourceLibrary,
    subject_page_id: str,
    depiction_key: str,
    offered_evidence_ids: Collection[str],
    offered_documents: Collection[str],
    applicable_representation_refs: Collection[str],
    rejected_scope_evidence_ids: Collection[str] = (),
) -> GuideCandidateInventory:
    """Retain supported candidates and explicit gaps; never call ``read``/HTTP.

    The host's evidence/document allowlists must be the ones delivered before the
    terminal submission, even if acquisition has now closed. All entries remain
    provisional until independent source, coverage and timeline review.
    """
    payload = GuideResearchPayload.model_validate(payload.model_dump(mode="json"))
    offered = set(offered_evidence_ids)
    documents = set(offered_documents)
    rejected = set(rejected_scope_evidence_ids)
    allowed_sections = (
        {"history", "landmarks", "story_invitations"}
        if subject_page_id.startswith("zone-")
        else {"history", "characters"}
    )
    all_ids = list(
        dict.fromkeys(
            [
                *(
                    eid
                    for candidate in payload.candidates
                    for eid in _candidate_evidence_ids(candidate)
                ),
                *(eid for coverage in payload.coverage for eid in coverage.evidence_ids),
            ]
        )
    )
    records: dict[str, dict[str, Any]] = {}
    for eid in all_ids:
        if eid not in offered:
            raise _CandidateProblem(
                "", f"Evidence was not delivered to this research role: {eid}", evidence_id=eid
            )
        try:
            record = library.record(eid)
        except ValueError as error:
            raise _CandidateProblem(
                "", f"Evidence handle is unavailable: {eid}", evidence_id=eid
            ) from error
        if record["document_id"] not in documents:
            raise _CandidateProblem(
                "", "Evidence document was not delivered to this research role", evidence_id=eid
            )
        pointer = record.get("pointer")
        if (
            record.get("pointer_status") != "resolved"
            or not isinstance(pointer, SourcePointer)
            or record.get("source_provenance") == "legacy_derived_parser_observation"
        ):
            raise _CandidateProblem(
                "",
                "Candidates require resolved original source evidence, not derived/context-only observations",
                evidence_id=eid,
            )
        if library.resolve(pointer, document_id=record["document_id"])["text"] != record["text"]:
            raise _CandidateProblem(
                "", "Candidate evidence no longer resolves to its original excerpt", evidence_id=eid
            )
        records[eid] = record

    def proofs(eids: Collection[str]) -> list[CandidateEvidence]:
        return [
            CandidateEvidence(
                evidence_id=eid,
                source_ref=records[eid]["pointer"],
                document_id=records[eid]["document_id"],
            )
            for eid in dict.fromkeys(eids)
        ]

    finalized = []
    canonical_keys: set[str] = set()
    names: dict[str, list[tuple[bool, str | None]]] = {}
    for candidate in payload.candidates:
        scope = candidate.scope
        if scope.depiction_key != depiction_key or set(scope.representation_refs) - set(
            applicable_representation_refs
        ):
            raise _CandidateProblem(
                "scope", "Candidate scope differs from the host-selected depiction/representation"
            )
        if rejected.intersection(_candidate_evidence_ids(candidate)):
            raise _CandidateProblem(
                "scope/evidence_ids",
                "Candidate uses evidence rejected for the selected source scope",
            )
        if (
            subject_page_id.startswith("zone-")
            and candidate.kind == "character"
            or subject_page_id.startswith("instance-")
            and candidate.kind in {"landmark", "instance", "story"}
        ):
            raise _CandidateProblem("kind", "Candidate kind is not a section of this guide type")
        if not any(
            _contains(records[eid]["text"], candidate.observed_name)
            for eid in candidate.identity_evidence_ids
        ):
            raise _CandidateProblem(
                "observed_name", "Candidate name has not been read in original identity evidence"
            )
        subject_names = {
            header["name"]
            for header in library.documents.values()
            if header.get("page_id") == subject_page_id and header.get("source_role") == "primary"
        }
        if not any(
            library.documents[records[eid]["document_id"]].get("page_id") == subject_page_id
            or any(_contains(records[eid]["text"], name) for name in subject_names)
            for eid in candidate.local_relation_evidence_ids
        ):
            raise _CandidateProblem(
                "local_relation_evidence_ids",
                "Local relationship evidence does not identify this guide's subject",
            )
        if candidate.identity_qualifier is not None and not any(
            _normal(candidate.identity_qualifier) in _normal(records[eid]["text"])
            for eid in candidate.qualifier_evidence_ids
        ):
            alternatives = [
                value
                for eid in candidate.qualifier_evidence_ids
                for value in _literal_values(
                    records[eid], library, {"Questbox", "NPCbox", "Infobox NPC"}, "faction"
                )
            ]
            excerpts = [records[eid]["text"][:180] for eid in candidate.qualifier_evidence_ids]
            raise _CandidateProblem(
                "identity_qualifier",
                "Identity qualifier is not present in its original evidence: "
                f"submitted={candidate.identity_qualifier!r}; observed literal faction values={sorted(set(alternatives))}; "
                f"cited evidence={candidate.qualifier_evidence_ids}; excerpt context={excerpts}",
            )
        for identifier_index, identifier in enumerate(candidate.identifiers):
            if not any(
                _identifier_observed(identifier.kind, identifier.value, records[eid], library)
                for eid in identifier.evidence_ids
            ):
                raise _CandidateProblem(
                    f"identifiers/{identifier_index}/value",
                    "NPC/quest identity was not observed in the cited original fields/links: "
                    f"{identifier.kind}={identifier.value}; cited evidence={identifier.evidence_ids}",
                )
        observed = _observed_destinations(candidate, records, library)
        observed_url = None
        if candidate.wiki_url is not None:
            try:
                identity_key, _ = _url(candidate.wiki_url)
            except ValueError as error:
                raise _CandidateProblem("wiki_url", str(error)) from error
            if identity_key not in observed:
                raise _CandidateProblem(
                    "wiki_url",
                    "Wiki destination was not observed for this name in its read identity evidence: "
                    f"submitted={candidate.wiki_url}; observed destinations={sorted(observed.values())}; cited evidence={candidate.identity_evidence_ids}",
                )
            observed_url = observed[identity_key]
        elif len(observed) == 1:
            identity_key, observed_url = next(iter(observed.items()))
        elif len(observed) > 1:
            raise _CandidateProblem(
                "wiki_url",
                "Same-name article identity is ambiguous; cite an observed destination or a narrower source",
            )
        elif candidate.identifiers:
            identity_key = "identifier:" + ",".join(
                f"{item.kind}:{item.value}"
                for item in sorted(candidate.identifiers, key=lambda item: (item.kind, item.value))
            )
        else:
            identity_refs = [
                records[eid]["pointer"].model_dump(mode="json")
                for eid in candidate.identity_evidence_ids
            ]
            identity_key = "scoped:" + digest(
                {
                    "subject": subject_page_id,
                    "depiction": depiction_key,
                    "name": _normal(candidate.observed_name),
                    "qualifier": candidate.identity_qualifier,
                    "source_refs": sorted(
                        identity_refs, key=lambda item: (item["source_id"], item["locator"])
                    ),
                }
            )
        name_key = _normal(candidate.observed_name)
        unqualified = observed_url is None and not candidate.identifiers
        prior = names.setdefault(name_key, [])
        if any(
            (unqualified or was_unqualified)
            and (not candidate.identity_qualifier or candidate.identity_qualifier == qualifier)
            for was_unqualified, qualifier in prior
        ):
            raise ValueError(
                "Same-name candidates need observed disambiguating identity or distinct sourced qualifiers"
            )
        prior.append((unqualified, candidate.identity_qualifier))
        if identity_key in canonical_keys:
            raise ValueError(
                "Duplicate canonical candidate identity; consolidate its proofs rather than dropping an entry"
            )
        canonical_keys.add(identity_key)
        prefix = "instance" if candidate.kind == "instance" else candidate.kind
        entry_id = f"{prefix}-{sha256(identity_key.encode()).hexdigest()[:24]}"
        finalized.append(
            FinalizedCandidate(
                id=entry_id,
                identity_key=identity_key,
                proposal=candidate,
                observed_wiki_url=observed_url,
                source_evidence=proofs(_candidate_evidence_ids(candidate)),
            )
        )
    ids_by_key = {item.proposal.key: item.id for item in finalized}
    coverage_records = []
    for item in payload.coverage:
        if item.section not in allowed_sections:
            raise ValueError("Research coverage names a removed or inapplicable section")
        if rejected.intersection(item.evidence_ids):
            raise ValueError("Coverage uses evidence rejected for the selected scope")
        coverage_records.append(
            FinalizedCoverage(
                proposal=item,
                candidate_ids=[ids_by_key[key] for key in item.candidate_keys],
                source_evidence=proofs(item.evidence_ids),
            )
        )
    return GuideCandidateInventory(
        subject_page_id=subject_page_id,
        depiction_key=depiction_key,
        candidates=finalized,
        coverage=coverage_records,
    )


def _value_paths(value: Any, expected: str, path: str = "") -> list[str]:
    if isinstance(value, dict):
        return [
            found
            for key, item in value.items()
            for found in _value_paths(item, expected, path + "/" + key)
        ]
    if isinstance(value, list):
        return [
            found
            for index, item in enumerate(value)
            for found in _value_paths(item, expected, path + "/" + str(index))
        ]
    return [path.lstrip("/")] if value == expected else []


def finalize_inventory(
    payload: GuideResearchPayload,
    *,
    library: SourceLibrary,
    subject_page_id: str,
    depiction_key: str,
    offered_evidence_ids: Collection[str],
    offered_documents: Collection[str],
    applicable_representation_refs: Collection[str],
    rejected_scope_evidence_ids: Collection[str] = (),
) -> GuideCandidateInventory:
    """Validate every candidate before returning one complete, original-backed inventory.

    Candidate-local failures identify all rejected keys in one response, so a
    bounded repair can preserve the valid research instead of resubmitting it.
    Coverage errors remain errors; this never silently omits invalid entries.
    """
    payload = GuideResearchPayload.model_validate(payload.model_dump(mode="json"))
    allowed_sections = (
        {"history", "landmarks", "story_invitations"}
        if subject_page_id.startswith("zone-")
        else {"history", "characters"}
    )
    invalid_sections = [
        f"/coverage/{index}/section={item.section!r}"
        for index, item in enumerate(payload.coverage)
        if item.section not in allowed_sections
    ]
    if invalid_sections:
        # Candidate-only recovery freezes coverage. Report page-wide errors
        # before selecting that narrower correction path, never after it.
        raise ValueError(
            "Research coverage names a removed or inapplicable section: "
            + "; ".join(invalid_sections)
            + f"; allowed sections={sorted(allowed_sections)}"
        )
    options: dict[str, Any] = dict(
        library=library,
        subject_page_id=subject_page_id,
        depiction_key=depiction_key,
        offered_evidence_ids=offered_evidence_ids,
        offered_documents=offered_documents,
        applicable_representation_refs=applicable_representation_refs,
        rejected_scope_evidence_ids=rejected_scope_evidence_ids,
    )
    issues: list[dict[str, Any]] = []
    seen_issues: set[tuple[int, str, str]] = set()
    valid: list[tuple[int, FinalizedCandidate]] = []

    def issue(index: int, path: str, message: str) -> None:
        if (index, path, message) in seen_issues:
            return
        seen_issues.add((index, path, message))
        issues.append(
            dict(
                candidate_key=payload.candidates[index].key,
                index=index,
                path=f"/candidates/{index}" + ("/" + path if path else ""),
                message=message,
            )
        )

    for index, candidate in enumerate(payload.candidates):
        try:
            result = _finalize_inventory(
                payload.model_copy(update={"candidates": [candidate], "coverage": []}), **options
            )
            valid.append((index, result.candidates[0]))
        except ValueError as error:
            paths = [error.path] if isinstance(error, _CandidateProblem) else [""]
            if isinstance(error, _CandidateProblem) and error.evidence_id:
                paths = _value_paths(candidate.model_dump(mode="json"), error.evidence_id) or paths
            for path in paths:
                issue(index, path, str(error))

    canonical: dict[str, list[int]] = {}
    names: dict[str, list[tuple[int, bool, str | None]]] = {}
    for index, entry in valid:
        candidate = entry.proposal
        canonical.setdefault(entry.identity_key, []).append(index)
        unqualified = entry.observed_wiki_url is None and not candidate.identifiers
        prior = names.setdefault(_normal(candidate.observed_name), [])
        for previous_index, was_unqualified, qualifier in prior:
            if (unqualified or was_unqualified) and (
                not candidate.identity_qualifier or candidate.identity_qualifier == qualifier
            ):
                for participant in (previous_index, index):
                    issue(
                        participant,
                        "identity_qualifier",
                        "Same-name candidates need observed disambiguating identity or distinct sourced qualifiers",
                    )
        prior.append((index, unqualified, candidate.identity_qualifier))
    for participants in canonical.values():
        if len(participants) > 1:
            for index in participants:
                issue(
                    index,
                    "identity_evidence_ids",
                    "Duplicate canonical candidate identity; consolidate its proofs rather than dropping an entry",
                )
    if issues:
        raise CandidateValidationError(
            sorted(issues, key=lambda item: (item["index"], item["path"]))
        )
    return _finalize_inventory(payload, **options)
