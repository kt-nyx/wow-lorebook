"""Compile a checked JSON bundle into an installable offline Retail addon archive."""

from __future__ import annotations

import argparse
import json
import math
import re
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from pipeline.common.io import write_json
from pipeline.contracts.models import ID_PATTERN

PAGE_TEXT = ("at_a_glance", "currently", "overview")
CARD_TEXT = {
    "major_questlines": ("title", "cta_hook", "faction"),
    "major_factions": ("name", "summary"),
    "location_cards": ("name", "summary"),
    "key_characters": ("name", "summary"),
}


def _lua_string(text: str) -> str:
    escaped: list[str] = []
    for char in text:
        if char in {'"', "\\"}:
            escaped.append("\\" + char)
        elif ord(char) < 32 or ord(char) == 127:
            escaped.append(f"\\{ord(char):03d}")
        else:
            escaped.append(char)
    return '"' + "".join(escaped) + '"'


def _lua_literal(value: Any, depth: int = 0) -> str:
    if isinstance(value, str):
        return _lua_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("runtime numbers must be finite")
        return repr(value)
    if isinstance(value, list):
        lines = [_lua_literal(item, depth + 1) for item in value]
    elif isinstance(value, dict):
        lines = [
            f"[{_lua_string(key)}] = {_lua_literal(item, depth + 1)}"
            for key, item in sorted(value.items()) if item is not None
        ]
    else:
        raise ValueError(f"unsupported runtime data type: {type(value).__name__}")
    if not lines:
        return "{}"
    indent = "  " * (depth + 1)
    return "{\n" + "".join(f"{indent}{line},\n" for line in lines) + "  " * depth + "}"


def _wiki_url(value: Any) -> str | None:
    if not isinstance(value, str) or not value or any(char.isspace() for char in value):
        return None
    parsed = urlsplit(value)
    if parsed.scheme == "https" and parsed.netloc in {"warcraft.wiki.gg", "wowpedia.fandom.com"}:
        return value
    return None


def _text_fields(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: row[key] for key in keys if isinstance(row.get(key), str) and row[key]}


def _cards(page: dict[str, Any], key: str) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for row in page.get(key, []):
        card = _text_fields(row, CARD_TEXT[key])
        if not card.get("name") and not card.get("title"):
            continue
        wiki_url = _wiki_url(row.get("wiki_url") or row.get("wiki_ref"))
        if wiki_url is None:
            wiki_url = next((url for value in (row.get("wiki_refs") or []) if (url := _wiki_url(value))), None)
        if wiki_url:
            card["wiki_url"] = wiki_url
        cards.append(card)
    return cards


def project_page(
    page: dict[str, Any], page_id: str, *, instance_targets: set[str] | None = None
) -> dict[str, Any]:
    """Project the guide text and link labels that the runtime can display."""
    if page.get("schema_version") in {"zone_guide.v2", "instance_guide.v2"}:
        from pipeline.addon.guide_v2 import runtime_page_payload

        projected_v2 = runtime_page_payload(page)
        if projected_v2["id"] != page_id:
            raise ValueError("v2 page identity does not match its bundle key")
        return projected_v2
    name = page.get("name")
    wiki_url = _wiki_url(page.get("wiki_url"))
    if not isinstance(name, str) or not name.strip() or not wiki_url:
        raise ValueError(f"runtime page needs a name and a canonical wiki URL: {page_id}")

    projected = _text_fields(page, PAGE_TEXT + ("instance_type",))
    projected.update(id=page_id, name=name, wiki_url=wiki_url)
    projected["history_sections"] = [
        _text_fields(row, ("heading", "body")) for row in page.get("history_sections", [])
    ]
    projected["story_activities"] = [
        row["text"] for row in page.get("story_activities", [])
        if isinstance(row.get("text"), str) and row["text"].strip()
    ]
    for key in CARD_TEXT:
        projected[key] = _cards(page, key)
    if "zone_id" in page:
        links = []
        for row in page.get("instance_links", []):
            link = _text_fields(row, ("name", "summary"))
            if not link.get("name"):
                continue
            if url := _wiki_url(row.get("wiki_url")):
                link["wiki_url"] = url
            if instance_targets and row.get("id") in instance_targets:
                link["target_id"] = row["id"]
            links.append(link)
        projected["instance_links"] = links
    projected["references"] = [
        {"label": row["label"], "wiki_url": url}
        for row in page.get("glossary_refs", []) + page.get("reference_links", [])
        if row.get("label") and (url := _wiki_url(row.get("wiki_url")))
    ]
    return projected


