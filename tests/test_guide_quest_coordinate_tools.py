"""A retained quest start cannot bypass original identity or source permissions."""

import json
import time

import httpx
import pytest
from test_guide_coordinates import page as npc_page
from test_guide_coordinates import page_environment

from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.tools import SourceSession, SourceSessionError
from pipeline.research.wiki import WikiClient

QUEST, NPC = 731, 321
QUEST_NAME, GIVER = "An Urgent Appeal", "Keeper Vale"
QUEST_URL = f"https://www.wowhead.com/quest={QUEST}/an-urgent-appeal"
NPC_URL = f"https://www.wowhead.com/npc={NPC}/keeper-vale"


def quest_page():
    start = dict(type=1, point="start", id=NPC, name=GIVER, coord=[49.2, 54.8],
                 coords=[[49.2, 54.8]], reactalliance=1, reacthorde=1)
    mapper = {"objectives": {"28": {"zone": "Western Plaguelands", "mappable": 1, "levels": [[start]]}}}
    sidebar = f"[ul][li]Start: [url=/npc={NPC}/keeper-vale]{GIVER}[/url][/li][/ul]"
    return (
        f'<link rel="canonical" href="{QUEST_URL}">'
        f'<script>var g_pageInfo = {json.dumps(dict(type=5, typeId=QUEST, name=QUEST_NAME))};'
        'var env = {"dataEnv":"Live","dataTree":"Retail"};'
        f'WH.Gatherer.addData(5, 1, {json.dumps({str(QUEST): {"name_enus": QUEST_NAME}})});'
        f'$.extend(g_quests[{QUEST}], {json.dumps(dict(id=QUEST, name=QUEST_NAME, side=0))});'
        f'WH.markup.printHtml({json.dumps(sidebar)}, "infobox-contents-0");'
        f'var myMapper = new Mapper({json.dumps(mapper)});</script>'
        + page_environment("Quest") + 'Currently viewing the Live (12.1.5) version'
    ).encode()


def session(tmp_path, calls, *, original=None, maximum=3, deadline=None):
    directory = tmp_path / "sources"
    store = CaptureStore(directory / "objects")
    text = original or f"{{{{Questbox|id={QUEST}|name={QUEST_NAME}|start=[[{GIVER}]]|faction=Neutral}}}}"
    captures = []
    for page_id, title, body in ((1, QUEST_NAME + " (Alliance)", text),
                                (2, "Another quest", "{{Questbox|id=732|name=Another quest|start=[[Keeper Vale]]}}")):
        cap = normalize_wikitext(body, identity=SourceIdentity(wiki_id="warcraft-en", page_id=page_id,
            revision_id=123, canonical_title=title,
            canonical_url="https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")),
            raw_object_hash=store.put_raw(body.encode()))
        store.put_capture(cap)
        captures.append(cap.digest)

    def respond(request):
        calls.append(str(request.url))
        if request.url.host != "www.wowhead.com":
            return httpx.Response(200, json={"query": {"search": []}})
        content = quest_page() if request.url.path.startswith("/quest=") else npc_page(
            npc=NPC, name=GIVER, canonical=NPC_URL)
        return httpx.Response(200, content=content)

    http = httpx.Client(transport=httpx.MockTransport(respond))
    wiki = WikiClient(store, client=http, max_attempts=maximum, allow_templates=True,
                      acquisition_dir=directory / "acquisitions")
    return SourceSession(directory, base_view=SourceView(capture_digests=tuple(captures)), live=True,
        guide_v2=True, coordinate_provider=True, coordinate_http_client=http, wiki_client=wiki,
        max_source_attempts=maximum, deadline=deadline)


def fields(active, *, document=None, owner_index=0, partial=None):
    document = document or next(iter(active.library.documents))
    result = {}
    for name, argument in (("id", "quest_evidence_id"), ("name", "quest_name_evidence_id"),
                           ("start", "giver_evidence_id")):
        choices = [unit for unit in active.library._field_units[document].values()
                   if unit.get("field_group") == "Questbox" and unit.get("field_name") == name]
        unit = choices[owner_index]
        answer = active.execute("read_source", dict(document_id=document, selection="field:" + unit["field_id"],
            start=0, max_chars=1 if partial == name else 6000), operation_id=f"read-{document}-{name}-{owner_index}-{partial}",
            role="zone-test-research", documents={document}, references=set())
        result[argument] = answer["units"][0]["evidence_id"]
    return dict(document_id=document, quest_id=QUEST, giver_name=GIVER, **result)


