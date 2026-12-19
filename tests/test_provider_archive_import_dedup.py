"""Exact logical archive reuse still verifies every declared source binding."""
from hashlib import sha256

import pytest

from pipeline.research.guide_correction_inputs import _retained_provider_index
from pipeline.research.guide_owner_inputs import OwnerProviderArchive
from pipeline.research.guide_provider_reuse import RetainedProviderArchive
from pipeline.research.runtime import canonical_bytes, digest


@pytest.mark.parametrize("case", ["duplicate", "tampered_duplicate", "extra_key", "different_hash"])
def test_declared_archive_dedup_requires_all_exact_verified_files(tmp_path, case):
    seed = tmp_path / "fresh-import"
    admitted_dir = seed / "retained-providers/current-owner"
    declared_root = tmp_path / "declared-source"
    declared_dir = declared_root / "provider"
    admitted_dir.mkdir(parents=True)
    declared_dir.mkdir(parents=True)
    raw = canonical_bytes({"transport_fixture": "current-policy"})
    expected = sha256(raw).hexdigest()
    (admitted_dir / "policy.json").write_bytes(raw)
    (declared_dir / "policy.json").write_bytes(raw)
    file_map = {"policy.json": expected}
    if case == "extra_key":
        extra = canonical_bytes({"transport_fixture": "distinct-selected-file"})
        (declared_dir / "additional.json").write_bytes(extra)
        file_map["additional.json"] = sha256(extra).hexdigest()
    elif case == "different_hash":
        different = canonical_bytes({"transport_fixture": "different-policy"})
        (declared_dir / "policy.json").write_bytes(different)
        file_map["policy.json"] = sha256(different).hexdigest()
    elif case == "tampered_duplicate":
        (declared_dir / "policy.json").write_bytes(b"changed declared bytes")
    admitted = RetainedProviderArchive(admitted_dir, {"policy.json": expected})
    declaration = OwnerProviderArchive(root_id="declared", directory="provider", files=file_map)
    destination = seed / "retained-providers" / ("declared-" + digest(declaration.model_dump(mode="json"))[:16])
    # No source actions are introduced. This test varies immutable archive
    # import transport; existing provider tests own receipt/action semantics.
    def load():
        return _retained_provider_index([admitted], [], None, declared=[declaration],
            roots={"declared": declared_root}, seed_root=seed)

    if case == "tampered_duplicate":
        with pytest.raises(ValueError, match="raw_hash_mismatch"):
            load()
        assert not destination.exists()
    else:
        result = load()
        if case == "duplicate":
            assert result.archives == (admitted,)
            assert not destination.exists()
        else:
            assert len(result.archives) == 2
            assert dict(result.archives[1].file_hashes) == file_map
            for relative, expected_hash in file_map.items():
                assert sha256((destination / relative).read_bytes()).hexdigest() == expected_hash
