"""Reserved classification values fail while the original terminal can repair them."""

import pytest
from pydantic import ValidationError
from test_guide_inventory import brief

from pipeline.research.guide_entries import EntrySourcePayload
from pipeline.research.guide_models import CandidateMetadata, GuideResearchPayload


@pytest.mark.parametrize("field", ["instance-type", "instance-kind", "instance_type", "instance_kind", " Instance_Type "])
@pytest.mark.parametrize("value,expected", [("Dungeon", "dungeon"), (" RAID ", "raid")])
def test_reserved_metadata_normalizes_only_recognized_field_aliases_and_exact_values(field, value, expected):
    metadata = CandidateMetadata(field=field, value=value, evidence_ids=["ev-original"])
    assert metadata.field == field.strip().casefold().replace("_", "-")
    assert metadata.value == expected
    assert metadata.evidence_ids == ["ev-original"]


@pytest.mark.parametrize("value", ["Dungeon; required child guide instance-library.", "Academy", "dungeon and raid", "former raid"])
@pytest.mark.parametrize("field", ["instance-type", "instance_kind"])
def test_reserved_metadata_rejects_annotations_physical_types_or_ambiguous_values(field, value):
    with pytest.raises(ValidationError, match="exactly dungeon or raid"):
        CandidateMetadata(field=field, value=value, evidence_ids=["ev-original"])


def test_nonreserved_metadata_preserves_freeform_value_and_existing_key_contract():
    metadata = CandidateMetadata(field="site-purpose", value=" An academy; required by the local account. ", evidence_ids=["ev-original"])
    assert metadata.value == " An academy; required by the local account. "
    with pytest.raises(ValidationError):
        CandidateMetadata(field=" Site_Purpose ", value="An academy", evidence_ids=["ev-original"])


@pytest.mark.parametrize("phase", ["initial", "supplement"])
def test_initial_and_supplement_candidate_parsing_rejects_annotated_reserved_metadata(phase):
    candidate = dict(key="library", kind="instance", observed_name="The Library", identity_evidence_ids=["ev-original"],
        type_description="Academy", type_evidence_ids=["ev-original"], local_relation="An academy in the valley",
        local_relation_evidence_ids=["ev-original"], scope=dict(depiction_key="opening", representation_refs=["selected"],
            applicability="current", evidence_ids=["ev-original"], qualification=None),
        metadata=[dict(field="instance-type", value="Dungeon; required child guide instance-library.", evidence_ids=["ev-original"])])
    if phase == "initial":
        model, payload = GuideResearchPayload, dict(brief=brief().model_dump(mode="json"), candidates=[candidate], coverage=[])
    else:
        model, payload = EntrySourcePayload, dict(candidates=[candidate], coverage_evidence_ids=[], questions=[], research_notes=[])
    with pytest.raises(ValidationError, match="exactly dungeon or raid"):
        model.model_validate(payload)
    candidate["metadata"][0]["value"] = "Dungeon"
    assert model.model_validate(payload).candidates[0].metadata[0].value == "dungeon"


def test_reserved_metadata_schema_documents_value_restriction():
    schema = CandidateMetadata.model_json_schema()
    assert "dungeon or raid" in schema["properties"]["value"]["description"]
