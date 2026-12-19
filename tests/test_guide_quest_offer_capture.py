"""Initial provider originals remain readable even when route binding fails."""

from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from test_guide_quest_coordinates import GIVER, QUEST, QUEST_NAME, URL, quest_page

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start
from pipeline.research.guide_quest_offer_capture import (
    parse_wowhead_quest_offer,
    verify_wowhead_quest_offer,
)

RETAINED = Path(__file__).parents[1] / "artifacts/diagnostics/alliance-27158-variant-probe-20261121"


def offer_page(*, description="Gather your allies, &lt;name&gt;.<br />The village needs help.", faction="Horde", **kwargs):
    raw = quest_page(**kwargs)
    if faction is not None:
        raw = raw.replace(b"[ul]", f"[ul][li]Side: {faction}[/li]".encode(), 1)
    if description is not None:
        raw += f'<h2 class="heading-size-3">Description</h2>{description}<h2>Completion</h2>DO NOT IMPORT THIS OUTCOME'.encode()
    return raw


def offer(raw=None, **kwargs):
    raw = raw if raw is not None else offer_page()
    return parse_wowhead_quest_offer(raw, source_url=URL, expected_sha256=sha256(raw).hexdigest(),
        quest_id=QUEST, expected_quest_name=QUEST_NAME, observed_utc="2026-11-21T00:00:00Z", **kwargs)


def test_identity_capture_precedes_giver_faction_and_map_qualification(tmp_path):
    # The sidebar is an actual original with another giver, not evidence that
    # the selected Wiki giver candidate was correct. No map parse is needed.
    raw = offer_page(sidebar_giver_name="Another giver", faction=None).replace(b"new Mapper(", b"UnsupportedMapper(")
    retained = offer(raw)
    assert retained.start_npc_name == "Another giver" and retained.faction == "unknown"
    assert retained.description == "Gather your allies, <name>. The village needs help."
    assert retained.capture.identity.page_id is None and retained.capture.identity.revision_id is None
    assert retained.capture.identity.source_id == f"wowhead:quest:{QUEST}"
    assert retained.capture.identity.revision_key == "sha256:" + sha256(raw).hexdigest()
    assert all(item.group == "quest_offer" for item in retained.capture.fields)
    assert "DO NOT IMPORT" not in " ".join(item.text for item in retained.capture.blocks)

    store = CaptureStore(tmp_path / "store")
    store.put_raw(raw)
    digest = store.put_capture(retained.capture)
    library = CaptureLibrary(store, SourceView(capture_digests=(digest,)))
    doc = next(iter(library.documents))
    description = library.read(doc, selection="field:quest:description", max_chars=5000)["units"][0]
    assert description["text"] == retained.description
    assert library.resolve(library.pointer_for(description["evidence_id"]))["text"] == retained.description
    assert description["parent_context_status"] == "resolved"
    start = library.read(doc, selection="field:quest:start", max_chars=5000)["units"][0]
    assert start["text"] == "Another giver" and start["parent_context_status"] == "resolved"
    verify_wowhead_quest_offer(retained)


def test_campaign_sidebar_offer_has_original_start_proof_and_still_excludes_outcomes():
    raw = offer_page(campaign=True)
    retained = offer(raw)
    assert (retained.start_npc_id, retained.start_npc_name, retained.faction) == (44452, GIVER, "horde")
    assert not retained.issues
    start = next(field for field in retained.capture.fields if field.id == "quest:start")
    sidebar = next(block for block in retained.capture.blocks if block.id == "quest:sidebar")
    assert start.text == GIVER and "quest-campaign-available.png" in sidebar.text
    assert all(origin.raw_sha256 == sha256(raw).hexdigest() for origin in start.origins)
    assert "DO NOT IMPORT" not in " ".join(block.text for block in retained.capture.blocks)
    verify_wowhead_quest_offer(retained)


@pytest.mark.parametrize("flaw", ["multiple_start", "unsupported_start", "multiple_faction", "conflicting_faction", "missing_description"])
@pytest.mark.parametrize("campaign", [False, True])
def test_later_offer_proof_failure_preserves_valid_original_capture(flaw, campaign):
    raw = offer_page(campaign=campaign)
    if flaw == "multiple_start":
        raw = raw.replace(b"[/ul]", b"[li]Start: [url=/npc=999/other]Other giver[/url][/li][/ul]")
    elif flaw == "unsupported_start":
        raw = raw.replace(b"[/url][/li]", b"[/url] (later phase only)[/li]", 1)
    elif flaw == "multiple_faction":
        raw = raw.replace(b"[ul]", b"[ul][li]Side: Alliance[/li]")
    elif flaw == "conflicting_faction":
        raw = raw.replace(f'"id": {QUEST}, "name":'.encode(), f'"id": {QUEST}, "side": 1, "name":'.encode())
    else:
        raw = offer_page(description=None, campaign=campaign)
    retained = offer(raw)
    assert retained.issues and retained.capture.raw_object_refs == (sha256(raw).hexdigest(),)
    if flaw in {"multiple_start", "unsupported_start"}:
        assert retained.start_npc_id is None and retained.start_npc_name is None
    if flaw in {"multiple_faction", "conflicting_faction"}:
        assert retained.faction == "unknown"
    if flaw == "missing_description":
        assert retained.description is None
    verify_wowhead_quest_offer(retained)


