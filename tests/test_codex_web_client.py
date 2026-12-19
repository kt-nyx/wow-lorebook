from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import time
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from pipeline.aag import execution as aag_execution
from pipeline.aag import gazetteer_clients
from pipeline.aag.contracts import AagTrialSelection
from pipeline.ai import codex_research_client as restricted
from pipeline.ai import codex_web_client as direct_web
from pipeline.ai.codex_image_inputs import PreparedImageAssetV1
from pipeline.ai.codex_web_client import (
    SOURCE_URL_OMISSION,
    SOURCE_URL_SANITATION,
    TRIAL_PROFILE,
    TRIAL_WEB_EXECUTION_PROFILE,
    CodexWebClient,
    WebSessionOutputError,
    verify_saved_web_session,
)
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import OutcomeUnknown, ResearchRuntimeError, canonical_bytes

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}},
          "required": ["text"], "additionalProperties": False}


def prepared_attachment(tmp_path, *, ordinal=1):
    stream = io.BytesIO()
    Image.new("RGB", (24, 16), (ordinal * 20, 60, 90)).save(stream, format="PNG")
    data = stream.getvalue()
    path = tmp_path / f"source-{ordinal}.png"
    path.write_bytes(data)
    asset = PreparedImageAssetV1(id=f"image-{ordinal:02d}", bytes_sha256=sha256(data).hexdigest(),
        byte_length=len(data), mime_type="image/png", width=24, height=16)
    return {"asset": asset.model_dump(mode="json"), "path": str(path.resolve())}


class WebRunner:
    def __init__(self, *, tool="web_search", malformed=False, timeout=False, terminal=True,
                 input_tokens=80_000, output_tokens=20_000, source_details=True):
        self.tool, self.malformed = tool, malformed
        self.timeout, self.terminal = timeout, terminal
        self.input_tokens, self.output_tokens = input_tokens, output_tokens
        self.source_details = source_details
        self.dispatches = []

    def __call__(self, args, **kwargs):
        assert kwargs["shell"] is False
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, (restricted.QUALIFIED_DESKTOP_CLI_VERSION + "\n").encode(), b"")
        if args[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(args, 0, b"Logged in using ChatGPT\n", b"")
        if args[-2:] == ["debug", "models"]:
            return subprocess.CompletedProcess(args, 0, canonical_bytes({"models": [{"slug": restricted.CODEX_MODEL,
                "tool_mode": "code_mode_only", "apply_patch_tool_type": "freeform",
                "experimental_supported_tools": ["example"], "supported_reasoning_levels": [{"effort": "medium"}]}]}), b"")
        assert args[1:3] == ["--no-daemon", "exec"]
        final_path = Path(args[args.index("--output-last-message") + 1])
        instructions_arg = next(arg for arg in args if arg.startswith("model_instructions_file="))
        instructions = Path(json.loads(instructions_arg.split("=", 1)[1])).read_text(encoding="utf-8")
        self.dispatches.append({"argv": args, "payload": json.loads(kwargs["input"]), "instructions": instructions,
                               "timeout": kwargs["timeout"]})
        text = "not JSON" if self.malformed else json.dumps({"text": "A quiet valley beneath steep, wooded slopes."})
        if self.terminal:
            final_path.write_text(text, encoding="utf-8")
        events = [{"type": "thread.started", "thread_id": "native-web-test"}, {"type": "turn.started"}]
        if self.tool:
            item = {"id": "web-1", "type": self.tool, "query": "quiet valley"}
            events.append({"type": "item.started", "item": item})
            full = {**item, **({"action": {"type": "open_page", "url": "https://example.org/valley"},
                               "results": [{"url": "https://example.org/valley"}]} if self.source_details else {})}
            events.append({"type": "item.completed", "item": full})
        events.append({"type": "item.completed", "item": {"type": "agent_message", "id": "thinking",
            "text": "I found a useful source."}})
        if self.terminal:
            events.extend([
                {"type": "item.completed", "item": {"type": "agent_message", "id": "final", "text": text}},
                {"type": "turn.completed", "usage": {"input_tokens": self.input_tokens,
                    "cached_input_tokens": 300, "output_tokens": self.output_tokens, "reasoning_output_tokens": 10}},
            ])
        raw = b"\n".join(canonical_bytes(event) for event in events) + b"\n"
        if self.timeout:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"], output=raw, stderr=b"partial stderr")
        return subprocess.CompletedProcess(args, 0, raw, b"")


def make_client(tmp_path, monkeypatch, runner=None, **settings):
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"web native binary fixture")
    monkeypatch.setattr(restricted, "QUALIFIED_DESKTOP_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "auth-home"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-project-secret-fixture-only")
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "web-tests", max_calls=30, max_tokens=8_000_000)
    ledger.attach_run("one", max_calls=30, max_tokens=8_000_000)
    runner = runner or WebRunner()
    return CodexWebClient(ledger, executable=executable, runner=runner, **settings), ledger, runner


def invoke(client, tmp_path, **options):
    return client.run_json(run_id="one", operation_id="author-0", role="author", instructions="Describe the place.",
        payload={"subject": "fictional valley"}, output_schema=SCHEMA, run_dir=tmp_path / "run", **options)


def test_gazetteer_pinned_clients_and_structured_replay(tmp_path, monkeypatch):
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"gazetteer binary fixture")
    for module in (restricted, direct_web, gazetteer_clients):
        monkeypatch.setattr(module, "AAG_COMPARISON_CLI_SHA256", sha256(exe.read_bytes()).hexdigest())
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "auth-home"))
    monkeypatch.setattr(gazetteer_clients, "discover_codex_executable", lambda: exe)
    assert gazetteer_clients.gazetteer_executable() == exe
    wrong = tmp_path / "different.exe"
    wrong.write_bytes(b"different")
    with pytest.raises(ResearchRuntimeError, match="matching pinned"):
        gazetteer_clients.gazetteer_executable(wrong)
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "gazetteer", max_calls=10, max_tokens=8_000_000)
    ledger.attach_run("one", max_calls=10, max_tokens=8_000_000)
    runner = WebRunner(input_tokens=1000, output_tokens=100)
    model = {"slug": restricted.CODEX_MODEL, "supports_search_tool": True,
             "supported_reasoning_levels": [{"effort": "high"}]}

    def run(args, **kwargs):
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, restricted.AAG_COMPARISON_CLI_VERSION.encode(), b"")
        if args[-2:] == ["debug", "models"]:
            assert args[1] == "--no-daemon"
            return subprocess.CompletedProcess(args, 0, canonical_bytes({"models": [model]}), b"")
        result = runner(args, **kwargs)
        if args[1:3] == ["--no-daemon", "exec"] and runner.tool:
            lines = result.stdout.splitlines()
            lines.insert(2, canonical_bytes({"type": "item.completed",
                "item": {"type": "tool_call", "id": "item_0", "tool": "webrun"}}))
            result.stdout = b"\n".join(lines) + b"\n"
        return result

    with monkeypatch.context() as patch:
        patch.setattr(restricted.subprocess, "run", run)
        clients = gazetteer_clients.build_clients(ledger, executable=exe)
        model["supports_search_tool"] = False
        with pytest.raises(ResearchRuntimeError, match="advertise native web search"):
            gazetteer_clients.build_clients(ledger, executable=exe)
    creative = clients["creative"].execution_record()
    assert creative["comparison_response_format"] == "json"
    assert creative["response_schema_enforced"] is False
    for name, profile, tool in [("checker", direct_web.GAZETTEER_CHECKER_PROFILE, "web_search"),
                                ("reader", direct_web.GAZETTEER_READER_PROFILE, None)]:
        runner.tool = tool
        client = clients[name]
        record = client.execution_record()
        assert record["profile"] == profile and record["response_schema_enforced"] is True
        assert record["requested_model"] == "gpt-6.2-sol" and record["reasoning_effort"] == "high"
        with pytest.raises(ResearchRuntimeError, match="require direct execution"):
            client._base.perform_model_turn({}, operation_id=name, run_id="one", run_dir=tmp_path, role=name)
        arguments = dict(run_id="one", operation_id=name, role=name, instructions="Check facts.",
            payload={"subject": "fictional valley"}, output_schema=SCHEMA, run_dir=tmp_path / "run")
        result = client.run_json(**arguments)
        argv = runner.dispatches[-1]["argv"]
        assert "--output-schema" in argv
        assert ('web_search="live"' if tool else 'web_search="disabled"') in argv
        saved = verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
        assert saved.value == result.value and len(saved.source_events) == int(bool(tool))
        assert client.run_json(**arguments).replayed
        with monkeypatch.context() as patch:
            patch.setattr(direct_web, "AAG_COMPARISON_CLI_SHA256", "0" * 64)
            with pytest.raises(ResearchRuntimeError, match="unqualified execution profile"):
                verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
    assert len(runner.dispatches) == 2
    with pytest.raises(ValueError, match="exact structured profile"):
        CodexWebClient(ledger, executable=exe, runner=run, execution_profile=direct_web.GAZETTEER_READER_PROFILE)


