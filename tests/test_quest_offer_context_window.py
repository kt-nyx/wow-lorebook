"""Provider originals retain the same bounded reading path as Wiki captures."""

from types import SimpleNamespace

import pytest

from pipeline.research.context_window import ReadWindow, original_result_present
from pipeline.research.stage import _offered, _smaller_read


def tool(name):
    return {"type": "function", "name": name, "parameters": {}}


def offer_result():
    return {
        "status": "partial",
        "document": {"document_id": "doc-provider"},
        "units": [{"evidence_id": "ev-provider", "document_id": "doc-provider",
                   "text": "Original provider description."}],
        "binding": {"status": "unresolved", "evidence_ids": ["ev-provider"]},
    }


def test_offer_original_can_be_read_near_soft_target_without_approving_binding():
    sources = [tool("wiki_search"), tool("read_source"), tool("inspect_quest_offer_variant")]
    window, available = ReadWindow().tools(sources, tool("submit"), above_soft=True, turns_remaining=3)
    assert "inspect_quest_offer_variant" in {value["name"] for value in available}
    assert "wiki_search" not in {value["name"] for value in available}
    result = offer_result()
    assert original_result_present(result)
    assert result["binding"]["status"] == "unresolved"
    assert _offered(result)[0] == {"ev-provider"}
    assert not _offered({**result, "units": []})[0]
    assert not original_result_present({**result, "units": []})
    window = window.observe("inspect_quest_offer_variant", {}, result, offered=True, oversized=False,
                            above_soft=True, turns_remaining=2)
    assert window.mode == "must_submit"


def test_oversized_offer_recovery_reads_its_admitted_provider_document_not_wiki_anchor():
    arguments = {"document_id": "doc-wiki-anchor"}
    restriction = _smaller_read("inspect_quest_offer_variant", arguments, offer_result(), SimpleNamespace(), 6000)
    assert restriction is not None
    assert (restriction.tool_name, restriction.target, restriction.start, restriction.max_chars,
            restriction.original_max_chars, restriction.selection) == (
                "read_source", "doc-provider", 0, 3000, 6000, None)
    window = ReadWindow("await_original").observe("inspect_quest_offer_variant", arguments,
        {"status": "invalid_request", "original_text_offered": False}, offered=False, oversized=True,
        above_soft=True, turns_remaining=2, smaller_retry=restriction)
    assert window.mode == "retry_smaller"
    retry = {"document_id": "doc-provider", "selection": None, "start": 0, "max_chars": 3000}
    window.validate_call("read_source", retry)
    with pytest.raises(ValueError, match="original coordinates"):
        window.validate_call("read_source", {**retry, "document_id": "doc-wiki-anchor"})
