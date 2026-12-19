"""Offline contracts for the shared creative stage. No Codex process or campaign."""

import json
import time
from hashlib import sha256
from types import SimpleNamespace

import pytest

from pipeline.aag import editor
from pipeline.common.page_catalog import build_page_catalog
from pipeline.research.runtime import OutcomeUnknown, ResearchRuntimeError, atomic_json, digest

CARD = {"description": "The woodcutters’ refuge.", "sources": ["https://example.org/grove"], "uncertainty": None}
GROVE = {"slug": "grove", "kind": "outdoor", "name": "Juniper Grove", **CARD}


def test_fictional_messages():
    assert sha256(editor.writer_message("Juniper Grove", "outdoor").encode()).hexdigest() == (
        "0df9267a8ce2eb2ec458e32a80aca82a4b882bd151b91ed4c687badd6da37768")
    assert sha256(editor.editor_message([GROVE]).encode()).hexdigest() == (
        "8ebad11c31faf2d961c263220e5c59f31cf3be4540de5b2c2dba710cd09c36c6")
    assert editor.parse_writer("```json\n" + json.dumps(CARD) + "\n```") == CARD
    with pytest.raises(ValueError):
        editor.parse_writer('{"description":"a",' + json.dumps(CARD)[1:])
    with pytest.raises(ValueError):
        editor.parse_writer(json.dumps(CARD) + " Extra text")
    for change in (dict(description="  "), dict(score=8), dict(sources=["http://user@host.com/"]),
                   dict(sources=["https://127.0.0.1/"]), dict(sources=["https://example.org/?token=private"])):
        with pytest.raises(ValueError):
            editor.parse_writer(json.dumps({**CARD, **change}))
    for slugs in ([], ["a"], ["b", "a"], ["a", "a"], ["a", "b", "c"]):
        with pytest.raises(ValueError):
            editor.parse_editor(json.dumps({"cards": [dict(slug=s, reason=None, **CARD) for s in slugs]}), ["a", "b"])


def _groups():
    pages = [("instance-tunnel", "zone-juniper"), ("instance-hall", "zone-juniper"),
             ("zone-juniper", None), ("instance-chapel", "zone-elsewhere")]
    catalog = build_page_catalog([{"entity_id": key, "entity_type": key.split("-")[0],
                                   "parent_zone_id": parent} for key, parent in pages])
    names = dict(zip(catalog.page_types, ["Tunnel", "Hall", "Juniper Grove", "Chapel"], strict=True))
    kinds = {key: "dungeon" for key, parent in pages if parent}
    for invalid in ({}, {**kinds, "instance-hall": "raid"}):
        with pytest.raises(ValueError):
            editor.members_from_catalog(catalog, names, invalid)
    return editor.members_from_catalog(catalog, names, kinds, {"zone-juniper": "grove"})


def test_only_explicit_links_and_scopes():
    group, standalone = _groups()
    assert [m["slug"] for m in group] == ["grove", "hall", "tunnel"]
    assert len(standalone) == 1 and standalone[0]["parent_zone_id"] == "zone-elsewhere"
    assert editor.preview_group(group)["writers"]["zone-juniper"] == editor.writer_message("Juniper Grove", "outdoor")
    with pytest.raises(ValueError):
        editor.preview_group(group + standalone)


def _client(tmp_path, monkeypatch):
    calls, records, results = [], {}, {}
    ledger = SimpleNamespace(path=tmp_path / "mock.json", campaign_id="offline",
                             operation=lambda run, key: records.get(key))
    atomic_json(ledger.path, {"campaign_id": "offline"})
    execution = {"profile": editor.TRIAL_WEB_EXECUTION_PROFILE, "allow_web": True,
                 "requested_model": editor.CODEX_MODEL, "reasoning_effort": editor.AAG_COMPARISON_EFFORT,
                 "cli_version": editor.AAG_COMPARISON_CLI_VERSION, "executable_sha256": editor.AAG_COMPARISON_CLI_SHA256,
                 "response_schema_enforced": False, "comparison_response_format": "json"}

    def verify(path, *, expected_request_fingerprint):
        result = results[path]
        assert expected_request_fingerprint == result.request_fingerprint
        return result

    def dispatch(*, run_dir, deadline, reservation_tokens, **request):
        key = request["operation_id"]
        assert key not in records
        assert request["role"] == "author" and request["output_schema"] == {} and reservation_tokens == 2_500_000
        brief = request["payload"]["user_brief"]
        assert list(request["payload"]) == ["user_brief"]
        if key.endswith("-edit"):
            if client.interrupt:
                raise RuntimeError("Stopped before editor")
            cards = json.loads(brief.removeprefix(editor.EDITOR_C))
            assert all(c["description"] == CARD["description"] for c in cards)
            value = {"cards": [dict(slug=c["slug"], reason=None, **CARD) for c in cards]}
            value["cards"][0]["description"] += " "
        else:
            value = CARD
        calls.append(key)
        request.update(execution=execution, ledger_path=str(ledger.path.resolve()),
                       absolute_deadline=deadline, session_token_reservation=reservation_tokens)
        path = run_dir / "model-operations" / key / "codex-response-receipt.json"
        atomic_json(path.parent / "codex-request.json", request)
        atomic_json(path.parent / "codex-web-result.json", value)
        atomic_json(path, value)
        records[key] = {"status": "completed", "fingerprint": digest(request)}
        results[path] = editor.WebSessionResult({"response": json.dumps(value)}, {}, path, digest(request), (), False)
        return results[path]

    monkeypatch.setattr(editor, "verify_saved_web_session", verify)
    client = SimpleNamespace(execution_record=lambda: execution, run_json=dispatch, ledger=ledger,
                             calls=calls, records=records, interrupt=True)
    return client


def test_resume_and_cold_replay(tmp_path, monkeypatch):
    group, standalone = _groups()
    client = _client(tmp_path, monkeypatch)
    args = dict(client=client, run_dir=tmp_path / "first", run_id="test", deadline=time.time() + 100)
    with pytest.raises(RuntimeError, match="Stopped before editor"):
        editor.prepare_group(group, **args)
    assert len(client.calls) == 3
    with pytest.raises(ResearchRuntimeError, match="deadline"):
        editor.prepare_group(group, **{**args, "deadline": args["deadline"] + 5})
    client.interrupt = False
    result = editor.prepare_group(group, **args)
    assert result["changes"] == {"zone-juniper": True, "instance-hall": False, "instance-tunnel": False}
    assert result["warnings"] == [{"member_id": "zone-juniper", "issue": "reason_change_mismatch"}]
    assert editor.prepare_group(group, **args) == result
    assert len(client.calls) == 4
    editor.prepare_group(standalone, **{**args, "run_dir": tmp_path / "second"})
    assert len(set(client.calls)) == len(client.calls) == 6
    editor.verify_group(result, base_dir=tmp_path, verify_native=False)
    result["edits"]["instance-hall"]["description"] = "A substituted edit."
    with pytest.raises(ResearchRuntimeError, match="replay"):
        editor.verify_group(result, base_dir=args["run_dir"])
    path = args["run_dir"] / result["operations"][0]["receipt_path"]
    path.write_bytes(b"altered receipt")
    with pytest.raises(ResearchRuntimeError, match="replay"):
        editor.prepare_group(group, **args)
    assert len(client.calls) == 6


def test_no_redispatch_after_uncertain_outcome(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.ledger.operation = lambda *_: {"status": "dispatched"}
    with pytest.raises(OutcomeUnknown):
        editor.prepare_group(_groups()[1], client=client, run_dir=tmp_path, run_id="test", deadline=time.time() + 60)
    assert not client.calls
