"""Meaningful clean-input, ownership, bounded-correction and recovery checks."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.aag.author import author_request
from pipeline.aag.contracts import (
    AagCandidate,
    AagExecutionConfig,
    AagFactAssessment,
    AagReaderAssessment,
    AagSafetyContext,
    AagTask,
    checked_result_digest,
)
from pipeline.aag.review import checker_request, reader_request, validate_assessment
from pipeline.aag.service import generate_aag, load_aag_result, verify_aag_result
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, digest


def task():
    return AagTask(subject={"id": "zone-test", "name": "Test", "kind": "zone"},
                   depiction={"id": "retail", "label": "The requested retail depiction"})


def candidate(text="Ancient trees shelter a quiet woodland."):
    return AagCandidate(text=text, source_account=[{"url": "https://example.org/place",
        "support": "The account describes old woodland."}]).model_dump(mode="json")


def criterion(text, state="pass"):
    return {"state": state, "explanation": "The public words establish the requirement.",
            "visible_quote": text, "correction": "Keep one coherent picture." if state == "fail" else None}


def reader(text, *, failure=False):
    return AagReaderAssessment(visible_impression="An old, tranquil woodland.", criteria={
        "picture": criterion(text), "focus": criterion(text, "fail" if failure else "pass"),
        "flow_brevity": criterion(text)}).model_dump(mode="json")


def factual(text):
    return AagFactAssessment(criteria={key: criterion(text) for key in (
        "factual_support", "depiction_scope", "local_spoilers", "in_world")},
        source_account=[{"url": "https://example.org/place", "support": "Independently checked woodland."}],
        applicability_reason="This account concerns the requested depiction.").model_dump(mode="json")


class FakeClient:
    def __init__(self, ledger, *, allow_web, behavior):
        self.ledger, self.allow_web, self.behavior = ledger, allow_web, behavior
        self.calls = []

    def execution_record(self):
        return {"profile": "web" if self.allow_web else "reader", "allow_web": self.allow_web}

    def run_json(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        value = self.behavior(kwargs)
        fingerprint = digest({key: val for key, val in kwargs.items() if key not in {
            "run_dir", "deadline", "timeout_seconds"}})
        reservation = kwargs["reservation_tokens"]
        self.ledger.reserve(kwargs["run_id"], kwargs["operation_id"], fingerprint,
                            kwargs["role"], input_tokens=reservation - 1, output_tokens=1, metadata={})
        self.ledger.mark_dispatched(kwargs["run_id"], kwargs["operation_id"])
        self.ledger.settle(kwargs["run_id"], kwargs["operation_id"], input_tokens=100, output_tokens=25)
        path = kwargs["run_dir"] / "model-operations" / kwargs["operation_id"] / "codex-response-receipt.json"
        atomic_json(path, {"value": value, "fingerprint": fingerprint})
        atomic_json(path.parent / "codex-request.json", {
            key: kwargs[key] for key in ("instructions", "payload", "output_schema", "run_id", "operation_id", "role")
        } | {"execution": self.execution_record()})
        return SimpleNamespace(value=value, usage={"input_tokens": 100, "output_tokens": 25, "cached_input_tokens": 0},
            receipt_path=path, request_fingerprint=fingerprint, source_events=(), replayed=False)


def fixture(tmp_path, *, fail_reader=False, null=False, interrupt_checker=False):
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "test", max_calls=100, max_tokens=20_000_000)
    ledger.attach_run("test-run", max_calls=40, max_tokens=6_000_000)
    interruptions = [interrupt_checker]

    def web_behavior(kwargs):
        if kwargs["role"].endswith("author"):
            return ({"schema_version": "aag_web_candidate.v1", "text": None,
                     "source_account": [], "uncertainties": ["No matching depiction is accessible."],
                     "disputed_findings": []} if null else candidate())
        if interruptions[0]:
            interruptions[0] = False
            raise ResearchRuntimeError("Known local checker setup failed")
        return factual(kwargs["payload"]["candidate"]["text"])

    web = FakeClient(ledger, allow_web=True, behavior=web_behavior)
    def public_behavior(kw):
        if kw["role"].endswith("author"):
            value = web_behavior(kw)
            value["source_account"] = []
            return value
        return reader(kw["payload"]["text"], failure=fail_reader)

    public = FakeClient(ledger, allow_web=False, behavior=public_behavior)
    kwargs = dict(web_client=web, reader_client=public, ledger=ledger,
                  run_id="test-run", run_dir=tmp_path / "run")
    return web, public, ledger, kwargs


@pytest.fixture(autouse=True)
def fake_native_receipt_verifier(monkeypatch):
    def verify(path, *, expected_request_fingerprint):
        value = json.loads(path.read_bytes())
        assert value["fingerprint"] == expected_request_fingerprint
        return SimpleNamespace(value=value["value"],
            usage={"input_tokens": 100, "output_tokens": 25, "cached_input_tokens": 0}, source_events=())
    monkeypatch.setattr("pipeline.ai.codex_web_client.verify_saved_web_session", verify)


def test_actual_role_packets_have_clean_and_independent_context():
    selected = task()
    safety = AagSafetyContext(subject_id=selected.subject.id, depiction_id=selected.depiction.id,
                              constraints=["PRIVATE PLOT SENTINEL"], origin={"proof": "PRIVATE STORY"})
    proposed = AagCandidate.model_validate(candidate())
    author = author_request(selected)
    public = reader_request(selected, proposed)
    private = checker_request(selected, safety, proposed)
    assert "PRIVATE" not in json.dumps(author)
    assert set(author["payload"]) == {"task"}
    assert set(public["payload"]) == {"name", "kind", "text"}
    assert "source_account" not in json.dumps(public)
    assert private["payload"]["safety_context"]["constraints"] == ["PRIVATE PLOT SENTINEL"]
    with pytest.raises(ValueError):
        AagTask.model_validate({**selected.model_dump(), "history": "legacy story"})


def test_ready_has_real_separate_checks_and_exact_resume_calls_nothing(tmp_path):
    web, public, _, kwargs = fixture(tmp_path)
    result = generate_aag(task(), **kwargs)
    assert result.ready and result.text == candidate()["text"]
    assert len(web.calls) == 2 and len(public.calls) == 1
    assert all(call["role"].endswith(("author", "checker")) for call in web.calls)
    loaded = load_aag_result(kwargs["run_dir"], verify=False)
    assert loaded == result
    again = generate_aag(task(), **kwargs)
    assert again == result
    assert len(web.calls) == 2 and len(public.calls) == 1


def test_valid_unfavorable_reviews_get_two_content_corrections_not_protocol_repairs(tmp_path):
    web, public, _, kwargs = fixture(tmp_path, fail_reader=True)
    result = generate_aag(task(), **kwargs)
    assert result.state == "needs_revision"
    assert len(result.rounds) == 3 and len(web.calls) == 6 and len(public.calls) == 3
    assert result.protocol_repairs == {}
    author_calls = [item for item in web.calls if item["role"].endswith("author")]
    assert "correction" not in author_calls[0]["payload"]
    assert all(item["payload"]["correction"]["findings"] for item in author_calls[1:])
    assert len(list((kwargs["run_dir"] / "snapshots").glob("round-*.json"))) >= 9


def test_null_is_known_blocked_research_not_malformed_or_empty_reader(tmp_path):
    web, public, ledger, kwargs = fixture(tmp_path, null=True)
    result = generate_aag(task(), **kwargs)
    assert result.state == "blocked" and result.text is None
    assert len(web.calls) == 1 and not public.calls and result.protocol_repairs == {}
    saved = json.loads(ledger.path.read_bytes())
    assert all(item["remaining"] == 0 for item in saved["runs"]["test-run"]["protected_calls"].values())


def test_completed_author_and_reader_survive_checker_setup_failure(tmp_path):
    web, public, _, kwargs = fixture(tmp_path, interrupt_checker=True)
    result = generate_aag(task(), **kwargs)
    assert result.state == "execution_failed"
    assert len(result.rounds) == 1 and result.rounds[0].reader is not None
    completed = generate_aag(task(), **kwargs)
    assert completed.ready
    assert len([item for item in web.calls if item["role"].endswith("author")]) == 1
    assert len(public.calls) == 1
    assert completed.deadline == result.deadline
    assert completed.task_execution_id == result.task_execution_id


def test_forged_ready_and_context_substitution_are_rejected(tmp_path):
    _, _, _, kwargs = fixture(tmp_path, fail_reader=True)
    result = generate_aag(task(), **kwargs)
    forged = result.model_copy(update={"state": "ready"})
    forged = forged.model_copy(update={"result_sha256": checked_result_digest(forged)})
    with pytest.raises(ValueError, match="ready flag"):
        verify_aag_result(forged, verify_native=False)
    changed = AagSafetyContext(subject_id="zone-test", depiction_id="retail", constraints=["Different context"])
    with pytest.raises(ResearchRuntimeError, match="changed"):
        generate_aag(task(), changed, **kwargs)


def test_material_findings_need_exact_public_text_but_no_source_adjective_match():
    proposed = AagCandidate.model_validate(candidate())
    assessment = AagReaderAssessment.model_validate(reader(proposed.text))
    validate_assessment(assessment, proposed)
    broken = assessment.model_dump(mode="json")
    broken["criteria"]["picture"]["visible_quote"] = "imagery from remembered lore"
    with pytest.raises(ValueError, match="not exact"):
        validate_assessment(AagReaderAssessment.model_validate(broken), proposed)


def test_expired_deadline_and_changed_config_do_not_refresh_opportunity(tmp_path, monkeypatch):
    _, _, _, kwargs = fixture(tmp_path)
    result = generate_aag(task(), **kwargs)
    with pytest.raises(ResearchRuntimeError, match="changed"):
        generate_aag(task(), config=AagExecutionConfig(deadline_seconds=6000), **kwargs)
    monkeypatch.setattr("pipeline.aag.service.time.time", lambda: result.deadline + 1)
    # Completed work remains valid; an expired deadline grants no new work.
    repeated = generate_aag(task(), **kwargs)
    assert repeated == result


def test_late_owner_correction_preserves_budget_proof_and_is_idempotent(tmp_path):
    web, public, _, kwargs = fixture(tmp_path)
    result = generate_aag(task(), **kwargs)
    corrected = generate_aag(task(), correction_feedback=["A sourced relationship needs correction."],
        correction_from_result_sha256=result.result_sha256, **kwargs)
    assert corrected.ready and len(corrected.rounds) == 2
    assert corrected.deadline == result.deadline
    assert corrected.rounds[-1].owner_feedback == ["A sourced relationship needs correction."]
    assert len(web.calls) == 4 and len(public.calls) == 2
    assert load_aag_result(kwargs["run_dir"]) == corrected
    again = generate_aag(task(), correction_feedback=["A sourced relationship needs correction."],
        correction_from_result_sha256=result.result_sha256, **kwargs)
    assert again == corrected and len(web.calls) == 4


def test_acknowledged_format_repair_has_specific_feedback_and_shared_limit(tmp_path):
    web, public, _, kwargs = fixture(tmp_path)
    normal = public.behavior
    once = [True]

    def invalid_first(kw):
        if once[0]:
            once[0] = False
            from pipeline.ai.codex_web_client import WebSessionOutputError
            raise WebSessionOutputError("Native final object violates its frozen output schema",
                                        {"input_tokens": 100, "output_tokens": 25}, repairable=True)
        return normal(kw)

    public.behavior = invalid_first
    result = generate_aag(task(), **kwargs)
    assert result.ready and result.protocol_repairs == {"reader": 1}
    assert "protocol_repair" in public.calls[-1]["payload"]
    assert len(result.executions_started) == 4


def test_local_failure_is_not_a_protocol_repair(tmp_path):
    _, public, _, kwargs = fixture(tmp_path)
    public.behavior = lambda _: (_ for _ in ()).throw(ValueError("Local settings changed"))
    result = generate_aag(task(), **kwargs)
    assert result.state == "execution_failed" and result.protocol_repairs == {}


def test_incomplete_operation_timeout_identity_does_not_shrink_on_resume(tmp_path, monkeypatch):
    _, _, _, kwargs = fixture(tmp_path, interrupt_checker=True)
    config = AagExecutionConfig(deadline_seconds=100, session_timeout_seconds=1800)
    first = generate_aag(task(), config=config, **kwargs)
    assert first.state == "execution_failed"
    monkeypatch.setattr("pipeline.aag.service.time.time", lambda: first.started_at + 2)
    second = generate_aag(task(), config=config, **kwargs)
    assert second.ready
    web = kwargs["web_client"]
    checker_calls = [item for item in web.calls if item["role"].endswith("checker")]
    assert [item["timeout_seconds"] for item in checker_calls] == [1800, 1800]


def test_cold_verification_rejects_native_request_substitution(tmp_path):
    _, _, _, kwargs = fixture(tmp_path)
    result = generate_aag(task(), **kwargs)
    receipt = Path(result.rounds[0].author_operation.receipt_path)
    request = json.loads((receipt.parent / "codex-request.json").read_bytes())
    request["payload"] = {"unrelated": "assignment"}
    atomic_json(receipt.parent / "codex-request.json", request)
    with pytest.raises(ValueError, match="native request differs"):
        load_aag_result(kwargs["run_dir"])


def test_terminal_protocol_exhaustion_releases_only_unused_task_holds(tmp_path):
    web, public, ledger, kwargs = fixture(tmp_path)
    ledger.protect("test-run", "unrelated-body", 1, tokens_per_call=10_000)

    def invalid(_):
        value = reader(candidate()["text"])
        value["criteria"]["picture"]["visible_quote"] = "not in this caption"
        return value

    public.behavior = invalid
    result = generate_aag(task(), **kwargs)
    assert result.state == "execution_failed"
    assert result.protocol_repairs == {"reader": 1}
    assert len(public.calls) == 2 and len(web.calls) == 1
    saved = json.loads(ledger.path.read_bytes())["runs"]["test-run"]["protected_calls"]
    assert saved["unrelated-body"]["remaining"] == 1
    assert all(value["remaining"] == 0 for key, value in saved.items() if key != "unrelated-body")
    assert generate_aag(task(), **kwargs) == result
    assert len(public.calls) == 2


def test_fresh_saved_result_return_has_new_identity_and_preserves_old_execution(tmp_path, monkeypatch):
    web, public, ledger, kwargs = fixture(tmp_path)
    original = generate_aag(task(), **kwargs)
    original_state = (kwargs["run_dir"] / "aag-execution.json").read_bytes()
    ledger.close_run("test-run")
    ledger.attach_run("new-return", max_calls=40, max_tokens=6_000_000)
    monkeypatch.setattr("pipeline.aag.service.time.time", lambda: original.deadline + 1)
    returned = generate_aag(task(), web_client=web, reader_client=public, ledger=ledger,
        run_id="new-return", run_dir=tmp_path / "new-run", initial_correction_from_result=original,
        correction_feedback=["Revisit the actual description's focus."])
    assert returned.ready and returned.initial_parent.result_sha256 == original.result_sha256
    assert returned.task_execution_id != original.task_execution_id
    assert returned.started_at > original.deadline
    assert returned.rounds[0].owner_feedback == []
    assert "origin" in web.calls[-2]["payload"]["correction"]
    assert (kwargs["run_dir"] / "aag-execution.json").read_bytes() == original_state
    assert load_aag_result(tmp_path / "new-run") == returned


def test_registered_new_policy_does_not_reinterpret_old_native_records(tmp_path, monkeypatch):
    _, _, _, kwargs = fixture(tmp_path)
    old_task = task().model_copy(update={"purpose_policy": "aag_web_author.v1"})
    original = generate_aag(old_task, **kwargs)
    from pipeline.aag.prompts import POLICY_PROFILES, policy_profile_for_sha256
    new_bundle = dict(POLICY_PROFILES["aag_web_author.v1"])
    new_bundle["reader"] += "\nA new experimental instruction."
    monkeypatch.setitem(POLICY_PROFILES, "aag_web_author.v2", new_bundle)
    assert policy_profile_for_sha256(original.policy_sha256) == "aag_web_author.v1"
    assert load_aag_result(kwargs["run_dir"]) == original


def test_v2_changes_purpose_only_and_keeps_frozen_v1_policy():
    from pipeline.aag.prompts import (
        AUTHOR_V2_PURPOSE,
        policy_record,
        policy_sha256,
    )
    assert policy_sha256("aag_web_author.v1") == "ba72882c52d03de3dd748ccc8710027d573888da117134eb79d2cba73972db7a"
    old, new = policy_record("aag_web_author.v1"), policy_record("aag_web_author.v2")
    assert old["checker"] == new["checker"] and old["adjudicator"] == new["adjudicator"]
    assert old["author"] != new["author"] and old["reader"] != new["reader"]
    assert len(AUTHOR_V2_PURPOSE.split()) < 120
    instructions = " ".join(new.values()).casefold()
    assert all(name not in instructions for name in (
        "western plaguelands", "scholomance", "westfall", "deadmines", "stranglethorn", "zul'gurub"))
    selected = task()
    isolated = AagTask.model_validate_json(selected.model_dump_json())
    assert author_request(selected) == author_request(isolated)


def test_v3_card_policy_keeps_historical_proof_and_source_checks():
    from pipeline.aag.prompts import (
        policy_record,
        policy_sha256,
    )

    assert policy_sha256("aag_web_author.v1") == "ba72882c52d03de3dd748ccc8710027d573888da117134eb79d2cba73972db7a"
    assert policy_sha256("aag_web_author.v2") == "ae19d3eddbc02c75232d1f8bbaa0b008e10edd434831779f64a34c1ed8a87059"
    previous, current = policy_record("aag_web_author.v2"), policy_record("aag_web_author.v3")
    assert current["checker"] == previous["checker"]
    assert current["adjudicator"] == previous["adjudicator"]
    assert current["author"] != previous["author"] and current["reader"] != previous["reader"]
    instructions = " ".join(current.values()).casefold()
    assert all(name not in instructions for name in (
        "western plaguelands", "scholomance", "westfall", "deadmines", "stranglethorn", "zul'gurub",
        "dun morogh", "tanaris", "blackrock depths"))


def test_v4_portrait_policy_preserves_v3_and_changes_only_writer_and_reader_focus():
    from pipeline.aag.prompts import DEFAULT_PURPOSE_POLICY, policy_record, policy_sha256

    assert task().purpose_policy == DEFAULT_PURPOSE_POLICY == "aag_web_author.v4"
    assert policy_sha256("aag_web_author.v3") == "bbbf82fbdfcfa42f1e3979278d1a678e29d9cb744512ef684117e182afd1dbf7"
    previous, current = policy_record("aag_web_author.v3"), policy_record("aag_web_author.v4")
    assert current["checker"] == previous["checker"]
    assert current["adjudicator"] == previous["adjudicator"]
    assert current["author"].split("\n\n", 1)[1] == previous["author"].split("\n\n", 1)[1]
    assert current["reader"].split("Picture:")[0] == previous["reader"].split("Picture:")[0]
    assert current["reader"].split("Flow/brevity:")[1] == previous["reader"].split("Flow/brevity:")[1]


def test_v5_setting_policy_preserves_v4_and_all_review_roles():
    from pipeline.aag.prompts import policy_record, policy_sha256

    assert policy_sha256("aag_web_author.v4") == "d8b75f245a95306347f9efbdb9c5659ff092df2c045730b928567bd65c883eaa"
    previous, current = policy_record("aag_web_author.v4"), policy_record("aag_web_author.v5")
    assert current["author"] != previous["author"]
    assert all(current[role] == previous[role] for role in ("reader", "checker", "adjudicator"))
    assert author_request(task())["payload"] == {"task": task().model_dump(mode="json")}


def test_explicit_v6_trial_preserves_selected_default_old_profiles_and_minimal_task():
    from pipeline.aag.prompts import (
        AUTHOR_V2_EXECUTION,
        DEFAULT_PURPOSE_POLICY,
        READER_V6_CALIBRATION,
        policy_record,
        policy_sha256,
    )

    assert DEFAULT_PURPOSE_POLICY == task().purpose_policy == "aag_web_author.v4"
    assert policy_sha256("aag_web_author.v5") == "16430b3b122451640f5bf205411afb366daccf22b8be23044069fb1aad542614"
    selected = task().model_copy(update={"purpose_policy": "aag_web_author.v6"})
    request = author_request(selected)
    old, trial = policy_record("aag_web_author.v4"), policy_record("aag_web_author.v6")
    assert request["payload"] == {"task": selected.model_dump(mode="json")}
    assert request["instructions"] == trial["author"]
    assert trial["author"].endswith("\n\n" + AUTHOR_V2_EXECUTION)
    assert trial["reader"].replace("\n\n" + READER_V6_CALIBRATION, "", 1) == old["reader"]
    assert all(trial[role] == old[role] for role in ("checker", "adjudicator"))


def test_explicit_v7_changes_only_trial_author_and_preserves_v6():
    from pipeline.aag.prompts import (
        AUTHOR_V2_EXECUTION,
        DEFAULT_PURPOSE_POLICY,
        policy_record,
        policy_sha256,
    )

    assert DEFAULT_PURPOSE_POLICY == task().purpose_policy == "aag_web_author.v4"
    assert policy_sha256("aag_web_author.v6") == "adc345c9a4f56046497ea80857450227349387a240180131bc676f5c360c6f07"
    old, trial = policy_record("aag_web_author.v6"), policy_record("aag_web_author.v7")
    assert trial["author"] != old["author"]
    assert trial["author"].endswith("\n\n" + AUTHOR_V2_EXECUTION)
    assert all(trial[role] == old[role] for role in ("reader", "checker", "adjudicator"))
    selected = task().model_copy(update={"purpose_policy": "aag_web_author.v7"})
    assert author_request(selected)["payload"] == {"task": selected.model_dump(mode="json")}


@pytest.mark.parametrize("purpose_policy", ["aag_web_author.v8", "aag_web_author.v9", "aag_web_author.v10"])
def test_varied_example_trials_change_only_examples_and_keep_selected_default(purpose_policy):
    from pipeline.aag.prompts import DEFAULT_PURPOSE_POLICY, policy_record, policy_sha256

    assert DEFAULT_PURPOSE_POLICY == task().purpose_policy == "aag_web_author.v4"
    assert policy_sha256("aag_web_author.v7") == "2a8ba2d41617d8ee5601be95a78c4b5fdd77eef1c826a9ded02e8418a9ba56a6"
    assert policy_sha256("aag_web_author.v8") == "03c0bb75dc7b254a46bfa7530173e6562dc2aa7bab95f520ec0282d3f44618d0"
    assert policy_sha256("aag_web_author.v9") == "0435d75b6cdbd650bb7928ec327bac5b31c920c4b3b758d1f79ed1e1bc61538e"
    old, trial = policy_record("aag_web_author.v7"), policy_record(purpose_policy)
    assert old["author"].split("\n\n- ", 1)[0] == trial["author"].split("\n\n- ", 1)[0]
    assert old["author"].rsplit("\n\nChoose the wording", 1)[1] == trial["author"].rsplit("\n\nChoose the wording", 1)[1]
    assert trial["author"] != old["author"]
    assert all(trial[role] == old[role] for role in ("reader", "checker", "adjudicator"))
    selected = task().model_copy(update={"purpose_policy": purpose_policy})
    assert author_request(selected)["payload"] == {"task": selected.model_dump(mode="json")}


@pytest.mark.parametrize("purpose_policy", ["aag_web_author.v1", "aag_web_author.v2", "aag_web_author.v3", "aag_web_author.v5", "aag_web_author.v6", "aag_web_author.v7", "aag_web_author.v8", "aag_web_author.v9", "aag_web_author.v10"])
def test_recorded_policy_result_remains_cold_readable_with_selected_v4_default(tmp_path, purpose_policy):
    _, _, _, kwargs = fixture(tmp_path)
    selected = task().model_copy(update={"purpose_policy": purpose_policy})
    original = generate_aag(selected, **kwargs)
    assert original.task.purpose_policy == purpose_policy
    assert load_aag_result(kwargs["run_dir"]) == original


def test_fresh_saved_return_cannot_change_its_parent_campaign(tmp_path):
    web, public, ledger, kwargs = fixture(tmp_path)
    original = generate_aag(task(), **kwargs)
    other = CodexCampaignLedger(tmp_path / "other-campaign.json", "other", max_calls=100,
                                max_tokens=20_000_000)
    other.attach_run("new-return", max_calls=40, max_tokens=6_000_000)
    other_web = FakeClient(other, allow_web=True, behavior=web.behavior)
    other_reader = FakeClient(other, allow_web=False, behavior=public.behavior)
    with pytest.raises(ValueError, match="retain its parent's campaign"):
        generate_aag(task(), web_client=other_web, reader_client=other_reader, ledger=other,
            run_id="new-return", run_dir=tmp_path / "other-return",
            initial_correction_from_result=original, correction_feedback=["Recheck the public focus."])
    assert not other_web.calls and not other_reader.calls

    ledger.attach_run("new-return", max_calls=40, max_tokens=6_000_000)
    returned = generate_aag(task(), web_client=web, reader_client=public, ledger=ledger,
        run_id="new-return", run_dir=tmp_path / "same-campaign-return",
        initial_correction_from_result=original, correction_feedback=["Recheck the public focus."])
    forged = returned.model_copy(update={"campaign_id": "other"})
    forged = forged.model_copy(update={"result_sha256": checked_result_digest(forged)})
    with pytest.raises(ValueError, match="retain its parent's campaign"):
        verify_aag_result(forged, verify_native=False)


def test_material_safety_recheck_preserves_text_reader_and_original_result(tmp_path, monkeypatch):
    from pipeline.aag.compatibility import check_aag_compatibility, verify_aag_compatibility
    web, public, ledger, kwargs = fixture(tmp_path)
    original = generate_aag(task(), **kwargs)
    original_bytes = (kwargs["run_dir"] / "aag-result.json").read_bytes()
    new_context = AagSafetyContext(subject_id="zone-test", depiction_id="retail",
                                   constraints=["A newly checked local opening restriction."])
    checked = check_aag_compatibility(original, new_context, web_client=web, ledger=ledger)
    assert checked.ready and len(web.calls) == 3 and len(public.calls) == 1
    assert checked.base_result_sha256 == original.result_sha256
    assert len(checked.executions_started) == 4 and checked.deadline == original.deadline
    assert (kwargs["run_dir"] / "aag-result.json").read_bytes() == original_bytes
    verify_aag_compatibility(checked, original)
    monkeypatch.setattr("pipeline.aag.compatibility.time.time", lambda: original.deadline + 1)
    assert check_aag_compatibility(original, new_context, web_client=web, ledger=ledger) == checked
    assert len(web.calls) == 3


def test_failed_changed_context_cannot_reuse_prior_safety_pass(tmp_path):
    from pipeline.aag.compatibility import check_aag_compatibility, verify_aag_compatibility
    web, _, ledger, kwargs = fixture(tmp_path)
    original = generate_aag(task(), **kwargs)
    normal = web.behavior

    def fail_safety(kw):
        value = normal(kw)
        if "compatibility_check" in kw["payload"]:
            value["criteria"]["local_spoilers"] = criterion(original.text, "fail")
        return value

    web.behavior = fail_safety
    context = AagSafetyContext(subject_id="zone-test", depiction_id="retail", constraints=["Changed local restriction"])
    checked = check_aag_compatibility(original, context, web_client=web, ledger=ledger)
    assert original.ready and not checked.ready
    from pipeline.aag.compatibility import _compatibility_digest
    forged = checked.model_copy(update={"ready": True})
    forged = forged.model_copy(update={"compatibility_sha256": _compatibility_digest(forged)})
    with pytest.raises(ValueError, match="ready flag"):
        verify_aag_compatibility(forged, original)


def test_safety_recheck_cannot_obtain_new_deadline(tmp_path, monkeypatch):
    from pipeline.aag.compatibility import check_aag_compatibility
    from pipeline.research.runtime import BudgetExceeded
    web, _, ledger, kwargs = fixture(tmp_path)
    original = generate_aag(task(), **kwargs)
    context = AagSafetyContext(subject_id="zone-test", depiction_id="retail", constraints=["Changed local restriction"])
    monkeypatch.setattr("pipeline.aag.compatibility.time.time", lambda: original.deadline + 1)
    with pytest.raises(BudgetExceeded, match="original deadline"):
        check_aag_compatibility(original, context, web_client=web, ledger=ledger)
    assert len(web.calls) == 2


def draft_first_task():
    return task().model_copy(update={"purpose_policy": "aag_web_author.v11"})


def test_draft_first_keeps_style_and_reviews_but_changes_only_author_execution():
    from pipeline.aag.prompts import (
        DEFAULT_PURPOSE_POLICY,
        policy_record,
        policy_sha256,
        requires_no_web_author,
    )

    assert DEFAULT_PURPOSE_POLICY == "aag_web_author.v4"
    assert policy_sha256("aag_web_author.v10") == "f1108ef7aadf4188617677b09275442ec504e2c218565d7214e0abab9b79836f"
    old, new = policy_record("aag_web_author.v7"), policy_record("aag_web_author.v11")
    assert old["author"].rsplit("\n\n", 1)[0] == new["author"].rsplit("\n\n", 1)[0]
    assert all(old[key] == new[key] for key in ("reader", "checker", "adjudicator"))
    assert requires_no_web_author("aag_web_author.v11")
    assert all(not requires_no_web_author(f"aag_web_author.v{i}") for i in range(1, 11))


def test_draft_first_actual_roles_reservations_proof_and_zero_call_replay(tmp_path):
    web, restricted, ledger, kwargs = fixture(tmp_path)
    result = generate_aag(draft_first_task(), config=AagExecutionConfig(max_reported_or_reserved_tokens=620_000), **kwargs)
    assert result.ready and len(web.calls) == 1 and len(restricted.calls) == 2
    assert web.calls[0]["role"].endswith("checker")
    assert restricted.calls[0]["role"].endswith("author")
    assert restricted.calls[0]["payload"] == {"task": draft_first_task().model_dump(mode="json")}
    assert [call["reservation_tokens"] for call in restricted.calls] == [60_000, 60_000]
    assert web.calls[0]["reservation_tokens"] == 500_000
    assert result.client_profiles["author"] == result.client_profiles["reader"]
    assert result.latest_round.candidate.source_account == [] and result.latest_round.factual.source_account
    assert load_aag_result(kwargs["run_dir"]) == result
    assert generate_aag(draft_first_task(), config=result.execution_config, **kwargs) == result
    assert len(web.calls) == 1 and len(restricted.calls) == 2
    assert ledger.summary()["reported_or_reserved_tokens"] == 375


@pytest.mark.parametrize("fault", ["profile", "sources", "events"])
def test_draft_first_structural_containment_applies_without_native_verification(tmp_path, fault):
    _, _, _, kwargs = fixture(tmp_path)
    result = generate_aag(draft_first_task(), **kwargs).model_copy(deep=True)
    if fault == "profile":
        result.client_profiles["author"] = result.client_profiles["web"]
    elif fault == "sources":
        result.rounds[0].candidate.source_account.append(AagCandidate.model_validate(candidate()).source_account[0])
    else:
        result.rounds[0].author_operation.source_events.append({"type": "web_search", "query": "forbidden"})
    forged = result.model_copy(update={"result_sha256": checked_result_digest(result)})
    with pytest.raises(ValueError, match="restricted author profile|empty source_account|no native source events"):
        verify_aag_result(forged, verify_native=False)


def test_initial_source_claim_repair_is_bounded_and_charged(tmp_path):
    web, restricted, ledger, kwargs = fixture(tmp_path)
    normal = restricted.behavior

    def behavior(kw):
        if kw["role"].endswith(("author", "author-repair")):
            if "protocol_repair" not in kw["payload"]:
                return candidate()
            value = candidate()
            value["source_account"] = []
            return value
        return normal(kw)

    restricted.behavior = behavior
    result = generate_aag(draft_first_task(), **kwargs)
    assert result.ready and result.protocol_repairs == {"author": 1}
    assert len(result.executions_started) == 4 and ledger.summary()["reported_or_reserved_tokens"] == 500
    assert len(web.calls) == 1 and result.rounds[0].candidate.source_account == []


def test_draft_first_checker_still_needs_independent_source_account(tmp_path):
    web, _, ledger, kwargs = fixture(tmp_path)

    def no_proof(kw):
        value = factual(kw["payload"]["candidate"]["text"])
        value["source_account"] = []
        return value

    web.behavior = no_proof
    result = generate_aag(draft_first_task(), **kwargs)
    assert result.state == "execution_failed" and result.protocol_repairs == {"checker": 1}
    assert len(web.calls) == 2 and ledger.summary()["reported_or_reserved_tokens"] == 500


def test_draft_first_correction_gets_checker_proof_without_browser(tmp_path):
    web, restricted, _, kwargs = fixture(tmp_path)
    normal = restricted.behavior
    readings = []

    def behavior(kw):
        if kw["role"].endswith("reader"):
            readings.append(kw)
            return reader(kw["payload"]["text"], failure=len(readings) == 1)
        return normal(kw)

    restricted.behavior = behavior
    result = generate_aag(draft_first_task(), **kwargs)
    assert result.ready and len(result.rounds) == 2
    authors = [call for call in restricted.calls if call["role"].endswith("author")]
    correction = authors[1]["payload"]["correction"]
    assert correction["findings"] and correction["source_accounts"]["checker"]
    assert all(call["role"].endswith("checker") for call in web.calls)


def test_draft_first_checker_interruption_reuses_completed_author_and_reader(tmp_path):
    web, restricted, _, kwargs = fixture(tmp_path, interrupt_checker=True)
    first = generate_aag(draft_first_task(), **kwargs)
    assert first.state == "execution_failed" and len(restricted.calls) == 2
    profile = restricted.execution_record
    restricted.execution_record = lambda: {**profile(), "changed": True}
    with pytest.raises(ResearchRuntimeError, match="settings changed"):
        generate_aag(draft_first_task(), **kwargs)
    restricted.execution_record = profile
    resumed = generate_aag(draft_first_task(), **kwargs)
    assert resumed.ready and resumed.deadline == first.deadline
    assert len(restricted.calls) == 2 and len(web.calls) == 2


def test_draft_first_initial_parent_can_supply_existing_source_accounts(tmp_path):
    web, restricted, ledger, kwargs = fixture(tmp_path)
    parent = generate_aag(task().model_copy(update={"purpose_policy": "aag_web_author.v7"}), **kwargs)
    normal = restricted.behavior

    def behavior(kw):
        if kw["role"].endswith("author"):
            assert kw["payload"]["correction"]["source_accounts"]["checker"]
            return candidate()  # References supplied in the authenticated correction context.
        return normal(kw)

    restricted.behavior = behavior
    ledger.attach_run("new-return", max_calls=13, max_tokens=6_000_000)
    returned = generate_aag(draft_first_task(), web_client=web, reader_client=restricted, ledger=ledger,
        run_id="new-return", run_dir=tmp_path / "return", initial_correction_from_result=parent,
        correction_feedback=["Keep the already supported place description."])
    assert returned.ready and returned.initial_parent.result_sha256 == parent.result_sha256
    assert returned.rounds[0].candidate.source_account
    assert load_aag_result(tmp_path / "return") == returned


def test_draft_first_revalidates_empty_sources_when_replaying_accepted_cache(tmp_path):
    web, restricted, _, kwargs = fixture(tmp_path)
    result = generate_aag(draft_first_task(), **kwargs)
    state_path = kwargs["run_dir"] / "aag-execution.json"
    state = json.loads(state_path.read_bytes())
    state["rounds"] = []  # Simulate replay from before the accepted author's row was persisted.
    atomic_json(state_path, state)
    operation = result.rounds[0].author_operation.operation_id
    cache_path = kwargs["run_dir"] / "accepted-operations" / (operation + ".json")
    cached = json.loads(cache_path.read_bytes())
    cached["value"]["source_account"] = candidate()["source_account"]
    atomic_json(cache_path, cached)
    replay = generate_aag(draft_first_task(), **kwargs)
    assert replay.state == "execution_failed" and "empty source_account" in replay.failure
    assert len(web.calls) == 1 and len(restricted.calls) == 2


# These are structural service tests, not editorial quality/calibration judgments.
def alignment_task(policy="aag_web_author.v12"):
    return task().model_copy(update={"purpose_policy": policy})


def alignment_reader(text, *, grade="meets_standard"):
    from pipeline.aag.contracts import AagReaderAssessmentV2
    return AagReaderAssessmentV2(visible_impression="An old woodland.", criteria={
        key: {"grade": grade if key == "focus" else "strong", "visible_quote": text,
              "explanation": "The words form a coherent woodland picture.",
              "required_change": "Make the woodland picture the main statement."
              if key == "focus" and grade in {"below_standard", "not_evaluable"} else None}
        for key in ("picture", "focus", "flow_brevity")}).model_dump(mode="json")


def alignment_factual(text, *, scope="pass"):
    from pipeline.aag.contracts import AagFactAssessmentV2
    return AagFactAssessmentV2(criteria={key: {
        "state": scope if key == "representative_scope" else "pass", "visible_quote": text,
        "checked_claim": "The woodland character applies to the whole region.",
        "explanation": "The source account describes the regional woodland, rather than an incidental grove.",
        "evidence_basis": "direct_source", "required_constraint":
        "Do not present this incidental grove as the whole region." if key == "representative_scope"
        and scope in {"fail", "not_evaluable"} else None}
        for key in ("factual_support", "depiction_scope", "local_spoilers", "in_world", "representative_scope")},
        source_account=[{"url": "https://example.org/region", "support": "Old woodland extends across the region."}],
        applicability_reason="The source describes the requested region and depiction.").model_dump(mode="json")


def alignment_fixture(tmp_path, *, grade="meets_standard", scope="pass", policy="aag_web_author.v12"):
    from pipeline.aag.contracts import AagTrialSelection
    web, public, ledger, kwargs = fixture(tmp_path)
    web.execution_record = lambda: {"profile": "aag_web_execution.v2", "allow_web": True,
                                   "trial_profile": "aag_editorial_alignment_trial.v1",
        "source_url_sanitation": "completed_web_search_result_thumbnail_images_openai_static_rsc_1.v1"}
    web.behavior = lambda kw: (candidate() if kw["role"].endswith(("author", "author-repair")) else
        alignment_factual(kw["payload"]["candidate"]["text"], scope=scope))

    def restricted(kw):
        if kw["role"].endswith(("author", "author-repair")):
            value = candidate()
            value["source_account"] = []
            return value
        return alignment_reader(kw["payload"]["text"], grade=grade)

    public.behavior = restricted
    kwargs["trial_selection"] = AagTrialSelection(purpose_policy=policy)
    return web, public, ledger, kwargs


def test_alignment_old_policy_hashes_and_exact_native_v1_schemas_stay_frozen():
    from pipeline.aag.contracts import native_schema
    from pipeline.aag.prompts import DEFAULT_PURPOSE_POLICY, policy_sha256
    assert DEFAULT_PURPOSE_POLICY == "aag_web_author.v4"
    assert policy_sha256("aag_web_author.v11") == "1613d2564c019ac040c85389ac9b52431b9271a7e2e0c64502f98d6d2d860b7d"
    assert digest(native_schema(AagReaderAssessment)) == "8778088f1f4b7df4299c35174e85ad9d79fde9dc27dc75dc6643e5232ddcd8b0"
    assert digest(native_schema(AagFactAssessment)) == "4c8c476421d71d9fb4b2e16f785a2925e18de6645af69f98d0761467fdc3e7ff"


def test_alignment_ready_native_schemas_nested_versions_and_exact_resume(tmp_path):
    from pipeline.aag.contracts import AagFactAssessmentV2, AagReaderAssessmentV2, native_schema
    from pipeline.aag.service import trial_selection_for_result
    web, public, ledger, kwargs = alignment_fixture(tmp_path)
    result = generate_aag(alignment_task(), **kwargs)
    assert result.ready and len(web.calls) == 1 and len(public.calls) == 2
    assert public.calls[1]["output_schema"] == native_schema(AagReaderAssessmentV2)
    assert web.calls[0]["output_schema"] == native_schema(AagFactAssessmentV2)
    assert "state" not in result.latest_round.reader.criteria.focus.model_dump()
    assert "correction" not in result.latest_round.factual.criteria.factual_support.model_dump()
    saved = json.loads((kwargs["run_dir"] / "aag-execution.json").read_bytes())
    assert saved["identity"]["trial_selection"] == kwargs["trial_selection"].model_dump(mode="json")
    assert "trial_selection" not in result.model_dump()
    assert trial_selection_for_result(result) == kwargs["trial_selection"]
    assert load_aag_result(kwargs["run_dir"]) == result
    assert generate_aag(alignment_task(), **kwargs) == result
    assert len(web.calls) == 1 and len(public.calls) == 2
    assert ledger.summary()["reported_or_reserved_tokens"] == 375


@pytest.mark.parametrize("grade", ["below_standard", "not_evaluable"])
def test_alignment_reader_threshold_blocks_ready_and_survives_cold_loading(tmp_path, grade):
    from pipeline.aag.review import findings
    web, public, ledger, kwargs = alignment_fixture(tmp_path, grade=grade)
    result = generate_aag(alignment_task(), **kwargs)
    assert result.state == "needs_revision" and len(result.rounds) == 3
    assert len(web.calls) == 3 and len(public.calls) == 6
    assert result.protocol_repairs == {} and len(result.executions_started) == 9
    finding = findings(result.latest_round.reader, role="reader", candidate_id="candidate-2")[0]
    assert finding["state"] == ("fail" if grade == "below_standard" else "not_evaluable")
    correction = public.calls[2]["payload"]["correction"]
    assert correction["reader_purpose_findings"][0]["grade"] == grade
    assert correction["previous_candidate_id"] == "candidate-0"
    assert correction["previous_candidate"]["text"] == candidate()["text"]
    assert correction["source_accounts"]["checker"] and correction["source_constraints"] == []
    assert "findings" not in correction
    assert load_aag_result(kwargs["run_dir"]).state == "needs_revision"
    assert ledger.summary()["reported_or_reserved_tokens"] == 1125
    forged = result.model_copy(update={"state": "ready"})
    forged = forged.model_copy(update={"result_sha256": checked_result_digest(forged)})
    with pytest.raises(ValueError, match="ready flag"):
        verify_aag_result(forged, verify_native=False)


@pytest.mark.parametrize("scope", ["fail", "not_evaluable"])
def test_alignment_scope_is_a_blocking_source_constraint(tmp_path, scope):
    web, public, _, kwargs = alignment_fixture(tmp_path, scope=scope)
    result = generate_aag(alignment_task(), **kwargs)
    assert result.state == "needs_revision" and result.protocol_repairs == {}
    correction = public.calls[2]["payload"]["correction"]
    assert correction["reader_purpose_findings"] == []
    finding = correction["source_constraints"][0]
    assert finding["criterion"] == "representative_scope" and finding["state"] == scope
    assert finding["evidence_basis"] == "direct_source"  # Supported facts can fail scope.
    assert finding["checked_claim"] and finding["required_constraint"]
    assert "correction" not in finding
    assert len(web.calls) == 3


@pytest.mark.parametrize("fault", ["missing_selector", "wrong_policy", "missing_trial_id", "wrong_profile"])
def test_alignment_opt_in_mismatches_fail_before_dispatch(tmp_path, fault):
    web, public, _, kwargs = alignment_fixture(tmp_path)
    if fault == "missing_selector":
        kwargs.pop("trial_selection")
    elif fault == "wrong_policy":
        from pipeline.aag.contracts import AagTrialSelection
        kwargs["trial_selection"] = AagTrialSelection(purpose_policy="aag_web_author.v11")
    else:
        record = web.execution_record()
        record.pop("trial_profile") if fault == "missing_trial_id" else record.update(profile="aag_web_execution.v1")
        web.execution_record = lambda: record
    with pytest.raises(ValueError, match="trial|selector"):
        generate_aag(alignment_task(), **kwargs)
    assert web.calls == public.calls == []


def test_alignment_does_not_accept_old_assessments_under_v12_or_new_under_v11(tmp_path):
    web, _, ledger, kwargs = alignment_fixture(tmp_path)
    web.behavior = lambda kw: factual(kw["payload"]["candidate"]["text"])
    result = generate_aag(alignment_task(), **kwargs)
    assert result.state == "execution_failed" and result.protocol_repairs == {"checker": 1}
    assert ledger.summary()["reported_or_reserved_tokens"] == 500
    # An attacker who recomputes the outer digest still cannot change schema dispatch.
    broken = result.model_copy(deep=True)
    row = broken.rounds[0].model_copy(update={"factual": AagFactAssessment.model_validate(factual(broken.text))})
    broken = broken.model_copy(update={"rounds": [row]})
    broken = broken.model_copy(update={"result_sha256": checked_result_digest(broken)})
    with pytest.raises(ValueError, match="schema and task policy"):
        verify_aag_result(broken, verify_native=False)


def test_alignment_v2_source_pass_still_needs_substantive_support_and_exact_quotes():
    from pipeline.aag.contracts import AagFactAssessmentV2, AagReaderAssessmentV2
    proposed = AagCandidate.model_validate(candidate())
    value = alignment_factual(proposed.text)
    value["source_account"] = []
    with pytest.raises(ValueError, match="source account"):
        validate_assessment(AagFactAssessmentV2.model_validate(value), proposed)
    value = alignment_factual(proposed.text)
    value["criteria"]["factual_support"]["evidence_basis"] = "insufficient"
    with pytest.raises(ValueError, match="inferential evidence"):
        validate_assessment(AagFactAssessmentV2.model_validate(value), proposed)
    value = alignment_reader(proposed.text)
    value["criteria"]["focus"]["visible_quote"] = "invented quote"
    with pytest.raises(ValueError, match="not exact"):
        validate_assessment(AagReaderAssessmentV2.model_validate(value), proposed)


def test_alignment_does_not_add_trial_defaults_to_old_checkpoint_or_round_bytes(tmp_path):
    _, _, _, kwargs = fixture(tmp_path)
    result = generate_aag(task(), **kwargs)
    saved = json.loads((kwargs["run_dir"] / "aag-execution.json").read_bytes())
    assert "trial_selection" not in saved["identity"]
    assert "trial_selection" not in result.model_dump()
    assert all(row.reader.schema_version.endswith(".v1") and row.factual.schema_version.endswith(".v1")
               for row in result.rounds)
    assert load_aag_result(kwargs["run_dir"]).model_dump(mode="json") == result.model_dump(mode="json")



def test_alignment_disputed_categorical_finding_uses_exact_identity_and_rechecks_changed_attempt(tmp_path):
    web, public, _, kwargs = alignment_fixture(tmp_path, grade="below_standard")
    normal_author = public.behavior

    def author_with_dispute(kw):
        value = normal_author(kw)
        correction = kw["payload"].get("correction")
        if kw["role"].endswith("author") and correction:
            value["disputed_findings"] = [{"finding_id": correction["reader_purpose_findings"][0]["id"],
                "reason": "These exact words already make the woodland the main impression.", "support_urls": []}]
        return value

    public.behavior = author_with_dispute
    normal_checker = web.behavior

    def source_and_adjudicator(kw):
        if kw["role"].endswith("adjudicator"):
            return {"schema_version": "aag_web_adjudication.v1", "finding_id": kw["payload"]["finding"]["id"],
                    "decision": "reject", "explanation": "The woodland description is itself the main statement.",
                    "positive_requirement_reason": "The exact visible words establish the woodland as a whole.",
                    "source_account": []}
        return normal_checker(kw)

    web.behavior = source_and_adjudicator
    result = generate_aag(alignment_task(), **kwargs)
    assert result.ready and result.adjudications_used == 1 and len(result.rounds) == 2
    assert len([kw for kw in public.calls if kw["role"].endswith("reader")]) == 2
    assert len([kw for kw in web.calls if kw["role"].endswith("checker")]) == 2
    adjudication = web.calls[-1]["payload"]
    assert adjudication["finding"]["id"] == "candidate-1.reader.focus"
    assert adjudication["finding"]["grade"] == "below_standard"
    assert adjudication["dispute"]["finding_id"] == "candidate-0.reader.focus"
    assert load_aag_result(kwargs["run_dir"]) == result


@pytest.mark.parametrize("policy", ["aag_web_author.v4", "aag_web_author.v15", "latest"])
def test_alignment_selector_is_an_exact_whitelist(policy):
    from pipeline.aag.contracts import AagTrialSelection
    with pytest.raises(ValueError):
        AagTrialSelection.model_validate({"purpose_policy": policy})



def test_alignment_v11_control_shares_trial_execution_but_retains_exact_v1_reviews(tmp_path):
    from pipeline.aag.contracts import AagTrialSelection, native_schema
    from pipeline.aag.service import trial_selection_for_result
    web, public, _, kwargs = fixture(tmp_path)
    web.execution_record = lambda: {"profile": "aag_web_execution.v2", "allow_web": True,
                                   "trial_profile": "aag_editorial_alignment_trial.v1",
        "source_url_sanitation": "completed_web_search_result_thumbnail_images_openai_static_rsc_1.v1"}
    kwargs["trial_selection"] = AagTrialSelection(purpose_policy="aag_web_author.v11")
    result = generate_aag(draft_first_task(), **kwargs)
    assert result.ready and len(web.calls) == 1 and len(public.calls) == 2
    assert public.calls[1]["output_schema"] == native_schema(AagReaderAssessment)
    assert web.calls[0]["output_schema"] == native_schema(AagFactAssessment)
    assert trial_selection_for_result(result) == kwargs["trial_selection"]
    assert load_aag_result(kwargs["run_dir"]) == result



def test_alignment_cross_policy_parent_is_rejected_before_any_new_dispatch(tmp_path):
    web, public, ledger, ordinary = fixture(tmp_path)
    parent = generate_aag(draft_first_task(), **ordinary)
    calls_before = (len(web.calls), len(public.calls))
    record = web.execution_record()
    web.execution_record = lambda: {**record, "profile": "aag_web_execution.v2",
        "trial_profile": "aag_editorial_alignment_trial.v1",
        "source_url_sanitation": "completed_web_search_result_thumbnail_images_openai_static_rsc_1.v1"}
    from pipeline.aag.contracts import AagTrialSelection
    ledger.attach_run("trial-return", max_calls=13, max_tokens=6_000_000)
    with pytest.raises(ValueError, match="cross-policy trials start fresh"):
        generate_aag(alignment_task(), web_client=web, reader_client=public, ledger=ledger,
            run_id="trial-return", run_dir=tmp_path / "trial-return", initial_correction_from_result=parent,
            correction_feedback=["Describe the same woodland."],
            trial_selection=AagTrialSelection(purpose_policy="aag_web_author.v12"))
    assert (len(web.calls), len(public.calls)) == calls_before


@pytest.mark.parametrize("policy", ["aag_web_author.v11", "aag_web_author.v4"])
def test_alignment_v2_parent_cannot_downgrade_to_an_old_policy_before_dispatch(tmp_path, policy):
    from pipeline.aag.contracts import AagTrialSelection
    web, public, ledger, kwargs = alignment_fixture(tmp_path)
    parent = generate_aag(alignment_task(), **kwargs)
    calls_before = (len(web.calls), len(public.calls))
    selection = AagTrialSelection(purpose_policy=policy) if policy == "aag_web_author.v11" else None
    if selection is None:
        web.execution_record = lambda: {"profile": "web", "allow_web": True}
    ledger.attach_run("old-policy-return", max_calls=13, max_tokens=6_000_000)
    with pytest.raises(ValueError, match="cross-policy trials start fresh"):
        generate_aag(task().model_copy(update={"purpose_policy": policy}),
            **{**kwargs, "run_id": "old-policy-return", "run_dir": tmp_path / "old-policy-return",
               "trial_selection": selection}, initial_correction_from_result=parent,
            correction_feedback=["Keep this place impression."])
    assert (len(web.calls), len(public.calls)) == calls_before


@pytest.mark.parametrize("policy", ["aag_web_author.v12", "aag_web_author.v13", "aag_web_author.v14"])
def test_alignment_same_policy_parent_retains_new_correction_shape_and_trial_selection(tmp_path, policy):
    web, public, ledger, kwargs = alignment_fixture(tmp_path, policy=policy)
    parent = generate_aag(alignment_task(policy), **kwargs)
    ledger.attach_run("trial-return", max_calls=13, max_tokens=6_000_000)
    result = generate_aag(alignment_task(policy), **{**kwargs, "run_id": "trial-return", "run_dir": tmp_path / "trial-return"},
        initial_correction_from_result=parent, correction_feedback=["Keep this place impression."])
    assert result.ready and result.initial_parent.result_sha256 == parent.result_sha256
    correction = (web if policy == "aag_web_author.v14" else public).calls[2]["payload"]["correction"]
    assert correction["source_constraints"] == correction["reader_purpose_findings"] == []
    assert correction["origin"]["result_sha256"] == parent.result_sha256
    assert correction["previous_candidate"]["text"] == parent.text
    assert load_aag_result(tmp_path / "trial-return") == result


def test_alignment_reviewer_development_context_is_separate_from_writer_and_private_reader_input():
    from pipeline.aag.prompts import policy_record
    policy = policy_record("aag_web_author.v12")
    assert "Hollow Lantern" not in policy["author"] and "Copperheart" not in policy["author"]
    assert all(name in policy["reader"] and name in policy["checker"]
               for name in ("The Hollow Lantern", "The White Reaches", "The Turning House"))
    assert "A minor watchtower at one end" not in policy["reader"]
    assert "A minor watchtower at one end" in policy["checker"]
    assert "scope significance" in policy["reader"]



def test_alignment_v13_preserves_exact_v12_policy_and_changes_only_calibrated_focus():
    from pipeline.aag.contracts import (
        AagFactAssessmentV2,
        AagReaderAssessmentV2,
        fact_assessment_type,
        reader_assessment_type,
    )
    from pipeline.aag.prompts import (
        AUTHOR_V12_DEMONSTRATIONS,
        CHECKER_V12_INSTRUCTION,
        DEFAULT_PURPOSE_POLICY,
        policy_record,
        policy_sha256,
        requires_no_web_author,
    )
    assert policy_sha256("aag_web_author.v12") == "8715d31597f094ac37d8430e0ff84309acbc062a72e33f420a2da0d7affcea83"
    assert {key: digest(value) for key, value in policy_record("aag_web_author.v12").items()} == {
        "author": "0742d9fa7cc4da2a3cb80a894633fb461cc503ebca0eca3cf4fae16a49e60129",
        "reader": "5f142e62d151c6e6843114bc60ced7f2a8b164850a2b1bec1909e1dd657d2828",
        "checker": "fa0f807a2b5262d976665861a7140ee84911de944c6e90ea7e8ac16b51c78e3f",
        "adjudicator": "898fd1c33d27cd8c3e90f6e1d4883db0e17c5782f59ba0098098c546fed72eea"}
    previous, current = policy_record("aag_web_author.v12"), policy_record("aag_web_author.v13")
    assert previous["adjudicator"] == current["adjudicator"]
    assert current["checker"].startswith(CHECKER_V12_INSTRUCTION)
    assert current["author"].endswith(AUTHOR_V12_DEMONSTRATIONS)
    assert "Concrete scenery does not" in current["reader"]
    assert "Concrete\nscenery does not" in current["author"]
    assert "The inn's dining room is filling again after repairs" in current["reader"]
    assert "fresh plaster bright against its smoke-darkened walls" in current["reader"]
    assert "fresh plaster marks recent repairs" in current["checker"]
    assert "fresh plaster marks recent repairs" not in current["reader"]
    assert "Hollow Lantern" not in current["author"] and "Copperheart" not in current["author"]
    assert reader_assessment_type("aag_web_author.v13") is AagReaderAssessmentV2
    assert fact_assessment_type("aag_web_author.v13") is AagFactAssessmentV2
    assert requires_no_web_author("aag_web_author.v13") and DEFAULT_PURPOSE_POLICY == "aag_web_author.v4"


@pytest.mark.parametrize("grade", ["meets_standard", "below_standard", "not_evaluable"])
def test_alignment_v13_grade_correction_and_cold_verdict_match_v12_semantics(tmp_path, grade):
    from pipeline.aag.contracts import AagFactAssessmentV2, AagReaderAssessmentV2, native_schema
    from pipeline.aag.service import trial_selection_for_result
    selected = alignment_task("aag_web_author.v13")
    web, public, ledger, kwargs = alignment_fixture(tmp_path, grade=grade, policy=selected.purpose_policy)
    result = generate_aag(selected, **kwargs)
    passes = grade == "meets_standard"
    assert result.state == ("ready" if passes else "needs_revision")
    assert len(result.rounds) == (1 if passes else 3) and result.protocol_repairs == {}
    assert all(call["role"].endswith("checker") for call in web.calls)
    assert all(row.reader.schema_version == "aag_web_reader_assessment.v2" and
               row.factual.schema_version == "aag_web_fact_assessment.v2" for row in result.rounds)
    assert web.calls[0]["output_schema"] == native_schema(AagFactAssessmentV2)
    assert public.calls[1]["output_schema"] == native_schema(AagReaderAssessmentV2)
    assert trial_selection_for_result(result) == kwargs["trial_selection"]
    assert load_aag_result(kwargs["run_dir"]) == result
    assert generate_aag(selected, **kwargs) == result
    assert len(result.executions_started) == (3 if passes else 9)
    assert ledger.summary()["reported_or_reserved_tokens"] == (375 if passes else 1125)
    if not passes:
        correction = public.calls[2]["payload"]["correction"]
        assert correction["reader_purpose_findings"][0]["grade"] == grade
        assert correction["source_constraints"] == [] and correction["source_accounts"]["checker"]
        assert "findings" not in correction and correction["previous_candidate"]["text"] == result.text


@pytest.mark.parametrize("policy", ["aag_web_author.v13", "aag_web_author.v14"])
def test_alignment_revision_requires_trial_selector_before_dispatch(tmp_path, policy):
    web, public, _, kwargs = alignment_fixture(tmp_path, policy=policy)
    kwargs.pop("trial_selection")
    with pytest.raises(ValueError, match="explicit frozen selector"):
        generate_aag(alignment_task(policy), **kwargs)
    assert web.calls == public.calls == []


@pytest.mark.parametrize("parent_policy,returned_policy", [
    ("aag_web_author.v12", "aag_web_author.v13"),
    ("aag_web_author.v13", "aag_web_author.v12"),
    ("aag_web_author.v13", "aag_web_author.v14"),
    ("aag_web_author.v14", "aag_web_author.v13"),
])
def test_alignment_v2_family_parent_cannot_change_revision(tmp_path, parent_policy, returned_policy):
    from pipeline.aag.contracts import AagTrialSelection
    web, public, ledger, kwargs = alignment_fixture(tmp_path, policy=parent_policy)
    parent = generate_aag(alignment_task(parent_policy), **kwargs)
    previous_counts = len(web.calls), len(public.calls)
    ledger.attach_run("revision-return", max_calls=13, max_tokens=6_000_000)
    with pytest.raises(ValueError, match="same policy and exact trial selection"):
        generate_aag(alignment_task(returned_policy),
            **{**kwargs, "run_id": "revision-return", "run_dir": tmp_path / "revision-return",
               "trial_selection": AagTrialSelection(purpose_policy=returned_policy)},
            initial_correction_from_result=parent, correction_feedback=["Keep this place impression."])
    assert (len(web.calls), len(public.calls)) == previous_counts


def test_v14_researched_author_changes_only_positive_brief_and_preserves_old_policies():
    from pipeline.aag.contracts import (
        AagFactAssessmentV2,
        AagReaderAssessmentV2,
        AagTrialSelection,
        fact_assessment_type,
        reader_assessment_type,
    )
    from pipeline.aag.prompts import (
        AUTHOR_V2_EXECUTION,
        AUTHOR_V12_DEMONSTRATIONS,
        AUTHOR_V14_PURPOSE,
        DEFAULT_PURPOSE_POLICY,
        V14_PURPOSE_POLICY,
        policy_record,
        policy_sha256,
        requires_no_web_author,
    )
    old, selected = policy_record("aag_web_author.v13"), policy_record(V14_PURPOSE_POLICY)
    assert selected["author"] == AUTHOR_V14_PURPOSE + "\n\n" + AUTHOR_V2_EXECUTION
    assert AUTHOR_V12_DEMONSTRATIONS not in selected["author"]
    assert {key: selected[key] for key in ("reader", "checker", "adjudicator")} == {
        key: old[key] for key in ("reader", "checker", "adjudicator")}
    assert not requires_no_web_author(V14_PURPOSE_POLICY)
    assert DEFAULT_PURPOSE_POLICY == "aag_web_author.v4"
    assert policy_sha256(DEFAULT_PURPOSE_POLICY) == "d8b75f245a95306347f9efbdb9c5659ff092df2c045730b928567bd65c883eaa"
    assert policy_sha256("aag_web_author.v13") == "a30987bd8f1561be5848d2de337bef68e9c0e8963cce0660acef5adafc9af2a0"
    assert AagTrialSelection(purpose_policy=V14_PURPOSE_POLICY).web_execution_profile == "aag_web_execution.v2"
    assert reader_assessment_type(V14_PURPOSE_POLICY) is AagReaderAssessmentV2
    assert fact_assessment_type(V14_PURPOSE_POLICY) is AagFactAssessmentV2
    request = author_request(alignment_task(V14_PURPOSE_POLICY))
    assert set(request["payload"]) == {"task"}
    assert request["output_schema"] == author_request(task())["output_schema"]


@pytest.mark.parametrize("grade,scope", [("meets_standard", "pass"),
    ("below_standard", "pass"), ("meets_standard", "fail")])
def test_v14_web_author_retains_independent_checks_corrections_and_cold_verification(tmp_path, grade, scope):
    from pipeline.aag.prompts import V14_PURPOSE_POLICY
    from pipeline.aag.service import trial_selection_for_result

    web, public, _, kwargs = alignment_fixture(tmp_path, policy=V14_PURPOSE_POLICY, grade=grade, scope=scope)
    selected = alignment_task(V14_PURPOSE_POLICY)
    result = generate_aag(selected, **kwargs, config=AagExecutionConfig(max_corrections=1))
    passed = grade == "meets_standard" and scope == "pass"
    assert result.state == ("ready" if passed else "needs_revision")
    assert len(result.rounds) == (1 if passed else 2)
    assert result.protocol_repairs == {}
    assert all(row.candidate.source_account for row in result.rounds)
    assert all(call["role"].endswith("reader") for call in public.calls)
    assert all(call["role"].endswith(("author", "checker")) for call in web.calls)
    assert all(row.reader.schema_version == "aag_web_reader_assessment.v2" and
        row.factual.schema_version == "aag_web_fact_assessment.v2" for row in result.rounds)
    assert trial_selection_for_result(result) == kwargs["trial_selection"]
    if not passed:
        correction = web.calls[2]["payload"]["correction"]
        assert bool(correction["reader_purpose_findings"]) == (grade == "below_standard")
        assert bool(correction["source_constraints"]) == (scope == "fail")
        assert correction["source_accounts"]["author"] and correction["source_accounts"]["checker"]
    assert load_aag_result(kwargs["run_dir"]) == result
    count = len(web.calls), len(public.calls)
    assert generate_aag(selected, **kwargs, config=AagExecutionConfig(max_corrections=1)) == result
    assert (len(web.calls), len(public.calls)) == count
