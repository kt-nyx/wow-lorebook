"""Explicit owner-requested prose edits over an authenticated existing guide.

An owner may request a small clarity or precision edit without claiming that a
native source reviewer called it material. Requests grant editing scope only;
qualified original passages and the normal fresh reviews retain factual authority.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionModel,
    Text,
    verify_artifact_binding,
)
from pipeline.research.runtime import canonical_bytes


class OwnerProseFieldRequest(CorrectionModel):
    key: Text
    field_paths: tuple[Text, ...] = Field(min_length=1)
    instruction: Text
    evidence_ids: tuple[Text, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct_existing_targets(self) -> Self:
        if (len(set(self.field_paths)) != len(self.field_paths)
                or len(set(self.evidence_ids)) != len(self.evidence_ids)):
            raise ValueError("Owner prose request repeats a field or original evidence ID")
        return self


class OwnerProseRequest(CorrectionModel):
    schema_version: Literal["guide_owner_prose_request.v1"] = "guide_owner_prose_request.v1"
    page_id: Text
    parent_page_sha256: SHA256
    user_instruction: Text
    requests: tuple[OwnerProseFieldRequest, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unambiguous_requests(self) -> Self:
        keys = [row.key for row in self.requests]
        paths = [path for row in self.requests for path in row.field_paths]
        if len(set(keys)) != len(keys) or len(set(paths)) != len(paths):
            raise ValueError("Owner prose request repeats a request key or field scope")
        return self

    @property
    def body_fields(self) -> frozenset[str]:
        return frozenset(path for row in self.requests for path in row.field_paths)

    @property
    def evidence_ids(self) -> frozenset[str]:
        return frozenset(eid for row in self.requests for eid in row.evidence_ids)


def owner_prose_scope(request: Any) -> Any | None:
    """Recognize only the new typed scope, never a similar caller dictionary."""
    from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV8

    if not isinstance(request, GuideCorrectionRequestV8) or request.kind != "owner_prose_return":
        return None
    from pipeline.research.guide_correction_contracts import OwnerProseReturnScope

    return request.work_scope if isinstance(request.work_scope, OwnerProseReturnScope) else None


def validate_owner_prose_targets(record: OwnerProseRequest, *, page_id: str,
        page_sha256: str, body_fields: Collection[str], editable_fields: Collection[str]) -> None:
    """Bind owner intent to exact existing non-caption prose, without new metadata."""
    fields = set(editable_fields) - {"/at_a_glance/text"}
    if (record.page_id != page_id or record.parent_page_sha256 != page_sha256
            or record.body_fields != frozenset(body_fields)
            or not record.body_fields or record.body_fields - fields):
        raise ValueError("Owner prose request changed its existing guide, fields or caption boundary")


def owner_prose_component_source(authoring: Any, roots: Mapping[str, Path]) -> Any:
    """Resolve real components behind an already-qualified current manuscript.

    A metadata derivation has no body/caption producer of its own. Its verified
    protected recipe explicitly names the earlier authoring inventory. Follow
    only that link, retaining the CURRENT manuscript as the writing baseline;
    the returned body's binding describes a source component, not today's page.
    """
    from pipeline.research.guide_authoring import BoundAuthorProse
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV1,
        GuideAuthoringArtifactsV2,
        HostDerivationProducerV1,
        read_model,
    )
    from pipeline.research.guide_caption import PreparedCaption
    from pipeline.research.guide_owner_inputs import (
        ProtectedAuthoringRecipeV2,
        parse_protected_authoring_recipe,
    )

    if not isinstance(authoring, GuideAuthoringArtifactsV1):
        raise ValueError("Owner prose requires its qualified current authoring inventory")
    current = authoring
    seen = set()
    while not isinstance(current, GuideAuthoringArtifactsV2):
        producer = current.producer
        if (not isinstance(producer, HostDerivationProducerV1) or current.predecessor is None
                or producer.predecessors != [current.predecessor]):
            raise ValueError("Owner prose has no unambiguous protected independent component source")
        reference = current.predecessor
        identity = (reference.root_id, reference.path, reference.raw_sha256, reference.json_member)
        if identity in seen:
            raise ValueError("Owner prose component ancestry contains a cycle")
        seen.add(identity)
        recipe = parse_protected_authoring_recipe(verify_artifact_binding(reference, roots).value)
        if not isinstance(recipe, ProtectedAuthoringRecipeV2):
            raise ValueError("Owner prose predecessor does not explicitly name its authoring inventory")
        current = read_model(recipe.authoring_output, roots, GuideAuthoringArtifactsV1)
        if (current.page_id, current.depiction_key) != (authoring.page_id, authoring.depiction_key):
            raise ValueError("Owner prose component source belongs to another page or depiction")
    # Retaining an independent caption is permitted only when it still is the
    # accepted caption of the current derived page, never an ancestor substitute.
    prior = read_model(authoring.bound_prose, roots, BoundAuthorProse)
    caption = read_model(current.producer.prepared_caption, roots, PreparedCaption)
    if caption.result.text != prior.draft.page.at_a_glance.text:
        raise ValueError("Owner prose component source would replace the current accepted caption")
    verify_artifact_binding(current.producer.prepared_body, roots)
    return current


def load_owner_prose_request(scope: Any, *, roots: Mapping[str, Path], prior_draft: Any,
        prepared_draft: Any, library: Any, offered_evidence_ids: Collection[str]) -> OwnerProseRequest:
    """Verify exact scope bytes and positive original delivery before writing/reopening."""
    from pipeline.contracts.guide_v2 import InstanceGuideV2
    from pipeline.research.guide_authoring import _evidence
    from pipeline.research.guide_prose_repair import editable_prose_fields

    if scope.owner_request.json_member is not None or scope.owner_request.canonical_payload_sha256 is None:
        raise ValueError("Owner prose request requires a whole typed request artifact")
    record = OwnerProseRequest.model_validate_json(canonical_bytes(
        verify_artifact_binding(scope.owner_request, roots).value))
    page_id = getattr(prior_draft.page, "zone_id", None) or prior_draft.page.instance_id
    validate_owner_prose_targets(record, page_id=page_id,
        page_sha256=prepared_draft.page_sha256, body_fields=scope.body_fields,
        editable_fields=editable_prose_fields(prior_draft))
    if verify_artifact_binding(scope.prepared_draft, roots).value != prepared_draft.model_dump(mode="json"):
        raise ValueError("Owner prose request changed its authenticated prior display")
    _evidence(library, record.evidence_ids, offered_evidence_ids)
    if isinstance(prior_draft.page, InstanceGuideV2):
        for index, character in enumerate(prior_draft.page.characters):
            if character.disclosure.identity_is_spoiler or character.disclosure.presence_is_spoiler:
                continue
            pair = {f"/characters/{index}/{variant}/description/text" for variant in ("default", "revealed")}
            if pair & record.body_fields and not pair <= record.body_fields:
                raise ValueError("A known character prose edit must retain its identical default/revealed descriptions")
    return record


def owner_prose_correction_checkpoint(inputs: Any, scope: Any, *,
        roots: Mapping[str, Path] | None = None) -> tuple[Any, Any, OwnerProseRequest]:
    """Reuse the normal verified manuscript factory, without inventing source findings."""
    from pipeline.research.guide_authoring_artifacts import GuideAuthoringArtifactsV1
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_owner_inputs import qualified_loaded_review_inputs

    if _Root(inputs.parent_manifest.root_id, inputs.parent_root).read("runtime-state.json")[0].get("state") not in {
            "complete", "incomplete", "preview_ready", "superseded"}:
        raise ValueError("Owner prose return requires a terminal saved parent")
    prior = inputs.authoring_artifacts
    if (not isinstance(prior, GuideAuthoringArtifactsV1) or inputs.authoring_reference != scope.authoring
            or prior.prepared_plan != scope.prepared_plan):
        raise ValueError("Owner prose return changed its retained authoring, plan or body producer")
    checkpoint = qualified_loaded_review_inputs(inputs)
    source = owner_prose_component_source(prior, roots or inputs.artifact_roots)
    if source.producer.prepared_body != scope.prepared_body:
        raise ValueError("Owner prose return changed its real accepted body component source")
    record = load_owner_prose_request(scope, roots=roots or inputs.artifact_roots,
        prior_draft=checkpoint.raw_author_payload, prepared_draft=checkpoint.prepared_draft,
        library=inputs.library, offered_evidence_ids=checkpoint.owner_inputs.authorized_original_ids)
    return scope, checkpoint, record


def owner_prose_writer_packet(record: OwnerProseRequest) -> dict[str, Any]:
    """Separate the owner's correction request from native facts and old verdicts."""
    return {"schema_version": "guide_owner_prose_assignment.v1", "factual_authority": False,
        "owner_request": record.model_dump(mode="json"),
        "instruction": "Apply only these exact owner-requested prose edits. They are not new facts or a "
            "source-review verdict. Verify the wording against the supplied originals; preserve "
            "every untouched field, original proof, effective link and local spoiler boundary."}
