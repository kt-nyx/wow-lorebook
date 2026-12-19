"""Existing cold-pair fixture extended only at fictional external boundaries."""
from __future__ import annotations

import json

import guide_catalog_fixture
from guide_catalog_fixture import PairRunner, complete_pair
from test_guide_maps import observation
from test_guide_stories import payload_for

from pipeline.addon.guide_v2 import validate_guide
from pipeline.common.io import read_json, write_json
from pipeline.research.guide_authoring import AuthorDraftPayload, authored_fields
from pipeline.research.guide_entries import EntryMapPayload
from pipeline.research.guide_stories import QuestObservation, StoryDecisionPayload
from pipeline.research.wire import expand_source_records

STORIES = (
    (201, "The Empty Granary", "None", "A storm ruined the granary. Lysa requests food to sustain the village until repairs are made."),
    (202, "Repair the Sluice", "[[The Empty Granary]]", "The relief effort revealed the broken sluice. Lysa sends the helpers directly to restore the granary's water supply."),
    (203, "The Lost Ledger", "None", "The archivist independently seeks a ledger recording the town's old boundary rights."),
)


def original_records(prompt):
    packet = json.loads(next(r["content"] for r in prompt["conversation"] if r.get("role") == "user"))
    records = packet.get("source_records", [])
    records = expand_source_records(records) if isinstance(records, dict) else list(records)
    units = packet.get("orientation", {}).get("units", [])
    records += expand_source_records(units) if isinstance(units, dict) else units
    results = []
    for item in prompt["conversation"]:
        if item.get("type") == "function_call_output":
            output = json.loads(item["output"])
            if "error" in output:
                raise AssertionError(output)
            units = output.get("units", [])
            records += expand_source_records(units) if isinstance(units, dict) else units
            results += output.get("results", [])
    return packet, records, results


def accepted_stories(quests):
    groups, lookup = [], {q.quest_id: q for q in quests}
    for number, key in zip((201, 202, 203), ("relief", "sluice", "ledger"), strict=True):
        quest = lookup[number]
        group = payload_for(quests, members=[quest.key])["groups"][0]
        group.update(key=key, significance_reason="The original account concerns the community's relief, rebuilding or established rights.")
        group["entries"][0].update(title=quest.title, giver_name="Warden Lysa")
        if number == 202:
            group["entries"][0]["prerequisite_dispositions"] = [{"target_url": lookup[201].wiki_url,
                "disposition": "mandatory", "story_relation": "external",
                "evidence_ids": [*quest.relations[0].evidence_ids, *lookup[201].field_evidence["description"]],
                "reason": "The earlier relief offer is the observed prerequisite for this rebuilding account."}]
        groups.append(group)
    return StoryDecisionPayload(groups=groups, omissions=[{"quest_key": q.key,
        "reason": "The original identifies a small routine errand.", "evidence_ids": q.field_evidence["description"]}
        for q in quests if q.quest_id not in {201, 202, 203}], pair_decisions=[], source_gaps=[])