@pytest.mark.parametrize(("response_format", "with_images", "final"), [
    ("prose", False, "A quiet valley beneath steep, wooded slopes.\n\nSource: https://example.org/valley"),
    ("json", False, '{"description":"A quiet valley.","sources":["https://example.org/valley"],"uncertainty":null}'),
    ("json", True, '{"description":"A quiet valley."'),
])
def test_mainline_comparison_uses_literal_brief_and_exact_reply(tmp_path, monkeypatch, response_format, with_images, final):
    brief = "Describe the valley’s atmosphere."
    value = {"response": final}
    images = [prepared_attachment(tmp_path)] if with_images else None
    dispatches = []

    def runner(argv, **kwargs):
        if argv[-1] == "--version":
            return subprocess.CompletedProcess(argv, 0, restricted.AAG_COMPARISON_CLI_VERSION.encode(), b"")
        if argv[-2:] == ["debug", "models"]:
            catalog = {"models": [{"slug": restricted.CODEX_MODEL, "supported_reasoning_levels": [{"effort": "high"}]}]}
            return subprocess.CompletedProcess(argv, 0, canonical_bytes(catalog), b"")
        if argv[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(argv, 0, b"Logged in using ChatGPT\n", b"")
        assert argv[1:3] == ["--no-daemon", "exec"]
        assert 'model_reasoning_effort="high"' in argv and 'web_search="live"' in argv
        assert "--output-schema" not in argv
        assert not any(arg.startswith("model_instructions_file=") for arg in argv)
        assert kwargs["input"] == brief.encode("utf-8")
        assert argv.count("-i") == int(with_images)
        if images:
            staged = Path(argv[argv.index("-i") + 1])
            assert staged.read_bytes() == Path(images[0]["path"]).read_bytes()
        dispatches.append(argv)
        Path(argv[argv.index("--output-last-message") + 1]).write_bytes(final.encode("utf-8"))
        events = [
            {"type": "item.completed", "item": {"type": "web_search", "id": "web-1",
                "action": {"type": "open_page", "url": "https://example.org/valley"}}},
            {"type": "item.completed", "item": {"type": "agent_message", "id": "final", "text": final}},
            {"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 200}},
        ]
        return subprocess.CompletedProcess(argv, 0, b"\n".join(map(canonical_bytes, events)) + b"\n", b"")

    fixture_hash = sha256(b"web native binary fixture").hexdigest()
    monkeypatch.setattr(restricted, "AAG_COMPARISON_CLI_SHA256", fixture_hash)
    monkeypatch.setattr(direct_web, "AAG_COMPARISON_CLI_SHA256", fixture_hash)
    writer, ledger, _ = make_client(tmp_path, monkeypatch, runner, reasoning_effort="high",
        execution_profile=direct_web.IMAGE_WEB_EXECUTION_PROFILE if with_images else TRIAL_WEB_EXECUTION_PROFILE,
        trial_profile=None if with_images else TRIAL_PROFILE,
        comparison_response_format=response_format)
    arguments = dict(run_id="one", operation_id="first", role="author", instructions="Record only",
        payload={"user_brief": brief}, output_schema={}, run_dir=tmp_path / "run", input_images=images)
    with pytest.raises(ValueError, match="Invalid fresh AAG comparison author request"):
        writer.run_json(**{**arguments, "output_schema": SCHEMA})
    result = writer.run_json(**arguments)
    assert result.value == value
    saved = verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
    assert saved.value == value
    assert bool(saved.image_delivery) == with_images
    assert writer.run_json(**arguments).replayed
    assert len(dispatches) == 1
    assert len(json.loads(ledger.path.read_bytes())["operations"]) == 1


class WriterModelRunner(WebRunner):
    def __call__(self, args, **kwargs):
        result = super().__call__(args, **kwargs)
        if args[-2:] == ["debug", "models"]:
            catalog = json.loads(result.stdout)
            catalog["models"].append({**catalog["models"][0], "slug": restricted.EXPERIMENTAL_WRITER_MODEL})
            return subprocess.CompletedProcess(args, 0, canonical_bytes(catalog), b"")
        return result


def test_experimental_writer_dispatch_and_cold_replay_keep_exact_model(tmp_path, monkeypatch):
    client, ledger, runner = make_client(tmp_path, monkeypatch,
        WriterModelRunner(tool=None, input_tokens=1000, output_tokens=200),
        model=restricted.EXPERIMENTAL_WRITER_MODEL, allow_web=False,
        writer_model_experiment=restricted.WRITER_MODEL_EXPERIMENT)
    options = dict(run_id="one", operation_id="writer-0", role="diagnostic_writer",
        instructions="Describe this place.", payload={"subject": "fictional valley"},
        output_schema=SCHEMA, run_dir=tmp_path / "run")
    result = client.run_json(**options)
    record = client.execution_record()
    assert record["writer_model_experiment"] == restricted.WRITER_MODEL_EXPERIMENT
    assert record["requested_model"] == restricted.EXPERIMENTAL_WRITER_MODEL
    assert not record["allow_web"] and not result.source_events
    args = runner.dispatches[0]["argv"]
    assert args[args.index("--model") + 1] == restricted.EXPERIMENTAL_WRITER_MODEL
    assert any(arg == 'web_search="disabled"' for arg in args)
    assert client.run_json(**options).replayed
    assert verify_saved_web_session(result.receipt_path,
        expected_request_fingerprint=result.request_fingerprint).value == result.value
    assert len(runner.dispatches) == 1 and len(json.loads(ledger.path.read_bytes())["operations"]) == 1
    client._base.writer_model_experiment = None
    with pytest.raises(ResearchRuntimeError, match="profile changed"):
        client.run_json(**options)


@pytest.mark.parametrize("role", ["author", "reader", "checker", "research"])
def test_experimental_writer_cannot_be_used_as_other_role(tmp_path, monkeypatch, role):
    client, ledger, runner = make_client(tmp_path, monkeypatch, WriterModelRunner(tool=None),
        model=restricted.EXPERIMENTAL_WRITER_MODEL, allow_web=False,
        writer_model_experiment=restricted.WRITER_MODEL_EXPERIMENT)
    with pytest.raises(ValueError, match="diagnostic writer role"):
        client.run_json(run_id="one", operation_id="writer-0", role=role,
            instructions="Describe this place.", payload={}, output_schema=SCHEMA, run_dir=tmp_path / "run")
    assert not runner.dispatches and not json.loads(ledger.path.read_bytes())["operations"]


def test_experimental_writer_cannot_enable_native_web(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="disable native web"):
        make_client(tmp_path, monkeypatch, WriterModelRunner(), model=restricted.EXPERIMENTAL_WRITER_MODEL,
            writer_model_experiment=restricted.WRITER_MODEL_EXPERIMENT)


def test_default_writer_profile_omits_experiment_metadata(tmp_path, monkeypatch):
    client, _, _ = make_client(tmp_path, monkeypatch)
    assert "writer_model_experiment" not in client.execution_record()
    assert client.model == restricted.CODEX_MODEL


def test_direct_web_accepts_real_tools_and_session_aggregate_without_host_bridge(tmp_path, monkeypatch):
    client, ledger, runner = make_client(tmp_path, monkeypatch)
    result = invoke(client, tmp_path)
    assert result.value["text"].startswith("A quiet valley")
    assert result.usage["input_tokens"] == 80_000  # Bigger than old one-decision 48k.
    assert result.usage["output_tokens"] == 20_000  # Not the old final-only 10k cap.
    assert len(result.source_events) == 1  # Started/completed deduplicated.
    assert result.source_events[0]["origin"] == "native_observed_event"
    assert runner.dispatches[0]["instructions"] == "Describe the place."
    assert runner.dispatches[0]["payload"] == {"subject": "fictional valley"}
    assert any(arg == 'web_search="live"' for arg in runner.dispatches[0]["argv"])
    assert client._base.isolation_settings["web_search"] == "disabled"
    assert ledger.operation("one", "author-0")["reserved_tokens"] == 500_000
    assert ledger.operation("one", "author-0")["input_tokens"] == 80_000
    assert not ledger.summary()["blocked"]


def test_web_result_replay_and_cold_verification_dispatch_nothing(tmp_path, monkeypatch):
    client, ledger, runner = make_client(tmp_path, monkeypatch)
    original = invoke(client, tmp_path)
    replay = invoke(client, tmp_path)
    assert replay.replayed and len(runner.dispatches) == 1
    cold = verify_saved_web_session(original.receipt_path, expected_request_fingerprint=original.request_fingerprint)
    assert cold.value == original.value
    assert len(json.loads(ledger.path.read_bytes())["operations"]) == 1


def test_cold_verifier_rejects_tampered_normalized_value(tmp_path, monkeypatch):
    client, _, _ = make_client(tmp_path, monkeypatch)
    result = invoke(client, tmp_path)
    path = result.receipt_path.parent / "codex-web-result.json"
    value = json.loads(path.read_bytes())
    value["value"]["text"] = "Different public words"
    path.write_text(json.dumps(value))
    with pytest.raises(ResearchRuntimeError, match="normalized"):
        verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)


@pytest.mark.parametrize("tool", ["command_execution", "file_change", "mcp_tool_call", "collab_tool_call"])
def test_forbidden_tool_keeps_known_usage_and_stops_profile(tmp_path, monkeypatch, tool):
    client, ledger, _ = make_client(tmp_path, monkeypatch, WebRunner(tool=tool))
    with pytest.raises(WebSessionOutputError, match="unqualified tool") as caught:
        invoke(client, tmp_path)
    assert caught.value.usage["input_tokens"] == 80_000
    assert ledger.operation("one", "author-0")["status"] == "completed"
    assert ledger.summary()["blocked"]


def test_reader_profile_disables_web_and_uses_ordinary_prompt_reservation(tmp_path, monkeypatch):
    client, ledger, runner = make_client(tmp_path, monkeypatch, WebRunner(tool=None, input_tokens=1000, output_tokens=200), allow_web=False)
    result = invoke(client, tmp_path)
    assert not result.source_events
    assert any(arg == 'web_search="disabled"' for arg in runner.dispatches[0]["argv"])
    assert ledger.operation("one", "author-0")["reserved_tokens"] < 500_000


def test_reader_rejects_native_web_with_known_usage(tmp_path, monkeypatch):
    client, ledger, _ = make_client(tmp_path, monkeypatch, WebRunner(input_tokens=1000, output_tokens=200), allow_web=False)
    with pytest.raises(WebSessionOutputError, match="unqualified tool"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["input_tokens"] == 1000


def test_completed_malformed_output_does_not_become_unknown(tmp_path, monkeypatch):
    client, ledger, _ = make_client(tmp_path, monkeypatch, WebRunner(malformed=True))
    with pytest.raises(WebSessionOutputError, match="valid JSON"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"
    assert not ledger.summary()["blocked"]


def test_partial_timeout_preserves_bytes_unknown_reservation_and_never_redispatches(tmp_path, monkeypatch):
    client, ledger, runner = make_client(tmp_path, monkeypatch, WebRunner(timeout=True, terminal=False))
    with pytest.raises(OutcomeUnknown):
        invoke(client, tmp_path)
    operation = ledger.operation("one", "author-0")
    assert operation["status"] == "outcome_unknown" and operation["reserved_tokens"] == 500_000
    receipt = json.loads((tmp_path / "run/model-operations/author-0/codex-response-receipt.json").read_bytes())
    assert b"thread.started" in base64.b64decode(receipt["stdout_base64"])
    assert base64.b64decode(receipt["stderr_base64"]) == b"partial stderr"
    with pytest.raises(OutcomeUnknown):
        invoke(client, tmp_path)
    assert len(runner.dispatches) == 1


def test_timeout_with_terminal_usage_is_known_failed_output(tmp_path, monkeypatch):
    client, ledger, _ = make_client(tmp_path, monkeypatch, WebRunner(timeout=True))
    with pytest.raises(WebSessionOutputError, match="process"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["input_tokens"] == 80_000
    assert ledger.operation("one", "author-0")["status"] == "completed"


def test_aggregate_overage_retains_all_usage_and_stops_campaign(tmp_path, monkeypatch):
    client, ledger, _ = make_client(tmp_path, monkeypatch, WebRunner(input_tokens=510_000))
    with pytest.raises(WebSessionOutputError, match="aggregate"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["input_tokens"] == 510_000
    assert ledger.summary()["blocked"]


def test_optional_native_source_details_are_not_fabricated(tmp_path, monkeypatch):
    client, _, _ = make_client(tmp_path, monkeypatch, WebRunner(source_details=False))
    result = invoke(client, tmp_path)
    assert "results" not in result.source_events[0]
    assert "original_text" not in result.source_events[0]


def test_changed_settings_cannot_reuse_operation(tmp_path, monkeypatch):
    client, _, _ = make_client(tmp_path, monkeypatch)
    invoke(client, tmp_path)
    with pytest.raises(ResearchRuntimeError, match="request/settings changed"):
        invoke(client, tmp_path, deadline=time.time() + 600)


def test_old_parser_still_rejects_native_web():
    raw = b'\n'.join(canonical_bytes(event) for event in [
        {"type": "item.completed", "item": {"id": "x", "type": "web_search", "query": "x"}},
        {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
    ])
    with pytest.raises(ResearchRuntimeError, match="unexpected native tool"):
        restricted.parse_exec_jsonl(raw)


def test_scoped_hold_release_preserves_parent_other_roles_and_originals(tmp_path):
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "holds", max_calls=10, max_tokens=1000)
    ledger.attach_run("parent", max_calls=10, max_tokens=1000)
    ledger.protect("parent", "aag-round-0-reader", 1, tokens_per_call=100)
    ledger.protect("parent", "guide-body", 2, tokens_per_call=100)
    ledger.release_protection("parent", "aag-round-0-reader", reason="Author returned a known null outcome")
    ledger.release_protection("parent", "aag-round-0-reader", reason="Exact repeat")
    ledger.protect("parent", "aag-round-0-reader", 1, tokens_per_call=100)
    value = json.loads(ledger.path.read_bytes())
    assert value["runs"]["parent"]["status"] == "active"
    assert value["runs"]["parent"]["protected_calls"]["aag-round-0-reader"] == {"original": 1, "remaining": 0, "tokens_per_call": 100}
    assert value["runs"]["parent"]["protected_calls"]["guide-body"]["remaining"] == 2
    assert len(value["protection_releases"]) == 1 and value["operations"] == {}


def test_active_role_hold_cannot_be_released(tmp_path):
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "holds", max_calls=10, max_tokens=1000)
    ledger.attach_run("parent", max_calls=10, max_tokens=1000)
    ledger.protect("parent", "aag-reader", 2, tokens_per_call=100)
    ledger.reserve("parent", "reader", "fpr", "aag-reader", input_tokens=100, output_tokens=0, metadata={})
    ledger.mark_dispatched("parent", "reader")
    with pytest.raises(OutcomeUnknown):
        ledger.release_protection("parent", "aag-reader", reason="Unsafe while active")


@pytest.mark.parametrize("setting,value", [("model", "unqualified-model"),
                                          ("reasoning_effort", "unqualified-effort")])
def test_direct_effective_model_settings_cannot_escape_frozen_profile(tmp_path, monkeypatch, setting, value):
    client, ledger, runner = make_client(tmp_path, monkeypatch)
    setattr(client, setting, value)
    with pytest.raises(ResearchRuntimeError, match="profile changed"):
        invoke(client, tmp_path)
    assert not runner.dispatches
    assert ledger.operation("one", "author-0") is None


@pytest.mark.parametrize("usage", [{"input_tokens": 49_000, "output_tokens": 200},
                                    {"input_tokens": 1000, "output_tokens": 11_000}])
def test_reader_individual_usage_ceilings_survive_large_aggregate_reservation(tmp_path, monkeypatch, usage):
    client, ledger, _ = make_client(tmp_path, monkeypatch, WebRunner(tool=None, **usage), allow_web=False)
    with pytest.raises(WebSessionOutputError, match="individual") as caught:
        invoke(client, tmp_path, reservation_tokens=60_000)
    assert not caught.value.repairable
    assert ledger.operation("one", "author-0")["input_tokens"] == usage["input_tokens"]
    assert ledger.operation("one", "author-0")["output_tokens"] == usage["output_tokens"]


# Structural regression fixture only: the failed historical receipt redacted the
# original URL, so this synthetic opaque path does not reconstruct those bytes.
STRUCTURAL_THUMBNAIL = "https://images.openai.com/static-rsc-1/asset_sk-SyntheticOpaqueAsset1234567890"


class ThumbnailRunner(WebRunner):
    def __init__(self, mutate=None, *, thumbnail=STRUCTURAL_THUMBNAIL, index=12):
        super().__init__(tool=None)
        self.mutate, self.thumbnail, self.index = mutate, thumbnail, index

    def __call__(self, args, **kwargs):
        result = super().__call__(args, **kwargs)
        if "--no-daemon" not in args:
            return result
        events = [json.loads(line) for line in result.stdout.splitlines()]
        entry = {"type": "text_result", "ref_id": "fixture0", "url": "https://example.org/fictional",
                 "title": "Structural fixture", "snippet": "Fictional structural fixture, not source evidence.",
                 "domain": "example.org"}
        results = [dict(entry) for _ in range(self.index + 1)]
        results[self.index]["thumbnail_url"] = self.thumbnail
        events.insert(2, {"type": "item.completed", "item": {"type": "web_search", "id": "call_" + "a" * 32,
            "action": {"type": "search", "query": "fictional fixture"}, "query": "fictional fixture", "results": results}})
        stderr = b""
        if self.mutate is not None:
            stderr = self.mutate(events) or b""
        final = next(event["item"]["text"] for event in reversed(events)
                     if event.get("type") == "item.completed" and event.get("item", {}).get("id") == "final")
        Path(args[args.index("--output-last-message") + 1]).write_text(final, encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, b"\n".join(canonical_bytes(event) for event in events) + b"\n", stderr)


def make_trial_client(tmp_path, monkeypatch, runner=None):
    return make_client(tmp_path, monkeypatch, runner or ThumbnailRunner(),
                       execution_profile=TRIAL_WEB_EXECUTION_PROFILE, trial_profile=TRIAL_PROFILE)


@pytest.mark.parametrize("index,authority", [(0, "images.openai.com"), (12, "images.openai.com:443"), (17, "images.openai.com")])
def test_trial_omits_only_qualified_complete_thumbnail_leaf_and_cold_verifies(tmp_path, monkeypatch, index, authority):
    thumbnail = STRUCTURAL_THUMBNAIL.replace("images.openai.com", authority)
    client, ledger, runner = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(thumbnail=thumbnail, index=index))
    result = invoke(client, tmp_path)
    receipt = json.loads(result.receipt_path.read_bytes())
    assert receipt["schema_version"] == "aag_web_receipt.v2" and receipt["redacted"] is False
    evidence = receipt["source_url_sanitation"]
    assert len(evidence["entries"]) == 1
    entry = evidence["entries"][0]
    assert entry["event_index"] == 2 and entry["json_pointer"] == f"/item/results/{index}/thumbnail_url"
    assert entry["original_byte_sha256"] == sha256(thumbnail.encode()).hexdigest()
    assert entry["reason"] == SOURCE_URL_SANITATION
    assert result.source_events[0]["results"][index]["thumbnail_url"].startswith(SOURCE_URL_OMISSION)
    assert result.source_events[0]["results"][index]["url"] == "https://example.org/fictional"
    for path in result.receipt_path.parent.iterdir():
        assert thumbnail.encode() not in path.read_bytes()
    assert verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint).value == result.value
    assert invoke(client, tmp_path).replayed and len(runner.dispatches) == 1
    assert ledger.operation("one", "author-0")["input_tokens"] == 80_000


def test_trial_observed_batched_search_shape_sanitizes_and_cold_replays(tmp_path, monkeypatch):
    # The actual failed native event used action.queries (two strings), with
    # item.query still a string. Only the structure is reused: the URL remains
    # synthetic and cannot reconstruct the redacted historical original.
    def mutate(events):
        events[2]["item"]["action"] = {"type": "search", "queries": ["fictional fixture", "fictional second query"]}
    client, _, runner = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(mutate))
    result = invoke(client, tmp_path)
    assert result.source_events[0]["action"]["queries"] == ["fictional fixture", "fictional second query"]
    assert isinstance(result.source_events[0]["query"], str)
    receipt = json.loads(result.receipt_path.read_bytes())
    assert receipt["redacted"] is False and receipt["sanitation_rejected"] is False
    assert receipt["source_url_sanitation"]["entries"][0]["json_pointer"] == "/item/results/12/thumbnail_url"
    assert result.source_events[0]["results"][12]["thumbnail_url"].startswith(SOURCE_URL_OMISSION)
    assert STRUCTURAL_THUMBNAIL.encode() not in base64.b64decode(receipt["stdout_base64"])
    assert verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint).value == result.value
    assert invoke(client, tmp_path).replayed and len(runner.dispatches) == 1


