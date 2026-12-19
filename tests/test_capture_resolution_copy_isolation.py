"""Span resolution keeps checked source identity without copying whole models."""
from hashlib import sha256

import pytest
from test_research_captures import capture, pointer

from pipeline.contracts.models import SourcePointer
from pipeline.research.captures import CaptureStore, FieldRecord, SourceCaptureV1, SourceView


def test_resolve_reads_checked_unicode_spans_without_whole_model_copies(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path)
    value = capture(store, fields=(FieldRecord(id="infobox:Flavor", group="infobox",
        name="Flavor", text="Dark halls 🐉 and ancient books"),))
    key = store.put_capture(value)
    view = SourceView(capture_digests=(key,))
    exposed = store.get_capture(key)
    block_text = exposed.blocks[0].text[2:8]
    field_text = exposed.fields[0].text[0:12]
    field_pointer = SourcePointer(source_id=value.identity.source_id, revision_id=value.identity.revision_key,
        locator=f"capture:{key}/field:infobox:Flavor:0:12",
        excerpt_hash="sha256:" + sha256(field_text.encode("utf-8")).hexdigest())
    # Even a caller deliberately escaping the frozen-model guard cannot affect
    # either the private lookup or the next public defensive copy.
    object.__setattr__(exposed.blocks[0], "text", "caller changed a block")
    object.__setattr__(exposed.fields[0], "text", "caller changed a field")
    copies = []
    original = SourceCaptureV1.model_copy

    def counted(self, **kwargs):
        copies.append(kwargs)
        return original(self, **kwargs)

    monkeypatch.setattr(SourceCaptureV1, "model_copy", counted)
    for _ in range(3):
        assert store.resolve(pointer(value), view) == block_text
        assert store.resolve(field_pointer, view) == field_text
    assert copies == []
    fresh = store.get_capture(key)
    assert copies == [{"deep": True}]
    assert fresh == value and fresh is not exposed
    assert fresh.blocks[0] is not store._validated_captures[key][1].blocks[0]
    assert fresh.fields[0] is not store._validated_captures[key][1].fields[0]


@pytest.mark.parametrize("kind", ["changed_capture", "deleted_capture", "changed_raw", "deleted_raw"])
def test_warm_resolve_still_checks_actual_capture_and_raw_objects(tmp_path, kind):
    store = CaptureStore(tmp_path)
    value = capture(store)
    key = store.put_capture(value)
    view = SourceView(capture_digests=(key,))
    assert store.resolve(pointer(value), view) == value.blocks[0].text[2:8]
    raw = kind.endswith("raw")
    target = store._path("raw" if raw else "captures", value.raw_object_refs[0] if raw else key,
        ".bin" if raw else ".json")
    if kind.startswith("deleted"):
        target.unlink()
        with pytest.raises(FileNotFoundError):
            store.resolve(pointer(value), view)
    else:
        target.write_bytes(b"changed retained bytes")
        with pytest.raises(ValueError, match="raw object hash mismatch" if raw else "capture hash mismatch"):
            store.resolve(pointer(value), view)