class MappedPairRunner(PairRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        packet, records, search = original_records(prompt)
        page = packet.get("subject", {}).get("id") or packet.get("guide_selection", {}).get("page_id")
        if terminal == "submit_guide_research" and page == "zone-grove":
            # Preserve the existing reader's normal school/routine-errand reads.
            if (not any(r["text"].startswith("The School is a dungeon") for r in records)
                    or not any("{{Questbox" in r["text"] and "id=101" in r["text"] for r in records)):
                return super().response(prompt)
            for _, title, _, _ in STORIES:
                url = "https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")
                if any(r.get("url") == url for r in records):
                    continue
                doc = next((r["document_id"] for r in search if r.get("name") == title), None)
                return ({"name": "read_source", "arguments": {"document_id": doc, "selection": None, "start": 0, "max_chars": 6000}}
                    if doc else {"name": "search_sources", "arguments": {"query": title, "limit": 5}})
        if terminal == "submit_story_decisions":
            self.calls.append(terminal)
            quests = [QuestObservation.model_validate(q) for q in packet["quest_observations"]]
            return {"name": terminal, "arguments": accepted_stories(quests).model_dump(mode="json")}
        if terminal == "submit_entry_maps":
            self.calls.append(terminal)
            quests = {q["key"]: QuestObservation.model_validate(q) for q in packet["quest_observations"]}
            rows = []
            for route in packet["principal_routes"]:
                coordinates = observation(quests[route["entry"]["quest_key"]])
                coordinates.map_identity.depiction_key = packet["depiction_key"]
                rows.append({"route_key": route["key"], "coordinates": coordinates.model_dump(mode="json"), "external_coordinate_id": None})
            return {"name": terminal, "arguments": EntryMapPayload(entries=rows, questions=[]).model_dump(mode="json")}
        action = super().response(prompt)
        if terminal == "submit_guide_draft" and page == "zone-grove":
            raw = action["arguments"]["page"]
            raw["story_invitations"] = [{**card, "title": "Local Work", "call_to_action": {"text": "Warden Lysa requests help with the local account."}} for card in packet["guide_selection"]["story_invitations"]]
            guide = validate_guide(raw)
            action["arguments"] = AuthorDraftPayload(page=guide, field_evidence=[{"field_path": path,
                "evidence_ids": [r["evidence_id"] for r in records]} for path in authored_fields(guide)],
                writer_gaps=[], lore_links=[]).model_dump(mode="json")
        return action


def mapped_pair(tmp_path, monkeypatch):
    original_sources = guide_catalog_fixture._sources

    def sources(path):
        source = original_sources(path)
        snapshots = read_json(source / "source_snapshots.json")
        manifest = read_json(source / "source_manifest.json")
        for number, title, previous, description in STORIES:
            row = dict(entity_id="zone-grove", entity_type="zone", name=title, source_id=f"group-{number}",
                url="https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_"), revision_id=f"mw:{number}",
                auxiliary_role="storyline", section_blocks=[{"section_role": "Quest", "text":
                    "{{Questbox|id=" + str(number) + "|side=Both|start=[[Warden Lysa]] {{Co|35|62|Western Plaguelands}}|previous="
                    + previous + "|description=" + description + "}}"}])
            snapshots.append(row)
            manifest.append({key: row[key] for key in ("entity_id", "entity_type", "name", "source_id", "url")})
        write_json(source / "source_snapshots.json", snapshots)
        write_json(source / "source_manifest.json", manifest)
        return source

    monkeypatch.setattr(guide_catalog_fixture, "_sources", sources)
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", MappedPairRunner)
    configuration = guide_catalog_fixture.ResearchConfiguration
    # Allocate both planned seven-review rounds before minting the original
    # pair. The correction must consume its true remaining lifetime allowance.
    monkeypatch.setattr(guide_catalog_fixture, "ResearchConfiguration",
        lambda **kwargs: configuration(**{**kwargs, "review_turns": 16}))
    return complete_pair(tmp_path, monkeypatch)


