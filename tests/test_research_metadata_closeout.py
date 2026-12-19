"""A closed reading window can finish a required field from offered proof."""

import json
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from test_research_stage import _brief, _client, _Provider, _sources

from pipeline.common.io import read_json
from pipeline.research import prompts
from pipeline.research.context_window import ReadWindow
from pipeline.research.models import PageBriefPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import (
    ResearchConfiguration,
    _Phase,
    _prepare,
    _records,
    _required_metadata_gaps,
    _Run,
    _source_result,
)
from pipeline.research.wire import expand_source_records


class ClosingProvider(_Provider):
    def __init__(self, directory: Path, *, unoffered: bool = False) -> None:
        super().__init__()
        self.directory, self.unoffered = directory, unoffered
        self.steps = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        self.steps += 1
        packet = json.loads(body["input"][0]["content"])
        target = packet["registry_targets"]["instance-school"]
        initial = expand_source_records(packet["orientation"]["units"])[0]["evidence_id"]
        if self.steps == 1:
            record = next(
                row
                for row in expand_source_records(packet["registry_evidence"])
                if row["url"] == target["wiki_url"]
            )
            name, args = (
                "read_source",
                {
                    "document_id": record["document_id"],
                    "selection": None,
                    "start": 0,
                    "max_chars": 6000,
                },
            )
        elif self.steps == 2:
            error = json.loads(body["input"][-1]["output"])
            name, args = error["smaller_read"]["tool"], error["smaller_read"]["arguments"]
        elif self.steps == 3 and "register_targets" in {tool["name"] for tool in body["tools"]}:
            record = expand_source_records(json.loads(body["input"][-1]["output"])["units"])[0]
            identity = record["evidence_id"]
            proof = identity
            if self.unoffered:
                receipt = read_json(
                    self.directory / "sources/results/zone-grove-research-notes-1-source-1.json"
                )
                proof = receipt["result"]["units"][0]["evidence_id"]
                assert proof != identity
            name, args = (
                "register_targets",
                {
                    "subject_page_id": "zone-grove",
                    "proposals": [
                        {
                            "document_id": record["document_id"],
                            "kind": "instance",
                            "identity_evidence_ids": [identity],
                            "type_evidence_ids": [identity],
                            "local_relation": "The School is the requested dungeon within The Grove.",
                            "local_relation_evidence_ids": [identity],
                            "instance_type": "dungeon",
                            "metadata_fields": [
                                {"field": "instance_type", "evidence_ids": [proof]}
                            ],
                            "location_type": None,
                            "significance_tag": None,
                            "role": None,
                            "faction": None,
                            "start_anchor": None,
                            "chain_refs": [],
                        }
                    ],
                },
            )
        else:
            name, args = "submit_notes", _brief(initial, provisional=True)
            if self.unoffered or self.steps == 3:
                args["open_questions"] = [
                    {
                        "key": "missing-type",
                        "question": "The required dungeon type could not be registered.",
                        "affected_keys": ["instance-school"],
                        "material": True,
                        "next_discriminating_source_or_null": None,
                        "status": "budget_limited",
                        "evidence_ids": [initial],
                        "resolution_or_null": None,
                    }
                ]
        payload = super()._response(name, args).json()
        payload["output"] = [row for row in payload["output"] if row["type"] != "reasoning"]
        return httpx.Response(200, json=payload)


