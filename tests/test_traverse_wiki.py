from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.common.run_context import ensure_run_context
from pipeline.discovery.enrich import run_discovery_enrich
from pipeline.discovery.storyline_html import parse_storyline_html
from pipeline.discovery.workflow import run_discovery_workflow
from pipeline.generate.outline_inputs import collect_inputs
from pipeline.generate.saved_evidence import SavedEvidence
from pipeline.ingest.fetch_wiki import FetchedSource
from pipeline.ingest.traverse_wiki import (
    _build_link_category_cache,
    run_traverse_quests,
    run_traverse_seed,
)
from tests.factories.snapshots import with_required_snapshot_schema

STORYLINE_HTML = Path("tests/fixtures/storyline/western_plaguelands_storyline.html").read_text(
    encoding="utf-8"
)
ZONE_ID = "zone-example"
ZONE_NAME = "Example Zone"
DENYLIST_LINKS = {
    "/wiki/Lordaeron",
    "/wiki/Eastern_Kingdoms",
    "/wiki/Hinterlands",
    "/wiki/Western_Plaguelands_Quests",
}

# Minimal Questbox parse tree so quest fetches yield a structured QuestRecord.
QUEST_PARSETREE = (
    "<root><template><title>Questbox</title>"
    "<part><name> start </name><equals>=</equals>"
    "<value> [[Quest Giver]] {{Co|50.0|50.0|Example Zone}}\n</value></part>"
    "<part><name> category </name><equals>=</equals><value> Example Zone\n</value></part>"
    "</template>\nQuest narrative description about the front lines.\n</root>\n"
)


def _quest_fetch_payload() -> FetchedSource:
    return FetchedSource(
        "Quest page body with narrative description about the front lines.",
        "mw:100",
        "section:lead paragraph:1",
        [
            {
                "section_role": "description",
                "text": "Quest narrative description about the front lines.",
            }
        ],
        [],
        [],
        "",
        QUEST_PARSETREE,
    )


