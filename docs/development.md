# Pipeline and development

The pipeline runs outside the game. It turns wiki pages into structured lore drafts and exports a JSON data bundle. The [runtime packager](../build/lua/README.md) turns that bundle into a self-contained addon archive.

## Local setup

Use Python 3.12 or later and `uv`. Install the locked dependencies with `uv sync --group dev --frozen`. The language analysis library and its English model are pinned together in [pyproject.toml](../pyproject.toml).

```sh
uv run ruff check pipeline scripts tests .vscode/run-incrementing-pipeline.py
uv run mypy pipeline
uv run python -m pytest
uv run lorebook-pipeline --help
```

For a live run, copy [the environment template](../.env.example) to `.env` and configure the authoring provider. Shell variables take precedence. `uv run lorebook-pipeline health` reports configuration readiness without printing credentials. The command checks local settings. Use a live run to verify service access.

- Inference uses normal Codex ChatGPT sign-in; no OpenAI API key is read. `LOREBOOK_CODEX_MODEL` and `LOREBOOK_CODEX_REASONING_EFFORT` select the qualified profile. See [Codex execution](codex-execution.md) and [.env.example](../.env.example).
- Google Custom Search is optional external evidence for fact-checking. It needs `GOOGLE_API_KEY`, `GOOGLE_CSE_ID`, and `--fact-check-web-search`. Tests normally skip dotenv loading.

## From sources to bundle

The [research workflow](pipeline-design.md) follows connections between sources and produces a preview. Select the structured guide format explicitly to work on linked zone and instance pages.

Start with a saved source directory, using either the existing source manifest/snapshots or a small `capture-input.json` file selecting exact saved pages, as described below. Use a fresh `research-codex-` run ID. The normal `ingest` stage can acquire legacy seed snapshots without running the older paid discovery stages. Neither input supplies an editorial answer.

```sh
uv run lorebook-pipeline research-preview --source-run SOURCE_DIRECTORY --run-id research-codex-example-01 --budget-id EXISTING_CAMPAIGN --live-sources --acquisition-mode revision_wikitext
uv run lorebook-pipeline research-review --source-run artifacts/runs/research-codex-example-01 --review-dir artifacts/reviews/research-codex-example-01
uv run lorebook-pipeline validate --run-id artifacts/reviews/research-codex-example-01
```

The first command uses Codex credits and, with `--live-sources`, permits bounded wiki discovery beyond the starting captures. The other commands are offline. `research-review` copies the original run into a **new** review directory, verifies its sources and final writing artifacts, and prepares formatted pages plus `editorial-review.pending.json`. It does not alter the original run or approve anything. A partial result stays incomplete and cannot receive release approval.

`run --research-source SOURCE_DIRECTORY --research-live-sources` and `scripts.run_captured_pipeline --research-source SOURCE_DIRECTORY --research-live-sources --run-id research-codex-example-02` use the same native service. They branch before older paid discovery, clustering, polishing and writing stages. Their legacy outline/capture counters do not govern native research: use `research-preview` when setting explicit research limits. A campaign is the shared call/token allowance across related runs. All routes use the same campaign directory; changing the output directory does not reset its allowance. Omit the live-source flag for saved-source-only work.

An **approval record** binds a person's review to the exact guide files, retained sources and current addon renderer. After reading every expected page, fill the checks in the pending review only where they pass. `research-approve` accepts that completed review and the exact saved bundle fingerprint. Legacy research uses `bundle_approval.v3`; the structured `guide-v2` route uses the separate version described below. Older outline approvals cannot certify either route. Source, text, navigation, review or renderer changes invalidate approval. The runtime packager supports a clearly marked offline `--preview` without approval; approved release packaging still requires actual human review. Preparing a review package is separate from making an old run resumable.

### Structured guide inspection and approval

The `guide-v2` route produces chaptered zone and instance guides. Its generation report describes writing and automatic reviews; it does not claim that a multi-page package, a human review or an in-game test has completed. Select it explicitly with `research-preview --publication-format guide-v2`, or with `python -m scripts.run_captured_pipeline --research-source SOURCE_DIRECTORY --publication-format guide-v2`. The main `run --research-source` command retains its existing default format.

After generation reaches a terminal saved state, make a new, portable review package. A paused, interrupted or uncertain execution is not sufficient: resolve it through the existing recovery workflow first. The preparer copies the exact selected guides, all required source and model records, six faction/spoiler views, and both directions of zone/instance navigation. The six views are Alliance, Horde and unknown faction, each with concealed and deliberately revealed character spoilers. A portable package can be checked without the original folders. Its recorded historical paths keep their original meaning; file reads use only the verified copies.

```sh
uv run lorebook-pipeline research-review --source-run artifacts/runs/research-codex-example-01 --review-dir artifacts/reviews/guide-example-01
uv run lorebook-pipeline research-review --catalog-request path/to/catalog-request.json --review-dir artifacts/reviews/guide-cross-run-01
```

For standalone Markdown with working links between guides, create a separate inspection copy:

```sh
uv run lorebook-pipeline research-browse --authoring-receipt artifacts/reviews/guide-example-01/authoring-receipt.json --output artifacts/inspection/guide-example-01
```

