"""Host section purposes reach both planning and cold writing without changing proof."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from pipeline.research.guide_authoring import plan_phase, write_phase
from tests.test_guide_authoring import plain_page, plan_for, sources


@pytest.mark.parametrize(
    ("kind", "field", "actor_context"),
    [
        ("zone", "/currently/text", "/currently/text"),
        ("instance", "/overview/text", "/characters"),
    ],
)
def test_host_summary_purpose_reaches_planner_and_cold_writer(
    tmp_path, kind, field, actor_context
):
    library, units = sources(tmp_path)
    selection, prepared, _ = plan_for(plain_page(kind), library, units)
    packet = {
        "source_records": units,
        "writer_context": {"current_questions": []},
        # A caller cannot replace the host's page-kind placement.
        "summary_field_assignment": {"field_path": "/wrong", "factual_authority": True},
    }
    original = deepcopy(packet)
    calls = []
    run = SimpleNamespace(
        library=library,
        save=lambda *args: None,
        phase=lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    plan_phase(
        run, selection=selection, depiction_key="opening", packet=packet, max_turns=1
    )
    write_phase(
        run, selection=selection, prepared_plan=prepared,
        packet=packet, max_turns=1, name="guide-draft-0"
    )
    assert len(calls) == 2
    for args, _ in calls:
        delivered = args[5]
        assignment = delivered["summary_field_assignment"]
        assert assignment["field_path"] == field
        assert assignment["present_actor_context"] == actor_context
        assert assignment["factual_authority"] is False
        assert isinstance(assignment["purpose"], str) and assignment["purpose"].strip()
        assert delivered["source_records"] == original["source_records"]
        assert delivered["guide_selection"] == selection.model_dump(mode="json")
    assert packet == original