class ReconciliationRunner(MappedPairRunner):
    """Fictional merge/retain decision; all correction host boundaries are real."""

    def __init__(self, loaded, *, decline=False):
        super().__init__()
        self.loaded, self.decline = loaded, decline

    def response(self, prompt):
        from pipeline.research.guide_stories import StoryJoin
        from pipeline.research.runtime import digest

        terminal = prompt["enabled_actions"][-1]["name"]
        packet, _, _ = original_records(prompt)
        protocol = packet.get("proposal_protocol", {})
        if terminal == "submit_story_decisions":
            self.calls.append(terminal)
            before = self.loaded.entries.story_decisions
            groups = {g.key: g for g in before.groups}
            replacement = groups["relief"].model_copy(deep=True)
            later = groups["sluice"].entries[0].model_copy(deep=True)
            later.kind, later.route_key = "later_join", "shared-repair"
            later.prerequisite_dispositions[0].story_relation = "same_story"
            replacement.member_quest_keys += groups["sluice"].member_quest_keys
            replacement.entries.append(later)
            quest = next(q for q in self.loaded.entries.quests if q.quest_id == 202)
            replacement.joins = [StoryJoin(left=replacement.identity_anchor_quest_key, right=quest.key, provenance="observed_chain",
                reason="The original sends the relief helpers directly into repairing the water supply.",
                evidence_ids=quest.relations[0].evidence_ids)]
            replacement.evidence_ids = list(dict.fromkeys(replacement.evidence_ids + groups["sluice"].evidence_ids))
            return {"name": terminal, "arguments": dict(
                decision_context_sha256=protocol["decision_context_sha256"], base_revision_sha256=protocol["base_revision_sha256"],
                decision="retain" if self.decline else "merge",
                expected_group_sha256=[{"group_key": g.key, "expected_group_sha256": digest(g.model_dump(mode="json"))}
                    for g in before.groups if g.key in {"relief", "sluice"}],
                expected_pair_decisions_sha256=digest(before.model_dump(mode="json")["pair_decisions"]),
                expected_research_notes_sha256=digest(before.research_notes),
                survivor_group_key=None if self.decline else "relief",
                replacement_group=None if self.decline else replacement.model_dump(mode="json"),
                entry_routes=[] if self.decline else [dict(group_key="relief", route_key="shared-main", successor_route_key="shared-main"),
                    dict(group_key="sluice", route_key="shared-main", successor_route_key="shared-repair")],
                pair_decisions_or_null=None, research_notes_or_null=None, question_updates=[],
                reason="Relief and rebuilding remain independently meaningful." if self.decline else "The original directly continues the relief account into repair.",
                evidence_ids=quest.field_evidence["description"])}
        if terminal == "submit_guide_selection" and protocol:
            self.calls.append(terminal)
            return {"name": terminal, "arguments": dict(decision_context_sha256=protocol["decision_context_sha256"],
                base_revision_sha256=protocol["base_revision_sha256"], question_updates=[],
                coverage_updates=protocol["affected_coverage"], reconsideration_requests=[])}
        return super().response(prompt)


