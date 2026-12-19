"""The existing whole-guide source call receives typed AAG pixels, never body authority."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_codex_research_client import Runner, _client
from test_guide_aag_composition import descriptive_composition
from test_guide_review import reader_answer, source_answer

from pipeline.research.guide_authoring import BoundAuthorProse
from pipeline.research.guide_review import (
    GuideSourceReview,
    _validate_supported_originals,
    build_aag_visual_source_context,
    review_guide,
    validate_aag_whole_source_delivery,
)
from pipeline.research.runtime import RunState
from pipeline.research.stage import ResearchConfiguration, _Run
from pipeline.research.visual_evidence import IMAGE_INPUT_PROFILE


def _fixture(tmp_path, monkeypatch):
    f, brief, caption, value, prepared = descriptive_composition(tmp_path, monkeypatch, v3_visual=True)
    bound = BoundAuthorProse.model_validate_json((f.run.directory / value.bound_prose.path).read_bytes())
    return f, brief, caption, value, prepared, bound


def _source_answer(packet, text_id):
    result = source_answer(packet, text_id)
    visual_id = packet["visual_observations"][0]["id"]
    result["fields"] = [{"field_paths": [row["field_path"]], "verdict": "supported",
        "evidence_ids": [visual_id if row["field_path"] == "/at_a_glance/text" else text_id],
        "reason": "The exact supplied pixels or original support this field."} for row in packet["authored_fields"]]
    return result


def test_whole_visual_source_runs_real_phase_with_native_image_receipt(tmp_path, monkeypatch):
    import json

    f, _, caption, authoring, prepared, bound = _fixture(tmp_path, monkeypatch)
    run = f.run
    text_id = next(iter(f.owner.source_records))
    class WholeRunner(Runner):
        def __call__(self, arguments, **kwargs):
            if "exec" in arguments:
                prompt = json.loads(kwargs["input"])
                packet = json.loads(prompt["conversation"][0]["content"])
                source = "authored_fields" in packet
                self.action = {"name": "submit_guide_source_review" if source else "submit_guide_reader_review",
                    "arguments": _source_answer(packet, text_id) if source else reader_answer(packet["dimensions"])}
                if source:
                    assert "-i" in arguments and Path(arguments[arguments.index("-i") + 1]).is_file()
                else:
                    assert "-i" not in arguments and "image_assets" not in packet
            return super().__call__(arguments, **kwargs)

    client_home = tmp_path / "whole-client"
    client_home.mkdir()
    native, ledger, runner = _client(client_home, monkeypatch, WholeRunner(), image_input_profile=IMAGE_INPUT_PROFILE)
    ledger.attach_run(run.run_id, max_calls=20, max_tokens=100000)
    run = _Run(run.directory, native, ledger, run.run_id,
        ResearchConfiguration(publication_format="guide-v2", editorial_input_target=40000),
        run.library, None, run.manifest,
        RunState(tmp_path / "whole-runtime", {"test": "whole-image-review"},
            {f"{prepared.page.zone_id}-review": 10}, deadline_seconds=120))
    run.integrity_current = lambda: True  # The existing archive fixture already seals its producers.
    result = review_guide(run, prepared_draft=prepared, selection=f.base.f.selection,
        prepared_plan=f.base.f.plan, basis=f.base.f.basis, bound_prose=bound,
        plan_proposal=f.base.f.proposal, entries=f.owner.entries, selection_proposal=f.owner.selection_proposal,
        aag_caption=caption, max_turns=1, source_tools=False, phase_prefix="whole-image-proof")
    assert result.passed and len(runner.dispatches) == 7
    context = runner.dispatches[0]["prompt"]
    packet = json.loads(context["conversation"][0]["content"])
    assert packet["aag_visual_review"]["source_context"]["public_caption"]["text"] == caption.result.text
    assert caption.result.evidence_ids[0] not in result.offered_evidence_ids
    source_operation = f"{prepared.page.zone_id}-whole-image-proof-source-1"
    validate_aag_whole_source_delivery(packet["aag_visual_review"], run.directory, source_operation)
    # Reproduce the catalog's private review context from the actual composed
    # component, rather than treating the model's supplied marker as authority.
    from pipeline.addon.guide_catalog import _checked_source_context
    from pipeline.research.guide_authoring_artifacts import artifact_roots
    from pipeline.research.guide_review import guide_review_views

    loaded = SimpleNamespace(review_packet=packet, basis=f.base.f.basis, library=run.library,
        owner_inputs=f.owner, selection_proposal=f.owner.selection_proposal, selection=f.base.f.selection,
        entries=f.owner.entries, authoring_artifacts=authoring, artifact_roots=artifact_roots(f.run, f.owner),
        protected_authoring=SimpleNamespace(bound_prose=bound, prepared_plan=f.base.f.plan,
            plan_proposal=f.base.f.proposal))
    assert _checked_source_context(loaded, prepared, guide_review_views(prepared.page)) == packet["aag_visual_review"]

    import shutil

    from pipeline.research.archive_read_context import (
        ArchiveInputRoot,
        ArchiveRootMapping,
        collect_archive_reads,
        verify_archive_read_context,
    )
    scratch = tmp_path / "catalog-read-scratch"
    with collect_archive_reads(prepared.page.zone_id, [ArchiveInputRoot("source", run.directory)],
            scratch_root=scratch) as inventory:
        validate_aag_whole_source_delivery(packet["aag_visual_review"], run.directory, source_operation)
    files = inventory.files[run.directory.resolve()]
    assert any("input-images/" in key for key in files)
    package = tmp_path / "copied-review"
    for relative in files:
        destination = package / "source" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(run.directory / relative, destination)
    mapping = ArchiveRootMapping(prepared.page.zone_id, "source", run.directory, "source", files)
    original = run.directory
    original.rename(original.with_name(original.name + "-unavailable"))
    archive = verify_archive_read_context(package, (mapping,))
    with archive.reading(prepared.page.zone_id, scratch_root=scratch):
        validate_aag_whole_source_delivery(packet["aag_visual_review"], original, source_operation)


def test_typed_whole_review_rejects_body_borrowing_and_changed_caption(tmp_path, monkeypatch):
    f, _, caption, _, prepared, bound = _fixture(tmp_path, monkeypatch)
    context, originals = build_aag_visual_source_context(caption=caption, bound=bound,
        prepared=prepared, basis=f.base.f.basis, library=f.run.library)
    packet = {"authored_fields": [{"field_path": "/at_a_glance/text"}],
        "visual_observations": context["source_context"]["visual_observations"],
        "projections": [{"key": key} for key in context["projection_keys"]]}
    result = GuideSourceReview.model_validate(_source_answer(packet, next(iter(originals))))
    _validate_supported_originals(result, f.run.library, set(originals), aag_visual_review=context)
    bad = result.model_copy(deep=True)
    bad.fields[0].field_paths.append("/history_sections/0/body/text")
    with pytest.raises(ValueError, match="cannot authorize body"):
        _validate_supported_originals(bad, f.run.library, set(originals), aag_visual_review=context)
    changed = prepared.model_copy(deep=True)
    changed.page.at_a_glance.text += " An invented extension."
    with pytest.raises(ValueError, match="exact bound"):
        build_aag_visual_source_context(caption=caption, bound=bound, prepared=changed,
            basis=f.base.f.basis, library=f.run.library)


def test_whole_context_cannot_authorize_unselected_private_observation(tmp_path, monkeypatch):
    from pipeline.research import guide_aag_review

    f, _, caption, _, prepared, bound = _fixture(tmp_path, monkeypatch)
    original_builder = guide_aag_review.source_review_packet
    private_id = "private-unselected-view"
    def richer_private_packet(**kwargs):
        source = original_builder(**kwargs)
        private = {**source["visual_observations"][0], "id": private_id,
            "text": "An unselected private observation."}
        source["visual_observations"] = [*source["visual_observations"], private]
        return source
    monkeypatch.setattr(guide_aag_review, "source_review_packet", richer_private_packet)
    context, originals = build_aag_visual_source_context(caption=caption, bound=bound,
        prepared=prepared, basis=f.base.f.basis, library=f.run.library)
    assert {row["id"] for row in context["source_context"]["visual_observations"]} == {caption.result.evidence_ids[0]}
    result = GuideSourceReview.model_validate({"disposition": "pass",
        "fields": [{"field_paths": ["/at_a_glance/text"], "verdict": "supported", "evidence_ids": [private_id],
            "reason": "Attempt to borrow private proof."}], "projections": [],
        "required_entries_reviewed": True, "findings": [], "open_questions": [], "notes": []})
    with pytest.raises(ValueError, match="not delivered"):
        _validate_supported_originals(result, f.run.library, set(originals), aag_visual_review=context)
