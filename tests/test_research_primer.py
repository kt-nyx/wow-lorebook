"""Fit the first original-source window without changing limits or evidence."""

import json
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace

import httpx
import pytest
from research_fakes import ScriptedCodex
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_authoring import CombinedProvider
from test_research_inputs import _capture

from pipeline.ai.codex_research_client import CodexInputCounter
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.common.io import read_json
from pipeline.common.page_catalog import PageCatalog
from pipeline.research import prompts
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.models import PageBriefPayload, schema_for_model
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes
from pipeline.research.stage import (
    ResearchConfiguration,
    _fit_initial_primer,
    _offered,
    _records,
    _Run,
    _source_result,
    run_research_preview,
)
from pipeline.research.tools import SourceSession
from pipeline.research.wire import expand_source_records


def _source(tmp_path, *, dense=True):
    directory = tmp_path / "source"
    store = CaptureStore(directory / "objects")
    text = "The Grove is a green woodland. Keepers tend ancient trees. Their school stands within the Grove.\n\n"
    if dense:
        text += (
            "{| class=wikitable\n! Name !! Account\n"
            + "".join(
                f"|-\n| Grove cell {i} || An original table entry number {i} describing the Grove.\n"
                for i in range(200)
            )
            + "|}\n"
        )
    zone = _capture(store, 1, "The Grove", text)
    school = _capture(
        store,
        2,
        "The School",
        "{{Infobox instance\n|type=Dungeon\n}}\nThe School is a dungeon in the Grove. Scholars remain confined within its old walls.",
    )
    view = SourceView(capture_digests=(zone.digest, school.digest))
    bindings = {
        zone.digest: CaptureBinding(
            project_page_id="zone-grove", entity_type="zone", source_role="primary"
        ),
        school.digest: CaptureBinding(
            project_page_id="instance-school",
            entity_type="instance",
            source_role="primary",
            parent_zone_id="zone-grove",
        ),
    }
    source = SourceSession(directory, base_view=view, bindings=bindings, live=True)
    doc = next(
        doc for doc, header in source.library.documents.items() if header["page_id"] == "zone-grove"
    )
    source.execute(
        "search_sources",
        {"query": "Grove", "limit": 1},
        operation_id="prior-search",
        role="zone-grove-research",
        documents=set(),
        references=set(),
    )
    envelope = {
        "schema_version": "capture_research_input.v1",
        "store_path": "objects",
        "source_view_ref": view.digest,
        "bindings": {key: value.model_dump(mode="json") for key, value in bindings.items()},
        "requested_pages": [
            {
                "entity_id": "zone-grove",
                "entity_type": "zone",
                "primary_capture_digest": zone.digest,
            },
            {
                "entity_id": "instance-school",
                "entity_type": "instance",
                "parent_zone_id": "zone-grove",
                "primary_capture_digest": school.digest,
            },
        ],
    }
    (directory / "capture-input.json").write_bytes(canonical_bytes(envelope))
    return source, doc


def _run(tmp_path, source, *, counter=None, config=None):
    client = SimpleNamespace(
        model="gpt-6.2-sol",
        reasoning_effort="medium",
        service_tier="codex_subscription",
        max_output_tokens=10000,
        max_input_tokens=48000,
        input_counter=counter or CodexInputCounter(CodexTokenEstimate("gpt-6.2-sol")),
    )
    return _Run(
        tmp_path / "preview",
        client,
        None,
        "primer",
        config or ResearchConfiguration(),
        source.library,
        PageCatalog((), ()),
        {"artifacts": {}},
        None,
        source,
    )


def _base(run):
    targets = {
        key: {**value, **value.get("metadata", {})}
        for key, value in run.library.registry_targets("zone-grove").items()
    }
    ids = {eid for target in targets.values() for eid in target["metadata_evidence_ids"]}
    return {
        "subject": asdict(PageMetadata(**run.library.metadata("zone-grove"))),
        "registry_targets": targets,
        "registry_evidence": _records(run.library, ids),
    }


