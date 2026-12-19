# At-a-Glance

At-a-Glance (AAG) is the line below a zone or instance name. A newcomer should be able to picture the place and understand what defines it. A short sentence or phrase usually works. Name a person, faction or past event only when it makes the place easier to understand. Avoid tours, lists, gameplay instructions and revelations about how the local story ends.

Both the standalone tool and guide generator use [the same AAG service](../pipeline/aag/guide_adapter.py). V4 is the default web writer. To use Writer C and Editor C, select the grouped workflow below. No screenshots are used by either of these text workflows.

## Writer C and Editor C

The grouped workflow is called `aag_gazetteer.v1` in the saved files. Each writer independently researches the current Retail place using web search. The editor sees the related drafts together and can keep the original. Neither receives the guide's private story notes. A reader checks the public wording and a separate checker compares it with evidence and the point where each local story begins. A concrete problem can trigger a limited correction and fresh checks. Missing story evidence can hold a card even when no wording changes are needed.

Prepare a [selection file](../pipeline/aag/gazetteer_guide.py) with `schema_version`, a `members` array and `evidence` keyed by member ID. Each member has `id`, `slug`, `name`, `kind` (`outdoor` or `dungeon`) and `parent_zone_id` (null for a zone). Each evidence entry repeats its `member`, sets `depiction_id` to `persistent-retail-opening` and records supporting sources. The separate safety file maps IDs to [private opening contexts](../pipeline/aag/contracts.py). Keep these records out of the creative brief.

Inspect the grouping, writer requests and editor template offline.

```sh
uv run lorebook-pipeline research-section --section at-a-glance --gazetteer-selection-file selection.json --safety-context-file contexts.json --inspect-only
```

For a live section run, remove `--inspect-only` and supply `--campaign-ledger PATH_TO_EXISTING_LEDGER` and a new `--run-id research-codex-aag-example-01`. Use the [campaign rules](codex-execution.md) throughout. Inspect `section-report.json` for the result of each member.

For a full guide, add `--aag-gazetteer-selection-file selection.json --campaign-ledger PATH_TO_EXISTING_LEDGER` to the [structured guide command](development.md). To reuse an intact group add `--from-gazetteer-section SECTION_DIRECTORY`. The import checks the saved selection, files and execution record. A change in the guide's opening evidence requires new checks before use. The guide and each child instance keep separate spoiler boundaries.

## Default V4 workflow

A task identifies the place, intended depiction and optional identity URLs.
It contains no story or environmental shopping list. Private safety context
is a separate JSON file. See the contract definitions in
`pipeline/aag/contracts.py`.

For a saved historical source seed, export only the minimal new task and private
context. This is offline metadata conversion, not reuse of old AAG research:

```powershell
.venv/Scripts/python.exe -m pipeline.cli aag-export-task `
  --from-seed artifacts/example/aag-source-seed.json `
  --output artifacts/example/new-task.json
```

This writes `new-task.json` and `new-task-safety-context.json`. Different existing
files are never overwritten. Inspect the exact author request without logging
in, making model calls or changing a ledger:

```powershell
.venv/Scripts/python.exe -m pipeline.cli research-section --section at-a-glance `
  --subject-file artifacts/example/new-task.json `
  --safety-context-file artifacts/example/new-task-safety-context.json `
  --inspect-only
```

An omitted private context is explicitly minimal. The checker must resolve
questions relevant to the actual caption; it cannot treat missing context as
an already accepted full-guide opening.

## Generate only this section

Choose an existing campaign explicitly; the command will not silently create
one or reset spending. Use a fresh run ID and output directory:

```powershell
.venv/Scripts/python.exe -m pipeline.cli research-section --section at-a-glance `
  --subject-file artifacts/example/new-task.json `
  --safety-context-file artifacts/example/new-task-safety-context.json `
  --budget-id EXISTING-CAMPAIGN `
  --run-id research-codex-aag-web-example-01
```

Read `aag-result.json` and `section-report.json` in the printed run directory.
The latest result points to immutable result snapshots, candidates, exact native
requests/receipts and independent checks. Public text is separate from private
sources and potential spoilers. Failed drafts remain available.

`ready` means the exact AAG passed its section checks. It does not approve the
whole guide or establish owner acceptance. The public addon field remains
`at_a_glance: {text, segments}`; web-source URLs are not automatically public
lore links. Plain text with empty segments is the normal output.

To match an existing full-guide task's nondefault model and execution settings,
add `--execution-settings-from PATH/TO/aag-execution.json` to a fresh section
command (or its `--inspect-only` preview). This imports only host settings such
as model, reasoning effort and execution limits. It does not copy the old task,
research, caption, deadline, usage counters or spending permission; supply the
new task, safety context and existing campaign separately.

## Continue or correct saved work

Resume authenticated unfinished work from its original task directory:

```powershell
.venv/Scripts/python.exe -m pipeline.cli research-section --section at-a-glance `
  --from-aag-run artifacts/runs/research-codex-aag-web-example-01
```

