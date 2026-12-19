"""Approved v2 separates page labels from unknown coordinate dataset versions."""

import json
import re
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256

import pytest
from test_guide_coordinates import NPC, URL, page
from test_guide_maps import actual_giver_binding, qualified_catalog
from test_guide_quest_coordinates import GIVER, QUEST, QUEST_NAME, quest_page
from test_guide_quest_coordinates import URL as QUEST_URL
from test_guide_quest_start_maps import mapper as multi_mapper
from test_guide_quest_start_maps import originals

from pipeline.research.guide_maps import (
    CURRENT_MAP_QUALIFICATION,
    LEGACY_MAP_QUALIFICATION,
    MapResolution,
    parse_wowhead_mapper,
    resolve_giver_map,
    retained_map_qualification_policy,
)
from pipeline.research.guide_quest_coordinates import parse_wowhead_quest_start


def parsed(raw=None):
    raw = page().replace(b"Live (12.1.5)", b"Live (12.1.7)") if raw is None else raw
    return parse_wowhead_mapper(raw, source_url=URL, expected_sha256=sha256(raw).hexdigest(),
        npc_id=NPC, observed_utc="2026-11-30T05:00:00Z")


def resolve(mapper, *, policy=CURRENT_MAP_QUALIFICATION):
    library, offered, candidate = actual_giver_binding()
    return resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
        offered_evidence_ids=offered, depiction_key="standing", external_mapper=mapper,
        qualification_policy=policy)


def test_unknown_dataset_version_can_be_admitted_without_claiming_build_equality():
    mapper = parsed()
    result = resolve(mapper)
    assert result.status == "resolved" and result.target.ui_map_id == 22
    assert (result.target.x, result.target.y) == pytest.approx((.492, .548))
    proof = result.coordinate_provenance
    assert proof["qualification_policy"] == CURRENT_MAP_QUALIFICATION
    assert proof["page_environment_version"] == proof["live_version"] == "12.1.7"
    assert proof["coordinate_dataset_version"] is None
    assert proof["page_version_matches_catalog"] is False
    assert result.catalog_build == "12.1.5.70961"
    assert proof["raw_sha256"] == mapper.raw_sha256
    assert json.loads(mapper.mapper_json)["28"][0] == proof["raw_record"]


def test_legacy_version_failure_and_exact_historical_resolution_stay_legacy():
    failed = resolve(parsed(), policy=LEGACY_MAP_QUALIFICATION)
    before = deepcopy(failed.model_dump(mode="json"))
    assert failed.status == "gap" and failed.target is None
    assert "qualification_policy" not in failed.coordinate_provenance
    assert retained_map_qualification_policy(failed) == LEGACY_MAP_QUALIFICATION
    assert resolve(parsed(), policy=retained_map_qualification_policy(failed)).model_dump(mode="json") == before
    assert failed.model_dump(mode="json") == before
    accepted = resolve(parsed(page()), policy=LEGACY_MAP_QUALIFICATION)
    assert accepted.status == "resolved"
    saved = MapResolution.model_validate_json(accepted.model_dump_json())
    assert resolve(parsed(page()), policy=retained_map_qualification_policy(saved)) == accepted
    assert "page_environment_version" not in accepted.coordinate_provenance


def test_current_result_reproduces_under_its_recorded_policy_and_rejects_unknown_policy():
    current = resolve(parsed())
    assert resolve(parsed(), policy=retained_map_qualification_policy(current)) == current
    invalid = current.model_copy(deep=True)
    invalid.coordinate_provenance["qualification_policy"] = "unreviewed_policy"
    with pytest.raises(ValueError, match="Unknown retained map qualification policy"):
        retained_map_qualification_policy(invalid)
    with pytest.raises(ValueError, match="Unknown map qualification policy"):
        resolve(parsed(), policy="unreviewed_policy")


@pytest.mark.parametrize("fault", ["dataset-build", "dataset-environment", "top-level-build", "wrong-ui-map",
    "legacy-id-only", "wrong-map-name", "multiple", "phase", "bounds", "conflicting-page-environment"])
