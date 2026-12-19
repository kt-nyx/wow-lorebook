"""A fixed Live NPC acquisition uses shared source limits and exact replay."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import httpx
import pytest

from pipeline.research.guide_coordinates import CoordinatesUnavailable, LiveWowheadNPCClient

NPC = 44454
NAME = "Field Agent Kaartish"
URL = "https://www.wowhead.com/npc=44454/field-agent-kaartish"
RETAINED = (
    Path(__file__).parents[1]
    / "artifacts/guide-implementation/stage3/story-probe/coordinate-provider-probe/wowhead-npc-page.html"
)


def page_environment(entity_type="NPC", **overrides):
    context = {"channelGroup": "Database Detail", "channelName": entity_type,
        "dataEnv": "Live", "dataTree": "Retail", "entityType": entity_type,
        "game": "WoW", "universe": "Warcraft", **overrides}
    return '<script type="application/json" id="data.WAS.init">' + json.dumps(
        {"targetData": context, "ads": ["skin"], "email": None}, separators=(",", ":")) + '</script>'


def page(*, npc=NPC, name=NAME, canonical=URL, locations=None):
    mapper = locations or {
        "28": [
            {
                "uiMapId": 22,
                "uiMapName": "Western Plaguelands",
                "coords": [[49.2, 54.8]],
                "count": 1,
            }
        ]
    }
    return (
        f'<link rel="canonical" href="{canonical}">'
        f"<script>g_pageInfo = {{type: 1, typeId: {npc}}};"
        'var env = {"dataEnv":"Live","dataTree":"Retail"};'
        f"WH.Gatherer.addData(1, 1, {json.dumps({str(npc): {'name_enus': name}})});"
        f"var g_mapperData = {json.dumps(mapper)};</script>"
        + page_environment() + "Currently viewing the Live (12.1.5) version"
    ).encode()


class Guard:
    def __init__(self, limit=10):
        self.limit = limit
        self.claims = []

    def __call__(self, token):
        if len(self.claims) >= self.limit:
            raise RuntimeError("Shared source attempt ceiling")
        self.claims.append(token)


def client(tmp_path, handler, *, guard=None, clock=lambda: 100.0, deadline=None):
    calls = []

    def transport(request):
        calls.append(str(request.url))
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(transport))
    provider = LiveWowheadNPCClient(
        tmp_path, claim_attempt=guard or Guard(), client=http, clock=clock, deadline=deadline
    )
    return provider, calls


def test_direct_response_qualifies_body_canonical_slug_and_exact_snapshot_replay(tmp_path):
    guard = Guard()
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=page()), guard=guard)
    one = provider.fetch(NPC, NAME, operation_id="giver-1")
    two = provider.fetch(NPC, NAME, operation_id="giver-1")
    assert one == two and one.source_url == URL and one.npc_id == NPC and one.name == NAME
    assert one.raw_bytes == page() and one.raw_sha256 == sha256(page()).hexdigest()
    assert calls == ["https://www.wowhead.com/npc=44454"] and len(guard.claims) == 1
    assert provider.attempt_count == 1
    metadata = provider.snapshot_metadata("giver-1")
    assert metadata["receipt_path"] == "operations/giver-1.json"
    assert (provider.directory / metadata["raw_path"]).read_bytes() == page()


@pytest.mark.skipif(
    not RETAINED.exists(), reason="Local retained provider qualification response is not installed"
)
def test_actual_retained_kaartish_response_is_acquired_and_reparsed(tmp_path):
    raw = RETAINED.read_bytes()
    assert (
        sha256(raw).hexdigest()
        == "94df61058ce014f46c24798d1baa95287b1a6751b2b74dfa371b277c55119780"
    )
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=raw))
    mapper = provider.fetch(NPC, NAME, operation_id="retained-qualification")
    assert mapper.name == NAME and mapper.live_version == "12.1.5"
    assert json.loads(mapper.mapper_json)["28"][0]["uiMapId"] == 22
    assert provider.fetch(NPC, NAME, operation_id="retained-qualification") == mapper
    assert len(calls) == 1


def test_same_live_npc_slug_redirect_claims_each_http_attempt(tmp_path):
    guard = Guard()
    provider, calls = client(
        tmp_path,
        lambda req: (
            httpx.Response(302, headers={"Location": URL})
            if req.url.path == f"/npc={NPC}"
            else httpx.Response(200, content=page())
        ),
        guard=guard,
    )
    assert provider.fetch(NPC, NAME, operation_id="redirect").source_url == URL
    assert len(calls) == 2 and len(guard.claims) == 2 and provider.attempt_count == 2


@pytest.mark.parametrize(
    "target",
    [
        "https://www.wowhead.com/classic/npc=44454/field-agent-kaartish",
        "https://www.wowhead.com/ptr/npc=44454/field-agent-kaartish",
        "https://www.wowhead.com/npc=777/other-person",
        "https://evil.example/npc=44454",
        "http://www.wowhead.com/npc=44454",
    ],
)
def test_classic_wrong_npc_and_external_redirects_are_unavailable_without_following(
    tmp_path, target
):
    provider, calls = client(
        tmp_path, lambda req: httpx.Response(301, headers={"Location": target})
    )
    with pytest.raises(CoordinatesUnavailable, match="redirect_identity_mismatch"):
        provider.fetch(NPC, NAME, operation_id="redirect")
    with pytest.raises(CoordinatesUnavailable, match="redirect_identity_mismatch"):
        provider.fetch(NPC, NAME, operation_id="redirect")
    assert len(calls) == 1


@pytest.mark.parametrize(
    "raw",
    [
        page(npc=777),
        page(name="Different Person"),
        page(canonical="https://www.wowhead.com/classic/npc=44454"),
        page().replace(b'"Live"', b'"Classic"'),
    ],
)
def test_wrong_npc_name_or_nonlive_body_cannot_become_coordinates(tmp_path, raw):
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=raw))
    with pytest.raises(CoordinatesUnavailable, match="invalid_live_mapper"):
        provider.fetch(NPC, NAME, operation_id="wrong-body")
    assert len(calls) == 1


def test_deadline_and_shared_attempt_limit_prevent_dispatch(tmp_path):
    provider, calls = client(
        tmp_path / "expired", lambda req: httpx.Response(200, content=page()), deadline=99.0
    )
    with pytest.raises(CoordinatesUnavailable, match="deadline_exhausted"):
        provider.fetch(NPC, NAME, operation_id="expired")
    assert not calls
    guard = Guard(limit=1)
    one, calls_one = client(
        tmp_path / "one", lambda req: httpx.Response(200, content=page()), guard=guard
    )
    two, calls_two = client(
        tmp_path / "two", lambda req: httpx.Response(200, content=page()), guard=guard
    )
    one.fetch(NPC, NAME, operation_id="one")
    with pytest.raises(CoordinatesUnavailable, match="source_attempt_limit"):
        two.fetch(NPC, NAME, operation_id="two")
    assert len(calls_one) == 1 and not calls_two and len(guard.claims) == 1


def test_redirect_cannot_create_a_fresh_attempt_allowance(tmp_path):
    guard = Guard(limit=1)
    provider, calls = client(
        tmp_path, lambda req: httpx.Response(302, headers={"Location": URL}), guard=guard
    )
    with pytest.raises(CoordinatesUnavailable, match="source_attempt_limit"):
        provider.fetch(NPC, NAME, operation_id="redirect")
    assert len(calls) == 1 and provider.attempt_count == 1


def test_replay_after_deadline_reparses_original_without_dispatch(tmp_path):
    now = [100.0]
    provider, calls = client(
        tmp_path,
        lambda req: httpx.Response(200, content=page()),
        clock=lambda: now[0],
        deadline=110.0,
    )
    mapper = provider.fetch(NPC, NAME, operation_id="saved")
    now[0] = 200.0
    assert provider.fetch(NPC, NAME, operation_id="saved") == mapper
    assert len(calls) == 1


def test_changed_retained_bytes_and_operation_identity_fail_without_http(tmp_path):
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=page()))
    mapper = provider.fetch(NPC, NAME, operation_id="saved")
    provider.raw_path(mapper.raw_sha256).write_bytes(page() + b"changed")
    with pytest.raises(CoordinatesUnavailable, match="retained_response_changed"):
        provider.fetch(NPC, NAME, operation_id="saved")
    with pytest.raises(CoordinatesUnavailable, match="operation_identity_changed"):
        provider.fetch(NPC + 1, NAME, operation_id="saved")
    assert len(calls) == 1


def test_unknown_dispatched_outcome_is_not_retried(tmp_path):
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=page()))
    provider.fetch(NPC, NAME, operation_id="saved")
    path = provider.receipt_path("saved")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["status"] = "dispatching"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    with pytest.raises(CoordinatesUnavailable, match="outcome_unknown"):
        provider.fetch(NPC, NAME, operation_id="saved")
    assert len(calls) == 1


@pytest.mark.parametrize("field", ["npc_id", "live_version", "mapper_json_sha256"])
def test_changed_receipt_identity_or_model_data_is_not_silently_replayed(tmp_path, field):
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=page()))
    provider.fetch(NPC, NAME, operation_id="saved")
    path = provider.receipt_path("saved")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt[field] = 777 if field == "npc_id" else "changed"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    with pytest.raises(CoordinatesUnavailable, match="retained_response_changed"):
        provider.fetch(NPC, NAME, operation_id="saved")
    assert len(calls) == 1


def test_multiple_locations_are_preserved_for_the_map_resolver_not_selected_here(tmp_path):
    locations = {
        "28": [
            {
                "uiMapId": 22,
                "uiMapName": "Western Plaguelands",
                "coords": [[49.2, 54.8], [50.0, 55.0]],
                "count": 2,
            }
        ],
        "30": [
            {
                "uiMapId": 23,
                "uiMapName": "Eastern Plaguelands",
                "coords": [[20.0, 30.0]],
                "count": 1,
            }
        ],
    }
    provider, _ = client(
        tmp_path, lambda req: httpx.Response(200, content=page(locations=locations))
    )
    mapper = provider.fetch(NPC, NAME, operation_id="multiple")
    assert json.loads(mapper.mapper_json) == locations


def test_http_error_retains_its_body_and_does_not_try_another_provider(tmp_path):
    provider, calls = client(
        tmp_path,
        lambda req: httpx.Response(403, content=b"Denied", headers={"Set-Cookie": "private"}),
    )
    with pytest.raises(CoordinatesUnavailable, match="http_403"):
        provider.fetch(NPC, NAME, operation_id="denied")
    receipt = json.loads(provider.receipt_path("denied").read_text(encoding="utf-8"))
    assert provider.raw_path(receipt["requests"][0]["raw_sha256"]).read_bytes() == b"Denied"
    assert "set-cookie" not in receipt["requests"][0]["response_headers"]
    assert len(calls) == 1
