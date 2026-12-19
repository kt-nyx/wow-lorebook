"""Restrict review output identifiers to this role and exact visible view.

The native schema limits which identifiers a model can return. Existing host
validation still decides whether quotations, findings and judgments make sense;
this helper never rewrites an answer or changes its verdict.
"""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel

from pipeline.evaluation.models import CaseRecord, ViewSnapshot
from pipeline.evaluation.native_wire import build_native_wire_schema
from pipeline.evaluation.quote_catalog import CitationCatalog, CitationRole, build_citation_catalog
from pipeline.evaluation.rubric import ROLE_MODELS, applicable_criteria, visible_fields
from pipeline.research.models import schema_for_model


def build_response_schema(
    role: str, case: CaseRecord, view: ViewSnapshot | None = None,
    *, citations: CitationCatalog | None = None,
) -> dict[str, Any]:
    """Return the explicit native-wire schema with host-accepted identifiers.

    Blind pairs retain their existing schema. The other roles select immutable
    citations under explicit native-wire versions. Text assessment
    roles require their exact case view; findings may target its authored fields,
    ``/markdown`` or ``guide`` under the existing host rules. Only authored field
    IDs can appear in source field assessments. Duplicated ownership/summary
    fields use the versioned native-wire contract; canonical result models stay
    unchanged. An empty authored inventory leaves
    that ID enum empty, so no fabricated field assessment can be emitted.
    """
    if role not in ROLE_MODELS:
        raise ValueError("Unknown review role")
    schema = schema_for_model(cast(type[BaseModel], ROLE_MODELS[role]))
    if role == "pairwise":
        return schema
    expected = build_citation_catalog(cast(CitationRole, role), case, view)
    if citations is None:
        citations = expected
    elif citations.role != role or citations.digest != expected.digest:
        raise ValueError("Citation catalog differs from the role/view inputs")
    if role == "source_intent":
        return build_native_wire_schema(role, schema, citations=citations)
    if view is None or view not in case.views or case.completion.manuscript != "present":
        raise ValueError("Role schema requires a present manuscript and exact case view")
    fields = visible_fields(view)
    criteria = list(applicable_criteria(case, role))
    definitions = schema["$defs"]
    definitions["CriterionJudgment"]["properties"]["criterion"]["enum"] = criteria
    definitions["Finding"]["properties"]["criterion"]["enum"] = list(criteria)
    definitions["Finding"]["properties"]["target"]["enum"] = sorted({*fields, "/markdown", "guide"})
    if role == "source_assessor":
        definitions["FieldAssessment"]["properties"]["field_id"]["enum"] = sorted(fields)
    return build_native_wire_schema(role, schema, citations=citations)