def correction_request(tmp_path, monkeypatch, parent, template, *, decline=False):
    """Create one fully bound V3 request from the real cold-loaded parent."""
    import time
    from copy import deepcopy
    from hashlib import sha256
    from types import SimpleNamespace

    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV3
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_stories import story_family_id
    from pipeline.research.guide_story_reconciliation import GROUP_FIELDS
    from pipeline.research.runtime import canonical_bytes, digest

    loaded = load_parent_inputs(parent.directory, "zone-grove", seed_root=tmp_path / "parent-seed")
    ledger = read_json(parent.ledger.path)
    snapshot = loaded.correction_snapshot("entries", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"])
    runner = ReconciliationRunner(loaded, decline=decline)
    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    config = deepcopy(read_json(parent.directory / "run-manifest.json")["frozen"]["configuration"])
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable, model=settings.model,
        reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        max_input_tokens=config["max_input_tokens"], max_output_tokens=config["max_output_tokens"],
        input_counter=CodexTokenEstimate(settings.model))
    child = tmp_path / "research-codex-group-reconciliation"
    allowed = {(key, field) for key in ("relief", "sluice") for field in GROUP_FIELDS}
    allowed |= {("zone-grove", field) for field in ("pair_decisions", "research_notes")}
    retired = next(g for g in loaded.entries.story_decisions.groups if g.key == "sluice")
    quest = next(q for q in loaded.entries.quests if q.key == retired.identity_anchor_quest_key)
    retired_route = story_family_id("zone-grove", quest) + "-shared-main"
    allowed.add((retired_route, "map_resolutions"))
    affected = sorted({key for key, _ in allowed})
    evidence = quest.field_evidence["description"]
    authorization = tmp_path / "authorization"

    def authorize(name, value):
        return save_binding(authorization, name, value, pretty=name == "authoring-approval.json").model_copy(update={"root_id": "authorization"})

    justification = template.justification.model_copy(update={"target_keys": tuple(affected),
        "original_evidence_ids": tuple(evidence), "original_artifacts": (next(r for r in loaded.artifact_roles if r.role == "story_decisions").artifacts[0],),
        "explanation": "The actual original directly hands relief helpers into the repair account; reconsider independent groups without a required outcome."})
    adjudication = template.adjudication.model_copy(update={"target_keys": tuple(affected),
        "justification_sha256": digest(justification.model_dump(mode="json")), "parent_manifest_raw_sha256": loaded.parent_manifest.raw_sha256,
        "page_id": loaded.page_id, "page_sha256": snapshot.page_sha256,
        "source_bindings_sha256": digest(snapshot.sources.model_dump(mode="json")), "original_evidence_ids": tuple(evidence)})
    approval = authorize("authoring-approval.json", {"approved_plan_sha256": digest("fictional-test-only-approved-merge-mode"),
        "user_instruction": "Implement the bounded reconciliation and preserve other content.",
        "interpretation": "A native owner can merge or retain; only obsolete scoped cards may be removed."})
    retired_card = next(c for c in loaded.selection.story_invitations if c.story_family_id == story_family_id("zone-grove", quest))
    raw = template.model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v3", parent_run_id=loaded.parent_run_id,
        correction_root_run_id=loaded.parent_run_id, parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        root_manifest=loaded.parent_manifest.model_dump(mode="json"), page_id=loaded.page_id, depiction_key=loaded.depiction_key,
        parent_page_sha256=snapshot.page_sha256, kind="story_group_reconciliation", affected_keys=affected,
        allowed_mutations=[dict(target_key=k, field_name=f) for k,f in sorted(allowed)],
        preserved_records=[dict(target_key=k, field_name=f, canonical_sha256=v)
            for (k,f),v in sorted(snapshot.record_hashes.items()) if (k,f) not in allowed],
        question_revisions=dict(snapshot.question_revisions), inputs=[r.model_dump(mode="json") for r in snapshot.inputs],
        sources=snapshot.sources.model_dump(mode="json"), decision_context=snapshot.decision_context.model_dump(mode="json"),
        justification=justification.model_dump(mode="json"), adjudication=adjudication.model_dump(mode="json"),
        justification_artifact=authorize("justification.json", justification.model_dump(mode="json")).model_dump(mode="json"),
        adjudication_artifact=authorize("adjudication.json", adjudication.model_dump(mode="json")).model_dump(mode="json"),
        authoring_approval=approval.model_dump(mode="json"),
        authoring_policy=dict(prior_draft_sha256=digest(loaded.protected_authoring.raw_draft.model_dump(mode="json")),
            parent_selection_sha256=digest(loaded.selection.model_dump(mode="json")), owner="entries",
            authoring_approval_raw_sha256=approval.raw_sha256, card_permissions=[dict(owner_key="sluice", collection="story_invitations",
                actions=["removed"], existing_card_ids=[retired_card.id])]),
        execution=dict(child_run_id=child.name, output_path=str(child.resolve()), campaign_id=ledger["campaign_id"],
            campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"], configuration=config,
            profile=execution_profile(client).model_dump(mode="json"), absolute_deadline_unix=time.time()+120))
    request = GuideCorrectionRequestV3.model_validate_json(canonical_bytes(raw))
    # New ordinary claims share the finite original pair allocation. Build the
    # fixture's successor from the actual remainder, just like the live service.
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation

    allocation = shared_original_correction_allocation(loaded.owner_inputs, request, parent.ledger.path)
    raw["execution"]["configuration"].update(allocation["remaining"])
    request = GuideCorrectionRequestV3.model_validate_json(canonical_bytes(raw))
    path = authorization / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    # The ordinary outer route names the campaign file by its ID.
    campaign = tmp_path / "campaigns"
    campaign.mkdir()
    campaign_path = campaign / (ledger["campaign_id"] + ".json")
    campaign_path.write_bytes(parent.ledger.path.read_bytes())
    return SimpleNamespace(parent=parent, loaded=loaded, snapshot=snapshot, request=request, path=path, child=child,
        settings=settings, runner=runner, campaign=campaign, retired_card=retired_card, retired_route=retired_route)
