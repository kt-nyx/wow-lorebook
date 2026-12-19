"""Selective guide orchestration with real local-native component producers.

Only prequalified source-owner persistence is isolated: the source fixture has
no initial discovery producer chain. Planning, caption/body ownership, native
delivery, composition, saved projections, authoring qualification and reviews
use their actual production implementations.
"""
from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_codex_research_client import Runner
from test_guide_authoring import draft_for, plain_page
from test_guide_caption import result_for, saved_rows
from test_guide_descriptive import assessment_for, basis_inputs, proposal_for
from test_guide_public_selection_io import NativePublicRunner, owner_for
from test_guide_review import reader_answer, source_answer

from pipeline.ai import codex_research_client as codex
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_authoring_artifacts import current_progress
from pipeline.research.guide_caption import CAPTION_FIELD, CaptionAssignment
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_workflow import compose_guide
from pipeline.research.stage import ResearchConfiguration, _prepare


class QualityRunner(NativePublicRunner):
    def __init__(self, *, revision_field=None, missing_caption=False, retrieve_caption=False,
                 hostile_body_revision=False):
        super().__init__()
        self.revision_field, self.missing_caption = revision_field, missing_caption
        self.terminals, self.packets = [], []
        self.caption_calls = self.body_calls = self.source_reviews = 0
        self.retrieve_caption = retrieve_caption
        self.hostile_body_revision = hostile_body_revision

    def __call__(self, arguments, **kwargs):
        if "exec" not in arguments:
            return Runner.__call__(self, arguments, **kwargs)
        prompt = json.loads(kwargs["input"])
        packet = json.loads(prompt["conversation"][0]["content"])
        terminal = prompt["enabled_actions"][-1]["name"]
        self.terminals.append(terminal)
        self.packets.append(deepcopy(packet))
        if terminal in {"submit_public_selection", "submit_public_selection_check"}:
            return super().__call__(arguments, **kwargs)
        originals = packet_original_records(packet)
        eid = next(iter(originals)) if originals else None
        if terminal == "submit_guide_plan":
            payload = {"schema_version": "guide_plan_proposal.v2", "main_story": "Continuing care defines the woodland.",
                "chapters": [{"id": "old-tending", "purpose": "Explain the continuing institution.",
                    "developments": ["The keepers' work maintains the woodland."], "introductions": [],
                    "account_keys": packet["required_chapter_account_keys"], "transition_to_next": None, "evidence_ids": [eid]}],
                "question_dependencies": [], "source_gap_requests": []}
        elif terminal == "submit_caption_observations":
            payload = proposal_for(packet).model_dump(mode="json")
        elif terminal == "submit_caption_observation_check":
            payload = assessment_for(packet).model_dump(mode="json")
        elif terminal == "submit_guide_caption":
            self.caption_calls += 1
            assignment_packet = dict(packet)
            if "guard_context" in packet:
                assignment_packet.update(packet["guard_context"])
                assignment_packet.setdefault("entry_situation", packet["guard_context"]["checked_opening"]["local_situation"])
            assignment = CaptionAssignment.model_validate({key: assignment_packet[key] for key in CaptionAssignment.model_fields})
            changes = {}
            if self.missing_caption:
                changes = {"text": None, "evidence_ids": [], "writer_gaps": [{"key": "essential-description",
                    "field_path": CAPTION_FIELD, "explanation": "An essential descriptive original is missing.",
                    "material": True, "evidence_ids": []}]}
            elif self.caption_calls > 1:
                changes = {"text": "Ancient trees and the keepers who tend them give the Grove its settled woodland character."}
            payload = result_for(assignment, assignment_sha256=packet["assignment_sha256"], **changes).model_dump(mode="json")
        elif terminal == "submit_guide_body":
            self.body_calls += 1
            if "prior_manuscript" in packet:
                payload = deepcopy(packet["prior_manuscript"])
                payload["schema_version"] = "guide_body_draft.v1"
                payload["page"]["currently"]["text"] = "The keepers continue caring for the Grove's ancient trees."
                if self.hostile_body_revision and self.body_calls == 2:
                    payload["page"]["history_sections"][0]["body"]["text"] = "An unauthorized rewrite of untouched history."
            else:
                page = plain_page()
                page.zone_id, page.name, page.wiki_url = "zone-grove", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"
                page.landmarks, page.story_invitations = [], []
                page.history_sections = page.history_sections[:1]
                page.history_sections[0].id = "old-tending"
                page.history_sections[0].heading = "The Old Tending"
                page.history_sections[0].body.text = "The keepers have long tended the Grove's ancient trees."
                page.currently.text = "Keepers remain among the Grove's ancient trees."
                payload = draft_for(page, eid).model_dump(mode="json")
                payload["page"].pop("at_a_glance")
                payload["field_evidence"] = [row for row in payload["field_evidence"] if row["field_path"] != CAPTION_FIELD]
                payload["schema_version"] = "guide_body_draft.v1"
        elif terminal == "submit_guide_source_review":
            self.source_reviews += 1
            payload = source_answer(packet, eid)
            if self.source_reviews == 1 and self.revision_field:
                payload["disposition"] = "revise"
                payload["fields"][0]["verdict"] = "revise"
                payload["findings"] = [{"key": "clearer-place-description", "code": "section-purpose", "severity": "material",
                    "evidence_ids": [eid], "targets": [{"kind": "page", "key": "zone-grove", "field_or_null": self.revision_field}],
                    "explanation": "The existing paragraph needs a clearer expression of its supported meaning.",
                    "requested_action": "retrieve" if self.retrieve_caption else "rewrite",
                    "next_question_or_null": "Check the descriptive original's scope." if self.retrieve_caption else None}]
        elif terminal == "submit_guide_prose_sources":
            payload = {"dispositions": [{"request_key": packet["retrieve_requests"][0]["request_key"],
                "status": "resolved", "evidence_ids": [eid], "note": "The delivered original supports the descriptive scope."}]}
        elif terminal == "submit_guide_reader_review":
            payload = reader_answer(packet["dimensions"])
        else:
            raise AssertionError("Unexpected quality terminal: " + terminal)
        self.action = {"name": terminal, "arguments": payload}
        return Runner.__call__(self, arguments, **kwargs)


