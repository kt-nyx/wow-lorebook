"""The actual Codex cast action keeps referenced candidate schemas strict-compatible."""

from pipeline.ai.codex_research_client import action_schema
from pipeline.research.guide_cast import CastResearchPayload
from pipeline.research.models import schema_for_model


def test_emitted_cast_candidate_reference_has_no_description_sibling():
    terminal = "submit_cast_research"
    schema = action_schema({"tools": [{"type": "function", "name": terminal, "strict": True,
        "parameters": schema_for_model(CastResearchPayload)}],
        "tool_choice": {"type": "function", "name": terminal}})
    candidate = schema["$defs"]["action0_CastActorProposal"]["properties"]["candidate"]
    assert set(candidate) == {"$ref"}
    target = candidate["$ref"].removeprefix("#/$defs/")
    assert "observed_name" in schema["$defs"][target]["properties"]
