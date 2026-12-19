"""Human-file navigation is additive; canonical review bytes remain unchanged."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pipeline.addon.guide_browse import export_catalog_browse, export_guide_browse
from pipeline.addon.guide_catalog import AuthoringReceiptV2, GuideCatalogRequestV1
from pipeline.addon.guide_v2 import format_guide
from pipeline.contracts.guide_v2 import ViewContext
from pipeline.research.runtime import canonical_bytes

FIXTURES = Path(__file__).parent / "fixtures/guide_v2"


def pages():
    return {
        path.stem: json.loads(path.read_bytes())
        for path in (FIXTURES / "zones/zone-greenwood.json",
                     FIXTURES / "instances/instance-emerald-archive.json")
    }


def catalog(tmp_path):
    """A local hash-bound inspection selection, deliberately not source proof."""
    root = tmp_path / "catalog"
    source = tmp_path / "source"
    root.mkdir()
    source.mkdir()
    selected = pages()

    def save(name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = canonical_bytes(value)
        path.write_bytes(raw)
        return {"path": name, "sha256": sha256(raw).hexdigest()}

    binding = {"root_id": "fictional", "path": "manifest.json", "raw_sha256": "0" * 64,
               "canonical_payload_sha256": None}
    kinds = {key: "zone" if key.startswith("zone-") else "instance" for key in selected}
    request = GuideCatalogRequestV1.model_validate({
        "catalog_id": "inspection", "interface": 110200, "expected_pages": kinds,
        "required_internal_links": [], "pages": {
            key: {"kind": kind, "source_run": str(source), "roots": {"fictional": str(source)},
                  "run_manifest": binding, "report": binding}
            for key, kind in kinds.items()},
    })
    request_ref = save("catalog-request.json", request.model_dump(mode="json"))
    receipt = AuthoringReceiptV2.model_validate({
        "catalog_id": "inspection", "complete": False, "expected_pages": kinds,
        "required_internal_links": [], "catalog_request": request_ref,
        "artifact_map": {"path": "unqualified-map.json", "sha256": "0" * 64},
        "pages": {key: {"kind": kinds[key], "generation": "incomplete",
                        "source_qualification": "unverified", "content_review": "unreviewed",
                        "link_state": "pending", "page": save(f"pages/{key}.json", page)}
                  for key, page in selected.items()},
        "bundle_path": None, "bundle_sha256": None, "runtime_sha256": None,
        "runtime_profile": None, "runtime_interactions": None,
        "issues": ["Fictional inspection inputs; no source or approval claim."],
    })
    save("authoring-receipt.json", receipt.model_dump(mode="json"))
    return root / "authoring-receipt.json", source


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_canonical_formatting_preserves_all_frozen_review_contexts():
    expected = json.loads((FIXTURES / "canonical-markdown-sha256.json").read_bytes())
    for selector, digest in expected.items():
        relative, faction, disclosure = selector.rsplit(":", 2)
        raw = json.loads((FIXTURES / relative).read_bytes())
        text = format_guide(raw, ViewContext(faction=faction, disclosure=disclosure))
        assert sha256(text.encode()).hexdigest() == digest


def test_relative_navigation_stays_in_context_and_default_index_is_concealed(tmp_path):
    output = tmp_path / "browse"
    result = export_guide_browse(pages(), output)
    assert result["purpose"] == "human_inspection_only"
    assert result["approval"] == "not_assessed"
    assert result["source_qualification"] == "not_rechecked"
    assert "revealed" not in (output / "index.md").read_text()
    for path in output.rglob("*.md"):
        for target in re.findall(r"\]\(<([^>]+)>\)", path.read_text(encoding="utf-8")):
            if target.startswith("https:"):
                continue
            destination = (path.parent / target).resolve()
            assert destination.is_relative_to(output.resolve()) and destination.is_file()
            if "concealed" in path.parts:
                assert "revealed" not in destination.parts
            if path.name.startswith(("zone-", "instance-")):
                assert destination.parent == path.parent
        if path.name.startswith(("zone-", "instance-")):
            text = path.read_text(encoding="utf-8")
            assert "(#zone-" not in text and "(#instance-" not in text
    text = (output / "concealed/unknown/zone-greenwood.md").read_text(encoding="utf-8")
    assert "(<instance-emerald-archive.md>)" in text
    assert "guide unavailable" in text  # The deliberately omitted Root Hollow.
    parent = (output / "concealed/unknown/instance-emerald-archive.md").read_text(encoding="utf-8")
    assert "[Region guide](<zone-greenwood.md>)" in parent


def test_concealed_exports_never_contain_hidden_names_urls_or_faction_cards(tmp_path):
    output = tmp_path / "browse"
    export_guide_browse(pages(), output)
    concealed = "\n".join(path.read_text(encoding="utf-8") for path in (output / "concealed").rglob("*.md"))
    for secret in ("Arcanist Veyra", "Arcanist_Veyra", "The Ash Witness", "Ash_Witness"):
        assert secret not in concealed
    unknown = "\n".join(path.read_text(encoding="utf-8") for path in (output / "concealed/unknown").glob("*.md"))
    assert "A missing dispatch" not in unknown and "The silent road" not in unknown
    assert "Arcanist Veyra" in (output / "revealed/unknown/instance-emerald-archive.md").read_text(encoding="utf-8")


def test_missing_parent_is_not_an_invented_link(tmp_path):
    export_guide_browse({"instance-emerald-archive": pages()["instance-emerald-archive"]}, tmp_path / "browse")
    text = (tmp_path / "browse/concealed/unknown/instance-emerald-archive.md").read_text(encoding="utf-8")
    assert "Region guide (guide unavailable)" in text
    assert "zone-greenwood.md" not in text


def test_existing_output_or_bad_identity_is_rejected_before_writes(tmp_path):
    output = tmp_path / "browse"
    export_guide_browse(pages(), output)
    original = snapshot(output)
    with pytest.raises(ValueError, match="new browse"):
        export_guide_browse(pages(), output)
    assert snapshot(output) == original
    with pytest.raises(ValueError, match="identity"):
        export_guide_browse({"zone-other": pages()["zone-greenwood"]}, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_catalog_export_checks_local_hashes_and_preserves_all_inputs(tmp_path):
    receipt, source = catalog(tmp_path)
    original = snapshot(receipt.parent)
    result = export_catalog_browse(receipt, tmp_path / "browse")
    assert result["source_receipt_sha256"] == sha256(receipt.read_bytes()).hexdigest()
    assert snapshot(receipt.parent) == original and snapshot(source) == {}
    target = receipt.parent / "pages/zone-greenwood.json"
    target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="differs from its receipt"):
        export_catalog_browse(receipt, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("destination", ["catalog/browse", "source/browse", ""])
def test_catalog_export_rejects_input_overlap(tmp_path, destination):
    receipt, _ = catalog(tmp_path)
    with pytest.raises(ValueError, match="overlap"):
        export_catalog_browse(receipt, tmp_path / destination)


def test_real_cli_exports_an_inspection_copy_without_modifying_inputs(tmp_path):
    from pipeline.cli import app

    receipt, _ = catalog(tmp_path)
    original = snapshot(receipt.parent)
    result = CliRunner().invoke(app, ["research-browse", "--authoring-receipt", str(receipt),
                                    "--output", str(tmp_path / "browse")])
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    assert summary["status"] == "written" and summary["purpose"] == "human_inspection_only"
    assert summary["approval"] == "not_assessed" and Path(summary["index"]).is_file()
    assert snapshot(receipt.parent) == original
    bad = CliRunner().invoke(app, ["research-browse", "--authoring-receipt", str(tmp_path / "missing"),
                                 "--output", str(tmp_path / "bad")])
    assert bad.exit_code != 0 and "Error" in bad.output
    assert not (tmp_path / "bad").exists()