def quality_case(tmp_path, monkeypatch, *, revision_field=None, missing_caption=False, retrieve_caption=False,
                 hostile_body_revision=False):
    source = tmp_path / "source"
    source.mkdir()
    rows = saved_rows()
    (source / "source_snapshots.json").write_text(json.dumps(rows), encoding="utf-8")
    (source / "source_manifest.json").write_text(json.dumps([{key: row[key]
        for key in ("entity_id", "entity_type", "source_id", "url", "name")} for row in rows]), encoding="utf-8")
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"native quality workflow fixture")
    monkeypatch.setattr(codex, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    runner = QualityRunner(revision_field=revision_field, missing_caption=missing_caption,
        retrieve_caption=retrieve_caption, hostile_body_revision=hostile_body_revision)
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "quality-workflow", max_calls=100, max_tokens=3000000)
    client = codex.CodexResearchClient(ledger, executable=executable, runner=runner, input_counter=lambda _: 100)
    config = ResearchConfiguration(publication_format="guide-v2", author_variant="separate", writer_turns=8,
        review_turns=20, guide_revision_limit=1, codex_run_max_calls=100, codex_run_max_tokens=3000000)
    run = _prepare(source, tmp_path / "run", client, ledger, "native-quality-workflow", config, False,
        quality_contract="guide_quality.v1")
    basis, _ = basis_inputs(run.library)
    owner = owner_for(basis, run.library)
    run.save("editorial/zone-grove/guide-selection.json", owner.selection.model_dump(mode="json"))
    persisted = []

    def source_persistence_seam(current_run, current_owner, **kwargs):
        current_owner.validate()
        persisted.append(kwargs)
        path = "editorial/zone-grove/unit-prequalified-source-owner-state.json"
        current_run.save(path, {"unit_fixture": "initial discovery producers prequalified",
            "owner_snapshot_sha256": current_owner.snapshot_sha256})
        return path

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", source_persistence_seam)
    extras = {"candidate_inventory": basis.inventory.model_dump(mode="json"),
        "selection_proposal": owner.selection_proposal.model_dump(mode="json"), "child_type_evidence_ids": [],
        "independent_cast": None, "story_decisions": None, "qualified_story_cards": [], "map_resolutions": {}}
    result = compose_guide(run, basis, owner.selection, depiction_key=basis.inventory.depiction_key,
        extra_packet=extras, owner_inputs=owner)
    return run, runner, owner, result, persisted