def _pages(files: dict[str, bytes], folder: str, id_key: str) -> dict[str, dict[str, Any]]:
    pages: dict[str, dict[str, Any]] = {}
    prefix = folder + "/"
    for path, content in sorted(files.items()):
        if not path.startswith(prefix) or not path.endswith(".json"):
            continue
        page = json.loads(content)
        identifier = page.get(id_key) if isinstance(page, dict) else None
        if (
            not isinstance(identifier, str)
            or not re.fullmatch(ID_PATTERN, identifier)
            or path != f"{folder}/{identifier}.json"
        ):
            raise ValueError(f"invalid {id_key} for bundle file: {path}")
        pages[identifier] = page
    return pages


def _runtime_data(files: dict[str, bytes], *, preview: bool) -> dict[str, Any]:
    manifest = json.loads(files.get("manifest.json", b"{}"))
    if not isinstance(manifest, dict):
        raise ValueError("bundle manifest must identify a supported publication format")
    if manifest.get("schema_version") == "guide_bundle.v2":
        return _runtime_data_v2(files, manifest, preview=preview)
    version, route = manifest.get("schema_version"), manifest.get("route")
    if not ((version == "v1" and route in (None, "outline-preview"))
            or (version == "research_preview_bundle.v1" and route == "research-preview")):
        raise ValueError("unknown or contradictory bundle publication format")
    if any(
        json.loads(content).get("schema_version") not in (None, "v1")
        for path, content in files.items()
        if path.startswith(("zones/", "instances/")) and path.endswith(".json")
    ):
        raise ValueError("nonlegacy pages require their explicit supported bundle format")
    zones = _pages(files, "zones", "zone_id")
    instances = _pages(files, "instances", "instance_id")
    navigation = {
        (edge["zone_id"], edge["instance_id"])
        for edge in json.loads(files.get("nav/index.json", b"[]"))
    }

    projected_zones = []
    for zone_id, zone in zones.items():
        targets = {target for source, target in navigation if source == zone_id and target in instances}
        projected_zones.append(project_page(zone, zone_id, instance_targets=targets))

    return {
        "preview": preview,
        "zones": sorted(projected_zones, key=lambda page: (page["name"].casefold(), page["id"])),
        "instances": {identifier: project_page(page, identifier) for identifier, page in instances.items()},
    }


