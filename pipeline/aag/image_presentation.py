"""Present complete image-AAG groups from actual writer delivery evidence."""

from __future__ import annotations

import html
import json
import os
from collections.abc import Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from pipeline.research.runtime import atomic_bytes, atomic_json, digest


def _result(value: Any) -> tuple[Any, Path | None]:
    if isinstance(value, (str, Path)):
        from pipeline.aag.service import load_aag_result

        path = Path(value).resolve()
        if path.is_dir():
            path = path / "aag-result.json"
        base_dir = path.parent.parent if path.parent.name == "snapshots" else path.parent
        return load_aag_result(path, base_dir=base_dir), base_dir
    if isinstance(value, dict):
        from pipeline.aag.image_generation import AagImageResult

        return AagImageResult.model_validate(value), None
    return value, None


def _inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Presentation image evidence escapes its declared run")
    return path


def _source_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Presentation source link is not a public web URL")
    return value


def _row(result: Any, base_dir: Path | None = None) -> dict[str, Any]:
    from pipeline.ai.codex_web_client import verify_saved_web_session

    pack = result.image_pack
    row = result.latest_round
    if row is None:
        return {
            "subject_id": result.task.subject.id,
            "name": result.task.subject.name,
            "state": result.state,
            "ready": False,
            "caption": None,
            "images": [],
            "failure": result.failure or "No generated image caption",
            "result_sha256": result.result_sha256,
        }
    operation = row.author_operation
    original_run_dir = Path(result.run_dir).resolve()
    run_dir = Path(base_dir or result.run_dir).resolve()
    receipt_path = Path(operation.receipt_path)
    if receipt_path.is_absolute() and base_dir is not None:
        try:
            receipt_path = run_dir / receipt_path.relative_to(original_run_dir)
        except ValueError as exc:
            raise ValueError("Writer receipt is outside the original producing run") from exc
    elif not receipt_path.is_absolute():
        receipt_path = run_dir / receipt_path
    receipt_path = receipt_path.resolve()
    if not receipt_path.is_relative_to(run_dir):
        raise ValueError("Writer receipt is outside the producing run")
    receipt_bytes = receipt_path.read_bytes()
    if sha256(receipt_bytes).hexdigest() != operation.receipt_sha256:
        raise ValueError("Writer receipt changed before presentation")
    native = verify_saved_web_session(
        receipt_path, expected_request_fingerprint=operation.request_fingerprint
    )
    receipt = json.loads(receipt_bytes)
    delivery = getattr(native, "image_delivery", None)
    if (
        not delivery
        or receipt.get("image_delivery") != delivery
        or delivery.get("run_id") != result.run_id
        or delivery.get("operation_id") != operation.operation_id
        or delivery.get("request_fingerprint") != operation.request_fingerprint
    ):
        raise ValueError("Writer delivery does not match the selected native operation")
    if native.value != row.candidate.model_dump(mode="json"):
        raise ValueError("Presented caption differs from the actual native writer output")
    if result.image_pack_sha256 != pack.pack_sha256:
        raise ValueError("Presented result lost accepted image-pack binding")
    bound = pack.images
    delivered = delivery.get("attachments", [])
    if len(delivered) != len(bound):
        raise ValueError("Presentation images differ from writer input count")
    pack_root = run_dir / "image-evidence"
    if not pack_root.is_dir():
        pack_root = Path(pack.root_dir).resolve()
    originals = {item.id: item for item in pack.originals}
    candidates = {item.id: item for item in pack.candidates}
    images = []
    for ordinal, (actual, prepared) in enumerate(zip(delivered, bound), 1):
        for key in ("bytes_sha256", "byte_length", "mime_type", "width", "height"):
            if actual.get(key) != getattr(prepared, key):
                raise ValueError("Writer-delivered image differs from accepted prepared input")
        if actual.get("ordinal") != ordinal:
            raise ValueError("Writer delivery image order changed")
        path = _inside(run_dir, actual["retained_path"])
        data = path.read_bytes()
        if len(data) != prepared.byte_length or sha256(data).hexdigest() != prepared.bytes_sha256:
            raise ValueError("Actual retained writer input bytes changed")
        original = originals.get(prepared.original_id)
        if original is None or original.bytes_sha256 != prepared.original_sha256:
            raise ValueError("Presented image lost original-source association")
        candidate = candidates.get(original.candidate_id)
        if candidate is None:
            raise ValueError("Presented original has no observed source candidate")
        original_path = _inside(pack_root, original.path)
        if sha256(original_path.read_bytes()).hexdigest() != original.bytes_sha256:
            raise ValueError("Presented original bytes changed")
        images.append(
            {
                "ordinal": ordinal,
                "asset_id": actual["asset_id"],
                "prepared_image_id": prepared.id,
                "bytes_sha256": prepared.bytes_sha256,
                "byte_length": prepared.byte_length,
                "mime_type": prepared.mime_type,
                "width": prepared.width,
                "height": prepared.height,
                "writer_input_path": str(path),
                "source_page_url": _source_url(candidate.source_page_url),
                "source_kind": prepared.source_kind,
                "use_scope": prepared.use_scope,
                "preparation": prepared.recipe,
                "crop_box": list(prepared.crop_box) if prepared.crop_box else None,
                "original_path": str(original_path),
                "original_sha256": original.bytes_sha256,
                "original_width": original.width,
                "original_height": original.height,
                "original_private": True,
            }
        )
    return {
        "subject_id": result.task.subject.id,
        "name": result.task.subject.name,
        "depiction_id": result.task.depiction.id,
        "state": result.state,
        "ready": result.ready,
        "caption": row.candidate.text,
        "candidate_id": row.candidate_id,
        "round": row.number,
        "raw_or_corrected": "raw" if row.number == 0 else "corrected",
        "result_sha256": result.result_sha256,
        "image_pack_sha256": pack.pack_sha256,
        "run_id": result.run_id,
        "run_dir": str(run_dir),
        "writer_operation_id": operation.operation_id,
        "writer_receipt_path": str(receipt_path),
        "writer_receipt_sha256": operation.receipt_sha256,
        "writer_request_fingerprint": operation.request_fingerprint,
        "delivery_sha256": digest(delivery),
        "failure": result.failure,
        "images": images,
    }


