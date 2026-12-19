"""Exact retained bytes, semantic identities, frozen views and historical ranges."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError

import pipeline.research.captures as capture_module
from pipeline.contracts.models import SourcePointer
from pipeline.generate.saved_evidence import SavedEvidence
from pipeline.research.captures import (
    BlockRecord,
    CaptureStore,
    CategoryRecord,
    ContextEdge,
    ContextOrigin,
    ContextRecord,
    HeadingRecord,
    SourceCaptureV1,
    SourceIdentity,
    SourceRange,
    SourceView,
    TablePosition,
    VersionMarker,
    canonical_bytes,
    import_legacy_file,
)


def capture(store: CaptureStore, **changes) -> SourceCaptureV1:
    raw = store.put_raw(b"original material")
    payload = {
        "identity": SourceIdentity(
            wiki_id="warcraft_en",
            page_id=42,
            canonical_title="Old Grove",
            canonical_url="https://warcraft.wiki.gg/wiki/Old_Grove",
            revision_id=11,
        ),
        "acquisition_format": "rendered_html",
        "parser_version": "test_parser.v1",
        "content_status": "complete",
        "raw_object_refs": (raw,),
        "blocks": (
            BlockRecord(id="b0", index=0, kind="paragraph", text="  Élan 🐉 lives here.  "),
        ),
    }
    payload.update(changes)
    return SourceCaptureV1(**payload)


def pointer(value: SourceCaptureV1, start: int = 2, stop: int = 8) -> SourcePointer:
    text = value.blocks[0].text[start:stop]
    return SourcePointer(
        source_id=value.identity.source_id,
        revision_id=value.identity.revision_key,
        locator=f"capture:{value.digest}/block:0:{start}:{stop}",
        excerpt_hash=f"sha256:{sha256(text.encode('utf-8')).hexdigest()}",
    )


def test_view_verification_parses_shared_archive_once_then_rechecks_files(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path / "store")
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps([legacy_row(), legacy_row(source_id="other", revision_id="later")]))
    imported = import_legacy_file(path, store)
    view = SourceView(capture_digests=tuple(e.capture_digest for e in imported.entries),
                      legacy_resolvers=imported.entries)
    calls = []
    original = capture_module._legacy_rows

    def counted(data):
        calls.append(len(data))
        return original(data)

    monkeypatch.setattr(capture_module, "_legacy_rows", counted)
    store.put_view(view)
    assert len(calls) == 1
    store.get_view(view.digest)
    assert len(calls) == 2  # A separate operation does not trust a persistent cache.
    raw_path = store._path("raw", imported.original_file_sha256, ".bin")
    raw_path.write_bytes(b"changed after previous verification")
    with pytest.raises(ValueError, match="raw object hash mismatch"):
        store.get_view(view.digest)


def legacy_row(**changes):
    result = {
        "source_id": "src-grove",
        "revision_id": "mw:11",
        "name": "Old Grove",
        "url": "https://warcraft.wiki.gg/wiki/Old_Grove",
        "body": "  Élan 🐉 lives here.  ",
        "section_blocks": [{"text": "  Élan 🐉 lives here.  ", "section_role": "lead"}],
        "infobox": {"Type": "Zone"},
        "categories": ["Zones"],
    }
    result.update(changes)
    return result


def test_raw_bytes_deduplicate_and_reject_mismatch_or_corruption(tmp_path: Path):
    store = CaptureStore(tmp_path)
    data = b"\x00\xef\xbb\xbfexact\r\nbytes\xff"
    digest = store.put_raw(data)
    assert store.put_raw(data, expected_sha256=digest) == digest
    assert store.get_raw(digest) == data
    assert len(list(tmp_path.glob("raw/*/*.bin"))) == 1
    with pytest.raises(ValueError, match="hash mismatch"):
        store.put_raw(data + b"different", expected_sha256=digest)
    path = next(tmp_path.glob("raw/*/*.bin"))
    path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="hash mismatch"):
        store.get_raw(digest)
    with pytest.raises(ValueError, match="Immutable object"):
        store.put_raw(data)


def test_page_aliases_and_two_revisions_are_distinct_from_capture_identity(tmp_path: Path):
    store = CaptureStore(tmp_path)
    first = capture(store)
    moved_identity = first.identity.model_copy(
        update={
            "canonical_title": "Moved Grove",
            "canonical_url": "https://warcraft.wiki.gg/wiki/Moved_Grove",
            "aliases": ("Old Grove",),
        }
    )
    moved = capture(store, identity=moved_identity)
    later = capture(store, identity=first.identity.model_copy(update={"revision_id": 12}))
    assert moved.identity.source_id == later.identity.source_id == first.identity.source_id
    assert first.identity.revision_key == moved.identity.revision_key == "mw:11"
    assert later.identity.revision_key == "mw:12"
    assert len({store.put_capture(first), store.put_capture(moved), store.put_capture(later)}) == 3
    assert len(store.capture_digests()) == 3
    assert store.put_capture(first) == first.digest


def test_digest_includes_categories_context_versions_and_warnings(tmp_path: Path):
    store = CaptureStore(tmp_path)
    original = capture(store)
    variants = [
        capture(
            store, categories=(CategoryRecord(value="Classic zones", provenance="current_query"),)
        ),
        capture(store, context_warnings=("Unknown template expansion",)),
        capture(store, missing_capabilities=("rendered_templates",)),
        capture(store, contexts=(ContextRecord(id="tab", kind="tab", text="Horde"),)),
        capture(store, version_markers=(VersionMarker(id="patch", value="Patch 3.0"),)),
        capture(store, normalization_version="source_normalization.v2"),
    ]
    assert len({original.digest, *(item.digest for item in variants)}) == len(variants) + 1
    assert sha256(canonical_bytes(original)).hexdigest() == original.digest
    assert not any(
        key in original.model_dump() for key in ("acquired_at", "cache_headers", "era", "reveal")
    )


def test_restart_preserves_exact_unicode_range_and_frozen_membership(tmp_path: Path):
    store = CaptureStore(tmp_path)
    original = capture(store)
    store.put_capture(original)
    view = SourceView(capture_digests=(original.digest,))
    view_hash = store.put_view(view)
    evidence = pointer(original)
    restarted = CaptureStore(tmp_path)
    restored_view = restarted.get_view(view_hash)
    assert restarted.resolve(evidence, restored_view) == "Élan 🐉"
    # Later saved revisions cannot silently change the frozen view.
    later = capture(store, identity=original.identity.model_copy(update={"revision_id": 12}))
    store.put_capture(later)
    assert restarted.get_view(view_hash) == view
    assert restarted.resolve(evidence, view) == "Élan 🐉"
    with pytest.raises(ValueError, match="not selected"):
        restarted.resolve(pointer(later), view)
    with pytest.raises(ValueError, match="identity mismatch"):
        restarted.resolve(evidence.model_copy(update={"revision_id": "mw:12"}), view)
    with pytest.raises(ValueError, match="fingerprint"):
        restarted.resolve(evidence.model_copy(update={"excerpt_hash": "sha256:" + "0" * 64}), view)


def test_capture_and_view_are_frozen_and_hash_checked_on_restart(tmp_path: Path):
    store = CaptureStore(tmp_path)
    original = capture(store)
    store.put_capture(original)
    with pytest.raises(ValidationError):
        original.blocks[0].text = "mutated"
    with pytest.raises(ValidationError):
        SourceCaptureV1.model_validate_json(
            canonical_bytes({**original.model_dump(mode="json"), "era": "Retail"})
        )
    with pytest.raises(ValidationError):
        SourceView(capture_digests=(original.digest, original.digest))
    capture_file = next(tmp_path.glob("captures/*/*.json"))
    capture_file.write_bytes(
        canonical_bytes(original.model_copy(update={"context_warnings": ("Changed",)}))
    )
    with pytest.raises(ValueError, match="hash mismatch"):
        CaptureStore(tmp_path).get_capture(original.digest)
    with pytest.raises(ValueError, match="Immutable object"):
        store.put_capture(original)


@pytest.mark.parametrize("malformation", ["raw", "edge", "scope", "header", "version", "heading"])
def test_context_relations_cannot_escape_retained_coordinates(tmp_path: Path, malformation: str):
    store = CaptureStore(tmp_path)
    changes = {}
    if malformation == "raw":
        changes["contexts"] = (
            ContextRecord(
                id="notice",
                kind="notice",
                text="Notice",
                origins=(ContextOrigin(raw_sha256="0" * 64, locator_kind="dom", locator="/p[1]"),),
            ),
        )
    elif malformation == "edge":
        changes["context_edges"] = (
            ContextEdge(
                subject=SourceRange(target_kind="block", target_id="b0"), context_id="missing"
            ),
        )
    elif malformation == "scope":
        changes["contexts"] = (
            ContextRecord(
                id="notice",
                kind="notice",
                text="Notice",
                scope=(SourceRange(target_kind="block", target_id="b0", start=0, stop=500),),
            ),
        )
    elif malformation == "header":
        changes["blocks"] = (
            BlockRecord(
                id="b0",
                index=0,
                kind="cell",
                text="Value",
                table=TablePosition(
                    table_id="t0", row=0, column=0, header_context_ids=("missing",)
                ),
            ),
        )
    elif malformation == "version":
        changes["version_markers"] = (
            VersionMarker(id="v1", value="A"),
            VersionMarker(id="v1", value="B"),
        )
    else:
        changes["headings"] = (
            HeadingRecord(id="h1", parent_id="h2", text="Repeated", level=2, order=0),
            HeadingRecord(id="h2", parent_id="h1", text="Repeated", level=3, order=1),
        )
    with pytest.raises(ValidationError):
        capture(store, **changes)


def test_legacy_import_preserves_original_file_ids_fields_and_unicode_coordinates(tmp_path: Path):
    row = legacy_row()
    original = SavedEvidence([row])
    evidence = original.excerpt(original.captures[0], "block:0").pointer
    field_pointer = original.excerpt(original.captures[0], "field:infobox:Type").pointer
    data = json.dumps([row], ensure_ascii=False, indent=2).encode("utf-8") + b"\r\n"
    path = tmp_path / "source_snapshots.json"
    path.write_bytes(data)
    store = CaptureStore(tmp_path / "library")
    imported = import_legacy_file(path, store)
    assert path.read_bytes() == store.get_raw(imported.original_file_sha256) == data
    entry = imported.entries[0]
    assert entry.source_id == evidence.source_id == "src-grove"
    assert entry.revision_id == evidence.revision_id == "mw:11"
    assert entry.locator_capture_digest == original.captures[0].digest
    assert entry.row_index == 0
    capture_value = store.get_capture(entry.capture_digest)
    assert capture_value.identity.page_id is None
    assert capture_value.content_status == "legacy_context_loss"
    assert capture_value.identity.source_id == "src-grove"
    view = SourceView(capture_digests=(entry.capture_digest,), legacy_resolvers=(entry,))
    digest = store.put_view(view)
    restarted = CaptureStore(tmp_path / "library")
    assert restarted.resolve(evidence, restarted.get_view(digest)) == "Élan 🐉 lives here."
    assert restarted.resolve(field_pointer, restarted.get_view(digest)) == "Zone"


def test_legacy_collisions_never_choose_first_or_last_wrapper(tmp_path: Path):
    one = legacy_row()
    two = legacy_row(categories=["Classic zones"], auxiliary_role="profile")
    old = SavedEvidence([one])
    key = "src-grove", "mw:11", old.captures[0].digest
    wrappers = set()
    for index, rows in enumerate(([one, two], [two, one])):
        path = tmp_path / f"sources-{index}.json"
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        imported = import_legacy_file(path, CaptureStore(tmp_path / f"store-{index}"))
        assert len({entry.capture_digest for entry in imported.entries}) == 2
        with pytest.raises(ValueError, match="ambiguous_legacy_context"):
            imported.select(key)
        selected = imported.select(key, imported.entries[rows.index(two)].wrapper_sha256)
        wrappers.add(selected.wrapper_sha256)
        assert selected.row_index == rows.index(two)
    assert len(wrappers) == 1


def test_duplicate_wrappers_are_equivalent_and_selection_is_deterministic(tmp_path: Path):
    path = tmp_path / "sources.ndjson"
    path.write_text("\n".join(json.dumps(legacy_row()) for _ in range(2)), encoding="utf-8")
    imported = import_legacy_file(path, CaptureStore(tmp_path / "store"))
    assert len(imported.entries) == 2  # Retain both original row coordinates.
    assert imported.select(imported.entries[0].key).row_index == 0


def test_view_rejects_a_resolver_bound_to_the_wrong_legacy_wrapper(tmp_path: Path):
    path = tmp_path / "sources.json"
    path.write_text(
        json.dumps([legacy_row(), legacy_row(categories=["Classic zones"])]), encoding="utf-8"
    )
    store = CaptureStore(tmp_path / "store")
    imported = import_legacy_file(path, store)
    first, second = imported.entries
    wrong = first.model_copy(update={"capture_digest": second.capture_digest})
    view = SourceView(capture_digests=(second.capture_digest,), legacy_resolvers=(wrong,))
    with pytest.raises(ValueError, match="original wrapper"):
        store.put_view(view)


def test_legacy_known_context_and_origins_survive_without_invented_ancestry(tmp_path: Path):
    row = legacy_row(
        parse_html="<h2>History</h2><p>Retained fragment</p>",
        parse_html_truncated=True,
        section_blocks=[
            {
                "text": "A report.",
                "parent_section_role": "history",
                "section_role": "witness",
                "links": [{"anchor_text": "report", "href": "/wiki/Report"}],
            }
        ],
    )
    path = tmp_path / "sources.json"
    path.write_text(json.dumps([row]), encoding="utf-8")
    store = CaptureStore(tmp_path / "store")
    imported = import_legacy_file(path, store)
    value = store.get_capture(imported.entries[0].capture_digest)
    assert value.headings == ()  # Legacy role strings cannot recover real heading occurrences.
    assert {context.text for context in value.contexts} == {"history", "witness"}
    assert len(value.context_edges) == 2
    assert all(edge.subject.target_id == "block:0" for edge in value.context_edges)
    link = value.blocks[0].links[0]
    assert link.href == "/wiki/Report"
    assert link.origins[0].locator == "$[0].section_blocks[0].links[0]"
    assert value.categories[0].origins[0].locator == "$[0].categories[0]"
    assert any("truncated" in warning for warning in value.context_warnings)


def test_empty_complete_is_distinct_from_partial_and_missing_raw_cannot_publish(tmp_path: Path):
    store = CaptureStore(tmp_path)
    empty = capture(store, blocks=())
    partial = capture(
        store, blocks=(), content_status="partial", missing_capabilities=("rendered_templates",)
    )
    assert empty.digest != partial.digest
    assert store.get_capture(store.put_capture(empty)).content_status == "complete"
    assert store.get_capture(store.put_capture(partial)).content_status == "partial"
    absent = capture(store, raw_object_refs=("0" * 64,))
    with pytest.raises(FileNotFoundError):
        store.put_capture(absent)
    assert absent.digest not in store.capture_digests()


def test_views_bind_order_policy_and_immutable_bytes(tmp_path: Path):
    store = CaptureStore(tmp_path)
    one = capture(store)
    two = capture(store, context_warnings=("Second context",))
    for value in (one, two):
        store.put_capture(value)
    view = SourceView(capture_digests=(one.digest, two.digest))
    digest = store.put_view(view)
    assert digest == store.put_view(view)
    assert SourceView(capture_digests=(two.digest, one.digest)).digest != digest
    assert view.model_copy(update={"parser_policy_version": "reader.v2"}).digest != digest
    path = next(tmp_path.glob("views/*/*.json"))
    path.write_bytes(
        canonical_bytes(view.model_copy(update={"parser_policy_version": "reader.v2"}))
    )
    with pytest.raises(ValueError, match="hash mismatch"):
        CaptureStore(tmp_path).get_view(digest)
    with pytest.raises(ValueError, match="Immutable object"):
        store.put_view(view)


def test_ordinary_capture_reads_reuse_validated_model_but_not_exposed_objects(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path / "store")
    value = capture(store)
    key = store.put_capture(value)
    calls = []
    validate = SourceCaptureV1.model_validate_json
    def counted(data, **kwargs):
        calls.append(len(data))
        return validate(data, **kwargs)
    monkeypatch.setattr(SourceCaptureV1, "model_validate_json", counted)
    first = store.get_capture(key)
    object.__setattr__(first.blocks[0], "text", "A caller changed its returned model")
    second = store.get_capture(key)
    assert len(calls) == 1
    assert second == value and second is not first and second.blocks[0] is not first.blocks[0]
    assert store._validated_captures[key][1] is not second
    assert store.resolve(pointer(value), SourceView(capture_digests=(key,))) == value.blocks[0].text[2:8]
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["changed_capture", "deleted_capture", "changed_raw", "deleted_raw"])
def test_warm_model_cache_rechecks_actual_capture_and_raw_bytes(tmp_path, kind):
    store = CaptureStore(tmp_path / "store")
    value = capture(store)
    key = store.put_capture(value)
    store.get_capture(key)
    raw = kind.endswith("raw")
    target = store._path("raw" if raw else "captures", value.raw_object_refs[0] if raw else key,
        ".bin" if raw else ".json")
    if kind.startswith("deleted"):
        target.unlink()
        with pytest.raises(FileNotFoundError):
            store.get_capture(key)
    else:
        target.write_bytes(b"changed retained bytes")
        with pytest.raises(ValueError, match="raw object hash mismatch" if raw else "capture hash mismatch"):
            store.get_capture(key)


def test_invalid_model_with_matching_raw_bytes_digest_is_never_cached(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path / "store")
    data = canonical_bytes({"schema_version":"source_capture.v1"})
    key = sha256(data).hexdigest()
    target = store._path("captures", key, ".json")
    target.parent.mkdir(parents=True)
    target.write_bytes(data)
    calls = []
    validate = SourceCaptureV1.model_validate_json
    def counted(data, **kwargs):
        calls.append(len(data))
        return validate(data, **kwargs)
    monkeypatch.setattr(SourceCaptureV1, "model_validate_json", counted)
    for _ in range(2):
        with pytest.raises(ValidationError):
            store.get_capture(key)
    assert len(calls) == 2 and not store._validated_captures


def test_explicit_batch_keeps_its_old_cadence_and_cannot_poison_private_cache(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path / "store")
    value = capture(store)
    key = store.put_capture(value)
    store.get_capture(key)
    calls = []
    validate = SourceCaptureV1.model_validate_json
    def counted(data, **kwargs):
        calls.append(len(data))
        return validate(data, **kwargs)
    monkeypatch.setattr(SourceCaptureV1, "model_validate_json", counted)
    with store.verification_batch():
        batched = store.get_capture(key)
        assert store.get_capture(key) is batched
        assert store._validated_captures[key][1] is not batched
        object.__setattr__(batched.blocks[0], "text", "Only the old batch object changed")
    assert store.get_capture(key) == value
    assert len(calls) == 1
    fresh = CaptureStore(store.root)
    assert fresh.get_capture(key) == value
    assert len(calls) == 2  # A restarted/new store fully validates again.


def test_ordinary_model_lru_enforces_entry_count_and_recency(tmp_path):
    store = CaptureStore(tmp_path / "store")
    keys = [store.put_capture(capture(store, parser_version=f"parser-{i}")) for i in range(33)]
    for key in keys[:32]:
        store.get_capture(key)
    store.get_capture(keys[0])
    store.get_capture(keys[32])
    assert len(store._validated_captures) == 32
    assert keys[0] in store._validated_captures and keys[1] not in store._validated_captures
    assert store._validated_capture_bytes == sum(size for size, _ in store._validated_captures.values())


def test_ordinary_model_lru_enforces_serialized_byte_budget(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path / "store")
    keys = [store.put_capture(capture(store, parser_version=f"parser-{i}")) for i in range(2)]
    sizes = [store._path("captures", key, ".json").stat().st_size for key in keys]
    budget = max(sizes)
    monkeypatch.setattr(capture_module, "_CAPTURE_MODEL_CACHE_MAX_BYTES", budget)
    for key in keys:
        store.get_capture(key)
    assert list(store._validated_captures) == [keys[1]]
    assert store._validated_capture_bytes <= budget
    uncached = CaptureStore(store.root)
    monkeypatch.setattr(capture_module, "_CAPTURE_MODEL_CACHE_MAX_BYTES", min(sizes) - 1)
    assert uncached.get_capture(keys[0])
    assert not uncached._validated_captures and uncached._validated_capture_bytes == 0
