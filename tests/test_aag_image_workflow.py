"""Image workflow behavior with HTTP fixtures and acknowledged native stubs."""
import io
import json
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from pipeline.aag import image_collection as collection
from pipeline.aag import image_workflow as workflow
from pipeline.aag.contracts import AagDepiction, AagSafetyContext, AagSubject, AagTask
from pipeline.research.runtime import atomic_json


def setup_workflow(monkeypatch, tmp_path, *, empty=False, image_count=4, initial_empty=False, blocked_first=False,
        coverage_gap=False, repair_fails=False, legacy_gap=False, final_reject=False, discovery_source_pages=None):
    task = AagTask(subject=AagSubject(id="zone-fixture-place", name="Fixture Place", kind="zone"),
        depiction=AagDepiction(id="opening", label="Persistent Retail opening"))
    safety = AagSafetyContext.minimal_for(task)
    target = {"subject_id": task.subject.id, "depiction_id": "opening", "status": "confirmed",
        "incarnation": "Retail redesign", "physical_state": "Stone hills and dark woodland",
        "sources": [{"id": "reference", "url": "https://reference.test/zone", "support": "Redesign is persistent"}]}
    discovery = {"target_state": target, "source_pages": discovery_source_pages or ["https://source.test/gallery"],
        "coverage_questions": ["Does the set establish the terrain and woodland?"], "uncertainties": []}
    if empty:
        html = b"<html>No files offered</html>"
    else:
        html = ('<html><h1>Fixture Place</h1>' + ''.join(
            f'<figure><a href="https://cdn.test/scenery-{i}.png"><img alt="Place scenery" src="https://cdn.test/scenery-{i}.png"></a></figure>'
            for i in range(image_count)) + '</html>').encode()
    images = {}
    for i in range(image_count):
        buffer = io.BytesIO()
        Image.new("RGB", (320, 200), ((20 * i) % 256, i % 256, 40)).save(buffer, "PNG")
        images[f"/scenery-{i}.png"] = buffer.getvalue()
    fetched = []

    def http(request):
        fetched.append(str(request.url))
        is_page = request.url.host == "source.test"
        if request.url.path == "/empty":
            return httpx.Response(403 if blocked_first else 200, content=b"<html>No offered pictures</html>",
                headers={"content-type": "text/html"})
        return httpx.Response(200, content=html if is_page else images[request.url.path],
            headers={"content-type": "text/html" if is_page else "image/png"})

    collector = collection.ImageCollector(tmp_path, resolver=lambda host: ["93.184.216.34"],
        transport=httpx.MockTransport(http))
    # Simulate root's already acquired page; orchestration must reuse this ID.
    collector.collect_page("https://source.test/gallery", "page-01")
    monkeypatch.setattr(workflow, "ImageCollector", lambda *args, **kwargs: collector)
    records, calls, verified = {}, [], []

    def verify(receipt_path, *, expected_request_fingerprint):
        verified.append(str(receipt_path))
        result = records[str(receipt_path)]
        assert expected_request_fingerprint == result.request_fingerprint
        return result

    monkeypatch.setattr(workflow, "verify_saved_web_session", verify)
    # The transport has independent native-proof tests. Here retain every pack
    # association/derivative/native-value check while replacing only cold transport.
    actual_freeze = collection.freeze_pack
    monkeypatch.setattr(workflow, "freeze_pack", lambda **kwargs: actual_freeze(**kwargs, verify_native=False))
    monkeypatch.setattr(workflow, "verify_frozen_pack", lambda pack, **kwargs:
        collection.verify_frozen_pack(pack, verify_native=False, **kwargs))

    class Native:
        max_input_tokens = 60_000
        max_output_tokens = 10_000

        def run_json(self, **kwargs):
            # A historical saved host gap occurred before final review existed
            # for local_only proposals. Reproduce that retained input to exercise
            # the already-supported explicit repair API without changing native
            # inspection values or buying an extra initial final-review call.
            if (legacy_gap and kwargs["role"] == "set_review"
                    and not (tmp_path / "image-selection-repair-assignment.json").exists()):
                path = tmp_path / "image-collection-status.json"
                atomic_json(path, {"status": "gap", "phase": "inspection",
                    "reason": "Pixel inspection did not establish a sufficient whole-place selection"})
                raise workflow.ImageCollectionGap("Saved legacy provisional gap", phase="inspection", report_path=path)
            calls.append(kwargs)
            role, payload = kwargs["role"], kwargs["payload"]
            if role == "discovery":
                value = {**discovery, "source_pages": ["https://unavailable.test/empty"]} if initial_empty and "host_acquisition_feedback" not in payload else discovery
            elif role == "candidate_selection":
                limit = kwargs["output_schema"]["properties"]["candidate_ids"]["maxItems"]
                value = {"candidate_ids": [row["candidate_id"] for row in payload["candidate_inputs"][:limit]],
                    "reason": "Select offered setting leads for actual pixel inspection", "uncertainties": []}
            elif role == "inspection":
                ids = [row["inspection_id"] for row in payload["image_inputs"]]
                decisions = [{"image_id": id, "status": "accepted", "source_kind": "screenshot",
                    "visible_scope": "Woodland and hills", "identity_support": "Offered in place gallery",
                    "version_support": "Matches target reference", "safe_for_writer": True,
                    "crop_box": [10, 5, 300, 190], "reason": "Scenery remains after peripheral crop"}
                    for id in ids]
                previous = payload["previous_inspections"]
                selected = [previous[0]["inspected_image_id"] if previous else ids[0]]
                if "selection_repair" in payload:
                    selected.append(ids[0])
                insufficient = coverage_gap and (repair_fails or "selection_repair" not in payload)
                value = {"inspections": decisions, "selection": {
                    "status": "local_only" if insufficient else "sufficient", "selected_ids": selected,
                    "material_gaps": ["A material setting contrast is not shown"] if insufficient else [],
                    "reason": "Repeated terrain provides a whole-place visual basis"} if payload["final_batch"] else None}
            else:
                assert role == "set_review"
                rejected = final_reject or (repair_fails and payload["selection"]["status"] != "sufficient")
                value = {"status": "local_only" if rejected else "sufficient", "image_ids": [row["inspection_id"] for row in payload["image_inputs"]],
                    "objections": ["Only one incidental setting is established"] if rejected else [], "reason": "Representative static terrain"}
            model = {"discovery": workflow.ImageDiscoveryDecision,
                     "candidate_selection": workflow.ImageCandidateShortlist,
                     "inspection": workflow.ImageInspectionBatch,
                     "set_review": workflow.ImageSetReviewDecision}[role]
            value = model.model_validate(value).model_dump(mode="json")
            directory = tmp_path / "model-operations" / kwargs["operation_id"]
            receipt = directory / "codex-response-receipt.json"
            attachments = [{"bytes_sha256": row["asset"]["bytes_sha256"]}
                           for row in kwargs.get("input_images", [])]
            atomic_json(receipt, {"image_delivery": {"attachments": attachments}})
            atomic_json(directory / "codex-request.json", {"operation_id": kwargs["operation_id"],
                "role": role, "payload": payload})
            atomic_json(directory / "codex-web-result.json", {"request_fingerprint": "a" * 64, "value": value})
            result = SimpleNamespace(value=value, usage={"input_tokens": 100, "output_tokens": 50},
                receipt_path=receipt, request_fingerprint="a" * 64)
            records[str(receipt)] = result
            return result

    client = Native()
    kwargs = dict(discovery_client=client, image_client=client, selection_client=client,
        ledger=object(), run_id="fixture-run", run_dir=tmp_path)
    return task, safety, kwargs, calls, fetched, verified