@pytest.mark.parametrize("queries", [[], [""], ["   "], ["fictional", 2], "fictional", None])
def test_trial_batched_search_shape_remains_strict(tmp_path, monkeypatch, queries):
    def mutate(events):
        events[2]["item"]["action"] = {"type": "search", "queries": queries}
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(mutate))
    with pytest.raises(WebSessionOutputError, match="redaction"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"


def test_v1_and_global_scanner_keep_rejecting_same_structural_thumbnail(tmp_path, monkeypatch):
    assert restricted._redacted(STRUCTURAL_THUMBNAIL.encode())[1]
    client, ledger, runner = make_client(tmp_path, monkeypatch, ThumbnailRunner())
    with pytest.raises(WebSessionOutputError, match="redaction"):
        invoke(client, tmp_path)
    receipt_path = tmp_path / "run/model-operations/author-0/codex-response-receipt.json"
    old = receipt_path.read_bytes()
    assert "schema_version" not in json.loads(old)
    with pytest.raises(WebSessionOutputError, match="redaction"):
        invoke(client, tmp_path)
    assert receipt_path.read_bytes() == old and len(runner.dispatches) == 1
    assert ledger.operation("one", "author-0")["status"] == "completed"


@pytest.mark.parametrize("thumbnail", [
    STRUCTURAL_THUMBNAIL.replace("https:", "http:"),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "images.openai.com.evil.test"),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "user@images.openai.com"),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "images.openai.com@evil.test"),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "images.openai.com:444"),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "images.openai.com:0443"),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "images.openai.com."),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "images%2eopenai.com"),
    STRUCTURAL_THUMBNAIL.replace("images.openai.com", "images.openai.com\\evil.test"),
    STRUCTURAL_THUMBNAIL.replace("static-rsc-1", "static-rsc-2"),
    STRUCTURAL_THUMBNAIL + "?source=fixture",
    STRUCTURAL_THUMBNAIL + "#fragment",
    STRUCTURAL_THUMBNAIL + "/extra",
    STRUCTURAL_THUMBNAIL + "%0a",
    STRUCTURAL_THUMBNAIL + "\n",
    STRUCTURAL_THUMBNAIL.replace("/asset_", "/../asset_"),
    STRUCTURAL_THUMBNAIL.replace("/asset_", '/access_token="fixture-secret"asset_'),
    STRUCTURAL_THUMBNAIL.replace("/asset_", "/Bearer fixture-secret-value asset_"),
])
def test_trial_rejects_other_url_or_credential_shapes_and_keeps_charge(tmp_path, monkeypatch, thumbnail):
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(thumbnail=thumbnail))
    with pytest.raises(WebSessionOutputError, match="redaction") as caught:
        invoke(client, tmp_path)
    assert caught.value.usage["input_tokens"] == 80_000
    assert ledger.operation("one", "author-0")["status"] == "completed"


