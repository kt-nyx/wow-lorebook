"""Off-zone Start metadata remains a hint until ordinary map qualification."""

import pytest
from test_guide_maps import observation, qualified_catalog
from test_guide_stories import payload_for, quest_library

from pipeline.research.guide_entries import entry_map_catalog_candidates
from pipeline.research.guide_maps import resolve_giver_map
from pipeline.research.guide_stories import StoryDecisionPayload, observe_quests


def fixture(tmp_path, start, *, faction="Both"):
    library, offered = quest_library(tmp_path, rows=[dict(id=101,title="Outside Invitation",side=faction,
        category="Western Plaguelands",previous="None",start=start)])
    quest = observe_quests(library,offered)[0]
    data=payload_for([quest])
    data["groups"][0]["entries"][0]["giver_name"]="Warden Lysa"
    entry=StoryDecisionPayload.model_validate(data).groups[0].entries[0]
    return library,offered,quest,entry


@pytest.mark.parametrize(("city","map_id","parent","point"),[
    ("Stormwind City",84,13,(25.9,29.3)),("Orgrimmar",85,12,(32,68)),
])
def test_observed_offzone_start_supplies_catalog_identity_and_resolves_without_guess(tmp_path,city,map_id,parent,point):
    library,offered,quest,entry=fixture(tmp_path,f"[[Warden Lysa]] {{{{co|{point[0]}|{point[1]}|{city}}}}}")
    catalog=qualified_catalog()
    rows=entry_map_catalog_candidates(name="Western Plaguelands",entries=[entry],quests=[quest],library=library,map_catalog=catalog)
    assert map_id in {row["ui_map_id"] for row in rows}
    assert all(row["name"] in {"Western Plaguelands",city} for row in rows)
    candidate=observation(quest)
    candidate.map_identity=candidate.map_identity.model_copy(update={"name":city,"ui_map_id":map_id,"parent_ui_map_id":parent})
    result=resolve_giver_map(candidate,catalog=catalog,library=library,offered_evidence_ids=offered,depiction_key="standing")
    assert result.status=="resolved"
    assert result.target.ui_map_id==map_id
    assert (result.target.x,result.target.y)==(point[0]/100,point[1]/100)


@pytest.mark.parametrize("defect",["wrong-giver","wrong-faction","ambiguous","nested","cropped","prose-only","derived"])
def test_unbound_or_incomplete_coordinate_text_cannot_expand_map_hints(tmp_path,defect):
    starts={
        "wrong-giver":"[[Other Contact]] {{co|25.9|29.3|Stormwind City}}",
        "wrong-faction":"Horde: [[Warden Lysa]] {{co|25.9|29.3|Stormwind City}}",
        "ambiguous":"[[Warden Lysa]] {{co|25.9|29.3|Stormwind City}}; [[Warden Lysa]] {{co|32|68|Orgrimmar}}",
        "nested":"{{Unknown|[[Warden Lysa]] {{co|25.9|29.3|Stormwind City}}}}",
        "prose-only":"[[Warden Lysa]]",
    }
    library,offered,quest,entry=fixture(tmp_path,starts.get(defect,"[[Warden Lysa]] {{co|25.9|29.3|Stormwind City}}"),faction="Alliance")
    if defect=="cropped":
        original=library.record(quest.giver_evidence_ids[0])
        cropped=library.read(quest.document_id,selection="field:"+original["field_id"],max_chars=15)["units"][0]
        quest=quest.model_copy(update={"giver_evidence_ids":[cropped["evidence_id"]]})
    elif defect=="derived":
        library._records[quest.giver_evidence_ids[0]]["source_provenance"]="legacy_derived_parser_observation"
    rows=entry_map_catalog_candidates(name="Western Plaguelands",entries=[entry],quests=[quest],library=library,map_catalog=qualified_catalog())
    assert {row["name"] for row in rows}=={"Western Plaguelands"}