def _write_ingest_fixtures(context, ingest_dir: Path) -> None:
    snapshots = [
        {
            "entity_id": ZONE_ID,
            "entity_type": "zone",
            "slug": "example-zone",
            "name": ZONE_NAME,
            "source_id": "src-zone",
            "source_class": "warcraft_wiki",
            "url": "https://warcraft.wiki.gg/wiki/Example_Zone",
            "revision_id": "mw:1",
            "captured_at": "2026-01-01T00:00:00Z",
            "locator": "section:lead paragraph:1",
            "body": "Zone body",
            "section_blocks": [{"section_role": "quests", "text": f"See {ZONE_NAME} storyline"}],
            "wiki_links": [],
            "structured_links": [],
            "retrieval_mode": "live",
            "selection_version": "v1",
            "policy_version": "v1",
            "manifest_run_id": "run-v1",
            "parent_zone_id": "",
            "requested_revision_id": "",
            "priority": 1,
        }
    ]
    manifest = [
        {
            "entity_id": ZONE_ID,
            "entity_type": "zone",
            "slug": "example-zone",
            "name": ZONE_NAME,
            "source_id": "src-zone",
            "source_url": "https://warcraft.wiki.gg/wiki/Example_Zone",
            "source_class": "warcraft_wiki",
            "selection_version": "v1",
            "policy_version": "v1",
            "manifest_run_id": "run-v1",
        }
    ]
    (ingest_dir / "source_snapshots.json").write_text(
        json.dumps(with_required_snapshot_schema(snapshots), indent=2), encoding="utf-8"
    )
    (ingest_dir / "source_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    decisions_dir = context.data_dir / "decisions"
    decisions_dir.mkdir(parents=True, exist_ok=True)
    (decisions_dir / "location_selection_decisions.json").write_text(
        json.dumps(
            {
                "schema_version": "location_selection.v1",
                "producer": "discovery",
                "decisions": [],
                "coverage": [],
            }
        ),
        encoding="utf-8",
    )
    (decisions_dir / "entity_kind_decisions.json").write_text(
        json.dumps({"schema_version": "entity_kind_decision.v1", "decisions": []}),
        encoding="utf-8",
    )


def _write_location_candidates(context, rows: list[dict[str, object]]) -> None:
    decisions_dir = context.data_dir / "decisions"
    decisions = []
    entity_decisions = []
    for index, row in enumerate(rows):
        location_id = str(row["location_id"])
        title = str(row["name"])
        entity_id = f"entity-kind-{location_id.removeprefix('location-')}"
        decisions.append(
            {
                "schema_version": "location_selection_decision.v1",
                "decision_id": f"location-selection-example-{index}",
                "zone_id": ZONE_ID,
                "location_id": location_id,
                "name": title,
                "source_link": str(row["source_link"]),
                "source_relation": row.get("source_relation", "maps_subregions"),
                "candidate_rank": int(row.get("candidate_rank", index)),
                "state": row.get("state", "candidate"),
                "entity_kind": row.get("entity_kind", "unknown"),
                "entity_kind_decision_id": entity_id,
                "source_ids": ["src-zone"],
                "reason_codes": ["synthetic_candidate"],
            }
        )
        entity_decisions.append(
            {
                "schema_version": "entity_kind_decision.v1",
                "decision_id": entity_id,
                "candidate_id": f"entity-{location_id.removeprefix('location-')}",
                "canonical_title": title,
                "canonical_path": str(row["source_link"]),
                "kind": row.get("entity_kind", "unknown"),
                "confidence": 0.0,
                "source_signals": [],
                "source_ids": ["src-zone"],
                "reason_codes": ["synthetic"],
            }
        )
    (decisions_dir / "location_selection_decisions.json").write_text(
        json.dumps(
            {
                "schema_version": "location_selection.v1",
                "producer": "discovery",
                "decisions": decisions,
                "coverage": [],
            }
        ),
        encoding="utf-8",
    )
    (decisions_dir / "entity_kind_decisions.json").write_text(
        json.dumps({"schema_version": "entity_kind_decision.v1", "decisions": entity_decisions}),
        encoding="utf-8",
    )


@pytest.mark.parametrize("include_related_instances", [False, True])
def test_traverse_only_captures_bounded_typed_instance_list_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, include_related_instances: bool
) -> None:
    context = ensure_run_context("run-test-related-instances", artifacts_root=tmp_path / "runs")
    ingest_dir = context.stage_dir("ingest")
    _write_ingest_fixtures(context, ingest_dir)
    snapshot_path = ingest_dir / "source_snapshots.json"
    manifest_path = ingest_dir / "source_manifest.json"
    zone = json.loads(snapshot_path.read_text(encoding="utf-8"))[0]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    def block(role: str, titles: list[str], **extra: str) -> dict[str, object]:
        return {
            "section_role": role,
            "text": ", ".join(titles),
            "links": [
                {"href": f"/wiki/{title.replace(' ', '_')}", "label": title}
                for title in titles
            ],
            **extra,
        }

    zone["section_blocks"] = [
        block("history_edit", ["Historical Stronghold", "First Vault", "Original Vault"]),
        block("history_edit", ["Original Vault was visited by an expedition.", "Original Vault"]),
        block("history_edit", ["Original Vault changed hands a second time.", "Original Vault"]),
        block("geography_edit", ["First Vault"]),
        block("dungeons_edit", ["Original Vault", "Unregistered Venue"]),
        block("north_edit", ["First Vault"], parent_section_role="instances_edit"),
        block("dungeons_edit", ["First Vault", "Unconfirmed Entry"]),
        block("raids_edit", ["Second Vault", "Over Budget"]),
    ]
    seeded_instance = {
        "entity_id": "instance-original-vault",
        "entity_type": "instance",
        "slug": "original-vault",
        "name": "Original Vault",
        "source_id": "src-original-vault",
        "parent_zone_id": ZONE_ID,
    }
    seeded_url = "https://warcraft.wiki.gg/wiki/Original_Vault"
    snapshot_path.write_text(
        json.dumps([zone, {**zone, **seeded_instance, "url": seeded_url, "section_blocks": []}]),
        encoding="utf-8",
    )
    expected_pages_path = context.root_dir / "source_manifest.json"
    seeds = [*manifest, {**manifest[0], **seeded_instance, "source_url": seeded_url}]
    for path in (manifest_path, expected_pages_path):
        path.write_text(json.dumps(seeds), encoding="utf-8")

    unseeded = {
        "First Vault": "Dungeon",
        "Unconfirmed Entry": "Place",
        "Second Vault": "Raid",
        "Over Budget": "Raid",
        "Historical Stronghold": "Dungeon",
    }
    monkeypatch.setattr(
        "pipeline.ingest.traverse_wiki.entry_kinds",
        lambda title: frozenset({"instance"}) if title in unseeded else frozenset(),
    )
    requests: list[str] = []

    def fetch(url: str, source_class: str, *, include_parsetree: bool = False) -> FetchedSource:
        title = url.rsplit("/", maxsplit=1)[-1].replace("_", " ")
        requests.append(title)
        lead = f"{title} is an encounter venue that overlooks the Example Zone."
        return FetchedSource(
            lead,
            "mw:2",
            "section:lead paragraph:1",
            [{"section_role": "lead", "text": lead}],
            [],
            [],
            f'<table class="infobox"><tr><th>Type</th><td>{unseeded[title]}</td></tr></table>',
        )

    monkeypatch.setattr("pipeline.ingest.traverse_wiki._fetch_url_text", fetch)
    outputs = run_traverse_seed(context, include_related_instances=include_related_instances)
    merged = json.loads(snapshot_path.read_text(encoding="utf-8"))
    related = [row for row in merged if row.get("auxiliary_role") == "related_instance"]
    assert json.loads(expected_pages_path.read_text(encoding="utf-8")) == seeds
    if not include_related_instances:
        assert requests == []
        assert related == []
        return

    assert requests == ["First Vault", "Unconfirmed Entry", "Second Vault"]
    assert [(row["entity_type"], row["entity_id"], row["infobox"]["Type"]) for row in related] == [
        ("zone", ZONE_ID, "Dungeon"),
        ("zone", ZONE_ID, "Raid"),
    ]
    report = json.loads(outputs["traversal_report"].read_text(encoding="utf-8"))
    assert any(row.get("reason") == "related_instance_type_unconfirmed" for row in report["entries"])
    evidence = SavedEvidence(merged)
    inputs = collect_inputs(context, evidence, evidence.captures[0])
    assert set(inputs.targets) == {
        "instance-original-vault", "instance-first-vault", "instance-second-vault"
    }
    target = inputs.targets["instance-first-vault"]
    assert target["url"] == "https://warcraft.wiki.gg/wiki/First_Vault"
    assert target["instance_type"] == "dungeon"
    assert {inputs.sources[alias].text for alias in target["direct_anchors"]} == {
        "First Vault", "First Vault, Unconfirmed Entry"
    }
    assert any(
        inputs.sources[alias].source_role == "related_instance"
        and inputs.sources[alias].text == "Dungeon"
        for alias in target["anchors"]
    )
    seeded = inputs.targets["instance-original-vault"]
    assert seeded["direct_anchors"][0] == seeded["listed_anchors"][0]
    assert inputs.sources[seeded["listed_anchors"][0]].text == "Original Vault, Unregistered Venue"