def _relative_url(path: str, output_dir: Path) -> str:
    try:
        relative = Path(os.path.relpath(path, output_dir)).as_posix()
    except ValueError:
        return Path(path).as_uri()
    return quote(relative, safe="/:")


def _markdown(index: dict[str, Any]) -> str:
    lines = [
        "# " + index["batch_id"],
        "",
        index["selection_reason"],
        "",
        "Status: "
        + index["status"]
        + ". Captions are unchanged; pictures are exact retained writer inputs.",
        "",
    ]
    for row in index["rows"]:
        lines += [
            "## " + row["name"],
            "",
            row["caption"] or "No generated caption available.",
            "",
            "State: " + row["state"] + ".",
            "",
        ]
        for image in row["images"]:
            path = Path(image["writer_input_path"]).as_posix()
            lines += [
                f"![Writer input {image['ordinal']}](<{path}>)",
                "",
                f"[Exact writer input](<{path}>) · [Source page](<{image['source_page_url']}>)",
                "",
                f"{image['source_kind']}; {image['preparation']}; {image['width']} × {image['height']}.",
                "",
                f"[Private original: may contain interface/story information](<{Path(image['original_path']).as_posix()}>)",
                "",
            ]
        if row.get("failure"):
            lines += ["Finding: " + row["failure"], ""]
    return "\n".join(lines)


