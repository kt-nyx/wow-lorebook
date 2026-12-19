"""Codex-only inference settings; Google search is separate optional retrieval.

Loading configuration never invokes a model. Provider readiness uses only the
native executable's metadata commands; dispatch independently rechecks login.
"""

from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from pipeline.ai.codex_research_client import (
    CODEX_MODEL,
    QUALIFIED_CLI_SHA256,
    QUALIFIED_CLI_VERSION,
    _safe_environment,
    discover_codex_executable,
    native_process_creation_flags,
    qualified_cli_builds,
)

_DOTENV_LOCK = threading.Lock()
_DOTENV_LOADED = False


def _bootstrap_dotenv() -> None:
    global _DOTENV_LOADED
    with _DOTENV_LOCK:
        if _DOTENV_LOADED:
            return
        _DOTENV_LOADED = True
        if os.getenv("WOW_LORE_DOTENV", "").strip().lower() in {"0", "false", "no", "off"}:
            return
        selected = Path(__file__).resolve().parents[2] / ".env"
        if selected.is_file():
            load_dotenv(selected, override=False)
        else:
            found = find_dotenv(usecwd=True)
            if found:
                load_dotenv(found, override=False)


def _optional(name: str) -> str | None:
    return os.getenv(name, "").strip() or None


def _codex_ready(executable: Path | None) -> bool:
    """Check only qualified native metadata, without reading an auth cache."""
    try:
        selected = (executable or discover_codex_executable()).resolve(strict=True)
        builds = {**qualified_cli_builds(), QUALIFIED_CLI_SHA256: QUALIFIED_CLI_VERSION}
        expected_version = builds.get(sha256(selected.read_bytes()).hexdigest())
        if expected_version is None:
            return False
        environment = _safe_environment()
        creation_flags = native_process_creation_flags()
        version = subprocess.run([str(selected), "--version"], capture_output=True,
                                 env=environment, timeout=20, shell=False, creationflags=creation_flags)
        if version.returncode or version.stdout.decode("utf-8").strip() != expected_version:
            return False
        login = subprocess.run([str(selected), "login", "status"], capture_output=True,
                               env=environment, timeout=20, shell=False, creationflags=creation_flags)
        status = (login.stdout + login.stderr).decode("utf-8").casefold()
        return not login.returncode and "logged in using chatgpt" in status and "api key" not in status
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


@dataclass(frozen=True)
class AISettings:
    """Inference uses normal ChatGPT login; no inference API credential exists."""

    provider: str = "codex_subscription"
    model: str = CODEX_MODEL
    reasoning_effort: str = "medium"
    request_timeout_seconds: int = 600
    codex_executable: Path | None = None
    enabled: bool = True
    google_api_key: str = ""
    google_cse_id: str = ""

    @property
    def provider_ready(self) -> bool:
        return self.enabled and self.provider == "codex_subscription" and _codex_ready(self.codex_executable)

    @property
    def google_ready(self) -> bool:
        return bool(self.google_api_key and self.google_cse_id)

    def as_health_payload(self) -> dict[str, object]:
        return {"provider": self.provider, "provider_ready": self.provider_ready,
                "model": self.model, "google_ready": self.google_ready}


def load_ai_settings() -> AISettings:
    _bootstrap_dotenv()
    executable = _optional("LOREBOOK_CODEX_EXECUTABLE")
    timeout = int(_optional("LOREBOOK_CODEX_TIMEOUT_SECONDS") or "600")
    if timeout <= 0:
        raise ValueError("LOREBOOK_CODEX_TIMEOUT_SECONDS must be positive")
    return AISettings(
        model=_optional("LOREBOOK_CODEX_MODEL") or CODEX_MODEL,
        reasoning_effort=_optional("LOREBOOK_CODEX_REASONING_EFFORT") or "medium",
        request_timeout_seconds=timeout,
        codex_executable=Path(executable).expanduser() if executable else None,
        enabled=os.getenv("LOREBOOK_CODEX_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"},
        google_api_key=os.getenv("GOOGLE_API_KEY", ""), google_cse_id=os.getenv("GOOGLE_CSE_ID", ""),
    )
