"""Fresh/retained composition reaches the same actual writer constructor."""
from types import SimpleNamespace

import pytest
from test_guide_authoring_owner_binding import qualified_arguments
from test_guide_writer_context import plan_for

from pipeline.research.guide_authoring import AuthorDraftPayload
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_workflow import compose_guide
from pipeline.research.runtime import canonical_bytes


@pytest.mark.parametrize("retained", [False, True])
def test_verified_planning_branches_share_writer_and_preserve_current_basis(tmp_path, monkeypatch, retained):
    library, _, basis, selection, cap, extras = qualified_arguments(tmp_path)
    proposal, plan = plan_for(basis, selection, library)
    saved, operations, validated = {}, [], []

    class WriterReached(Exception):
        pass

    def validate(**context):
        validated.append(context)
        assert context["basis"] is basis and context["selection"] is selection
        assert context["library"] is library
        assert context["required_account_keys"] <= context["allowed_account_keys"]

    def reference(path):
        return SimpleNamespace(model_dump=lambda **_kwargs: {"path": path, "root_id": "unit-native"})

    planning = SimpleNamespace(proposal=proposal, plan=plan, owner_inputs=cap,
        original_records=cap.source_records, validate=validate,
        producer=reference("actual-plan.json"), prepared_plan_binding=reference("prepared-plan.json"))

    def planner(_run, **options):
        operations.append("planning")
        assert not retained
        assert options["packet"]["brief"] == basis.brief.model_dump(mode="json")
        return SimpleNamespace(payload=proposal, actual_originals=dict(cap.source_records), offered=set(cap.source_records),
            history=[{"role": "user", "content": canonical_bytes(options["packet"]).decode()}])

    def current_factory(_run, owner, phase, prepared, **options):
        assert not retained and owner is cap and prepared == plan
        assert "editorial/zone-valley/prepared-guide-plan.json" in saved
        assert options["basis"] is basis
        operations.append("authenticated-planning")
        return planning

    def persist(_run, owner, **_kwargs):
        assert owner is cap
        operations.append("persisted-planning")
        return "unit-immutable-owner-state.json"

    def phase(*args, **options):
        assert args[3] is AuthorDraftPayload
        assert options["terminal"] == "submit_guide_draft" and not options["source_tools"]
        packet = args[5]
        assert packet["brief"] == basis.brief.model_dump(mode="json")
        assert packet["independent_boundary"] == basis.boundary.model_dump(mode="json")
        assert packet["writer_context"]["current_questions"] == [q.model_dump(mode="json") for q in cap.selection_proposal.questions]
        assert not {"candidate_inventory", "story_decisions", "map_resolutions", "selection_proposal"} & packet.keys()
        assert set(cap.selection_proposal.questions[0].evidence_ids) <= packet_original_records(packet).keys()
        assert "persisted-planning" in operations
        operations.append("writing")
        raise WriterReached

    # Authentication itself has dedicated native/closure tests. Scoped mocks
    # here isolate dispatch ownership; source bytes, owner seal, full finalizer,
    # semantic assignment, link catalog and writer projection remain real.
    monkeypatch.setattr("pipeline.research.guide_workflow.plan_phase", planner)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verified_current_planning_inputs", current_factory)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", persist)
    run = SimpleNamespace(library=library, config=SimpleNamespace(editorial_input_target=40000,
        targeted_research_turns=4, guide_revision_limit=3),
        save=lambda path, value: saved.update({path: value}),
        remaining_before_phase=lambda *_args: 1, phase=phase)
    with pytest.raises(WriterReached):
        compose_guide(run, basis, selection, depiction_key="standing", extra_packet=extras,
            owner_inputs=cap, planning_inputs=planning if retained else None)
    assert operations == (["persisted-planning", "writing"] if retained else
                          ["planning", "authenticated-planning", "persisted-planning", "writing"])
    assert bool(validated) is retained
    if retained:
        assert saved["editorial/zone-valley/guide-planning-reuse.json"]["native_answer_created"] is False
        assert "editorial/zone-valley/prepared-guide-plan.json" not in saved
