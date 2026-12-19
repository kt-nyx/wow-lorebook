"""Ownership routing only; native receipt and full rank replay have existing tests."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_rank_settlement import request_for, settlement_fixture

from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_inputs import (
    ParentInputProblem,
    _page_owns_phase,
    _rank_context_subject,
)
from pipeline.research.guide_selection_corrections import rank_selection_bindings
from pipeline.research.runtime import digest


def rank_context(tmp_path, *, include_public_page=True):
    f = settlement_fixture(tmp_path)
    # These are real typed rank-domain inputs. This test isolates classification;
    # it does not pretend the fixture's review descriptor is a native receipt.
    f.review_packet = {**f.review_packet, "subject": {"id": f.page.instance_id},
        "public_page": f.page.model_dump(mode="json")}
    if not include_public_page:
        del f.review_packet["public_page"]
    f.delivery.source_packet_sha256 = digest(f.review_packet)
    reconciliation = request_for(f)
    producer = GuideArtifactBinding(root_id="rank-owner", path="editorial/rank.json",
        raw_sha256=digest("exact producer file"), canonical_payload_sha256=digest("whole envelope"))
    packet = {"bindings": rank_selection_bindings(**vars(f)).model_dump(mode="json"),
        "qualified_review_delivery": f.delivery.model_dump(mode="json"),
        "independent_source_review": f.source_review.model_dump(mode="json")}
    phase = SimpleNamespace(packet=packet, artifact={"header": {
        "schema_version": "RankSelectionReconciliation.v1", "subject_id": f.page.instance_id},
        "payload": reconciliation.model_dump(mode="json")})
    reviewed = SimpleNamespace(artifact={"header": {"subject_id": f.page.instance_id},
        "payload": f.source_review.model_dump(mode="json")})
    context = dict(producer=producer, derivation=SimpleNamespace(producer_phase=producer,
        producer_payload_sha256=digest(phase.artifact["payload"])), page=f.page,
        reviewed=reviewed, review_packet=f.review_packet,
        review_raw_sha256=f.delivery.qualified_delivery_raw_sha256)
    return phase, context


@pytest.mark.parametrize("include_public_page", [True, False])
def test_exact_declared_no_subject_rank_context_routes_to_original_reviewed_page(tmp_path, include_public_page):
    phase, context = rank_context(tmp_path, include_public_page=include_public_page)
    before = deepcopy(phase.packet)
    assert "subject" not in phase.packet
    assert _rank_context_subject(phase, **context) == context["page"].instance_id
    assert phase.packet == before


@pytest.mark.parametrize("changed", ["producer", "native_payload", "packet_bindings", "page",
    "rank_header", "review_header", "review_subject", "review_public_page", "review_payload",
    "review_delivery", "delivery_packet", "delivery_bindings", "contradictory_subject"])
def test_rank_routing_cannot_claim_another_producer_review_or_page(tmp_path, changed):
    phase, context = rank_context(tmp_path)
    if changed == "producer":
        context["producer"] = context["producer"].model_copy(update={"root_id": "foreign-owner"})
    elif changed == "native_payload":
        context["derivation"].producer_payload_sha256 = "0" * 64
    elif changed == "packet_bindings":
        phase.packet["bindings"]["page_sha256"] = "0" * 64
    elif changed == "page":
        context["page"].overview.text += " Different retained text."
    elif changed in {"rank_header", "review_header"}:
        selected = phase if changed == "rank_header" else context["reviewed"]
        selected.artifact["header"]["subject_id"] = "instance-foreign"
    elif changed == "review_subject":
        context["review_packet"]["subject"]["id"] = "instance-foreign"
    elif changed == "review_public_page":
        context["review_packet"]["public_page"]["overview"]["text"] += " Different reviewed text."
        # Rebind every affected descriptor so this negative isolates a public
        # page contradiction rather than failing only on the stale packet hash.
        delivery = phase.packet["qualified_review_delivery"]
        delivery["source_packet_sha256"] = digest(context["review_packet"])
        phase.packet["bindings"]["review_delivery_sha256"] = digest(delivery)
        phase.artifact["payload"]["bindings"]["review_delivery_sha256"] = digest(delivery)
        context["derivation"].producer_payload_sha256 = digest(phase.artifact["payload"])
    elif changed == "review_payload":
        phase.packet["independent_source_review"]["notes"].append("Different review.")
    elif changed == "review_delivery":
        context["review_raw_sha256"] = "0" * 64
    elif changed == "delivery_packet":
        phase.packet["qualified_review_delivery"]["source_packet_sha256"] = "0" * 64
    elif changed == "delivery_bindings":
        phase.packet["qualified_review_delivery"]["source_snapshot_sha256"] = "0" * 64
    else:
        phase.packet["subject"] = {"id": "instance-foreign"}
    with pytest.raises(ParentInputProblem, match="rank_context_mismatch"):
        _rank_context_subject(phase, **context)


def test_rank_header_without_declared_derivation_cannot_grant_page_authority(tmp_path):
    phase, _ = rank_context(tmp_path)
    with pytest.raises(ParentInputProblem, match="rank_derivation_missing"):
        _page_owns_phase(phase, "instance-citadel")
    phase.artifact["header"]["schema_version"] = "UnrelatedReview.v1"
    with pytest.raises(ParentInputProblem, match="subject_mismatch"):
        _page_owns_phase(phase, "instance-citadel")
