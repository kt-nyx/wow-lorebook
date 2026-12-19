"""NPC metadata cannot bypass read permissions, replay or shared source limits."""

import json
from pathlib import Path

import httpx
import pytest
from test_guide_coordinates import NAME, NPC, page

from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.tools import SourceSession, SourceSessionError
from pipeline.research.wiki import WikiClient


def session(tmp_path: Path, calls: list[str], *, maximum: int = 2, original: str | None = None) -> SourceSession:
    directory = tmp_path / "sources"
    store = CaptureStore(directory / "objects")
    original = original if original is not None else f"{{{{Npcbox|id={NPC}|name={NAME}}}}}\n{NAME} tends the region."
    raw = store.put_raw(original.encode())
    capture = normalize_wikitext(original, identity=SourceIdentity(
        wiki_id="warcraft-en", page_id=42, canonical_title=NAME,
        canonical_url="https://warcraft.wiki.gg/wiki/Field_Agent_Kaartish", revision_id=123,
    ), raw_object_hash=raw)
    store.put_capture(capture)

    def respond(request):
        calls.append(str(request.url))
        if request.url.host == "www.wowhead.com":
            return httpx.Response(200, content=page())
        return httpx.Response(200, json={"query": {"search": []}})

    http = httpx.Client(transport=httpx.MockTransport(respond))
    wiki = WikiClient(store, client=http, max_attempts=maximum, allow_templates=True,
                      acquisition_dir=directory / "acquisitions")
    return SourceSession(directory, base_view=SourceView(capture_digests=(capture.digest,)), live=True,
                         guide_v2=True, coordinate_provider=True, coordinate_http_client=http,
                         wiki_client=wiki, max_source_attempts=maximum)


def original_id(active: SourceSession) -> tuple[str, str]:
    document = next(iter(active.library.documents))
    field = next(row for row in active.library.field_inventory(document)["items"]
                 if row["group"] == "Npcbox" and row["name"] == "id")
    result = active.execute("read_source", {"document_id": document, "selection": "field:" + field["id"],
        "start": 0, "max_chars": 6000}, operation_id="read-npc-id", role="zone-test-research",
        documents={document}, references=set())
    return document, result["units"][0]["evidence_id"]


def lookup(active: SourceSession, document: str, evidence: str, *, op: str = "positions", offered: bool = True):
    return active.execute("inspect_npc_coordinates", {"document_id": document, "npc_id": NPC,
        "evidence_id": evidence}, operation_id=op, role="zone-test-research", documents={document},
        references={evidence}, offered_evidence_ids={evidence} if offered else set())


def test_read_proof_and_exact_source_replay_bind_coordinate_lookup(tmp_path: Path) -> None:
    calls = []
    active = session(tmp_path, calls)
    document, evidence = original_id(active)
    denied = lookup(active, document, evidence, op="unread", offered=False)
    assert denied["status"] == "invalid_request" and not calls
    result = lookup(active, document, evidence)
    assert result["status"] == "accepted" and result["locations"][0]["ui_map_id"] == 22
    assert result["locations"][0]["provider_map_key"] == "28"
    assert "units" not in result  # External provenance is not a fabricated wiki quotation.
    assert len(calls) == 1
    assert active.coordinate_observation(result["id"]).npc_id == NPC
    assert active.quest_start_observation(result["id"]) is None
    replay = session(tmp_path, calls)
    doc2, evidence2 = original_id(replay)
    assert lookup(replay, doc2, evidence2) == result
    assert replay.coordinate_observation(result["id"]).name == NAME and len(calls) == 1
    with pytest.raises(SourceSessionError, match="permission changed"):
        lookup(replay, doc2, evidence2, offered=False)


def test_wiki_and_coordinate_sources_share_one_http_ceiling(tmp_path: Path) -> None:
    calls = []
    active = session(tmp_path, calls)
    document, evidence = original_id(active)
    assert lookup(active, document, evidence)["status"] == "accepted"
    search = active.execute("wiki_search", {"query": "a source", "limit": 1}, operation_id="wiki-one",
                            role="zone-test-research", documents=set(), references=set())
    assert search["results"] == [] and len(calls) == 2
    refused = active.execute("wiki_search", {"query": "another source", "limit": 1}, operation_id="wiki-two",
                             role="zone-test-research", documents=set(), references=set())
    assert refused["status"] == "unavailable" and "Shared source HTTP" in refused["reason"] and len(calls) == 2
    budget = json.loads((active.directory / "http-budget/state.json").read_text())
    assert budget["attempts"] == 2


def test_external_snapshot_tampering_is_detected_before_reuse(tmp_path: Path) -> None:
    calls = []
    active = session(tmp_path, calls)
    document, evidence = original_id(active)
    result = lookup(active, document, evidence)
    path = active.coordinate_client.directory / result["snapshot"]["raw_path"]
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="hash|changed"):
        active.coordinate_observation(result["id"])
    assert len(calls) == 1


@pytest.mark.parametrize("original,accepted", [
    (f"{{{{Elinks-NPC|{NPC}}}}}\n", True),
    (f"{{{{elinks-npc|1= {NPC} }}}}", True),
    (f"{{{{Elinks-NPC|{NPC + 1}}}}}", False),
    (f"{{{{Elinks-NPC|{NPC}|999}}}}", False),
    (f"{{{{Elinks-NPC|{NPC}}}}} {{{{Elinks-NPC|999}}}}", False),
    (f"{{{{Elinks-NPC|{NPC}", False),
    (f"A different identity is numbered {NPC}.", False),
])
def test_raw_original_npc_identity_is_equivalent_to_its_literal_field(tmp_path: Path, original: str, accepted: bool) -> None:
    calls = []
    active = session(tmp_path, calls, original=original)
    document = next(iter(active.library.documents))
    result = active.execute("read_source", {"document_id": document, "selection": "block:0",
        "start": 0, "max_chars": 6000}, operation_id="read-raw-identity", role="zone-test-research",
        documents={document}, references=set())
    evidence = result["units"][0]["evidence_id"]
    assert lookup(active, document, evidence, op="not-offered", offered=False)["status"] == "invalid_request"
    assert not calls
    answer = lookup(active, document, evidence)
    assert answer["status"] == ("accepted" if accepted else "invalid_request")
    assert len(calls) == int(accepted)
    assert lookup(active, document, evidence) == answer
    assert len(calls) == int(accepted)


def test_slice_of_multiple_raw_npc_templates_is_not_a_complete_identity(tmp_path: Path) -> None:
    calls = []
    first = f"{{{{Elinks-NPC|{NPC}}}}}"
    active = session(tmp_path, calls, original=first + " {{Elinks-NPC|999}}")
    document = next(iter(active.library.documents))
    result = active.execute("read_source", {"document_id": document, "selection": "block:0",
        "start": 0, "max_chars": len(first)}, operation_id="read-raw-slice", role="zone-test-research",
        documents={document}, references=set())
    assert result["unread"] > 0 and result["units"][0]["text"] == first
    answer = lookup(active, document, result["units"][0]["evidence_id"])
    assert answer["status"] == "invalid_request" and not calls
