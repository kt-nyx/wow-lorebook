"""A literal source name can differ from the wiki's disambiguated identity."""

import pytest

from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.registry import EntityRegistry, RegistrationBatch, RegistryProposal


def _reader(tmp_path, names, *, title="The Hall (instance)"):
    store = CaptureStore(tmp_path / "objects")
    text = (
        "{{Infobox instance\n"
        + "".join(f"|name={name}\n" for name in names)
        + "|type=dungeon\n}}\nThe Hall is a dungeon in The Grove."
    )
    raw = store.put_raw(text.encode())
    identity = SourceIdentity(
        wiki_id="synthetic",
        page_id=11,
        revision_id=22,
        canonical_title=title,
        canonical_url="https://warcraft.wiki.gg/wiki/The_Hall_(instance)",
    )
    cap = normalize_wikitext(text, identity=identity, raw_object_hash=raw)
    store.put_capture(cap)
    reader = CaptureLibrary(
        store,
        SourceView(capture_digests=(cap.digest,)),
        bindings={
            cap.digest: CaptureBinding(
                project_page_id="instance-hall",
                source_role="primary",
                entity_type="instance",
                parent_zone_id="zone-grove",
            )
        },
    )
    return reader, cap, next(iter(reader.documents))


def test_plain_infobox_display_alias_preserves_canonical_identity_and_exact_name_proof(tmp_path):
    reader, cap, doc = _reader(tmp_path, ["The Hall"])
    original = reader.store.get_capture(cap.digest)
    header = reader.documents[doc]
    assert header["name"] == reader.metadata("instance-hall")["name"] == "The Hall"
    assert header["name_origin"] == "infobox_name"
    assert header["source_id"] == cap.identity.source_id == "mw:synthetic:11"
    assert header["url"] == cap.identity.canonical_url
    assert cap.identity.canonical_title == "The Hall (instance)"
    target = reader.registry_targets("instance-hall")["instance-hall"]
    extra = set(target["metadata_evidence_ids"]) - set(target["evidence_ids"])
    assert len(extra) == 1
    record = reader.record(extra.pop())
    assert record["field_name"] == "name" and record["text"] == "The Hall\n"
    pointer = reader.pointer_for(record["evidence_id"])
    assert pointer is not None and "/field:" in pointer.locator
    assert reader.store.resolve(pointer, reader.source_view) == record["text"]
    assert any(
        span["kind"] == "template" and "Infobox instance" in span["text"]
        for span in record["context_spans"]
    )
    assert reader.store.get_capture(cap.digest) == original  # No normalizer/archive mutation.


def test_registry_identity_uses_observed_display_alias_present_in_original_prose(tmp_path):
    reader, cap, doc = _reader(tmp_path, ["The Hall"])
    unit = reader.read(doc)["units"][0]
    eid = unit["evidence_id"]
    proposal = RegistryProposal(
        document_id=doc,
        kind="instance",
        identity_evidence_ids=[eid],
        type_evidence_ids=[eid],
        local_relation="The Hall stands in The Grove.",
        local_relation_evidence_ids=[eid],
        instance_type="dungeon",
        metadata_fields=[{"field": "instance_type", "evidence_ids": [eid]}],
    )
    result = EntityRegistry().admit(
        RegistrationBatch(subject_page_id="zone-grove", proposals=[proposal]),
        library=reader,
        offered_evidence_ids={eid},
        offered_documents={doc},
        catalog_targets={},
    )
    assert result["provisional_targets"][0]["name"] == "The Hall"
    assert result["provisional_targets"][0]["wiki_url"] == cap.identity.canonical_url
    assert not result["prose_fallbacks"]


@pytest.mark.parametrize(
    "names",
    [
        [],
        [""],
        ["The Hall", "The Tower"],
        ["{{PAGENAME}}"],
        ["[[The Hall]]"],
        ["<i>The Hall</i>"],
        ["''The Hall''"],
        ["The&nbsp;Hall"],
        ["The Hall\nThe Tower"],
        ["The Hall", "{{PAGENAME}}"],
    ],
)
def test_absent_conflicting_or_markup_name_retains_title_without_suffix_guess(tmp_path, names):
    reader, cap, doc = _reader(tmp_path, names)
    assert (
        reader.documents[doc]["name"]
        == reader.metadata("instance-hall")["name"]
        == cap.identity.canonical_title
    )
    assert reader.documents[doc]["name_origin"] == "captured_identity"
    target = reader.registry_targets("instance-hall")["instance-hall"]
    assert target["metadata_evidence_ids"] == target["evidence_ids"]


def test_equal_literal_name_does_not_change_existing_header_or_proof_behavior(tmp_path):
    reader, cap, doc = _reader(tmp_path, ["The Hall"], title="The Hall")
    assert reader.documents[doc]["name"] == cap.identity.canonical_title
    assert reader.documents[doc]["name_origin"] == "captured_identity"
    assert reader._display_name_fields == {}
    target = reader.registry_targets("instance-hall")["instance-hall"]
    assert target["metadata_evidence_ids"] == target["evidence_ids"]