def _request(run, packet):
    terminal = {
        "type": "function",
        "name": "submit_notes",
        "strict": True,
        "description": "Submit the complete validated semantic artifact and end this phase.",
        "parameters": schema_for_model(PageBriefPayload),
    }
    return run.request_body(
        prompts.RESEARCH,
        [
            {
                "role": "user",
                "content": canonical_bytes(
                    {**packet, "source_discovery_leads": run.sources.discovery_leads()}
                ).decode(),
            }
        ],
        [*run.sources.tool_schemas(allow_registry=True), terminal],
    )


def test_dense_primer_fits_complete_native_request_and_preserves_exact_context_and_unread(tmp_path):
    source, doc = _source(tmp_path)
    run = _run(tmp_path, source)
    base = _base(run)
    before = deepcopy(source.library._records)
    scratch = CaptureLibrary(source.store, source.view, bindings=source.bindings)
    full = _source_result(scratch.orientation("zone-grove", max_chars=12000))
    assert (
        run.client.input_counter(_request(run, {**base, "orientation": full}))
        > run.client.max_input_tokens
    )
    packet = _fit_initial_primer(run, "zone-grove", base)
    receipt = read_json(run.directory / "editorial/zone-grove/initial-primer-sizing.json")
    assert receipt["status"] == "fitted" and receipt["chosen_orientation_chars"] < 12000
    assert all(
        right["orientation_chars"] == max(1, left["orientation_chars"] // 2)
        for left, right in zip(receipt["attempts"], receipt["attempts"][1:])
    )
    assert (
        receipt["attempts"][-1]["estimated_input_tokens"]
        == run.client.input_counter(_request(run, packet))
        < run.config.research_input_target
    )
    exact = _source_result(
        scratch.orientation("zone-grove", max_chars=receipt["chosen_orientation_chars"])
    )
    assert packet["orientation"] == exact
    assert (
        packet["registry_evidence"] == base["registry_evidence"]
        and packet["registry_targets"] == base["registry_targets"]
    )
    assert packet["orientation"]["unread"][0]["next_start"] == receipt["chosen_orientation_chars"]
    offered = _offered(packet)[0]
    assert source.library._records.keys() == before.keys() | offered
    rejected = [
        row
        for row in expand_source_records(full["units"])
        if row["evidence_id"] not in source.library._records
    ]
    assert rejected
    row = rejected[-1]
    result = source.execute(
        "read_source",
        {
            "document_id": doc,
            "selection": row["block_id"],
            "start": row["start"],
            "max_chars": len(row["text"]),
        },
        operation_id="read-after-sizing",
        role="zone-grove-research",
        documents={doc},
        references=set(),
    )
    assert result["units"][0]["evidence_id"] == row["evidence_id"]
    journal = read_json(source.directory / "results/read-after-sizing.json")
    assert (
        row["evidence_id"] in journal["issued_records"]
    )  # Not suppressed by a rejected sizing probe.


def test_rejected_probes_restore_overwritten_preexisting_records(tmp_path, monkeypatch):
    source, _ = _source(tmp_path)
    run = _run(tmp_path, source)
    base = _base(run)
    original = {"evidence_id": "old", "text": "An existing other-role record."}
    source.library._records["old"] = original
    real = source.library.orientation

    def orientation(page_id, max_chars):
        if max_chars == 12000:
            source.library._records["old"] = {"text": "Overwritten by rejected trial"}
        return real(page_id, max_chars=max_chars)

    monkeypatch.setattr(source.library, "orientation", orientation)
    _fit_initial_primer(run, "zone-grove", base)
    assert source.library._records["old"] is original


def test_mandatory_input_overflow_stops_before_source_trial_and_any_model(tmp_path, monkeypatch):
    source, _ = _source(tmp_path)
    run = _run(tmp_path, source, counter=lambda body: 48001)
    base = _base(run)
    before = deepcopy(source.library._records)
    monkeypatch.setattr(
        source.library,
        "orientation",
        lambda *a, **k: pytest.fail("Mandatory overflow must not probe"),
    )
    with pytest.raises(ResearchRuntimeError, match="mandatory first research input"):
        _fit_initial_primer(run, "zone-grove", base)
    receipt = read_json(run.directory / "editorial/zone-grove/initial-primer-sizing.json")
    assert receipt["status"] == "blocked" and receipt["attempts"] == []
    assert source.library._records == before


def test_minimum_window_failure_and_reader_exception_leave_no_trial_records(tmp_path, monkeypatch):
    source, _ = _source(tmp_path)

    def counter(body):
        return 40000 if "orientation" in json.loads(body["input"][-1]["content"]) else 1000

    run = _run(tmp_path, source, counter=counter, config=ResearchConfiguration(orientation_chars=4))
    base = _base(run)
    before = deepcopy(source.library._records)
    with pytest.raises(ResearchRuntimeError, match="minimum first research primer"):
        _fit_initial_primer(run, "zone-grove", base)
    assert source.library._records == before

    def broken(*a, **k):
        source.library._records["unshown"] = {"text": "Never delivered"}
        raise ValueError("reader failure")

    monkeypatch.setattr(source.library, "orientation", broken)
    with pytest.raises(ValueError, match="reader failure"):
        _fit_initial_primer(run, "zone-grove", base)
    assert source.library._records == before


def test_normal_initial_packet_is_byte_identical_and_sizing_is_deterministic(tmp_path):
    source, _ = _source(tmp_path, dense=False)
    run = _run(tmp_path, source)
    base = _base(run)
    expected = {
        **base,
        "orientation": _source_result(source.library.orientation("zone-grove", max_chars=12000)),
    }
    packet = _fit_initial_primer(run, "zone-grove", base)
    before = (run.directory / "editorial/zone-grove/initial-primer-sizing.json").read_bytes()
    assert canonical_bytes(packet) == canonical_bytes(expected)
    assert _fit_initial_primer(run, "zone-grove", base) == packet
    assert (
        run.directory / "editorial/zone-grove/initial-primer-sizing.json"
    ).read_bytes() == before


def test_fitted_combined_pair_completes_and_resumes_without_new_model_or_journal_work(tmp_path):
    source, _ = _source(tmp_path)
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "primer")
    class ReadingProvider(CombinedProvider):
        def _response(self, terminal, args):
            if terminal == "read_source":
                args = {**args, "max_chars": 128}
            response = super()._response(terminal, args)
            payload = response.json()
            # This fixture's generic Responses-only opaque reasoning is not a
            # native bridge item; retain its actual function calls/results.
            payload["output"] = [item for item in payload["output"] if item["type"] != "reasoning"]
            return httpx.Response(200, json=payload)

    provider = ReadingProvider()
    provider.read_tool = True
    client = ScriptedCodex(ledger, provider)
    client.input_counter = CodexInputCounter(CodexTokenEstimate(client.model))
    output = tmp_path / "combined"
    report = run_research_preview(
        source.directory, output, client=client, ledger=ledger, run_id="primer",
        config=ResearchConfiguration(publication_format="legacy-v1")
    )
    assert report["complete"], report
    sizing = read_json(output / "editorial/zone-grove/initial-primer-sizing.json")
    assert sizing["chosen_orientation_chars"] < 12000
    first = next(body for body in provider.requests if body["tools"][-1]["name"] == "submit_notes")
    assert client.input_counter(first) == sizing["attempts"][-1]["estimated_input_tokens"]
    assert any(tool["name"] == "search_sources" for tool in first["tools"])
    source_receipts = [read_json(path) for path in (output / "sources/results").glob("*.json")]
    assert any(receipt["request"]["name"] == "read_source" and receipt["issued_records"] for receipt in source_receipts)
    before = ledger.summary()
    calls = len(provider.requests)
    artifacts = {
        path.relative_to(output): path.read_bytes() for path in output.rglob("*") if path.is_file()
    }
    repeated = run_research_preview(
        source.directory, output, client=client, ledger=ledger, run_id="primer", resume=True,
        config=ResearchConfiguration(publication_format="legacy-v1")
    )
    assert repeated["complete"] and len(provider.requests) == calls and ledger.summary() == before
    assert {
        path.relative_to(output): path.read_bytes() for path in output.rglob("*") if path.is_file()
    } == artifacts
