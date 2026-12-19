"""Component native packets retain explicit page ownership on cold import."""
from types import SimpleNamespace

import pytest

from pipeline.research.guide_correction_inputs import ParentInputProblem, _page_owns_phase


@pytest.mark.parametrize("schema", ["CaptionResult.v1", "PublicSelectionProposal.v1", "PublicSelectionAssessment.v1"])
@pytest.mark.parametrize("conflict", [None, "peer", "header", "missing"])
def test_component_subject_requires_its_schema_specific_owner_and_header(schema, conflict):
    packet = {"page_id": "zone-example"} if schema == "CaptionResult.v1" else {"envelope": {"page_id": "zone-example"}}
    if conflict == "peer":
        packet["subject"] = {"id": "zone-other"}
    if conflict == "missing":
        packet = {}
    phase = SimpleNamespace(packet=packet, artifact={"header": {
        "schema_version": schema, "subject_id": "zone-other" if conflict == "header" else "zone-example"}})
    if conflict:
        with pytest.raises(ParentInputProblem, match="subject_mismatch"):
            _page_owns_phase(phase, "zone-example")
    else:
        assert _page_owns_phase(phase, "zone-example")
        assert not _page_owns_phase(phase, "zone-other")