def test_unknown_version_admission_preserves_all_map_identity_and_ambiguity_guards(fault):
    record = {"uiMapId": 22, "uiMapName": "Western Plaguelands", "coords": [[49.2, 54.8]], "count": 1}
    locations = {"28": [record]}
    if fault == "dataset-build":
        record["datasetBuild"] = "12.1.7.80000"
    elif fault == "dataset-environment":
        record["dataEnv"] = "PTR"
    elif fault == "top-level-build":
        locations["datasetBuild"] = "12.1.7.80000"
    elif fault == "wrong-ui-map":
        record["uiMapId"] = 23
    elif fault == "legacy-id-only":
        record.pop("uiMapId")
    elif fault == "wrong-map-name":
        record["uiMapName"] = "Another map"
    elif fault == "multiple":
        record.update(coords=[[49.2, 54.8], [50, 55]], count=2)
    elif fault == "phase":
        record["phase"] = "later"
    elif fault == "bounds":
        record["coords"] = [[101, 54.8]]
    raw = page(locations=locations).replace(b"Live (12.1.5)", b"Live (12.1.7)")
    if fault == "conflicting-page-environment":
        raw += b'<script type="application/json" id="data.WAS.init">{}</script>'
        with pytest.raises(ValueError, match="unique structured"):
            parsed(raw)
        return
    result = resolve(parsed(raw))
    assert result.status == "gap" and result.target is None and result.gaps


@pytest.mark.parametrize("fault", ["classic", "ptr", "changed-raw", "wrong-npc-name"])
def test_v2_does_not_weaken_provider_identity_environment_or_raw_integrity(fault):
    mapper = parsed()
    if fault in {"classic", "ptr"}:
        raw = mapper.raw_bytes.replace(b'"dataEnv":"Live","dataTree":"Retail"',
            b'"dataEnv":"PTR","dataTree":"Retail"' if fault == "ptr" else b'"dataEnv":"Live","dataTree":"Classic"')
        with pytest.raises(ValueError):
            parsed(raw)
    elif fault == "changed-raw":
        with pytest.raises(ValueError):
            resolve(replace(mapper, raw_bytes=mapper.raw_bytes + b"changed"))
    else:
        result = resolve(parsed(page(name="Another person")))
        assert result.status == "gap" and result.target is None


def test_quest_marker_crosscheck_uses_actual_map_and_point_not_page_version_equality(tmp_path):
    library, offered, candidate = originals(tmp_path)
    source = multi_mapper()
    raw = source.raw_bytes.replace(b"Live (12.1.5)", b"Live (12.1.7)")
    source = parse_wowhead_mapper(raw, source_url=source.source_url, expected_sha256=sha256(raw).hexdigest(),
        npc_id=source.npc_id, observed_utc=source.observed_utc)
    raw = quest_page().replace(b"Live (12.1.5)", b"Live (12.1.8)")
    marker = parse_wowhead_quest_start(raw, source_url=QUEST_URL, expected_sha256=sha256(raw).hexdigest(),
        quest_id=QUEST, expected_quest_name=QUEST_NAME, expected_giver_name=GIVER,
        observed_utc=source.observed_utc)
    kwargs = dict(catalog=qualified_catalog(), library=library, offered_evidence_ids=offered,
        depiction_key="standing", external_mapper=source, external_quest_start=marker)
    current = resolve_giver_map(candidate, **kwargs)
    assert current.status == "resolved" and (current.target.x, current.target.y) == pytest.approx((.47, .638))
    assert current.coordinate_provenance["page_environment_version"] == "12.1.7"
    assert current.coordinate_provenance["quest_start"]["page_environment_version"] == "12.1.8"
    assert current.coordinate_provenance["quest_start"]["coordinate_dataset_version"] is None
    legacy = resolve_giver_map(candidate, qualification_policy=LEGACY_MAP_QUALIFICATION, **kwargs)
    assert legacy.status == "gap" and legacy.target is None
    wrong = resolve_giver_map(candidate, **{**kwargs, "external_quest_start": replace(marker, x=45.2, y=72.6)})
    assert wrong.status == "gap" and wrong.target is None


@pytest.mark.parametrize("level", ["dataset", "location", "start"])
def test_quest_side_dataset_metadata_cannot_bypass_the_proof_chain(level):
    text = quest_page().decode()
    match = re.search(r"new Mapper\(\s*", text)
    original, consumed = json.JSONDecoder().raw_decode(text[match.end():])
    location = original["objectives"]["28"]
    target = original if level == "dataset" else location if level == "location" else location["levels"][0][0]
    target["datasetBuild"] = "12.1.7.80000"
    raw = (text[:match.end()] + json.dumps(original) + text[match.end() + consumed:]).encode()
    with pytest.raises(ValueError, match="unqualified"):
        parse_wowhead_quest_start(raw, source_url=QUEST_URL, expected_sha256=sha256(raw).hexdigest(),
            quest_id=QUEST, expected_quest_name=QUEST_NAME, expected_giver_name=GIVER,
            observed_utc="2026-11-30T05:00:00Z")
