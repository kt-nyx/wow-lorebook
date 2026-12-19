"""The Codex bridge retains host tool control and never hides failed executions."""

from __future__ import annotations

import base64
import json
import subprocess
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pipeline.ai import codex_research_client as codex
from pipeline.ai.config import AISettings
from pipeline.ai.json_client import CodexJSONSession
from pipeline.ai.turns import ModelTurn, ResearchResponseError, build_response_body
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.models import (
    BoundaryCheckPayload,
    PageBriefPayload,
    SourceReviewPayload,
    schema_for_model,
)
from pipeline.research.runtime import (
    OutcomeUnknown,
    ResearchRuntimeError,
    RunState,
    canonical_bytes,
)


def _body(*, tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    tool = {"type": "function", "name": "submit", "description": "Submit the final object", "strict": True,
            "parameters": {"type": "object", "properties": {"ok": {"type": "boolean"}},
                           "required": ["ok"], "additionalProperties": False}}
    body = build_response_body(instructions="Use supplied evidence, never native tools.",
                               input_items=[{"role": "user", "content": "Evidence supplied here"}],
                               response_schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
                               schema_name="function_only", tools=tools or [tool], model=codex.CODEX_MODEL,
                               reasoning_effort="medium", service_tier="codex_subscription", max_output_tokens=100)
    body["tool_choice"] = "required"
    return body


def _pixel_input(tmp_path):
    import io

    from PIL import Image

    from pipeline.research.visual_evidence import ImageAssetV1

    buffer = io.BytesIO()
    Image.new("RGB", (48, 32), "orange").save(buffer, format="PNG")
    data = buffer.getvalue()
    h = sha256(data).hexdigest()
    path = tmp_path / "pixel-input.png"
    path.write_bytes(data)
    asset = ImageAssetV1(id="img-discriminator", bytes_sha256=h, byte_length=len(data), mime_type="image/png",
        width=48, height=32, source_id="synthetic:test", file_title="Synthetic test", file_page_id=1,
        file_revision_id="synthetic-v1", source_url="synthetic:pixel-test", acquisition_sha256=h,
        metadata_sha256=h, caption=None, representation="synthetic", reported_original_sha1=None,
        reported_original_size=None)
    return {"asset": asset.model_dump(mode="json"), "path": str(path)}, data


class Runner:
    def __init__(self, *, errors: list[dict[str, Any]] | None = None,
                 action: dict[str, Any] | None = None, stderr: bytes = b"", timeout: bool = False,
                 returncode: int = 0, malformed_final: bool = False, login: str = "ChatGPT",
                 input_tokens: int = 40, interrupted_start_only: bool = False) -> None:
        self.errors, self.action = errors or [], action or {"name": "submit", "arguments": {"ok": True}}
        self.stderr, self.timeout, self.returncode = stderr, timeout, returncode
        self.malformed_final, self.login = malformed_final, login
        self.input_tokens = input_tokens
        self.interrupted_start_only = interrupted_start_only
        self.dispatches: list[dict[str, Any]] = []
        self.process_calls: list[tuple[list[str], int | None]] = []

    def __call__(self, arguments: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert kwargs["shell"] is False
        self.process_calls.append((arguments, kwargs.get("creationflags")))
        if arguments[-1] == "--version":
            return subprocess.CompletedProcess(arguments, 0, (codex.QUALIFIED_CLI_VERSION + "\n").encode(), b"")
        if arguments[-2:] == ["login", "status"]:
            return subprocess.CompletedProcess(arguments, 0, f"Logged in using {self.login}\n".encode(), b"")
        if arguments[-2:] == ["debug", "models"]:
            catalog = {"models": [{"slug": codex.CODEX_MODEL, "tool_mode": "code_mode_only",
                                   "apply_patch_tool_type": "freeform", "experimental_supported_tools": ["literature"],
                                   "supported_reasoning_levels": [{"effort": "medium"}]}]}
            return subprocess.CompletedProcess(arguments, 0, canonical_bytes(catalog), b"")
        assert "exec" in arguments
        assert not any("API_KEY" in name or "ACCESS_TOKEN" in name for name in kwargs["env"])
        schema_path = Path(arguments[arguments.index("--output-schema") + 1])
        final_path = Path(arguments[arguments.index("--output-last-message") + 1])
        assert not final_path.exists()
        catalog_path = next(value.split("=", 1)[1] for value in arguments if value.startswith("model_catalog_json="))
        catalog = json.loads(Path(json.loads(catalog_path)).read_text(encoding="utf-8"))
        instructions_path = next(value.split("=", 1)[1] for value in arguments if value.startswith("model_instructions_file="))
        self.dispatches.append({"argv": arguments, "schema": json.loads(schema_path.read_text(encoding="utf-8")),
                                "prompt": json.loads(kwargs["input"]), "catalog": catalog,
                                "instructions": Path(json.loads(instructions_path)).read_text(encoding="utf-8"),
                                "cwd": kwargs["cwd"], "timeout": kwargs["timeout"]})
        if self.timeout:
            raise subprocess.TimeoutExpired(arguments, kwargs["timeout"])
        if self.interrupted_start_only:
            events = [{"type": "thread.started", "thread_id": "test"}, {"type": "turn.started"}]
            return subprocess.CompletedProcess(arguments, 0xC000013A,
                b"\n".join(canonical_bytes(event) for event in events) + b"\n", b"")
        result = {"action": self.action}
        text = "not JSON" if self.malformed_final else json.dumps(result)
        final_path.write_text(text, encoding="utf-8")
        events = [{"type": "thread.started", "thread_id": "test"}, *self.errors,
                  {"type": "item.completed", "item": {"type": "agent_message", "id": "done", "text": text}},
                  {"type": "turn.completed", "usage": {"input_tokens": self.input_tokens, "cached_input_tokens": 10,
                     "cache_write_input_tokens": 0, "output_tokens": 20, "reasoning_output_tokens": 5}}]
        stdout = b"\n".join(canonical_bytes(event) for event in events) + b"\n"
        return subprocess.CompletedProcess(arguments, self.returncode, stdout, self.stderr)


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Runner | None = None, **settings):
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"native binary fixture")
    monkeypatch.setattr(codex, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "auth-home"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-project-secret-fixture-only")
    monkeypatch.setenv("CODEX_API_KEY", "sk-other-secret-fixture-only")
    ledger = CodexCampaignLedger(tmp_path / "subscription.json", "test", max_calls=20, max_tokens=100_000)
    ledger.attach_run("one", max_calls=20, max_tokens=100_000)
    fake = runner or Runner()
    client = codex.CodexResearchClient(ledger, executable=executable, runner=fake,
                                     input_counter=lambda body: 100, **settings)
    return client, ledger, fake


class WriterModelCatalogRunner(Runner):
    def __call__(self, arguments, **kwargs):
        result = super().__call__(arguments, **kwargs)
        if arguments[-2:] == ["debug", "models"]:
            catalog = json.loads(result.stdout)
            catalog["models"].append({**catalog["models"][0], "slug": codex.EXPERIMENTAL_WRITER_MODEL})
            return subprocess.CompletedProcess(arguments, 0, canonical_bytes(catalog), b"")
        return result


@pytest.mark.parametrize("model,experiment", [
    (codex.EXPERIMENTAL_WRITER_MODEL, None),
    ("another-model", codex.WRITER_MODEL_EXPERIMENT),
    (codex.CODEX_MODEL, codex.WRITER_MODEL_EXPERIMENT),
    (codex.EXPERIMENTAL_WRITER_MODEL, "other-experiment"),
])
def test_writer_model_comparison_requires_exact_opt_in(tmp_path, monkeypatch, model, experiment):
    with pytest.raises(ValueError, match="qualified Codex model"):
        _client(tmp_path, monkeypatch, WriterModelCatalogRunner(), model=model, writer_model_experiment=experiment)


def test_writer_model_comparison_catalog_support_does_not_enable_research_turn(tmp_path, monkeypatch):
    client, _, runner = _client(tmp_path, monkeypatch, WriterModelCatalogRunner(),
        model=codex.EXPERIMENTAL_WRITER_MODEL, writer_model_experiment=codex.WRITER_MODEL_EXPERIMENT)
    assert client.catalog["models"][0]["slug"] == codex.EXPERIMENTAL_WRITER_MODEL
    assert client.execution_record()["writer_model_experiment"] == codex.WRITER_MODEL_EXPERIMENT
    with pytest.raises(ResearchRuntimeError, match="restricted direct execution"):
        client.perform_model_turn(_body(), operation_id="one", run_id="one", run_dir=tmp_path / "run", role="research")
    assert not runner.dispatches


def test_writer_model_comparison_requires_native_catalog_availability(tmp_path, monkeypatch):
    with pytest.raises(ResearchRuntimeError, match="unavailable"):
        _client(tmp_path, monkeypatch, model=codex.EXPERIMENTAL_WRITER_MODEL,
            writer_model_experiment=codex.WRITER_MODEL_EXPERIMENT)


def test_timeout_policy_is_frozen_and_dispatch_clamps_original_deadline(tmp_path, monkeypatch):
    client, _, runner = _client(tmp_path, monkeypatch, timeout_seconds=1800)
    policy = client.execution_record()["request_policy"]
    assert policy == {"schema_version": "native_request_policy.v1", "request_timeout_seconds": 1800,
                      "deadline_policy": "clamp_to_original_absolute_deadline"}
    first = client._execution_digest
    client.timeout_seconds = 600
    assert codex.digest(client.execution_record()) != first
    with pytest.raises(ResearchRuntimeError, match="profile changed"):
        client._current()
    client.timeout_seconds = 1800
    run = tmp_path / "run"
    state = RunState(run, {"test": True}, {"research": 2}, deadline_seconds=60)
    original = state.data["deadline"]
    client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research", state=state)
    assert 0 < runner.dispatches[0]["timeout"] <= 60
    assert json.loads(state.path.read_text())["deadline"] == original
    assert client.execution_record()["request_policy"] == policy
    client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research", state=state)
    assert len(runner.dispatches) == 1
    state.data["deadline"] = 0
    codex.atomic_json(state.path, state.data)
    with pytest.raises(ResearchRuntimeError, match="deadline"):
        client.perform_model_turn(_body(), operation_id="b", run_id="one", run_dir=run, role="research", state=state)
    assert len(runner.dispatches) == 1


@pytest.mark.parametrize("platform,expected", [("nt", 0x08000200), ("posix", 0)])
def test_native_process_policy_is_hidden_and_control_separated_only_on_windows(monkeypatch, platform, expected):
    monkeypatch.setattr(codex, "os", SimpleNamespace(name=platform))
    monkeypatch.setattr(codex.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(codex.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    assert codex.native_process_creation_flags() == expected


def test_process_policy_covers_metadata_generation_and_receipt_replay(tmp_path: Path, monkeypatch) -> None:
    client, _, runner = _client(tmp_path, monkeypatch)
    expected = codex.native_process_creation_flags()
    record = client.execution_record()
    assert record["process_creation_flags"] == expected
    assert record["process_console_policy"] == (
        "windows_no_window_new_process_group" if expected else "platform_default")
    run = tmp_path / "run"
    client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research")
    before = list(runner.process_calls)
    replay = client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research")
    assert replay.replayed and runner.process_calls == before
    assert any(argv[-1:] == ["--version"] for argv, _ in before)
    assert any(argv[-2:] == ["login", "status"] for argv, _ in before)
    assert any(argv[-2:] == ["debug", "models"] for argv, _ in before)
    assert any("exec" in argv for argv, _ in before)
    assert all(flags == expected for _, flags in before)
    request = json.loads((run / "model-operations/a/codex-request.json").read_text(encoding="utf-8"))
    assert request["execution"]["process_creation_flags"] == expected
    client.process_creation_flags ^= 0x00000200
    with pytest.raises(ResearchRuntimeError, match="execution/isolation profile changed"):
        client._current()


def test_console_cancel_start_receipt_stays_unknown_and_is_never_redispatched(tmp_path: Path, monkeypatch) -> None:
    client, ledger, runner = _client(tmp_path, monkeypatch, Runner(interrupted_start_only=True))
    run = tmp_path / "run"
    for operation in ("a", "a", "b"):
        with pytest.raises(OutcomeUnknown):
            client.perform_model_turn(_body(), operation_id=operation, run_id="one", run_dir=run, role="research")
    assert len(runner.dispatches) == 1
    operation = ledger.operation("one", "a")
    assert operation is not None and operation["status"] == "outcome_unknown"
    assert operation["input_tokens"] is None and operation["output_tokens"] is None
    assert ledger.summary()["reported_or_reserved_tokens"] == operation["reserved_tokens"]
    receipt = json.loads((run / "model-operations/a/codex-response-receipt.json").read_text(encoding="utf-8"))
    assert receipt["returncode"] == 0xC000013A and receipt["final_base64"] is None
    assert [json.loads(line)["type"] for line in base64.b64decode(receipt["stdout_base64"]).splitlines()] == [
        "thread.started", "turn.started"]
    assert not (run / "model-operations/a/codex-normalized-turn.json").exists()


def test_native_exec_action_receipt_and_exact_replay_after_original_deadline(tmp_path: Path, monkeypatch) -> None:
    client, ledger, runner = _client(tmp_path, monkeypatch)
    run = tmp_path / "run"
    state = RunState(run, {"mode": "codex"}, {"research": 1}, deadline_seconds=60)
    turn = client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research", state=state)
    before = ledger.summary()
    state.data["deadline"] = 0
    state.path.write_bytes(canonical_bytes(state.data))
    replayed = client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research", state=state)
    assert len(runner.dispatches) == 1 and replayed.replayed
    assert ledger.summary() == before
    assert turn.function_calls[0]["name"] == "submit"
    assert turn.payload["synthetic_responses_mapping"] and turn.payload["provider_reported_model"] is None
    assert turn.payload["native_usage"]["reasoning_output_tokens"] == 5
    assert turn.payload["usage"]["output_tokens_details"]["reasoning_tokens"] == 5
    assert not (run / "model-operations/a/response.json").exists()
    assert (run / "model-operations/a/codex-response-receipt.json").exists()
    assert not any("sk-project" in p.read_text() for p in (run / "model-operations").rglob("*.json"))
    invocation = runner.dispatches[0]
    assert invocation["catalog"]["models"][0]["experimental_supported_tools"] == []
    assert "tool_mode" not in invocation["catalog"]["models"][0]
    assert invocation["catalog"]["models"][0]["apply_patch_tool_type"] is None
    assert "editorial_instructions" not in invocation["prompt"]
    assert "Use supplied evidence" in invocation["instructions"]
    assert Path(invocation["cwd"]).parent != run


def test_only_successfully_recovered_reconnect_is_not_terminal(tmp_path: Path, monkeypatch) -> None:
    client, _, _ = _client(tmp_path, monkeypatch, Runner(errors=[{"type": "error", "message": "Reconnecting... 1/5"}]))
    turn = client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    assert turn.payload["recovered_connection_errors"] == ["Reconnecting... 1/5"]


def _recovered_transport_events() -> list[dict[str, Any]]:
    return [
        *[{"type": "error", "message": f"Reconnecting... {attempt}/5 (workspace routing discovery failed)"}
          for attempt in range(2, 6)],
        {"type": "item.completed", "item": {"id": "item_0", "type": "error",
            "message": "Falling back from WebSockets to HTTPS transport. workspace routing discovery failed"}},
        *[{"type": "error", "message": f"Reconnecting... {attempt}/5 (workspace routing discovery failed)"}
          for attempt in range(1, 5)],
    ]


def test_completed_transport_fallback_is_audited_and_receipt_replays_without_native_calls(tmp_path: Path, monkeypatch) -> None:
    client, ledger, runner = _client(tmp_path, monkeypatch, Runner(errors=_recovered_transport_events()))
    run = tmp_path / "run"
    real_parse = codex.parse_exec_jsonl
    monkeypatch.setattr(codex, "parse_exec_jsonl", lambda _: (_ for _ in ()).throw(ResearchRuntimeError("Old parser rejection")))
    with pytest.raises(OutcomeUnknown, match="Old parser rejection"):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research")
    assert ledger.operation("one", "a")["status"] == "outcome_unknown"
    assert ledger.summary()["reported_or_reserved_tokens"] == 200
    receipt_path = run / "model-operations/a/codex-response-receipt.json"
    receipt_before = receipt_path.read_bytes()
    monkeypatch.setattr(codex, "parse_exec_jsonl", real_parse)

    def forbidden_dispatch(*_args, **_kwargs):
        raise AssertionError("Receipt replay must not invoke native Codex")

    client.runner = forbidden_dispatch
    turn = client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research")
    expected = [event.get("message", event.get("item", {}).get("message")) for event in _recovered_transport_events()]
    assert turn.replayed and len(runner.dispatches) == 1
    assert turn.payload["recovered_connection_errors"] == expected
    assert turn.function_calls[0]["name"] == "submit"
    assert receipt_path.read_bytes() == receipt_before
    assert (run / "model-operations/a/codex-normalized-turn.json").is_file()
    assert ledger.operation("one", "a")["status"] == "completed"
    summary = ledger.summary()
    assert summary["blocked"] is None and summary["charged_or_reserved_calls"] == 1
    assert summary["reported_or_reserved_tokens"] == 60


@pytest.mark.parametrize("mutation", [
    "unrelated", "post_completion", "started", "updated", "turn_failed", "missing_completion", "duplicate_completion",
    "native_tool", "native_io", "quota", "credit", "billing", "auth", "unauthorized", "forbidden", "api_key", "permission",
    "invalid_usage", "invalid_cached_usage", "invalid_action", "mismatched_final",
])
def test_transport_fallback_does_not_hide_execution_or_output_failures(tmp_path: Path, monkeypatch, mutation: str) -> None:
    client, ledger, _ = _client(tmp_path, monkeypatch, Runner(errors=_recovered_transport_events()))
    run = tmp_path / "run"
    client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research")
    receipt_path = run / "model-operations/a/codex-response-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    events = [json.loads(line) for line in base64.b64decode(receipt["stdout_base64"]).splitlines()]
    fallback = next(event for event in events if event.get("item", {}).get("type") == "error")
    if mutation == "unrelated":
        fallback["item"]["message"] = "Workspace read failed"
    elif mutation == "post_completion":
        events.remove(fallback)
        events.append(fallback)
    elif mutation in {"started", "updated"}:
        fallback["type"] = "item." + mutation
    elif mutation in {"native_tool", "native_io"}:
        events.insert(1, {"type": "item.completed", "item": {"type": "command_execution" if mutation == "native_tool" else "file_change"}})
    elif mutation == "turn_failed":
        events.insert(1, {"type": "turn.failed", "error": {"message": "Stream failed"}})
    elif mutation == "missing_completion":
        events.pop()
    elif mutation == "duplicate_completion":
        events.append(events[-1])
    elif mutation == "invalid_usage":
        events[-1]["usage"]["input_tokens"] = None
    elif mutation == "invalid_cached_usage":
        events[-1]["usage"]["cached_input_tokens"] = 41
    elif mutation == "invalid_action":
        result = {"action": {"name": "native_action", "arguments": {}}}
        events[-2]["item"]["text"] = json.dumps(result)
        final = canonical_bytes(result)
        receipt.update(final_base64=base64.b64encode(final).decode(), final_sha256=sha256(final).hexdigest())
    elif mutation == "mismatched_final":
        final = canonical_bytes({"action": {"name": "submit", "arguments": {"ok": False}}})
        receipt.update(final_base64=base64.b64encode(final).decode(), final_sha256=sha256(final).hexdigest())
    else:
        fallback["item"]["message"] += " " + mutation + " failure"
    stdout = b"\n".join(canonical_bytes(event) for event in events) + b"\n"
    receipt.update(stdout_base64=base64.b64encode(stdout).decode(), stdout_sha256=sha256(stdout).hexdigest())
    receipt_path.write_bytes(canonical_bytes(receipt))
    client.runner = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("No native replay"))
    with pytest.raises((OutcomeUnknown, ResearchResponseError)):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=run, role="research")
    assert ledger.summary()["charged_or_reserved_calls"] == 1


def test_actual_successful_transport_fallback_receipt_parses_offline() -> None:
    folder = Path("artifacts/runs/research-codex-guide-full-wpl-school-08/model-operations/zone-western-plaguelands-guide-research-17")
    if not folder.is_dir():
        pytest.skip("Local native receipt is not shipped as a test fixture")
    receipt = json.loads((folder / "codex-response-receipt.json").read_text())
    stdout = base64.b64decode(receipt["stdout_base64"], validate=True)
    assert sha256(stdout).hexdigest() == receipt["stdout_sha256"]
    result, usage, recovered = codex.parse_exec_jsonl(stdout)
    request = json.loads((folder / "codex-request.json").read_text())
    action = codex.validate_action(result, request["host_request"])
    assert receipt["returncode"] == 0 and receipt["redacted"] is False
    assert json.loads(base64.b64decode(receipt["final_base64"], validate=True)) == result
    assert action["name"] == "wiki_search"
    assert usage["input_tokens"] == 79_594 and usage["output_tokens"] == 105 and usage["cached_input_tokens"] == 8_064
    assert len(recovered) == 9 and sum(message.startswith("Reconnecting") for message in recovered) == 8
    assert recovered[4] == "Falling back from WebSockets to HTTPS transport. workspace routing discovery failed"


@pytest.mark.parametrize("failure", ["malformed", "foreign_action", "native_stderr", "output_guard"])
def test_json_session_reports_known_native_usage_even_when_output_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    runner = Runner(action={"name": "submit_json", "arguments": {"ok": True}},
                    malformed_final=failure == "malformed",
                    stderr=b"unsupported call: view_image" if failure == "native_stderr" else b"")
    if failure == "foreign_action":
        runner.action = {"name": "foreign", "arguments": {"ok": True}}
    client, ledger, _ = _client(tmp_path, monkeypatch, runner,
                                max_output_tokens=10 if failure == "output_guard" else 100)
    reported: list[ModelTurn] = []
    admitted: list[str] = []
    session = CodexJSONSession(client, run_id="one", run_dir=tmp_path / "run",
                              before_dispatch=admitted.append,
                              on_turn=lambda operation, turn: reported.append(turn))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}},
              "required": ["ok"], "additionalProperties": False}
    for _ in range(2):
        with pytest.raises(ResearchResponseError) as error:
            session.complete(settings=AISettings(), system_prompt="Use provided evidence", user_prompt="Evidence",
                             response_json_schema=schema, operation_id="fixed")
        assert error.value.turn is not None and error.value.turn.status == "failed"
    assert admitted == ["fixed"] and len(runner.dispatches) == 1
    assert [turn.replayed for turn in reported] == [False, True]
    assert all(turn.usage["input_tokens"] == 40 and turn.usage["output_tokens"] == 20 for turn in reported)
    operation = ledger.operation("one", "fixed")
    assert operation is not None and operation["status"] == "completed"