def _runtime_data_v2(files: dict[str, bytes], manifest_data: dict[str, Any], *, preview: bool) -> dict[str, Any]:
    """Validate the complete new publication route before retaining runtime data."""
    from pipeline.addon.guide_v2 import runtime_page_payload
    from pipeline.contracts.guide_v2 import GuideBundleManifestV2, InstanceGuideV2, ZoneGuideV2

    manifest = GuideBundleManifestV2.model_validate(manifest_data)
    zones = {key: ZoneGuideV2.model_validate(page) for key, page in _pages(files, "zones", "zone_id").items()}
    instances = {
        key: InstanceGuideV2.model_validate(page) for key, page in _pages(files, "instances", "instance_id").items()
    }
    if set(zones) != set(manifest.zone_ids) or set(instances) != set(manifest.instance_ids):
        raise ValueError("v2 manifest guide IDs must exactly match its page files")
    edges: set[tuple[str, str]] = set()
    for identifier, instance in instances.items():
        if instance.parent_zone_id not in zones:
            raise ValueError(f"v2 instance parent is absent: {identifier}")
    for identifier, zone in zones.items():
        for landmark in zone.landmarks:
            if landmark.target_guide_id is None:
                continue
            target = instances.get(landmark.target_guide_id)
            if target is None or target.parent_zone_id != identifier:
                raise ValueError(f"v2 landmark child target is missing or has a different parent: {landmark.id}")
            edge = (identifier, landmark.target_guide_id)
            if edge in edges:
                raise ValueError("v2 child guide has duplicate landmark navigation")
            edges.add(edge)
    if {target for _, target in edges} != set(instances):
        raise ValueError("every v2 instance needs its parent landmark navigation")
    if "nav/index.json" in files:
        navigation = json.loads(files["nav/index.json"])
        declared = [(edge["zone_id"], edge["instance_id"]) for edge in navigation]
        if len(declared) != len(set(declared)) or set(declared) != edges:
            raise ValueError("v2 navigation index differs from landmark/parent routes")
    assets = {}
    for asset in manifest.assets:
        content = files.get(asset.path)
        if content is None or sha256(content).hexdigest() != asset.sha256:
            raise ValueError(f"v2 asset is absent or changed: {asset.id}")
        assets[asset.id] = {"path": asset.path, "width": asset.width, "height": asset.height}
    runtime_zones = [runtime_page_payload(zone.model_dump(mode="json")) for zone in zones.values()]
    runtime_instances = {
        identifier: runtime_page_payload(instance.model_dump(mode="json")) for identifier, instance in instances.items()
    }

    def check_assets(value: Any) -> None:
        if isinstance(value, dict):
            if "asset_id" in value and value["asset_id"] not in assets:
                raise ValueError("v2 page references an undeclared asset")
            for child in value.values():
                check_assets(child)
        elif isinstance(value, list):
            for child in value:
                check_assets(child)

    check_assets(runtime_zones)
    check_assets(runtime_instances)
    return {
        "format": manifest.schema_version, "disclosure_policy": manifest.disclosure_policy,
        "preview": preview, "assets": assets,
        "zones": sorted(runtime_zones, key=lambda page: (page["name"].casefold(), page["id"])),
        "instances": runtime_instances,
    }


def _bundle_bytes(bundle: Path) -> dict[str, bytes]:
    return {
        path.relative_to(bundle).as_posix(): path.read_bytes()
        for path in bundle.rglob("*")
        if path.is_file()
    }


def _runtime_files(runtime: dict[str, Any]) -> dict[str, bytes]:
    addon_dir = Path(__file__).resolve().parents[2] / "addon"
    result = {
        "Data.lua": ("local _, addon = ...\naddon.data = " + _lua_literal(runtime) + "\n").encode(),
        "Core.lua": (addon_dir / "Core.lua").read_bytes(),
    }
    if runtime.get("format") == "guide_bundle.v2":
        result["GuideV2.lua"] = (addon_dir / "GuideV2.lua").read_bytes()
    return result


def _runtime_fingerprint(files: dict[str, bytes]) -> str:
    fingerprints = {name: sha256(data).hexdigest() for name, data in files.items()}
    return sha256(json.dumps(fingerprints, sort_keys=True).encode()).hexdigest()


def runtime_review_fingerprint(bundle: Path) -> str:
    """Identify the guide data and renderer an editorial review will approve."""
    return _runtime_fingerprint(_runtime_files(_runtime_data(_bundle_bytes(bundle), preview=False)))


def _effective_toc(interface: int, *, guide_v2: bool) -> bytes:
    if type(interface) is not int or interface <= 0:
        raise ValueError("Provide a positive Retail interface number")
    toc = (Path(__file__).resolve().parents[2] / "addon/Lorebook.toc").read_text(encoding="utf-8")
    if guide_v2:
        toc = toc.replace("Core.lua", "GuideV2.lua\nCore.lua")
    return re.sub(r"^## Interface:.*$", f"## Interface: {interface}", toc, count=1, flags=re.M).encode("utf-8")


