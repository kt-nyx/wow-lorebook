"""The new stage owns two replacements while historical stages keep their rules."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_aag_stage import seed_for
from test_guide_caption import make_run

from pipeline.research.guide_aag_inputs import _import_correction_lineage, restore_seed_session
from pipeline.research.guide_aag_stage import (
    PLACE_AAG_STAGE_PROFILE,
    _place_correction_request,
    run_at_a_glance,
)
from pipeline.research.guide_correction_inputs import _Root
from pipeline.research.runtime import atomic_json, digest


class Value(SimpleNamespace):
    def model_dump(self, **kwargs):
        def value(item):
            if isinstance(item, Value):
                return item.model_dump()
            if isinstance(item, list):
                return [value(row) for row in item]
            if isinstance(item, dict):
                return {key: value(row) for key, row in item.items()}
            return item
        return {key: value(item) for key, item in vars(self).items()}


def stage_fixture(tmp_path, monkeypatch, *, defect=None, persistent=False):
    run = make_run(tmp_path, lambda request: pytest.fail("No native/model calls in the orchestration fixture"))
    run.manifest["frozen"]["aag_stage_profile"] = PLACE_AAG_STAGE_PROFILE
    run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
    atomic_json(run.directory / "run-manifest.json", run.manifest)
    seed = seed_for(run)
    calls = {"research": [], "writer": [], "review": []}

    def research(*args, **kwargs):
        calls["research"].append(kwargs)
        ordinal = len(calls["research"])
        failed = defect == "research" and (persistent or ordinal < 3)
        return Value(schema_version="descriptive_research_package.v4", seed_sha256=seed.seed_sha256,
            package_sha256=digest(["package", ordinal]), ready=not failed, adequate=not failed,
            origins=[Value(run_id=run.run_id)], writer_gaps=[Value(material=True,
                explanation="The regional relationship remains unsupported.")] if failed else [],
            assessment=Value(adequacy_reason="The available evidence describes isolated sites."))

    def brief(package, **kwargs):
        return Value(brief_sha256=digest(["brief", package.package_sha256]))

    def write(*args, **kwargs):
        calls["writer"].append(kwargs)
        return Value(ready=True, component_sha256=digest(["caption", len(calls["writer"])]),
            result=Value(text="Ancient trees shelter the tended woodland.", writer_gaps=[]))

    def review(*args, **kwargs):
        calls["review"].append(kwargs)
        failed = defect in {"writing", "research-review"} and (persistent or len(calls["review"]) < 3)
        research_defect = failed and defect == "research-review"
        return Value(passed=not failed, source_safe=True, status="revise" if failed else "pass",
            review_sha256=digest(["review", len(calls["review"])]),
            source_review=Value(payload=Value(gates=[], descriptive_adequacy=Value(
                state="fail" if research_defect else "pass", correction_owner="research" if research_defect else None,
                explanation="The supplied understanding does not represent the place.",
                correction="Research the missing descriptive relationship." if research_defect else None))),
            style_review=Value(payload=Value(description_focus=Value(state="pass", correction=None,
                explanation="Descriptive prose."), descriptive_impression=Value(score=3 if failed else 4,
                explanation="The words give detached details."), flow_economy=Value(score=4, explanation="Readable."))))

    monkeypatch.setattr("pipeline.research.guide_aag_research.research_aag_package", research)
    monkeypatch.setattr("pipeline.research.guide_aag_contracts.build_aag_writer_brief", brief)
    monkeypatch.setattr("pipeline.research.guide_aag_caption.draft_aag_caption", write)
    monkeypatch.setattr("pipeline.research.guide_aag_review.review_at_a_glance", review)
    return run, seed, calls


@pytest.mark.parametrize("defect,expected_research,expected_writer", [
    ("research", 3, 1), ("writing", 1, 3), ("research-review", 3, 3),
])
def test_new_stage_uses_two_owned_replacements_and_keeps_attempts(tmp_path, monkeypatch,
        defect, expected_research, expected_writer):
    run, seed, calls = stage_fixture(tmp_path, monkeypatch, defect=defect)
    try:
        result = run_at_a_glance(run, seed.basis, seed=seed)
        assert result.report["complete"]
        assert result.report["replacements_used"] == 2
        assert len(result.report["attempts"]) == 3
        assert len(calls["research"]) == expected_research
        assert len(calls["writer"]) == expected_writer
        assert all(call["semantic_version"] == 4 for call in calls["research"])
        expected_owner = "writing" if defect == "writing" else "research"
        assert result.report["replacement_owners"] == [expected_owner, expected_owner]
        for row in result.report["attempts"]:
            assert (run.directory / row["research_package"]).is_file()
        transport = json.loads((run.directory / result.report["checked_package"]).read_bytes())
        assert _import_correction_lineage(transport, _Root(run.run_id, run.directory),
            package=result.package, brief=result.brief) == (2, expected_owner)
        if defect == "writing":
            assert "previous" not in calls["writer"][0]
            assert all("previous" in call for call in calls["writer"][1:])
        else:
            assert all("previous" not in call for call in calls["writer"])
    finally:
        run.sources.close()


def test_stop_after_research_returns_initial_checkpoint_without_draft_or_repair(tmp_path, monkeypatch):
    run, seed, calls = stage_fixture(tmp_path, monkeypatch, defect="research", persistent=True)
    try:
        result = run_at_a_glance(run, seed.basis, seed=seed, stop_after_research=True)
        assert len(calls["research"]) == 1
        assert not calls["writer"] and not calls["review"]
        assert result.report["replacements_used"] == 0
        assert result.report["status"] == "source-gap"
        assert not result.report["complete"]
        transport = json.loads((run.directory / result.report["checked_package"]).read_bytes())
        assert _import_correction_lineage(transport, _Root(run.run_id, run.directory),
            package=result.package, brief=None) == (0, None)
    finally:
        run.sources.close()


def test_imported_count_prevents_third_replacement_and_survives_session_restore(tmp_path, monkeypatch):
    run, seed, calls = stage_fixture(tmp_path, monkeypatch, defect="writing", persistent=True)
    try:
        result = run_at_a_glance(run, seed.basis, seed=seed)
        assert not result.report["complete"] and result.report["preview_available"]
        assert len(calls["writer"]) == 3
        assert result.report["replacements_used"] == 2
        transport = json.loads((run.directory / result.report["checked_package"]).read_bytes())
        root = _Root(run.run_id, run.directory)
        count, owner = _import_correction_lineage(transport, root, package=result.package, brief=result.brief)
        assert count == 2 and type(count) is int and owner == "writing"
        ref = {"producer_root": str(run.directory.resolve()), **transport["correction_lineage"]}
        run.library._aag_import_replacements_used = count
        run.library._aag_import_replacement_owners = ["writing", "writing"]
        run.library._aag_import_lineage_binding = ref
        receiver_path = tmp_path / "receiver"
        receiver_path.mkdir()
        receiver, _, imported_calls = stage_fixture(receiver_path, monkeypatch, defect="writing", persistent=True)
        try:
            restore_seed_session(receiver, seed)
            assert receiver.aag_import_replacements_used == 2
            assert receiver.aag_import_replacement_owners == ["writing", "writing"]
            assert receiver.aag_import_lineage_binding == ref
            # A fixed package can be drafted for comparison, but cannot gain repairs.
            again = run_at_a_glance(receiver, seed.basis, seed=seed, checked_package=result.package)
            assert len(imported_calls["writer"]) == 1
            assert again.report["replacements_used"] == 2 and len(again.report["attempts"]) == 1
            with pytest.raises(ValueError, match="already consumed its two"):
                run_at_a_glance(receiver, seed.basis, seed=seed, checked_package=result.package,
                    reconsider_research=True, research_feedback=["A concrete descriptive deficiency."])
        finally:
            receiver.sources.close()
    finally:
        run.sources.close()


def test_lineage_rejects_changed_count_and_old_record_for_new_package(tmp_path, monkeypatch):
    run, seed, calls = stage_fixture(tmp_path, monkeypatch)
    try:
        result = run_at_a_glance(run, seed.basis, seed=seed)
        transport = json.loads((run.directory / result.report["checked_package"]).read_bytes())
        original = json.loads((run.directory / transport["correction_lineage"]["attempt_record_path"]).read_bytes())
        changed = deepcopy(original)
        changed.update(replacements_used=1, replacement_owners=["writing"])
        run.save("invalid-place-lineage.json", changed)
        transport["correction_lineage"] = {"attempt_record_path": "invalid-place-lineage.json",
            "attempt_record_sha256": digest(changed)}
        with pytest.raises(ValueError, match="preceding attempt"):
            _import_correction_lineage(transport, _Root(run.run_id, run.directory), package=result.package, brief=result.brief)
        changed = {"schema_version": "aag_correction_lineage.v1", "used": 0, "owner": None,
            "package_sha256": result.package.package_sha256, "brief_sha256": result.brief.brief_sha256}
        run.save("old-place-lineage.json", changed)
        transport["correction_lineage"] = {"attempt_record_path": "old-place-lineage.json",
            "attempt_record_sha256": digest(changed)}
        with pytest.raises(ValueError, match="versioned replacement-count"):
            _import_correction_lineage(transport, _Root(run.run_id, run.directory), package=result.package, brief=result.brief)
    finally:
        run.sources.close()


def test_historical_package_requires_explicit_historical_stage(tmp_path, monkeypatch):
    run, seed, calls = stage_fixture(tmp_path, monkeypatch)
    try:
        old = Value(schema_version="descriptive_research_package.v3")
        with pytest.raises(ValueError, match="historical stage profile"):
            run_at_a_glance(run, seed.basis, seed=seed, checked_package=old)
        assert not calls["research"] and not calls["writer"]
    finally:
        run.sources.close()


def test_explicit_research_owner_overrides_smooth_safe_caption():
    package = Value(ready=True, adequate=True)
    caption = Value(ready=True)
    review = Value(passed=False, source_review=Value(payload=Value(gates=[], descriptive_adequacy=Value(
        state="fail", correction_owner="research", correction="Establish the representative setting.", explanation="Missing basis."))),
        style_review=Value(payload=Value(description_focus=Value(state="pass"),
            descriptive_impression=Value(score=5), flow_economy=Value(score=5))))
    assert _place_correction_request(package, caption, review) == (
        "research", ["Establish the representative setting."])


class ReplacementProvider:
    """Actual request boundary: research repair, then writing repair, then pass."""
    def __init__(self):
        from test_place_research import PlaceProvider

        self.source = PlaceProvider()
        self.requests = []
        self.counts = {}

    def __call__(self, request):
        import httpx
        from test_aag_place_evaluation import place_source_payload, place_style_payload
        from test_place_research import place_assessment

        from pipeline.research.guide_delivery import packet_original_records

        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        terminal = next(tool["name"] for tool in body["tools"] if tool["name"].startswith("submit_"))
        if terminal == "submit_place_research":
            return self.source(request)
        self.counts[terminal] = ordinal = self.counts.get(terminal, 0) + 1
        if terminal == "submit_place_research_check":
            value = place_assessment(packet, reject=ordinal == 1)
        elif terminal == "submit_guide_caption":
            value = {"schema_version": "caption_result.v1", "page_id": packet["page_id"], "assignment_sha256": packet["assignment_sha256"],
                "text": "Ancient trees shelter a green woodland tended by keepers.",
                "evidence_ids": list(packet_original_records(packet)), "lore_links": [], "writer_gaps": [],
                "private_rationale": "The trees and their care create one supported setting."}
        elif terminal == "submit_aag_style_review":
            value = place_style_payload(packet["caption"]["text"])
            if ordinal == 1:
                value["descriptive_impression"]["score"] = 3
        elif terminal == "submit_aag_source_review":
            eid, quote = next(iter(packet["writer_excerpt_texts"].items()))
            value = place_source_payload(packet["public_caption"]["text"], eid=eid, quote=quote,
                owner="writing" if ordinal == 1 else None)
            value["context_sha256"] = packet["context_sha256"]
        else:
            raise AssertionError(terminal)
        return httpx.Response(200, json={"id": f"replacement-{len(self.requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal, "arguments": json.dumps(value),
                "call_id": f"replacement-call-{len(self.requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 300}})


@pytest.mark.parametrize("place_policy", [None, "place_character_research.v2"])
@pytest.mark.parametrize("writer_profile", [None, "aag_place_writer.v2"])
def test_full_and_isolated_actual_requests_match_through_research_then_writing_replacements(tmp_path, monkeypatch, place_policy, writer_profile):
    from pipeline.research.guide_aag_commands import run_aag_section
    from pipeline.research.guide_workflow import run_source_ready_at_a_glance

    runs, providers = [], []
    for name in ("full", "isolated"):
        folder = tmp_path / name
        folder.mkdir()
        provider = ReplacementProvider()
        run = make_run(folder, provider)
        run.manifest["frozen"]["aag_stage_profile"] = PLACE_AAG_STAGE_PROFILE
        if place_policy is not None:
            run.manifest["frozen"]["place_research_profile"] = place_policy
        if writer_profile is not None:
            run.manifest["frozen"]["aag_writer_profile"] = writer_profile
        run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
        atomic_json(run.directory / "run-manifest.json", run.manifest)
        runs.append(run)
        providers.append(provider)
    try:
        seed = seed_for(runs[0])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.export_aag_seed", lambda run, basis: seed)
        full = run_source_ready_at_a_glance(runs[0], seed.basis)
        monkeypatch.setattr("pipeline.research.stage._prepare", lambda *args, **kwargs: runs[1])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.prepare_seed_source", lambda seed, path: path)
        isolated = run_aag_section(seed, runs[1].directory, client=runs[1].client, ledger=runs[1].ledger,
            run_id=runs[1].run_id, config=runs[1].config)
        assert full.review.passed and isolated["complete"]
        assert providers[0].requests == providers[1].requests
        assert full.report["replacement_owners"] == isolated["replacement_owners"] == ["research", "writing"]
        assert len(full.report["attempts"]) == len(isolated["attempts"]) == 3
        assert providers[0].counts["submit_place_research_check"] == 2
        assert providers[0].counts["submit_guide_caption"] == 2
        assert full.report["attempts"][0]["caption"] is None
        assert full.report["attempts"][1]["package_sha256"] == full.report["attempts"][2]["package_sha256"]
        review_requests = [json.loads(next(item["content"] for item in request["input"]
            if item.get("role") == "user")) for request in providers[0].requests
            if "submit_aag_source_review" in {tool["name"] for tool in request["tools"]}]
        assert len(review_requests) == 2 and all("reader_impression" in json.dumps(packet) for packet in review_requests)
    finally:
        for run in runs:
            run.sources.close()


@pytest.mark.parametrize("failure_role,imported_count", [("writer", 0), ("review", 0), ("writer", 2)])
def test_source_ready_checkpoint_survives_downstream_failure_and_import(tmp_path, monkeypatch,
        failure_role, imported_count):
    from test_guide_aag_place_editorial import PlaceEditorialProvider
    from test_place_research import PlaceProvider

    from pipeline.research.guide_aag_inputs import load_aag_package_transport
    from pipeline.research.runtime import ResearchRuntimeError

    source_provider, editorial_provider = PlaceProvider(), PlaceEditorialProvider()

    def provider(request):
        body = json.loads(request.content)
        if any(tool["name"].startswith("submit_place_research") for tool in body["tools"]):
            return source_provider(request)
        return editorial_provider(request)

    def make_checkpoint_run(path, handler, identifier):
        path.mkdir(exist_ok=True)
        run = make_run(path, handler)
        run.run_id = identifier
        run.ledger.attach_run(identifier, max_calls=run.config.codex_run_max_calls,
            max_tokens=run.config.codex_run_max_tokens)
        run.manifest["frozen"].update(run_id=identifier, aag_stage_profile=PLACE_AAG_STAGE_PROFILE)
        run.manifest["frozen_digest"] = digest(run.manifest["frozen"])
        atomic_json(run.directory / "run-manifest.json", run.manifest)
        return run

    # Supply only the external native-process seam. The loader, source journals,
    # exact producer packets, original delivery, package/brief and lineage checks
    # remain real. ScriptedCodex does not claim native receipt authenticity.
    def fixture_native_action(root, operation, history):
        schemas = {"PlaceResearchProposalV1.v1": "submit_place_research",
            "PlaceResearchAssessmentV1.v1": "submit_place_research_check"}
        for relative in root.files:
            if not relative.startswith("editorial/") or not relative.endswith(".json"):
                continue
            artifact = root.read(relative, manifested=True)[0]
            header = artifact.get("header", {})
            if header.get("model_operation_id") == operation:
                assert artifact["history"] == list(history)
                return {"name": schemas[header["schema_version"]], "arguments": artifact["payload"]}, list(history)
        raise AssertionError("Missing actual scripted source/check operation")

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verify_native_producer", lambda *args, **kwargs: None)
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.authenticated_native_action", fixture_native_action)
    monkeypatch.setattr("pipeline.evaluation.importers._request_delivery",
        lambda root, artifact: ("verified_request_prefix", artifact["history"]))
    origin = None
    run = make_checkpoint_run(tmp_path / "interrupted", provider, "checkpoint-interrupted")
    seed = seed_for(run)
    checked = None
    try:
        if imported_count:
            origin = make_checkpoint_run(tmp_path / "origin", ReplacementProvider(), "checkpoint-origin")
            origin_seed = seed_for(origin)
            completed = run_at_a_glance(origin, origin_seed.basis, seed=origin_seed)
            assert completed.report["replacements_used"] == 2
            monkeypatch.setattr("pipeline.research.guide_aag_inputs.load_aag_seed", lambda path: origin_seed)
            seed, checked, _ = load_aag_package_transport(origin.directory / completed.report["checked_package"])
            restore_seed_session(run, seed)
        else:
            monkeypatch.setattr("pipeline.research.guide_aag_inputs.load_aag_seed", lambda path: seed)

        def interrupt(*args, **kwargs):
            raise ResearchRuntimeError("Injected downstream interruption")

        target = ("pipeline.research.guide_aag_caption.draft_aag_caption" if failure_role == "writer"
            else "pipeline.research.guide_aag_review.review_at_a_glance")
        monkeypatch.setattr(target, interrupt)
        with pytest.raises(ResearchRuntimeError, match="Injected downstream"):
            run_at_a_glance(run, seed.basis, seed=seed, checked_package=checked)
        checkpoint = run.directory / "editorial/zone-grove/aag-attempt-0-source-ready-checked-package.json"
        assert checkpoint.is_file()
        assert not (run.directory / "editorial/zone-grove/aag-checked-package.json").exists()
        imported, package, brief = load_aag_package_transport(checkpoint)
        assert package.ready and brief is not None
        assert imported.library._aag_import_replacements_used == imported_count
        assert imported.library._aag_import_replacement_owners == (["research", "writing"] if imported_count else [])
        assert imported.library._aag_package_snapshot["reader_view_digest"] == run.library.view_digest
        assert set(imported.library._records) == set(run.library._records)
        if imported_count:
            assert not source_provider.requests  # Fixed research was not repeated.
            assert imported.library._aag_import_lineage_binding["attempt_record_path"].endswith(
                "source-ready-correction-lineage.json")
            receiver = make_checkpoint_run(tmp_path / "receiver", provider, "checkpoint-receiver")
            try:
                restore_seed_session(receiver, imported)
                with pytest.raises(ValueError, match="already consumed its two"):
                    run_at_a_glance(receiver, imported.basis, seed=imported, checked_package=package,
                        reconsider_research=True, research_feedback=["A concrete research defect."])
                assert receiver.aag_import_replacements_used == 2
            finally:
                receiver.sources.close()
        else:
            assert len(source_provider.requests) == 3  # Read, submit, independent check.
        assert bool(editorial_provider.requests) == (failure_role == "review")
    finally:
        run.sources.close()
        if origin is not None:
            origin.sources.close()