@pytest.mark.parametrize("message", ["insufficient_quota", "Reconnecting auth failed", "unknown model failure"])
def test_completion_cannot_hide_terminal_execution_error(tmp_path: Path, monkeypatch, message: str) -> None:
    client, ledger, _ = _client(tmp_path, monkeypatch, Runner(errors=[{"type": "error", "message": message}]))
    with pytest.raises(OutcomeUnknown):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    assert ledger.summary()["blocked"]
    assert ledger.summary()["operations"][0]["input_tokens"] is None


def test_timeout_is_not_repeated_even_with_new_operation(tmp_path: Path, monkeypatch) -> None:
    client, ledger, runner = _client(tmp_path, monkeypatch, Runner(timeout=True))
    for operation in ("a", "a", "b"):
        with pytest.raises(OutcomeUnknown):
            client.perform_model_turn(_body(), operation_id=operation, run_id="one", run_dir=tmp_path / "run", role="research")
    assert len(runner.dispatches) == 1
    assert ledger.summary()["operations"][0]["status"] == "outcome_unknown"


def test_invalid_completed_output_is_costed_without_a_transport_retry(tmp_path: Path, monkeypatch) -> None:
    client, ledger, runner = _client(tmp_path, monkeypatch, Runner(malformed_final=True))
    with pytest.raises(ResearchResponseError):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    assert ledger.summary()["reported_or_reserved_tokens"] == 60
    assert len(runner.dispatches) == 1


