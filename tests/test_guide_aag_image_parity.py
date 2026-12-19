"""Both AAG entry points deliver identical requests and actual image bindings.

The native process and wiki HTTP seams are deterministic local fakes. No source
network or model inference is invoked, and scripted grades prove no prose quality.
"""
import json
from pathlib import Path

from test_aag_evaluation import source_payload, style_payload, visible
from test_codex_research_client import Runner, _client
from test_guide_aag_stage import Provider, seed_for
from test_guide_caption import make_run
from test_visual_evidence import _acquisition

from pipeline.ai.codex_research_client import CodexResearchClient
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_aag_commands import run_aag_section
from pipeline.research.guide_aag_stage import AAG_STAGE_PROFILE
from pipeline.research.guide_aag_visual_inputs import load_aag_visual_inputs
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_descriptive import _frame
from pipeline.research.guide_workflow import run_source_ready_at_a_glance
from pipeline.research.inputs import _copy_view
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.visual_evidence import (
    IMAGE_INPUT_PROFILE,
    AagVisualObservationV1,
    ImageApplicabilityV1,
    applicability_digest,
    image_delivery_from_operation,
)


class ImageStageRunner(Runner):
    def __init__(self):
        super().__init__()
        self.observation = None
        self.pixels = []

    def __call__(self, arguments, **kwargs):
        if "exec" in arguments:
            prompt = json.loads(kwargs["input"])
            packet = json.loads(prompt["conversation"][0]["content"])
            terminal = next(row["name"] for row in prompt["enabled_actions"] if row["name"].startswith("submit_"))
            observation = self.observation
            if terminal == "submit_aag_descriptive_notes":
                value = {"notes": [{"key": "view", "kind": "description", "text": observation.text,
                    "spatial_scope": observation.spatial_scope, "evidence_spans": [],
                    "visual_observation_ids": [observation.id]}], "selected_note_keys": ["view"],
                    "orientation": None, "writer_gaps": [], "visual_observations": [observation.model_dump(mode="json")]}
            elif terminal == "submit_aag_descriptive_check":
                value = {"proposal_sha256": packet["proposal_sha256"], "frame_sha256": packet["frame_sha256"],
                    "decisions": [{"note_key": "view", "decision": "approve",
                        "evidence_ids": list(packet_original_records(packet)), "reason": "Scripted scoped pixel check.",
                        "visual_observation_ids": [observation.id]}], "orientation_decision": None, "writer_gaps": []}
            elif terminal == "submit_guide_caption":
                value = {"schema_version": "caption_result.v1", "page_id": packet["page_id"], "assignment_sha256": packet["assignment_sha256"],
                    "text": observation.text, "evidence_ids": [observation.id], "lore_links": [],
                    "writer_gaps": [], "private_rationale": "Scripted same-material parity fixture."}
            elif terminal == "submit_aag_source_review":
                value = source_payload(packet["public_caption"]["text"])
                value.update(schema_version="aag_source_assessment.v2", context_sha256=packet["context_sha256"],
                    profile_sha256=packet["profile_sha256"])
                warrants = [visible(packet["public_caption"]["text"]),
                    {"kind": "visual", "ref_id": observation.id, "image_ids": observation.image_ids}]
                for gate in value["gates"]:
                    gate.update(warrants=warrants, correction_owner=None)
                value["assertions"][0]["warrants"] = warrants
            elif terminal == "submit_aag_style_review":
                value = style_payload(packet["caption"]["text"])
                value["profile_sha256"] = packet["profile_sha256"]
            else:
                raise AssertionError(terminal)
            paths = [Path(arguments[index + 1]) for index, arg in enumerate(arguments[:-1]) if arg == "-i"]
            self.pixels.append([path.read_bytes() for path in paths])
            self.action = {"name": terminal, "arguments": value}
        return super().__call__(arguments, **kwargs)


