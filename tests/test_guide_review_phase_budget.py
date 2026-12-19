"""Configured review decisions reach actual guide-v2 checks within shared limits."""

import pytest
from test_guide_workflow import (
    test_actual_composition_phases_and_receipt_replay as composition_case,
)

from pipeline.research.stage import _Run


@pytest.mark.parametrize("review_limit,expected_per_check", [(48, 4), (14, 2), (7, 1)])
def test_v2_review_phase_honors_configuration_and_aggregate_capacity(
    tmp_path, monkeypatch, review_limit, expected_per_check
):
    original = _Run.phase
    checks = []

    def record_phase(run, page_id, name, role, model, instruction, packet, **kwargs):
        if role.endswith("-review") and name.startswith("guide-review-"):
            checks.append((name, kwargs["max_turns"]))
        return original(run, page_id, name, role, model, instruction, packet, **kwargs)

    monkeypatch.setattr(_Run, "phase", record_phase)
    # Reuse the existing full composition and exact receipt-replay assertions,
    # with its local mock transport; no external model/source service is used.
    composition_case(
        tmp_path, monkeypatch, link_mode="none", content_defect=None,
        writer_limit=8, guide_limit=0, review_limit=review_limit, draft_count=1,
    )
    source = [limit for name, limit in checks if name == "guide-review-0-source"]
    readers = [(name, limit) for name, limit in checks if "-reader-" in name]
    # The fixture also replays the run. Replay must preserve the same allowance.
    assert source and all(limit == expected_per_check for limit in source)
    assert {name for name, _ in readers} == {
        f"guide-review-0-reader-{index}" for index in range(6)
    }
    assert all(limit == expected_per_check for _, limit in readers)
    assert expected_per_check * 7 <= review_limit