def test_foreign_action_is_rejected_and_usage_still_settled(tmp_path: Path, monkeypatch) -> None:
    client, ledger, _ = _client(tmp_path, monkeypatch, Runner(action={"name": "exec_command", "arguments": {"cmd": "bad"}}))
    with pytest.raises(ResearchResponseError, match="enabled host function"):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    assert ledger.summary()["reported_or_reserved_tokens"] == 60


def test_native_tool_error_on_stderr_cannot_be_hidden_by_valid_final_json(tmp_path: Path, monkeypatch) -> None:
    client, ledger, _ = _client(tmp_path, monkeypatch, Runner(stderr=b"ERROR unsupported call: view_image\n"))
    with pytest.raises(ResearchResponseError, match="outside the host action"):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    assert ledger.summary()["blocked"] == "Codex attempted a disabled native tool"
    assert ledger.summary()["reported_or_reserved_tokens"] == 60


def test_auth_profile_and_opaque_api_history_are_denied_before_generation(tmp_path: Path, monkeypatch) -> None:
    runner = Runner(login="API key")
    with pytest.raises(ResearchRuntimeError, match="signed in with ChatGPT"):
        _client(tmp_path, monkeypatch, runner)
    assert not runner.dispatches
    client, _, runner = _client(tmp_path, monkeypatch)
    body = _body()
    body["input"].append({"type": "reasoning", "encrypted_content": "opaque-api-state"})
    with pytest.raises(ResearchRuntimeError, match="opaque Responses"):
        client.perform_model_turn(body, operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    client.isolation_settings["features.shell_tool"] = True
    with pytest.raises(ResearchRuntimeError, match="profile changed"):
        client.perform_model_turn(_body(), operation_id="b", run_id="one", run_dir=tmp_path / "run", role="research")
    assert not runner.dispatches


def test_action_schema_hoists_and_namespaces_real_role_definitions() -> None:
    models = [PageBriefPayload, BoundaryCheckPayload, SourceReviewPayload]
    tools = [{"type": "function", "name": f"submit_{index}", "strict": True, "parameters": schema_for_model(model)}
             for index, model in enumerate(models)]
    body = _body(tools=tools)
    schema = codex.action_schema(body)
    assert "action0_Scope" in schema["$defs"] and "action1_Scope" in schema["$defs"]
    # Validate an actual nested boundary artifact, not just a primitive tool.
    boundary = BoundaryCheckPayload(entry_situation="The institution stands.", entry_basis_evidence_ids=["ev"],
        constraints=[{"key": "current", "subject": "page", "scope": {"factions": [], "representation_refs": [], "qualification": None},
            "disposition": "ongoing", "text": "The institution stands.", "material": True, "evidence_ids": ["ev"], "reason": "Original source"}],
        safe_material_to_retain=[], open_questions=[], findings=[], disposition="pass")
    result = {"action": {"name": "submit_1", "arguments": boundary.model_dump(mode="json")}}
    assert codex.validate_action(result, body)["name"] == "submit_1"
    brief = PageBriefPayload.model_validate({
        "depiction": {"label": "The standing school", "representation": "The enduring local depiction",
            "local_situation": "The school remains active", "status": "supported", "evidence_ids": ["ev"],
            "entry_basis": {"representation_evidence_ids": ["ev"], "local_state_evidence_ids": ["ev"], "reason": "Source"},
            "alternative_or_null": None},
        "accounts": [{"key": "school", "purpose": "Explain the institution", "premise": "It remains active",
            "stakes": "Its teaching shapes the place", "scope": {"factions": [], "representation_refs": [], "qualification": None},
            "evidence_ids": ["ev"], "constraint_keys": [], "preferred_slots": ["present"], "essential": True}],
        "constraints": [], "open_questions": [], "omissions": [],
    })
    codex.validate_action({"action": {"name": "submit_0", "arguments": brief.model_dump(mode="json")}}, body)
    review = SourceReviewPayload.model_validate({
        "assertions": [{"key": "a", "text_unit_id": "page:name", "quote": "The school", "assertion": "The school is named",
            "evidence_ids": ["ev"], "occurrence": "timeless", "timing_immaterial": False, "support": "supported",
            "applicability": "applicable", "disclosure": "safe", "reason": "The source uses the name"}],
        "findings": [], "coverage": [], "coherence": "coherent", "voice": "in_world", "disposition": "pass",
    })
    codex.validate_action({"action": {"name": "submit_2", "arguments": review.model_dump(mode="json")}}, body)
    body["tool_choice"] = {"type": "function", "name": "submit_0"}
    with pytest.raises(ResearchRuntimeError):
        codex.validate_action(result, body)
    assert len(codex.action_schema(body)["properties"]["action"]["anyOf"]) == 1


def _directed_start_body_and_action():
    from pipeline.research.guide_stories import DirectedItemAccessAnchor

    parameters = schema_for_model(DirectedItemAccessAnchor)
    parameters["properties"]["directed_start_proof"]["title"] = "Original-backed narrative start"
    body = _body(tools=[dict(type="function", name="submit", strict=True, parameters=parameters)])
    action = dict(name="submit", arguments=dict(kind="item_acquisition_by_narrative_start",
        acquisition_quest_key="quest-100", item_document_id="doc-item", item_name="Sealed Instructions",
        evidence_ids=["ev-original"], scope_evidence_ids=["ev-original"], prerequisite_dispositions=[],
        reason="Positive acquisition original", directed_start_proof=dict(
            relation="obtaining_item_starts_narrative", item_id=9001, narrative_quest_id=101,
            narrative_identity_evidence_ids=["ev-narrative"], item_identity_evidence_ids=["ev-item"],
            item_start_evidence_ids=["ev-item"], acquisition_relation_evidence_ids=["ev-acquisition"],
            reason="The actual acquisition original identifies this same narrative.")))
    return body, {"action": action}


def test_native_annotated_reference_keeps_actual_directed_start_instructions_and_validation() -> None:
    body, result = _directed_start_body_and_action()
    before = deepcopy(body)
    wire = codex.action_schema(body)
    field = wire["properties"]["action"]["anyOf"][0]["properties"]["arguments"]["properties"]["directed_start_proof"]
    original = body["tools"][0]["parameters"]["properties"]["directed_start_proof"]
    assert field == {"description": original["description"], "title": original["title"],
                     "anyOf": [{"$ref": "#/$defs/action0_DirectedItemStartProof"}]}
    assert wire["$defs"]["action0_DirectedItemStartProof"]["properties"]["reason"]["description"] == (
        body["tools"][0]["parameters"]["$defs"]["DirectedItemStartProof"]["properties"]["reason"]["description"])
    assert body == before
    assert codex.validate_action(result, body) == result["action"]
    assert codex.Draft202012Validator(wire).is_valid(result)


@pytest.mark.parametrize("fault", ["missing", "type", "relation", "extra"])
def test_lowered_reference_rejects_the_same_invalid_actions_as_original_host_schema(fault) -> None:
    body, result = _directed_start_body_and_action()
    proof = result["action"]["arguments"]["directed_start_proof"]
    if fault == "missing":
        proof.pop("item_id")
    elif fault == "type":
        proof["item_id"] = "9001"
    elif fault == "relation":
        proof["relation"] = "similar_title_only"
    else:
        proof["unapproved"] = True
    assert not codex.Draft202012Validator(codex.action_schema(body)).is_valid(result)
    with pytest.raises(ResearchRuntimeError, match="exact enabled host function schema"):
        codex.validate_action(result, body)


@pytest.mark.parametrize("sibling", [{"maxProperties": 8}, {"allOf": [{}]}, {"format": "uri"}])
def test_native_reference_lowering_refuses_unsupported_validation_siblings(sibling) -> None:
    body, _ = _directed_start_body_and_action()
    body["tools"][0]["parameters"]["properties"]["directed_start_proof"].update(sibling)
    before = deepcopy(body)
    with pytest.raises(ResearchRuntimeError, match="reference siblings"):
        codex.action_schema(body)
    assert body == before


@pytest.mark.parametrize("validation_sibling", [False, True])
def test_cold_native_action_authentication_preserves_legacy_ref_sibling_archive(
        tmp_path, monkeypatch, validation_sibling) -> None:
    from pipeline.research.guide_owner_inputs import authenticated_native_action

    body, result = _directed_start_body_and_action()
    if validation_sibling:
        body["tools"][0]["parameters"]["properties"]["directed_start_proof"]["maxProperties"] = 8
    current_action_schema = codex.action_schema
    # Create an old-format native producer, then qualify it under current code.
    monkeypatch.setattr(codex, "action_schema", lambda value, **_: current_action_schema(value, native_wire=False))
    client, _, runner = _client(tmp_path, monkeypatch, Runner(action=result["action"]))
    directory = tmp_path / "run"
    client.perform_model_turn(body, operation_id="old", run_id="one", run_dir=directory, role="research")
    files = list((directory / "model-operations/old").glob("*.json"))
    saved = {path: path.read_bytes() for path in files}
    request = json.loads((directory / "model-operations/old/codex-request.json").read_bytes())
    old_field = request["output_schema"]["properties"]["action"]["anyOf"][0]["properties"]["arguments"]["properties"]["directed_start_proof"]
    assert "$ref" in old_field and "description" in old_field and "anyOf" not in old_field
    monkeypatch.setattr(codex, "action_schema", current_action_schema)
    root = SimpleNamespace(read=lambda path: (json.loads((directory / path).read_bytes()), None))
    action, history = authenticated_native_action(root, "old", body["input"])
    assert action == result["action"] and history == body["input"]
    assert len(runner.dispatches) == 1
    assert saved == {path: path.read_bytes() for path in files}


def test_bridge_counter_includes_actual_envelope_schema_and_trusted_instructions() -> None:
    counted = []
    counter = codex.CodexInputCounter(lambda packet: counted.append(packet) or len(canonical_bytes(packet)))
    size = counter(_body())
    assert size > 0 and counted[0]["output_schema"]["properties"]["action"]
    assert "editorial_instructions" in counted[0]["prompt"]
    assert "parameters" not in json.dumps(counted[0]["prompt"])


def test_actual_input_overrun_is_stopped_even_when_total_fits_reservation(tmp_path: Path, monkeypatch) -> None:
    client, ledger, _ = _client(tmp_path, monkeypatch, Runner(input_tokens=150), max_input_tokens=100)
    with pytest.raises(ResearchResponseError, match="reported input"):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    assert ledger.summary()["reported_or_reserved_tokens"] == 170
    assert ledger.summary()["blocked"] == "Codex reported input exceeded local input guard"


def test_parsing_interruption_replays_completed_bytes_without_new_execution(tmp_path: Path, monkeypatch) -> None:
    client, ledger, runner = _client(tmp_path, monkeypatch)
    real_validator = codex.validate_action

    def interrupted(*args):
        raise ResearchRuntimeError("Interrupted post-acknowledgement validation")

    monkeypatch.setattr(codex, "validate_action", interrupted)
    with pytest.raises(ResearchResponseError):
        client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    before = ledger.summary()
    monkeypatch.setattr(codex, "validate_action", real_validator)
    turn = client.perform_model_turn(_body(), operation_id="a", run_id="one", run_dir=tmp_path / "run", role="research")
    assert turn.replayed and len(runner.dispatches) == 1
    assert ledger.summary() == before


def test_requested_effort_must_be_advertised_by_selected_model(tmp_path: Path, monkeypatch) -> None:
    runner = Runner()
    with pytest.raises(ResearchRuntimeError, match="does not advertise"):
        _client(tmp_path, monkeypatch, runner, reasoning_effort="ultra")
    assert not runner.dispatches


@pytest.mark.parametrize("binary,version,accepted", [
    ("legacy", "legacy", True), ("desktop", "desktop", True),
    ("legacy", "desktop", False), ("desktop", "legacy", False),
    ("unknown", "desktop", False),
])
def test_native_builds_require_exact_hash_version_pairs(tmp_path, monkeypatch, binary, version, accepted):
    binaries = {"legacy": b"legacy pair fixture", "desktop": b"desktop pair fixture", "unknown": b"other binary"}
    monkeypatch.setattr(codex, "QUALIFIED_CLI_SHA256", sha256(binaries["legacy"]).hexdigest())
    monkeypatch.setattr(codex, "QUALIFIED_DESKTOP_CLI_SHA256", sha256(binaries["desktop"]).hexdigest())
    executable = tmp_path / "codex.exe"
    executable.write_bytes(binaries[binary])
    expected = codex.QUALIFIED_CLI_VERSION if version == "legacy" else codex.QUALIFIED_DESKTOP_CLI_VERSION

    class PairRunner(Runner):
        def __call__(self, arguments, **kwargs):
            if arguments[-1] == "--version":
                return subprocess.CompletedProcess(arguments, 0, (expected + "\n").encode(), b"")
            return super().__call__(arguments, **kwargs)

    ledger = CodexCampaignLedger(tmp_path / "pairs.json", "pairs", max_calls=2, max_tokens=100_000)
    runner = PairRunner()
    if not accepted:
        with pytest.raises(ResearchRuntimeError, match="qualified"):
            codex.CodexResearchClient(ledger, executable=executable, runner=runner, input_counter=lambda body: 100)
        assert not runner.dispatches
        return
    client = codex.CodexResearchClient(ledger, executable=executable, runner=runner, input_counter=lambda body: 100)
    record = client.execution_record()
    assert record["cli_version"] == expected
    assert record["executable_sha256"] == sha256(binaries[binary]).hexdigest()
    assert record["isolation_settings"] == codex.DEFAULT_TOOL_ISOLATION_SETTINGS
    assert not runner.dispatches


def test_native_image_args_copy_actual_bytes_reserve_full_guard_and_replay(tmp_path, monkeypatch):
    from pipeline.research.visual_evidence import IMAGE_INPUT_PROFILE, image_delivery_from_operation

    image, data = _pixel_input(tmp_path)
    class PixelRunner(Runner):
        def __call__(self, arguments, **kwargs):
            if "exec" in arguments:
                path = Path(arguments[arguments.index("-i") + 1])
                assert path.read_bytes() == data
                assert arguments[-1] == "-"
                assert str(path.parent) == kwargs["cwd"]
            return super().__call__(arguments, **kwargs)

    client, ledger, runner = _client(tmp_path, monkeypatch, PixelRunner(), image_input_profile=IMAGE_INPUT_PROFILE)
    body = _body()
    body["input_images"] = [image]
    directory = tmp_path / "run"
    turn = client.perform_model_turn(body, operation_id="pixels", run_id="one", run_dir=directory, role="research")
    assert client.input_counter(body) == 8292
    request = json.loads((directory / "model-operations/pixels/codex-request.json").read_bytes())
    assert request["input_token_estimate"] == 8292
    assert request["input_token_reservation"] == client.max_input_tokens
    op = json.loads(ledger.path.read_bytes())["operations"]["one/pixels"]
    assert op["reserved_tokens"] == client.max_input_tokens + 100
    assert op["input_tokens"] == 40
    assert runner.dispatches[0]["prompt"]["attached_images"][0]["asset"] == image["asset"]
    assert turn.payload["image_delivery"] == image_delivery_from_operation(directory, "pixels").model_dump(mode="json")
    Path(image["path"]).unlink()  # Exact receipt replay uses retained operation bytes.
    replay = client.perform_model_turn(body, operation_id="pixels", run_id="one", run_dir=directory, role="research")
    assert replay.replayed and len(runner.dispatches) == 1


def test_images_require_opt_in_and_bytes_cannot_be_changed(tmp_path, monkeypatch):
    from pipeline.research.visual_evidence import IMAGE_INPUT_PROFILE

    image, _ = _pixel_input(tmp_path)
    body = _body()
    body["input_images"] = [image]
    client, _, runner = _client(tmp_path, monkeypatch)
    assert "image_input" not in client.execution_record()
    with pytest.raises(ResearchRuntimeError, match="explicit image profile"):
        client.perform_model_turn(body, operation_id="off", run_id="one", run_dir=tmp_path / "run", role="research")
    assert not runner.dispatches
    (tmp_path / "other").mkdir()
    other, _, _ = _client(tmp_path / "other", monkeypatch, image_input_profile=IMAGE_INPUT_PROFILE)
    Path(image["path"]).write_bytes(b"not the bound image")
    with pytest.raises(ValueError, match="bytes differ"):
        other.perform_model_turn(body, operation_id="changed", run_id="one", run_dir=tmp_path / "changed", role="research")


def test_image_timeout_keeps_full_reservation_and_never_redispatches(tmp_path, monkeypatch):
    from pipeline.research.visual_evidence import IMAGE_INPUT_PROFILE

    image, _ = _pixel_input(tmp_path)
    body = _body()
    body["input_images"] = [image]
    client, ledger, runner = _client(tmp_path, monkeypatch, Runner(timeout=True), image_input_profile=IMAGE_INPUT_PROFILE)
    kwargs = dict(operation_id="pixels", run_id="one", run_dir=tmp_path / "run", role="research")
    with pytest.raises(OutcomeUnknown):
        client.perform_model_turn(body, **kwargs)
    op = json.loads(ledger.path.read_bytes())["operations"]["one/pixels"]
    assert op["input_tokens"] is None and op["reserved_tokens"] == client.max_input_tokens + 100
    with pytest.raises((OutcomeUnknown, ResearchRuntimeError)):
        client.perform_model_turn(body, **kwargs)
    assert len(runner.dispatches) == 1


def test_archived_image_delivery_rejects_reordered_or_missing_pixels(tmp_path, monkeypatch):
    from pipeline.research.visual_evidence import IMAGE_INPUT_PROFILE, image_delivery_from_operation

    image, _ = _pixel_input(tmp_path)
    body = _body()
    body["input_images"] = [image]
    client, _, _ = _client(tmp_path, monkeypatch, image_input_profile=IMAGE_INPUT_PROFILE)
    directory = tmp_path / "run"
    client.perform_model_turn(body, operation_id="pixels", run_id="one", run_dir=directory, role="research")
    proof = image_delivery_from_operation(directory, "pixels")
    pixel_path = directory / proof.attachments[0].retained_path
    pixel_path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="bytes differ"):
        image_delivery_from_operation(directory, "pixels")


