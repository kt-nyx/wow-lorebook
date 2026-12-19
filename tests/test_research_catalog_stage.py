"""Unknown required catalog fields use source proofs without changing identity."""

import json
from copy import deepcopy

import httpx
from research_fakes import ScriptedCodex
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_authoring import CombinedProvider
from test_research_stage import _sources

from pipeline.common.io import read_json, write_json
from pipeline.research import stage
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.models import SourceReviewPayload
from pipeline.research.registry import RegistrationBatch
from pipeline.research.stage import run_research_preview
from pipeline.research.wire import expand_source_records


class MetadataProvider(CombinedProvider):
    def __init__(self):
        super().__init__()
        self.registered = set()
        self.neutral_packets = []

    def __call__(self, request):
        body = json.loads(request.content)
        packet = json.loads(next(item["content"] for item in reversed(body["input"])
                                 if item.get("role") == "user"))
        terminal, subject = body["tools"][-1]["name"], packet["subject"]["id"]
        if terminal == "submit_notes" and subject not in self.registered:
            assert packet["required_metadata_gaps"][0]["target_id"] == "instance-school"
            rows = expand_source_records(packet["registry_evidence"])
            original = next(row for row in rows if "The School is a dungeon" in row["text"])
            eid = original["evidence_id"]
            batch = RegistrationBatch.model_validate({
                "subject_page_id": subject, "proposals": [{
                    "document_id": original["document_id"], "kind": "instance",
                    "identity_evidence_ids": [eid], "type_evidence_ids": [eid],
                    "local_relation": "The school stands in the Grove.", "local_relation_evidence_ids": [eid],
                    "instance_type": "dungeon",
                    "metadata_fields": [{"field": "instance_type", "evidence_ids": [eid]}],
                }],
            })
            self.requests.append(body)
            self.registered.add(subject)
            return self._response("register_targets", batch.model_dump(mode="json"))
        if terminal == "submit_boundary_check":
            self.neutral_packets.append(deepcopy(packet))
        response = super().__call__(request)
        if terminal != "submit_review":
            return response
        # Keep the scripted metadata judgment attached to its real original
        # field proof, rather than this fixture's general prose source.
        data = response.json()
        call = next(item for item in data["output"] if item["type"] == "function_call")
        arguments = json.loads(call["arguments"])
        units = {unit["id"]: unit for unit in packet["projected_text_units"]}
        for assertion in arguments["assertions"]:
            unit = units[assertion["text_unit_id"]]
            if unit["field_path"] == "instance_type" or ".registry_metadata." in unit["field_path"]:
                target = packet["registry_targets"][unit["target_ref_or_null"]]
                assertion["evidence_ids"] = target["catalog_metadata_enrichment"]["evidence_ids"]
        call["arguments"] = json.dumps(arguments)
        return httpx.Response(200, json=data)


def unknown_type_source(path):
    source = _sources(path)
    rows = read_json(source / "source_snapshots.json")
    rows[1]["infobox"].pop("Type")
    write_json(source / "source_snapshots.json", rows)
    return source


def test_default_pair_enriches_unknown_type_audits_auto_link_and_replays(tmp_path):
    source = unknown_type_source(tmp_path / "source")
    provider = MetadataProvider()
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "metadata-stage")
    client = ScriptedCodex(ledger, provider)
    directory = tmp_path / "run"
    report = run_research_preview(source, directory, client=client, ledger=ledger, run_id="metadata-stage",
                                  config=stage.ResearchConfiguration(publication_format="legacy-v1"))
    assert report["complete"], report
    assert provider.registered == {"zone-grove", "instance-school"}
    assert read_json(directory / "bundle/instances/instance-school.json")["instance_type"] == "dungeon"
    for packet in provider.neutral_packets:
        target = packet["registry_targets"]["instance-school"]
        assert target["instance_type"] is None and "catalog_metadata_enrichment" not in target
        assert packet["subject"].get("instance_type") is None
    for page, path in (("zone-grove", "instance_links.0.registry_metadata.instance_type"),
                       ("instance-school", "instance_type")):
        projection = read_json(directory / f"editorial/{page}/projection-0.json")
        unit = next(unit for unit in projection["text_units"] if unit["field_path"] == path)
        assert not unit["visible"] and unit["target_ref_or_null"] == "instance-school"
        review = SourceReviewPayload.model_validate(read_json(directory / f"editorial/{page}/review-0.json")["payload"])
        assertion = next(item for item in review.assertions if item.text_unit_id == unit["id"])
        altered = review.model_dump(mode="json")
        altered["disposition"] = "revise"
        altered["findings"] = [{"key": "wrong-type", "code": "metadata", "severity": "material",
            "targets": [{"kind": "assertion", "key": assertion.key, "field_or_null": "instance_type"}],
            "evidence_ids": assertion.evidence_ids, "explanation": "The proposed type needs correction.",
            "requested_action": "rewrite", "next_question_or_null": None}]
        writer = read_json(directory / f"editorial/{page}/writer-packet.json")["packet"]
        texts = tuple(stage.ProjectedTextUnit(**item) for item in projection["text_units"])
        candidate = stage.Projection(projection["page"], projection["display"], texts, projection["unit_to_projection"])
        assert stage._registry_authority(SourceReviewPayload.model_validate(altered), candidate,
                                         writer["registry_targets"]) == {"wrong-type": ["instance-school"]}
    calls, tokens = len(provider.requests), ledger.summary()["reported_or_reserved_tokens"]
    resumed = run_research_preview(source, directory, client=client, ledger=ledger,
                                  run_id="metadata-stage", resume=True,
                                  config=stage.ResearchConfiguration(publication_format="legacy-v1"))
    assert resumed["complete"] and len(provider.requests) == calls
    assert ledger.summary()["reported_or_reserved_tokens"] == tokens


def test_unresolved_required_type_stops_before_boundary_or_author(tmp_path):
    class PausedMetadataProvider(CombinedProvider):
        def __call__(self, request):
            body = json.loads(request.content)
            packet = json.loads(next(item["content"] for item in reversed(body["input"])
                                     if item.get("role") == "user"))
            response = super().__call__(request)
            if body["tools"][-1]["name"] != "submit_notes":
                return response
            data = response.json()
            call = next(item for item in data["output"] if item["type"] == "function_call")
            arguments = json.loads(call["arguments"])
            # This deliberately bounded researcher has not registered a subtype;
            # it must report each exact required target as paused, not claim done.
            arguments["open_questions"] = [{
                "key": f"missing-required-type-{index}",
                "question": f"The required subtype for {gap['target_id']} remains unregistered within this research allowance.",
                "affected_keys": [gap["target_id"]], "material": True,
                "next_discriminating_source_or_null": "Verify the original subtype proof and register the required metadata.",
                "status": "budget_limited", "evidence_ids": [], "resolution_or_null": None,
            } for index, gap in enumerate(packet["required_metadata_gaps"])]
            call["arguments"] = json.dumps(arguments)
            return httpx.Response(200, json=data)

    source = unknown_type_source(tmp_path / "source")
    provider = PausedMetadataProvider()
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "unknown-metadata")
    report = run_research_preview(source, tmp_path / "run", client=ScriptedCodex(ledger, provider),
                                  ledger=ledger, run_id="unknown-metadata",
                                  config=stage.ResearchConfiguration(publication_format="legacy-v1"))
    assert not report["complete"]
    assert all("Required instance type remains unresolved" in row["blockers"][0]
               for row in report["pages"].values())
    assert len(provider.requests) == len(report["pages"])
    assert all(request["tools"][-1]["name"] == "submit_notes" for request in provider.requests)