def _mutate_unqualified_thumbnail(events, kind):
    event = events[2]
    item = event["item"]
    result = item["results"][12]
    if kind == "ordinary_url":
        result["url"] = result.pop("thumbnail_url")
    elif kind == "unknown_result_field":
        result["other_thumbnail_url"] = result.pop("thumbnail_url")
    elif kind == "unknown_item_field":
        item["other"] = True
    elif kind == "unknown_event_field":
        event["other"] = True
    elif kind == "unknown_action_field":
        item["action"]["other"] = True
    elif kind == "unknown_result_shape":
        result["type"] = "image_result"
    elif kind == "unknown_id":
        item["id"] = "web-1"
    elif kind == "unknown_action":
        item["action"]["type"] = "other"
    elif kind == "updated_event":
        event["type"] = "item.updated"
    elif kind == "missing_result_field":
        result.pop("ref_id")
    elif kind == "nested_result":
        result["other"] = {"thumbnail_url": result.pop("thumbnail_url")}


@pytest.mark.parametrize("kind", ["ordinary_url", "unknown_result_field", "unknown_item_field", "unknown_event_field",
    "unknown_action_field", "unknown_result_shape", "unknown_id", "unknown_action", "updated_event", "missing_result_field", "nested_result"])
def test_trial_does_not_sanitize_unqualified_leaf_or_native_shape(tmp_path, monkeypatch, kind):
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(lambda events: _mutate_unqualified_thumbnail(events, kind)))
    with pytest.raises(WebSessionOutputError, match="redaction"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"


@pytest.mark.parametrize("location", ["agent", "final", "stderr", "unknown_field", "reasoning"])
def test_trial_thumbnail_exception_never_covers_other_output_material(tmp_path, monkeypatch, location):
    def mutate(events):
        if location == "agent":
            events[3]["item"]["text"] = STRUCTURAL_THUMBNAIL
        elif location == "final":
            events[-2]["item"]["text"] = json.dumps({"text": STRUCTURAL_THUMBNAIL})
        elif location == "stderr":
            return STRUCTURAL_THUMBNAIL.encode()
        elif location == "reasoning":
            events.insert(3, {"type": "item.completed", "item": {"type": "reasoning", "text": STRUCTURAL_THUMBNAIL}})
        else:
            events[0]["unknown"] = STRUCTURAL_THUMBNAIL
        return None
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(mutate))
    with pytest.raises(WebSessionOutputError, match="redaction"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"


@pytest.mark.parametrize("location", ["instructions", "payload", "schema"])
def test_trial_input_scanning_is_unchanged_and_dispatches_nothing(tmp_path, monkeypatch, location):
    client, ledger, runner = make_trial_client(tmp_path, monkeypatch)
    args = {"instructions": "Describe the place.", "payload": {"subject": "fictional"}, "output_schema": SCHEMA}
    if location == "instructions":
        args["instructions"] = STRUCTURAL_THUMBNAIL
    elif location == "payload":
        args["payload"] = {"thumbnail_url": STRUCTURAL_THUMBNAIL}
    else:
        args["output_schema"] = {**SCHEMA, "description": STRUCTURAL_THUMBNAIL}
    with pytest.raises(ResearchRuntimeError, match="credential-shaped"):
        client.run_json(run_id="one", operation_id="input", role="author", run_dir=tmp_path / "run", **args)
    assert not runner.dispatches and ledger.operation("one", "input") is None


@pytest.mark.parametrize("location", ["thumbnail", "agent", "stderr", "final", "unknown", "escaped_marker"])
def test_trial_rejects_preexisting_model_markers(tmp_path, monkeypatch, location):
    def mutate(events):
        if location == "thumbnail":
            events[2]["item"]["results"][12]["thumbnail_url"] = SOURCE_URL_OMISSION + ":unbound"
        elif location in {"agent", "escaped_marker"}:
            events[3]["item"]["text"] = SOURCE_URL_OMISSION
        elif location == "final":
            events[-2]["item"]["text"] = json.dumps({"text": SOURCE_URL_OMISSION})
        elif location == "stderr":
            return SOURCE_URL_OMISSION.encode()
        else:
            events[0]["unknown"] = SOURCE_URL_OMISSION
        return None
    class EscapingRunner(ThumbnailRunner):
        def __call__(self, args, **kwargs):
            result = super().__call__(args, **kwargs)
            if location == "escaped_marker" and "--no-daemon" in args:
                return subprocess.CompletedProcess(args, 0, result.stdout.replace(SOURCE_URL_OMISSION.encode(),
                    b"\\u005f\\u005fAAG_SOURCE_URL_OMITTED_V2__"), result.stderr)
            return result
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch, EscapingRunner(mutate,
        thumbnail="https://images.openai.com/static-rsc-1/ordinaryasset"))
    with pytest.raises(WebSessionOutputError, match="omission marker"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"


def test_trial_host_origin_cannot_be_overwritten_by_native_item(tmp_path, monkeypatch):
    def mutate(events):
        events[2]["item"]["origin"] = "model_claimed_source_capture"
    client, _, _ = make_trial_client(tmp_path, monkeypatch,
        ThumbnailRunner(mutate, thumbnail="https://images.openai.com/static-rsc-1/ordinaryasset"))
    result = invoke(client, tmp_path)
    assert result.source_events[0]["origin"] == "native_observed_event"


@pytest.mark.parametrize("change", ["digest", "missing_entry", "pointer", "event", "original_digest", "event_digest", "duplicate", "unknown_field"])
def test_trial_cold_and_replay_reject_mismatched_sanitation_maps(tmp_path, monkeypatch, change):
    client, _, runner = make_trial_client(tmp_path, monkeypatch)
    result = invoke(client, tmp_path)
    receipt = json.loads(result.receipt_path.read_bytes())
    evidence = receipt["source_url_sanitation"]
    if change == "digest":
        evidence["transformed_stdout_sha256"] = "0" * 64
    elif change == "missing_entry":
        evidence["entries"] = []
    elif change == "pointer":
        evidence["entries"][0]["json_pointer"] = "/item/results/0/thumbnail_url"
    elif change == "event":
        evidence["entries"][0]["event_index"] = 0
    elif change == "original_digest":
        evidence["entries"][0]["original_byte_sha256"] = "0" * 64
    elif change == "event_digest":
        evidence["entries"][0]["transformed_event_sha256"] = "0" * 64
    elif change == "duplicate":
        evidence["entries"].append(dict(evidence["entries"][0]))
    else:
        evidence["entries"][0]["unknown"] = "unqualified"
    receipt["source_url_sanitation_sha256"] = sha256(canonical_bytes(evidence)).hexdigest()
    result.receipt_path.write_bytes(canonical_bytes(receipt))
    for action in (lambda: verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint),
                   lambda: invoke(client, tmp_path)):
        with pytest.raises(ResearchRuntimeError, match="sanitation|unbound"):
            action()
    assert len(runner.dispatches) == 1