def _setup(
    tmp_path: Path, *, unoffered: bool = False, hard_closeout: bool = False, resume: bool = False
) -> tuple[_Run, ClosingProvider, dict[str, Any]]:
    source = tmp_path / "source"
    if not source.exists():
        _sources(source)
        snapshots = source / "source_snapshots.json"
        rows = read_json(snapshots)
        for row in rows:
            if row.get("entity_id") == "instance-school":
                row["infobox"] = {}
                row["section_blocks"][0]["text"] = (
                    "The School is a dungeon within The Grove. "
                    + "Scholars tend their institution. " * 350
                )
        snapshots.write_text(json.dumps(rows), encoding="utf-8")
    directory = tmp_path / "preview"
    provider = ClosingProvider(directory, unoffered=unoffered)
    client, ledger = _client(tmp_path, provider)

    def counter(body: dict[str, Any]) -> int:
        names = [tool["name"] for tool in body.get("tools", [])]
        if hard_closeout and names == ["register_targets", "submit_notes"]:
            return 48001
        if body["input"] and body["input"][-1].get("type") == "function_call_output":
            result = json.loads(body["input"][-1]["output"])
            if "units" in result:
                call = next(
                    item
                    for item in reversed(body["input"][:-1])
                    if item.get("type") == "function_call"
                )
                if json.loads(call["arguments"]).get("max_chars") == 6000:
                    return 50000
        return 34000

    cast(
        Any, client
    ).input_counter = counter  # Scripted host-shape counter, not the native bridge wrapper.
    run = _prepare(source, directory, client, ledger, "closeout", ResearchConfiguration(), resume)
    targets = {
        key: {**value, **value.get("metadata", {})}
        for key, value in run.library.registry_targets("zone-grove").items()
    }
    ids = {eid for target in targets.values() for eid in target["metadata_evidence_ids"]}
    packet = {
        "subject": asdict(PageMetadata(**run.library.metadata("zone-grove"))),
        "orientation": _source_result(run.library.orientation("zone-grove", max_chars=12000)),
        "registry_targets": targets,
        "registry_evidence": _records(run.library, ids),
        "required_internal_links": [{"zone_id": "zone-grove", "instance_id": "instance-school"}],
    }
    packet["required_metadata_gaps"] = _required_metadata_gaps(packet, targets)
    return run, provider, packet


def _phase(run: _Run, packet: dict[str, Any]) -> _Phase:
    return run.phase(
        "zone-grove",
        "research-notes",
        "zone-grove-research",
        PageBriefPayload,
        prompts.RESEARCH,
        packet,
        terminal="submit_notes",
        max_turns=8,
    )


def test_successful_smaller_read_keeps_only_required_registration_then_exact_zero_call_replay(
    tmp_path: Path,
) -> None:
    run, provider, packet = _setup(tmp_path)
    assert run.required_metadata_gaps(packet)
    _phase(run, packet)
    assert [tool["name"] for tool in provider.requests[2]["tools"]] == [
        "register_targets",
        "submit_notes",
    ]
    assert [tool["name"] for tool in provider.requests[3]["tools"]] == ["submit_notes"]
    assert not run.required_metadata_gaps(packet)
    saved = read_json(run.directory / "editorial/zone-grove/research-notes.json")
    assert [row["name"] for row in saved["source_reads"]] == [
        "read_source",
        "read_source",
        "register_targets",
    ]
    assert saved["source_reads"][-1]["metadata_closeout"] is True
    assert (
        saved["source_reads"][0]["offered"] is False and saved["source_reads"][1]["offered"] is True
    )
    state = run.sources.registry.export_state()
    before = run.ledger.summary()
    replay, fresh_provider, fresh_packet = _setup(tmp_path, resume=True)
    assert replay.required_metadata_gaps(fresh_packet)  # BASE has no overlay yet.
    _phase(replay, fresh_packet)
    assert fresh_provider.requests == [] and replay.ledger.summary() == before
    assert replay.sources.registry.export_state() == state and not replay.required_metadata_gaps(
        fresh_packet
    )


@pytest.mark.parametrize("unoffered,hard", [(True, False), (False, True)])
def test_unoffered_proof_or_over_ceiling_tool_cannot_resolve_gap_and_can_pause(
    tmp_path: Path, unoffered: bool, hard: bool
) -> None:
    run, provider, packet = _setup(tmp_path, unoffered=unoffered, hard_closeout=hard)
    phase = _phase(run, packet)
    assert run.required_metadata_gaps(packet)
    assert cast(PageBriefPayload, phase.payload).open_questions[0].status == "budget_limited"
    assert run.sources.registry.correction_entry_digests_for("zone-grove") == {}
    if hard:
        assert [tool["name"] for tool in provider.requests[2]["tools"]] == ["submit_notes"]
    else:
        result = read_json(
            run.directory / "sources/results/zone-grove-research-notes-3-source-1.json"
        )["result"]
        assert result["status"] == "invalid_request"


