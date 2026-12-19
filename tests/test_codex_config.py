"""Codex configuration never reads inference API credentials or starts a model."""

import subprocess
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from pipeline.ai import config


def test_settings_ignore_removed_inference_configuration_and_keep_google_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WOW_LORE_DOTENV", "0")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-fixture-only")
    monkeypatch.setenv("OPENAI_MODEL", "obsolete-model")
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("LOREBOOK_CODEX_ENABLED", "0")
    monkeypatch.setenv("GOOGLE_API_KEY", "search-fixture-only")
    monkeypatch.setenv("GOOGLE_CSE_ID", "search-engine")
    settings = config.load_ai_settings()
    assert settings.provider == "codex_subscription" and settings.model == "gpt-6.2-sol"
    assert not hasattr(settings, "openai_api_key")
    assert not settings.provider_ready and settings.google_ready


def test_environment_overrides_use_only_codex_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOREBOOK_CODEX_MODEL", "gpt-6.2-sol")
    monkeypatch.setenv("LOREBOOK_CODEX_REASONING_EFFORT", "high")
    monkeypatch.setenv("LOREBOOK_CODEX_TIMEOUT_SECONDS", "900")
    monkeypatch.setenv("LOREBOOK_CODEX_EXECUTABLE", "C:/qualified/codex.exe")
    settings = config.load_ai_settings()
    assert settings.reasoning_effort == "high"
    assert settings.request_timeout_seconds == 900
    assert settings.codex_executable is not None
    assert settings.codex_executable.as_posix() == "C:/qualified/codex.exe"
    monkeypatch.setenv("LOREBOOK_CODEX_TIMEOUT_SECONDS", "0")
    with pytest.raises(ValueError, match="positive"):
        config.load_ai_settings()


def test_disabled_provider_does_not_probe_native_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "_codex_ready", lambda executable: pytest.fail("No readiness probe expected"))
    settings = config.AISettings(enabled=False)
    assert settings.as_health_payload() == {"provider": "codex_subscription", "provider_ready": False,
                                            "model": "gpt-6.2-sol", "google_ready": False}


@pytest.mark.parametrize("login,ready", [("ChatGPT", True), ("an API key", False)])
def test_readiness_checks_only_qualified_metadata_with_scrubbed_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login: str, ready: bool,
) -> None:
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"fixture-native-only")
    monkeypatch.setattr(config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    calls = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        assert kwargs["shell"] is False
        assert kwargs["creationflags"] == config.native_process_creation_flags()
        assert not any("API_KEY" in key or "ACCESS_TOKEN" in key for key in kwargs["env"])
        assert "exec" not in argv
        output = config.QUALIFIED_CLI_VERSION if argv[-1] == "--version" else f"Logged in using {login}"
        return subprocess.CompletedProcess(argv, 0, output.encode(), b"")

    monkeypatch.setattr(config.subprocess, "run", run)
    assert config.AISettings(codex_executable=executable).provider_ready is ready
    assert len(calls) == 2


@pytest.mark.parametrize("binary,version,ready", [
    ("legacy", "legacy", True), ("desktop", "desktop", True),
    ("legacy", "desktop", False), ("desktop", "legacy", False),
    ("unknown", "desktop", False),
])
def test_readiness_uses_the_same_exact_native_pairs(tmp_path, monkeypatch, binary, version, ready):
    from pipeline.ai import codex_research_client as codex

    binaries = {"legacy": b"legacy ready fixture", "desktop": b"desktop ready fixture", "unknown": b"unqualified fixture"}
    monkeypatch.setattr(config, "QUALIFIED_CLI_SHA256", sha256(binaries["legacy"]).hexdigest())
    monkeypatch.setattr(codex, "QUALIFIED_DESKTOP_CLI_SHA256", sha256(binaries["desktop"]).hexdigest())
    executable = tmp_path / "codex.exe"
    executable.write_bytes(binaries[binary])
    expected = config.QUALIFIED_CLI_VERSION if version == "legacy" else codex.QUALIFIED_DESKTOP_CLI_VERSION
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert "exec" not in argv and kwargs["shell"] is False
        value = expected if argv[-1] == "--version" else "Logged in using ChatGPT"
        return subprocess.CompletedProcess(argv, 0, value.encode(), b"")

    monkeypatch.setattr(config.subprocess, "run", run)
    assert config.AISettings(codex_executable=executable).provider_ready is ready
    assert len(calls) == (2 if ready else 0 if binary == "unknown" else 1)
