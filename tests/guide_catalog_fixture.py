"""One finite fictional pair through ordinary research and real cold validators.

Only the external native subprocess is simulated. Source snapshots are explicitly
fictional original documents; native receipts, source delivery, owner/planning,
cast, reviews, persistence and later catalog qualification are production code.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from test_codex_research_client import Runner, _client
from test_research_stage import _brief, _sources

from pipeline.addon.guide_v2 import validate_guide
from pipeline.common.io import read_json, write_json
from pipeline.research.capture_library import CaptureBinding
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_authoring import AuthorDraftPayload, PlanProposal, authored_fields
from pipeline.research.guide_cast import CastResearchPayload
from pipeline.research.guide_entries import EntrySourcePayload, SelectionProposal
from pipeline.research.guide_models import GuideBoundaryCheckPayload, GuideResearchPayload
from pipeline.research.guide_review import GuideReaderReview, GuideSourceReview
from pipeline.research.guide_roster_proposals import InitialRosterFloorSubmission
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.guide_workflow import run_guide_preview
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.stage import ResearchConfiguration
from pipeline.research.wire import expand_source_records


class PairRunner(Runner):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    def __call__(self, arguments: list[str], **kwargs: Any) -> Any:
        if "exec" in arguments:
            prompt = json.loads(kwargs["input"])
            self.action = self.response(prompt)
        return super().__call__(arguments, **kwargs)

    def response(self, prompt: dict[str, Any]) -> dict[str, Any]:
        def expand(value: Any) -> list[dict[str, Any]]:
            return expand_source_records(value) if isinstance(value, dict) else list(value)
        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(next(row["content"] for row in prompt["conversation"] if row.get("role") == "user"))
        records = expand(packet.get("source_records", []))
        records += expand(packet.get("orientation", {}).get("units", []))
        search_results = []
        for row in prompt["conversation"]:
            if row.get("type") == "function_call_output":
                delivered = json.loads(row["output"])
                if "error" in delivered:
                    raise AssertionError({"terminal": terminal, "error": delivered, "calls": self.calls})
                records += expand(delivered.get("units", []))
                search_results += delivered.get("results", [])
        page_id = packet.get("subject", {}).get("id") or packet.get("guide_selection", {}).get("page_id")
        # The initial zone reader deliberately reads the actual child document;
        # its name/type is not granted merely by the requested catalog.
        missing = ("The School" if not any(row["text"].startswith("The School is a dungeon") for row in records)
            else "A Small Errand" if not any("{{Questbox" in row["text"] for row in records) else None)
        if terminal == "submit_guide_research" and page_id == "zone-grove" and missing is not None:
            document = next((row["document_id"] for row in search_results if row.get("name") == missing), None)
            return ({"name": "read_source", "arguments": {"document_id": document, "selection": None, "start": 0, "max_chars": 6000}}
                if document is not None else {"name": "search_sources", "arguments": {"query": missing, "limit": 5}})
        self.calls.append(terminal)
        eid = records[0]["evidence_id"] if records else None
        scope = dict(depiction_key="persistent-retail-opening", representation_refs=["requested-" + str(page_id)],
            applicability="current", evidence_ids=[eid], qualification=None)
        if terminal in {"submit_guide_research", "submit_reconciled_research"}:
            brief = _brief(eid)
            candidates = []
            if page_id == "zone-grove":
                child = next(row for row in records if row["text"].startswith("The School is a dungeon"))
                proof = child["evidence_id"]
                candidates = [dict(key="school", kind="instance", observed_name="The School",
                    identity_evidence_ids=[proof], type_description="dungeon", type_evidence_ids=[proof],
                    local_relation="The School stands within the Grove.", local_relation_evidence_ids=[proof],
                    scope={**scope, "evidence_ids": [proof]}, wiki_url="https://warcraft.wiki.gg/wiki/The_School",
                    metadata=[dict(field="instance-kind", value="dungeon", evidence_ids=[proof])])]
            value = dict(brief=brief, candidates=candidates, coverage=[], question_routes=[])
        elif terminal == "submit_boundary_check":
            value = dict(entry_situation="The local institutions endure.", entry_basis_evidence_ids=[eid], constraints=[],
                safe_material_to_retain=[], findings=[], disposition="pass", open_questions=[])
        elif terminal == "submit_entry_sources":
            value = dict(coverage_evidence_ids=[eid], questions=[], research_notes=[])
        elif terminal == "submit_story_decisions":
            value = dict(groups=[], omissions=[dict(quest_key=row["key"], reason="The original calls this a small routine errand.",
                evidence_ids=row["field_evidence"]["description"]) for row in packet["quest_observations"]],
                pair_decisions=[], source_gaps=[], research_notes=[])
        elif terminal == "submit_roster_floor":
            actor = next(row for row in records if "Captain Rook is a current guardian" in row["text"])
            eid = actor["evidence_id"]
            protocol = packet["proposal_protocol"]
            value = dict(decision_context_sha256=protocol["decision_context_sha256"],
                base_revision_sha256=protocol["base_revision_sha256"], proposal=dict(kind="initial_floor",
                    rows=[dict(observed_name="Captain Rook", classification="boss", evidence_ids=[eid],
                        classification_evidence_ids=[eid], reason="The original current roster explicitly calls him its boss.")],
                    inspected_evidence_ids=packet["roster_unit_evidence_ids"], source_coverage_evidence_ids=[eid], new_questions=[]))
        elif terminal == "submit_cast_research":
            actor = next(row for row in records if "Captain Rook is a current guardian" in row["text"])
            eid = actor["evidence_id"]
            candidate = dict(key="captain", kind="character", observed_name="Captain Rook", identity_evidence_ids=[eid],
                type_description="guardian", type_evidence_ids=[eid], local_relation="Guards the School.", local_relation_evidence_ids=[eid],
                scope={**scope, "evidence_ids": [eid]}, audience="shared", audience_evidence_ids=[eid])
            row = packet["independent_roster_rows"][0]
            value = dict(rows=[{**row, "actor_keys": ["captain"]}], actors=[dict(candidate=candidate,
                presence_kind="ordinary", presence_description="Current guardian in the School", presence_evidence_ids=[eid],
                conditional_presence=False, conditional_presence_evidence_ids=[], roles=[dict(audience="shared", relationship="ally",
                    evidence_ids=[eid], reason="He initially aids both factions in the original.")], no_badge_reason=None,
                no_badge_evidence_ids=[], disclosure={}, identity_disclosure_evidence_ids=[], presence_disclosure_evidence_ids=[],
                disclosure_basis="ordinary_known_identity", disclosure_reason="His ordinary initial identity is already public.")],
                source_coverage_evidence_ids=[eid], source_gaps=[])
        elif terminal == "submit_guide_selection":
            zone = page_id == "zone-grove"
            landmarks = []
            if zone:
                selected = packet["candidate_inventory"]["candidates"][0]
                proof = selected["proposal"]["identity_evidence_ids"]
                landmarks = [dict(candidate_id=selected["id"], place_type="academy", type_label="Academy",
                    type_evidence_ids=proof, significance_evidence_ids=proof, significance_reason="The local school is within this region.")]
            value = dict(landmarks=landmarks, characters=[] if zone else [dict(actor_id=actor["id"], safe_default_name=None,
                default_name_evidence_ids=[]) for actor in packet["frozen_cast"]["actors"]], coverage=[dict(section=section,
                    complete=True, evidence_ids=[eid], reason="All subjects in the finite fictional originals are accounted for.",
                    provisional_obligations=[]) for section in (["landmarks", "story_invitations"] if zone else ["characters"])], questions=[])
        elif terminal == "submit_guide_plan":
            value = dict(main_story="The local institution continues its work.", unresolved_questions=[],
                single_chapter_justification=None, single_chapter_evidence_ids=[], chapters=[dict(id=key,
                    purpose="Explain the institution and its work.", developments=["The local institution endures."], introductions=[],
                    transition_to_next=None, account_keys=["institution"], evidence_ids=[eid]) for key in ("the-institution", "its-work")])
        elif terminal == "submit_guide_draft":
            selection = packet["guide_selection"]
            zone = selection["page_id"].startswith("zone-")
            value = dict(schema_version="zone_guide.v2" if zone else "instance_guide.v2",
                **{("zone_id" if zone else "instance_id"): selection["page_id"]}, name=selection["name"], wiki_url=selection["wiki_url"],
                at_a_glance={"text": "A local institution in the Grove."},
                **{("currently" if zone else "overview"): {"text": "The local institution continues its work."}},
                history_sections=[dict(id=chapter["id"], heading="The Institution" if i == 0 else "Its Work",
                    body={"text": "The institution continues its work within the Grove."})
                    for i, chapter in enumerate(packet["prepared_plan"]["plan"]["chapters"])])
            if zone:
                value.update(landmarks=[{**row, "summary": {"text": "The School is a dungeon within the Grove."}}
                    for row in selection["landmarks"]], story_invitations=[])
            else:
                def portrait(row: dict[str, Any] | None) -> dict[str, Any] | None:
                    return {**{key: item for key, item in row.items() if key != "approved_names"},
                        "description": {"text": "Captain Rook guards the School and initially aids both factions."}} if row else None
                value.update(parent_zone_id=selection["parent_zone_id"], characters=[{key: row[key]
                    for key in ("id", "audience", "initial_roles", "disclosure")} | {
                    "default": portrait(row["default_identity"]), "revealed": portrait(row["revealed_identity"])}
                    for row in selection["characters"]])
            page = validate_guide(value)
            value = AuthorDraftPayload(page=page, field_evidence=[dict(field_path=path, evidence_ids=[row["evidence_id"] for row in records])
                for path in authored_fields(page)], writer_gaps=[], lore_links=[]).model_dump(mode="json")
        elif terminal == "submit_guide_source_review":
            value = dict(disposition="pass", fields=[dict(field_paths=[row["field_path"] for row in packet["authored_fields"]],
                verdict="supported", evidence_ids=[eid], reason="The fictional original supports the finite authored institution.")],
                projections=[dict(view_keys=[row["key"] for row in packet["projections"]], verdict="supported",
                    evidence_ids=[eid], reason="The six projections preserve the same supported institution.")],
                required_entries_reviewed=True, findings=[], open_questions=[], notes=[], rank_coverage_decisions=[])
        elif terminal == "submit_guide_reader_review":
            value = dict(disposition="pass", dimensions=[dict(dimension=name, verdict="pass",
                reason="This fictional finite account is clear in the supplied view.") for name in packet["dimensions"]], findings=[], notes=[])
        else:
            raise AssertionError({"unhandled_terminal": terminal, "packet_keys": sorted(packet)})
        model = {"submit_guide_research": GuideResearchPayload, "submit_reconciled_research": GuideResearchPayload,
            "submit_boundary_check": GuideBoundaryCheckPayload, "submit_entry_sources": EntrySourcePayload,
            "submit_story_decisions": StoryDecisionPayload, "submit_roster_floor": InitialRosterFloorSubmission,
            "submit_cast_research": CastResearchPayload, "submit_guide_selection": SelectionProposal,
            "submit_guide_plan": PlanProposal, "submit_guide_draft": AuthorDraftPayload,
            "submit_guide_source_review": GuideSourceReview, "submit_guide_reader_review": GuideReaderReview}[terminal]
        return {"name": terminal, "arguments": model.model_validate(value).model_dump(mode="json")}


def mock_fresh_aag_clients(tmp_path: Path, monkeypatch: Any) -> None:
    # Ordinary guides now invoke the separate AAG service before entry research.
    # Keep that external process mocked too; the old bridge runner cannot execute
    # the desktop web protocol and must never fall through to a real subprocess.
    from test_aag_web_guide_integration import RoleRunner
    from test_codex_web_client import make_client

    from pipeline.aag import execution as aag_execution
    from pipeline.ai.codex_web_client import CodexWebClient

    native = tmp_path / "aag-native"
    native.mkdir()
    web, _, _ = make_client(native, monkeypatch, RoleRunner(input_tokens=1000, output_tokens=200))
    reader = CodexWebClient(web.ledger, executable=web._base.executable,
        runner=RoleRunner(tool=None, input_tokens=1000, output_tokens=200), allow_web=False)

    def aag_clients(run, **_options):
        # Corrections create another ledger object for the same recorded pool.
        web.ledger = web._base.ledger = reader.ledger = reader._base.ledger = run.ledger
        return web, reader

    monkeypatch.setattr(aag_execution, "build_aag_clients", aag_clients)


def complete_pair(tmp_path: Path, monkeypatch: Any) -> SimpleNamespace:
    """Run the actual normal workflow with simulated external model responses."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = _sources(tmp_path / "source")
    snapshots = read_json(source / "source_snapshots.json")
    snapshots[2]["section_blocks"][0]["text"] = "The Grove's institution tends ancient trees. This finite account lists no separate quest starts."
    snapshots[1]["section_blocks"].append(dict(section_role="Current inhabitants", text=
        "Captain Rook is a current guardian in the School, listed as its boss. Captain Rook initially aids both Alliance and Horde. Captain Rook guards the School."))
    snapshots.append(dict(entity_id="zone-grove", entity_type="zone", name="A Small Errand", source_id="small-errand",
        url="https://warcraft.wiki.gg/wiki/A_Small_Errand", revision_id="mw:5", auxiliary_role="storyline",
        section_blocks=[dict(section_role="Quest", text="{{Questbox|id=101|side=Both|start=Keeper Lysa|previous=None|description=The Grove's keepers request a small routine errand: carry an empty basket.}}")]))
    write_json(source / "source_snapshots.json", snapshots)
    manifest = read_json(source / "source_manifest.json")
    manifest.append({key: snapshots[-1][key] for key in ("entity_id", "entity_type", "name", "source_id", "url")})
    write_json(source / "source_manifest.json", manifest)
    # Keep the quest's original Questbox fields in a native immutable capture;
    # a legacy JSON section wrapper intentionally cannot invent those fields.
    store = CaptureStore(tmp_path / "original-objects")
    captures, bindings, requested = [], {}, []
    for index, row in enumerate(snapshots):
        raw = ("\n".join("== " + block["section_role"] + " ==\n" + block["text"] for block in row["section_blocks"]))
        if row["source_id"] == "school":
            raw = "{{Infobox instance|type=Dungeon}}\n" + raw
        cap = normalize_wikitext(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=100 + index,
            revision_id=200 + index, canonical_title=row["name"], canonical_url=row["url"]),
            raw_object_hash=store.put_raw(raw.encode()))
        if row["source_id"] == "small-errand":
            assert {field.name.casefold() for field in cap.fields} >= {"id", "side", "description"}
        store.put_capture(cap)
        captures.append(cap.digest)
        primary = "auxiliary_role" not in row
        bindings[cap.digest] = CaptureBinding(project_page_id=row["entity_id"], entity_type=row["entity_type"],
            parent_zone_id=row.get("parent_zone_id"), source_role=row.get("auxiliary_role", "primary")).model_dump(mode="json")
        if primary:
            requested.append(dict(entity_id=row["entity_id"], entity_type=row["entity_type"],
                parent_zone_id=row.get("parent_zone_id"), primary_capture_digest=cap.digest))
    view = SourceView(capture_digests=tuple(captures))
    store.put_view(view)
    write_json(source / "capture-input.json", dict(schema_version="capture_research_input.v1", store_path=str(store.root.resolve()),
        source_view_ref=view.digest, bindings=bindings, requested_pages=requested))
    runner = PairRunner()
    client, _, _ = _client(tmp_path, monkeypatch, runner=runner)
    ledger = CodexCampaignLedger(tmp_path / "pair-ledger.json", "fictional-catalog", max_calls=100, max_tokens=2_000_000)
    client.ledger = ledger
    mock_fresh_aag_clients(tmp_path, monkeypatch)
    directory = tmp_path / "research-codex-fictional-catalog"
    config = ResearchConfiguration(publication_format="guide-v2", codex_run_max_calls=100, codex_run_max_tokens=2_000_000)
    report = run_guide_preview(source, directory, client=client, ledger=ledger, run_id=directory.name, config=config)
    return SimpleNamespace(directory=directory, source=source, runner=runner, ledger=ledger, report=report)
