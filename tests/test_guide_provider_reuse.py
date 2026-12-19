"""Later research can reread a proven provider response without another fetch."""

from __future__ import annotations

import json
from hashlib import sha256

import httpx
import pytest
from test_guide_coordinate_tools import lookup, original_id, session
from test_guide_coordinates import NAME, NPC
from test_guide_quest_coordinate_tools import fields
from test_guide_quest_coordinate_tools import lookup as quest_lookup
from test_guide_quest_coordinate_tools import session as quest_session
from test_guide_quest_offers import inspect, retained_session

from pipeline.research.guide_coordinates import CoordinatesUnavailable
from pipeline.research.guide_provider_reuse import RetainedProviderArchive


def test_retained_transport_failure_without_response_body_stays_unavailable(tmp_path):
    calls = []
    active = session(tmp_path, calls, maximum=1)

    def fail(request):
        raise httpx.ReadError("No HTTP response was received", request=request)

    active.coordinate_client.client = httpx.Client(transport=httpx.MockTransport(fail))
    document, evidence = original_id(active)
    result = lookup(active, document, evidence)
    assert result["status"] == "unavailable" and result["reason"] == "transport_failure"
    directory = active.coordinate_client.directory
    receipt_path = active.coordinate_client.receipt_path("positions")
    receipt = json.loads(receipt_path.read_bytes())
    assert "raw_sha256" not in receipt["requests"][0]
    files = {path.relative_to(directory).as_posix(): sha256(path.read_bytes()).hexdigest()
             for path in directory.rglob("*") if path.is_file()}
    archive = RetainedProviderArchive(directory, files)
    with pytest.raises(CoordinatesUnavailable, match="transport_failure"):
        archive.verify("positions")
    assert receipt == json.loads(receipt_path.read_bytes())


def test_retained_success_with_missing_exchange_body_proof_still_rejects(tmp_path):
    calls = []
    active = session(tmp_path, calls, maximum=1)
    document, evidence = original_id(active)
    assert lookup(active, document, evidence)["status"] == "accepted"
    directory = active.coordinate_client.directory
    path = active.coordinate_client.receipt_path("positions")
    receipt = json.loads(path.read_bytes())
    del receipt["requests"][0]["raw_sha256"]
    path.write_text(json.dumps(receipt), encoding="utf-8")
    files = {item.relative_to(directory).as_posix(): sha256(item.read_bytes()).hexdigest()
             for item in directory.rglob("*") if item.is_file()}
    with pytest.raises(CoordinatesUnavailable, match="retained_response_changed"):
        RetainedProviderArchive(directory, files).verify("positions")


def test_new_role_action_reuses_original_npc_transport_after_http_ceiling(tmp_path):
    calls = []
    active = session(tmp_path, calls, maximum=1)
    document, evidence = original_id(active)
    first = lookup(active, document, evidence, op="entry-reading")
    second = lookup(active, document, evidence, op="map-reading")
    assert first == second and first["status"] == "accepted"
    assert first["snapshot"]["receipt_id"] == "entry-reading"
    assert len(calls) == 1
    assert active.coordinate_client.attempt_count == 1
    budget = json.loads((active.directory / "http-budget/state.json").read_text())
    assert budget["attempts"] == 1
    assert not active.coordinate_client.receipt_path("map-reading").exists()
    journal = json.loads((active.directory / "results/map-reading.json").read_text())
    assert journal["result"] == second and journal["request"]["name"] == "inspect_npc_coordinates"
    # Existing originals still have to be delivered to this requesting role.
    denied = lookup(active, document, evidence, op="unoffered-map", offered=False)
    assert denied["status"] == "invalid_request" and len(calls) == 1

    replay = session(tmp_path, calls, maximum=1)
    document, evidence = original_id(replay)
    assert lookup(replay, document, evidence, op="entry-reading") == first
    assert lookup(replay, document, evidence, op="map-reading") == second
    assert replay.coordinate_observation(second["id"]).name == NAME and len(calls) == 1


@pytest.mark.parametrize("change", ["raw", "dispatching", "source_attempt_limit", "pending"])
def test_reuse_reverifies_success_and_never_falls_back_after_corruption_or_unknown(tmp_path, change):
    calls = []
    active = session(tmp_path, calls, maximum=2)
    document, evidence = original_id(active)
    first = lookup(active, document, evidence)
    if change == "raw":
        path = active.coordinate_client.directory / first["snapshot"]["raw_path"]
        path.write_bytes(path.read_bytes() + b"changed")
    else:
        path = active.coordinate_client.receipt_path("positions")
        receipt = json.loads(path.read_text())
        receipt["status"] = change
        path.write_text(json.dumps(receipt), encoding="utf-8")
    second = lookup(active, document, evidence, op="later-map")
    assert second["status"] == "unavailable"
    assert second["reason"] == ({"raw": "retained_response_changed", "dispatching": "outcome_unknown"}.get(change, change))
    assert len(calls) == 1
    assert not active.coordinate_client.receipt_path("later-map").exists()


