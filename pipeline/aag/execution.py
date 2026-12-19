"""Construct separate AAG clients without modifying the guide's source client."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pipeline.aag.contracts import AagTrialSelection
from pipeline.ai.codex_research_client import CODEX_MODEL
from pipeline.ai.codex_web_client import (
    READER_EXECUTION_PROFILE,
    SOURCE_URL_SANITATION,
    TRIAL_PROFILE,
    TRIAL_WEB_EXECUTION_PROFILE,
    WEB_EXECUTION_PROFILE,
    CodexWebClient,
)
from pipeline.research.codex_runtime import CodexCampaignLedger


def build_direct_aag_clients(
    ledger: CodexCampaignLedger, *, executable: Path | None = None,
    model: str = CODEX_MODEL, reasoning_effort: str = "medium",
    max_input_tokens: int = 48_000, max_output_tokens: int = 10_000,
    session_timeout_seconds: int = 1800,
    trial_selection: AagTrialSelection | None = None,
) -> tuple[CodexWebClient, CodexWebClient]:
    """Both entry points freeze these same role settings; auth is metadata only."""
    if trial_selection is not None:
        trial_selection = AagTrialSelection.model_validate(trial_selection)
    return (
        CodexWebClient(ledger, executable=executable, model=model, reasoning_effort=reasoning_effort,
            max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
            timeout_seconds=session_timeout_seconds, allow_web=True,
            execution_profile=trial_selection.web_execution_profile if trial_selection is not None else WEB_EXECUTION_PROFILE,
            trial_profile=trial_selection.schema_version if trial_selection is not None else None),
        CodexWebClient(ledger, executable=executable, model=model, reasoning_effort=reasoning_effort,
            max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
            timeout_seconds=min(600, session_timeout_seconds), allow_web=False),
    )


def build_aag_clients(run: Any, *, trial_selection: AagTrialSelection | None = None) -> tuple[CodexWebClient, CodexWebClient]:
    """Derive model and input/output settings, never the old role conversation."""
    client = run.client
    return build_direct_aag_clients(run.ledger, executable=client.executable,
        model=client.model, reasoning_effort=client.reasoning_effort,
        max_input_tokens=client.max_input_tokens, max_output_tokens=client.max_output_tokens,
        trial_selection=trial_selection)


def build_image_aag_clients(ledger: CodexCampaignLedger, *, executable: Path | None = None,
        model: str = CODEX_MODEL, reasoning_effort: str = "medium",
        max_input_tokens: int = 60_000, max_output_tokens: int = 10_000,
        session_timeout_seconds: int = 300) -> tuple[CodexWebClient, CodexWebClient, CodexWebClient]:
    """Return image checker, words-only reader and image-only writer."""
    from pipeline.ai.codex_web_client import IMAGE_EXECUTION_PROFILE, IMAGE_WEB_EXECUTION_PROFILE
    common = {"executable": executable, "model": model, "reasoning_effort": reasoning_effort,
              "max_input_tokens": max_input_tokens, "max_output_tokens": max_output_tokens,
              "timeout_seconds": session_timeout_seconds}
    return (CodexWebClient(ledger, allow_web=True, execution_profile=IMAGE_WEB_EXECUTION_PROFILE, **common),
            CodexWebClient(ledger, allow_web=False, **common),
            CodexWebClient(ledger, allow_web=False, execution_profile=IMAGE_EXECUTION_PROFILE, **common))


def client_settings_from_profiles(profiles: Mapping[str, Any], *, trial_selection: AagTrialSelection | None = None) -> dict[str, Any]:
    """Select host settings only, never source material or lifetime allowances."""
    if not isinstance(profiles, Mapping):
        raise ValueError("Execution settings need recorded AAG client profiles")
    web, reader = profiles.get("web"), profiles.get("reader")
    if not isinstance(web, dict) or not isinstance(reader, dict):
        raise ValueError("Execution settings need both recorded AAG client profiles")
    if trial_selection is not None:
        trial_selection = AagTrialSelection.model_validate(trial_selection)
    expected_web = trial_selection.web_execution_profile if trial_selection is not None else WEB_EXECUTION_PROFILE
    if (web.get("profile") != expected_web or web.get("allow_web") is not True
            or reader.get("profile") != READER_EXECUTION_PROFILE or reader.get("allow_web") is not False):
        raise ValueError("Execution settings must describe the qualified AAG web and restricted-reader profiles")
    if trial_selection is not None:
        if (web.get("trial_profile") != TRIAL_PROFILE or web.get("source_url_sanitation") != SOURCE_URL_SANITATION
                or "trial_profile" in reader or "source_url_sanitation" in reader):
            raise ValueError("Execution settings have an unqualified trial sanitation profile")
    elif "trial_profile" in web or "source_url_sanitation" in web:
        raise ValueError("Execution settings require an explicit matching trial selector")
    fields = ("executable", "requested_model", "reasoning_effort", "max_input_tokens", "max_output_tokens")
    if any(web.get(key) != reader.get(key) for key in fields):
        raise ValueError("The recorded AAG roles use incompatible model or input/output settings")
    for key in ("executable", "requested_model", "reasoning_effort"):
        if not isinstance(web.get(key), str) or not web[key].strip():
            raise ValueError("Execution settings have an invalid " + key)
    if not Path(web["executable"]).is_absolute():
        raise ValueError("Recorded executable must be an absolute path")
    for key in ("max_input_tokens", "max_output_tokens"):
        if type(web.get(key)) is not int or web[key] <= 0:
            raise ValueError("Execution settings require positive integer input/output limits")
    web_policy, reader_policy = web.get("request_policy"), reader.get("request_policy")
    if not isinstance(web_policy, dict) or not isinstance(reader_policy, dict):
        raise ValueError("Execution settings lack their recorded role timeouts")
    timeout = web_policy.get("request_timeout_seconds")
    if type(timeout) is not int or timeout <= 0 or reader_policy.get("request_timeout_seconds") != min(600, timeout):
        raise ValueError("The recorded AAG roles use incompatible timeouts")
    result = {"executable": Path(web["executable"]), "model": web["requested_model"],
        "reasoning_effort": web["reasoning_effort"], "max_input_tokens": web["max_input_tokens"],
        "max_output_tokens": web["max_output_tokens"], "session_timeout_seconds": timeout}
    if trial_selection is not None:
        result["trial_selection"] = trial_selection
    return result


def load_execution_settings(path: Path) -> dict[str, Any]:
    """Read only the client profiles of an existing AAG execution record."""
    record = json.loads(path.read_bytes())
    identity = record.get("identity") if isinstance(record, dict) else None
    if isinstance(identity, dict) and identity.get("schema_version") == "aag_image_execution_state.v1":
        from pipeline.aag.contracts import AagImageSelection
        return {**image_settings_from_profiles(identity["client_profiles"]),
                "image_selection": AagImageSelection.model_validate(identity["image_selection"])}
    if not isinstance(identity, dict) or identity.get("schema_version") != "aag_web_execution_state.v1":
        raise ValueError("Choose an existing aag-execution.json, not a task or research package")
    profiles = identity.get("client_profiles")
    if not isinstance(profiles, dict):
        raise ValueError("The execution record has no AAG client profiles")
    selection = identity.get("trial_selection")
    return client_settings_from_profiles(profiles,
        trial_selection=AagTrialSelection.model_validate(selection) if selection is not None else None)


def image_settings_from_profiles(profiles: Mapping[str, Any]) -> dict[str, Any]:
    from pipeline.ai.codex_web_client import IMAGE_EXECUTION_PROFILE, IMAGE_WEB_EXECUTION_PROFILE
    expected = {"web": (IMAGE_WEB_EXECUTION_PROFILE, True), "author": (IMAGE_EXECUTION_PROFILE, False),
                "reader": (READER_EXECUTION_PROFILE, False)}
    for role, (profile, allow_web) in expected.items():
        value = profiles.get(role, {})
        if value.get("profile") != profile or value.get("allow_web") is not allow_web:
            raise ValueError("Recorded image role settings are incompatible")
    source = profiles["web"]
    fields = ("executable", "requested_model", "reasoning_effort", "max_input_tokens", "max_output_tokens")
    if any(profiles[role].get(key) != source.get(key) for role in expected for key in fields):
        raise ValueError("Recorded image roles use incompatible model/input settings")
    return {"executable": Path(source["executable"]), "model": source["requested_model"],
            "reasoning_effort": source["reasoning_effort"], "max_input_tokens": source["max_input_tokens"],
            "max_output_tokens": source["max_output_tokens"],
            "session_timeout_seconds": source["request_policy"]["request_timeout_seconds"]}


def inspect_client_settings(options: Mapping[str, Any]) -> dict[str, Any]:
    """Declared effective settings; no executable/authentication probe is made."""
    timeout = options["session_timeout_seconds"]
    if options.get("image_selection") is not None:
        from pipeline.ai.codex_web_client import (
            IMAGE_EXECUTION_PROFILE,
            IMAGE_WEB_EXECUTION_PROFILE,
        )
        return {"model": options["model"], "reasoning_effort": options["reasoning_effort"],
                "executable": str(options["executable"]) if options.get("executable") is not None else None,
                "max_input_tokens": options["max_input_tokens"], "max_output_tokens": options["max_output_tokens"],
                "web_profile": IMAGE_WEB_EXECUTION_PROFILE, "reader_profile": READER_EXECUTION_PROFILE,
                "author_profile": IMAGE_EXECUTION_PROFILE, "session_timeout_seconds": timeout,
                "image_selection": options["image_selection"].model_dump(mode="json")}
    selection = options.get("trial_selection")
    trial = AagTrialSelection.model_validate(selection) if selection is not None else None
    result = {"model": options["model"], "reasoning_effort": options["reasoning_effort"],
        "executable": str(options["executable"]) if options.get("executable") is not None else None,
        "max_input_tokens": options["max_input_tokens"], "max_output_tokens": options["max_output_tokens"],
        "web_profile": TRIAL_WEB_EXECUTION_PROFILE if trial is not None else WEB_EXECUTION_PROFILE,
        "reader_profile": READER_EXECUTION_PROFILE,
        "session_timeout_seconds": timeout, "reader_timeout_seconds": min(600, timeout)}
    if trial is not None:
        result["trial_selection"] = trial.model_dump(mode="json")
    return result
