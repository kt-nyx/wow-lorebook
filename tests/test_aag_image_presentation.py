"""Presentation follows actual writer delivery rather than candidate metadata."""

import io
import json
import shutil
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from pipeline.aag.contracts import AagCandidate
from pipeline.aag.image_presentation import build_image_presentation
from pipeline.research.runtime import atomic_json


def fixture_result(tmp_path, monkeypatch, caption="Stone halls."):
    run = tmp_path / "run"
    folder = run / "model-operations" / "author-0"
    folder.mkdir(parents=True)
    raw = io.BytesIO()
    Image.new("RGB", (20, 10), "teal").save(raw, "PNG")
    data = raw.getvalue()
    h = sha256(data).hexdigest()
    delivered_path = folder / "input-images" / f"{h}.png"
    delivered_path.parent.mkdir()
    delivered_path.write_bytes(data)
    original_path = run / "image-evidence" / "original.png"
    original_path.parent.mkdir()
    original_path.write_bytes(data)
    candidate = AagCandidate(text=caption)
    delivery = {
        "run_id": "run",
        "operation_id": "author-0",
        "request_fingerprint": "a" * 64,
        "attachments": [
            {
                "ordinal": 1,
                "asset_id": "image-01",
                "bytes_sha256": h,
                "byte_length": len(data),
                "mime_type": "image/png",
                "width": 20,
                "height": 10,
                "retained_path": delivered_path.relative_to(run).as_posix(),
            }
        ],
    }
    receipt = folder / "codex-response-receipt.json"
    atomic_json(receipt, {"image_delivery": delivery})
    op = SimpleNamespace(
        receipt_path=str(receipt),
        receipt_sha256=sha256(receipt.read_bytes()).hexdigest(),
        request_fingerprint="a" * 64,
        operation_id="author-0",
    )
    monkeypatch.setattr(
        "pipeline.ai.codex_web_client.verify_saved_web_session",
        lambda path, **kwargs: SimpleNamespace(
            image_delivery=delivery, value=candidate.model_dump(mode="json")
        ),
    )
    image = SimpleNamespace(
        id="writer-image",
        original_id="original",
        original_sha256=h,
        bytes_sha256=h,
        byte_length=len(data),
        mime_type="image/png",
        width=20,
        height=10,
        source_kind="screenshot",
        use_scope="static_scene",
        recipe="unchanged.v1",
        crop_box=None,
    )
    pack = SimpleNamespace(
        pack_sha256="b" * 64,
        root_dir=str(run / "image-evidence"),
        images=[image],
        originals=[
            SimpleNamespace(
                id="original",
                candidate_id="observed",
                bytes_sha256=h,
                path="original.png",
                width=20,
                height=10,
            )
        ],
        candidates=[SimpleNamespace(id="observed", source_page_url="https://source.test/page")],
    )
    result = SimpleNamespace(
        task=SimpleNamespace(
            subject=SimpleNamespace(id="instance-example", name="Example"),
            depiction=SimpleNamespace(id="retail"),
        ),
        image_pack=pack,
        image_pack_sha256=pack.pack_sha256,
        latest_round=SimpleNamespace(
            candidate=candidate, author_operation=op, number=0, candidate_id="candidate-0"
        ),
        run_dir=str(run),
        run_id="run",
        state="ready",
        ready=True,
        failure=None,
        result_sha256="c" * 64,
    )
    return result, delivered_path, delivery


def test_exact_inputs_and_caption_render_without_remote_hotlink(tmp_path, monkeypatch):
    result, delivered, _ = fixture_result(tmp_path, monkeypatch, "<script>alert('x')</script>")
    out = tmp_path / "presentation"
    path = build_image_presentation(
        [result],
        output_dir=out,
        batch_id="Complete group",
        selection_reason="Whole group selected",
        expected_subject_ids=["instance-example"],
    )
    value = json.loads(path.read_bytes())
    row = value["rows"][0]
    assert row["caption"] == result.latest_round.candidate.text
    assert row["images"][0]["writer_input_path"] == str(delivered)
    assert value["all_outputs_present"] and value["all_ready"]
    html = (out / "gallery.html").read_text(encoding="utf-8")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<img src='http" not in html
    assert "Exact file" in html and "Private source original" in html
    assert str(delivered).replace("\\", "/") in (out / "captions-and-images.md").read_text(
        encoding="utf-8"
    )


def test_missing_scheduled_subject_is_explicit_incomplete(tmp_path, monkeypatch):
    result, _, _ = fixture_result(tmp_path, monkeypatch)
    path = build_image_presentation(
        [result],
        output_dir=tmp_path / "presentation",
        batch_id="group",
        selection_reason="scheduled",
        expected_subject_ids=["instance-example", "zone-missing"],
    )
    value = json.loads(path.read_bytes())
    assert value["status"] == "incomplete" and not value["all_ready"]
    assert value["rows"][1]["state"] == "missing" and value["rows"][1]["images"] == []


def test_relocated_result_uses_retained_images_without_rewriting_producer(tmp_path, monkeypatch):
    result, _, _ = fixture_result(tmp_path, monkeypatch)
    original_run = result.run_dir
    archive = tmp_path / "archive"
    shutil.copytree(original_run, archive)
    (archive / "aag-result.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("pipeline.aag.service.load_aag_result", lambda path, **kwargs: result)
    path = build_image_presentation(
        [archive],
        output_dir=tmp_path / "presentation",
        batch_id="group",
        selection_reason="scheduled",
    )
    row = json.loads(path.read_bytes())["rows"][0]
    assert Path(row["images"][0]["writer_input_path"]).is_relative_to(archive)
    assert Path(row["images"][0]["original_path"]).is_relative_to(archive)
    assert result.run_dir == original_run


def test_actual_delivered_byte_change_fails_presentation(tmp_path, monkeypatch):
    result, delivered, _ = fixture_result(tmp_path, monkeypatch)
    delivered.write_bytes(b"different bytes")
    with pytest.raises(ValueError, match="retained writer input"):
        build_image_presentation(
            [result], output_dir=tmp_path / "out", batch_id="group", selection_reason="scheduled"
        )


def test_delivery_must_match_pack_and_not_per_place_winner_pool(tmp_path, monkeypatch):
    result, _, delivery = fixture_result(tmp_path, monkeypatch)
    delivery["attachments"][0]["bytes_sha256"] = "d" * 64
    # Preserve a coherent receipt fingerprint after changing it; the pack still disagrees.
    receipt = result.latest_round.author_operation.receipt_path
    atomic_json(Path(receipt), {"image_delivery": delivery})
    result.latest_round.author_operation.receipt_sha256 = sha256(
        Path(receipt).read_bytes()
    ).hexdigest()
    with pytest.raises(ValueError, match="accepted prepared input"):
        build_image_presentation(
            [result], output_dir=tmp_path / "out", batch_id="group", selection_reason="scheduled"
        )
    delivery["attachments"][0]["bytes_sha256"] = result.image_pack.images[0].bytes_sha256
    atomic_json(Path(receipt), {"image_delivery": delivery})
    result.latest_round.author_operation.receipt_sha256 = sha256(
        Path(receipt).read_bytes()
    ).hexdigest()
    with pytest.raises(ValueError, match="per-subject alternatives"):
        build_image_presentation(
            [result, result],
            output_dir=tmp_path / "out2",
            batch_id="group",
            selection_reason="scheduled",
        )