def _guide_runtime_contents(bundle: Path, *, interface: int, preview: bool) -> dict[str, bytes]:
    root = bundle.resolve()
    files = {}
    for path in bundle.rglob("*"):
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(root):
            raise ValueError("Guide runtime inputs must remain inside their regular bundle")
        if path.is_file():
            files[path.relative_to(bundle).as_posix()] = path.read_bytes()
    runtime = _runtime_data(files, preview=preview)
    if runtime.get("format") != "guide_bundle.v2":
        raise ValueError("Guide runtime profile requires guide_bundle.v2")
    return {"Lorebook.toc": _effective_toc(interface, guide_v2=True), **_runtime_files(runtime),
        **{asset["path"]: files[asset["path"]] for asset in runtime["assets"].values()}}


def guide_runtime_profile(bundle: Path, *, interface: int) -> dict[str, Any]:
    """Bind everything the addon loads, including distinct preview Data bytes."""
    approved = _guide_runtime_contents(bundle, interface=interface, preview=False)
    preview = _guide_runtime_contents(bundle, interface=interface, preview=True)
    return {"schema_version": "guide_runtime_profile.v1", "interface": interface,
        "runtime_sha256": _runtime_fingerprint(approved), "preview_runtime_sha256": _runtime_fingerprint(preview),
        "files": {key: sha256(value).hexdigest() for key, value in sorted(approved.items())},
        "preview_files": {key: sha256(value).hexdigest() for key, value in sorted(preview.items())}}


def guide_runtime_interaction_evidence(bundle: Path, *, interface: int) -> dict[str, Any]:
    """Exercise the actual packaged Lua callbacks using the existing offline API double.

    This verifies software interactions, not Retail rendering, layout or client
    behavior. A missing offline interpreter is an explicit unavailable check.
    """
    try:
        from lupa.lua51 import LuaRuntime  # type: ignore[import-untyped]
    except ImportError as error:
        raise ValueError("Offline Lua 5.1 interaction verifier is unavailable") from error
    from pipeline.research.runtime import digest

    profile = guide_runtime_profile(bundle, interface=interface)
    stub = Path(__file__).resolve().parents[2] / "tests/lua/wow_stubs.lua"
    stub_bytes = stub.read_bytes()
    data = _runtime_data(_bundle_bytes(bundle), preview=True)
    pages = [*data["zones"], *data["instances"].values()]
    opened, disclosure, navigation, map_callbacks = 0, 0, 0, 0
    for preview in (False, True):
        contents = _guide_runtime_contents(bundle, interface=interface, preview=preview)
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(stub_bytes.decode("utf-8"))
        addon = lua.table()
        load = lua.eval("function(source, addon) assert(loadstring(source))('Lorebook', addon) end")
        for name in ("Data.lua", "GuideV2.lua", "Core.lua"):
            load(contents[name].decode("utf-8"), addon)
        g = lua.globals()
        if lua.eval("_VERSION") != "Lua 5.1" or bool(addon.data.preview) != preview:
            raise ValueError("Offline runtime did not load the exact reviewed mode")
        for faction in ("Alliance", "Horde", None):
            g.TestFaction = faction
            for page in pages:
                g.SlashCmdList.LOREBOOK(page["id"])
                if g.Lorebook.current.id != page["id"] or bool(g.Lorebook.guideReveal):
                    raise ValueError("Runtime direct navigation did not start a concealed visit")
                opened += 1
                if page["schema_version"] == "instance_guide.v2":
                    g.TestClick("Reveal character spoilers")
                    if not g.Lorebook.guideReveal:
                        raise ValueError("Runtime reveal callback did not run")
                    g.TestClick("Conceal character spoilers")
                    if g.Lorebook.guideReveal:
                        raise ValueError("Runtime conceal callback did not run")
                    disclosure += 1
                else:
                    visible = [row for row in page["story_invitations"]
                        if row["faction"] == "shared" or (faction is not None and row["faction"] == faction.lower())]
                    if visible:
                        before = len(g.TestMapCalls)
                        g.TestClick("Show on map")
                        if len(g.TestMapCalls) != before + 3:
                            raise ValueError("Runtime map callback did not exercise the offline map API")
                        target = visible[0]["map_target"]
                        point = g.TestMapCalls[before + 2].point
                        if (point.uiMapID, point.position.x, point.position.y) != (
                                target["ui_map_id"], target["x"], target["y"]):
                            raise ValueError("Runtime map callback used a different target")
                        map_callbacks += 1
        for zone in data["zones"]:
            for landmark in zone["landmarks"]:
                child = landmark.get("target_guide_id")
                if child is None:
                    continue
                g.SlashCmdList.LOREBOOK(zone["id"])
                g.TestClick(landmark["name"])
                if g.Lorebook.current.id != child:
                    raise ValueError("Runtime child navigation did not reach its bound guide")
                g.TestClick(zone["name"])
                if g.Lorebook.current.id != zone["id"] or bool(g.Lorebook.guideReveal):
                    raise ValueError("Runtime parent navigation did not reset disclosure")
                navigation += 1
    return {"schema_version": "guide_runtime_interaction.v1", "runtime_profile_sha256": digest(profile),
        "runtime_sha256": profile["runtime_sha256"], "preview_runtime_sha256": profile["preview_runtime_sha256"],
        "driver_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "offline_api_sha256": sha256(stub_bytes).hexdigest(), "interpreter": "Lua 5.1",
        "checks": {"direct_visits": opened, "disclosure_callbacks": disclosure,
            "parent_child_callbacks": navigation, "map_callbacks": map_callbacks},
        "view_contexts": [f"{faction}-{mode}" for faction in ("alliance", "horde", "unknown")
            for mode in ("concealed", "revealed")], "actual_client": "not_run"}


