"""Current page JSON is order-independent; old acquisition proof stays replayable."""

import json
import re
from hashlib import sha256

import httpx
import pytest
from test_guide_coordinates import NAME, NPC, URL, client, page, page_environment
from test_guide_quest_coordinates import GIVER, QUEST, QUEST_NAME, quest_page
from test_guide_quest_coordinates import URL as QUEST_URL

from pipeline.research.guide_coordinates import (
    CURRENT_POLICY,
    POLICY,
    _result_metadata,
    retained_provider_snapshot,
)
from pipeline.research.guide_maps import parse_wowhead_mapper
from pipeline.research.guide_provider_reuse import RetainedProviderArchive
from pipeline.research.guide_quest_coordinates import (
    CURRENT_PAGE_ENVIRONMENT,
    LEGACY_PAGE_ENVIRONMENT,
    live_page_environment_span,
    parse_wowhead_quest_start,
)
from pipeline.research.guide_quest_offer_capture import (
    LEGACY_OFFER_CAPTURE_POLICY,
    parse_wowhead_quest_offer,
    verify_wowhead_quest_offer,
)
from pipeline.research.runtime import digest

ELEMENT = r'<script type="application/json" id="data.WAS.init">.*?</script>'


def reordered(raw, entity_type):
    context = {"dataTree": "Retail", "unrelated": "extra context", "game": "WoW",
        "entityType": entity_type, "channelGroup": "Database Detail", "dataEnv": "Live",
        "universe": "Warcraft", "channelName": entity_type}
    element = '<script type="application/json" id="data.WAS.init">' + json.dumps(
        {"ads": ["skin"], "targetData": context}, indent=2) + '</script>'
    text = re.sub(r'var env\s*=\s*\{[^;]+\};', '', raw.decode())
    return re.sub(ELEMENT, lambda _: element, text, count=1, flags=re.DOTALL).encode()


def test_current_npc_acquisition_handles_reordered_intervening_json_and_exact_replay(tmp_path):
    raw = reordered(page(), "NPC")
    # An unrelated script is neither source evidence for nor against this
    # page's own unique, positively identified detail context.
    raw += b'<script>var other={"dataEnv":"PTR","dataTree":"Classic"};</script>'
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=raw))
    result = provider.fetch(NPC, NAME, operation_id="new")
    receipt_path = provider.receipt_path("new")
    original = receipt_path.read_bytes()
    receipt = json.loads(original)
    assert receipt["schema_version"] == CURRENT_POLICY
    assert receipt["page_environment_policy"] == CURRENT_PAGE_ENVIRONMENT
    assert receipt["page_environment_version"] == result.live_version
    assert provider.fetch(NPC, NAME, operation_id="new") == result
    assert receipt_path.read_bytes() == original and len(calls) == 1
    assert provider.policy["policy"] == POLICY  # transport rules did not change


def test_quest_acquisition_and_offer_capture_use_the_same_structured_context(tmp_path):
    raw = reordered(quest_page(), "Quest")
    provider, calls = client(tmp_path, lambda req: httpx.Response(200, content=raw))
    result = provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest")
    assert provider.fetch_quest_start(QUEST, QUEST_NAME, GIVER, operation_id="quest") == result
    assert len(calls) == 1
    offer = parse_wowhead_quest_offer(raw, source_url=QUEST_URL, expected_sha256=sha256(raw).hexdigest(),
        quest_id=QUEST, expected_quest_name=QUEST_NAME, observed_utc=result.observed_utc)
    verify_wowhead_quest_offer(offer)
    field = next(field for field in offer.capture.fields if field.name == "environment")
    assert json.loads(field.text)["targetData"]["dataTree"] == "Retail"
    assert offer.capture.parser_version.endswith(".v2")


