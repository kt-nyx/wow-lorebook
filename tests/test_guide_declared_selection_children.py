"""Missing navigation files use only the declared native selection consumer."""
import json
from dataclasses import asdict
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_selection_derivation import fixture, rank_wrapper

from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_inputs import _declared_selection_children, _Phase, _Root
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import canonical_bytes, digest


def saved_selector(tmp_path, monkeypatch, *, fault=None, wrapper=False):
    value = fixture(tmp_path, monkeypatch)
    ref = value.predecessor.proposal
    raw = json.loads((value.directory / ref.path).read_bytes())
    raw["header"]["schema_version"] = "SelectionProposal.v1"
    child = PageMetadata("instance-school", "instance", "The School", "https://warcraft.wiki.gg/wiki/The_School",
        parent_zone_id="zone-grove", instance_type="dungeon")
    packet = json.loads(raw["history"][0]["content"])
    packet["child_guides"] = [asdict(child)]
    if fault == "missing_key":
        packet.pop("child_guides")
    elif fault == "wrong_page":
        raw["header"]["subject_id"] = "zone-elsewhere"
    elif fault == "wrong_parent":
        packet["child_guides"][0]["parent_zone_id"] = "zone-elsewhere"
    elif fault == "duplicate":
        packet["child_guides"].append(packet["child_guides"][0])
    raw["history"][0]["content"] = json.dumps(packet)
    data = canonical_bytes(raw)
    (value.directory / ref.path).write_bytes(data)
    manifest = json.loads((value.directory / "run-manifest.json").read_bytes())
    manifest["artifacts"][ref.path] = sha256(data).hexdigest()
    (value.directory / "run-manifest.json").write_bytes(canonical_bytes(manifest))
    value.predecessor = value.predecessor.model_copy(update={"proposal": GuideArtifactBinding(root_id=ref.root_id,
        path=ref.path, raw_sha256=sha256(data).hexdigest(), canonical_payload_sha256=digest(raw), json_member=None)})
    if wrapper:
        value = rank_wrapper(value, defect=fault if fault in {"producer_hash", "host_hash", "producer_path"} else None)

    # Producer protocol authentication is separately covered by the connected
    # native/cold case. Here byte bindings, declared namespace and scope are real.
    def completed(root, path, *, origin=None):
        artifact = root.read(path, manifested=True)[0]
        body = json.loads(artifact["history"][0]["content"])
        return _Phase(root, path, artifact, body, frozenset(), tuple(artifact["history"]))

    monkeypatch.setattr("pipeline.research.guide_correction_inputs._completed_phase", completed)
    root = _Root("lineage", value.directory)
    bundle = SimpleNamespace(producers=SimpleNamespace(selection_proposal=value.predecessor.proposal), native_origins={})
    return bundle, root, child


@pytest.mark.parametrize("wrapper", [False, True])
def test_exact_declared_native_or_rank_wrapper_preserves_configured_child(tmp_path, monkeypatch, wrapper):
    bundle, root, child = saved_selector(tmp_path, monkeypatch, wrapper=wrapper)
    children = _declared_selection_children(bundle, parent=root, page_id="zone-grove",
        roots={"lineage": root}, artifact_roots={"lineage": root.path})
    assert children == (child,)
    assert children[0].id == "instance-school" and children[0].instance_type == "dungeon"


@pytest.mark.parametrize("fault", ["missing_key", "wrong_page", "wrong_parent", "duplicate",
    "producer_hash", "host_hash", "producer_path"])
def test_declared_children_reject_missing_scope_and_changed_wrapper_proof(tmp_path, monkeypatch, fault):
    bundle, root, _ = saved_selector(tmp_path, monkeypatch, fault=fault,
        wrapper=fault in {"producer_hash", "host_hash", "producer_path"})
    with pytest.raises((ValueError, FileNotFoundError)):
        _declared_selection_children(bundle, parent=root, page_id="zone-grove",
            roots={"lineage": root}, artifact_roots={"lineage": root.path})


def test_unbound_selection_or_unknown_native_namespace_has_no_child_fallback(tmp_path, monkeypatch):
    bundle, root, _ = saved_selector(tmp_path, monkeypatch)
    bundle.native_origins = {"lineage": "unknown-native-root"}
    with pytest.raises(KeyError):
        _declared_selection_children(bundle, parent=root, page_id="zone-grove",
            roots={"lineage": root}, artifact_roots={"lineage": root.path})
    bundle.producers.selection_proposal = None
    with pytest.raises(ValueError, match="missing_declared_selection"):
        _declared_selection_children(bundle, parent=root, page_id="zone-grove", roots={}, artifact_roots={})