Open the returned `index.md` for concealed views. Deliberately revealed views have a separate opt-in index, printed by the command; concealed pages link only within their own faction and spoiler setting. The output must be a new directory outside the catalog, source inputs and runtime bundle. Missing guide targets are marked unavailable. This convenience export checks the selected local page hashes; it does **not** recheck source qualification, approve content or change the canonical reviewed Markdown/JSON. Those canonical files retain their logical guide-ID links and original hashes.

Choose exactly one input. `--source-run` selects the run's recorded page inventory and manuscript pointers. `--catalog-request` accepts an explicit `guide_catalog_request.v1` record for pages from different runs; the typed fields are in [guide_catalog.py](../pipeline/addon/guide_catalog.py). Include every expected page, with an explicit missing row if necessary, and the required parent/child links. Do not select files by the newest revision number or best score. The preparer does not change source archives or share one artificial timeline between different guides.

The result is `authoring-receipt.json` (`AuthoringReceipt.v2`), `catalog-request.json`, `artifact-map.json`, formatted pages and pending human-review files. A content failure remains visible and returns exit code 1. If source/link/structure proof is sufficient, an incomplete guide may still have a preview bundle. Missing pages, navigation or required proof leave `bundle` null. Neither result is eligible for release approval.

For a fully qualified package, review all six criteria and the exact six faction/disclosure views for each page. A blank template never counts as a pass. Supply the receipt's `bundle_sha256` as `research-approve --reviewed-sha256`, together with the completed `--editorial-review` file and the reviewer's name. The command repeats automatic source/package checks before recording `bundle_approval.v4`. The runtime packager records `runtime_archive.v2` for this route and distinguishes preview data from approved data. A changed guide, source proof, renderer, interface number or asset invalidates its corresponding approval. Legacy receipt/archive formats remain readable with their original meanings.

For an offline guide preview, supply the exact authoring receipt as well as the bundle. Use the interface recorded in `runtime-profile.json`; changing it requires a new review package. This creates an archive only, without installation or game launch.

```sh
uv run python -m pipeline.addon.package_runtime REVIEW_DIRECTORY/bundle preview.zip --interface RECORDED_INTERFACE --preview --authoring-receipt REVIEW_DIRECTORY/authoring-receipt.json
```

For approved content, replace `--preview` with `--approval REVIEW_DIRECTORY/bundle_approval.json`. Only a genuine completed human review can create that approval for actual content.

The offline interaction check runs the actual Lua addon code against simulated game functions. It checks navigation, character disclosure, faction filtering and map callbacks; it does not prove behavior in the actual game client. Client qualification remains `not_run` until a separately authorized in-game test occurs. No actual guide has been human-approved by the implementation tests.

### Saved captures as ordinary research input

`research-preview --source-run <directory>` accepts either a legacy saved source run or a directory containing `capture-input.json`. The latter lists the requested guide pages, each page's primary capture, the exact saved source view, and ordinary source ownership. It supplies no selected story, opening judgment or expected answer. Supporting pages remain discoverable through the same tools.

The envelope uses `capture_research_input.v1` with `store_path`, `source_view_ref`, `bindings` keyed by capture digest, and `requested_pages` (`entity_id`, `entity_type`, `primary_capture_digest`, optional `parent_zone_id`). `pipeline/research/inputs.py` validates these against retained canonical identities and immutable raw/capture objects. Explicit requested pages determine the output catalog; discovered documents do not silently add guides. Relative store paths resolve beside the envelope.

A run retains the exact original envelope plus selected raw/capture/view objects under its own `sources/objects` directory. Native source pointers resolve against those retained objects. Exact resume still verifies the original input directory/store as well as retained artifacts, matching legacy input verification; moving an archive does not automatically make it a resumable run. Reading and reviewing a retained archive does not require wiki access.

## Inspect a run

See [evaluation](../evaluation/README.md) for comparison guidance. The default run root is `artifacts/runs/<run-id>` at the repository root. `WOW_LORE_ARTIFACTS_ROOT` changes the parent directory. Keep historical runs intact and use fresh IDs for comparisons.

| Path inside a run | What it explains |
| --- | --- |
| `source_manifest.json`, `data/ingest/` | Starting sources and fetched evidence |
| `data/discovery/`, `data/decisions/` | Candidates, related quest arcs, selection reasons, rejected candidates, and drafting decisions |
| `data/drafts/` | Final structured pages and source pointers |
| `reports/validate/` | Validation outcomes and per-claim judgments |
| `reports/run_quality_summary.json` | Shared comparison of coverage, lint, release status, input hashes, and recorded model or schema identifiers |
| `build/lua/` | JSON bundle and navigation index, plus the validation report |

`off` skips fact-checking, `warn` reports issues for exploration, and `strict` blocks contradictions and unsupported central claims. In warn or strict mode, validation can adjudicate unresolved claims across drafted pages against the available source snippets. The separate semantic checker inspects saved outputs for cross-file consistency and player-facing issues. Legacy results report whether the drafts passed validation. Release certification requires the exact bundle's approval receipt. An editorial review checks whether the pages are useful and complete from a player's point of view.

## At-a-Glance tests

Use the [section guide](aag-development.md) to inspect a request offline, select the paired writer and editor or check a saved draft against a guide.

## Branches and release

Use `main` for integration and as the target of pull requests. GitHub checks formatting rules, Python types and tests. Administrators may push directly. Other contributors need a review and resolved discussions. A merge does not grant editorial approval or publish an addon. Follow the [runtime packaging instructions](../build/lua/README.md) for a reviewed build.