def test_optional_images_have_equal_final_requests_and_real_byte_bindings_in_both_aag_flows(tmp_path, monkeypatch):
    acquisition, shared, _ = _acquisition(tmp_path)
    asset = acquisition.acquire("File:Test.png", operation_id="parity-source")
    raw = shared.get_raw(asset.bytes_sha256)
    runners = [ImageStageRunner(), ImageStageRunner()]
    auth = tmp_path / "shared-native-client"
    auth.mkdir()
    first, _, _ = _client(auth, monkeypatch, runners[0], image_input_profile=IMAGE_INPUT_PROFILE)
    second_ledger = CodexCampaignLedger(tmp_path / "isolated-subscription.json", "test", max_calls=20, max_tokens=100000)
    second = CodexResearchClient(second_ledger, executable=first.executable, runner=runners[1],
        input_counter=lambda body: 100, image_input_profile=IMAGE_INPUT_PROFILE)
    runs = []
    for name, client in zip(("full", "isolated"), (first, second), strict=True):
        folder = tmp_path / name
        folder.mkdir()
        run = make_run(folder, Provider())
        client.ledger.attach_run(run.run_id, max_calls=20, max_tokens=100000)
        run.client, run.ledger = client, client.ledger
        run.manifest["frozen"]["aag_stage_profile"] = AAG_STAGE_PROFILE
        # Shared content-addressed storage gives both valid inputs the same real
        # physical address. No request hash or file path is normalized away.
        _copy_view(run.library.store, shared, run.library.source_view)
        run.sources.store = shared
        run.library.store = shared
        run.sources.wiki.store = shared
        runs.append(run)
    try:
        seed = seed_for(runs[0])
        eid = next(iter(seed.accepted_originals))
        app = ImageApplicabilityV1(image_id=asset.id, frame_sha256=digest(_frame(seed.basis)),
            depiction_key=seed.basis.inventory.depiction_key, subject=seed.basis.metadata.name,
            spatial_scope="The fixture view only.", location_evidence_ids=[eid], opening_evidence_ids=[eid],
            depiction_evidence_ids=["metadata:" + asset.metadata_sha256 +
                "#/query/pages/0/revisions/0/slots/main/content"], status="qualified",
            reason="Mock identified source for request parity, not real-world qualification.")
        observation = AagVisualObservationV1(id="parity-view", image_ids=[asset.id],
            text="A teal surface fills the view.", subject=seed.basis.metadata.name,
            spatial_scope=app.spatial_scope, use_qualification="This one view only.",
            applicability_sha256=applicability_digest([asset.id], [app]))
        for runner in runners:
            runner.observation = observation
        manifest = tmp_path / "visual-input.json"
        manifest.write_bytes(canonical_bytes({"schema_version": "aag_visual_input.v1", "store_path": str(shared.root),
            "image_assets": [asset.model_dump(mode="json")], "image_applicabilities": [app.model_dump(mode="json")]}))
        visual = load_aag_visual_inputs(manifest, seed=seed)
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.export_aag_seed", lambda run, basis: seed)
        full = run_source_ready_at_a_glance(runs[0], seed.basis, visual_input=visual)
        monkeypatch.setattr("pipeline.research.stage._prepare", lambda *a, **kw: runs[1])
        monkeypatch.setattr("pipeline.research.guide_aag_inputs.prepare_seed_source", lambda seed, path: path)
        isolated = run_aag_section(seed, runs[1].directory, client=second, ledger=second.ledger,
            run_id=runs[1].run_id, config=runs[1].config, visual_inputs=visual)
        assert full.review.passed and isolated["complete"], isolated
        requests = [[json.loads(path.read_bytes()) for path in sorted(
            run.directory.glob("model-operations/*/codex-request.json"))] for run in runs]
        assert len(requests[0]) == len(requests[1]) == 5
        assert requests[0] == requests[1]  # Complete host, bridge, schema, settings and fingerprints.
        assert runners[0].pixels == runners[1].pixels == [[raw], [raw], [], [raw], []]
        receipts = []
        for run in runs:
            receipts.append([image_delivery_from_operation(run.directory, request["operation_id"])
                for request in requests[0] if "input_images" in request["host_request"]])
        assert receipts[0] == receipts[1] and len(receipts[0]) == 3
        assert all(item.attachments[0].bytes_sha256 == asset.bytes_sha256 for item in receipts[0])
    finally:
        for run in runs:
            run.sources.close()
