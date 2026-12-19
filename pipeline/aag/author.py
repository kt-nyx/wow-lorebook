"""Author request construction shared by complete guides and isolated runs."""

from __future__ import annotations

from typing import Any

from pipeline.aag.contracts import AagCandidate, AagTask, native_schema
from pipeline.aag.prompts import policy_record


def author_request(task: AagTask, *, correction: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"task": task.model_dump(mode="json")}
    if correction is not None:
        payload["correction"] = correction
    return {"instructions": policy_record(task.purpose_policy)["author"], "payload": payload,
            "output_schema": native_schema(AagCandidate)}
