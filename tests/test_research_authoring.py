"""One checked author response replaces only the redundant author handoff."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from jsonschema import Draft202012Validator
from research_fakes import ScriptedCodex
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_stage import _brief, _Provider, _sources

from pipeline.ai.codex_research_client import action_schema
from pipeline.common.io import read_json
from pipeline.research import stage
from pipeline.research.authoring import validate_authoring
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.models import (
    AuthoringPayload,
    BoundaryCheckPayload,
    EditorialDraftPayload,
    PageBriefPayload,
    Question,
    schema_for_model,
)
from pipeline.research.stage import ResearchConfiguration, run_research_preview
from pipeline.research.wire import expand_source_records


def authored(evidence, *, zone=True):
    brief = _brief(evidence)
    return {
        "brief": brief,
        "frame_relation": "compatible",
        "reason": "The independently checked local situation is retained.",
        "question_dispositions": [],
        "draft": {
            "units": [
                {
                    "key": slot,
                    "slot": slot,
                    "title_or_null": None,
                    "target_ref_or_null": None,
                    "account_keys": [brief["accounts"][0]["key"]],
                    "evidence_ids": [evidence],
                    "text": text,
                }
                for slot, text in (
                    (
                        "identity",
                        "The Grove is a green woodland."
                        if zone
                        else "The School is a dungeon in the Grove.",
                    ),
                    (
                        "present",
                        "Keepers tend ancient trees."
                        if zone
                        else "Scholars remain confined within its old walls.",
                    ),
                )
            ],
            "writer_gaps": [],
        },
    }


class CombinedProvider(_Provider):
    def __init__(
        self, *, unsafe=False, frame="compatible", needs_brief_repair=False, source_correction=False
    ):
        super().__init__(repair=unsafe, research_finding=source_correction)
        self.frame, self.needs_brief_repair = frame, needs_brief_repair
        self.joint_counts = {}
        self.corrected = set()

    def __call__(self, request):
        body = json.loads(request.content)
        packet = json.loads(
            next(item["content"] for item in reversed(body["input"]) if item.get("role") == "user")
        )
        page = packet["subject"]["id"]
        terminal = body["tools"][-1]["name"]
        if terminal == "submit_authoring":
            self.requests.append(body)
            self.joint_counts[page] = self.joint_counts.get(page, 0) + 1
            self.drafts[page] = self.drafts.get(page, 0) + 1
            evidence = expand_source_records(packet["source_records"])[0]["evidence_id"]
            value = authored(evidence, zone=packet["subject"]["kind"] == "zone")
            value["frame_relation"] = self.frame
            if self.repair:
                value["draft"]["units"][1]["text"] += (
                    " A hidden betrayer will destroy the institution."
                )
            if self.needs_brief_repair:
                value["brief"]["open_questions"] = [
                    {
                        "key": "date",
                        "question": "Precisely when was it founded?",
                        "affected_keys": ["institution"],
                        "material": True,
                        "next_discriminating_source_or_null": None,
                        "status": "open",
                        "evidence_ids": [],
                        "resolution_or_null": None,
                    }
                ]
                value["draft"]["units"][1]["text"] = "STALE JOINT DRAFT"
            return self._response(terminal, value)
        if terminal == "submit_brief_repair" and self.needs_brief_repair:
            self.requests.append(body)
            prior = deepcopy(packet["prior_brief"])
            prior["open_questions"][0]["material"] = False
            prior["accounts"][0]["key"] = "repaired-institution"
            prior["open_questions"][0]["affected_keys"] = ["repaired-institution"]
            eid = prior["accounts"][0]["evidence_ids"][0]
            return self._response(
                terminal,
                {
                    "brief": prior,
                    "frame_relation": "compatible",
                    "reason": "Exact date is unnecessary.",
                    "question_dispositions": [
                        {
                            "question_key": "date",
                            "action": "narrowed",
                            "evidence_ids": [eid],
                            "reason": "Date remains unknown.",
                        }
                    ],
                },
            )
        if terminal == "submit_research_correction":
            self.requests.append(body)
            prior = deepcopy(packet["prior_brief"])
            prior["accounts"][0]["key"] = "source-corrected-institution"
            self.corrected.add(page)
            eid = prior["accounts"][0]["evidence_ids"][0]
            return self._response(
                terminal,
                {
                    "brief": prior,
                    "frame_relation": "compatible",
                    "reason": "The source resolves the prior cause.",
                    "question_dispositions": [],
                    "finding_dispositions": [
                        {
                            "finding_key": f["key"],
                            "action": "supported",
                            "evidence_ids": [eid],
                            "reason": "The source states the missing cause.",
                            "residual_question_key_or_null": None,
                        }
                        for f in packet["source_review"]["findings"]
                    ],
                },
            )
        old = self.research_finding
        if terminal == "submit_review" and page in self.corrected:
            self.research_finding = False
        try:
            return super().__call__(request)
        finally:
            self.research_finding = old


def setup(tmp_path, provider, **config):
    source = _sources(tmp_path / "source")
    ledger = CodexCampaignLedger(tmp_path / "ledger.json", "combined")
    client = ScriptedCodex(ledger, provider)
    directory = tmp_path / "output"
    return source, directory, client, ledger, ResearchConfiguration(**config)


def run(inputs, *, resume=False):
    source, directory, client, ledger, config = inputs
    return run_research_preview(
        source,
        directory,
        client=client,
        ledger=ledger,
        run_id="combined",
        config=config,
        resume=resume,
    )


def test_combined_pair_has_one_author_operation_two_derived_artifacts_and_exact_resume(tmp_path):
    provider = CombinedProvider()
    inputs = setup(tmp_path, provider)
    assert inputs[-1].author_variant == "combined"
    report = run(inputs)
    assert report["complete"], report
    directory = inputs[1]
    for page in ("zone-grove", "instance-school"):
        base = directory / "editorial" / page
        parent = read_json(base / "authoring-0.json")
        brief = read_json(base / "reconciled-brief.json")
        draft = read_json(base / "authored-draft-0.json")
        assert (
            parent["payload"]["brief"] == brief["payload"]
            and parent["payload"]["draft"] == draft["payload"]
        )
        assert (
            brief["header"]["model_operation_id"]
            == draft["header"]["model_operation_id"]
            == parent["header"]["model_operation_id"]
        )
        assert (
            brief["header"]["created_at"]
            == draft["header"]["created_at"]
            == parent["header"]["created_at"]
        )
        assert (
            brief["derived_from"]["subpayload"] == "brief"
            and draft["derived_from"]["subpayload"] == "draft"
        )
        assert (
            draft["header"]["input_hashes"]["brief_artifact"]
            == sha256((base / "reconciled-brief.json").read_bytes()).hexdigest()
        )
        assert not (base / "draft-0.json").exists()
        assert (
            read_json(base / "writer-packet.json")["context_kind"] == "post_author_rewrite_context"
        )
    assert provider.joint_counts == {"zone-grove": 1, "instance-school": 1}
    assert not any(body["tools"][-1]["name"] == "submit_brief" for body in provider.requests)
    before = inputs[3].summary()
    count = len(provider.requests)
    assert run(inputs, resume=True)["complete"]
    assert len(provider.requests) == count and inputs[3].summary() == before


def test_parent_acknowledged_before_child_write_resumes_without_second_author(
    tmp_path, monkeypatch
):
    provider = CombinedProvider()
    inputs = setup(tmp_path, provider)
    original = stage._Run.save
    stopped = False

    def interrupt(self, relative, payload):
        nonlocal stopped
        if relative == "editorial/zone-grove/reconciled-brief.json" and not stopped:
            stopped = True
            raise KeyboardInterrupt("Lost process after durable joint parent")
        return original(self, relative, payload)

    monkeypatch.setattr(stage._Run, "save", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(inputs)
    assert (inputs[1] / "editorial/zone-grove/authoring-0.json").exists()
    assert run(inputs, resume=True)["complete"]
    assert provider.joint_counts["zone-grove"] == 1


@pytest.mark.parametrize("frame", ["conflicting", "unresolved"])
def test_author_cannot_approve_a_replacement_frame(tmp_path, frame):
    provider = CombinedProvider(frame=frame)
    inputs = setup(tmp_path, provider)
    report = run(inputs)
    assert not report["complete"]
    assert all(
        "Combined author frame" in " ".join(page["blockers"]) for page in report["pages"].values()
    )
    assert not list((inputs[1] / "bundle/zones").glob("*.json"))
    assert not list((inputs[1] / "bundle/instances").glob("*.json"))


def test_compatible_author_claim_does_not_bypass_independent_spoiler_editor_or_budget(tmp_path):
    provider = CombinedProvider(unsafe=True)
    inputs = setup(tmp_path, provider, writer_turns=1)
    report = run(inputs)
    assert not report["complete"]
    assert not any(body["tools"][-1]["name"] == "submit_draft" for body in provider.requests)
    assert any(
        "Reviewer allowance" in " ".join(page["blockers"])
        or "Writer turn allowance" in " ".join(page["blockers"])
        for page in report["pages"].values()
    )


def test_joint_prose_repair_and_targeted_source_repair_stay_on_existing_paths(tmp_path):
    for label, provider in (
        ("prose", CombinedProvider(unsafe=True)),
        ("source", CombinedProvider(source_correction=True)),
    ):
        folder = tmp_path / label
        folder.mkdir()
        inputs = setup(folder, provider)
        report = run(inputs)
        assert report["complete"], report
        assert provider.joint_counts == {"zone-grove": 1, "instance-school": 1}
        latest = read_json(inputs[1] / "editorial/zone-grove/draft-1.json")["payload"]
        if label == "source":
            assert latest["units"][0]["account_keys"] == ["source-corrected-institution"]
        assert "hidden betrayer" not in json.dumps(latest)


def test_prewrite_brief_repair_uses_new_writer_not_stale_joint_draft(tmp_path):
    provider = CombinedProvider(needs_brief_repair=True)
    inputs = setup(tmp_path, provider)
    report = run(inputs)
    assert report["complete"], report
    base = inputs[1] / "editorial/zone-grove"
    assert "STALE JOINT DRAFT" in json.dumps(read_json(base / "authored-draft-0.json"))
    fresh = read_json(base / "draft-0.json")
    assert fresh["payload"]["units"][0]["account_keys"] == ["repaired-institution"]
    assert "STALE JOINT DRAFT" not in json.dumps(
        read_json(inputs[1] / "bundle/zones/zone-grove.json")
    )


def test_joint_final_brief_refs_and_prior_unknowns_cannot_use_provisional_aliases():
    prior = PageBriefPayload.model_validate(_brief("e1"))
    value = authored("e1")
    value["brief"]["accounts"][0]["key"] = "final-account"
    boundary = BoundaryCheckPayload.model_validate(
        {
            "entry_situation": "The institutions endure.",
            "entry_basis_evidence_ids": ["e1"],
            "constraints": [],
            "safe_material_to_retain": [],
            "open_questions": [],
            "findings": [],
            "disposition": "pass",
        }
    )
    with pytest.raises(ValueError, match="outside the final brief"):
        validate_authoring(
            AuthoringPayload.model_validate(value),
            prior,
            boundary,
            {"e1"},
            page_slots=["identity", "present"],
            targets={},
        )
    value = authored("e1")
    prior.open_questions.append(
        Question.model_validate(
            {
                "key": "date",
                "question": "What exact date?",
                "affected_keys": ["institution"],
                "material": True,
                "next_discriminating_source_or_null": None,
                "status": "open",
                "evidence_ids": [],
                "resolution_or_null": None,
            }
        )
    )
    with pytest.raises(ValueError, match="every prior material"):
        validate_authoring(
            AuthoringPayload.model_validate(value),
            prior,
            boundary,
            {"e1"},
            page_slots=["identity", "present"],
            targets={},
        )


@pytest.mark.parametrize(
    "slot,title,target",
    [
        ("identity", None, None),
        ("present", None, None),
        ("history", "History", None),
        ("activity", None, None),
        ("activity", "An activity", None),
        ("faction", None, "faction-id"),
        ("location", None, "location-id"),
        ("character", None, "character-id"),
        ("instance_link", None, "instance-id"),
        ("quest_account", "A story", "quest-id"),
    ],
)
def test_strict_schema_accepts_legal_slot_title_target_families(slot, title, target):
    draft = authored("e1")["draft"]
    draft["units"] = [
        {**draft["units"][0], "slot": slot, "title_or_null": title, "target_ref_or_null": target}
    ]
    Draft202012Validator(schema_for_model(EditorialDraftPayload)).validate(draft)


@pytest.mark.parametrize(
    "slot,title,target",
    [
        ("instance_link", "The School", "instance-id"),
        ("present", None, "zone-id"),
        ("history", None, None),
        ("faction", None, None),
        ("quest_account", None, "quest-id"),
    ],
)
def test_strict_schema_rejects_observed_wrong_card_title_and_other_illegal_shapes(
    slot, title, target
):
    draft = authored("e1")["draft"]
    draft["units"] = [
        {**draft["units"][0], "slot": slot, "title_or_null": title, "target_ref_or_null": target}
    ]
    assert list(Draft202012Validator(schema_for_model(EditorialDraftPayload)).iter_errors(draft))


def test_nested_joint_schema_survives_native_action_namespacing():
    schema = action_schema(
        {
            "tools": [
                {
                    "type": "function",
                    "name": "submit_authoring",
                    "strict": True,
                    "parameters": schema_for_model(AuthoringPayload),
                }
            ],
            "tool_choice": "required",
        }
    )
    Draft202012Validator(schema).validate(
        {"action": {"name": "submit_authoring", "arguments": authored("e1")}}
    )


def test_combined_comparison_rejected_before_any_model_call():
    with pytest.raises(ValueError, match="explicit separate profile"):
        ResearchConfiguration(compare_direct=True)