def test_image_proof_collection_reopens_only_portable_copied_dependencies(tmp_path, monkeypatch):
    import shutil

    from pipeline.research.archive_read_context import (
        ArchiveInputRoot,
        ArchiveRootMapping,
        collect_archive_reads,
        verify_archive_read_context,
    )
    from pipeline.research.visual_evidence import IMAGE_INPUT_PROFILE, image_delivery_from_operation

    image, _ = _pixel_input(tmp_path)
    body = _body()
    body["input_images"] = [image]
    client, _, _ = _client(tmp_path, monkeypatch, image_input_profile=IMAGE_INPUT_PROFILE)
    original = tmp_path / "run"
    client.perform_model_turn(body, operation_id="pixels", run_id="one", run_dir=original, role="research")
    with collect_archive_reads("test", [ArchiveInputRoot("one", original)],
            scratch_root=tmp_path / "collection-scratch") as inventory:
        expected = image_delivery_from_operation(original, "pixels")
    files = inventory.files[original.resolve()]
    assert set(files) == {"model-operations/pixels/" + name for name in (
        "codex-request.json", "codex-dispatch.json", "codex-response-receipt.json")} | {
        expected.attachments[0].retained_path}
    package, copied = tmp_path / "package", tmp_path / "package" / "run-copy"
    for name in files:
        destination = copied / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original / name, destination)
    context = verify_archive_read_context(package, (ArchiveRootMapping(
        "test", "one", original.resolve(), "run-copy", files),))
    original.rename(tmp_path / "unavailable-original")
    with context.reading("test", scratch_root=tmp_path / "reading-scratch"):
        assert image_delivery_from_operation(original, "pixels") == expected
        assert image_delivery_from_operation(copied, "pixels") == expected
