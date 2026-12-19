"""Known writer policies retain exact requests and reopen through the native adapter.

The external process seam is synthetic; no model calls or provider spend occurs.
"""
import json

import pytest
from test_codex_research_client import Runner, _client
from test_guide_caption import saved_rows
from test_guide_descriptive import basis_inputs
from test_place_research import place_assessment, place_proposal

from pipeline.research.guide_aag_caption import (
    AAG_DRAFT_INSTRUCTION_V4,
    AAG_DRAFT_INSTRUCTION_V5,
    AAG_DRAFT_POLICY_VERSION_V4,
    AAG_DRAFT_POLICY_VERSION_V5,
    aag_caption_packet,
    aag_caption_policy_sha256,
    authenticate_aag_caption,
    decode_aag_caption,
    draft_aag_caption,
    validate_aag_caption,
)
from pipeline.research.guide_aag_contracts import build_aag_writer_brief
from pipeline.research.guide_aag_research import research_aag_package
from pipeline.research.guide_caption import CaptionResult
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.runtime import atomic_json, digest
from pipeline.research.stage import ResearchConfiguration, _prepare


class ProfileRunner(Runner):
    def __call__(self, arguments, **kwargs):
        if "exec" in arguments:
            prompt = json.loads(kwargs["input"])
            packet = json.loads(prompt["conversation"][0]["content"])
            actions = {row["name"] for row in prompt["enabled_actions"]}
            if "submit_place_research_check" in actions:
                name, result = "submit_place_research_check", place_assessment(packet)
            elif "submit_place_research" in actions:
                deliveries = [json.loads(row["output"]) for row in prompt["conversation"]
                    if row.get("type") == "function_call_output"]
                reads = [value for value in deliveries if "units" in value]
                if reads:
                    name, result = "submit_place_research", place_proposal(packet_original_records(reads[-1]))
                else:
                    name, result = "read_source", {"document_id": packet["primary_documents"][0]["document_id"],
                        "selection": None, "start": 0, "max_chars": 6000}
            else:
                name = "submit_guide_caption"
                result = CaptionResult(page_id=packet["page_id"], assignment_sha256=packet["assignment_sha256"],
                    text="Ancient trees shelter a green woodland tended by patient keepers.",
                    evidence_ids=list(packet_original_records(packet)), lore_links=[], writer_gaps=[],
                    private_rationale="The ancient trees and their care form the picture.").model_dump(mode="json")
            self.action = {"name": name, "arguments": result}
        return super().__call__(arguments, **kwargs)


def native_run(tmp_path, monkeypatch, *, profile=None):
    source = tmp_path / "source"
    source.mkdir()
    rows = saved_rows()
    (source / "source_snapshots.json").write_text(json.dumps(rows), encoding="utf-8")
    fields = ("entity_id", "entity_type", "source_id", "url", "name")
    (source / "source_manifest.json").write_text(json.dumps([{k: row[k] for k in fields} for row in rows]), encoding="utf-8")
    home = tmp_path / "client"
    home.mkdir()
    client, ledger, runner = _client(home, monkeypatch, ProfileRunner())
    run = _prepare(source, tmp_path / "run", client, ledger, "writer-profile-test",
        ResearchConfiguration(publication_format="guide-v2", author_variant="separate",
            codex_run_max_calls=20, codex_run_max_tokens=100000), False,
        section_scope="at-a-glance", section_page_id="zone-grove")
    if profile is None:
        run.manifest["frozen"].pop("aag_writer_profile", None)
    else:
        run.manifest["frozen"]["aag_writer_profile"] = profile
    run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
    atomic_json(run.directory / "run-manifest.json", run.manifest)
    return run, runner


@pytest.mark.parametrize("profile,semantic,instruction", [
    (None, 4, AAG_DRAFT_INSTRUCTION_V4),
    (AAG_DRAFT_POLICY_VERSION_V5, 5, AAG_DRAFT_INSTRUCTION_V5),
], ids=["legacy-default", "portrait-v2"])
def test_known_writer_profile_uses_real_native_adapter_and_cold_authentication(tmp_path, monkeypatch,
        profile, semantic, instruction):
    run, runner = native_run(tmp_path, monkeypatch, profile=profile)
    try:
        basis, originals = basis_inputs(run.library)
        package = research_aag_package(run, basis, accepted_originals=originals,
            seed_sha256="a" * 64, max_turns=4, semantic_version=4)
        brief = build_aag_writer_brief(package, library=run.library)
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        assert caption.schema_version == "prepared_aag_caption.v4"
        assert caption.policy_sha256 == aag_caption_policy_sha256(semantic)
        prompt = runner.dispatches[-1]["prompt"]
        packet = json.loads(prompt["conversation"][0]["content"])
        assert packet == aag_caption_packet(brief, semantic_version=semantic)
        assert packet["caption_policy"] == (AAG_DRAFT_POLICY_VERSION_V5 if semantic == 5 else AAG_DRAFT_POLICY_VERSION_V4)
        assert instruction.replace("{place}", brief.page_name) in runner.dispatches[-1]["instructions"]
        before = len(runner.dispatches)
        assert draft_aag_caption(run, package=package, brief=brief, max_turns=1) == caption
        assert len(runner.dispatches) == before
        # Cold reconstruction uses the recorded policy SHA, not the v4 class or a new default.
        reopened = decode_aag_caption(json.loads(caption.model_dump_json()))
        root = _Root(run.run_id, run.directory)
        authenticate_aag_caption(reopened, root=root, library=run.library)
        validate_aag_caption(reopened, library=run.library)
        assert reopened.model_dump_json() == caption.model_dump_json()
        assert len(runner.dispatches) == before
        changed = reopened.model_copy(update={"policy_sha256": "f" * 64})
        with pytest.raises(ValueError, match="unknown or incompatible writer policy"):
            validate_aag_caption(changed, library=run.library)
    finally:
        run.sources.close()


def test_previous_writer_hashes_are_exact_and_old_packets_keep_default_profiles():
    from test_guide_aag_descriptive import aag_inputs
    from test_guide_aag_editorial_text import editorial_inputs
    from test_guide_aag_place_editorial import place_component

    from pipeline.research.library import SourceLibrary

    hashes = {2: "b77aeff745b696681a21254076d8c9ed83620bf207bcbf72f2ca5f3df9cce0f1",
        3: "ac96fd57dd7750766d037b44ac5db0deb972837b55dab401073bdefff3361a79",
        4: "29aff4595a6b62f21c52e0c8d04dd30ba4e0ec59daa2b18c07341189ea47a3e6"}
    assert {v: aag_caption_policy_sha256(v) for v in hashes} == hashes
    _, _, old2 = aag_inputs()
    _, _, old3 = editorial_inputs()
    _, old4 = place_component(SourceLibrary(saved_rows()))
    for semantic, brief in ((2, old2), (3, old3), (4, old4)):
        assert aag_caption_packet(brief) == aag_caption_packet(brief, semantic_version=semantic)
    for brief in (old2, old3):
        with pytest.raises(ValueError, match="incompatible writer policy"):
            aag_caption_packet(brief, semantic_version=5)


def test_unknown_frozen_writer_profile_fails_before_dispatch(tmp_path, monkeypatch):
    run, runner = native_run(tmp_path, monkeypatch, profile="aag_place_writer.unknown")
    try:
        from test_guide_aag_place_editorial import place_component
        package, brief = place_component(run.library)
        with pytest.raises(ValueError, match="Unknown frozen AAG writer profile"):
            draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        assert not runner.dispatches
    finally:
        run.sources.close()