def test_closeout_is_fixed_field_only_and_does_not_mutate_general_tool(tmp_path: Path) -> None:
    run, _, packet = _setup(tmp_path)
    tools = run.sources.tool_schemas(allow_registry=True)
    original = deepcopy(tools)
    terminal = {"name": "submit_notes"}
    selected = run.research_closeout_tools(
        ReadWindow().force_submit(), [terminal], tools, packet, enabled=True, turns_remaining=2
    )
    assert [tool["name"] for tool in selected] == ["register_targets", "submit_notes"]
    assert "only outstanding required fixed-catalog" in selected[0]["description"]
    assert tools == original
    for window, enabled, remaining in [
        (ReadWindow(), True, 3),
        (ReadWindow().force_submit(), False, 3),
        (ReadWindow().force_submit(), True, 1),
    ]:
        assert run.research_closeout_tools(
            window, [terminal], tools, packet, enabled=enabled, turns_remaining=remaining
        ) == [terminal]


def test_terminal_requires_explicit_target_scoped_material_pause(tmp_path: Path) -> None:
    run, _, packet = _setup(tmp_path)
    value = _brief(expand_source_records(packet["orientation"]["units"])[0]["evidence_id"])
    with pytest.raises(ValueError, match="Required instance_type"):
        run.validate_metadata_pause(PageBriefPayload.model_validate(value), packet)
    value["open_questions"] = [
        {
            "key": "pause",
            "question": "The required type remains unregistered.",
            "affected_keys": ["instance-school"],
            "material": True,
            "status": "source_unavailable",
            "evidence_ids": [],
            "resolution_or_null": None,
            "next_discriminating_source_or_null": None,
        }
    ]
    run.validate_metadata_pause(PageBriefPayload.model_validate(value), packet)
    for field, replacement in [
        ("status", "open"),
        ("material", False),
        ("affected_keys", ["zone-grove"]),
    ]:
        altered = deepcopy(value)
        altered["open_questions"][0][field] = replacement
        with pytest.raises(ValueError, match="Required instance_type"):
            run.validate_metadata_pause(PageBriefPayload.model_validate(altered), packet)


def test_closed_registration_rejects_new_entities_other_fields_and_wrong_subject(
    tmp_path: Path,
) -> None:
    run, _, packet = _setup(tmp_path)
    _phase(run, packet)
    action = read_json(run.directory / "sources/results/zone-grove-research-notes-3-source-1.json")[
        "request"
    ]["arguments"]
    # Use a BASE registry so this required field is outstanding again.
    run.sources.registry.restore_state({"schema_version": "entity_registry.v1", "entries": []})
    run.validate_metadata_closeout(action, packet)
    for mutation in ["other_document", "other_field", "wrong_subject", "duplicate"]:
        altered = deepcopy(action)
        if mutation == "other_document":
            altered["proposals"][0]["document_id"] = packet["orientation"]["documents"][0][
                "document_id"
            ]
        elif mutation == "other_field":
            altered["proposals"][0]["faction"] = "alliance"
        elif mutation == "wrong_subject":
            altered["subject_page_id"] = "instance-school"
        else:
            altered["proposals"].append(deepcopy(altered["proposals"][0]))
        with pytest.raises(ValueError, match="closeout"):
            run.validate_metadata_closeout(altered, packet)


def test_gap_refresh_uses_registry_and_packet_without_reading_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _, packet = _setup(tmp_path)
    _phase(run, packet)
    before = deepcopy(run.library._records)
    monkeypatch.setattr(
        run.library, "read", lambda *a, **k: pytest.fail("Gap refresh must not read")
    )
    monkeypatch.setattr(
        run.library,
        "registry_targets",
        lambda *a, **k: pytest.fail("Gap refresh must not issue metadata"),
    )
    assert not run.required_metadata_gaps(packet)
    assert run.library._records == before
