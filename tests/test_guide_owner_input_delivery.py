"""A newly read planner source can reach writing without widening authority."""

from dataclasses import replace

import pytest
from test_guide_entries import basis_for, entries_for
from test_guide_quest_offers import retained_session

from pipeline.research.captures import SourceIdentity
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_owner_inputs import _verified_owner_inputs, handoff_sources
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.projection import PageMetadata


@pytest.mark.parametrize("change", [None, "retained_meaning", "not_delivered"])
def test_current_reader_after_real_source_append_can_export_actual_new_original(tmp_path, change):
    calls = []
    session, _, _, _ = retained_session(tmp_path, calls)
    try:
        original_reader = session.library
        basis = basis_for(original_reader, PageMetadata("zone-growth", "zone", "Observed Area",
            "https://warcraft.wiki.gg/wiki/Observed_Area"))
        entries = entries_for(basis)
        records = packet_original_records(basis.source_packet)
        old_id = next(iter(records))
        cap = _verified_owner_inputs(basis=basis, entries=entries, library=original_reader,
            records=records, by_owner={"basis": set(records), "entries": set(records)})

        text = "A newly read original explains the connection between the two local events."
        capture = normalize_wikitext(text, identity=SourceIdentity(wiki_id="warcraft-en", page_id=88,
            revision_id=99, canonical_title="Fresh Connection",
            canonical_url="https://warcraft.wiki.gg/wiki/Fresh_Connection"),
            raw_object_hash=session.store.put_raw(text.encode()))
        session.store.put_capture(capture)
        view = session.view.model_copy(update={"capture_digests": (*session.view.capture_digests, capture.digest)})
        session.store.put_view(view)
        session._extend(view)
        assert session.library is not original_reader
        assert cap.library is original_reader
        document = next(key for key, header in session.library.documents.items() if header["name"] == "Fresh Connection")
        new = packet_original_records(session.library.read(document, max_chars=6000))
        assert new and not set(new) & cap.authorized_original_ids
        required = {old_id, *new}

        if change == "retained_meaning":
            session.library._records[old_id]["text"] += " Altered retained meaning."
            with pytest.raises(ValueError, match="differs from its source reader"):
                handoff_sources(cap, new, required, max_chars=40000, library=session.library)
        elif change == "not_delivered":
            # The new current reader contains the record, but a cached read alone
            # cannot stand in for the planner's authenticated literal delivery.
            with pytest.raises(ValueError, match="lacks qualified original authority"):
                handoff_sources(cap, {}, required, max_chars=40000, library=session.library)
        else:
            packet = handoff_sources(cap, new, required, max_chars=40000, library=session.library)
            assert required <= packet_original_records(packet).keys()
            assert packet["owner_input_handoff"]["current_role_required_ids"] == sorted(new)
            assert not set(new) & cap.authorized_original_ids
            cap.validate()
        assert calls == []
    finally:
        session.close()


@pytest.mark.parametrize("component", ["producer_binding", "artifact_roots"])
def test_handoff_seal_binds_producer_namespace_and_root_assignments(tmp_path, component):
    session, _, _, _ = retained_session(tmp_path, [])
    try:
        basis = basis_for(session.library, PageMetadata("zone-growth", "zone", "Observed Area",
            "https://warcraft.wiki.gg/wiki/Observed_Area"))
        entries = entries_for(basis)
        records = packet_original_records(basis.source_packet)
        producer = GuideArtifactBinding(root_id="real-source", path="editorial/producer.json",
            raw_sha256="a" * 64, canonical_payload_sha256=None)
        cap = _verified_owner_inputs(basis=basis, entries=entries, library=session.library,
            records=records, by_owner={"basis": set(records)}, producer_bindings=[producer],
            artifact_roots={"real-source": tmp_path / "real-source"})
        if component == "producer_binding":
            cap = replace(cap, producer_bindings=(producer.model_copy(update={"root_id": "substituted-source"}),))
        else:
            cap = replace(cap, artifact_roots={"real-source": tmp_path / "substituted-root"})
        with pytest.raises(ValueError, match="changed after qualification"):
            cap.validate()
    finally:
        session.close()