def test_trial_cold_verification_rescans_stderr_even_with_forged_redacted_flag(tmp_path, monkeypatch):
    client, _, _ = make_trial_client(tmp_path, monkeypatch)
    result = invoke(client, tmp_path)
    receipt = json.loads(result.receipt_path.read_bytes())
    raw = STRUCTURAL_THUMBNAIL.encode()
    receipt.update({"stderr_base64": base64.b64encode(raw).decode(), "stderr_sha256": sha256(raw).hexdigest(), "redacted": False})
    result.receipt_path.write_bytes(canonical_bytes(receipt))
    with pytest.raises(WebSessionOutputError, match="credential-shaped"):
        verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)


@pytest.mark.parametrize("settings", [
    {"execution_profile": TRIAL_WEB_EXECUTION_PROFILE},
    {"execution_profile": TRIAL_WEB_EXECUTION_PROFILE, "trial_profile": "unknown"},
    {"execution_profile": TRIAL_WEB_EXECUTION_PROFILE, "trial_profile": TRIAL_PROFILE, "allow_web": False},
    {"trial_profile": TRIAL_PROFILE}, {"execution_profile": "unknown"},
    {"execution_profile": ""},
])
def test_trial_profile_requires_explicit_matching_opt_in(tmp_path, monkeypatch, settings):
    with pytest.raises(ValueError, match="profile|selector"):
        make_client(tmp_path, monkeypatch, **settings)


@pytest.mark.parametrize("policy", ["aag_web_author.v11", "aag_web_author.v12", "aag_web_author.v13"])
def test_trial_factories_settings_copy_preserve_explicit_selection_and_reader_v1(tmp_path, monkeypatch, policy):
    initial, ledger, runner = make_client(tmp_path, monkeypatch)
    real_client = CodexWebClient
    monkeypatch.setattr(aag_execution, "CodexWebClient", lambda *args, **kwargs: real_client(*args, runner=runner, **kwargs))
    selection = AagTrialSelection(purpose_policy=policy)
    web, reader = aag_execution.build_direct_aag_clients(ledger, executable=initial._base.executable, trial_selection=selection)
    default_web, default_reader = aag_execution.build_direct_aag_clients(ledger, executable=initial._base.executable)
    assert reader.execution_record() == default_reader.execution_record()
    assert "trial_profile" not in default_web.execution_record()
    assert web.execution_record() == {**default_web.execution_record(), "profile": TRIAL_WEB_EXECUTION_PROFILE,
        "trial_profile": TRIAL_PROFILE, "source_url_sanitation": SOURCE_URL_SANITATION}
    guide_web, guide_reader = aag_execution.build_aag_clients(SimpleNamespace(client=initial._base, ledger=ledger),
        trial_selection=selection)
    assert guide_web.execution_record() == web.execution_record() and guide_reader.execution_record() == reader.execution_record()
    profiles = {"web": web.execution_record(), "reader": reader.execution_record()}
    options = aag_execution.client_settings_from_profiles(profiles, trial_selection=selection)
    assert options["trial_selection"] == selection
    inspected = aag_execution.inspect_client_settings(options)
    assert inspected["trial_selection"] == selection.model_dump(mode="json")
    assert inspected["web_profile"] == TRIAL_WEB_EXECUTION_PROFILE
    path = tmp_path / "aag-execution.json"
    path.write_bytes(canonical_bytes({"identity": {"schema_version": "aag_web_execution_state.v1", "client_profiles": profiles,
        "trial_selection": selection.model_dump(mode="json")}}))
    assert aag_execution.load_execution_settings(path) == options
    restored_web, restored_reader = aag_execution.build_direct_aag_clients(ledger, **options)
    assert restored_web.execution_record() == web.execution_record() and restored_reader.execution_record() == reader.execution_record()
    legacy_profiles = {"web": default_web.execution_record(), "reader": default_reader.execution_record()}
    assert "trial_selection" not in aag_execution.client_settings_from_profiles(legacy_profiles)
    with pytest.raises(ValueError, match="qualified"):
        aag_execution.client_settings_from_profiles(profiles)
    with pytest.raises(ValueError, match="qualified"):
        aag_execution.client_settings_from_profiles(legacy_profiles, trial_selection=selection)
    for role, field, value in [("web", "source_url_sanitation", "unqualified"), ("web", "trial_profile", "unqualified"),
                               ("reader", "source_url_sanitation", SOURCE_URL_SANITATION)]:
        altered = deepcopy(profiles)
        altered[role][field] = value
        with pytest.raises(ValueError, match="qualified"):
            aag_execution.client_settings_from_profiles(altered, trial_selection=selection)
    record = json.loads(path.read_bytes())
    del record["identity"]["trial_selection"]
    path.write_bytes(canonical_bytes(record))
    with pytest.raises(ValueError, match="qualified"):
        aag_execution.load_execution_settings(path)


