from pathlib import Path

from jsonschema import Draft202012Validator

from pipeline.common.io import read_json, write_json
from scripts.compare_evaluation_runs import compare_runs

ROOT = Path(__file__).resolve().parents[1]


def test_evaluation_matrix_manifests_match_the_case_page_sets() -> None:
    matrix = read_json(ROOT / "evaluation" / "outline_matrix.json")
    assert matrix["schema_version"] == "outline_evaluation.v1"
    assert len({case["id"] for case in matrix["cases"]}) == len(matrix["cases"]) == 10
    assert [case["group"] for case in matrix["cases"]].count("reserved") == 4
    schema = read_json(ROOT / "pipeline" / "ingest" / "source_manifest.schema.json")
    validator = Draft202012Validator(schema)
    for case in matrix["cases"]:
        manifest = read_json(ROOT / case["manifest"])
        validator.validate(manifest)
        assert len({row["source_id"] for row in manifest}) == len(manifest)
        assert {row["entity_id"] for row in manifest if not row.get("auxiliary_role")} <= set(
            case["pages"]
        )
        assert {row["entity_id"] for row in manifest} == set(case["pages"])
        assert len({row["entity_id"] for row in manifest if row["entity_type"] == "zone"}) == 1
        for row in manifest:
            if row["entity_type"] == "instance":
                assert row["parent_zone_id"] in case["pages"]


def test_comparison_distinguishes_unseeded_fetches_from_content_changes(tmp_path: Path) -> None:
    zone_url = "https://warcraft.wiki.gg/wiki/Example"
    related_url = "https://warcraft.wiki.gg/wiki/Example_Place"
    case = {"id": "example", "group": "regression", "pages": ["zone-example"]}
    old, new = tmp_path / "old", tmp_path / "new"
    for run in (old, new):
        (run / "data" / "ingest").mkdir(parents=True)
        write_json(run / "source_manifest.json", [{"source_url": zone_url}])
    seed_row = {"url": zone_url, "body": "original", "revision_id": "mw:10"}
    write_json(old / "data" / "ingest" / "source_snapshots.json", [seed_row])
    write_json(
        new / "data" / "ingest" / "source_snapshots.json",
        [
            {**seed_row, "revision_id": "mw:11"},
            {"url": related_url, "body": "related", "revision_id": "mw:20"},
        ],
    )
    draft_dir = new / "data" / "drafts" / "zone_page"
    draft_dir.mkdir(parents=True)
    write_json(
        draft_dir / "zone-example.json",
        {"zone_id": "zone-example", "at_a_glance": "Example zone.", "location_cards": [{}]},
    )

    comparison = compare_runs(case, old, new)
    assert comparison["same_seed_manifest"]
    assert not comparison["same_saved_capture_material"]
    assert comparison["newly_captured_nonseed_pages"] == ["warcraft.wiki.gg/wiki/Example_Place"]
    assert comparison["changed_shared_pages"] == ["warcraft.wiki.gg/wiki/Example"]
    assert comparison["baseline"]["drafts"]["missing"] == ["zone-example"]
    assert comparison["candidate"]["drafts"]["missing"] == []
    actual_page = comparison["candidate"]["drafts"]["pages"]["zone-example"]
    assert not actual_page["has_setup"]
    assert actual_page["item_counts"] == {"location_cards": 1}