def _html(index: dict[str, Any], output_dir: Path) -> str:
    esc = html.escape
    body = [
        "<!doctype html><html><head><meta charset='utf-8'><title>"
        + esc(index["batch_id"])
        + "</title>",
        "<style>body{font:17px system-ui;max-width:1250px;margin:30px auto;padding:0 20px;background:#181b20;color:#ececec}a{color:#9dcfff}section{border-top:1px solid #555;padding:20px 0}.images{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:16px}figure{margin:0}img{width:100%;height:auto}figcaption{font-size:14px;line-height:1.5}.caption{font-size:21px;line-height:1.5}small{color:#bdc6d1}</style></head><body>",
        "<h1>" + esc(index["batch_id"]) + "</h1><p>" + esc(index["selection_reason"]) + "</p>",
        "<p>Status: "
        + esc(index["status"])
        + ". Captions are unchanged; images are exact retained writer inputs.</p>",
    ]
    for row in index["rows"]:
        body += [
            "<section><h2>"
            + esc(row["name"])
            + "</h2><p class='caption'>"
            + esc(row["caption"] or "No generated caption available.")
            + "</p>",
            "<p><small>" + esc(row["state"]) + "</small></p><div class='images'>",
        ]
        for image in row["images"]:
            exact = esc(_relative_url(image["writer_input_path"], output_dir), quote=True)
            original = esc(_relative_url(image["original_path"], output_dir), quote=True)
            source = esc(image["source_page_url"], quote=True)
            body += [
                f"<figure><a href='{exact}'><img src='{exact}' alt='Writer input {image['ordinal']}' loading='lazy'></a><figcaption>",
                f"Input {image['ordinal']} · <a href='{exact}'>Exact file</a> · <a href='{source}'>Source page</a><br>",
                esc(
                    f"{image['source_kind']}; {image['preparation']}; {image['width']} × {image['height']}"
                ),
                f"<details><summary>Private source original</summary><a href='{original}'>Original may contain interface/story information</a></details></figcaption></figure>",
            ]
        body.append("</div>")
        if row.get("failure"):
            body.append("<p>Finding: " + esc(row["failure"]) + "</p>")
        body.append("</section>")
    return "".join(body) + "</body></html>"


def build_image_presentation(
    results: Sequence[Any] | Mapping[str, Any],
    *,
    output_dir: Path,
    batch_id: str,
    selection_reason: str,
    expected_subject_ids: Sequence[str] | None = None,
) -> Path:
    """Save one complete scheduled group; missing subjects remain visible."""
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    source = results.values() if isinstance(results, Mapping) else results
    rows = [_row(*_result(value)) for value in source if value is not None]
    by_id = {row["subject_id"]: row for row in rows}
    if len(by_id) != len(rows):
        raise ValueError("Presentation cannot select between per-subject alternatives")
    expected = list(expected_subject_ids or by_id)
    if len(set(expected)) != len(expected) or set(by_id) - set(expected):
        raise ValueError("Presentation subjects differ from scheduled group")
    ordered = [
        by_id.get(
            subject,
            {
                "subject_id": subject,
                "name": subject,
                "state": "missing",
                "ready": False,
                "caption": None,
                "images": [],
                "failure": "Scheduled subject has no result",
            },
        )
        for subject in expected
    ]
    present = all(row["caption"] and row["images"] for row in ordered)
    ready = bool(ordered) and all(row["ready"] for row in ordered)
    index = {
        "schema_version": "aag_image_presentation.v1",
        "batch_id": batch_id,
        "selection_reason": selection_reason,
        "expected_subject_ids": expected,
        "all_outputs_present": bool(ordered) and bool(present),
        "all_ready": ready,
        "status": "ready" if ready else "findings_remain" if present and ordered else "incomplete",
        "rows": ordered,
    }
    index["presentation_sha256"] = digest(index)
    path = output_dir / "index.json"
    if path.exists() and json.loads(path.read_bytes()) != index:
        raise ValueError("Presentation changed; preserve it and use a new output directory")
    atomic_json(path, index)
    atomic_bytes(output_dir / "captions-and-images.md", _markdown(index).encode("utf-8"))
    atomic_bytes(output_dir / "gallery.html", _html(index, output_dir).encode("utf-8"))
    return path
