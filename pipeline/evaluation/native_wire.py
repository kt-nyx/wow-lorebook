"""Versioned replies select exact saved proof and omit duplicate bookkeeping.

Models choose offered citation IDs; the host copies their immutable text without
normalizing or repairing a quotation. Models still choose each finding's
criterion. After the exact native schema accepts the response, the host copies
that ownership into the canonical
criterion lists and collects each field's existing assertion proof. Grades,
findings and substantive question references are never changed. Historical
canonical responses are not accepted as this new wire shape.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from pipeline.evaluation.quote_catalog import CitationCatalog

NATIVE_WIRE_VERSIONS = {
    "source_intent": "source_intent_native_wire.v1",
    "newcomer": "newcomer_native_wire.v2",
    "source_assessor": "source_assessment_native_wire.v2",
}
_CANONICAL_VERSIONS = {
    "source_intent": "source_intent.v1",
    "newcomer": "newcomer_assessment.v1",
    "source_assessor": "source_assessment.v1",
}
_UNCHANGED_ROLES = {"pairwise"}


def build_native_wire_schema(role: str, canonical_schema: dict[str, Any], *,
                             citations: CitationCatalog | None = None) -> dict[str, Any]:
    """Copy an owning schema and remove only redundant model bookkeeping."""
    schema = deepcopy(canonical_schema)
    if role in _UNCHANGED_ROLES:
        return schema
    if role not in NATIVE_WIRE_VERSIONS:
        raise ValueError("Unknown native review role")
    if citations is None or citations.role != role:
        raise ValueError("Native schema requires its role-local citation catalog")
    version = schema["properties"]["schema_version"]
    if version.get("const") != _CANONICAL_VERSIONS[role]:
        raise ValueError("Native schema requires its original canonical role version")
    schema["$defs"]["Warrant"] = {
        "type": "object", "properties": {"citation_id": {
            "type": "string", "enum": [entry.citation_id for entry in citations.entries],
        }}, "required": ["citation_id"], "additionalProperties": False,
    }
    if role != "source_intent":
        criterion = schema["$defs"]["CriterionJudgment"]
        del criterion["properties"]["finding_ids"]
        criterion["required"].remove("finding_ids")
    if role == "source_assessor":
        field = schema["$defs"]["FieldAssessment"]
        additional = field["properties"].pop("warrants")
        additional.pop("minItems", None)
        field["properties"]["additional_warrants"] = additional
        field["required"] = ["additional_warrants" if key == "warrants" else key for key in field["required"]]
    version["const"] = NATIVE_WIRE_VERSIONS[role]
    return schema


def decode_native_response(role: str, raw: dict[str, Any], *,
                           citations: CitationCatalog | None = None) -> dict[str, Any]:
    """Expand an already schema-checked response into an independent canonical copy.

    The existing transport validates the actual wire schema before this boundary;
    canonical role validation must still run afterward. Explicit version and
    forbidden-field checks prevent accidental reinterpretation of old responses.
    In particular, importance-question finding references remain model supplied.
    """
    if role in _UNCHANGED_ROLES:
        return deepcopy(raw)
    if role not in NATIVE_WIRE_VERSIONS:
        raise ValueError("Unknown native review role")
    if not isinstance(raw, dict) or raw.get("schema_version") != NATIVE_WIRE_VERSIONS[role]:
        raise ValueError("Native response has a different wire version")
    if citations is None or citations.role != role:
        raise ValueError("Native response requires its role-local citation catalog")

    def expand(value: Any) -> Any:
        if isinstance(value, list):
            return [expand(item) for item in value]
        if isinstance(value, dict):
            if "citation_id" in value:
                if set(value) != {"citation_id"}:
                    raise ValueError("Native citation selection contains forbidden fields")
                return citations.resolve(value["citation_id"]).model_dump(mode="json")
            if {"kind", "ref_id", "quote"}.issubset(value):
                raise ValueError("Native literal warrants are forbidden; select an offered citation ID")
            return {key: expand(item) for key, item in value.items()}
        return deepcopy(value)

    canonical = expand(raw)
    canonical["schema_version"] = _CANONICAL_VERSIONS[role]
    if role == "source_intent":
        return dict(canonical)
    criteria, findings = raw.get("criteria"), raw.get("findings")
    if (not isinstance(criteria, list) or not isinstance(findings, list)
            or any(not isinstance(item, dict) or not isinstance(item.get("criterion"), str) for item in criteria)
            or any(not isinstance(item, dict) or not isinstance(item.get("criterion"), str)
                   or not isinstance(item.get("id"), str) for item in findings)):
        raise ValueError("Native criterion and finding shapes are invalid")
    if any("finding_ids" in item for item in criteria):
        raise ValueError("Native criterion finding_ids are forbidden")
    if role == "source_assessor":
        fields = raw.get("fields")
        if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
            raise ValueError("Native source field shapes are invalid")
        if any("warrants" in field for field in fields):
            raise ValueError("Native aggregate field warrants are forbidden")
        if any(not isinstance(field.get("additional_warrants"), list)
               or not isinstance(field.get("assertions"), list)
               or any(not isinstance(assertion, dict) or not isinstance(assertion.get("warrants"), list)
                      for assertion in field["assertions"]) for field in fields):
            raise ValueError("Native field and assertion warrant shapes are invalid")
    for judgment in canonical["criteria"]:
        judgment["finding_ids"] = [finding["id"] for finding in canonical["findings"]
                                   if finding["criterion"] == judgment["criterion"]]
    if role == "source_assessor":
        for field in canonical["fields"]:
            existing = field.pop("additional_warrants")
            existing.extend(warrant for assertion in field["assertions"] for warrant in assertion["warrants"])
            combined: list[Any] = []
            seen: set[tuple[str, str, str]] = set()
            for warrant in existing:
                # Exact duplicate proof is bookkeeping. Malformed objects must
                # remain present for canonical validation rather than disappear
                # because they happen to resemble another warrant.
                if (isinstance(warrant, dict) and set(warrant) == {"kind", "ref_id", "quote"}
                        and all(isinstance(warrant[key], str) for key in ("kind", "ref_id", "quote"))):
                    key = (warrant["kind"], warrant["ref_id"], warrant["quote"])
                    if key in seen:
                        continue
                    seen.add(key)
                combined.append(warrant)
            field["warrants"] = combined
    return dict(canonical)