def test_trial_rejects_duplicate_keys_instead_of_discarding_hidden_credentials(tmp_path, monkeypatch):
    class DuplicateRunner(ThumbnailRunner):
        def __call__(self, args, **kwargs):
            result = super().__call__(args, **kwargs)
            if "--no-daemon" not in args:
                return result
            return subprocess.CompletedProcess(args, 0, result.stdout.replace(b'"query":"fictional fixture"',
                b'"query":"sk-OtherCredential1234567890","query":"fictional fixture"'), result.stderr)
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch, DuplicateRunner())
    with pytest.raises(WebSessionOutputError, match="redaction|unsupported"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"


@pytest.mark.parametrize("outer", [
    rb'{"type":"thread.started","debug":"\u0073k-SyntheticSecret1234567890","debug":"safe"}',
    rb'{"type":"thread.started","debug":"\u0073k-SyntheticSecret1234567890","debu\u0067":"safe"}',
    rb'{"type":"thread.started","debug":"discarded ordinary text","debug":"safe"}',
])
def test_trial_cold_content_rejects_outer_duplicates_independent_of_failure_flag(tmp_path, monkeypatch, outer):
    class OuterDuplicateRunner(ThumbnailRunner):
        def __call__(self, args, **kwargs):
            result = super().__call__(args, **kwargs)
            if "--no-daemon" not in args:
                return result
            lines = result.stdout.splitlines()
            lines[0] = outer
            return subprocess.CompletedProcess(args, 0, b"\n".join(lines) + b"\n", b"")

    client, ledger, runner = make_trial_client(tmp_path, monkeypatch,
        OuterDuplicateRunner(thumbnail="https://images.openai.com/static-rsc-1/ordinary"))
    with pytest.raises(WebSessionOutputError):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"
    path = tmp_path / "run/model-operations/author-0/codex-response-receipt.json"
    receipt = json.loads(path.read_bytes())
    assert receipt["sanitation_rejected"] is True and receipt["redacted"] is False
    assert not (path.parent / "codex-web-result.json").exists()
    receipt["sanitation_rejected"] = False
    path.write_bytes(canonical_bytes(receipt))
    request = json.loads((path.parent / "codex-request.json").read_bytes())
    # Check content directly: a missing successful-result artifact must not be
    # the reason cold verification rejects the previously failed invocation.
    with pytest.raises(ResearchRuntimeError, match="Saved native event contains ambiguous JSON"):
        direct_web._validate_recorded_result(request, receipt, path, replayed=True)
    with pytest.raises(ResearchRuntimeError, match="Saved native event contains ambiguous JSON"):
        verify_saved_web_session(path, expected_request_fingerprint=receipt["request_fingerprint"])
    with pytest.raises(ResearchRuntimeError, match="Saved native event contains ambiguous JSON"):
        invoke(client, tmp_path)
    assert len(runner.dispatches) == 1


@pytest.mark.parametrize("outer", [
    rb'{"type":"thread.started","debug":"\u0073k-SyntheticSecret1234567890"}',
    rb'{"type":"thread.started","debug":"access_token=\"synthetic-secret\""}',
])
def test_trial_cold_map_validation_rescans_decoded_outer_credentials(outer):
    evidence = {"schema_version": "aag_source_url_sanitation.v1", "rule": SOURCE_URL_SANITATION,
        "entries": [], "transformed_stdout_sha256": sha256(outer).hexdigest()}
    receipt = {"source_url_sanitation": evidence, "source_url_sanitation_sha256": sha256(canonical_bytes(evidence)).hexdigest()}
    with pytest.raises(ResearchRuntimeError, match="Saved native event contains ambiguous JSON or prohibited decoded material"):
        direct_web._validate_sanitation_map(outer, receipt)


def test_comparison_web_marker_requires_real_web_action_and_never_counts_as_source():
    marker = {"type": "item.completed", "item": {"id": "item_1", "type": "tool_call", "tool": "webrun"}}
    search = {"type": "item.completed", "item": {"id": "item_2", "type": "web_search", "action": {"type": "search"}}}

    def parse(*items, web=True, comparison=True):
        raw = b"\n".join(map(canonical_bytes, [
            *items, {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}},
            {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 10}}]))
        return direct_web.parse_web_exec_jsonl(raw, allow_web=web,
            execution_profile=direct_web.TRIAL_WEB_EXECUTION_PROFILE, plain_final=comparison)

    assert parse(marker, search) == parse(search)
    for bad in (dict(marker, type="item.started"),
                dict(marker, item=dict(marker["item"], tool="shell")),
                dict(marker, item=dict(marker["item"], args={})),
                dict(marker, item=dict(marker["item"], id=""))):
        with pytest.raises(WebSessionOutputError, match="unqualified tool"):
            parse(bad, search)
    for args, opts in [((marker,), {}), ((marker, search), {"web": False}),
                       ((marker, search), {"comparison": False})]:
        with pytest.raises(WebSessionOutputError, match="unqualified tool"):
            parse(*args, **opts)


def test_v1_outer_duplicate_interpretation_is_unchanged():
    raw = (b'{"type":"thread.started","debug":"discarded ordinary text","debug":"safe"}\n'
        + canonical_bytes({"type": "item.completed", "item": {"type": "agent_message", "text": '{"text":"Safe."}'}})
        + b"\n" + canonical_bytes({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 10}}))
    assert direct_web.parse_web_exec_jsonl(raw, allow_web=True)[0] == {"text": "Safe."}


@pytest.mark.parametrize("location", ["agent", "final", "final_file"])
@pytest.mark.parametrize("text", [
    r'{"text":"\u0073k-SyntheticSecret1234567890","text":"A quiet valley."}',
    r'{"text":"\u005f_AAG_SOURCE_URL_OMITTED_V2__","text":"A quiet valley."}',
    '{"text":"Discarded ordinary text","text":"A quiet valley."}',
])
def test_trial_rejects_embedded_json_duplicates_before_discard_and_on_cold_replay(tmp_path, monkeypatch, location, text):
    class EmbeddedJsonRunner(ThumbnailRunner):
        def __call__(self, args, **kwargs):
            result = super().__call__(args, **kwargs)
            if "--no-daemon" not in args:
                return result
            events = [json.loads(line) for line in result.stdout.splitlines()]
            final = '{"text":"A quiet valley."}'
            for event in events:
                item = event.get("item", {})
                if item.get("id") == "final":
                    item["text"] = text if location == "final" else final
                elif item.get("id") == "thinking" and location == "agent":
                    item["text"] = text
            Path(args[args.index("--output-last-message") + 1]).write_text(
                text if location in {"final", "final_file"} else final, encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, b"\n".join(canonical_bytes(event) for event in events) + b"\n", b"")

    client, ledger, runner = make_trial_client(tmp_path, monkeypatch, EmbeddedJsonRunner())
    with pytest.raises(WebSessionOutputError):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"
    path = tmp_path / "run/model-operations/author-0/codex-response-receipt.json"
    receipt = json.loads(path.read_bytes())
    fingerprint = receipt["request_fingerprint"]
    # Cold verification checks the bytes independently of the host failure flag.
    receipt["sanitation_rejected"] = False
    path.write_bytes(canonical_bytes(receipt))
    with pytest.raises(ResearchRuntimeError):
        verify_saved_web_session(path, expected_request_fingerprint=fingerprint)
    with pytest.raises(ResearchRuntimeError):
        invoke(client, tmp_path)
    assert len(runner.dispatches) == 1


@pytest.mark.parametrize("text", [r'{"text":"\u0073k-SyntheticSecret1234567890"}',
                                  r'{"text":"access_token=\"synthetic-secret\""}'])
def test_trial_rejects_decoded_credential_in_valid_intermediate_agent_json(tmp_path, monkeypatch, text):
    def mutate(events):
        events[3]["item"]["text"] = text
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(mutate))
    with pytest.raises(WebSessionOutputError):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"


def test_trial_rejects_input_omission_marker(tmp_path, monkeypatch):
    client, ledger, runner = make_trial_client(tmp_path, monkeypatch)
    with pytest.raises(ResearchRuntimeError, match="credential-shaped"):
        client.run_json(run_id="one", operation_id="input", role="author", run_dir=tmp_path / "run",
            instructions="Describe the place.", payload={"thumbnail_url": SOURCE_URL_OMISSION}, output_schema=SCHEMA)
    assert not runner.dispatches and ledger.operation("one", "input") is None


