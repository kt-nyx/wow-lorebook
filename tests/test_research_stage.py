"""Whole saved-source route with a scripted provider and real durable accounting."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from research_fakes import ScriptedCodex
from research_fakes import archived_legacy_research as archived_legacy_research

from pipeline.ai.turns import MODEL
from pipeline.common.io import read_json, write_json
from pipeline.contracts.models import InstancePage, ZonePage
from pipeline.research import stage
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import ResearchRuntimeError
from pipeline.research.stage import ResearchConfiguration, run_research_preview
from pipeline.research.wire import expand_source_records

_WIKI = "https://warcraft.wiki.gg/wiki/"


def _sources(path: Path) -> Path:
    path.mkdir()
    rows: list[dict[str, Any]] = [
        {
            "entity_id": "zone-grove",
            "entity_type": "zone",
            "name": "The Grove",
            "source_id": "grove",
            "url": _WIKI + "The_Grove",
            "revision_id": "mw:1",
            "infobox": {"Location": "The Continent"},
            "section_blocks": [
                {
                    "section_role": "lead",
                    "text": "The Grove is a green woodland. Keepers tend ancient trees. Their school stands within the Grove.",
                }
            ],
        },
        {
            "entity_id": "instance-school",
            "entity_type": "instance",
            "name": "The School",
            "source_id": "school",
            "url": _WIKI + "The_School",
            "revision_id": "mw:2",
            "parent_zone_id": "zone-grove",
            "infobox": {"Type": "Dungeon"},
            "section_blocks": [
                {
                    "section_role": "lead",
                    "text": "The School is a dungeon in the Grove. Scholars remain confined within its old walls.",
                }
            ],
        },
        {
            "entity_id": "zone-grove",
            "entity_type": "zone",
            "name": "The early tending",
            "source_id": "grove-setup",
            "url": _WIKI + "Grove_storyline",
            "revision_id": "mw:3",
            "auxiliary_role": "storyline",
            "section_blocks": [
                {
                    "section_role": "setup",
                    "text": "The keepers ask for aid tending their ancient trees.",
                }
            ],
        },
        {
            "entity_id": "zone-grove",
            "entity_type": "zone",
            "name": "The field account",
            "source_id": "grove-account",
            "url": _WIKI + "Grove_field_account",
            "revision_id": "mw:4",
            "auxiliary_role": "related_lore",
            "section_blocks": [
                {
                    "section_role": "observation",
                    "text": "Carried original source observation: the keepers' roots still grow.",
                }
            ],
        },
    ]
    manifest = [
        {key: row[key] for key in ("entity_id", "entity_type", "source_id", "url", "name")}
        | ({"parent_zone_id": row["parent_zone_id"]} if "parent_zone_id" in row else {})
        for row in rows
    ]
    write_json(path / "source_manifest.json", manifest)
    write_json(path / "source_snapshots.json", rows)
    return path


def _brief(evidence: str, *, provisional: bool = False) -> dict[str, Any]:
    return {
        "depiction": {
            "label": "The standing local situation",
            "representation": "The established persistent depiction",
            "local_situation": "AUTHOR_PROPOSED_OPENING"
            if provisional
            else "The local institutions endure.",
            "status": "supported",
            "evidence_ids": [evidence],
            "entry_basis": {
                "representation_evidence_ids": [evidence],
                "local_state_evidence_ids": [evidence],
                "reason": "The source establishes this place and its continuing institution.",
            },
            "alternative_or_null": None,
        },
        "accounts": [
            {
                "key": "institution",
                "purpose": "Explain the local institution",
                "premise": "The institution shapes the place.",
                "stakes": "Its work continues.",
                "scope": {"factions": [], "representation_refs": [], "qualification": None},
                "evidence_ids": [evidence],
                "constraint_keys": [],
                "preferred_slots": ["present"],
                "essential": True,
            }
        ],
        "constraints": [],
        "open_questions": [],
        "omissions": [],
    }


class _Provider:
    def __init__(
        self,
        *,
        repair: bool = False,
        bogus_pass: bool = False,
        unread_reference: bool = False,
        read_tool: bool = False,
        blocked_boundary: bool = False,
        revise_boundary: bool = False,
        research_finding: bool = False,
        unresolved_brief: bool = False,
        carry_source: bool = False,
        boundary_reads: bool = False,
        invalid_prose_target: bool = False,
        persistent_revise: bool = False,
        brief_question: bool = False,
        brief_repair_mode: str = "narrowed",
        repair_reads: bool = False,
        invalid_boundary: bool = False,
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self.repair, self.bogus_pass = repair, bogus_pass
        self.unread_reference, self.read_tool, self.blocked_boundary = (
            unread_reference,
            read_tool,
            blocked_boundary,
        )
        self.revise_boundary, self.research_finding = revise_boundary, research_finding
        self.unresolved_brief = unresolved_brief
        self.carry_source, self.boundary_reads, self.invalid_prose_target = (
            carry_source,
            boundary_reads,
            invalid_prose_target,
        )
        self.persistent_revise = persistent_revise
        self.brief_question, self.brief_repair_mode = brief_question, brief_repair_mode
        self.repair_reads, self.invalid_boundary = repair_reads, invalid_boundary
        self.drafts: dict[str, int] = {}
        self.boundaries: dict[str, int] = {}
        self.source_steps: dict[str, int] = {}
        self.boundary_steps: dict[str, int] = {}
        self.repair_steps: dict[str, int] = {}
        self.did_read: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(
            next(item["content"] for item in reversed(body["input"]) if item.get("role") == "user")
        )
        page_id = packet["subject"]["id"]
        evidence = expand_source_records(
            packet["orientation"].get("units") or packet["source_records"]
        )[0]["evidence_id"]
        terminal = body["tools"][-1]["name"]
        args: dict[str, Any]
        if terminal == "submit_notes":
            step = self.source_steps.get(page_id, 0)
            if self.carry_source and step < 2:
                self.source_steps[page_id] = step + 1
                if step == 0:
                    terminal, args = (
                        "search_sources",
                        {"query": "Carried original source observation", "limit": 1},
                    )
                else:
                    previous = next(
                        json.loads(item["output"])
                        for item in reversed(body["input"])
                        if item.get("type") == "function_call_output"
                    )
                    terminal, args = (
                        "read_source",
                        {
                            "document_id": previous["results"][0]["document_id"],
                            "selection": None,
                            "start": 0,
                            "max_chars": 6000,
                        },
                    )
            elif self.read_tool and page_id not in self.did_read:
                self.did_read.add(page_id)
                terminal = "read_source"
                args = {
                    "document_id": packet["orientation"]["documents"][0]["document_id"],
                    "selection": None,
                    "start": 0,
                    "max_chars": 6000,
                }
            else:
                args = _brief(
                    "ev-unread-fabrication" if self.unread_reference else evidence, provisional=True
                )
        elif terminal == "submit_boundary_check":
            step = self.boundary_steps.get(page_id, 0)
            if self.boundary_reads and step < 2:
                self.boundary_steps[page_id] = step + 1
                if step == 0:
                    terminal, args = "search_sources", {"query": "ancient", "limit": 1}
                else:
                    terminal, args = (
                        "read_source",
                        {
                            "document_id": packet["orientation"]["documents"][0]["document_id"],
                            "selection": None,
                            "start": 0,
                            "max_chars": 6000,
                        },
                    )
                return self._response(terminal, args)
            self.boundaries[page_id] = self.boundaries.get(page_id, 0) + 1
            args = {
                "entry_situation": "The institutions remain active.",
                "entry_basis_evidence_ids": [evidence],
                "constraints": [],
                "safe_material_to_retain": [
                    {
                        "key": "current-condition",
                        "statement": "The institution still shapes local life.",
                        "kind": "entry_condition",
                        "essential": True,
                        "evidence_ids": [evidence],
                        "reason": "It explains current pressure.",
                    }
                ],
                "open_questions": [],
                "findings": [],
                "disposition": "blocked" if self.blocked_boundary else "pass",
            }
            if self.revise_boundary and self.boundaries[page_id] == 1:
                args["disposition"] = "revise"
                args["open_questions"] = [
                    {
                        "key": "frame-question",
                        "question": "Does the institution still operate?",
                        "affected_keys": [page_id],
                        "material": True,
                        "next_discriminating_source_or_null": None,
                        "status": "open",
                        "evidence_ids": [evidence],
                        "resolution_or_null": None,
                    }
                ]
            if self.invalid_boundary and self.boundaries[page_id] == 1:
                args["findings"] = [
                    {
                        "key": "successful-frame-check",
                        "code": "successful_check",
                        "severity": "material",
                        "targets": [{"kind": "page", "key": page_id, "field_or_null": None}],
                        "evidence_ids": [evidence],
                        "explanation": "The frame check succeeded.",
                        "requested_action": "none",
                        "next_question_or_null": None,
                    }
                ]
        elif terminal == "submit_brief":
            args = _brief(evidence)
            if self.unresolved_brief:
                args["depiction"]["status"] = "unresolved"
            if self.brief_question:
                args["accounts"][0]["premise"] = "The institution holds every northern orchard."
                args["open_questions"] = [
                    {
                        "key": "territorial-detail",
                        "question": "Who holds each northern orchard?",
                        "affected_keys": ["institution"],
                        "material": True,
                        "next_discriminating_source_or_null": None,
                        "status": "open",
                        "evidence_ids": [evidence],
                        "resolution_or_null": None,
                    }
                ]
        elif terminal == "submit_brief_repair":
            step = self.repair_steps.get(page_id, 0)
            if self.repair_reads and step < 2:
                self.repair_steps[page_id] = step + 1
                if step == 0:
                    terminal, args = (
                        "search_sources",
                        {"query": "Carried original source observation", "limit": 1},
                    )
                else:
                    previous = next(
                        json.loads(item["output"])
                        for item in reversed(body["input"])
                        if item.get("type") == "function_call_output"
                    )
                    terminal, args = (
                        "read_source",
                        {
                            "document_id": previous["results"][0]["document_id"],
                            "selection": None,
                            "start": 0,
                            "max_chars": 6000,
                        },
                    )
                return self._response(terminal, args)
            prior = json.loads(json.dumps(packet["prior_brief"]))
            if self.repair_reads:
                previous = next(
                    json.loads(item["output"])
                    for item in reversed(body["input"])
                    if item.get("type") == "function_call_output"
                )
                evidence = expand_source_records(previous["units"])[0]["evidence_id"]
            dispositions = []
            if self.brief_question:
                mode = self.brief_repair_mode
                prior["accounts"][0]["premise"] = "The institution shapes local life."
                prior["accounts"][0]["evidence_ids"] = [evidence]
                question = prior["open_questions"][0]
                if mode == "supported":
                    question.update(
                        status="resolved",
                        evidence_ids=[evidence],
                        resolution_or_null="The cited source resolves the local relation.",
                    )
                elif mode != "unresolved":
                    question.update(material=False)
                if mode == "stamp_only":
                    question.update(status="resolved", resolution_or_null="Assumed resolved.")
                dispositions = [
                    {
                        "question_key": "territorial-detail",
                        "action": "supported"
                        if mode == "supported"
                        else ("unresolved" if mode == "unresolved" else "narrowed"),
                        "evidence_ids": [evidence],
                        "reason": "The supported main relation is retained; exact ownership is still unknown and is not asserted.",
                    }
                ]
            args = {
                "brief": prior,
                "frame_relation": "conflicting"
                if self.brief_repair_mode == "conflicting"
                else "compatible",
                "reason": "The correction uses the checked local frame and cited source basis.",
                "question_dispositions": dispositions,
            }
        elif terminal == "submit_research_correction":
            prior = json.loads(json.dumps(packet["prior_brief"]))
            dispositions = []
            for finding in packet["source_review"]["findings"]:
                key = f"unanswered-{finding['key']}"
                prior["open_questions"].append(
                    {
                        "key": key,
                        "question": finding["explanation"],
                        "affected_keys": [page_id],
                        "material": True,
                        "next_discriminating_source_or_null": finding["next_question_or_null"],
                        "status": "open",
                        "evidence_ids": finding["evidence_ids"],
                        "resolution_or_null": None,
                    }
                )
                dispositions.append(
                    {
                        "finding_key": finding["key"],
                        "action": "unresolved",
                        "evidence_ids": finding["evidence_ids"],
                        "reason": "The required source remains unavailable.",
                        "residual_question_key_or_null": key,
                    }
                )
            args = {
                "brief": prior,
                "frame_relation": "compatible",
                "reason": "The known frame is unchanged.",
                "question_dispositions": [],
                "finding_dispositions": dispositions,
            }
        elif terminal == "submit_draft":
            self.drafts[page_id] = self.drafts.get(page_id, 0) + 1
            unsafe = self.persistent_revise or (
                self.repair and self.drafts[page_id] <= (2 if self.invalid_prose_target else 1)
            )
            zone = packet["subject"]["kind"] == "zone"
            identity = (
                "The Grove is a green woodland."
                if zone
                else "The School is a dungeon in the Grove."
            )
            present = (
                "Keepers tend ancient trees."
                if zone
                else "Scholars remain confined within its old walls."
            )
            if unsafe:
                present += " A hidden betrayer will destroy the institution."
            args = {
                "units": [
                    {
                        "key": key,
                        "slot": key,
                        "title_or_null": None,
                        "text": text,
                        "target_ref_or_null": None,
                        "account_keys": [packet["brief"]["accounts"][0]["key"]]
                        if "brief" in packet
                        else [],
                        "evidence_ids": [evidence],
                    }
                    for key, text in (("identity", identity), ("present", present))
                ],
                "writer_gaps": [],
            }
            if self.invalid_prose_target and self.drafts[page_id] == 1:
                for unit in args["units"]:
                    unit["target_ref_or_null"] = page_id
        elif terminal == "submit_review":
            texts = packet["projected_text_units"]
            evidence_ids = [
                row["evidence_id"]
                for row in expand_source_records(packet["source_records"])
                if row["pointer_status"] == "resolved"
            ]
            assertions = [
                {
                    "key": f"fact-{index}",
                    "text_unit_id": text["id"],
                    "quote": text["text"],
                    "assertion": text["text"],
                    "evidence_ids": evidence_ids,
                    "occurrence": "during",
                    "timing_immaterial": False,
                    "support": "supported",
                    "applicability": "applicable",
                    "disclosure": "safe",
                    "reason": "The original passage establishes the local relationship.",
                }
                for index, text in enumerate(texts)
            ]
            unsafe = any("hidden betrayer" in text["text"] for text in texts)
            if unsafe:
                for item in assertions:
                    if "hidden betrayer" in item["quote"]:
                        item["disclosure"] = "protected"
            visible = next(text for text in texts if text["draft_unit_key_or_null"] == "present")
            assertion_key = next(
                item["key"] for item in assertions if item["text_unit_id"] == visible["id"]
            )
            coverage = [
                {
                    "obligation_kind": kind,
                    "obligation_key": key,
                    "status": "missing" if unsafe else "adequate",
                    "projected_text_unit_ids": [visible["id"]],
                    "assertion_keys": [assertion_key],
                    "reason": "Its continuing condition is explained in visible prose.",
                }
                for kind, key in (
                    ("account", packet["brief"]["accounts"][0]["key"]),
                    ("safe_material", "current-condition"),
                )
            ]
            if self.bogus_pass:
                assertions = assertions[1:]  # A factual host label was never audited.
            args = {
                "assertions": assertions,
                "findings": [],
                "coverage": coverage,
                "coherence": "coherent",
                "voice": "in_world",
                "disposition": "revise" if unsafe else "pass",
            }
            if self.research_finding:
                args["disposition"] = "revise"
                args["findings"] = [
                    {
                        "key": "missing-cause",
                        "code": "missing_account",
                        "severity": "material",
                        "targets": [{"kind": "page", "key": page_id, "field_or_null": None}],
                        "evidence_ids": [evidence],
                        "explanation": "The defining institutional cause needs additional source research.",
                        "requested_action": "retrieve",
                        "next_question_or_null": "Who founded the institution?",
                    }
                ]
        else:
            raise AssertionError(terminal)
        return self._response(terminal, args)

    def _response(self, terminal: str, args: dict[str, Any]) -> httpx.Response:
        call_id = f"call-{len(self.requests)}"
        return httpx.Response(
            200,
            json={
                "id": f"response-{len(self.requests)}",
                "model": MODEL,
                "service_tier": "default",
                "status": "completed",
                "error": None,
                "output": [
                    {
                        "type": "reasoning",
                        "id": f"reason-{len(self.requests)}",
                        "summary": [],
                        "encrypted_content": "opaque-do-not-drop",
                    },
                    {
                        "type": "function_call",
                        "name": terminal,
                        "arguments": json.dumps(args),
                        "call_id": call_id,
                    },
                ],
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 100,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 10},
                },
            },
        )


def _client(tmp_path: Path, provider: _Provider) -> tuple[ScriptedCodex, CodexCampaignLedger]:
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "campaign")
    return ScriptedCodex(ledger, provider), ledger


def _run(
    tmp_path: Path, provider: _Provider, **options: Any
) -> tuple[dict[str, Any], Path, ScriptedCodex, CodexCampaignLedger]:
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"
    options.setdefault("config", ResearchConfiguration(author_variant="separate"))
    result = run_research_preview(
        source, directory, client=client, ledger=ledger, run_id="pair", **options
    )
    return result, directory, client, ledger


def test_v2_terminal_can_finalize_city_after_final_original_read(tmp_path: Path) -> None:
    """Closing acquisition must not strand a supported entry already delivered."""
    from pipeline.research.guide_inventory import finalize_inventory
    from pipeline.research.guide_models import GuideCandidate, GuideResearchPayload

    source = _sources(tmp_path / "source")
    snapshots = read_json(source / "source_snapshots.json")
    snapshots[0]["section_blocks"][0]["text"] += " Bridgewatch is a city in the Grove; its wardens guard the road."
    write_json(source / "source_snapshots.json", snapshots)

    class Provider:
        calls = 0

        def __call__(self, request):
            body = json.loads(request.content)
            self.calls += 1
            if self.calls == 1:
                assert "register_targets" not in {tool["name"] for tool in body["tools"]}
                assert "inspect_roster" in {tool["name"] for tool in body["tools"]}
                assert "400-800" not in body["instructions"]
                packet = json.loads(body["input"][-1]["content"])
                name = "read_source"
                arguments = {"document_id": packet["document"]["document_id"], "selection": None,
                             "start": 0, "max_chars": 6000}
            else:
                assert self.calls == 2
                assert [tool["name"] for tool in body["tools"]] == ["submit_inventory"]
                output = json.loads(body["input"][-1]["output"])
                units = expand_source_records(output["units"])
                evidence = next(unit["evidence_id"] for unit in units if "Bridgewatch" in unit["text"])
                candidate = GuideCandidate.model_validate({
                    "key": "bridgewatch", "kind": "landmark", "observed_name": "Bridgewatch",
                    "identity_evidence_ids": [evidence], "type_description": "city",
                    "type_evidence_ids": [evidence], "local_relation": "Its wardens guard the road in the Grove.",
                    "local_relation_evidence_ids": [evidence], "scope": {
                        "depiction_key": "standing", "representation_refs": ["requested-zone-grove"],
                        "applicability": "current", "evidence_ids": [evidence], "qualification": None,
                    },
                })
                name = "submit_inventory"
                arguments = GuideResearchPayload(brief=_brief(evidence), candidates=[candidate], coverage=[]).model_dump(mode="json")
            return httpx.Response(200, json={"id": f"turn-{self.calls}", "status": "completed", "output": [{
                "type": "function_call", "name": name, "arguments": json.dumps(arguments),
                "call_id": f"call-{self.calls}",
            }], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    provider = Provider()
    client, ledger = _client(tmp_path, provider)
    client.input_counter = lambda body: 2000 if provider.calls else 1000
    config = ResearchConfiguration(publication_format="guide-v2", research_input_target=1500)
    run = stage._prepare(source, tmp_path / "preview", client, ledger, "inventory-fixture", config, False)
    document = next(header for header in run.library.documents.values() if header.get("page_id") == "zone-grove"
                    and header.get("source_role") == "primary")
    try:
        phase = run.phase("zone-grove", "inventory", "zone-grove-research", GuideResearchPayload,
                          "Read the original city description, then submit its supported candidate.",
                          {"subject": {"id": "zone-grove"}, "document": document,
                           "representation_candidates": [{"representation_ref": "requested-zone-grove"}]},
                          terminal="submit_inventory", max_turns=3)
        payload = GuideResearchPayload.model_validate(phase.payload.model_dump(mode="json"))
        inventory = finalize_inventory(payload, library=run.library, subject_page_id="zone-grove",
                                       depiction_key="standing", offered_evidence_ids=phase.offered,
                                       offered_documents={document["document_id"]},
                                       applicable_representation_refs={"requested-zone-grove"})
        assert provider.calls == 2 and len(inventory.candidates) == 1
        assert inventory.candidates[0].proposal.observed_name == "Bridgewatch"
        assert inventory.candidates[0].observed_wiki_url is None
    finally:
        run.sources.close()


def test_linked_pair_reaches_actual_public_schemas_with_isolated_boundary_and_exact_inputs(
    tmp_path: Path,
) -> None:
    provider = _Provider()
    report, directory, _, ledger = _run(tmp_path, provider)
    assert report["complete"], report
    ZonePage.model_validate(read_json(directory / "bundle/zones/zone-grove.json"))
    InstancePage.model_validate(read_json(directory / "bundle/instances/instance-school.json"))
    assert read_json(directory / "bundle/nav/index.json") == [
        {"zone_id": "zone-grove", "instance_id": "instance-school"}
    ]
    for source_name in ("source_manifest.json", "source_snapshots.json"):
        copied = (
            directory / source_name
            if source_name == "source_manifest.json"
            else directory / "inputs" / source_name
        )
        assert copied.read_bytes() == (tmp_path / "source" / source_name).read_bytes()
    boundary_requests = [
        body for body in provider.requests if body["tools"][-1]["name"] == "submit_boundary_check"
    ]
    assert len(boundary_requests) == 2
    assert all("AUTHOR_PROPOSED_OPENING" not in json.dumps(body) for body in boundary_requests)
    assert all(len(body["input"]) == 1 for body in boundary_requests)
    assert read_json(directory / "editorial/zone-grove/writer-packet.json")["packet_digest"]
    assert (directory / "formatted/zone-grove.md").read_text().startswith("# The Grove")
    assert "prior-investigation" not in json.dumps(report["pages"])
    roles = {op["role"] for op in ledger.summary()["operations"]}
    assert "zone-grove-boundary" in roles and "instance-school-review" in roles
    manifest = read_json(directory / "run-manifest.json")
    assert "pipeline/research/library.py" in manifest["frozen"]["code"]
    assert "sk-test-only" not in (directory / "run-manifest.json").read_text()


def test_resume_saved_phases_uses_no_new_calls_or_spending_and_rejects_changes(
    tmp_path: Path,
) -> None:
    provider = _Provider(read_tool=True)
    report, directory, client, ledger = _run(tmp_path, provider)
    assert report["complete"], report
    calls = len(provider.requests)
    charged = ledger.summary()["reported_or_reserved_tokens"]
    resumed = run_research_preview(
        tmp_path / "source",
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        resume=True,
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert resumed["complete"], resumed
    assert len(provider.requests) == calls
    assert ledger.summary()["reported_or_reserved_tokens"] == charged
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run_research_preview(
            tmp_path / "source",
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            resume=True,
            config=ResearchConfiguration(author_variant="separate", read_chars=5000),
        )
    source = tmp_path / "source/source_snapshots.json"
    source.write_text(source.read_text() + "\n", encoding="utf-8")
    with pytest.raises(ResearchRuntimeError, match="changed"):
        run_research_preview(
            tmp_path / "source",
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            resume=True,
            config=ResearchConfiguration(author_variant="separate"),
        )
    assert len(provider.requests) == calls


def test_reader_tool_continuation_retains_opaque_items_and_matching_call_outputs(
    tmp_path: Path,
) -> None:
    provider = _Provider(read_tool=True)
    report, _, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    continued = provider.requests[1]["input"]
    assert any(item.get("encrypted_content") == "opaque-do-not-drop" for item in continued)
    call = next(item for item in continued if item.get("type") == "function_call")
    output = next(item for item in continued if item.get("type") == "function_call_output")
    assert output["call_id"] == call["call_id"]
    assert expand_source_records(json.loads(output["output"])["units"])[0]["evidence_id"]


def test_targeted_repair_is_persisted_and_reaudits_changed_projection(tmp_path: Path) -> None:
    provider = _Provider(repair=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    assert all(page["revisits"] == 1 for page in report["pages"].values())
    first = read_json(directory / "editorial/zone-grove/projection-0.json")
    assert not first["complete"]
    assert "hidden betrayer" in first["display"]["currently"]
    final = read_json(directory / "bundle/zones/zone-grove.json")
    assert "hidden betrayer" not in final["currently"]
    assert (directory / "editorial/zone-grove/review-1.json").is_file()


@pytest.mark.parametrize(
    "options, expected",
    [
        ({"bogus_pass": True}, "Unaudited projected text"),
        ({"unread_reference": True}, "Unknown evidence IDs"),
        ({"blocked_boundary": True}, "Independent boundary: blocked"),
    ],
)
def test_bogus_pass_unread_reference_and_blocked_frame_remain_incomplete(
    tmp_path: Path, options: dict[str, Any], expected: str
) -> None:
    report, _, _, _ = _run(tmp_path, _Provider(**options))
    assert not report["complete"]
    assert set(report["pages"]) == {"zone-grove", "instance-school"}
    assert expected in json.dumps(report["pages"])
    assert report["human_approval"] is False


def test_saved_artifact_corruption_cannot_be_resumed(tmp_path: Path) -> None:
    provider = _Provider()
    _, directory, client, ledger = _run(tmp_path, provider)
    artifact = directory / "editorial/zone-grove/boundary.json"
    artifact.write_text(artifact.read_text() + " ", encoding="utf-8")
    calls = len(provider.requests)
    with pytest.raises(ResearchRuntimeError, match="Saved artifact changed"):
        run_research_preview(
            tmp_path / "source",
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            resume=True,
            config=ResearchConfiguration(author_variant="separate"),
        )
    assert len(provider.requests) == calls


def test_boundary_revise_researches_then_rechecks_without_author_answer_leak(
    tmp_path: Path,
) -> None:
    provider = _Provider(revise_boundary=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    assert all(page["revisits"] == 1 for page in report["pages"].values())
    assert provider.boundaries == {"zone-grove": 2, "instance-school": 2}
    boundary_requests = [
        body for body in provider.requests if body["tools"][-1]["name"] == "submit_boundary_check"
    ]
    assert all("AUTHOR_PROPOSED_OPENING" not in json.dumps(body) for body in boundary_requests)
    reconciled = read_json(directory / "editorial/zone-grove/reconciled-brief.json")
    rechecked = read_json(directory / "editorial/zone-grove/boundary-recheck-1.json")
    from pipeline.research.runtime import digest

    assert reconciled["header"]["input_hashes"]["boundary_check"] == digest(rechecked["payload"])


def test_material_research_finding_is_not_sent_to_writer_only_repair(tmp_path: Path) -> None:
    provider = _Provider(research_finding=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert not report["complete"]
    assert provider.drafts == {"zone-grove": 1, "instance-school": 1}
    assert all(
        "earlier research/frame/registry correction" in json.dumps(page["blockers"])
        for page in report["pages"].values()
    )
    assert (directory / "bundle/zones/zone-grove.json").is_file()


def test_absent_expected_page_is_reported_not_silently_skipped(tmp_path: Path) -> None:
    source = _sources(tmp_path / "source")
    manifest = read_json(source / "source_manifest.json")
    manifest.append({"entity_id": "zone-missing", "entity_type": "zone"})
    write_json(source / "source_manifest.json", manifest)
    provider = _Provider()
    client, ledger = _client(tmp_path, provider)
    report = run_research_preview(
        source,
        tmp_path / "preview",
        client=client,
        ledger=ledger,
        run_id="pair",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert not report["complete"]
    assert report["pages"]["zone-missing"]["complete"] is False
    assert "Missing expected pages: zone-missing" in report["catalog_blockers"]


@pytest.mark.parametrize("changed_file", ["pipeline/research/stage.py", "pipeline/ai/config.py"])
def test_mid_run_code_change_stops_before_another_paid_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed_file: str
) -> None:
    provider = _Provider()
    real_fingerprints = stage._code_fingerprints

    def fingerprints(profile=stage.CURRENT_CODE_PROFILE) -> dict[str, str]:
        value = real_fingerprints(profile)
        assert changed_file in value
        if provider.requests:
            value[changed_file] = "changed-after-first-response"
        return value

    monkeypatch.setattr(stage, "_code_fingerprints", fingerprints)
    report, _, _, _ = _run(tmp_path, provider)
    assert not report["complete"]
    assert len(provider.requests) == 1
    assert "no further model dispatch" in json.dumps(report["pages"])


def test_quota_and_context_failures_are_diagnostic_without_invented_pages(tmp_path: Path) -> None:
    source = _sources(tmp_path / "source")
    provider = _Provider()
    client, ledger = _client(tmp_path, provider)
    calls: list[httpx.Request] = []

    def quota(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, json={"error": {"code": "insufficient_quota"}})

    client.sender = httpx.Client(transport=httpx.MockTransport(quota)).post
    report = run_research_preview(
        source,
        tmp_path / "quota",
        client=client,
        ledger=ledger,
        run_id="quota",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert not report["complete"] and len(calls) == 1
    assert "Scripted Codex rejected: 429" in json.dumps(report["pages"])
    assert all("page" not in page for page in report["pages"].values())
    # A distinct campaign tests context admission without a blocked quota ledger.
    other = tmp_path / "context-campaign"
    other.mkdir()
    client, ledger = _client(other, provider)
    client.input_counter = lambda body: 48001
    report = run_research_preview(
        source,
        tmp_path / "context",
        client=client,
        ledger=ledger,
        run_id="context",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert not report["complete"] and not provider.requests
    assert "paused_context" in json.dumps(report["pages"])


def test_retained_input_mutation_stops_new_dispatch_without_changing_originals(
    tmp_path: Path,
) -> None:
    source = _sources(tmp_path / "source")
    original = (source / "source_snapshots.json").read_bytes()
    provider = _Provider()
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"

    def mutate(request: httpx.Request) -> httpx.Response:
        response = provider(request)
        copied = directory / "inputs/source_snapshots.json"
        copied.write_bytes(copied.read_bytes() + b" ")
        return response

    client.sender = httpx.Client(transport=httpx.MockTransport(mutate)).post
    report = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert not report["complete"] and len(provider.requests) == 1
    assert "retained input bytes changed" in json.dumps(report["pages"])
    assert (source / "source_snapshots.json").read_bytes() == original


def test_unresolved_brief_does_not_trigger_writing_on_a_known_bad_basis(tmp_path: Path) -> None:
    provider = _Provider(unresolved_brief=True)
    report, _, _, _ = _run(tmp_path, provider)
    assert not report["complete"] and not provider.drafts
    assert "Reconciled depiction remains unsupported" in json.dumps(report["pages"])


def test_direct_comparison_uses_first_page_existing_allowance_and_stays_separate(
    tmp_path: Path,
) -> None:
    provider = _Provider()
    report, directory, _, ledger = _run(
        tmp_path,
        provider,
        config=ResearchConfiguration(author_variant="separate", compare_direct=True),
    )
    assert report["complete"], report
    direct = report["pages"]["zone-grove"]["direct_comparison"]
    assert direct["complete"], direct
    assert direct["diagnostic_only"] and not direct["human_approval"]
    assert "direct_comparison" not in report["pages"]["instance-school"]
    assert {operation["run"] for operation in ledger.summary()["operations"]} == {"pair"}
    packet = read_json(directory / "comparisons/zone-grove/writer-packet.json")["packet"]
    assert "brief" not in packet
    assert "source_records" in packet and "units" not in packet["orientation"]


def test_boundary_receives_original_research_reads_without_authored_opening_or_verdict(
    tmp_path: Path,
) -> None:
    provider = _Provider(carry_source=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    checks = [
        body for body in provider.requests if body["tools"][-1]["name"] == "submit_boundary_check"
    ]
    for body in checks:
        encoded = json.dumps(body)
        assert "Carried original source observation" not in encoded
        assert "AUTHOR_PROPOSED_OPENING" not in encoded
        packet = json.loads(body["input"][0]["content"])
        assert "research_notes" not in packet and "provisional_notes" not in packet
        assert packet["orientation"]["documents"] and packet["orientation"]["evidence_ids"]
        page = packet["subject"]["id"]
        original = read_json(directory / f"sources/results/{page}-research-notes-2-source-1.json")["result"]["units"]
        evidence, documents, references = stage._offered(packet)
        for record in original:
            assert record["evidence_id"] in packet["source_selection"]["omitted_evidence_ids"]
            assert record["evidence_id"] not in evidence and record["evidence_id"] in references
            assert record["document_id"] in documents
        assert set(packet["orientation"]["evidence_ids"]).issubset(evidence)
        assert set(packet["source_selection"]["mandatory_evidence_ids"]).issubset(evidence)
        from pipeline.research.captures import CaptureStore
        from pipeline.research.library import SourceLibrary

        view = read_json(directory / "source-view.json")
        store = CaptureStore(directory / "sources/objects")
        library = SourceLibrary.from_view(store, store.get_view(view["source_view_ref"]), bindings=view["bindings"])
        for record in original:
            reread = library.read(record["document_id"], selection=record["block_id"],
                                  start=record["start"], max_chars=len(record["text"]))["units"]
            assert reread == [record]  # Exact original text, qualifications and range remain readable.


def test_initial_boundary_search_read_submit_leaves_one_targeted_recheck_turn(
    tmp_path: Path,
) -> None:
    provider = _Provider(boundary_reads=True, revise_boundary=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    counters = read_json(directory / "runtime-state.json")["counters"]
    assert counters["zone-grove-boundary"] == 4
    assert counters["instance-school-boundary"] == 4
    assert all(page["revisits"] == 1 for page in report["pages"].values())


def test_invalid_initial_prose_target_can_be_corrected_then_one_editorial_rewrite_remains(
    tmp_path: Path,
) -> None:
    provider = _Provider(invalid_prose_target=True, repair=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    counters = read_json(directory / "runtime-state.json")["counters"]
    assert counters["zone-grove-writer"] == 3 and counters["instance-school-writer"] == 3
    initial = read_json(directory / "editorial/zone-grove/draft-0.json")
    assert all(unit["target_ref_or_null"] is None for unit in initial["payload"]["units"])
    errors = [
        json.loads(item["output"])
        for item in initial["history"]
        if item.get("type") == "function_call_output"
    ]
    assert errors[0]["status"] == "invalid_request" and errors[-1]["status"] == "accepted"
    assert all(page["revisits"] == 1 for page in report["pages"].values())


def test_writer_exhaustion_preserves_partial_before_another_reservation(tmp_path: Path) -> None:
    provider = _Provider(invalid_prose_target=True, persistent_revise=True)
    report, directory, _, ledger = _run(
        tmp_path, provider, config=ResearchConfiguration(author_variant="separate", writer_turns=3)
    )
    assert not report["complete"] and report["human_approval"] is False
    assert provider.drafts == {"zone-grove": 3, "instance-school": 3}
    for page in report["pages"].values():
        assert page["status"] == "incomplete" and page["revisits"] == 1
        assert "Writer turn allowance exhausted" in json.dumps(page["blockers"])
        assert (directory / page["page"]).is_file()
    assert not any("draft-2-" in operation["id"] for operation in ledger.summary()["operations"])


@pytest.mark.parametrize("omission", ["label", "tail"])
def test_incomplete_audit_is_corrected_by_reviewer_without_rewriting(
    tmp_path: Path, omission: str
) -> None:
    class Editor(_Provider):
        def __init__(self) -> None:
            super().__init__()
            self.reviewed: set[str] = set()

        def __call__(self, request: httpx.Request) -> httpx.Response:
            response = super().__call__(request)
            body = json.loads(request.content)
            if body["tools"][-1]["name"] != "submit_review":
                return response
            packet = json.loads(
                next(
                    item["content"]
                    for item in reversed(body["input"])
                    if item.get("role") == "user"
                )
            )
            page_id = packet["subject"]["id"]
            if page_id in self.reviewed:
                return response
            self.reviewed.add(page_id)
            value = response.json()
            call = value["output"][-1]
            args = json.loads(call["arguments"])
            args["disposition"] = "revise"
            if omission == "label":
                args["assertions"] = args["assertions"][1:]
            else:
                assertion = max(args["assertions"], key=lambda item: len(item["quote"]))
                assertion["quote"] = assertion["quote"].split()[0]
            call["arguments"] = json.dumps(args)
            return httpx.Response(200, json=value)

    provider = Editor()
    report, directory, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    assert provider.drafts == {"zone-grove": 1, "instance-school": 1}
    for page_id in provider.drafts:
        review = read_json(directory / f"editorial/{page_id}/review-0.json")
        outputs = [
            json.loads(item["output"])
            for item in review["history"]
            if item.get("type") == "function_call_output"
        ]
        assert outputs[0]["status"] == "invalid_request"
        assert "Incomplete review record" in outputs[0]["error"]
        assert outputs[-1]["status"] == "accepted"
        assert not (directory / f"editorial/{page_id}/draft-1.json").exists()


def test_exhausted_editor_preserves_projection_without_unreviewable_rewrite(tmp_path: Path) -> None:
    provider = _Provider(repair=True)
    report, directory, _, _ = _run(
        tmp_path, provider, config=ResearchConfiguration(author_variant="separate", review_turns=1)
    )
    assert not report["complete"]
    assert provider.drafts == {"zone-grove": 1, "instance-school": 1}
    for page_id, outcome in report["pages"].items():
        assert "Reviewer allowance exhausted" in json.dumps(outcome["blockers"])
        assert (directory / outcome["page"]).exists()
        assert not (directory / f"editorial/{page_id}/draft-1.json").exists()


@pytest.mark.parametrize("oversized_result", [False, True])
def test_source_admission_counts_complete_next_request_not_character_cap(
    tmp_path: Path, oversized_result: bool
) -> None:
    source = _sources(tmp_path / "source")
    provider = _Provider(read_tool=True)
    client, ledger = _client(tmp_path, provider)
    client.max_input_tokens = 9000

    def count(body: dict[str, Any]) -> int:
        has_read = any(
            item.get("type") == "function_call_output" and "units" in json.loads(item["output"])
            for item in body["input"]
        )
        return 9001 if oversized_result and has_read else 1000

    client.input_counter = count
    directory = tmp_path / "preview"
    report = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert report["complete"], report
    phase = read_json(directory / "editorial/zone-grove/research-notes.json")
    first = next(
        json.loads(item["output"])
        for item in phase["history"]
        if item.get("type") == "function_call_output"
    )
    if oversized_result:
        assert first["status"] == "invalid_request" and "input ceiling" in first["error"]
        # Even a result too large to offer is journaled, so a capture's view
        # extension replays in order without refetching newer material.
        assert len(phase["source_reads"]) == 1
        assert phase["source_reads"][0]["offered"] is False
    else:
        assert expand_source_records(first["units"])
        assert phase["source_reads"][0]["name"] == "read_source"


def test_unfinished_editor_replays_two_source_decisions_before_submitting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class InvestigatingEditor(_Provider):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body["tools"][-1]["name"] == "submit_review":
                calls = [item for item in body["input"] if item.get("type") == "function_call"]
                if len(calls) < 2:
                    self.requests.append(body)
                    if not calls:
                        return self._response(
                            "search_sources",
                            {"query": "Carried original source observation", "limit": 1},
                        )
                    result = next(
                        json.loads(item["output"])
                        for item in reversed(body["input"])
                        if item.get("type") == "function_call_output"
                    )
                    return self._response(
                        "read_source",
                        {
                            "document_id": result["results"][0]["document_id"],
                            "selection": None,
                            "start": 0,
                            "max_chars": 6000,
                        },
                    )
            return super().__call__(request)

    source = _sources(tmp_path / "source")
    provider = InvestigatingEditor()
    client, ledger = _client(tmp_path, provider)
    perform = client.perform_model_turn

    def interrupt_after_receipt(body: dict[str, Any], **kwargs: Any) -> Any:
        result = perform(body, **kwargs)
        if kwargs["operation_id"] == "zone-grove-review-0-2":
            raise KeyboardInterrupt("Simulated process loss after durable second source response")
        return result

    monkeypatch.setattr(client, "perform_model_turn", interrupt_after_receipt)
    directory = tmp_path / "preview"
    with pytest.raises(KeyboardInterrupt):
        run_research_preview(
            source,
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            config=ResearchConfiguration(author_variant="separate"),
        )
    assert read_json(directory / "runtime-state.json")["counters"]["zone-grove-review"] == 2
    monkeypatch.setattr(client, "perform_model_turn", perform)
    report = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        resume=True,
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert report["complete"], report
    zone_reviews = [
        body
        for body in provider.requests
        if body["tools"][-1]["name"] == "submit_review"
        and json.loads(
            next(item["content"] for item in body["input"] if item.get("role") == "user")
        )["subject"]["id"]
        == "zone-grove"
    ]
    assert len(zone_reviews) == 3  # Two source decisions replayed, not generated again.
    review = read_json(directory / "editorial/zone-grove/review-0.json")
    assert [item["name"] for item in review["source_reads"]] == ["search_sources", "read_source"]


def test_brief_repair_narrows_optional_precision_without_claiming_unknown_answer(
    tmp_path: Path,
) -> None:
    provider = _Provider(brief_question=True)
    report, directory, _, _ = _run(
        tmp_path,
        provider,
        config=ResearchConfiguration(author_variant="separate", compare_direct=True),
    )
    assert report["complete"], report
    latest = read_json(directory / "editorial/zone-grove/brief-repair.json")
    question = latest["payload"]["brief"]["open_questions"][0]
    assert (
        not question["material"]
        and question["status"] == "open"
        and question["resolution_or_null"] is None
    )
    assert latest["payload"]["question_dispositions"][0]["action"] == "narrowed"
    writer = read_json(directory / "editorial/zone-grove/writer-packet.json")["packet"]
    assert writer["brief"] == latest["payload"]["brief"]
    assert writer["brief_receipt"]["path"].endswith("brief-repair.json")
    assert (
        report["pages"]["zone-grove"]["direct_comparison"]["brief_artifact"]["path"]
        == "editorial/zone-grove/brief-repair.json"
    )


@pytest.mark.parametrize("reads", [False, True])
def test_brief_repair_can_use_cited_existing_or_newly_read_evidence(
    tmp_path: Path, reads: bool
) -> None:
    provider = _Provider(brief_question=True, brief_repair_mode="supported", repair_reads=reads)
    report, directory, client, ledger = _run(tmp_path, provider)
    assert report["complete"], report
    repaired = read_json(directory / "editorial/zone-grove/brief-repair.json")
    assert repaired["payload"]["brief"]["open_questions"][0]["status"] == "resolved"
    assert bool(repaired["source_reads"]) == reads
    if reads:
        writer = read_json(directory / "editorial/zone-grove/writer-packet.json")["packet"]
        assert any(
            "Carried original source observation" in row["text"]
            for row in expand_source_records(writer["source_records"])
        )
        calls = len(provider.requests)
        charged = ledger.summary()["reported_or_reserved_tokens"]
        resumed = run_research_preview(
            tmp_path / "source",
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            resume=True,
            config=ResearchConfiguration(author_variant="separate"),
        )
        assert resumed["complete"] and len(provider.requests) == calls
        assert ledger.summary()["reported_or_reserved_tokens"] == charged
        assert (
            resumed["pages"]["zone-grove"]["brief_receipt"]
            == report["pages"]["zone-grove"]["brief_receipt"]
        )


@pytest.mark.parametrize(
    "mode, blocker",
    [
        ("stamp_only", "must remain an explicit optional unanswered question"),
        ("conflicting", "independent recheck required"),
        ("unresolved", "Unresolved material question"),
    ],
)
def test_brief_repair_cannot_stamp_unknown_resolved_or_blindly_reuse_conflicting_frame(
    tmp_path: Path, mode: str, blocker: str
) -> None:
    provider = _Provider(brief_question=True, brief_repair_mode=mode)
    report, _, _, _ = _run(tmp_path, provider)
    assert not report["complete"] and not provider.drafts
    assert blocker in json.dumps(report["pages"])


def test_brief_repair_does_not_reset_exhausted_research_allowance(tmp_path: Path) -> None:
    provider = _Provider(brief_question=True)
    report, directory, _, _ = _run(
        tmp_path,
        provider,
        config=ResearchConfiguration(author_variant="separate", research_turns=2),
    )
    assert not report["complete"] and not provider.drafts
    assert not (directory / "editorial/zone-grove/brief-repair.json").exists()
    assert all(body["tools"][-1]["name"] != "submit_brief_repair" for body in provider.requests)


def test_invalid_initial_boundary_terminal_can_use_reserved_fourth_turn(tmp_path: Path) -> None:
    provider = _Provider(boundary_reads=True, invalid_boundary=True)
    report, directory, _, _ = _run(tmp_path, provider)
    assert report["complete"], report
    boundary = read_json(directory / "editorial/zone-grove/boundary.json")
    assert boundary["header"]["model_operation_id"] == "zone-grove-boundary-4"
    errors = [
        json.loads(item["output"])
        for item in boundary["history"]
        if item.get("type") == "function_call_output" and "invalid_request" in item["output"]
    ]
    assert "Material finding: successful-frame-check" in errors[0]["error"]
    assert "Unresolved material question:" not in errors[0]["error"]
    assert read_json(directory / "runtime-state.json")["counters"]["zone-grove-boundary"] == 4


def test_research_can_register_a_sourced_card_and_resume_its_metadata_audit(tmp_path: Path) -> None:
    source = _sources(tmp_path / "source")
    rows = read_json(source / "source_snapshots.json")
    profile = {
        "entity_id": "zone-grove",
        "entity_type": "zone",
        "name": "The Grove",
        "source_id": "keepers-profile",
        "url": _WIKI + "Green_Keepers",
        "revision_id": "mw:5",
        "auxiliary_role": "quest",
        "infobox": {"_title": "Green Keepers"},
        "categories": ["Factions"],
        "section_blocks": [
            {
                "section_role": "lead",
                "text": "The Green Keepers are an order of scholars who tend the ancient trees of the Grove.",
            }
        ],
    }
    rows.append(profile)
    write_json(source / "source_snapshots.json", rows)

    class Cards(_Provider):
        def __init__(self):
            super().__init__()
            self.card_step = 0

        def __call__(self, request):
            body = json.loads(request.content)
            packet = json.loads(
                next(
                    item["content"]
                    for item in reversed(body["input"])
                    if item.get("role") == "user"
                )
            )
            terminal = body["tools"][-1]["name"]
            if (
                terminal == "submit_notes"
                and packet["subject"]["id"] == "zone-grove"
                and self.card_step < 3
            ):
                self.requests.append(body)
                step = self.card_step
                self.card_step += 1
                if step == 0:
                    return self._response("search_sources", {"query": "Green Keepers", "limit": 1})
                previous = next(
                    json.loads(item["output"])
                    for item in reversed(body["input"])
                    if item.get("type") == "function_call_output"
                )
                if step == 1:
                    return self._response(
                        "read_source",
                        {
                            "document_id": previous["results"][0]["document_id"],
                            "selection": None,
                            "start": 0,
                            "max_chars": 6000,
                        },
                    )
                unit = expand_source_records(previous["units"])[0]
                proposal = {
                    "document_id": unit["document_id"],
                    "kind": "faction",
                    "identity_evidence_ids": [unit["evidence_id"]],
                    "type_evidence_ids": [unit["evidence_id"]],
                    "local_relation": "The Green Keepers tend the ancient trees of the Grove.",
                    "local_relation_evidence_ids": [unit["evidence_id"]],
                    "location_type": None,
                    "significance_tag": None,
                    "instance_type": None,
                    "role": None,
                    "faction": None,
                    "start_anchor": None,
                    "chain_refs": [],
                    "metadata_fields": [],
                }
                return self._response(
                    "register_targets", {"subject_page_id": "zone-grove", "proposals": [proposal]}
                )
            response = super().__call__(request)
            if terminal == "submit_draft" and packet["subject"]["id"] == "zone-grove":
                call = response.json()["output"][-1]
                payload = json.loads(call["arguments"])
                target = next(
                    target
                    for target in packet["registry_targets"].values()
                    if target.get("kind") == "faction"
                )
                payload["units"].append(
                    {
                        "key": "keepers",
                        "slot": "faction",
                        "title_or_null": None,
                        "text": "The Green Keepers tend the Grove's ancient trees.",
                        "target_ref_or_null": target["id"],
                        "account_keys": ["institution"],
                        "evidence_ids": target["metadata_evidence_ids"],
                    }
                )
                return self._response("submit_draft", payload)
            return response

    provider = Cards()
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"
    report = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert report["complete"], report
    page = read_json(directory / "bundle/zones/zone-grove.json")
    assert page["major_factions"][0]["name"] == "Green Keepers"
    projection = read_json(directory / "editorial/zone-grove/projection-0.json")
    hidden = [
        unit for unit in projection["text_units"] if "registry_metadata" in unit["field_path"]
    ]
    assert hidden and all(not unit["visible"] for unit in hidden)
    assert "registry_metadata" not in json.dumps(page)
    boundary = read_json(directory / "editorial/zone-grove/boundary.json")
    boundary_packet = json.loads(boundary["history"][0]["content"])
    assert all(
        not target.get("provisional") for target in boundary_packet["registry_targets"].values()
    )
    before = len(provider.requests)
    repeated = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        resume=True,
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert repeated["complete"] and len(provider.requests) == before


def test_editor_can_finish_search_with_original_read_above_soft_target(tmp_path: Path) -> None:
    class ReadingEditor(_Provider):
        def __init__(self):
            super().__init__()
            self.read_steps = {}

        def __call__(self, request):
            body = json.loads(request.content)
            packet = json.loads(
                next(
                    item["content"]
                    for item in reversed(body["input"])
                    if item.get("role") == "user"
                )
            )
            page_id = packet["subject"]["id"]
            if body["tools"][-1]["name"] == "submit_review":
                step = self.read_steps.get(page_id, 0)
                self.read_steps[page_id] = step + 1
                if step < 2:
                    self.requests.append(body)
                    if step == 0:
                        return self._response("search_sources", {"query": "ancient", "limit": 1})
                    assert "read_source" in {tool["name"] for tool in body["tools"]}
                    assert "search_sources" not in {tool["name"] for tool in body["tools"]}
                    previous = next(
                        json.loads(item["output"])
                        for item in reversed(body["input"])
                        if item.get("type") == "function_call_output"
                    )
                    return self._response(
                        "read_source",
                        {
                            "document_id": previous["results"][0]["document_id"],
                            "selection": None,
                            "start": 0,
                            "max_chars": 6000,
                        },
                    )
                assert len(body["tools"]) == 1
            return super().__call__(request)

    provider = ReadingEditor()
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, provider)

    def count(body):
        has_search = any(
            item.get("type") == "function_call_output" and "results" in json.loads(item["output"])
            for item in body["input"]
        )
        return 2500 if has_search else 1000

    client.input_counter = count
    config = ResearchConfiguration(author_variant="separate", editorial_input_target=2000)
    report = run_research_preview(
        source, tmp_path / "preview", client=client, ledger=ledger, run_id="pair", config=config
    )
    assert report["complete"], report
    assert provider.read_steps == {"zone-grove": 3, "instance-school": 3}
    deliveries = list((tmp_path / "preview/source-deliveries").glob("*.json"))
    assert deliveries and any(read_json(path)["original_evidence_offered"] for path in deliveries)


def test_material_source_finding_returns_to_research_then_rewrites_and_reviews(
    tmp_path: Path,
) -> None:
    class Corrector(_Provider):
        def __init__(self):
            super().__init__(research_finding=True)
            self.corrected = set()

        def __call__(self, request):
            body = json.loads(request.content)
            packet = json.loads(
                next(
                    item["content"]
                    for item in reversed(body["input"])
                    if item.get("role") == "user"
                )
            )
            page_id = packet["subject"]["id"]
            terminal = body["tools"][-1]["name"]
            if terminal == "submit_research_correction":
                self.requests.append(body)
                self.corrected.add(page_id)
                prior = packet["prior_brief"]
                ids = [
                    row["evidence_id"]
                    for row in expand_source_records(packet["source_records"])
                    if row["pointer_status"] == "resolved"
                ]
                prior["accounts"][0]["premise"] = (
                    "The keepers founded the School to tend the ancient trees."
                )
                prior["accounts"][0]["evidence_ids"] = ids
                return self._response(
                    terminal,
                    {
                        "brief": prior,
                        "frame_relation": "compatible",
                        "reason": "The missing prior cause does not change the opening.",
                        "question_dispositions": [],
                        "finding_dispositions": [
                            {
                                "finding_key": f["key"],
                                "action": "supported",
                                "evidence_ids": ids,
                                "reason": "The original account states the institutional cause.",
                                "residual_question_key_or_null": None,
                            }
                            for f in packet["source_review"]["findings"]
                        ],
                    },
                )
            old = self.research_finding
            if terminal == "submit_review" and page_id in self.corrected:
                self.research_finding = False
            try:
                response = super().__call__(request)
            finally:
                self.research_finding = old
            if terminal == "submit_draft" and page_id in self.corrected:
                payload = json.loads(response.json()["output"][-1]["arguments"])
                ids = [
                    row["evidence_id"]
                    for row in expand_source_records(packet["source_records"])
                    if row["pointer_status"] == "resolved"
                ]
                payload["units"].append(
                    {
                        "key": "founding",
                        "slot": "history",
                        "title_or_null": "The Founding",
                        "text": "The keepers founded the School to tend the ancient trees.",
                        "target_ref_or_null": None,
                        "account_keys": ["institution"],
                        "evidence_ids": ids,
                    }
                )
                return self._response(terminal, payload)
            return response

    source = _sources(tmp_path / "source")
    rows = read_json(source / "source_snapshots.json")
    rows[0]["section_blocks"][0]["text"] += (
        " The keepers founded the School to tend the ancient trees."
    )
    write_json(source / "source_snapshots.json", rows)
    provider = Corrector()
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"
    report = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert report["complete"], report
    for page_id, folder in [("zone-grove", "zones"), ("instance-school", "instances")]:
        assert report["pages"][page_id]["revisits"] == 1
        assert report["pages"][page_id]["brief_receipt"]["path"].endswith(
            "editorial-research-1.json"
        )
        page = read_json(directory / "bundle" / folder / f"{page_id}.json")
        assert (
            page["history_sections"][0]["body"]
            == "The keepers founded the School to tend the ancient trees."
        )
        assert (directory / f"editorial/{page_id}/review-1.json").exists()
        assert not read_json(directory / f"editorial/{page_id}/projection-0.json")["complete"]
    calls = len(provider.requests)
    resumed = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        resume=True,
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert resumed["complete"] and len(provider.requests) == calls


def test_editor_uses_existing_fourth_decision_for_one_smaller_read_retry(tmp_path: Path) -> None:
    class SmallerEditor(_Provider):
        def __init__(self):
            super().__init__()
            self.steps = {}

        def __call__(self, request):
            body = json.loads(request.content)
            packet = json.loads(
                next(
                    item["content"]
                    for item in reversed(body["input"])
                    if item.get("role") == "user"
                )
            )
            page_id = packet["subject"]["id"]
            if body["tools"][-1]["name"] == "submit_review":
                step = self.steps.get(page_id, 0)
                self.steps[page_id] = step + 1
                if step < 3:
                    self.requests.append(body)
                    if step == 0:
                        return self._response("search_sources", {"query": "ancient", "limit": 1})
                    previous = next(
                        json.loads(item["output"])
                        for item in reversed(body["input"])
                        if item.get("type") == "function_call_output"
                    )
                    if step == 1:
                        return self._response(
                            "read_source",
                            {
                                "document_id": previous["results"][0]["document_id"],
                                "selection": None,
                                "start": 0,
                                "max_chars": 6000,
                            },
                        )
                    assert previous["original_text_offered"] is False
                    assert len(body["tools"]) == 2 and body["tools"][0]["name"] == "read_source"
                    retry = previous["smaller_read"]["arguments"]
                    assert retry["max_chars"] == 3000
                    return self._response("read_source", retry)
                assert len(body["tools"]) == 1
            return super().__call__(request)

    provider = SmallerEditor()
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, provider)
    client.max_input_tokens = 9000

    def count(body):
        calls = {
            item["call_id"]: json.loads(item["arguments"])
            for item in body["input"]
            if item.get("type") == "function_call" and item.get("name") == "read_source"
        }
        outputs = [item for item in body["input"] if item.get("type") == "function_call_output"]
        if any(
            "units" in json.loads(item["output"])
            and calls.get(item["call_id"], {}).get("max_chars") == 6000
            for item in outputs
        ):
            return 9001
        return 2500 if any("results" in json.loads(item["output"]) for item in outputs) else 1000

    client.input_counter = count
    config = ResearchConfiguration(author_variant="separate", editorial_input_target=2000)
    directory = tmp_path / "preview"
    report = run_research_preview(
        source, directory, client=client, ledger=ledger, run_id="pair", config=config
    )
    assert report["complete"], report
    assert provider.steps == {"zone-grove": 4, "instance-school": 4}
    assert all("review-0-5" not in op["id"] for op in ledger.summary()["operations"])
    phase = read_json(directory / "editorial/zone-grove/review-0.json")
    assert [action["offered"] for action in phase["source_reads"]] == [True, False, True]


def test_changed_frame_is_rechecked_and_interrupted_tail_replays_without_new_boundary_call(
    tmp_path, monkeypatch
):
    class FrameCorrector(_Provider):
        def __init__(self):
            super().__init__(research_finding=True)
            self.corrected = set()

        def __call__(self, request):
            body = json.loads(request.content)
            packet = json.loads(
                next(
                    item["content"]
                    for item in reversed(body["input"])
                    if item.get("role") == "user"
                )
            )
            page_id = packet["subject"]["id"]
            terminal = body["tools"][-1]["name"]
            if terminal == "submit_research_correction":
                self.requests.append(body)
                is_reconcile = "proposed_correction" in packet
                prior = json.loads(
                    json.dumps(
                        packet["proposed_correction"]["brief"]
                        if is_reconcile
                        else packet["prior_brief"]
                    )
                )
                prior["depiction"]["local_situation"] = "AUTHOR_REPLACEMENT_OPENING"
                ids = [
                    row["evidence_id"]
                    for row in expand_source_records(packet["source_records"])
                    if row["pointer_status"] == "resolved"
                ]
                self.corrected.add(page_id)
                return self._response(
                    terminal,
                    {
                        "brief": prior,
                        "frame_relation": "compatible" if is_reconcile else "conflicting",
                        "reason": "Use the independently checked opening."
                        if is_reconcile
                        else "The source requires a new independent interpretation.",
                        "question_dispositions": [],
                        "finding_dispositions": [
                            {
                                "finding_key": f["key"],
                                "action": "supported",
                                "evidence_ids": ids,
                                "reason": "Original evidence supports the corrected scope.",
                                "residual_question_key_or_null": None,
                            }
                            for f in packet["source_review"]["findings"]
                        ],
                    },
                )
            old = self.research_finding
            if terminal == "submit_review" and page_id in self.corrected:
                self.research_finding = False
            try:
                response = super().__call__(request)
            finally:
                self.research_finding = old
            payload = json.loads(response.json()["output"][-1]["arguments"])
            if terminal == "submit_review" and page_id not in self.corrected:
                payload["findings"][0]["targets"] = [
                    {"kind": "constraint", "key": "current-condition", "field_or_null": None}
                ]
                payload["findings"][0]["requested_action"] = "rewrite"
                return self._response(terminal, payload)
            if terminal == "submit_boundary_check" and page_id in self.corrected:
                assert "AUTHOR_REPLACEMENT_OPENING" not in json.dumps(packet)
                payload["entry_situation"] = "The school remains under the keepers."
                return self._response(terminal, payload)
            return response

    provider = FrameCorrector()
    source = _sources(tmp_path / "source")
    client, ledger = _client(tmp_path, provider)
    directory = tmp_path / "preview"
    original_phase = stage._Run.phase
    interrupted = False

    def interrupt_after_boundary(self, page_id, name, *args, **kwargs):
        nonlocal interrupted
        result = original_phase(self, page_id, name, *args, **kwargs)
        if name == "editorial-boundary-1" and not interrupted:
            interrupted = True
            raise KeyboardInterrupt("Between acknowledged phases, before reconciliation")
        return result

    monkeypatch.setattr(stage._Run, "phase", interrupt_after_boundary)
    with pytest.raises(KeyboardInterrupt):
        run_research_preview(
            source,
            directory,
            client=client,
            ledger=ledger,
            run_id="pair",
            config=ResearchConfiguration(author_variant="separate"),
        )
    assert ledger.summary()["blocked"] is None
    before = [
        op["id"]
        for op in ledger.summary()["operations"]
        if "zone-grove-editorial-boundary" in op["id"]
    ]
    assert before == ["zone-grove-editorial-boundary-1-1"]
    assert (directory / "editorial/zone-grove/revisit-tail-1.json").exists()
    monkeypatch.setattr(stage._Run, "phase", original_phase)
    report = run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="pair",
        resume=True,
        config=ResearchConfiguration(author_variant="separate"),
    )
    assert report["complete"], report
    after = [
        op["id"]
        for op in ledger.summary()["operations"]
        if "zone-grove-editorial-boundary" in op["id"]
    ]
    assert after == before
    for page_id in ("zone-grove", "instance-school"):
        receipt = report["pages"][page_id]["brief_receipt"]
        assert receipt["path"].endswith("editorial-reconcile-1.json")
        assert (directory / f"editorial/{page_id}/boundary-basis-1.json").exists()
        assert (directory / f"editorial/{page_id}/review-1.json").exists()
