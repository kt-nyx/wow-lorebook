# Codex execution

Lorebook uses the installed Codex command-line tool and a ChatGPT subscription. Sign in through Codex. The authoring service does not need an inference API key. Copy [.env.example](../.env.example) to `.env` for local configuration. Keep credentials out of source control.

```sh
uv run lorebook-pipeline health --json-output
uv run lorebook-pipeline research-preview --help
```

The health check reads configuration. It cannot establish that a live request will succeed. See [development](development.md) for guide commands.

## Which tools can a writer use?

The ordinary guide service uses controlled source tools. `--live-sources` permits additional source acquisition beyond retained captures. [At-a-Glance](aag-development.md) has dedicated clients. Its web writer and fact checker can search the web. The public reader assesses the text alone. Image-based tests use a separate selection.

[The client](../pipeline/ai/codex_research_client.py) defines the accepted executable versions for each role. [The grouped AAG clients](../pipeline/aag/gazetteer_clients.py) select the writing and checking profiles. Check those versions before changing the executable. A saved run retains its original settings.

## Spending and recovery

A campaign shares one call and token allowance across related runs. Its ledger records reservations, dispatches and completed work. Use one authoritative ledger and run native calls sequentially. A new worktree, run ID or output directory does not renew an allowance. Keep live campaign records private.

- Before starting, check the remaining campaign capacity and the run's own limits. A token reservation sets aside capacity. Actual usage is recorded after completion and does not specify a subscription charge.
- Keep the original run directory, source snapshots, requests and receipts. For compatible interrupted guide runs, use `uv run lorebook-pipeline research-resume RUN_ID`. For a section use its [continuation command](aag-development.md).
- If completion is uncertain, keep the reservation and stop dispatching. Reconcile the recorded operation against the retained native evidence through the supported recovery procedure. Do not copy a ledger, clear a block by hand or repeat an uncertain call.
- If the saved settings, code or inputs no longer match, keep the old evidence and start separately authorized work with a fresh ID. A completed run remains available for offline review.