def package_runtime(
    bundle: Path,
    archive: Path,
    *,
    interface: int,
    preview: bool = False,
    approval: Path | None = None,
    authoring_receipt: Path | None = None,
) -> Path:
    """Write the archive and a sibling receipt naming the exact content and archive bytes."""
    if interface <= 0:
        raise ValueError("provide the supported Retail interface number")
    if preview == (approval is not None):
        raise ValueError("choose exactly one of preview or bundle approval")
    if not bundle.is_dir():
        raise ValueError(f"bundle directory was not found: {bundle}")
    if archive.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("place the installable archive outside its input bundle")
    files = _bundle_bytes(bundle)
    if "manifest.json" not in files:
        raise ValueError("expected a bundle with manifest.json")
    if json.loads(files["manifest.json"]).get("schema_version") == "guide_bundle.v2":
        return _package_guide_runtime(bundle, archive, interface=interface, preview=preview,
            approval=approval, authoring_receipt=authoring_receipt)
    if authoring_receipt is not None:
        raise ValueError("Guide authoring receipts cannot be attached to a legacy runtime archive")

    fingerprints = {path: sha256(content).hexdigest() for path, content in sorted(files.items())}
    content_sha256 = sha256(json.dumps(fingerprints, sort_keys=True).encode()).hexdigest()
    runtime = _runtime_data(files, preview=preview)
    if not runtime["zones"]:
        raise ValueError("addon needs at least one zone page")
    runtime_files = _runtime_files(runtime)
    runtime_sha256 = _runtime_fingerprint(runtime_files)
    if approval is not None:
        from pipeline.addon.approval import verify_bundle_approval

        approved = verify_bundle_approval(bundle, approval)
        if approved["files"] != fingerprints:
            raise ValueError("bundle contents changed during packaging")
        if approved["runtime_sha256"] != runtime_sha256:
            raise ValueError("guide data or renderer changed during packaging")
        content_sha256 = approved["content_sha256"]

    addon_dir = Path(__file__).resolve().parents[2] / "addon"
    toc = (addon_dir / "Lorebook.toc").read_text(encoding="utf-8")
    if runtime.get("format") == "guide_bundle.v2":
        toc = toc.replace("Core.lua", "GuideV2.lua\nCore.lua")
    toc = re.sub(r"^## Interface:.*$", f"## Interface: {interface}", toc, count=1, flags=re.M)
    contents = {
        "Lorebook.toc": toc.encode("utf-8"),
        **runtime_files,
    }
    if runtime.get("format") == "guide_bundle.v2":
        contents.update({asset["path"]: files[asset["path"]] for asset in runtime["assets"].values()})
    receipt_path = archive.with_name(archive.name + ".json")
    if archive.exists() or receipt_path.exists():
        raise FileExistsError(f"choose a new archive path: {archive}")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive, mode="x") as output:
        for filename, content in contents.items():
            member = ZipInfo(f"Lorebook/{filename}")
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            output.writestr(member, content, compress_type=ZIP_DEFLATED)
    write_json(
        receipt_path,
        {
            "schema_version": "runtime_archive.v1",
            "status": "preview" if preview else "approved_content",
            "interface": interface,
            "content_sha256": content_sha256,
            "runtime_sha256": runtime_sha256,
            "archive_sha256": sha256(archive.read_bytes()).hexdigest(),
        },
    )
    return receipt_path