def test_trial_multiple_omissions_bind_each_leaf_and_empty_maps_are_valid(tmp_path, monkeypatch):
    def mutate(events):
        events[2]["item"]["results"][0]["thumbnail_url"] = STRUCTURAL_THUMBNAIL
    client, _, _ = make_trial_client(tmp_path, monkeypatch, ThumbnailRunner(mutate))
    result = invoke(client, tmp_path)
    receipt = json.loads(result.receipt_path.read_bytes())
    assert len(receipt["source_url_sanitation"]["entries"]) == 2
    assert result.source_events[0]["results"][0]["thumbnail_url"] != result.source_events[0]["results"][12]["thumbnail_url"]
    verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
    second = tmp_path / "ordinary"
    second.mkdir()
    client, _, _ = make_trial_client(second, monkeypatch, ThumbnailRunner(thumbnail="https://images.openai.com/static-rsc-1/ordinary"))
    result = invoke(client, second)
    assert json.loads(result.receipt_path.read_bytes())["source_url_sanitation"]["entries"] == []
    verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)


@pytest.mark.parametrize("rebind_receipt", [False, True])
def test_cold_and_replay_reject_unqualified_actual_dispatch(tmp_path, monkeypatch, rebind_receipt):
    client, _, runner = make_client(tmp_path, monkeypatch)
    result = invoke(client, tmp_path)
    dispatch_path = result.receipt_path.parent / "codex-dispatch.json"
    dispatch = json.loads(dispatch_path.read_bytes())
    dispatch["argv"] = ["different.exe", "exec", "--sandbox", "danger-full-access"]
    dispatch_path.write_bytes(canonical_bytes(dispatch))
    if rebind_receipt:
        receipt = json.loads(result.receipt_path.read_bytes())
        receipt["dispatch_sha256"] = sha256(canonical_bytes(dispatch)).hexdigest()
        result.receipt_path.write_bytes(canonical_bytes(receipt))
    with pytest.raises(ResearchRuntimeError, match="dispatch differs"):
        verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
    with pytest.raises(ResearchRuntimeError, match="dispatch differs"):
        invoke(client, tmp_path)
    assert len(runner.dispatches) == 1


def test_dispatch_receipt_binds_original_temporary_paths_without_requiring_files(tmp_path, monkeypatch):
    client, _, _ = make_client(tmp_path, monkeypatch)
    result = invoke(client, tmp_path)
    dispatch_path = result.receipt_path.parent / "codex-dispatch.json"
    dispatch = json.loads(dispatch_path.read_bytes())
    assert not Path(dispatch["working_directory"]).exists()
    verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
    original = dispatch["working_directory"]
    replacement = original + "-different"
    dispatch["working_directory"] = replacement
    dispatch["argv"] = [part.replace(original, replacement).replace(
        Path(original).as_posix(), Path(replacement).as_posix()) for part in dispatch["argv"]]
    dispatch_path.write_bytes(canonical_bytes(dispatch))
    with pytest.raises(ResearchRuntimeError, match="dispatch differs"):
        verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)


def test_malformed_terminal_usage_is_unknown_and_keeps_reservation(tmp_path, monkeypatch):
    class InvalidUsageRunner(WebRunner):
        def __call__(self, args, **kwargs):
            result = super().__call__(args, **kwargs)
            if "--no-daemon" not in args:
                return result
            events = [json.loads(line) for line in result.stdout.splitlines()]
            events[-1]["usage"] = [1]
            return subprocess.CompletedProcess(args, 0, b"\n".join(canonical_bytes(e) for e in events), b"")

    client, ledger, runner = make_client(tmp_path, monkeypatch, InvalidUsageRunner())
    with pytest.raises(OutcomeUnknown, match="usage object"):
        invoke(client, tmp_path)
    operation = ledger.operation("one", "author-0")
    assert operation["status"] == "outcome_unknown" and operation["reserved_tokens"] == 500_000
    assert ledger.summary()["blocked"]
    with pytest.raises(OutcomeUnknown):
        invoke(client, tmp_path)
    assert len(runner.dispatches) == 1


def test_only_acknowledged_final_protocol_errors_are_repairable(tmp_path, monkeypatch):
    client, _, _ = make_client(tmp_path, monkeypatch, WebRunner(malformed=True))
    with pytest.raises(WebSessionOutputError) as malformed:
        invoke(client, tmp_path)
    assert malformed.value.repairable
    # Execution-policy failures must never acquire the protocol-repair route.
    second = tmp_path / "second"
    second.mkdir()
    client, _, _ = make_client(second, monkeypatch, WebRunner(tool="command_execution"))
    with pytest.raises(WebSessionOutputError) as forbidden:
        invoke(client, second)
    assert not forbidden.value.repairable


def test_acknowledged_schema_error_is_repairable(tmp_path, monkeypatch):
    monkeypatch.setitem(SCHEMA["properties"]["text"], "minLength", 1000)
    client, ledger, _ = make_client(tmp_path, monkeypatch)
    with pytest.raises(WebSessionOutputError, match="schema") as caught:
        invoke(client, tmp_path)
    assert caught.value.repairable
    assert ledger.operation("one", "author-0")["status"] == "completed"


@pytest.mark.parametrize("settings", [{"timeout": True}, {"input_tokens": 510_000}])
def test_malformed_final_does_not_make_failed_execution_repairable(tmp_path, monkeypatch, settings):
    client, _, _ = make_client(tmp_path, monkeypatch, WebRunner(malformed=True, **settings))
    with pytest.raises(WebSessionOutputError) as caught:
        invoke(client, tmp_path)
    assert not caught.value.repairable



class NativeIdEnvelopeRunner(ThumbnailRunner):
    """Synthetic content in the observed CLI envelope; not a source replay."""
    def __init__(self, *, action="search", thumbnail="https://images.openai.com/static-rsc-1/ordinary", fault=None):
        super().__init__(thumbnail=thumbnail)
        self.action, self.fault = action, fault

    def __call__(self, args, **kwargs):
        result = super().__call__(args, **kwargs)
        if "--no-daemon" not in args:
            return result
        events = [json.loads(line) for line in result.stdout.splitlines()]
        item = events[2]["item"]
        actions = {"search": {"type": "search", "queries": ["fictional first", "fictional second"]},
                   "single_search": {"type": "search", "query": "fictional first"},
                   "native_extension": {"type": "future_read", "parameters": {"ref": "fictional"}},
                   "open_page": {"type": "open_page", "url": "https://example.org/fictional"},
                   "find_in_page": {"type": "find_in_page", "pattern": "fictional"}}
        item["action"] = actions[self.action]
        # Actual search/find outputs may include sparse text_result siblings;
        # these need no URL exception and remain fully scanned.
        if self.thumbnail.endswith("ordinary"):
            item["results"].append({"type": "text_result", "ref_id": "sparse", "title": "Fictional reference"})
        events.insert(2, {"type": "item.started", "item": {
            "id": item["id"], "type": "web_search", "query": item["query"], "action": {"type": "other"}}})
        lines = []
        for event in events:
            current = event.get("item", {})
            if current.get("type") != "web_search":
                lines.append(canonical_bytes(event))
                continue
            native = (b'{"id":"item_4","type":"web_search","id":' + canonical_bytes(current["id"])
                + b',"query":' + canonical_bytes(current["query"]) + b',"action":' + canonical_bytes(current["action"]))
            if "results" in current:
                native += b',"results":' + canonical_bytes(current["results"])
            line = b'{"type":' + canonical_bytes(event["type"]) + b',"item":' + native + b'}}'
            lines.append(line)
        raw = b"\n".join(lines) + b"\n"
        if self.fault is not None:
            raw = self.fault(raw)
        return subprocess.CompletedProcess(args, 0, raw, result.stderr)


@pytest.mark.parametrize("action", ["search", "single_search", "open_page", "find_in_page", "native_extension"])
def test_trial_observed_duplicate_native_ids_normalize_with_cold_unique_receipts(tmp_path, monkeypatch, action):
    client, ledger, runner = make_trial_client(tmp_path, monkeypatch, NativeIdEnvelopeRunner(action=action))
    result = invoke(client, tmp_path)
    assert len(result.source_events) == 1  # Native call identity joins started/completed.
    assert result.source_events[0]["id"] == "call_" + "a" * 32
    assert result.source_events[0]["action"]["type"] == {"single_search": "search", "native_extension": "future_read"}.get(action, action)
    if action == "native_extension":
        assert result.source_events[0]["action"]["parameters"] == {"ref": "fictional"}
    assert result.source_events[0]["origin"] == "native_observed_event"
    receipt = json.loads(result.receipt_path.read_bytes())
    stdout = base64.b64decode(receipt["stdout_base64"])
    assert b'"item_4"' not in stdout
    assert receipt["sanitation_rejected"] is False and receipt["redacted"] is False
    assert receipt["source_url_sanitation"]["entries"] == []
    for line in stdout.splitlines():
        json.loads(line, object_pairs_hook=direct_web._unique_json_object)
    assert verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint).value == result.value
    assert invoke(client, tmp_path).replayed and len(runner.dispatches) == 1
    assert ledger.operation("one", "author-0")["status"] == "completed"


