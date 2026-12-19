"""Pinned subscription execution for the gazetteer writer, editor and checks."""

from __future__ import annotations

import os
from hashlib import file_digest
from pathlib import Path

from pipeline.ai.codex_research_client import (
    AAG_COMPARISON_EFFORT,
    CODEX_MODEL,
    discover_codex_executable,
)
from pipeline.ai.codex_web_client import (
    AAG_COMPARISON_CLI_SHA256,
    GAZETTEER_CHECKER_PROFILE,
    GAZETTEER_READER_PROFILE,
    TRIAL_PROFILE,
    TRIAL_WEB_EXECUTION_PROFILE,
    CodexWebClient,
)
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import ResearchRuntimeError


def gazetteer_executable(executable: Path | None = None) -> Path:
    """Resolve the tested binary without running a command, logging in or spending."""
    candidates: list[Path] = []
    if executable is not None:
        candidates.append(Path(executable))
    else:
        try:
            candidates.append(discover_codex_executable())
        except (FileNotFoundError, ResearchRuntimeError):
            pass
        local = os.environ.get("LOCALAPPDATA")
        if local:
            versions = Path(local) / "ChatGPTDesktopPatches" / "versions"
            candidates.extend(sorted(versions.glob("*/app/resources/codex.exe")))
    for path in dict.fromkeys(candidates):
        if path.is_file():
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() == AAG_COMPARISON_CLI_SHA256:
                    return path.resolve(strict=True)
    raise ResearchRuntimeError("No matching pinned Codex executable for the AAG gazetteer")


def build_clients(ledger: CodexCampaignLedger, *, executable: Path | None = None) -> dict[str, CodexWebClient]:
    """Only creative calls use a literal prompt. Checks and repairs enforce their schemas."""
    path = gazetteer_executable(executable)

    def client(profile: str, **options: object) -> CodexWebClient:
        return CodexWebClient(ledger, executable=path, model=CODEX_MODEL,
            reasoning_effort=AAG_COMPARISON_EFFORT, execution_profile=profile, **options)

    creative = client(TRIAL_WEB_EXECUTION_PROFILE, trial_profile=TRIAL_PROFILE, comparison_response_format="json")
    checker = client(GAZETTEER_CHECKER_PROFILE)
    reader = client(GAZETTEER_READER_PROFILE, allow_web=False, timeout_seconds=600)
    if any(not c._base.catalog["models"][0].get("supports_search_tool") for c in (creative, checker)):
        raise ResearchRuntimeError("The gazetteer model must advertise native web search")
    if len({c._base.catalog_sha256 for c in (creative, checker, reader)}) != 1:
        raise ResearchRuntimeError("Native model catalog changed during gazetteer initialization")
    return {"creative": creative, "checker": checker, "reader": reader}