def test_new_quality_workflow_composes_and_reviews_actual_independent_components(tmp_path, monkeypatch):
    run, runner, _, result, persisted = quality_case(tmp_path, monkeypatch)
    try:
        assert result["status"] == "preview_ready", result
        assert result["complete"] and not result["human_approval"] and not result["blockers"]
        assert runner.caption_calls == runner.body_calls == runner.source_reviews == 1
        caption_packet = runner.packets[runner.terminals.index("submit_guide_caption")]
        assert caption_packet["caption_packet_view"]["schema_version"] == "caption_description_first.v1"
        assert caption_packet["guard_context"]["checked_opening"]
        assert runner.terminals.count("submit_guide_reader_review") == 6
        assert "submit_guide_draft" not in runner.terminals
        producer = json.loads((run.directory / "editorial/zone-grove/guide-composition-0.json").read_text(encoding="utf-8"))
        assert producer["field_owners"][CAPTION_FIELD] == "caption"
        assert producer["caption_producer"]["operation_id"] != producer["body_producer"]["operation_id"]
        assert persisted and current_progress(run, "zone-grove").saved_outputs
    finally:
        run.sources.close()


@pytest.mark.parametrize("field", [CAPTION_FIELD, "/currently/text"])
def test_review_revises_only_owning_component_and_reuses_the_other_native_producer(tmp_path, monkeypatch, field):
    run, runner, _, result, _ = quality_case(tmp_path, monkeypatch, revision_field=field)
    try:
        assert result["status"] == "preview_ready", result
        assert runner.caption_calls == (2 if field == CAPTION_FIELD else 1)
        assert all(packet["caption_packet_view"]["schema_version"] == "caption_description_first.v1"
            for terminal, packet in zip(runner.terminals, runner.packets, strict=True) if terminal == "submit_guide_caption")
        assert runner.body_calls == (1 if field == CAPTION_FIELD else 2)
        original = json.loads((run.directory / "editorial/zone-grove/guide-composition-0.json").read_text(encoding="utf-8"))
        revised = json.loads((run.directory / "editorial/zone-grove/guide-composition-1.json").read_text(encoding="utf-8"))
        kept, changed = ("body_producer", "caption_producer") if field == CAPTION_FIELD else ("caption_producer", "body_producer")
        assert original[kept] == revised[kept] and original[changed] != revised[changed]
        assert len(current_progress(run, "zone-grove").saved_outputs) == 2
    finally:
        run.sources.close()


def test_missing_caption_keeps_partial_body_without_synthesizing_a_complete_guide(tmp_path, monkeypatch):
    run, runner, _, result, _ = quality_case(tmp_path, monkeypatch, missing_caption=True)
    try:
        assert result["status"] == "incomplete" and not result["complete"]
        assert runner.caption_calls == runner.body_calls == 1
        assert not runner.source_reviews and "submit_guide_reader_review" not in runner.terminals
        assert (run.directory / result["partial_body"]).exists()
        assert not (run.directory / "editorial/zone-grove/guide-composition-0.json").exists()
        assert not current_progress(run, "zone-grove").saved_outputs
        assert any("essential descriptive" in blocker.lower() for blocker in result["blockers"])
    finally:
        run.sources.close()


