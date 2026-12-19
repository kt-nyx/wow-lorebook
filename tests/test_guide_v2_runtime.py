"""Execute the real addon modules in Lua 5.1; no client or game launch.

The API double checks method signatures and interaction data. It cannot establish
Retail visual layout, media decoding, protected API access, or live compatibility.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from lupa.lua51 import LuaRuntime

from pipeline.addon.package_runtime import _runtime_data, _runtime_files

ROOT = Path(__file__).resolve().parents[1]


def rich(text: str, ref: str | None = None) -> dict[str, Any]:
    return {"text": text, "segments": [{"text": text, "reference_id": ref}] if ref else []}


def data_fixture() -> dict[str, Any]:
    def portrait(name: str, ref: str | None = None) -> dict[str, Any]:
        return {"name": name, "description": rich(name + " seeks the records.", ref),
                "wiki_url": "https://warcraft.wiki.gg/wiki/" + name,
                "image": {"asset_id": "hidden" if ref else "safe"}}

    safe = portrait("The Scholar")
    hidden = portrait("SecretName", "ref-secret")
    zone = {
        "schema_version": "zone_guide.v2", "id": "zone-greenwood", "name": "Greenwood",
        "wiki_url": "https://warcraft.wiki.gg/wiki/Greenwood",
        "at_a_glance": rich("A wooded heartland."), "currently": rich("The fields recover."),
        "history_sections": [{"id": "fields", "heading": "The Old Fields", "body": {
            "text": 'Éowyn — <the> & scholar |Hfake|h.',
            "segments": [{"text": "Éowyn", "reference_id": "ref-scholar"},
                         {"text": ' — <the> & scholar |Hfake|h.'}]}}],
        "references": [{"id": "ref-scholar", "wiki_url": "https://warcraft.wiki.gg/wiki/Scholar"}],
        "landmarks": [{"id": "site", "name": "The Archive", "type_label": "Academy",
                       "instance_kind": "dungeon", "target_guide_id": "instance-archive",
                       "summary": rich("A school in the old keep."), "image": {"asset_id": "safe"}}],
        "story_invitations": [],
    }
    for audience, x in [("alliance", .25), ("horde", .75), ("shared", .5)]:
        zone["story_invitations"].append({"title": audience + " appeal", "faction": audience,
            "call_to_action": rich("Aid the wardens."), "giver_name": audience + " warden",
            "map_target": {"ui_map_id": 22, "x": x, "y": .6, "destination_id": audience + "-camp"}})
    instance = {
        "schema_version": "instance_guide.v2", "id": "instance-archive", "name": "The Archive",
        "parent_zone_id": "zone-greenwood", "wiki_url": "https://warcraft.wiki.gg/wiki/Archive",
        "at_a_glance": rich("The old school."), "overview": rich("The keep became a library."),
        "history_sections": [{"id": "bargain", "heading": "The Bargain", "body": rich("The keep was sold.")}],
        "characters": [
            {"id": "scholar", "audience": "shared", "initial_roles": {"shared": "ally"},
             "default": safe, "revealed": deepcopy(safe)},
            {"id": "secret", "audience": "shared", "initial_roles": {"shared": "enemy"},
             "default": None, "revealed": hidden, "disclosure": {"presence_is_spoiler": True}},
            {"id": "rival", "audience": "horde", "initial_roles": {"horde": "neutral"},
             "default": portrait("HordeRival"), "revealed": portrait("HordeRival")},
        ], "references": [{"id": "ref-secret", "wiki_url": "https://warcraft.wiki.gg/wiki/SecretTarget"}],
    }
    return {"format": "guide_bundle.v2", "preview": True, "zones": [zone], "instances": {"instance-archive": instance},
            "assets": {"safe": {"path": "media/safe.tga", "width": 256, "height": 128},
                       "hidden": {"path": "media/secret.tga", "width": 128, "height": 128}}}


def to_lua(lua: LuaRuntime, value: Any) -> Any:
    if isinstance(value, dict):
        return lua.table_from({key: to_lua(lua, item) for key, item in value.items()})
    if isinstance(value, list):
        return lua.table_from([to_lua(lua, item) for item in value])
    return value


@pytest.fixture
def runtime() -> Any:
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "tests/lua/wow_stubs.lua").read_text(encoding="utf-8"))
    bundle = lua.table_from({"data": to_lua(lua, data_fixture())})
    loader = lua.eval("function(source, bundle) assert(loadstring(source))('Lorebook', bundle) end")
    for path in ["addon/GuideV2.lua", "addon/Core.lua"]:
        loader((ROOT / path).read_text(encoding="utf-8"), bundle)
    return lua, lua.globals(), bundle


def texts(g: Any) -> list[str]:
    return [item.text for item in g.TestWidgets.values() if g.TestVisible(item) and item.text]


def shown_text(g: Any) -> str:
    return "\n".join(texts(g))


@pytest.mark.parametrize("width,height", [(128, 128), (64, 256), (512, 128)])
@pytest.mark.parametrize("content_width", [687, 80])
def test_optional_images_fit_both_bounds_without_changing_proportions(runtime, width, height, content_width):
    _, g, bundle = runtime
    asset = bundle.data.assets["safe"]
    asset.width, asset.height = width, height
    g.SlashCmdList.LOREBOOK("greenwood")
    g.Lorebook.frame.content.SetWidth(g.Lorebook.frame.content, content_width)
    g.Lorebook.Render(g.Lorebook)
    texture = next(item for item in g.TestWidgets.values()
        if item.texture == "Interface\\AddOns\\Lorebook\\media\\safe.tga" and g.TestVisible(item))
    assert 0 < texture.width <= min(160, content_width)
    assert 0 < texture.height <= 120
    assert texture.width / texture.height == pytest.approx(width / height)


@pytest.mark.parametrize("path,accepted", [
    ("media/portrait..tga", True), ("media/v1..portrait.tga", True),
    ("../secret.tga", False), ("media/../secret.tga", False), ("media/..", False),
    ("media\\..\\secret.tga", False), ("media\\safe.tga", False),
    ("/secret.tga", False), ("C:/secret.tga", False),
])
def test_runtime_optional_image_paths_follow_packaged_component_rule(runtime, path, accepted):
    from pydantic import ValidationError

    from pipeline.contracts.guide_v2 import GuideAsset

    if accepted:
        GuideAsset(id="optional-image", path=path, sha256="a" * 64, width=128, height=128)
    else:
        with pytest.raises(ValidationError):
            GuideAsset(id="optional-image", path=path, sha256="a" * 64, width=128, height=128)
    _, g, bundle = runtime
    bundle.data.assets["safe"].path = path
    g.SlashCmdList.LOREBOOK("greenwood")
    expected = "Interface\\AddOns\\Lorebook\\" + path.replace("/", "\\")
    assert any(item.texture == expected for item in g.TestWidgets.values()) is accepted


def test_real_core_zone_sections_safe_unicode_links_and_map(runtime: Any) -> None:
    lua, g, bundle = runtime
    assert lua.eval("_VERSION") == "Lua 5.1"
    g.SlashCmdList.LOREBOOK("greenwood")
    out = shown_text(g)
    for heading in ["At a glance", "Currently", "History", "Landmarks", "Local Affairs"]:
        assert texts(g).count(heading) == 1
    for absent in ["Factions", "Related sites", "Story activities", "Characters", "References", "horde appeal"]:
        assert absent not in texts(g)
    assert "alliance appeal" in out and "shared appeal" in out
    assert '<a href="lorebook:ref-scholar">Éowyn</a> — &lt;the&gt; &amp; scholar ||Hfake||h.' in out
    widget = next(item for item in g.TestWidgets.values() if item.kind == "SimpleHTML" and item.text and "Éowyn" in item.text)
    widget.scripts.OnHyperlinkClick(widget, "https://evil.example/")
    assert g.Lorebook.copyFrame is None
    widget.scripts.OnHyperlinkClick(widget, "lorebook:ref-scholar")
    assert g.Lorebook.copyFrame.edit.text == "https://warcraft.wiki.gg/wiki/Scholar"
    g.TestClick("Show on map")
    assert len(g.TestMapCalls) == 3
    assert g.TestMapCalls[2].point.uiMapID == 22
    assert g.TestMapCalls[2].point.position.x == .25
    assert g.TestMapCalls[2].point.position.y == .6
    assert g.TestMapCalls[3].kind == "open"
    assert any(item.texture == "Interface\\Icons\\INV_Misc_Key_10" for item in g.TestWidgets.values())
    assert any(item.texture == "Interface\\AddOns\\Lorebook\\media\\safe.tga" for item in g.TestWidgets.values())


@pytest.mark.parametrize("faction,allowed", [("Alliance", ["alliance", "shared"]), ("Horde", ["horde", "shared"]),
                                          (None, ["shared"]), ("Neutral", ["shared"])])
def test_actual_render_filters_story_audience(runtime: Any, faction: Any, allowed: list[str]) -> None:
    _, g, _ = runtime
    g.TestFaction = faction
    g.SlashCmdList.LOREBOOK("greenwood")
    for audience in ["alliance", "horde", "shared"]:
        assert ((audience + " appeal") in texts(g)) == (audience in allowed)


@pytest.mark.parametrize("audience", ["alliance", "shared", None])
def test_local_affairs_heading_and_map_callbacks_follow_visible_cards(runtime: Any, audience: str | None) -> None:
    lua, g, bundle = runtime
    invitations = [entry for entry in data_fixture()["zones"][0]["story_invitations"] if entry["faction"] == audience]
    bundle.data.zones[1].story_invitations = to_lua(lua, invitations)
    # Reuse the actual controls across faction changes, including populated to empty.
    for faction in ["Alliance", "Horde", None]:
        g.TestFaction = faction
        g.SlashCmdList.LOREBOOK("greenwood")
        expected = audience == "shared" or (faction is not None and audience == faction.lower())
        assert texts(g).count("Local Affairs") == int(expected)
        assert ("Show on map" in texts(g)) == expected
        for heading in ["Currently", "History", "Landmarks"]:
            assert texts(g).count(heading) == 1
        if expected:
            assert audience + " appeal" in texts(g)
            before = len(g.TestMapCalls)
            g.TestClick("Show on map")
            assert len(g.TestMapCalls) == before + 3
            assert g.TestMapCalls[before + 2].point.position.x == (.25 if audience == "alliance" else .5)
        else:
            assert not any(text.endswith(" appeal") for text in texts(g))


def test_character_disclosure_navigation_resets_and_reused_controls(runtime: Any) -> None:
    _, g, bundle = runtime
    # Direct entry has no parent in Back history, yet explicit parent navigation works.
    g.SlashCmdList.LOREBOOK("instance-archive")
    for heading in ["At a glance", "Overview", "History", "Characters"]:
        assert texts(g).count(heading) == 1
    assert "Ally" in texts(g) and "The Scholar" in texts(g)
    assert "Secret" not in shown_text(g) and "HordeRival" not in shown_text(g)
    assert "Reveal character spoilers" in texts(g)
    g.TestClick("Reveal character spoilers")
    assert "SecretName" in shown_text(g) and "Enemy" in texts(g)
    g.Lorebook.Render(g.Lorebook)
    assert "SecretName" in shown_text(g)  # Redraw is the same visit.
    secret_widget = next(item for item in g.TestWidgets.values() if item.kind == "SimpleHTML" and item.text and "SecretName" in item.text)
    secret_widget.scripts.OnHyperlinkClick(secret_widget, "lorebook:ref-secret")
    assert g.Lorebook.copyFrame.edit.text.endswith("SecretTarget")
    g.TestClick("Conceal character spoilers")
    assert not g.Lorebook.copyFrame.shown and g.Lorebook.copyFrame.edit.text == ""
    assert "Secret" not in shown_text(g)
    g.TestClick("Reveal character spoilers")
    secret_widget = next(item for item in g.TestWidgets.values() if item.kind == "SimpleHTML" and item.text and "SecretName" in item.text)
    secret_widget.scripts.OnHyperlinkClick(secret_widget, "lorebook:ref-secret")
    g.TestClick("Greenwood")
    assert g.Lorebook.current.id == "zone-greenwood"
    assert not g.Lorebook.copyFrame.shown and g.Lorebook.copyFrame.edit.text == ""
    g.Lorebook.GoBack(g.Lorebook)
    assert g.Lorebook.current.id == "instance-archive" and not g.Lorebook.guideReveal
    assert "Secret" not in shown_text(g)
    # No stale secret text, media or callbacks on unused/rebound controls.
    for item in g.TestWidgets.values():
        assert "Secret" not in (item.text or "")
        assert "secret.tga" not in (item.texture or "")
    g.TestClick("Reveal character spoilers")
    g.Lorebook.OpenPage(g.Lorebook, bundle.data.instances["instance-archive"])
    assert not g.Lorebook.guideReveal and "Secret" not in shown_text(g)
    g.TestClick("Reveal character spoilers")
    g.SlashCmdList.LOREBOOK("instance-archive")
    assert not g.Lorebook.guideReveal and "Secret" not in shown_text(g)


def test_reveal_control_does_not_disclose_secret_presence(runtime: Any) -> None:
    _, g, bundle = runtime
    page = bundle.data.instances["instance-archive"]
    page.characters[2] = None
    g.SlashCmdList.LOREBOOK("instance-archive")
    assert "Reveal character spoilers" in texts(g)
    g.TestClick("Reveal character spoilers")
    assert "The Scholar" in texts(g) and "Conceal character spoilers" in texts(g)


def test_initial_roles_remain_stable_and_unknown_does_not_guess(runtime: Any) -> None:
    _, g, bundle = runtime
    page = bundle.data.instances["instance-archive"]
    page.characters[1].initial_roles = to_lua(runtime[0], {"alliance": "ally", "horde": "enemy"})
    for faction, role in [("Alliance", "Ally"), ("Horde", "Enemy"), (None, None)]:
        g.TestFaction = faction
        g.SlashCmdList.LOREBOOK("instance-archive")
        if role:
            assert role in texts(g)
        else:
            assert not any(label in texts(g) for label in ["Ally", "Enemy", "Neutral"])
        g.TestClick("Reveal character spoilers")
        if role:
            assert role in texts(g)


@pytest.mark.parametrize("bad", [{"ui_map_id": 153, "x": float("nan"), "y": .5},
                                {"ui_map_id": -22, "x": .5, "y": .5},
                                {"ui_map_id": 22, "x": .5, "y": 50},
                                {"ui_map_id": float("inf"), "x": .5, "y": .5}])
def test_bad_targets_never_touch_map_api(runtime: Any, bad: dict[str, Any]) -> None:
    lua, g, bundle = runtime
    assert bundle.GuideV2.showMap(to_lua(lua, bad)) is False
    assert len(g.TestMapCalls) == 0


@pytest.mark.parametrize("failure", ["unsupported", "waypoint", "missing", "exception"])
def test_map_failure_is_truthful_nonfatal_feedback(runtime: Any, failure: str) -> None:
    lua, g, _ = runtime
    if failure == "unsupported":
        g.TestMapAllowed = False
    elif failure == "waypoint":
        g.TestWaypointSet = False
    elif failure == "missing":
        g.C_Map.OpenWorldMap = None
    else:
        lua.execute('C_Map.SetUserWaypoint = function() error("protected") end')
    g.SlashCmdList.LOREBOOK("greenwood")
    g.TestClick("Show on map")
    assert "Map destination is unavailable." in texts(g)
    assert not any(item.kind == "open" for item in g.TestMapCalls.values())


def test_v1_core_still_runs_without_new_module() -> None:
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "tests/lua/wow_stubs.lua").read_text(encoding="utf-8"))
    bundle = to_lua(lua, {"data": {"zones": [{"id": "zone-old", "name": "Old Region", "at_a_glance": "Old text."}],
                                  "instances": {}}})
    loader = lua.eval("function(source, bundle) assert(loadstring(source))('Lorebook', bundle) end")
    loader((ROOT / "addon/Core.lua").read_text(encoding="utf-8"), bundle)
    g = lua.globals()
    g.SlashCmdList.LOREBOOK("old region")
    assert "Old text." in texts(g)


def test_json_bundle_to_packaged_lua_executes_real_interactions() -> None:
    fixture = ROOT / "tests/fixtures/guide_v2"
    files = {path.relative_to(fixture).as_posix(): path.read_bytes() for path in fixture.rglob("*") if path.is_file()}
    payload = _runtime_data(files, preview=True)
    sources = _runtime_files(payload)
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "tests/lua/wow_stubs.lua").read_text(encoding="utf-8"))
    bundle = lua.table()
    loader = lua.eval("function(source, bundle) assert(loadstring(source))('Lorebook', bundle) end")
    for name in ["Data.lua", "GuideV2.lua", "Core.lua"]:
        loader(sources[name].decode("utf-8"), bundle)
    g = lua.globals()
    g.SlashCmdList.LOREBOOK("zone-greenwood")
    assert "Bois d’Émeraude (Preview)" in texts(g)
    assert "A missing dispatch" in texts(g) and "The silent road" not in texts(g)
    g.TestClick("Show on map")
    point = g.TestMapCalls[2].point
    assert point.uiMapID == 22 and point.position.x == .35 and point.position.y == .62
    g.TestClick("Mémorial d’Élune")
    assert g.Lorebook.current.id == "instance-emerald-archive"
    assert "The talking mask" in texts(g) and "The Ash Witness" not in shown_text(g)
    g.TestClick("Reveal character spoilers")
    assert "Arcanist Veyra" in texts(g) and "The Ash Witness" in texts(g)
    g.TestClick("Bois d’Émeraude")
    assert g.Lorebook.current.id == "zone-greenwood"
    g.Lorebook.GoBack(g.Lorebook)
    assert not g.Lorebook.guideReveal and "The Ash Witness" not in shown_text(g)