@pytest.mark.parametrize("fault", ["ptr", "classic", "wrong-entity", "missing", "duplicate", "duplicate-key"])
def test_incidental_live_strings_cannot_rescue_a_wrong_or_ambiguous_page_context(fault):
    text = page().decode()
    element = page_environment("NPC", dataEnv="PTR") if fault == "ptr" else (
        page_environment("NPC", dataTree="Classic") if fault == "classic" else page_environment("Quest"))
    if fault in {"ptr", "classic", "wrong-entity"}:
        text = re.sub(ELEMENT, lambda _: element, text, count=1, flags=re.DOTALL)
    elif fault == "missing":
        text = re.sub(ELEMENT, "", text, count=1, flags=re.DOTALL)
    elif fault == "duplicate":
        text += page_environment()
    else:
        text = text.replace('"targetData":{', '"targetData":{"dataEnv":"PTR",', 1)
    with pytest.raises(ValueError):
        live_page_environment_span(text, entity_type="NPC")


def test_old_v1_receipt_and_index_replay_the_recorded_legacy_parser_without_rewriting(tmp_path):
    # Deliberately model the pre-v2 receipt format, including a legacy-only
    # environment span. This is a synthetic protocol fixture, not a live result.
    raw = re.sub(ELEMENT.encode(), b"", page(), count=1, flags=re.DOTALL)
    provider, calls = client(tmp_path, lambda req: pytest.fail("Legacy replay must not fetch"))
    saved = parse_wowhead_mapper(raw, source_url=URL, expected_sha256=sha256(raw).hexdigest(), npc_id=NPC,
        observed_utc="2026-11-20T00:00:00Z", page_environment_policy=LEGACY_PAGE_ENVIRONMENT)
    metadata = _result_metadata(saved, page_environment_policy=LEGACY_PAGE_ENVIRONMENT)
    request = {"npc_id": NPC, "expected_name": NAME, "url": f"https://www.wowhead.com/npc={NPC}", "policy": provider.policy}
    receipt = {"schema_version": POLICY, "id": "legacy", "fingerprint": digest(request),
        "npc_id": NPC, "expected_name": NAME, "status": "acquired",
        "requests": [{"raw_sha256": saved.raw_sha256}], **metadata, "result_sha256": digest(metadata)}
    provider.raw_path(saved.raw_sha256).parent.mkdir(parents=True, exist_ok=True)
    provider.raw_path(saved.raw_sha256).write_bytes(raw)
    path = provider.receipt_path("legacy")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt))
    original = path.read_bytes()
    assert provider.fetch(NPC, NAME, operation_id="legacy") == saved
    snapshot = retained_provider_snapshot(receipt, "legacy")
    assert snapshot["provider_policy"] == POLICY and "page_environment_policy" not in snapshot
    assert retained_provider_snapshot({**receipt, "page_environment_policy": CURRENT_PAGE_ENVIRONMENT,
        "page_environment_version": "unbound extension"}, "legacy") == snapshot
    archive = RetainedProviderArchive(provider.directory, {
        str(file.relative_to(provider.directory)).replace("\\", "/"): sha256(file.read_bytes()).hexdigest()
        for file in provider.directory.rglob("*") if file.is_file() and file.name != ".research.lock"})
    assert archive.verify("legacy") == saved
    assert path.read_bytes() == original and not calls


def test_legacy_offer_capture_still_reconstructs_with_its_exact_original_policy():
    raw = re.sub(ELEMENT.encode(), b"", quest_page(), count=1, flags=re.DOTALL)
    offer = parse_wowhead_quest_offer(raw, source_url=QUEST_URL, expected_sha256=sha256(raw).hexdigest(),
        quest_id=QUEST, expected_quest_name=QUEST_NAME, observed_utc="2026-11-20T00:00:00Z",
        page_environment_policy=LEGACY_PAGE_ENVIRONMENT)
    assert offer.capture.parser_version == LEGACY_OFFER_CAPTURE_POLICY
    before = offer.capture.model_dump(mode="json")
    verify_wowhead_quest_offer(offer)
    assert offer.capture.model_dump(mode="json") == before
    with pytest.raises(ValueError, match="unique structured"):
        parse_wowhead_quest_start(raw, source_url=QUEST_URL, expected_sha256=sha256(raw).hexdigest(),
            quest_id=QUEST, expected_quest_name=QUEST_NAME, expected_giver_name=GIVER, observed_utc=offer.observed_utc)
