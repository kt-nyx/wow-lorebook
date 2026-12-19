"""Execute and replay the private and public assessments of a C caption."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from pipeline.aag.contracts import AagOperation
from pipeline.aag.gazetteer_review import validate
from pipeline.aag.service import _protocol_request, _save_exact
from pipeline.ai.codex_web_client import verify_saved_web_session
from pipeline.research.runtime import digest

WEB = 2_500_000
LOCAL = 60_000


def invoke(client, root: Path, run_id: str, deadline: float, key: str, request: dict,
           model, text: str, *, web: bool = False):
    feedback = None
    for suffix in ("", "-format"):
        op = key + suffix
        effective = _protocol_request(request, feedback)
        native = None
        try:
            native = client.run_json(run_id=run_id, operation_id=op, role=op, run_dir=root,
                                     deadline=deadline, reservation_tokens=WEB if web else LOCAL, **effective)
            value = model.model_validate(native.value)
            validate(value, text)
        except Exception as exc:
            if suffix or not (native is not None and isinstance(exc, ValueError)
                              or getattr(exc, "repairable", False)):
                raise
            feedback = "Return a valid schema response. Use exact quotes, consistent decisions and source URLs."
            _save_exact(root / "invalid" / (key + ".json"), {"error": str(exc)[:2000]})
            continue
        return value, AagOperation(operation_id=op, role="checker" if web else "reader",
            request_fingerprint=native.request_fingerprint, receipt_path=str(native.receipt_path.resolve()),
            receipt_sha256=sha256(native.receipt_path.read_bytes()).hexdigest(),
            payload_sha256=digest(effective["payload"]), instructions_sha256=digest(effective["instructions"]),
            output_schema_sha256=digest(effective["output_schema"]), value_sha256=digest(value.model_dump(mode="json")),
            usage=native.usage, source_events=list(native.source_events), protocol_feedback=feedback)
    raise AssertionError("unreachable")


def verify_op(operation, request, value, *, root, profile, run_id, key, web, verify_native, deadline, ledger_path):
    req = _protocol_request(request, operation.protocol_feedback)
    expected = key + ("-format" if operation.protocol_feedback else "")
    if (operation.role != ("checker" if web else "reader") or operation.operation_id != expected
            or operation.payload_sha256 != digest(req["payload"])
            or operation.instructions_sha256 != digest(req["instructions"])
            or operation.output_schema_sha256 != digest(req["output_schema"])
            or operation.value_sha256 != digest(value.model_dump(mode="json"))
            or bool(operation.source_events) != web):
        raise ValueError("C assessment assignment or evidence mismatch")
    if not verify_native:
        return
    receipt = root / "model-operations" / expected / "codex-response-receipt.json"
    if (not receipt.resolve().is_relative_to(root.resolve())
            or sha256(receipt.read_bytes()).hexdigest() != operation.receipt_sha256):
        raise ValueError("C assessment receipt changed")
    native = verify_saved_web_session(receipt, expected_request_fingerprint=operation.request_fingerprint)
    saved = json.loads((receipt.parent / "codex-request.json").read_bytes())
    if (any(saved.get(k) != v for k, v in req.items()) or saved["execution"] != profile
            or saved["run_id"] != run_id or saved["operation_id"] != expected or saved["role"] != expected
            or saved["ledger_path"] != ledger_path or saved["absolute_deadline"] != deadline
            or native.value != value.model_dump(mode="json") or native.usage != operation.usage
            or list(native.source_events) != operation.source_events):
        raise ValueError("C assessment receipt does not cover the actual request")
