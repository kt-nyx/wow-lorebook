from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest
from test_guide_approval_runtime import unit_catalog as unit_catalog

from pipeline.addon.package_runtime import _lua_literal, _runtime_data, package_runtime


def bundle_files() -> dict[str, bytes]:
    zone = {
        "schema_version": "zone_guide.v2", "zone_id": "zone-valley", "name": "Valley",
        "wiki_url": "https://warcraft.wiki.gg/wiki/Valley", "at_a_glance": {"text": "A valley."},
        "currently": {"text": "The mill stands quiet."},
        "history_sections": [{"id": "mill", "heading": "The mill", "body": {"text": "A mill was built."}}],
        "landmarks": [{"id": "vault", "name": "Vault", "place_type": "fortress", "type_label": "Fortress",
                       "summary": {"text": "The vault guards the pass."}, "instance_kind": "dungeon",
                       "target_guide_id": "instance-vault"}], "story_invitations": [], "references": [],
    }
    instance = {
        "schema_version": "instance_guide.v2", "instance_id": "instance-vault", "name": "Vault",
        "parent_zone_id": "zone-valley", "wiki_url": "https://warcraft.wiki.gg/wiki/Vault",
        "at_a_glance": {"text": "A guarded pass."}, "overview": {"text": "A stronghold built above the pass."},
        "history_sections": [{"id": "founding", "heading": "The founding", "body": {"text": "The watch built it."}}],
        "characters": [], "references": [],
    }
    manifest = {"schema_version": "guide_bundle.v2", "disclosure_policy": "character_presence.v1",
                "zone_ids": ["zone-valley"], "instance_ids": ["instance-vault"], "assets": []}
    return {name: json.dumps(value).encode() for name, value in {
        "manifest.json": manifest, "zones/zone-valley.json": zone, "instances/instance-vault.json": instance,
    }.items()}


def replace(files: dict[str, bytes], path: str, **changes: object) -> dict[str, bytes]:
    updated = deepcopy(files)
    data = json.loads(updated[path])
    data.update(changes)
    updated[path] = json.dumps(data).encode()
    return updated


def test_v2_runtime_retains_format_and_nested_sections() -> None:
    data = _runtime_data(bundle_files(), preview=True)
    assert data["format"] == "guide_bundle.v2"
    assert data["zones"][0]["currently"]["text"] == "The mill stands quiet."
    assert data["zones"][0]["landmarks"][0]["target_guide_id"] == "instance-vault"
    assert data["instances"]["instance-vault"]["parent_zone_id"] == "zone-valley"


@pytest.mark.parametrize("case", ["manifest", "parent", "child", "orphan", "removed", "nav", "downgrade", "future"])
def test_v2_invalid_bundle_never_silently_downgrades(case: str) -> None:
    files = bundle_files()
    if case == "manifest":
        files = replace(files, "manifest.json", instance_ids=[])
    elif case == "parent":
        files = replace(files, "instances/instance-vault.json", parent_zone_id="zone-other")
    elif case == "child":
        zone = json.loads(files["zones/zone-valley.json"])
        zone["landmarks"][0]["target_guide_id"] = "instance-absent"
        files["zones/zone-valley.json"] = json.dumps(zone).encode()
    elif case == "orphan":
        files = replace(files, "zones/zone-valley.json", landmarks=[])
    elif case == "removed":
        files = replace(files, "zones/zone-valley.json", major_factions=[])
    elif case == "nav":
        files["nav/index.json"] = b"[]"
    elif case == "downgrade":
        files = replace(files, "manifest.json", schema_version="v1")
    else:
        files = replace(files, "manifest.json", schema_version="guide_bundle.v9")
    with pytest.raises(ValueError):
        _runtime_data(files, preview=True)


def test_finite_numbers_and_absent_fields_serialize_without_array_holes() -> None:
    value = _lua_literal({"map": 22, "x": .425, "optional": None, "yes": True})
    assert '["map"] = 22' in value and '["x"] = 0.425' in value
    assert "optional" not in value and '["yes"] = true' in value
    for invalid in (float("nan"), float("inf"), [None]):
        with pytest.raises(ValueError):
            _lua_literal(invalid)


def test_v2_preview_packages_new_renderer_and_bound_local_assets(
    tmp_path: Path, unit_catalog: tuple[Path, Path, Path],
) -> None:
    # Reuse the explicitly labeled catalog-verifier unit seam. Runtime/profile,
    # receipt version, asset validation and ZIP bytes use the actual validators.
    package, bundle, _ = unit_catalog
    files = {path.relative_to(bundle).as_posix(): path.read_bytes() for path in bundle.rglob("*") if path.is_file()}
    manifest = json.loads(files["manifest.json"])
    output = tmp_path / "fixture.zip"
    with pytest.raises(ValueError, match="requires its exact authoring receipt"):
        package_runtime(bundle, output, interface=110200, preview=True)
    assert not output.exists()
    package_runtime(bundle, output, interface=110200, preview=True,
        authoring_receipt=package / "authoring-receipt.json")
    with ZipFile(output) as archive:
        for asset in manifest["assets"]:
            assert archive.read("Lorebook/" + asset["path"]) == files[asset["path"]]
            assert sha256(files[asset["path"]]).hexdigest() == asset["sha256"]
        assert "Lorebook/GuideV2.lua" in archive.namelist()
        toc = archive.read("Lorebook/Lorebook.toc").decode()
        assert toc.index("Data.lua") < toc.index("GuideV2.lua") < toc.index("Core.lua")
    files[manifest["assets"][0]["path"]] = b"tampered"
    with pytest.raises(ValueError, match="absent or changed"):
        _runtime_data(files, preview=True)
