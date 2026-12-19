"""Small integration boundaries between v2 structural reads and phase control."""

import pytest

from pipeline.research.stage import _smaller_read
from pipeline.research.wire import compact_source_records


@pytest.mark.parametrize("compact", [False, True])
def test_bulk_field_retry_uses_original_field_coordinates_not_field_cursor(compact: bool) -> None:
    row = {"document_id": "doc-quest", "evidence_id": "ev-start", "field_id": "field-7",
           "field_name": "start", "field_group": "Questbox", "kind": "field", "start": 0, "end": 24,
           "text": "A literal starting field", "url": "https://warcraft.wiki.gg/wiki/Start",
           "source_id": "source-quest", "revision_id": "mw:1"}
    units = compact_source_records([row]) if compact else [row]
    restriction = _smaller_read("inspect_quest_fields", {
        "document_id": "doc-quest", "start": 5, "limit": 20, "max_chars": 6000,
    }, {"units": units}, None, 6000)
    assert restriction is not None
    assert restriction.target == "doc-quest" and restriction.selection == "field:field-7"
    assert restriction.start == 0 and restriction.max_chars == 12 and restriction.original_max_chars == 24
    restriction.validate_call("read_source", {
        "document_id": "doc-quest", "selection": "field:field-7", "start": 0, "max_chars": 12,
    })