def test_traverse_keeps_unprobed_locations_when_target_is_met(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = ensure_run_context("run-test-location-coverage", artifacts_root=tmp_path / "runs")
    _write_ingest_fixtures(context, context.stage_dir("ingest"))
    _write_location_candidates(
        context,
        [
            {
                "location_id": f"location-venue-{index}",
                "name": f"Venue {index}",
                "source_link": f"/wiki/Venue_{index}",
            }
            for index in range(10)
        ],
    )
    monkeypatch.setattr(
        "pipeline.ingest.traverse_wiki.fetch_categories_for_titles",
        lambda titles, **_kwargs: {
            title.casefold(): ["Example subzones", "Locations"] for title in titles
        },
    )
    monkeypatch.setattr(
        "pipeline.ingest.traverse_wiki._fetch_url_text",
        lambda *_args, **_kwargs: FetchedSource(
            f"This is a landmark in {ZONE_NAME}.",
            "mw:2",
            "section:lead paragraph:1",
            [{"section_role": "lead", "text": f"A landmark in {ZONE_NAME}."}],
            [],
            [],
            "",
            categories=["Example subzones", "Locations"],
        ),
    )
    run_traverse_seed(context)
    decisions_path = context.data_dir / "decisions" / "location_selection_decisions.json"
    result = json.loads(decisions_path.read_text(encoding="utf-8"))
    coverage = result["coverage"][0]
    assert coverage["probes_attempted"] == coverage["selected_count"] == 8
    assert set(coverage["attempted_candidate_ids"]) == {
        f"location-venue-{index}" for index in range(8)
    }
    assert len(result["decisions"]) == 10
    assert {
        row["location_id"]
        for row in result["decisions"]
        if row["state"] == "deferred" and "probe_target_met" in row["reason_codes"]
    } == {"location-venue-8", "location-venue-9"}


def test_build_link_category_cache_classifies_seed_outbound_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = ensure_run_context("run-test-link-category-cache", artifacts_root=tmp_path / "runs")
    snapshots = [
        {
            "entity_id": ZONE_ID,
            "entity_type": "zone",
            "name": ZONE_NAME,
            "auxiliary_role": "",
            "structured_links": [
                {"href": "/wiki/Human", "label": "Human", "section_role": "lead"},
                {"href": "/wiki/Academy", "label": "Academy", "section_role": "lead"},
                {"href": "/wiki/Lich", "label": "Lich", "section_role": "history"},
                {"href": "/wiki/Third_War", "label": "Third War", "section_role": "history"},
                {
                    "href": "/wiki/Lich_King",
                    "label": "Lich King",
                    "section_role": "history",
                },
                {
                    "href": "/wiki/Grand_Tour",
                    "label": "Grand Tour",
                    "section_role": "in_the_rpg",
                },
            ],
        }
    ]

    def key(title: str) -> str:
        return title.replace("_", " ").strip().casefold()

    def fake_categories(titles: object, **kwargs: object) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        title_list = titles if isinstance(titles, list) else []
        for raw_title in title_list:
            title = str(raw_title)
            if title.startswith("Category:"):
                category = title.split(":", 1)[1]
                result[key(title)] = {
                    "Races": ["World of Warcraft"],
                    "Disambiguations": ["Hidden categories"],
                    "Schools": ["World of Warcraft"],
                    "Liches": ["World of Warcraft creatures"],
                    "Wars": ["Events", "Lore"],
                    "Characters": ["NPCs"],
                }.get(category, [])
                continue
            result[key(title)] = {
                "Human": ["Races"],
                "Academy": ["Disambiguations", "Schools"],
                "Lich": ["Liches"],
                "Third War": ["Wars"],
                "Lich King": ["Characters"],
            }.get(title, [])
        return result

    monkeypatch.setattr("pipeline.ingest.traverse_wiki.fetch_categories_for_titles", fake_categories)

    report_rows: list[dict[str, object]] = []
    cache = _build_link_category_cache(
        context,
        snapshots,
        report_rows,
        "2026-01-01T00:00:00+00:00",
    )

    entries = cache["entries"]
    assert set(entries) == {"academy", "human", "lich", "lich king", "third war"}
    assert entries["human"]["signal"]["disposition"] == "soft_drop"
    assert entries["academy"]["signal"]["disposition"] == "strong_drop"
    assert entries["lich"]["signal"]["disposition"] == "soft_drop"
    assert entries["third war"]["signal"]["bucket"] == "event"
    assert entries["third war"]["signal"]["disposition"] == "strong_include"
    assert entries["lich king"]["signal"]["bucket"] == "person"
    assert report_rows == []


def test_traverse_fetches_v3_quests_from_graph_not_wiki_link_dump(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = ensure_run_context("run-test-traverse", artifacts_root=tmp_path / "runs")
    ingest_dir = context.stage_dir("ingest")
    _write_ingest_fixtures(context, ingest_dir)
    manifest_path = ingest_dir / "source_manifest.json"
    run_discovery_workflow(context, manifest_path)

    fetched_urls: list[str] = []
    throttle_calls: list[float] = []

    def fake_fetch(url: str, source_class: str, *, include_parsetree: bool = False):
        fetched_urls.append(url)
        if "storyline" in url.lower():
            return FetchedSource(
                "Storyline page body",
                "mw:99",
                "section:lead paragraph:1",
                [{"section_role": "part_1", "text": "Part 1"}],
                list(DENYLIST_LINKS) + ["/wiki/The_Endless_Flow"],
                [
                    {
                        "href": "/wiki/The_Endless_Flow",
                        "section_role": "part_1",
                        "label": "The Endless Flow",
                    }
                ],
                STORYLINE_HTML,
            )
        assert include_parsetree, "quest fetches must request the parse tree"
        return _quest_fetch_payload()

    monkeypatch.setattr("pipeline.ingest.traverse_wiki._fetch_url_text", fake_fetch)
    monkeypatch.setattr(
        "pipeline.ingest.traverse_wiki._throttle", lambda seconds: throttle_calls.append(seconds)
    )
    run_traverse_seed(context)
    run_discovery_enrich(context, manifest_path, phase="roster")
    run_traverse_quests(context)

    # Throttle is invoked between quest fetches (D4 politeness).
    assert throttle_calls

    quest_records_path = context.data_dir / "discovery" / "quest_records.jsonl"
    assert quest_records_path.exists()
    record_lines = [
        line for line in quest_records_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert record_lines
    first_record = json.loads(record_lines[0])
    assert first_record["start_npc"] == "Quest Giver"
    assert first_record["has_questbox"] is True

    report_path = context.data_dir / "ingest" / "traversal_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    quest_entries = [
        row
        for row in report.get("entries", [])
        if row.get("role") == "quest" and row.get("status") == "fetched"
    ]
    assert quest_entries
    assert all(row.get("traversal_origin") in {"v3_graph", "hub_resolved"} for row in quest_entries)
    fetched_quest_links = {row.get("link", "") for row in quest_entries}
    assert DENYLIST_LINKS.isdisjoint(fetched_quest_links)
    assert any("The_Endless_Flow" in url for url in fetched_urls)
    assert not any("Into_the_Woods" in url for url in fetched_urls)

    merged = json.loads((ingest_dir / "source_snapshots.json").read_text(encoding="utf-8"))
    storyline_snapshots = [row for row in merged if row.get("auxiliary_role") == "storyline"]
    assert storyline_snapshots
    assert storyline_snapshots[0].get("parse_html")

    v3_rows = json.loads(
        (context.data_dir / "discovery" / "zone_quest_graph_v3.json").read_text(encoding="utf-8")
    )
    parsed = parse_storyline_html(STORYLINE_HTML, zone_id=ZONE_ID, zone_name=ZONE_NAME)
    assert {row["source_link"] for row in parsed if row.get("node_type") == "quest"}.issubset(
        {row.get("link") for row in quest_entries}
    )
    assert len(v3_rows) >= len(parsed)


def test_traverse_resolves_hub_children_from_wiki_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = ensure_run_context("run-test-traverse-hub", artifacts_root=tmp_path / "runs")
    ingest_dir = context.stage_dir("ingest")
    _write_ingest_fixtures(context, ingest_dir)
    manifest_path = ingest_dir / "source_manifest.json"
    run_discovery_workflow(context, manifest_path)

    def fake_fetch(url: str, source_class: str, *, include_parsetree: bool = False):
        if "storyline" in url.lower():
            return FetchedSource(
                "Storyline page body",
                "mw:99",
                "section:lead paragraph:1",
                [{"section_role": "part_1", "text": "Part 1"}],
                ["/wiki/The_Endless_Flow"],
                [
                    {
                        "href": "/wiki/The_Endless_Flow",
                        "section_role": "part_1",
                        "label": "The Endless Flow",
                    }
                ],
                STORYLINE_HTML,
            )
        if "Quest_Hub" in url:
            # A hub/disambiguation page: no Questbox, but it links to child quests
            # that hub resolution must follow.
            return FetchedSource(
                "Hub disambiguation page.",
                "mw:101",
                "section:lead paragraph:1",
                [
                    {
                        "section_role": "other",
                        "text": "This quest chain splits into two linked paths.",
                    }
                ],
                ["/wiki/Quest_Alpha", "/wiki/Quest_Beta"],
                [
                    {"href": "/wiki/Quest_Alpha", "section_role": "other", "label": "Quest Alpha"},
                    {"href": "/wiki/Quest_Beta", "section_role": "other", "label": "Quest Beta"},
                ],
                "",
                "<root>Hub page with no infobox.</root>",
            )
        return _quest_fetch_payload()

    monkeypatch.setattr("pipeline.ingest.traverse_wiki._fetch_url_text", fake_fetch)
    monkeypatch.setattr("pipeline.ingest.traverse_wiki._throttle", lambda seconds: None)
    run_traverse_seed(context)
    run_discovery_enrich(context, manifest_path, phase="roster")

    v3_path = context.data_dir / "discovery" / "zone_quest_graph_v3.json"
    v3_rows = json.loads(v3_path.read_text(encoding="utf-8"))
    hub_node = {
        "zone_id": ZONE_ID,
        "node_type": "quest",
        "cluster_id": "part-hub",
        "cluster_title": "Hub Arc",
        "cluster_order": 0,
        "order_in_cluster": 1,
        "node_id": "quest-hub",
        "title": "Quest Hub",
        "source_link": "/wiki/Quest_Hub",
        "faction_binding": "shared",
    }
    v3_path.write_text(json.dumps([hub_node] + v3_rows, indent=2), encoding="utf-8")

    run_traverse_quests(context)

    report = json.loads(
        (context.data_dir / "ingest" / "traversal_report.json").read_text(encoding="utf-8")
    )
    hub_children = [
        row
        for row in report.get("entries", [])
        if row.get("role") == "quest"
        and row.get("status") == "fetched"
        and row.get("traversal_origin") == "hub_resolved"
    ]
    assert hub_children
    assert all(row.get("hub_resolved_from") == "/wiki/Quest_Hub" for row in hub_children)
    child_links = {row.get("link", "") for row in hub_children}
    assert "/wiki/Quest_Alpha" in child_links
    assert "/wiki/Quest_Beta" in child_links


def test_traverse_skips_defer_location_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = ensure_run_context(
        "run-test-traverse-location-defer", artifacts_root=tmp_path / "runs"
    )
    ingest_dir = context.stage_dir("ingest")
    _write_ingest_fixtures(context, ingest_dir)
    discovery_dir = context.data_dir / "discovery"
    discovery_dir.mkdir(parents=True, exist_ok=True)
    (discovery_dir / "location_profile_targets.json").write_text(
        json.dumps(
            [
                {
                    "zone_id": ZONE_ID,
                    "location_id": "location-include",
                    "name": "Include Hold",
                    "source_link": "/wiki/Include_Hold",
                    "source_section_role": "maps_subregions",
                },
                {
                    "zone_id": ZONE_ID,
                    "location_id": "location-defer",
                    "name": "Defer Hold",
                    "source_link": "/wiki/Defer_Hold",
                    "source_section_role": "maps_subregions",
                },
            ],
            indent=2,
        ),
        encoding="utf-8",
    )
    decisions_dir = context.data_dir / "decisions"
    decisions_dir.mkdir(parents=True, exist_ok=True)
    (decisions_dir / "location_significance_decisions.json").write_text(
        json.dumps(
            [
                {"subject_id": "location-include", "final_decision": "include"},
                {"subject_id": "location-defer", "final_decision": "defer"},
            ],
            indent=2,
        ),
        encoding="utf-8",
    )
    _write_location_candidates(
        context,
        [
            {
                "location_id": "location-include",
                "name": "Include Hold",
                "source_link": "/wiki/Include_Hold",
            },
            {
                "location_id": "location-concept",
                "name": "Abstract Principle",
                    "source_link": "/wiki/Abstract_Principle",
                    "entity_kind": "object_or_concept",
                    "state": "rejected",
            },
        ],
    )

    fetched_urls: list[str] = []

    def fake_fetch(url: str, source_class: str, *, include_parsetree: bool = False):
        fetched_urls.append(url)
        return FetchedSource(
            "Include Hold is a landmark within Example Zone with enough narrative detail for enrichment.",
            "mw:200",
            "section:lead paragraph:1",
            [{"section_role": "lead", "text": "Location profile body."}],
            [],
            [],
            "",
        )

    monkeypatch.setattr("pipeline.ingest.traverse_wiki._fetch_url_text", fake_fetch)
    monkeypatch.setattr(
        "pipeline.ingest.traverse_wiki.fetch_categories_for_titles",
        lambda titles, **_kwargs: {str(title).casefold(): ["Example subzones", "Locations"] for title in titles},
    )
    run_traverse_seed(context)

    assert any("Include_Hold" in url for url in fetched_urls)
    assert not any("Abstract_Principle" in url for url in fetched_urls)


def test_traverse_probes_direct_geography_before_generic_history_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Preliminary ordering is relationship based, not title shape: the history lead is probed and
    # profiled before an alphabetically earlier geography lead.
    context = ensure_run_context(
        "run-test-traverse-location-priority", artifacts_root=tmp_path / "runs"
    )
    ingest_dir = context.stage_dir("ingest")
    _write_ingest_fixtures(context, ingest_dir)
    discovery_dir = context.data_dir / "discovery"
    discovery_dir.mkdir(parents=True, exist_ok=True)
    (discovery_dir / "location_profile_targets.json").write_text(
        json.dumps(
            [
                {
                    "zone_id": ZONE_ID,
                    "location_id": "location-aaa-farm",
                    "name": "Aaa Farm",
                    "source_link": "/wiki/Aaa_Farm",
                    "source_section_role": "maps_subregions",
                    "lore_significant": False,
                },
                {
                    "zone_id": ZONE_ID,
                    "location_id": "location-zzz-tomb",
                    "name": "Zzz Tomb",
                    "source_link": "/wiki/Zzz_Tomb",
                    "source_section_role": "history",
                    "lore_significant": True,
                },
            ],
            indent=2,
        ),
        encoding="utf-8",
    )
    decisions_dir = context.data_dir / "decisions"
    decisions_dir.mkdir(parents=True, exist_ok=True)
    (decisions_dir / "location_significance_decisions.json").write_text(
        json.dumps(
            [
                {"subject_id": "location-aaa-farm", "final_decision": "include"},
                {"subject_id": "location-zzz-tomb", "final_decision": "include"},
            ],
            indent=2,
        ),
        encoding="utf-8",
    )
    _write_location_candidates(
        context,
        [
            {
                "location_id": "location-aaa-farm",
                "name": "Aaa Farm",
                "source_link": "/wiki/Aaa_Farm",
                "source_relation": "maps_subregions",
                "candidate_rank": 1,
            },
            {
                "location_id": "location-zzz-tomb",
                "name": "Zzz Tomb",
                "source_link": "/wiki/Zzz_Tomb",
                "source_relation": "history",
                "candidate_rank": 0,
            },
        ],
    )

    fetched_urls: list[str] = []

    def fake_fetch(url: str, source_class: str, *, include_parsetree: bool = False):
        fetched_urls.append(url)
        return FetchedSource(
            "A direct profile places this landmark in Example Zone with narrative detail.",
            "mw:200",
            "section:lead paragraph:1",
            [{"section_role": "lead", "text": "Location profile body."}],
            [],
            [],
            "",
        )

    monkeypatch.setattr("pipeline.ingest.traverse_wiki._fetch_url_text", fake_fetch)
    monkeypatch.setattr(
        "pipeline.ingest.traverse_wiki.fetch_categories_for_titles",
        lambda titles, **_kwargs: {str(title).casefold(): ["Example subzones", "Locations"] for title in titles},
    )
    monkeypatch.setattr("pipeline.ingest.traverse_wiki._throttle", lambda seconds: None)
    run_traverse_seed(context)

    assert "Aaa_Farm" in fetched_urls[0]
    assert any("Zzz_Tomb" in url for url in fetched_urls)


def test_traverse_fetches_linked_lore_page_not_instance_page_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = ensure_run_context("run-test-instance-lore", artifacts_root=tmp_path / "runs")
    ingest_dir = context.stage_dir("ingest")
    instance_id = "instance-example-dungeon"
    snapshots = [
        {
            "entity_id": ZONE_ID,
            "entity_type": "zone",
            "slug": "example-zone",
            "name": ZONE_NAME,
            "source_id": "src-zone",
            "source_class": "warcraft_wiki",
            "url": "https://warcraft.wiki.gg/wiki/Example_Zone",
            "revision_id": "mw:1",
            "captured_at": "2026-01-01T00:00:00Z",
            "locator": "section:lead paragraph:1",
            "body": "Zone body",
            "section_blocks": [],
            "wiki_links": [],
            "structured_links": [],
            "retrieval_mode": "live",
            "selection_version": "v1",
            "policy_version": "v1",
            "manifest_run_id": "run-v1",
            "parent_zone_id": "",
            "requested_revision_id": "",
            "priority": 1,
        },
        {
            "entity_id": instance_id,
            "entity_type": "instance",
            "slug": "example-dungeon",
            "name": "Example Dungeon",
            "source_id": "src-instance",
            "source_class": "warcraft_wiki",
            "url": "https://warcraft.wiki.gg/wiki/Example_Dungeon",
            "revision_id": "mw:2",
            "captured_at": "2026-01-01T00:00:00Z",
            "locator": "section:lead paragraph:1",
            "body": "Instance body",
            "section_blocks": [],
            "wiki_links": [],
            "structured_links": [],
            "retrieval_mode": "live",
            "selection_version": "v1",
            "policy_version": "v1",
            "manifest_run_id": "run-v1",
            "parent_zone_id": ZONE_ID,
            "requested_revision_id": "",
            "priority": 1,
        },
    ]
    manifest = [
        {
            "entity_id": ZONE_ID,
            "entity_type": "zone",
            "slug": "example-zone",
            "name": ZONE_NAME,
            "source_id": "src-zone",
            "source_url": "https://warcraft.wiki.gg/wiki/Example_Zone",
            "source_class": "warcraft_wiki",
            "selection_version": "v1",
            "policy_version": "v1",
            "manifest_run_id": "run-v1",
        },
        {
            "entity_id": instance_id,
            "entity_type": "instance",
            "slug": "example-dungeon",
            "name": "Example Dungeon",
            "source_id": "src-instance",
            "source_url": "https://warcraft.wiki.gg/wiki/Example_Dungeon",
            "source_class": "warcraft_wiki",
            "selection_version": "v1",
            "policy_version": "v1",
            "manifest_run_id": "run-v1",
            "parent_zone_id": ZONE_ID,
        },
    ]
    (ingest_dir / "source_snapshots.json").write_text(
        json.dumps(with_required_snapshot_schema(snapshots), indent=2), encoding="utf-8"
    )
    (ingest_dir / "source_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    discovery_dir = context.data_dir / "discovery"
    discovery_dir.mkdir(parents=True, exist_ok=True)
    (discovery_dir / "instance_lore_source_map.json").write_text(
        json.dumps(
            [
                {
                    "instance_id": instance_id,
                    "lore_source": "linked_lore_page",
                    "source_link": "/wiki/Example_Dungeon_(lore)",
                },
                {
                    "instance_id": "instance-skip-page",
                    "lore_source": "instance_page",
                    "source_link": "/wiki/Example_Dungeon",
                },
            ],
            indent=2,
        ),
        encoding="utf-8",
    )
    (discovery_dir / "faction_profile_targets.json").write_text("[]", encoding="utf-8")
    (discovery_dir / "location_profile_targets.json").write_text("[]", encoding="utf-8")
    (discovery_dir / "storyline_traversal_targets.json").write_text("[]", encoding="utf-8")
    (context.data_dir / "decisions" / "location_significance_decisions.json").parent.mkdir(
        parents=True, exist_ok=True
    )
    (context.data_dir / "decisions" / "location_significance_decisions.json").write_text(
        "[]", encoding="utf-8"
    )
    (context.data_dir / "decisions" / "location_selection_decisions.json").write_text(
        json.dumps(
            {
                "schema_version": "location_selection.v1",
                "producer": "discovery",
                "decisions": [],
                "coverage": [],
            }
        ),
        encoding="utf-8",
    )
    (context.data_dir / "decisions" / "entity_kind_decisions.json").write_text(
        json.dumps({"schema_version": "entity_kind_decision.v1", "decisions": []}),
        encoding="utf-8",
    )

    fetched_urls: list[str] = []

    def fake_fetch(url: str, source_class: str, *, include_parsetree: bool = False):
        fetched_urls.append(url)
        return FetchedSource(
            "Lore page body with extended narrative history.",
            "mw:300",
            "section:lead paragraph:1",
            [{"section_role": "history", "text": "Extended lore history about the dungeon."}],
            [],
            [],
            "",
        )

    monkeypatch.setattr("pipeline.ingest.traverse_wiki._fetch_url_text", fake_fetch)
    run_traverse_seed(context)

    assert any("Example_Dungeon_(lore)" in url for url in fetched_urls)
    assert not any(url.endswith("/Example_Dungeon") for url in fetched_urls if "(lore)" not in url)
    merged = json.loads((ingest_dir / "source_snapshots.json").read_text(encoding="utf-8"))
    lore_rows = [row for row in merged if row.get("auxiliary_role") == "instance_lore"]
    assert len(lore_rows) == 1
    assert lore_rows[0].get("entity_id") == instance_id


DISAMBIG_PARSETREE = Path(
    "tests/fixtures/quest/combat_training_faction_disambig.parsetree.xml"
).read_text(encoding="utf-8")


def test_traverse_resolves_faction_disambiguation_variants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = ensure_run_context("run-test-traverse-disambig", artifacts_root=tmp_path / "runs")
    ingest_dir = context.stage_dir("ingest")
    _write_ingest_fixtures(context, ingest_dir)
    manifest_path = ingest_dir / "source_manifest.json"
    run_discovery_workflow(context, manifest_path)

    def fake_fetch(url: str, source_class: str, *, include_parsetree: bool = False):
        if "storyline" in url.lower():
            return FetchedSource(
                "Storyline page body",
                "mw:99",
                "section:lead paragraph:1",
                [{"section_role": "part_1", "text": "Part 1"}],
                [],
                [],
                STORYLINE_HTML,
            )
        if url.rstrip("/").endswith("/Combat_Training"):
            return FetchedSource(
                "Faction disambiguation page.",
                "mw:201",
                "section:lead paragraph:1",
                [{"section_role": "other", "text": "Combat Training may refer to:"}],
                [],
                [],
                "",
                DISAMBIG_PARSETREE,
            )
        return _quest_fetch_payload()

    monkeypatch.setattr("pipeline.ingest.traverse_wiki._fetch_url_text", fake_fetch)
    monkeypatch.setattr("pipeline.ingest.traverse_wiki._throttle", lambda seconds: None)
    run_traverse_seed(context)
    run_discovery_enrich(context, manifest_path, phase="roster")

    v3_path = context.data_dir / "discovery" / "zone_quest_graph_v3.json"
    v3_path.write_text(
        json.dumps(
            [
                {
                    "zone_id": ZONE_ID,
                    "node_type": "quest",
                    "cluster_id": "unclustered",
                    "cluster_title": "Unclustered",
                    "cluster_order": 1,
                    "order_in_cluster": 1,
                    "node_id": "quest-combat-training",
                    "title": "Combat Training",
                    "source_link": "/wiki/Combat_Training",
                    "faction_binding": "shared",
                }
            ],
            indent=2,
        ),
        encoding="utf-8",
    )

    run_traverse_quests(context)

    report = json.loads(
        (context.data_dir / "ingest" / "traversal_report.json").read_text(encoding="utf-8")
    )
    variant_entries = [
        row
        for row in report.get("entries", [])
        if row.get("role") == "quest"
        and row.get("status") == "fetched"
        and row.get("traversal_origin") == "faction_disambiguation"
    ]
    assert len(variant_entries) == 2
    variant_links = {row.get("link", "") for row in variant_entries}
    assert "/wiki/Combat_Training_(Alliance)" in variant_links
    assert "/wiki/Combat_Training_(Horde)" in variant_links

    records = [
        json.loads(line)
        for line in (context.data_dir / "discovery" / "quest_records.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert len(records) == 2
    assert all(record.get("has_questbox") for record in records)
