from pathlib import Path

import httpx
import pytest

from pipeline.common import http
from pipeline.common.request_capture import (
    RequestLimitReached,
    SourceReplayMiss,
    capture_requests,
    request_stage,
)


def test_source_failures_spend_attempts_and_replay_offline(tmp_path: Path, monkeypatch) -> None:
    url = "https://warcraft.wiki.gg/api.php?action=parse&page=Example"
    calls = 0

    def fetch(url: str, **kwargs) -> httpx.Response:
        nonlocal calls
        calls += 1
        request = httpx.Request("GET", url)
        if calls == 1:
            raise httpx.ConnectError("transient", request=request)
        return httpx.Response(200, text="saved text", request=request)

    monkeypatch.setattr(httpx, "get", fetch)
    recorded = tmp_path / "recorded"
    with capture_requests(recorded, source_limit=2, model_limit=0) as capture:
        assert http.get_text(url, timeout=1, retries=1) == "saved text"
        with pytest.raises(RequestLimitReached):
            http.get_text(url, timeout=1, retries=2)
    assert capture.attempts == {"source": 2, "model": 0}
    assert capture.denied["source"] == 1

    def reject_network(*args, **kwargs) -> None:
        pytest.fail("replay tried to fetch a live source")

    monkeypatch.setattr(httpx, "get", reject_network)
    monkeypatch.setattr(httpx, "request", reject_network)
    with capture_requests(
        tmp_path / "replayed",
        source_limit=3,
        model_limit=0,
        replay_from=recorded / "sources.jsonl",
    ):
        assert http.get_text(url, timeout=1, retries=1) == "saved text"
        with pytest.raises(SourceReplayMiss):
            http.send("GET", url + "_missing", timeout=1)


def test_model_attempts_and_usage_are_bounded_without_recording_model_text(
    tmp_path: Path, monkeypatch
) -> None:
    def send(method: str, url: str, **kwargs) -> httpx.Response:
        return httpx.Response(
            200,
            json={"usage": {"prompt_tokens": 14, "completion_tokens": 5}},
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(httpx, "request", send)
    recorded = tmp_path / "recorded"
    with capture_requests(recorded, source_limit=0, model_limit=1) as capture:
        with request_stage("draft"):
            http.send("POST", "https://api.example.test/v1/responses", timeout=1)
        with pytest.raises(RequestLimitReached):
            http.send("POST", "https://api.example.test/v1/chat/completions", timeout=1)
    assert capture.attempts == {"source": 0, "model": 1}
    assert capture.stage_attempts == {"draft": {"source": 0, "model": 1}}
    assert capture.model_tokens == {"input": 14, "output": 5, "responses_reporting_usage": 1}
    assert capture.stage_model_tokens == {"draft": capture.model_tokens}
    assert not (recorded / "sources.jsonl").exists()