def _guide_package_evidence(bundle: Path, *, interface: int, preview: bool,
                            authoring_receipt: Path | None, approval: Path | None) -> tuple[Path, dict[str, Any]]:
    from pipeline.addon.approval import _guide_reference, verify_guide_bundle_approval
    from pipeline.addon.authoring_receipt import verify_authoring_receipt
    from pipeline.addon.guide_catalog import AuthoringReceiptV2

    if approval is not None:
        approved = verify_guide_bundle_approval(bundle, approval)
        selected = _guide_reference(approval.parent, approved["authoring_receipt"])
        if authoring_receipt is not None and selected.resolve() != authoring_receipt.resolve():
            raise ValueError("Runtime receipt differs from the approved guide receipt")
        authoring_receipt = selected
    if authoring_receipt is None:
        raise ValueError("Guide preview packaging requires its exact authoring receipt")
    receipt = verify_authoring_receipt(authoring_receipt)
    if (not isinstance(receipt, AuthoringReceiptV2) or receipt.bundle_path is None or receipt.runtime_profile is None
            or (authoring_receipt.parent / receipt.bundle_path).resolve() != bundle.resolve()):
        raise ValueError("Runtime archive requires this exact guide catalog receipt")
    if not preview and (not receipt.complete or approval is None):
        raise ValueError("Only a completely verified, explicitly approved catalog can package approved content")
    profile = guide_runtime_profile(bundle, interface=interface)
    saved = json.loads(_guide_reference(authoring_receipt.parent, receipt.runtime_profile.model_dump(mode="json")).read_bytes())
    if saved != profile or receipt.runtime_sha256 != profile["runtime_sha256"]:
        raise ValueError("Runtime interface/TOC/content/renderer/assets differ from the reviewed profile")
    return authoring_receipt, profile


def _package_guide_runtime(bundle: Path, archive: Path, *, interface: int, preview: bool,
                           approval: Path | None, authoring_receipt: Path | None) -> Path:
    from pipeline.research.runtime import digest

    receipt_path = archive.with_name(archive.name + ".json")
    if archive.exists() or receipt_path.exists():
        raise FileExistsError(f"Choose a new archive path: {archive}")
    authoring_receipt, profile = _guide_package_evidence(bundle, interface=interface, preview=preview,
        approval=approval, authoring_receipt=authoring_receipt)
    contents = _guide_runtime_contents(bundle, interface=interface, preview=preview)
    content_files = {name: sha256(raw).hexdigest() for name, raw in sorted(_bundle_bytes(bundle).items())}
    members = {"Lorebook/" + key: sha256(value).hexdigest() for key, value in sorted(contents.items())}
    # Verify the same exact sources again before writing the export artifact.
    _guide_package_evidence(bundle, interface=interface, preview=preview,
        approval=approval, authoring_receipt=authoring_receipt)
    archive.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive, mode="x") as output:
        for filename, content in sorted(contents.items()):
            member = ZipInfo(f"Lorebook/{filename}")
            member.create_system, member.external_attr = 3, 0o100644 << 16
            output.writestr(member, content, compress_type=ZIP_DEFLATED)
    write_json(receipt_path, {"schema_version": "runtime_archive.v2", "route": "research-guide-v2",
        "status": "preview" if preview else "approved_content", "preview": preview, "interface": interface,
        "content_sha256": sha256(json.dumps(content_files, sort_keys=True).encode()).hexdigest(),
        "runtime_sha256": profile["preview_runtime_sha256" if preview else "runtime_sha256"],
        "runtime_profile_sha256": digest(profile), "members": members,
        "authoring_receipt_sha256": sha256(authoring_receipt.read_bytes()).hexdigest(),
        "approval_sha256": sha256(approval.read_bytes()).hexdigest() if approval is not None else None,
        "archive_sha256": sha256(archive.read_bytes()).hexdigest(), "actual_client": "not_run"})
    return receipt_path


