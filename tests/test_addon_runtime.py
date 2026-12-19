from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

from pipeline.addon import package_runtime as runtime_module
from pipeline.addon.approval import approve_outline_bundle, bundle_fingerprint
from pipeline.addon.package_runtime import package_runtime, runtime_review_fingerprint
from pipeline.common.io import read_json, write_json
from pipeline.common.run_context import ensure_run_context
from pipeline.generate.saved_evidence import content_digest


def test_package_runtime_binds_archive_to_preview_and_preserves_page_data(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    for directory in ("zones", "instances", "nav"):
        (bundle / directory).mkdir(parents=True)
    write_json(bundle / "manifest.json", {"schema_version": "v1"})
    write_json(
        bundle / "zones" / "zone-valley.json",
        {
            "zone_id": "zone-valley",
            "name": "The Valley",
            "wiki_url": "https://warcraft.wiki.gg/wiki/The_Valley",
            "at_a_glance": 'A "valley" at dawn.\nA path runs beside Rêve.',
            "currently": None,
            "scope_label": "Retail, Heroic",
            "major_questlines": [
                {
                    "title": "Trouble at the orchard",
                    "cta_hook": "Local farmers search for the source of the blight.",
                    "entry_kind": "join",
                    "start_anchor": "Accept the tour",
                    "scope_label": "Level 40",
                    "faction": "alliance",
                },
            ],
            "story_activities": [
                {"text": "Help tend the valley's seed beds.", "source_refs": [{"source_id": "seed-bed"}]},
                {"text": "Follow the ridge to the public orchard."},
            ],
            "instance_links": [
                {"id": "instance-vault", "name": "The Vault", "summary": "It stores the valley's seed reserves."},
                {
                    "id": "instance-ruin",
                    "name": "The Ruin",
                    "wiki_url": "https://warcraft.wiki.gg/wiki/The_Ruin",
                },
            ],
        },
    )
    write_json(
        bundle / "instances" / "instance-vault.json",
        {
            "instance_id": "instance-vault",
            "name": "The Vault",
            "wiki_url": "https://warcraft.wiki.gg/wiki/The_Vault_(instance)",
            "instance_type": "raid",
            "story_activities": [{"text": "Join the guide for an optional tour."}],
            "key_characters": [{"name": "A Guide", "summary": "Watches the entrance.", "role": "uncertain"}],
        },
    )
    write_json(bundle / "nav" / "index.json", [{"zone_id": "zone-valley", "instance_id": "instance-vault"}])

    archive = tmp_path / "review.zip"
    receipt_path = package_runtime(bundle, archive, interface=123456, preview=True)
    receipt = read_json(receipt_path)
    assert receipt["status"] == "preview"
    assert receipt["archive_sha256"] == sha256(archive.read_bytes()).hexdigest()
    with ZipFile(archive) as addon:
        assert set(addon.namelist()) == {"Lorebook/Lorebook.toc", "Lorebook/Data.lua", "Lorebook/Core.lua"}
        toc = addon.read("Lorebook/Lorebook.toc").decode()
        assert "## Interface: 123456" in toc
        assert toc.index("Data.lua") < toc.index("Core.lua")
        runtime = addon.read("Lorebook/Data.lua").decode()
        renderer = addon.read("Lorebook/Core.lua").decode()
    assert '["preview"] = true' in runtime
    assert '["target_id"] = "instance-vault"' in runtime
    assert runtime.count('["target_id"]') == 1
    assert '"https://warcraft.wiki.gg/wiki/The_Ruin"' in runtime
    assert '"https://warcraft.wiki.gg/wiki/The_Vault_(instance)"' in runtime
    assert '["instance_type"] = "raid"' in runtime
    assert '\\"valley\\" at dawn.\\010A path runs beside Rêve.' in runtime
    assert '["currently"]' not in runtime
    assert '["overview"]' not in runtime
    assert runtime.count('["story_activities"]') == 2
    assert runtime.index("Help tend the valley's seed beds.") < runtime.index("Follow the ridge to the public orchard.")
    assert "Join the guide for an optional tour." in runtime
    assert '"source_refs"' not in runtime
    assert '"seed-bed"' not in runtime
    assert '["role"]' not in runtime
    assert "Trouble at the orchard" in runtime
    assert "It stores the valley's seed reserves." in runtime
    assert "renderPage" in renderer
    assert 'section(frame, "Currently", page.currently)' in renderer
    assert 'section(frame, "Overview", page.overview)' in renderer
    for removed in ("start_anchor", "entry_kind", "scope_label", "Accept the tour", "Retail, Heroic", "Level 40"):
        assert removed not in runtime
    for removed in ("At the start", "Entry: ", "Join: "):
        assert removed not in renderer

    with pytest.raises(FileExistsError):
        package_runtime(bundle, archive, interface=123456, preview=True)


def test_legacy_bundle_never_uses_its_own_validation_report_as_runtime_approval(tmp_path: Path) -> None:
    write_json(tmp_path / "validation_report.json", {"release_certified": True})
    with pytest.raises(ValueError, match="choose exactly one"):
        package_runtime(tmp_path, tmp_path / "unapproved.zip", interface=123456)
    assert not (tmp_path / "unapproved.zip").exists()


def test_package_runtime_uses_exact_reviewed_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = ensure_run_context("runtime-test", artifacts_root=tmp_path / "runs")
    zone_id = "zone-valley"
    outline = {"id": zone_id}
    write_json(context.root_dir / "source_manifest.json", [{"entity_id": zone_id, "entity_type": "zone"}])
    write_json(context.stage_dir("outlines") / f"{zone_id}.json", outline)
    bundle = context.root_dir / "bundle"
    (bundle / "zones").mkdir(parents=True)
    (bundle / "nav").mkdir()
    page_path = bundle / "zones" / f"{zone_id}.json"
    page = {"zone_id": zone_id, "name": "The Valley", "wiki_url": "https://warcraft.wiki.gg/wiki/The_Valley"}
    write_json(page_path, page)
    write_json(bundle / "manifest.json", {"schema_version": "v1"})
    write_json(bundle / "nav" / "index.json", [])
    snapshots = context.stage_dir("ingest") / "source_snapshots.json"
    write_json(snapshots, [{"body": "The valley lies beyond the hills."}])
    verified_snapshots = snapshots.read_bytes()
    report_path = context.reports_dir / "outline_report.json"
    report = {
        "schema_version": "outline_report.v3",
        "expected": {zone_id: "zone"},
        "complete": True,
        "catalog_coherence": "coherent",
        "source_snapshots_sha256": sha256(verified_snapshots).hexdigest(),
        "pages": {
            zone_id: {
                "kind": "zone", "complete": True, "draft_sha256": content_digest(page),
                "outline_sha256": content_digest(outline),
                "final_verification": {"situation": "supported", "coherence": "coherent", "coverage": "adequate"},
            },
        },
    }
    write_json(report_path, report)
    digest = bundle_fingerprint(bundle)
    runtime_digest = runtime_review_fingerprint(bundle)
    review = tmp_path / "editorial-review.json"
    editorial_checks = {
        key: "pass"
        for key in ("story_coverage", "grounding", "timeline", "spoiler_safety", "in_world_voice", "readability")
    }
    editorial = {"bundle_sha256": digest, "runtime_sha256": runtime_digest, "pages": {zone_id: editorial_checks}}
    write_json(review, editorial)

    def approve() -> Path:
        return approve_outline_bundle(
            context, bundle, reviewer="Fixture Reviewer", reviewed_sha256=digest, editorial_review=review,
        )

    write_json(report_path, {**report, "schema_version": "outline_report.v2"})
    with pytest.raises(ValueError, match="complete outline verification"):
        approve()
    write_json(report_path, {**report, "catalog_coherence": "conflict"})
    with pytest.raises(ValueError, match="complete outline verification"):
        approve()
    write_json(report_path, report)
    verified = report["pages"][zone_id]["final_verification"]
    verified["coverage"] = "missing"
    write_json(report_path, report)
    with pytest.raises(ValueError, match="essential story"):
        approve()
    verified["coverage"] = "adequate"
    write_json(report_path, report)
    editorial_checks["spoiler_safety"] = "fail"
    write_json(review, editorial)
    with pytest.raises(ValueError, match="Editorial review"):
        approve()
    editorial_checks["spoiler_safety"] = "pass"
    write_json(review, {**editorial, "runtime_sha256": "old-renderer"})
    with pytest.raises(ValueError, match="Editorial review"):
        approve()
    write_json(review, editorial)
    write_json(snapshots, [{"body": "The valley lies beside the sea."}])
    with pytest.raises(ValueError, match="Source snapshots differ"):
        approve()
    assert not (context.reports_dir / "bundle_approval.json").exists()
    snapshots.write_bytes(verified_snapshots)
    approved = approve()

    archive = tmp_path / "approved.zip"
    receipt = read_json(package_runtime(bundle, archive, interface=123456, approval=approved))
    assert receipt["status"] == "approved_content"
    assert receipt["content_sha256"] == digest
    assert receipt["runtime_sha256"] == runtime_digest
    assert receipt["archive_sha256"] == sha256(archive.read_bytes()).hexdigest()
    with ZipFile(archive) as addon:
        assert '["preview"] = false' in addon.read("Lorebook/Data.lua").decode()

    runtime_files = runtime_module._runtime_files

    def changed_renderer(runtime: dict) -> dict[str, bytes]:
        return {**runtime_files(runtime), "Core.lua": b"-- a different renderer"}

    with monkeypatch.context() as scope:
        scope.setattr(runtime_module, "_runtime_files", changed_renderer)
        with pytest.raises(ValueError, match="renderer differs from the approved display"):
            package_runtime(bundle, tmp_path / "changed-renderer.zip", interface=123456, approval=approved)

    write_json(page_path, {**page, "name": "Changed"})
    with pytest.raises(ValueError, match="differ from the approved"):
        package_runtime(bundle, tmp_path / "changed.zip", interface=123456, approval=approved)
    assert not (tmp_path / "changed.zip").exists()