def test_actual_crop_set_review_and_resume(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    kwargs["opportunity_id"] = "fixture-place-correction-02"
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert [call["role"] for call in calls] == ["discovery", "candidate_selection", "inspection", "inspection", "set_review"]
    assert all(call["operation_id"].startswith("fixture-place-correction-02-") for call in calls)
    assert len([url for url in fetched if url == "https://source.test/gallery"]) == 1
    assert pack.pages[0].id == "page-01"
    assert len(pack.inspection_views) == 4
    assert pack.images[0].crop_box == (10, 5, 300, 190)
    assert (pack.images[0].width, pack.images[0].height) == (290, 185)
    assert pack.images[0].bytes_sha256 != pack.inspection_views[0].bytes_sha256
    review = calls[-1]
    assert review["input_images"][0]["asset"]["bytes_sha256"] == pack.images[0].bytes_sha256
    assert review["payload"]["target_state"] == pack.target_state.model_dump(mode="json")
    assert review["payload"]["image_inputs"][0]["inspection_id"] == pack.images[0].id
    assert review["payload"]["image_inputs"][0]["source_page"] == "https://source.test/gallery"
    assert review["payload"]["image_inputs"][0]["original_width"] == 320
    assert all(len(call.get("input_images", [])) <= 3 for call in calls)
    assert all(call["reservation_tokens"] == 70_000 for call in calls if call["role"] != "discovery")
    assert len(verified) == 5
    again = workflow.collect_image_pack(task, safety, **kwargs)
    assert again == pack
    assert len(calls) == 5


def test_source_gap_is_terminal_without_extra_calls(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path, empty=True)
    with pytest.raises(workflow.ImageCollectionGap) as error:
        workflow.collect_image_pack(task, safety, **kwargs)
    assert error.value.phase == "discovery_continuation"
    assert json.loads(error.value.report_path.read_bytes())["status"] == "gap"
    with pytest.raises(workflow.ImageCollectionGap):
        workflow.collect_image_pack(task, safety, **kwargs)
    assert [call["role"] for call in calls] == ["discovery", "discovery"]


def invalid_final_selection(kwargs, tmp_path, *, repair_invalid=False):
    native = kwargs["image_client"]
    invoke = native.run_json
    def call(**request):
        result = invoke(**request)
        payload = request["payload"]
        if request["role"] == "inspection" and payload["final_batch"] and (
                repair_invalid or "structural_clarification" not in payload):
            result.value["selection"]["material_gaps"] = ["Exact capture date remains uncertain"]
            atomic_json(result.receipt_path.parent / "codex-web-result.json",
                {"request_fingerprint": result.request_fingerprint, "value": result.value})
        return result
    native.run_json = call


def test_final_structural_clarification_keeps_raw_and_allows_only_seventh_call(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path, image_count=12)
    invalid_final_selection(kwargs, tmp_path)
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert len(calls) == 7
    original = next(call for call in calls if call["operation_id"].endswith("inspection-03"))
    repair = next(call for call in calls if call["operation_id"].endswith("inspection-03-structure-repair-01"))
    assert repair["input_images"] == original["input_images"]
    assert repair["deadline"] == original["deadline"] == calls[-1]["deadline"]
    for key in ("target_state", "previous_inspections", "image_inputs", "final_batch"):
        assert repair["payload"][key] == original["payload"][key]
    assert repair["payload"]["structural_clarification"]["original_invalid_value"]["selection"]["material_gaps"]
    assert "validation_error" in repair["payload"]["structural_clarification"]
    assert "Ordinary inhabitants or armed guards" in repair["instructions"]
    assert len(pack.stage_operations) == 7
    assert all(row.operation_id == repair["operation_id"] for row in pack.inspections[-3:])
    raw_path = tmp_path / "workflow-records" / (original["operation_id"] + ".json")
    assert json.loads(raw_path.read_bytes())["value"]["selection"]["material_gaps"]
    assert workflow.collect_image_pack(task, safety, **kwargs) == pack
    assert len(calls) == 7


def test_invalid_clarification_stops_and_exact_resume_does_not_buy_another(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    invalid_final_selection(kwargs, tmp_path, repair_invalid=True)
    for attempt in range(2):
        with pytest.raises(ValueError, match="Sufficient set needs"):
            workflow.collect_image_pack(task, safety, **kwargs)
    repairs = [call for call in calls if "structure-repair" in call["operation_id"]]
    assert len(repairs) == 1
    assert not (tmp_path / "accepted-image-pack.json").exists()


def typo_final_decision(kwargs, *, selected=False, unsafe=True):
    native = kwargs["image_client"]
    invoke = native.run_json
    def call(**request):
        result = invoke(**request)
        if request["role"] == "inspection" and request["payload"]["final_batch"]:
            decision = result.value["inspections"][0]
            decision.update(image_id=decision["image_id"] + "f",
                status="rejected" if unsafe else "accepted", safe_for_writer=not unsafe)
            if selected:
                result.value["selection"]["selected_ids"] = [decision["image_id"]]
            atomic_json(result.receipt_path.parent / "codex-web-result.json",
                {"request_fingerprint": result.request_fingerprint, "value": result.value})
        return result
    native.run_json = call


def test_unused_rejected_typo_stays_raw_without_binding_or_new_call(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    typo_final_decision(kwargs)
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert len(calls) == 5 and len(pack.inspections) == 3
    assert all(row.decision.image_id == row.inspected_image_id for row in pack.inspections)
    warning = json.loads((tmp_path / "image-inspection-binding-warnings.json").read_bytes())
    assert len(warning["warnings"]) == 2
    wrong_id = warning["warnings"][0]["decision"]["image_id"]
    assert wrong_id not in [row.inspected_image_id for row in pack.inspections]
    assert wrong_id not in pack.selection.selected_ids
    assert workflow.collect_image_pack(task, safety, **kwargs) == pack
    assert len(calls) == 5


@pytest.mark.parametrize("selected,unsafe", [(True, True), (False, False)])
def test_unknown_selected_or_accepted_id_cannot_be_admitted(monkeypatch, tmp_path, selected, unsafe):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    typo_final_decision(kwargs, selected=selected, unsafe=unsafe)
    with pytest.raises(workflow.ImageCollectionGap, match="unknown accepted, safe or selected"):
        workflow.collect_image_pack(task, safety, **kwargs)
    assert not (tmp_path / "accepted-image-pack.json").exists()
    assert len(calls) == 4


def test_inspection_decisions_bind_by_id_when_returned_in_another_order(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    native, invoke = kwargs["image_client"], kwargs["image_client"].run_json
    def call(**request):
        result = invoke(**request)
        if request["role"] == "inspection":
            result.value["inspections"].reverse()
            atomic_json(result.receipt_path.parent / "codex-web-result.json",
                {"request_fingerprint": result.request_fingerprint, "value": result.value})
        return result
    native.run_json = call
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert [row.inspected_image_id for row in pack.inspections] == [view.id for view in pack.inspection_views]
    assert len(calls) == 5


def test_metadata_shortlist_selects_before_download_and_is_exact_enum(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path, image_count=12)
    native, invoke = kwargs["selection_client"], kwargs["selection_client"].run_json
    selected = []
    def call(**request):
        result = invoke(**request)
        if request["role"] == "candidate_selection":
            assert not request.get("input_images")
            rows = request["payload"]["candidate_inputs"]
            assert len(rows) == 12
            assert request["output_schema"]["properties"]["candidate_ids"]["items"]["enum"] == [row["candidate_id"] for row in rows]
            assert "https://cdn.test" not in json.dumps(request["payload"])
            assert all(len(row["nearby_source_context"]) <= 600 for row in rows)
            selected.extend(row["candidate_id"] for row in rows[-2:])
            result.value["candidate_ids"] = selected[:]
            atomic_json(result.receipt_path.parent / "codex-web-result.json",
                {"request_fingerprint": result.request_fingerprint, "value": result.value})
        return result
    native.run_json = call
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert [original.candidate_id for original in pack.originals] == selected
    assert len([url for url in fetched if url.startswith("https://cdn.test/")]) == 2
    assert [view.id for view in pack.inspection_views] == ["inspection-01", "inspection-02"]
    assert all("nearby_source_context" in row for call in calls if call["role"] in {"inspection", "set_review"}
               for row in call["payload"]["image_inputs"])


@pytest.mark.parametrize("blocked_first", [False, True])
def test_empty_host_pool_gets_only_one_continuation_with_same_deadline(monkeypatch, tmp_path, blocked_first):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path,
        image_count=12, initial_empty=True, blocked_first=blocked_first)
    invalid_final_selection(kwargs, tmp_path)
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert len(calls) == len(pack.stage_operations) == 8
    discoveries = [call for call in calls if call["role"] == "discovery"]
    assert len(discoveries) == 2
    assert "host_acquisition_feedback" in discoveries[1]["payload"]
    assert len(set(call["deadline"] for call in calls)) == 1
    assert workflow.collect_image_pack(task, safety, **kwargs) == pack
    assert len(calls) == 8


def test_metadata_selector_cannot_invent_a_candidate_id(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    native, invoke = kwargs["selection_client"], kwargs["selection_client"].run_json
    def call(**request):
        result = invoke(**request)
        if request["role"] == "candidate_selection":
            result.value["candidate_ids"] = ["unoffered-id"]
            atomic_json(result.receipt_path.parent / "codex-web-result.json",
                {"request_fingerprint": result.request_fingerprint, "value": result.value})
        return result
    native.run_json = call
    with pytest.raises(workflow.ImageCollectionGap, match="exact nonempty offered"):
        workflow.collect_image_pack(task, safety, **kwargs)
    assert not any(url.startswith("https://cdn.test/") for url in fetched)


def test_one_explicit_targeted_selection_repair_uses_remaining_attempts_and_deadline(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path,
        image_count=12, coverage_gap=True, legacy_gap=True)
    with pytest.raises(workflow.ImageCollectionGap):
        workflow.collect_image_pack(task, safety, **kwargs)
    original_gap = json.loads((tmp_path / "image-collection-status.json").read_bytes())
    assert len(calls) == 5
    pack = workflow.collect_image_pack(task, safety, repair_selection=True, **kwargs)
    assert len(calls) == len(pack.stage_operations) == 8
    assert len(pack.originals) == 12 and len(pack.inspections) == 12
    assignment = json.loads((tmp_path / "image-selection-repair-assignment.json").read_bytes())
    assert assignment["original_gap"] == original_gap
    assert assignment["original_inspection"]["selection"]["status"] == "local_only"
    assert len(set(call["deadline"] for call in calls)) == 1
    extra = next(call for call in calls if call["operation_id"].endswith("selection-repair-candidates-01"))
    offered = {row["candidate_id"] for row in extra["payload"]["candidate_inputs"]}
    assert not offered & set(assignment["attempted_candidate_ids"])
    assert extra["output_schema"]["properties"]["candidate_ids"]["maxItems"] == 3
    assert any(image.id in {"inspection-10", "inspection-11", "inspection-12"} for image in pack.images)
    assert workflow.collect_image_pack(task, safety, **kwargs) == pack
    assert len(calls) == 8


def test_targeted_repair_remains_terminal_when_new_scenes_do_not_resolve_gap(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path,
        image_count=12, coverage_gap=True, repair_fails=True, legacy_gap=True)
    with pytest.raises(workflow.ImageCollectionGap):
        workflow.collect_image_pack(task, safety, **kwargs)
    with pytest.raises(workflow.ImageCollectionGap):
        workflow.collect_image_pack(task, safety, repair_selection=True, **kwargs)
    assert len(calls) == 8
    with pytest.raises(workflow.ImageCollectionGap):
        workflow.collect_image_pack(task, safety, repair_selection=True, **kwargs)
    assert len(calls) == 8
    assert not (tmp_path / "accepted-image-pack.json").exists()


def test_targeted_repair_cannot_start_without_saved_coverage_gap(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    with pytest.raises(workflow.ImageCollectionError, match="already saved"):
        workflow.collect_image_pack(task, safety, repair_selection=True, **kwargs)
    assert not calls


def test_full_catalog_reaches_both_selectors_without_72_lead_sampling(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path,
        image_count=84, coverage_gap=True, legacy_gap=True)
    with pytest.raises(workflow.ImageCollectionGap):
        workflow.collect_image_pack(task, safety, **kwargs)
    initial = next(call for call in calls if call["role"] == "candidate_selection")
    checkpoint = json.loads((tmp_path / "image-acquisition-checkpoint.json").read_bytes())
    candidates = workflow._rank_candidates(
        [collection.ImageCandidate.model_validate(row) for row in checkpoint["candidates"]], task.subject.name)
    full_ids = {candidate.id for candidate in candidates}
    assert len(full_ids) == 84
    initial_ids = {row["candidate_id"] for row in initial["payload"]["candidate_inputs"]}
    assert initial_ids == full_ids
    pack = workflow.collect_image_pack(task, safety, repair_selection=True, **kwargs)
    extra = next(call for call in calls if call["operation_id"].endswith("selection-repair-candidates-01"))
    assignment = json.loads((tmp_path / "image-selection-repair-assignment.json").read_bytes())
    extra_ids = {row["candidate_id"] for row in extra["payload"]["candidate_inputs"]}
    assert len(extra_ids) == 75
    assert extra_ids == full_ids - set(assignment["attempted_candidate_ids"])
    assert set(extra["output_schema"]["properties"]["candidate_ids"]["items"]["enum"]) == extra_ids
    assert len(pack.originals) == 12
    assert len(calls) == 8


def test_local_only_proposal_reaches_independent_review_without_rewriting_verdict(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path, coverage_gap=True)
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert pack.selection.status == "local_only"
    assert pack.selection.material_gaps == ["A material setting contrast is not shown"]
    assert pack.review.status == "sufficient"
    assert calls[-1]["role"] == "set_review"
    assert calls[-1]["payload"]["selection"] == pack.selection.model_dump(mode="json")
    assert len(calls) == 5
    collection.verify_frozen_pack(pack, verify_native=False)


def test_independent_final_rejection_still_blocks_nonempty_local_only_proposal(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path,
        coverage_gap=True, final_reject=True)
    with pytest.raises(workflow.ImageCollectionGap, match="Independent review did not accept"):
        workflow.collect_image_pack(task, safety, **kwargs)
    assert calls[-1]["role"] == "set_review"
    assert len(calls) == 5
    assert not (tmp_path / "accepted-image-pack.json").exists()


def test_ranking_keeps_gallery_originals_and_discards_page_chrome():
    from pipeline.aag.image_contracts import ImageCandidate

    def candidate(id, filename, *, page="press", heading="Modern game", association="data-preview"):
        return ImageCandidate(id=id, source_page_id=page, source_page_sha256="a" * 64,
            source_page_url="https://source.test/" + ("fixture-place" if page == "gallery" else "press-kit"),
            asset_url="https://cdn.test/files/" + filename, occurrence="element-1/" + association,
            association=association, heading=heading)

    rows = [candidate("full", "Fixture_Place_hall.jpg"),
        candidate("thumb", "Fixture_Place_hall.jpg", association="data-src"),
        candidate("armor", "Class_All_Armor.jpg"),
        candidate("map", "map_Fixture_Place.jpg", page="gallery"),
        candidate("loading", "LoadingScreen_Fixture_Place.jpg", page="gallery"),
        candidate("scene", "WoWScrnShot_1234.jpg", page="gallery", association="href"),
        candidate("scene-thumb", "WoWScrnShot_1234-200x130.jpg", page="gallery", association="src"),
        candidate("icon", "icons/Fixture_Place.jpg", page="gallery"),
        candidate("local-name", "Sentinel-Hill-Cataclysm.jpg", page="other", heading="Travel photograph", association="href")]
    ranked = workflow._rank_candidates(rows, "Fixture Place")
    assert {item.id for item in ranked} == {"full", "scene", "armor", "local-name"}


def test_bitmap_ranking_excludes_wiki_file_html_and_keeps_largest_offered_rendition():
    from pipeline.aag.image_contracts import ImageCandidate
    def candidate(identifier, url, association="srcset"):
        return ImageCandidate(id=identifier, source_page_id="observed-page", source_page_sha256="a" * 64,
            source_page_url="https://wiki.test/wiki/Example", asset_url=url,
            occurrence="element-1/" + association, association=association, heading="Example")
    rows = [candidate("description", "https://wiki.test/wiki/File:Regional_rain.jpg", "href"),
        candidate("index-description", "https://wiki.test/w/index.php?title=File%3ARegional_rain.jpg", "href"),
        candidate("small", "https://wiki.test/images/thumb/Regional_rain.jpg/320px-Regional_rain.jpg?v=small"),
        candidate("large", "https://wiki.test/images/thumb/Regional_rain.jpg/640px-Regional_rain.jpg?v=original-signature"),
        candidate("other", "https://wiki.test/images/thumb/Different_view.png/700px-Different_view.png")]
    ranked = workflow._rank_candidates(rows, "Example")
    assert {row.id for row in ranked} == {"large", "other"}
    assert next(row.asset_url for row in ranked if row.id == "large") == rows[3].asset_url
    assert rows[0].asset_url.endswith("File:Regional_rain.jpg")


def prepare_cached_discovery_and_ids(task, kwargs, tmp_path):
    collector = workflow.ImageCollector(tmp_path)
    page = collector.collect_page("https://source.test/gallery", "page-01")
    candidates = workflow._rank_candidates(collector.extract_candidates(page), task.subject.name)
    request = workflow.discovery_request(subject_id=task.subject.id, name=task.subject.name,
        kind=task.subject.kind, depiction_id=task.depiction.id, target=task.depiction.label)
    native = kwargs["discovery_client"].run_json(operation_id="retained-discovery", role="discovery", **request)
    atomic_json(tmp_path / "workflow-records" / "imported-discovery.json", {
        "value": native.value, "usage": native.usage, "receipt_path": str(native.receipt_path),
        "request_fingerprint": native.request_fingerprint})
    return [candidate.id for candidate in candidates[:3]], native.value


def test_explicit_cached_leads_skip_picker_but_keep_pixel_and_final_web_qualification(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path,
        discovery_source_pages=["https://prior.test/old-gallery"])
    identifiers, original_discovery = prepare_cached_discovery_and_ids(task, kwargs, tmp_path)
    original_value = json.loads(json.dumps(original_discovery))
    kwargs.update(cached_candidate_ids=identifiers, cached_source_pages=["https://source.test/gallery"])
    kwargs["image_client"].allow_web = True
    before = len(calls)
    pack = workflow.collect_image_pack(task, safety, **kwargs)
    assert [call["role"] for call in calls[before:]] == ["inspection", "set_review"]
    assert all(call["reservation_tokens"] == 2_500_000 for call in calls[before:])
    assert all("at most three searches and four page opens" in call["instructions"] for call in calls[before:])
    assert not any(op.role == "candidate_selection" for op in pack.stage_operations)
    identity = json.loads((tmp_path / "image-workflow-identity.json").read_bytes())
    assert identity["candidate_origin"] == "explicit_cached_candidates"
    assert identity["cached_candidate_ids"] == identifiers
    assert identity["cached_source_pages"] == ["https://source.test/gallery"]
    assert original_discovery == original_value
    assert original_discovery["source_pages"] == ["https://prior.test/old-gallery"]
    assert not any(url.startswith("https://prior.test/") for url in fetched)
    assert workflow.collect_image_pack(task, safety, **kwargs) == pack
    assert len(calls) == before + 2


def test_cached_mode_refuses_unobserved_ids_and_source_pages_without_cached_ids(monkeypatch, tmp_path):
    task, safety, kwargs, calls, fetched, verified = setup_workflow(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="require cached candidate IDs"):
        workflow.collect_image_pack(task, safety, cached_source_pages=["https://source.test/gallery"], **kwargs)
    prepare_cached_discovery_and_ids(task, kwargs, tmp_path)
    before = len(calls)
    with pytest.raises(workflow.ImageCollectionGap, match="exact nonempty offered"):
        workflow.collect_image_pack(task, safety, cached_candidate_ids=["unobserved"], **kwargs)
    assert len(calls) == before
    assert not (tmp_path / "accepted-image-pack.json").exists()
