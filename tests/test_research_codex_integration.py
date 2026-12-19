"""The same host/editorial path must use separate subscription accounting."""

import json
from pathlib import Path

from research_fakes import ScriptedCodex
from research_fakes import archived_legacy_research as archived_legacy_research
from test_research_stage import _Provider, _sources

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.stage import ResearchConfiguration, run_research_preview

_ScriptedCodex = ScriptedCodex


def test_subscription_pair_keeps_schema_checks_and_matched_comparison(tmp_path: Path) -> None:
    source = _sources(tmp_path / "sources")
    ledger = CodexCampaignLedger(tmp_path / "subscription.json", "codex-test")
    provider = _Provider()
    client = _ScriptedCodex(ledger, provider)
    output = tmp_path / "research-codex-pair"
    config = ResearchConfiguration(author_variant="separate", compare_direct=True)
    report = run_research_preview(
        source, output, client=client, ledger=ledger, run_id="research-codex-pair", config=config
    )
    assert report["complete"], report
    assert report["backend"] == "codex_subscription"
    manifest = json.loads((output / "run-manifest.json").read_text())
    assert "run_budget_usd" not in manifest["frozen"]["configuration"]
    assert "prices" not in manifest["frozen"]["client"]
    assert report["cost"]["actual_credit_charge"] is None
    direct = report["pages"]["zone-grove"]["direct_comparison"]
    assert direct["complete"]
    assert "settled_microdollars" not in json.dumps(direct)
    assert direct["costs"]["direct_writing"]["calls"] == 1
    before = ledger.summary()
    request_count = len(provider.requests)
    replay = run_research_preview(
        source,
        output,
        client=client,
        ledger=ledger,
        run_id="research-codex-pair",
        config=config,
        resume=True,
    )
    assert replay["complete"]
    assert len(provider.requests) == request_count
    assert ledger.summary() == before
