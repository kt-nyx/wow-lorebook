"""Models receive exact private obligation hashes instead of computing hidden proof digests."""
from copy import deepcopy

from test_guide_cast import setup
from test_guide_cast_rank_coverage import pending_setup

from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_entries import SELECTION_INSTRUCTION, selection_packet_projection
from pipeline.research.guide_role_views import decision_view
from pipeline.research.guide_selection_corrections import (
    pending_selection_rank_context,
    pending_selection_rank_obligations,
    validate_pending_selection_rank_obligations,
)
from pipeline.research.runtime import digest
from pipeline.research.stage import _offered


def test_pending_context_supplies_full_host_digest_and_preserves_original_rank_question(tmp_path):
    payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    questions = options["source_questions"]
    original_cast = cast.model_dump(mode="json")
    original_questions = [question.model_dump(mode="json") for question in questions]
    context = pending_selection_rank_context(cast, questions)
    assert context["cast_sha256"] == digest(original_cast)
    assert context["obligations"] == [row.model_dump(mode="json") for row in pending_selection_rank_obligations(cast, questions)]
    pending, = cast.pending_rank_coverage
    obligation, = context["obligations"]
    assert obligation["pending_sha256"] == digest(pending.model_dump(mode="json"))
    assert obligation["pending_sha256"] != obligation["question_bindings"][0]["question_revision_sha256"]
    assert obligation["state"] == "pending" and obligation["approval_sha256"] is None
    assert _offered(context)[0] == set()
    assert cast.model_dump(mode="json") == original_cast
    assert [question.model_dump(mode="json") for question in questions] == original_questions
    # The compact view intentionally cannot reproduce the hidden-pointer hash;
    # its typed decision schema stays unchanged. The sibling host field supplies it.
    view = decision_view(original_cast, kind="cast")
    assert digest(view["pending_rank_coverage"][0]) != obligation["pending_sha256"]
    packet = {"frozen_cast": original_cast, "pending_rank_bookkeeping": deepcopy(context), "source_selection": {}}
    compact, _ = selection_packet_projection(packet, audit_path="audit.json", decision_views=True)
    assert compact["pending_rank_bookkeeping"] == context
    assert compact["frozen_cast"] == view
    assert "Do not calculate hashes" in SELECTION_INSTRUCTION
    assert "host fills and verifies" in SELECTION_INSTRUCTION
    assert "without inventing source evidence" in SELECTION_INSTRUCTION
    assert "VERBATIM" in SELECTION_INSTRUCTION


def test_no_pending_rank_does_not_create_a_hash_obligation(tmp_path):
    payload, options = setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    assert pending_selection_rank_context(cast, []) is None
    assert pending_selection_rank_context(None, []) is None


def test_receiving_host_bookkeeping_does_not_discharge_rank_or_allow_a_fabricated_hash(tmp_path):
    payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    questions = options["source_questions"]
    pending = pending_selection_rank_obligations(cast, questions)
    assert validate_pending_selection_rank_obligations(pending, cast=cast, questions=questions, require_current_rows=True) == pending
    assert all(row.state == "pending" for row in pending)
    invalid = [pending[0].model_copy(update={"pending_sha256": "0" * 64})]
    import pytest

    with pytest.raises(ValueError, match="exact pending-only"):
        validate_pending_selection_rank_obligations(invalid, cast=cast, questions=questions, require_current_rows=True)