@pytest.mark.parametrize("action", ["search", "single_search"])
def test_trial_observed_id_envelope_still_sanitizes_only_qualified_completed_thumbnail(tmp_path, monkeypatch, action):
    client, _, _ = make_trial_client(tmp_path, monkeypatch, NativeIdEnvelopeRunner(action=action, thumbnail=STRUCTURAL_THUMBNAIL))
    result = invoke(client, tmp_path)
    receipt = json.loads(result.receipt_path.read_bytes())
    assert receipt["sanitation_rejected"] is False and receipt["redacted"] is False
    entry = receipt["source_url_sanitation"]["entries"][0]
    assert entry["event_index"] == 3 and entry["item_id"] == "call_" + "a" * 32
    assert entry["json_pointer"] == "/item/results/12/thumbnail_url"
    assert STRUCTURAL_THUMBNAIL.encode() not in base64.b64decode(receipt["stdout_base64"])
    assert verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint).value == result.value


@pytest.mark.parametrize("fault", [
    lambda raw: raw.replace(b'"item_4"', b'"call_' + b'b' * 32 + b'"'),
    lambda raw: raw.replace(b'"item_4"', b'"item_04"'),
    lambda raw: raw.replace(b'"item_4"', b'"sk-SyntheticSecret1234567890"'),
    lambda raw: raw.replace(b'"item_4"', rb'"\u0073k-SyntheticSecret1234567890"'),
    lambda raw: raw.replace(b'"item_4"', b'"__AAG_SOURCE_URL_OMITTED_V2__"'),
    lambda raw: raw.replace(b'"id":"item_4","type":"web_search"', b'"type":"web_search","id":"item_4"'),
    lambda raw: raw.replace(b'"id":"item_4"', b'"id":"item_3","id":"item_4"'),
    lambda raw: raw.replace(b'"query":"fictional fixture"', b'"query":"ordinary","query":"fictional fixture"'),
    lambda raw: raw.replace(b'"query":"fictional fixture"', rb'"query":"ordinary","qu\u0065ry":"fictional fixture"'),
    lambda raw: raw.replace(b'"type":"other"', b'"type":"other","type":"other"'),
    lambda raw: raw.replace(b'"action":{"type":"other"}', b'"action":[]'),
    lambda raw: raw.replace(b'"type":"item.started"', b'"type":"item.updated"'),
    lambda raw: raw.replace(b'"item":{', b'"extra":"unknown","item":{'),
])
def test_trial_observed_id_exception_rejects_other_duplicates_and_unqualified_pairs(tmp_path, monkeypatch, fault):
    client, ledger, runner = make_trial_client(tmp_path, monkeypatch, NativeIdEnvelopeRunner(fault=fault))
    with pytest.raises(WebSessionOutputError, match="redaction|unsupported"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"
    path = tmp_path / "run/model-operations/author-0/codex-response-receipt.json"
    old = path.read_bytes()
    with pytest.raises(WebSessionOutputError):
        invoke(client, tmp_path)
    assert path.read_bytes() == old and len(runner.dispatches) == 1


@pytest.mark.parametrize("action", ["find_in_page", "native_extension"])
def test_trial_duplicate_id_fix_does_not_expand_unsupported_action_thumbnail_sanitation(tmp_path, monkeypatch, action):
    client, ledger, _ = make_trial_client(tmp_path, monkeypatch,
        NativeIdEnvelopeRunner(action=action, thumbnail=STRUCTURAL_THUMBNAIL))
    with pytest.raises(WebSessionOutputError, match="redaction"):
        invoke(client, tmp_path)
    assert ledger.operation("one", "author-0")["status"] == "completed"


class ImageRunner(WebRunner):
    def __call__(self, args, **kwargs):
        if "--no-daemon" in args:
            images = [Path(args[index + 1]) for index, part in enumerate(args) if part == "-i"]
            metadata = json.loads(kwargs["input"])["attached_images"]
            assert len(images) == len(metadata) > 0
            for path, row in zip(images, metadata, strict=True):
                assert sha256(path.read_bytes()).hexdigest() == row["asset"]["bytes_sha256"]
                assert set(row["asset"]) == {"schema_version", "id", "bytes_sha256", "byte_length",
                                             "mime_type", "width", "height"}
        return super().__call__(args, **kwargs)


@pytest.mark.parametrize("allow_web", [False, True])
def test_direct_images_bind_staged_pixels_and_survive_source_loss_and_archive_copy(tmp_path, monkeypatch, allow_web):
    profile = direct_web.IMAGE_WEB_EXECUTION_PROFILE if allow_web else direct_web.IMAGE_EXECUTION_PROFILE
    runner = ImageRunner(tool="web_search" if allow_web else None, input_tokens=1000, output_tokens=200)
    client, ledger, _ = make_client(tmp_path, monkeypatch, runner, allow_web=allow_web, execution_profile=profile)
    attachments = [prepared_attachment(tmp_path, ordinal=i) for i in (1, 2)]
    result = invoke(client, tmp_path, input_images=attachments)
    assert len(result.image_delivery["attachments"]) == 2
    assert [item["asset_id"] for item in result.image_delivery["attachments"]] == ["image-01", "image-02"]
    assert client.execution_record()["prepared_image_schema"] == "codex_prepared_image.v1"
    assert "path" not in runner.dispatches[0]["payload"]["attached_images"][0]
    expected_reservation = 500_000 if allow_web else client.max_input_tokens + client.max_output_tokens
    assert ledger.operation("one", "author-0")["reserved_tokens"] == expected_reservation
    for item in attachments:
        Path(item["path"]).unlink()
    assert invoke(client, tmp_path, input_images=attachments).replayed
    assert len(runner.dispatches) == 1
    verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
    relocated = tmp_path / "copied-run"
    shutil.copytree(tmp_path / "run", relocated)
    cold = verify_saved_web_session(relocated / "model-operations/author-0/codex-response-receipt.json",
                                   expected_request_fingerprint=result.request_fingerprint)
    assert cold.image_delivery == result.image_delivery
    retained = relocated / cold.image_delivery["attachments"][0]["retained_path"]
    retained.write_bytes(b"changed image")
    with pytest.raises(ResearchRuntimeError, match="image delivery"):
        verify_saved_web_session(cold.receipt_path, expected_request_fingerprint=result.request_fingerprint)


def test_text_reader_rejects_images_before_spending(tmp_path, monkeypatch):
    client, ledger, runner = make_client(tmp_path, monkeypatch,
        WebRunner(tool=None, input_tokens=1000, output_tokens=100), allow_web=False)
    with pytest.raises(ValueError, match="explicit direct image profile"):
        invoke(client, tmp_path, input_images=[prepared_attachment(tmp_path)])
    assert not runner.dispatches and not json.loads(ledger.path.read_bytes())["operations"]


def test_images_reject_private_metadata_corrupt_bytes_and_undersized_reservations(tmp_path, monkeypatch):
    client, ledger, runner = make_client(tmp_path, monkeypatch,
        ImageRunner(tool=None, input_tokens=1000, output_tokens=200), allow_web=False,
        execution_profile=direct_web.IMAGE_EXECUTION_PROFILE)
    attachment = prepared_attachment(tmp_path)
    unsafe = deepcopy(attachment)
    unsafe["asset"]["source_url"] = "https://example.org/private-scene-name"
    with pytest.raises(ValueError):
        invoke(client, tmp_path, input_images=[unsafe])
    with pytest.raises(ValueError, match="full input and output guard"):
        invoke(client, tmp_path, input_images=[attachment], reservation_tokens=30_000)
    retained = tmp_path / "run/model-operations/author-0/input-images" / (attachment["asset"]["bytes_sha256"] + ".png")
    retained.write_bytes(b"changed image")
    with pytest.raises(ValueError, match="bound asset"):
        invoke(client, tmp_path, input_images=[attachment])
    assert not runner.dispatches and not json.loads(ledger.path.read_bytes())["operations"]


def test_direct_image_cold_replay_rejects_extra_native_image_even_rebound_dispatch_receipt(tmp_path, monkeypatch):
    client, _, runner = make_client(tmp_path, monkeypatch,
        ImageRunner(tool=None, input_tokens=1000, output_tokens=200), allow_web=False,
        execution_profile=direct_web.IMAGE_EXECUTION_PROFILE)
    result = invoke(client, tmp_path, input_images=[prepared_attachment(tmp_path)])
    dispatch_path = result.receipt_path.parent / "codex-dispatch.json"
    dispatch = json.loads(dispatch_path.read_bytes())
    dispatch["argv"][-1:-1] = ["-i", "unrecorded.png"]
    dispatch_path.write_bytes(canonical_bytes(dispatch))
    receipt = json.loads(result.receipt_path.read_bytes())
    receipt["dispatch_sha256"] = sha256(canonical_bytes(dispatch)).hexdigest()
    result.receipt_path.write_bytes(canonical_bytes(receipt))
    with pytest.raises(ResearchRuntimeError, match="dispatch differs"):
        verify_saved_web_session(result.receipt_path, expected_request_fingerprint=result.request_fingerprint)
    assert len(runner.dispatches) == 1
