"""Only source-witnessed wiki transport spelling can vary in frozen structure."""

import json
from copy import deepcopy

import pytest
from test_guide_authoring import draft_for, plain_page, plan_for, sources

from pipeline.research.guide_authoring import bind_author_prose
from pipeline.research.guide_body import GuideBodyDraftPayload, validate_body

PREFIX = "https://warcraft.wiki.gg/wiki/"


def case(tmp_path, *, witness=True):
    extra = '<p>The <a href="/wiki/Settler%27s_Hall_%28old%29">Settler hall</a> keeps records.</p>'
    library, units = sources(tmp_path, extra_html=extra)
    page = plain_page("instance")
    for portrait in (page.characters[0].default, page.characters[0].revealed):
        portrait.wiki_url = PREFIX + "Settler's_Hall_(old)"
    selection, plan, _ = plan_for(page, library, units)
    full = draft_for(page, units[0]["evidence_id"])
    for portrait in (full.page.characters[0].default, full.page.characters[0].revealed):
        portrait.wiki_url = PREFIX + "Settler%27s_Hall_%28old%29"
    records = {row["evidence_id"]: row for row in units if witness or "Settler" not in row["text"]}
    return library, selection, plan, full, records


def consume(consumer, library, selection, plan, full, records):
    if consumer == "body":
        value = full.model_dump(mode="json")
        value["page"].pop("at_a_glance")
        value["field_evidence"] = [
            row for row in value["field_evidence"] if row["field_path"] != "/at_a_glance/text"
        ]
        body = GuideBodyDraftPayload.model_validate_json(json.dumps(value))
        validate_body(
            body, selection=selection, plan=plan, library=library, original_records=records
        )
        return body
    return bind_author_prose(
        full,
        prepared_plan=plan,
        selection=selection,
        library=library,
        offered_evidence_ids=records,
        lore_targets=[],
    )


@pytest.mark.parametrize("consumer", ["body", "binder"])
def test_both_consumers_accept_delivered_literal_link_without_mutating_payload_or_selection(
    tmp_path, consumer
):
    library, selection, plan, full, records = case(tmp_path)
    before = (
        deepcopy(full.model_dump(mode="json")),
        selection.model_dump_json(),
        deepcopy(library._records),
    )
    consume(consumer, library, selection, plan, full, records)
    assert full.model_dump(mode="json") == before[0] and selection.model_dump_json() == before[1]
    assert library._records == before[2]


@pytest.mark.parametrize("consumer", ["body", "binder"])
def test_both_consumers_require_current_delivered_witness_not_library_cache(tmp_path, consumer):
    library, selection, plan, full, records = case(tmp_path, witness=False)
    with pytest.raises(ValueError, match="Body changed|Writer changed"):
        consume(consumer, library, selection, plan, full, records)


@pytest.mark.parametrize("consumer", ["body", "binder"])
@pytest.mark.parametrize(
    "value",
    [
        PREFIX + "Different_title",
        PREFIX + "settler%27s_Hall_%28old%29",
        "https://wowpedia.fandom.com/wiki/Settler%27s_Hall_%28old%29",
        "http://warcraft.wiki.gg/wiki/Settler%27s_Hall_%28old%29",
        "https://warcraft.wiki.gg.evil.example/wiki/Settler%27s_Hall_%28old%29",
        PREFIX + "Settler%27s_Hall_%28old%29?oldid=7",
        PREFIX + "Settler%27s_Hall_%28old%29#Elsewhere",
        PREFIX + "Settler%2527s_Hall_%2528old%2529",
        PREFIX + "Settler%ZZs_Hall",
        PREFIX + "%FF",
    ],
)
def test_both_consumers_preserve_identity_origin_scope_and_single_decoding(
    tmp_path, consumer, value
):
    library, selection, plan, full, records = case(tmp_path)
    full.page.characters[0].default.wiki_url = value
    with pytest.raises(ValueError):
        consume(consumer, library, selection, plan, full, records)


