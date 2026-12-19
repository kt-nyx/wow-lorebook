"""Original deadline, role lifetime and OS ownership survive restarts."""
from pathlib import Path

import pytest

from pipeline.research.runtime import ResearchRuntimeError, RunState, run_lock


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_atomic_write_retries_only_same_completed_file_on_windows_collision(
    tmp_path, monkeypatch, winerror
):
    from pipeline.research import runtime

    destination = tmp_path / "record.json"
    destination.write_bytes(b"old")
    replace = runtime.os.replace
    attempts, delays = [], []

    def sharing_collision(source, target):
        attempts.append(source)
        assert Path(source).read_bytes() == b"new"
        assert destination.read_bytes() == b"old"
        if len(attempts) < 3:
            error = PermissionError("temporary destination collision")
            error.winerror = winerror
            raise error
        return replace(source, target)

    monkeypatch.setattr(runtime.os, "replace", sharing_collision)
    monkeypatch.setattr(runtime.time, "sleep", delays.append)
    runtime.atomic_bytes(destination, b"new")
    assert destination.read_bytes() == b"new"
    assert len(attempts) == 3 and len(set(attempts)) == 1
    assert delays == [0.05, 0.1]


def test_atomic_write_persistent_windows_error_is_bounded_and_preserves_old_file(tmp_path, monkeypatch):
    from pipeline.research import runtime

    destination = tmp_path / "record.json"
    destination.write_bytes(b"old")
    attempts, delays = [], []
    error = PermissionError("persistent access denial")
    error.winerror = 5

    def denied(source, target):
        attempts.append(source)
        raise error

    monkeypatch.setattr(runtime.os, "replace", denied)
    monkeypatch.setattr(runtime.time, "sleep", delays.append)
    with pytest.raises(PermissionError) as stopped:
        runtime.atomic_bytes(destination, b"new")
    assert stopped.value is error and len(attempts) == 5
    assert len(set(attempts)) == 1 and sum(delays) == 0.75
    assert destination.read_bytes() == b"old"


def test_atomic_write_does_not_retry_unrelated_filesystem_error(tmp_path, monkeypatch):
    from pipeline.research import runtime

    attempts, delays = [], []
    error = OSError("unrelated filesystem failure")

    def fail(source, target):
        attempts.append(source)
        raise error

    monkeypatch.setattr(runtime.os, "replace", fail)
    monkeypatch.setattr(runtime.time, "sleep", delays.append)
    with pytest.raises(OSError) as stopped:
        runtime.atomic_bytes(tmp_path / "record.json", b"new")
    assert stopped.value is error and len(attempts) == 1 and not delays


def test_run_lock_and_original_counters_deadline_survive_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pipeline.research.runtime.time.time", lambda: 1000)
    with run_lock(tmp_path):
        state = RunState(
            tmp_path, {"model": "fixed"}, {"writer": 1, "revisit": 2}, deadline_seconds=60
        )
        state.consume("writer", "one")
        with pytest.raises(ResearchRuntimeError, match="already owned"):
            with run_lock(tmp_path):
                pass
    resumed = RunState(
        tmp_path, {"model": "fixed"}, {"writer": 1, "revisit": 2}, deadline_seconds=60
    )
    assert resumed.data["deadline"] == 1060
    resumed.consume("writer", "one")
    with pytest.raises(ResearchRuntimeError, match="Lifetime allowance"):
        resumed.consume("writer", "two")
    with pytest.raises(ResearchRuntimeError, match="Resume settings"):
        RunState(tmp_path, {"model": "changed"}, {"writer": 1, "revisit": 2}, deadline_seconds=60)
    monkeypatch.setattr("pipeline.research.runtime.time.time", lambda: 1061)
    with pytest.raises(ResearchRuntimeError, match="deadline"):
        resumed.consume("revisit", "one")