This preserves the original campaign, model, deadline and lifetime counters.
Completed author work is not repeated after a checker interruption. Changed
code/policies or an expired opportunity require explicitly labeled new work,
not an altered old manifest. Uncertain native completion retains its reservation
and follows the existing authorized recovery procedure; no automatic redispatch.

For a saved full guide already composed with fresh AAG, use the narrow return
route. Select its exact manifested authoring file and record concrete feedback:

```powershell
.venv/Scripts/python.exe -m pipeline.cli aag-correct-guide `
  --guide-run artifacts/runs/EXACT-GUIDE-RUN `
  --authoring-file editorial/PAGE/EXACT-AUTHORING-FILE.json `
  --feedback "Describe the overall place rather than an itinerary of sights." `
  --output artifacts/aag-correction-example `
  --budget-id EXISTING-CAMPAIGN
```

Use `--inspect-only` first to check the selection offline. The return verifies
the old native/body proof, preserves every other rendered field and effective
link, and produces a separately checked AAG plus an explicitly unapproved new
preview. It does not inherit the old whole-guide approval. Different material
local constraints can use a checker-only compatibility operation without
rewriting unchanged text; failed checks prevent assembly.

## Opt into the image-first path

This experimental path first finds and checks pictures of the intended Retail
place, then lets the writer describe the accepted set. The writer receives
actual pictures, canonical name, internal zone/instance kind and safe use limits.
It receives no source prose, lore packet, map notes, filenames or old captions.
The reader judges the words without pictures. A separate checker receives the
same pictures, their private source associations and local spoiler constraints.

Save an explicit selector, for example `artifacts/example/image-selection.json`:

```json
{"schema_version":"aag_image_selection.v1","purpose_policy":"aag_image_author.v1"}
```

For section-only collection and writing, use the same minimal task and existing
campaign as above, with a fresh directory:

```powershell
.venv/Scripts/python.exe -m pipeline.cli research-section --section at-a-glance `
  --subject-file artifacts/example/new-task.json `
  --safety-context-file artifacts/example/new-task-safety-context.json `
  --image-selection-file artifacts/example/image-selection.json `
  --budget-id EXISTING-CAMPAIGN `
  --run-id research-codex-aag-image-example-01 `
  --output artifacts/aag-image-example-01 `
  --defer-corrections
```

`--defer-corrections` saves the first draft and both checks before any rewrite.
Continue through `--from-aag-run` to use the remaining original opportunity;
omit `--defer-corrections` when deliberately proceeding to its one correction.
`--inspect-only` shows the role settings and planned collection without model
calls or ledger changes. Before collection it cannot show pictures that have
not yet been acquired.

To reuse an already accepted set, supply
`--image-pack-file PATH/TO/accepted-image-pack.json` instead of requesting new
collection. An accepted pack is a saved record binding exact images to their
sources, inspection and independent whole-set review. The service verifies
those files and decisions; an arbitrary image list or a hand-edited acceptance
flag is insufficient. Reuse is a cached-input experiment, not new automatic
discovery. Each caption archive retains its required image evidence.

The full-guide command selects the same collection and generation path:

```powershell
.venv/Scripts/python.exe -m pipeline.cli research-preview `
  --source-run PATH/TO/SAVED-SOURCE-RUN `
  --aag-image-selection-file artifacts/example/image-selection.json `
  --budget-id EXISTING-CAMPAIGN `
  --run-id research-codex-image-guide-example-01
```

The selection is frozen in the guide configuration. It cannot be combined with
an editorial trial or changed during an exact resume. Budget both collection
and caption checks within the existing campaign; full-guide `--run-max-tokens`
must cover that work as well as the guide body. The ordinary three-million-token
run default can be too small. These commands do not grant extra campaign capacity.

Collection saves `collection/image-collection-status.json`. A `gap` means that
acquisition, Retail identity, safe images or whole-place coverage was not
established; that opportunity stops before writing. A repeated call does not
renew its allowance. Review the recorded reason before explicitly planning new
work. A completed collection saves `accepted-image-pack.json`. Replacing an
image requires a new pack and fresh affected caption checks, rather than reusing