@pytest.mark.parametrize("consumer", ["body", "binder"])
@pytest.mark.parametrize("fault", ["role", "disclosure", "navigation", "media"])
def test_transport_equivalence_never_masks_other_metadata_changes(tmp_path, consumer, fault):
    library, selection, plan, full, records = case(tmp_path)
    if fault == "role":
        full.page.characters[0].initial_roles.shared = "enemy"
    elif fault == "disclosure":
        full.page.characters[0].disclosure.presence_is_spoiler = True
    elif fault == "navigation":
        full.page.parent_zone_id = "zone-elsewhere"
    else:
        for portrait in (full.page.characters[0].default, full.page.characters[0].revealed):
            portrait.image.alt_text = "Changed media metadata"
    with pytest.raises(ValueError):
        consume(consumer, library, selection, plan, full, records)


def test_existing_native_components_and_cold_import_keep_distinct_transport_bytes(
    tmp_path, monkeypatch
):
    import test_guide_accepted_prefix_v3 as existing

    original = existing.PrefixQualityRunner

    class TransportRunner(original):
        def response(self, prompt):
            result = super().response(prompt)
            if result["name"] == "submit_guide_body":
                result["arguments"]["page"]["wiki_url"] = result["arguments"]["page"][
                    "wiki_url"
                ].replace("/The_School", "/%54he_School")
            return result

    monkeypatch.setattr(existing, "PrefixQualityRunner", TransportRunner)
    existing.test_v3_service_starts_with_cast_and_cold_qualifies_composed_output(
        tmp_path, monkeypatch
    )
    child = tmp_path / "research-codex-accepted-cast-school" / "editorial/instance-school"
    selected = json.loads((child / "guide-selection.json").read_bytes())
    body = json.loads((child / "guide-body-0.json").read_bytes())["payload"]
    assert selected["wiki_url"].endswith("/The_School")
    assert body["page"]["wiki_url"].endswith("/%54he_School")


@pytest.mark.parametrize(
    "path",
    [
        "/characters",
        "/characters/0",
        "/characters/0/default/description/text",
        "/history_sections",
        "/parent_zone_id",
    ],
)
def test_section_gap_reports_keep_exact_evidence_and_material_incompleteness(tmp_path, path):
    from pipeline.research.guide_authoring import WriterGap

    library, selection, plan, full, records = case(tmp_path)
    gap = WriterGap(
        key="unsettled-source",
        field_path=path,
        explanation="The original source does not settle this question.",
        material=True,
        evidence_ids=[next(iter(records))],
    )
    full.writer_gaps = [gap]
    before = full.model_dump_json()
    body = consume("body", library, selection, plan, full, records)
    bound = consume("binder", library, selection, plan, full, records)
    assert body.writer_gaps == [gap] and bound.draft.writer_gaps == [gap]
    assert gap.explanation in bound.gaps
    assert full.model_dump_json() == before


@pytest.mark.parametrize(
    "path",
    [
        "/at_a_glance",
        "/at_a_glance/text",
        "/page/characters",
        "/missing",
        "/characters/-1",
        "/characters/1000",
        "/characters/01",
        "/characters/0/missing",
    ],
)
def test_body_gap_cannot_escape_component_or_name_nonexistent_target(tmp_path, path):
    from pipeline.research.guide_authoring import WriterGap

    library, selection, plan, full, records = case(tmp_path)
    full.writer_gaps = [
        WriterGap(
            key="bad-target",
            field_path=path,
            explanation="No authority to change this target.",
            material=True,
            evidence_ids=[next(iter(records))],
        )
    ]
    with pytest.raises(ValueError, match="Body gap target must exist"):
        consume("body", library, selection, plan, full, records)


def test_collection_gap_still_needs_actual_original_and_links_still_need_authored_leaf(tmp_path):
    from pipeline.research.guide_authoring import LoreLinkOccurrence, WriterGap

    library, selection, plan, full, records = case(tmp_path)
    full.writer_gaps = [
        WriterGap(
            key="unread",
            field_path="/characters",
            explanation="Unread source is not proof.",
            material=True,
            evidence_ids=["ev-not-delivered"],
        )
    ]
    with pytest.raises(ValueError):
        consume("body", library, selection, plan, full, records)
    full.writer_gaps = []
    full.lore_links = [
        LoreLinkOccurrence(
            field_path="/characters",
            exact_phrase="Líana",
            target_id="not-approved",
            target_uri=None,
            context_evidence_ids=[next(iter(records))],
        )
    ]
    with pytest.raises(ValueError, match="Body links must belong"):
        consume("body", library, selection, plan, full, records)