def test_existing_operation_receipt_wins_over_session_reuse_for_historical_replay(tmp_path):
    calls = []
    active = session(tmp_path, calls, maximum=2)
    document, evidence = original_id(active)
    first = lookup(active, document, evidence)
    # Older journals legitimately fetched the same response under distinct IDs.
    active.coordinate_client.fetch(NPC, NAME, operation_id="legacy-map")
    legacy = lookup(active, document, evidence, op="legacy-map")
    assert legacy["snapshot"]["receipt_id"] == "legacy-map"
    assert legacy["snapshot"]["raw_sha256"] == first["snapshot"]["raw_sha256"]
    assert len(calls) == 2
    replay = session(tmp_path, calls, maximum=2)
    document, evidence = original_id(replay)
    assert lookup(replay, document, evidence) == first
    assert lookup(replay, document, evidence, op="legacy-map") == legacy
    assert len(calls) == 2


@pytest.mark.parametrize("status", ["dispatching", "pending", "source_attempt_limit"])
def test_existing_failed_or_unknown_operation_is_not_replaced_by_an_earlier_success(tmp_path, status):
    calls = []
    active = session(tmp_path, calls, maximum=2)
    document, evidence = original_id(active)
    assert lookup(active, document, evidence)["status"] == "accepted"
    active.coordinate_client.fetch(NPC, NAME, operation_id="recorded-map")
    path = active.coordinate_client.receipt_path("recorded-map")
    receipt = json.loads(path.read_text())
    receipt["status"] = status
    path.write_text(json.dumps(receipt), encoding="utf-8")
    result = lookup(active, document, evidence, op="recorded-map")
    assert result["status"] == "unavailable"
    assert result["reason"] == ("outcome_unknown" if status == "dispatching" else status)
    assert len(calls) == 2
    assert json.loads(path.read_text())["status"] == status


def test_policy_change_does_not_reuse_earlier_provider_response(tmp_path):
    calls = []
    active = session(tmp_path, calls, maximum=1)
    document, evidence = original_id(active)
    assert lookup(active, document, evidence)["status"] == "accepted"
    active.coordinate_client.policy = {**active.coordinate_client.policy, "policy": "different-policy"}
    second = lookup(active, document, evidence, op="changed-policy")
    assert second["status"] == "unavailable" and second["reason"] == "source_attempt_limit"
    assert len(calls) == 1


def test_separate_quest_start_and_npc_proofs_keep_original_snapshots_and_replay(tmp_path):
    calls = []
    active = quest_session(tmp_path, calls, maximum=2)
    args = fields(active)
    first = quest_lookup(active, args, op="entry-quest")
    second = quest_lookup(active, args, op="map-quest")
    assert second == first and second["status"] == "accepted"
    assert second["snapshot"]["receipt_id"] == "entry-quest-npc"
    assert second["quest_start"]["snapshot"]["receipt_id"] == "entry-quest-quest"
    assert active.quest_start_observation(second["id"]).npc_id == second["npc_id"]
    assert active.coordinate_observation(second["id"]).name == second["name"]
    assert len(calls) == 2
    replay = quest_session(tmp_path, calls, maximum=2)
    args = fields(replay)
    assert quest_lookup(replay, args, op="entry-quest") == first
    assert quest_lookup(replay, args, op="map-quest") == second
    assert len(calls) == 2


def test_repeated_offer_delivers_full_originals_and_original_transport_provenance(tmp_path):
    calls = []
    active, args, offered, _ = retained_session(tmp_path, calls)
    first = inspect(active, args, offered)
    second = active.execute("inspect_quest_offer_variant", args, operation_id="map-offer",
        role="zone-test-research", documents={args["document_id"]}, references=set(offered),
        offered_evidence_ids=set(offered))
    assert first == second and second["status"] == "accepted"
    assert len(calls) == 2
    assert second["acquisition"]["snapshot"]["receipt_id"] == "offer-discovery-offer"
    assert any(row.get("field_id") == "quest:description" for row in second["units"])
    assert not active.coordinate_client.receipt_path("map-offer-offer").exists()
    coordinate = second["binding"]["external_coordinate_id"]
    assert active.quest_start_observation(coordinate).quest_id == args["quest_id"]
    replay, args, offered, _ = retained_session(tmp_path, calls)
    assert inspect(replay, args, offered) == first
    repeated = replay.execute("inspect_quest_offer_variant", args, operation_id="map-offer",
        role="zone-test-research", documents={args["document_id"]}, references=set(offered),
        offered_evidence_ids=set(offered))
    assert repeated == second and len(calls) == 2