def test_caption_retrieval_requalifies_description_and_preserves_unaffected_body(tmp_path, monkeypatch):
    run, runner, _, result, _ = quality_case(tmp_path, monkeypatch,
        revision_field=CAPTION_FIELD, retrieve_caption=True)
    try:
        assert result["status"] == "preview_ready", result
        assert runner.body_calls == 1 and runner.caption_calls == 2
        assert runner.terminals.count("submit_caption_observations") == 2
        assert runner.terminals.count("submit_caption_observation_check") == 2
        assert runner.terminals.count("submit_guide_prose_sources") == 1
        corrections = [packet for packet in runner.packets if "correction_request" in packet]
        assert len(corrections) == 2
        assert all(packet["correction_request"]["field_path"] == CAPTION_FIELD for packet in corrections)
        assert all(packet_original_records(packet) for packet in corrections)
        assignment = json.loads((run.directory / "editorial/zone-grove/guide-caption-assignment-1.json").read_text(encoding="utf-8"))
        assert assignment.get("revision_guidance") is None  # Rebuilt from checked source meanings.
        before = json.loads((run.directory / "editorial/zone-grove/guide-composition-0.json").read_text(encoding="utf-8"))
        after = json.loads((run.directory / "editorial/zone-grove/guide-composition-1.json").read_text(encoding="utf-8"))
        assert before["body_producer"] == after["body_producer"]
    finally:
        run.sources.close()


def test_unauthorized_body_revision_is_rejected_inside_phase_then_corrected(tmp_path, monkeypatch):
    run, runner, _, result, _ = quality_case(tmp_path, monkeypatch,
        revision_field="/currently/text", hostile_body_revision=True)
    try:
        assert result["status"] == "preview_ready", result
        assert runner.body_calls == 3 and runner.caption_calls == 1
        initial = json.loads((run.directory / "guides/zone-grove/revision-0/page.json").read_text(encoding="utf-8"))
        revised = json.loads((run.directory / "guides/zone-grove/revision-1/page.json").read_text(encoding="utf-8"))
        assert initial["history_sections"] == revised["history_sections"]
        assert initial["currently"] != revised["currently"]
        native = json.loads((run.directory / "editorial/zone-grove/guide-body-1.json").read_text(encoding="utf-8"))
        assert any("invalid_request" in row.get("output", "") for row in native["history"])
    finally:
        run.sources.close()


def test_retained_quality_plan_reuses_its_public_selection_without_new_native_decisions(tmp_path, monkeypatch):
    import pipeline.research.guide_owner_inputs as owners

    captured = []
    original = owners.verified_current_planning_inputs

    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        captured.append(result)
        return result

    monkeypatch.setattr(owners, "verified_current_planning_inputs", capture)
    run, runner, _, result, _ = quality_case(tmp_path, monkeypatch)
    try:
        assert result["status"] == "preview_ready", result
        planning = captured[0]
        owner, basis = planning.owner_inputs, planning.owner_inputs.basis
        before = list(runner.terminals)
        extras = {"candidate_inventory": basis.inventory.model_dump(mode="json"),
            "selection_proposal": owner.selection_proposal.model_dump(mode="json"), "child_type_evidence_ids": [],
            "independent_cast": None, "story_decisions": None, "qualified_story_cards": [], "map_resolutions": {}}
        replay = compose_guide(run, basis, owner.selection, depiction_key=basis.inventory.depiction_key,
            extra_packet=extras, owner_inputs=owner, planning_inputs=planning)
        assert replay["status"] == "preview_ready", replay
        assert runner.terminals == before
    finally:
        run.sources.close()