def lookup(active, args, *, op="quest-position", offered=None, references=None, documents=None):
    ids = {args[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
    return active.execute("inspect_quest_start_coordinates", args, operation_id=op, role="zone-test-research",
        documents={args["document_id"]} if documents is None else documents,
        references=ids if references is None else references,
        offered_evidence_ids=ids if offered is None else offered)


def test_exact_quest_start_retains_two_sources_and_replays_without_http(tmp_path):
    calls = []
    active = session(tmp_path, calls)
    args = fields(active)
    result = lookup(active, args)
    assert result["status"] == "accepted", result
    assert len(calls) == 2
    assert result["name"] == GIVER and result["npc_id"] == NPC
    assert result["quest_start"]["quest_name"] == QUEST_NAME  # Not the suffixed wiki title.
    assert result["quest_start"]["quest_id"] == QUEST
    assert result["quest_start"]["giver_evidence_id"] == args["giver_evidence_id"]
    assert "units" not in result
    assert active.coordinate_observation(result["id"]).name == GIVER
    assert active.quest_start_observation(result["id"]).quest_id == QUEST
    assert len(calls) == 2
    replay = session(tmp_path, calls)
    assert lookup(replay, fields(replay)) == result
    assert replay.quest_start_observation(result["id"]).npc_id == NPC
    assert replay.coordinate_observation(result["id"]).npc_id == NPC and len(calls) == 2
    with pytest.raises(SourceSessionError, match="permission changed"):
        lookup(replay, args, offered=set())


def test_quest_start_replay_retains_exact_original_names_when_provider_casing_differs(tmp_path):
    calls = []
    original = f"{{{{Questbox|id={QUEST}|name={QUEST_NAME.lower()}|start=[[{GIVER}|{GIVER.lower()}]]}}}}"
    active = session(tmp_path, calls, original=original)
    args = fields(active)
    args["giver_name"] = GIVER.lower()
    result = lookup(active, args)
    assert result["status"] == "accepted", result
    assert active.quest_start_observation(result["id"]).quest_name == QUEST_NAME
    assert active.coordinate_observation(result["id"]).name == GIVER
    assert lookup(active, args) == result and len(calls) == 2


@pytest.mark.parametrize("flaw", ["unoffered-id", "unoffered-name", "unoffered-giver", "unreferenced",
                                  "document", "wrong-id", "wrong-name", "wrong-field", "derived", "context-only"])
def test_quest_start_permission_and_identity_fail_before_http(tmp_path, flaw):
    calls = []
    active = session(tmp_path, calls)
    args = fields(active)
    ids = {args[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
    options = {}
    if flaw.startswith("unoffered-"):
        key = {"id": "quest_evidence_id", "name": "quest_name_evidence_id", "giver": "giver_evidence_id"}[flaw[10:]]
        options["offered"] = ids - {args[key]}
    elif flaw == "unreferenced":
        options["references"] = ids - {args["giver_evidence_id"]}
    elif flaw == "document":
        options["documents"] = set()
    elif flaw == "wrong-id":
        args["quest_id"] += 1
    elif flaw == "wrong-name":
        args["giver_name"] = "Vale"  # A substring is not an observed full name.
    elif flaw == "wrong-field":
        args["quest_name_evidence_id"] = args["giver_evidence_id"]
    elif flaw == "derived":
        active.library._records[args["giver_evidence_id"]]["source_provenance"] = "legacy_derived_parser_observation"
    else:
        active.library._records[args["giver_evidence_id"]]["pointer_status"] = "context_only"
    answer = lookup(active, args, **options)
    assert answer["status"] == "invalid_request" and not calls


@pytest.mark.parametrize("partial", ["id", "name", "start"])
def test_quest_start_rejects_clipped_original_fields(tmp_path, partial):
    calls = []
    active = session(tmp_path, calls)
    assert lookup(active, fields(active, partial=partial))["status"] == "invalid_request"
    assert not calls


@pytest.mark.parametrize("same_document", [False, True])
def test_quest_start_cannot_mix_document_or_template_owners(tmp_path, same_document):
    calls = []
    original = (f"{{{{Questbox|id={QUEST}|name={QUEST_NAME}|start=[[{GIVER}]]}}}}\n"
                "{{Questbox|id=732|name=Another quest|start=[[Keeper Vale]]}}") if same_document else None
    active = session(tmp_path, calls, original=original)
    args = fields(active)
    alternate = fields(active, owner_index=1) if same_document else fields(
        active, document=list(active.library.documents)[1])
    args["quest_name_evidence_id"] = alternate["quest_name_evidence_id"]
    assert lookup(active, args)["status"] == "invalid_request" and not calls


def test_shared_identity_gate_retains_literal_name_without_source_mutation(tmp_path):
    from copy import deepcopy

    from pipeline.research.guide_quest_fields import validate_quest_start_identity

    calls = []
    active = session(tmp_path, calls)
    args = fields(active)
    offered = {args[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
    before = deepcopy(active.library._records)
    assert validate_quest_start_identity(active.library, args, offered) == QUEST_NAME
    assert active.library._records == before and not calls


def test_shared_identity_gate_rejects_matching_provider_name_from_another_questbox(tmp_path):
    from pipeline.research.guide_quest_fields import validate_quest_start_identity

    calls = []
    original = (f"{{{{Questbox|id={QUEST}|name=Conflicting original title|start=[[{GIVER}]]}}}}\n"
                f"{{{{Questbox|id=732|name={QUEST_NAME}|start=[[Other Keeper]]}}}}")
    active = session(tmp_path, calls, original=original)
    args = fields(active)
    foreign = fields(active, owner_index=1)
    offered = {args[key] for key in ("quest_evidence_id", "quest_name_evidence_id", "giver_evidence_id")}
    assert validate_quest_start_identity(active.library, args, offered) == "Conflicting original title"
    args["quest_name_evidence_id"] = foreign["quest_name_evidence_id"]
    offered.add(args["quest_name_evidence_id"])
    with pytest.raises(ValueError, match="different Questbox owners"):
        validate_quest_start_identity(active.library, args, offered)
    assert not calls


def test_quest_start_accepts_selected_exact_giver_from_shared_field_without_inventing_faction(tmp_path):
    calls = []
    original = f"{{{{Questbox|id={QUEST}|name={QUEST_NAME}|start=[[Other Keeper]], [[{GIVER}]]}}}}"
    active = session(tmp_path, calls, original=original)
    result = lookup(active, fields(active))
    assert result["status"] == "accepted", result
    assert "faction" not in result and "faction" not in result["quest_start"]


def test_quest_and_npc_fetches_share_existing_wiki_http_ceiling(tmp_path):
    calls = []
    active = session(tmp_path, calls, maximum=2)
    assert lookup(active, fields(active))["status"] == "accepted"
    refused = active.execute("wiki_search", dict(query="another source", limit=1), operation_id="over-budget",
        role="zone-test-research", documents=set(), references=set())
    assert refused["status"] == "unavailable" and "Shared source HTTP" in refused["reason"]
    assert len(calls) == 2


@pytest.mark.parametrize("proof", ["quest", "npc"])
def test_quest_start_rechecks_both_retained_snapshots_before_reuse(tmp_path, proof):
    calls = []
    active = session(tmp_path, calls)
    result = lookup(active, fields(active))
    assert result["status"] == "accepted", result
    snapshot = result["quest_start"]["snapshot"] if proof == "quest" else result["snapshot"]
    path = active.coordinate_client.directory / snapshot["raw_path"]
    path.write_bytes(path.read_bytes() + b"changed")
    observation = active.quest_start_observation if proof == "quest" else active.coordinate_observation
    with pytest.raises(ValueError, match="hash|changed"):
        observation(result["id"])
    assert len(calls) == 2


def test_quest_start_shared_ceiling_can_stop_between_its_two_sources(tmp_path):
    calls = []
    active = session(tmp_path, calls, maximum=1)
    result = lookup(active, fields(active))
    assert result["status"] == "unavailable" and len(calls) == 1
    assert result["reason"] in {"source_attempt_limit", "Shared source HTTP attempt/deadline limit reached"}


def test_quest_start_respects_source_session_deadline_before_http(tmp_path, monkeypatch):
    calls = []
    deadline = time.time() + 3600
    active = session(tmp_path, calls, deadline=deadline)
    args = fields(active)
    monkeypatch.setattr("pipeline.research.tools.time.time", lambda: deadline + 1)
    with pytest.raises(SourceSessionError, match="deadline"):
        lookup(active, args)
    assert not calls