@pytest.mark.parametrize("flaw", ["canonical", "title", "environment", "hash"])
def test_unverified_provider_identity_is_not_admitted(flaw):
    raw = offer_page()
    expected_hash = sha256(raw).hexdigest()
    if flaw == "canonical":
        raw = raw.replace(b'www.wowhead.com/quest=', b'www.wowhead.com/classic/quest=')
    elif flaw == "title":
        raw = raw.replace(QUEST_NAME.encode(), b"Another offer")
    elif flaw == "environment":
        raw = raw.replace(b'"Retail"', b'"Classic"')
    else:
        with pytest.raises(ValueError):
            parse_wowhead_quest_offer(raw + b"changed", source_url=URL, expected_sha256=expected_hash,
                quest_id=QUEST, expected_quest_name=QUEST_NAME, observed_utc="now")
        return
    with pytest.raises(ValueError):
        offer(raw)


def test_capture_and_binding_rederivation_checks_origins_as_well_as_normalized_text():
    retained = offer()
    changed_field = retained.capture.fields[0].model_copy(update={"origins": ()})
    changed_capture = retained.capture.model_copy(update={"fields": (changed_field, *retained.capture.fields[1:])})
    with pytest.raises(ValueError, match="differs from its original"):
        verify_wowhead_quest_offer(replace(retained, capture=changed_capture))
    with pytest.raises(ValueError, match="differs from its original"):
        verify_wowhead_quest_offer(replace(retained, faction="alliance"))


def test_requested_gatherer_selection_is_explicit_and_preserves_old_policy():
    unrelated = 'WH.Gatherer.addData(5, 1, {"123456":{"name_enus":"Other offer"}});'
    raw = offer_page().replace(b"var g_pageInfo", unrelated.encode() + b"var g_pageInfo")
    retained = offer(raw)
    assert retained.quest_id == QUEST
    kwargs = dict(source_url=URL, expected_sha256=sha256(raw).hexdigest(), quest_id=QUEST,
        expected_quest_name=QUEST_NAME, expected_giver_name=GIVER, observed_utc="now")
    with pytest.raises(ValueError, match="Missing or ambiguous"):
        parse_wowhead_quest_start(raw, **kwargs)
    assert parse_wowhead_quest_start(raw, **kwargs, allow_unrelated_gatherers=True).quest_id == QUEST

    duplicate = f'WH.Gatherer.addData(5, 1, {json.dumps({str(QUEST): {"name_enus": QUEST_NAME}})});'
    raw = raw.replace(b"var g_pageInfo", duplicate.encode() + b"var g_pageInfo")
    retained = offer(raw)
    assert retained.quest_id == QUEST and retained.raw_sha256 == sha256(raw).hexdigest()
    verify_wowhead_quest_offer(retained)
    kwargs["expected_sha256"] = sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="Missing or ambiguous"):
        parse_wowhead_quest_start(raw, **kwargs)
    assert parse_wowhead_quest_start(raw, **kwargs, allow_unrelated_gatherers=True).quest_id == QUEST

    conflict = f'WH.Gatherer.addData(5, 1, {json.dumps({str(QUEST): {"name_enus": "Different offer"}})});'
    with pytest.raises(ValueError, match="Conflicting requested quest Gatherer data"):
        offer(raw.replace(b"var g_pageInfo", conflict.encode() + b"var g_pageInfo"))


def test_actual_retained_identity_description_and_scalar_start_parse_offline():
    path = RETAINED / "provider/raw/f53226ec54323a400168d23f09780ae2aea0bfc67f0ffb1e8e833314b9fea0d7.bin"
    if not path.exists():
        pytest.skip("Local investigative originals are not shipped as fixtures")
    raw = path.read_bytes()
    kwargs = dict(source_url="https://www.wowhead.com/quest=27158/the-battle-for-andorhal",
        expected_sha256=path.stem, quest_id=27158, expected_quest_name="The Battle for Andorhal", observed_utc="2026-11-21T02:08:39Z")
    retained = parse_wowhead_quest_offer(raw, **kwargs)
    assert (retained.start_npc_id, retained.start_npc_name, retained.faction) == (10838, "Commander Ashlam Valorfist", "alliance")
    assert retained.description and retained.description.startswith("Hurry, <name>...")
    assert retained.description.endswith("he will put you on the first flight out there.")
    assert not retained.issues
    start = parse_wowhead_quest_start(raw, **kwargs, expected_giver_name=retained.start_npc_name,
        allow_unrelated_gatherers=True)
    assert (start.x, start.y, start.npc_id) == (42.6, 84, retained.start_npc_id)
    verify_wowhead_quest_offer(retained)