def verify_guide_runtime_archive(bundle: Path, archive: Path, *, receipt_path: Path,
                                  authoring_receipt: Path, approval: Path | None = None) -> dict[str, Any]:
    """Verify the exact exported members and their independent source/approval chain."""
    from pipeline.research.runtime import digest

    data = json.loads(receipt_path.read_bytes())
    expected_fields = {"schema_version", "route", "status", "preview", "interface", "content_sha256", "runtime_sha256",
        "runtime_profile_sha256", "members", "authoring_receipt_sha256", "approval_sha256", "archive_sha256", "actual_client"}
    if (set(data) != expected_fields or data["schema_version"] != "runtime_archive.v2"
            or data["route"] != "research-guide-v2" or type(data["preview"]) is not bool
            or data["actual_client"] != "not_run" or type(data["interface"]) is not int
            or data["status"] != ("preview" if data["preview"] else "approved_content")
            or (data["preview"] and approval is not None) or (not data["preview"] and approval is None)):
        raise ValueError("Runtime archive route, mode or evidence is contradictory")
    _, profile = _guide_package_evidence(bundle, interface=data["interface"], preview=data["preview"],
        authoring_receipt=authoring_receipt, approval=approval)
    contents = _guide_runtime_contents(bundle, interface=data["interface"], preview=data["preview"])
    members = {"Lorebook/" + key: sha256(value).hexdigest() for key, value in contents.items()}
    content_files = {name: sha256(raw).hexdigest() for name, raw in sorted(_bundle_bytes(bundle).items())}
    if (data["members"] != members or data["runtime_profile_sha256"] != digest(profile)
            or data["runtime_sha256"] != profile["preview_runtime_sha256" if data["preview"] else "runtime_sha256"]
            or data["content_sha256"] != sha256(json.dumps(content_files, sort_keys=True).encode()).hexdigest()
            or data["archive_sha256"] != sha256(archive.read_bytes()).hexdigest()
            or data["authoring_receipt_sha256"] != sha256(authoring_receipt.read_bytes()).hexdigest()
            or data["approval_sha256"] != (sha256(approval.read_bytes()).hexdigest() if approval else None)):
        raise ValueError("Runtime archive differs from its exact source/profile/approval bytes")
    with ZipFile(archive) as packaged:
        if len(packaged.namelist()) != len(members) or set(packaged.namelist()) != set(members):
            raise ValueError("Runtime archive contains missing, duplicated or unexpected members")
        if any(sha256(packaged.read(name)).hexdigest() != expected for name, expected in members.items()):
            raise ValueError("Runtime archive member bytes changed")
    return cast(dict[str, Any], data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--interface", type=int, required=True, help="supported Retail TOC interface number")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="mark the archive as an unapproved preview")
    mode.add_argument("--approval", type=Path, help="the bundle's package-bound approval receipt")
    parser.add_argument("--authoring-receipt", type=Path, help="Required exact catalog receipt for a guide-v2 preview")
    args = parser.parse_args()
    try:
        receipt = package_runtime(
            args.bundle, args.archive, interface=args.interface, preview=args.preview, approval=args.approval,
            authoring_receipt=args.authoring_receipt,
        )
    except (ValueError, OSError) as exc:
        parser.exit(1, f"error: {exc}\n")
    print(f"archive: {args.archive}\nreceipt: {receipt}")


if __name__ == "__main__":
    main()
