"""A real saved-source phase/ledger path with a scripted local provider."""

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from research_fakes import ScriptedCodex

from pipeline.ai.turns import MODEL
from pipeline.common.page_catalog import PageCatalog
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.comparison import run_direct_comparison
from pipeline.research.library import SourceLibrary
from pipeline.research.models import BoundaryCheckPayload, PageBriefPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import ResearchRuntimeError, RunState, digest
from pipeline.research.stage import (
    CURRENT_CODE_PROFILE,
    ResearchConfiguration,
    _code_fingerprints,
    _Run,
)
from pipeline.research.wire import expand_source_records


def fixture(
    tmp_path: Path,
    *,
    unsafe_review: bool = False,
    unaudited_tail: bool = False,
    invalid_first_draft: bool = False,
    optional_source: bool = False,
):
    rows = [
        {
            "entity_id": "zone-school",
            "entity_type": "zone",
            "name": "School",
            "source_id": "school",
            "revision_id": "mw:1",
            "url": "https://warcraft.wiki.gg/wiki/School",
            "section_blocks": [
                {"text": "An old school. Scholars remain confined.", "section_role": "lead"}
            ],
        }
    ]
    if optional_source:
        rows.append(
            {
                "entity_id": "zone-annex",
                "entity_type": "zone",
                "name": "Annex",
                "source_id": "annex",
                "revision_id": "mw:2",
                "url": "https://warcraft.wiki.gg/wiki/Annex",
                "section_blocks": [
                    {"text": "The annex has a silver bell.", "section_role": "lead"}
                ],
            }
        )
    library = SourceLibrary(rows)
    orientation = library.orientation("zone-school")
    evidence = orientation["units"][0]["evidence_id"]
    brief = PageBriefPayload.model_validate(
        {
            "depiction": {
                "label": "Standing school",
                "representation": "Persistent institution",
                "local_situation": "Scholars remain confined.",
                "status": "supported",
                "evidence_ids": [evidence],
                "entry_basis": {
                    "representation_evidence_ids": [evidence],
                    "local_state_evidence_ids": [evidence],
                    "reason": "The original account establishes both.",
                },
                "alternative_or_null": None,
            },
            "accounts": [
                {
                    "key": "confinement",
                    "purpose": "Explain confinement",
                    "premise": "AUTHOR_BRIEF_SENTINEL",
                    "stakes": "Its continuation",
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
    )
    optional_record = None
    if optional_source:
        document = next(
            key for key, value in library.documents.items() if value["page_id"] == "zone-annex"
        )
        optional_record = library.read(document)["units"][0]
        brief.accounts.append(
            brief.accounts[0].model_copy(
                update={
                    "key": "optional-annex",
                    "premise": "The annex has a silver bell.",
                    "evidence_ids": [optional_record["evidence_id"]],
                    "essential": False,
                }
            )
        )
    boundary = BoundaryCheckPayload.model_validate(
        {
            "entry_situation": "An institution with confined scholars.",
            "entry_basis_evidence_ids": [evidence],
            "constraints": [],
            "safe_material_to_retain": [
                {
                    "key": "early-condition",
                    "statement": "Scholars remain confined.",
                    "kind": "entry_condition",
                    "essential": True,
                    "evidence_ids": [evidence],
                    "reason": "Explains current pressure.",
                }
            ],
            "open_questions": [],
            "findings": [],
            "disposition": "pass",
        }
    )
    metadata = PageMetadata(**library.metadata("zone-school"))
    packet = {
        "subject": {"id": metadata.id, "kind": metadata.kind},
        "orientation": orientation,
        "boundary": boundary.model_dump(mode="json"),
        "brief": brief.model_dump(mode="json"),
        "source_records": [{k: v for k, v in library.record(evidence).items() if k != "pointer"}],
        "page_slots": ["identity", "present", "history", "activity"],
    }
    if optional_record is not None:
        packet["source_records"].append(
            {
                key: value
                for key, value in library.record(optional_record["evidence_id"]).items()
                if key != "pointer"
            }
        )
    requests = []

    def provider(request: httpx.Request):
        body = json.loads(request.content)
        requests.append(body)
        supplied = json.loads(body["input"][0]["content"])
        terminal = body["tools"][-1]["name"]
        if terminal == "submit_draft":
            args = {
                "units": [
                    {
                        "key": key,
                        "slot": key,
                        "title_or_null": None,
                        "text": text,
                        "target_ref_or_null": None,
                        "account_keys": [],
                        "evidence_ids": [evidence],
                    }
                    for key, text in [
                        ("identity", "An old school."),
                        ("present", "Scholars remain confined."),
                    ]
                ],
                "writer_gaps": [],
            }
            if invalid_first_draft and len(requests) == 1:
                args["units"][0]["target_ref_or_null"] = "zone-school"
        else:
            texts = supplied["projected_text_units"]
            assertions = [
                {
                    "key": f"a{i}",
                    "text_unit_id": text["id"],
                    "quote": text["text"],
                    "assertion": text["text"],
                    "evidence_ids": [evidence],
                    "occurrence": "during",
                    "timing_immaterial": False,
                    "support": "supported",
                    "applicability": "applicable",
                    "disclosure": "safe",
                    "reason": "Supported by original source.",
                }
                for i, text in enumerate(texts)
            ]
            if unsafe_review:
                assertions[-1]["occurrence"] = "after"
            if unaudited_tail:
                assertions[-1]["quote"] = "Scholars"
            present = next(text for text in texts if text["draft_unit_key_or_null"] == "present")
            audit = next(
                item["key"] for item in assertions if item["text_unit_id"] == present["id"]
            )
            args = {
                "assertions": assertions,
                "findings": [],
                "coverage": [
                    {
                        "obligation_kind": kind,
                        "obligation_key": key,
                        "status": "adequate",
                        "projected_text_unit_ids": [present["id"]],
                        "assertion_keys": [audit],
                        "reason": "Confinement is visible.",
                    }
                    for kind, key in [
                        ("account", "confinement"),
                        ("safe_material", "early-condition"),
                    ]
                ],
                "coherence": "coherent",
                "voice": "in_world",
                "disposition": "revise" if unsafe_review else "pass",
            }
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "service_tier": "default",
                "status": "completed",
                "error": None,
                "output": [
                    {
                        "type": "function_call",
                        "name": terminal,
                        "call_id": f"c{len(requests)}",
                        "arguments": json.dumps(args),
                    }
                ],
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        )

    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "campaign")
    ledger.attach_run("same-run", max_calls=60, max_tokens=1500000)
    ledger.protect("same-run", "zone-school-direct-review", 2)
    ledger.reserve(
        "same-run",
        "research-paid",
        "research",
        "zone-school-research",
        input_tokens=100,
        output_tokens=20,
        metadata={},
    )
    ledger.mark_dispatched("same-run", "research-paid")
    ledger.settle("same-run", "research-paid", input_tokens=100, output_tokens=20)
    client = ScriptedCodex(ledger, provider)
    directory = tmp_path / "run"
    (directory / "inputs").mkdir(parents=True)
    source_bytes = json.dumps(rows).encode()
    (directory / "source_manifest.json").write_bytes(source_bytes)
    (directory / "inputs/source_snapshots.json").write_bytes(source_bytes)
    config = ResearchConfiguration(author_variant="separate")
    state = RunState(
        directory,
        {"fixed": True},
        {"zone-school-direct-writer": 2, "zone-school-direct-review": config.review_turns},
    )
    manifest = {
        "frozen": {
            "code_profile": CURRENT_CODE_PROFILE,
            "code": _code_fingerprints(),
            "source_manifest_sha256": sha256(source_bytes).hexdigest(),
            "source_snapshots_sha256": sha256(source_bytes).hexdigest(),
            "source_snapshots_name": "source_snapshots.json",
        },
        "frozen_digest": "fixed",
        "artifacts": {},
    }
    run = _Run(
        directory, client, ledger, "same-run", config, library, PageCatalog((), ()), manifest, state
    )
    run.save(
        "editorial/zone-school/writer-packet.json",
        {"packet": packet, "packet_digest": digest(packet)},
    )
    run.save(
        "editorial/zone-school/reconciled-brief.json",
        {
            "payload": brief.model_dump(mode="json"),
            "header": {
                "input_hashes": {
                    "source_view": library.view_digest,
                    "boundary_check": digest(boundary.model_dump(mode="json")),
                }
            },
        },
    )
    run.save(
        "editorial/zone-school/projection-0.json",
        {
            "complete": False,
            "blockers": ["Initial main coverage missing"],
            "display_digest": "initial-main-display",
        },
    )
    run.save("editorial/zone-school/review-0.json", {"payload": {"disposition": "revise"}})
    kwargs = dict(
        metadata=metadata,
        writer_packet=packet,
        brief=brief,
        boundary=boundary,
        targets={},
        evidence_ids={evidence}
        | ({optional_record["evidence_id"]} if optional_record is not None else set()),
        main_page={"main": "MAIN_OUTPUT_SENTINEL"},
        main_complete=False,
    )
    return run, kwargs, requests


def test_direct_writer_is_isolated_then_reviewed_with_shared_obligations(tmp_path):
    run, kwargs, requests = fixture(tmp_path)
    original = deepcopy(kwargs["writer_packet"])
    result = run_direct_comparison(run, **kwargs)
    assert result["complete"], result
    assert result["main_complete"] is False and result["diagnostic_only"]
    assert len(requests) == 2
    writer = json.loads(requests[0]["input"][0]["content"])
    review = json.loads(requests[1]["input"][0]["content"])
    assert writer == {k: v for k, v in original.items() if k != "brief"}
    assert "AUTHOR_BRIEF_SENTINEL" not in json.dumps(requests[0])
    assert "MAIN_OUTPUT_SENTINEL" not in json.dumps(requests)
    assert "AUTHOR_BRIEF_SENTINEL" in json.dumps(review["brief"])
    assert len(requests[0]["input"]) == 1 and len(requests[1]["input"]) == 1
    assert kwargs["writer_packet"] == original
    assert result["costs"]["shared_source_research"]["input_tokens"] == 100
    assert result["costs"]["direct_writing"]["output_tokens"] == 20
    assert result["costs"]["direct_review"]["output_tokens"] == 20
    assert not result["costs"]["new_allowance_created"]
    assert all(op["run"] == "same-run" for op in run.ledger.summary()["operations"])
    assert (run.directory / result["formatted"]).read_text().startswith("# School")
    assert result["review_digest"] and result["page_digest"]
    assert result["main_initial"]["complete"] is False
    assert result["main_initial"]["initial_review_disposition"] == "revise"
    assert result["main_initial"]["projection-0"]["sha256"]
    assert "do not isolate" in result["main_final_comparison"]
    resumed = run_direct_comparison(run, **kwargs)
    assert resumed == result and len(requests) == 2


def test_direct_review_can_omit_unused_optional_brief_proof_without_invalidating_prior_basis(
    tmp_path,
):
    run, kwargs, requests = fixture(tmp_path, optional_source=True)
    optional = next(account for account in kwargs["brief"].accounts if not account.essential)
    result = run_direct_comparison(run, **kwargs)
    assert result["complete"], result
    writer = json.loads(requests[0]["input"][0]["content"])
    editor = json.loads(requests[1]["input"][0]["content"])
    assert set(optional.evidence_ids) <= {row["evidence_id"] for row in writer["source_records"]}
    assert optional.key not in {account["key"] for account in editor["brief"]["accounts"]}
    assert not set(optional.evidence_ids) & {
        row["evidence_id"] for row in expand_source_records(editor["source_records"])
    }
    assert run_direct_comparison(run, **kwargs) == result
    assert len(requests) == 2


@pytest.mark.parametrize(
    "options,fragment",
    [
        ({"unsafe_review": True}, "Unresolved factual assertion"),
        ({"unaudited_tail": True}, "Unaudited projected text span"),
    ],
)
def test_direct_diagnostic_obeys_timing_and_full_quote_coverage(tmp_path, options, fragment):
    run, kwargs, _ = fixture(tmp_path, **options)
    result = run_direct_comparison(run, **kwargs)
    assert not result["complete"]
    assert fragment in json.dumps(result["blockers"])
    assert (run.directory / result["formatted"]).is_file()
    assert result["main_complete"] is False


def test_comparison_cannot_add_missing_roles_or_mutate_frozen_packet(tmp_path):
    run, kwargs, requests = fixture(tmp_path)
    run.state.data["limits"].pop("zone-school-direct-writer")
    with pytest.raises(ResearchRuntimeError, match="frozen"):
        run_direct_comparison(run, **kwargs)
    assert not requests
    run.state.data["limits"]["zone-school-direct-writer"] = 2
    kwargs["writer_packet"]["page_slots"].append("faction")
    with pytest.raises(ResearchRuntimeError, match="frozen main writer"):
        run_direct_comparison(run, **kwargs)
    assert not requests


def test_direct_writer_respects_existing_token_allowance_and_review_floor(tmp_path):
    run, kwargs, requests = fixture(tmp_path)
    run.ledger.reserve(
        "same-run",
        "consume-free-funds",
        "fixed",
        "main-writer",
        input_tokens=1380000,
        output_tokens=0,
        metadata={},
    )
    run.ledger.mark_dispatched("same-run", "consume-free-funds")
    run.ledger.settle("same-run", "consume-free-funds", input_tokens=1380000, output_tokens=0)
    result = run_direct_comparison(run, **kwargs)
    assert not result["complete"]
    assert "guard" in json.dumps(result["blockers"])
    assert not requests
    assert all(op["run"] == "same-run" for op in run.ledger.summary()["operations"])


def test_direct_initial_writer_can_correct_one_invalid_prose_target_within_same_role(tmp_path):
    run, kwargs, requests = fixture(tmp_path, invalid_first_draft=True)
    result = run_direct_comparison(run, **kwargs)
    assert result["complete"], result
    assert len(requests) == 3
    assert "invalid_request" in json.dumps(requests[1]["input"])
    assert "target_ref_or_null=null" in requests[0]["instructions"]
    assert result["costs"]["direct_writing"]["output_tokens"] == 40
    assert run.state.data["counters"]["zone-school-direct-writer"] == 2
    assert result["limits"]["direct_repairs"] == 0


def test_comparison_binds_latest_wrapped_brief_artifact(tmp_path):
    run, kwargs, _ = fixture(tmp_path)
    relative = "editorial/zone-school/brief-repair.json"
    original = json.loads(
        (run.directory / "editorial/zone-school/reconciled-brief.json").read_text()
    )
    run.save(
        relative,
        {
            "header": original["header"],
            "payload": {
                "brief": original["payload"],
                "frame_relation": "unchanged",
                "reason": "The same checked frame is retained.",
            },
        },
    )
    result = run_direct_comparison(run, **kwargs, brief_artifact_relative=relative)
    assert result["complete"], result
    assert result["brief_artifact"]["path"] == relative
    assert result["brief_artifact"]["sha256"] == run.manifest["artifacts"][relative]


def test_latest_brief_header_cannot_borrow_older_valid_boundary_binding(tmp_path):
    run, kwargs, requests = fixture(tmp_path)
    relative = "editorial/zone-school/brief-repair.json"
    original = json.loads(
        (run.directory / "editorial/zone-school/reconciled-brief.json").read_text()
    )
    original["header"]["input_hashes"]["boundary_check"] = "different-boundary"
    run.save(relative, original)
    with pytest.raises(ResearchRuntimeError, match="source/boundary binding"):
        run_direct_comparison(run, **kwargs, brief_artifact_relative=relative)
    assert not requests
