# Reviewing saved guides

This workflow checks an existing guide without generating a replacement. It asks three separate questions: what important information do the retained sources establish, what does a newcomer actually learn from the guide, and does the guide teach that information accurately and safely? A positive review is development evidence, not permission to publish.

A **case** is one saved guide with its evidence and exact displayed version. A **criterion** is one quality check, such as factual support or clear introductions. A **warrant** is a quotation supporting a judgment. A **content hash** is a fingerprint used to detect changed text or files.

## How a review works

```mermaid
flowchart LR
    A[Explicitly selected saved run] --> B[Verified case and exact displayed text]
    B --> C[Original sources and local opening]
    C --> D[Private important meanings]
    B --> E[Text-only newcomer]
    D --> F[Source-aware assessment]
    E --> F
    C --> F
    F --> G[Separate judgments and quoted findings]
    G --> H[Local report and independent annotations]
```

The source-only reviewer never sees the manuscript or the writer's plan. It proposes important, safe meanings with source quotations. For example, a source might establish that a town's abandoned irrigation explains its failing fields. That relationship can matter without requiring a particular chapter title or named-story checklist.

Every reviewer receives the same public-content contract: this is an in-world lore guide for a newcomer. Game versions, player counts and other technical facts remain available for private qualification; they do not become required public explanations. A relevant historical event can still be described in-world. This is a distinction in meaning, not a keyword filter.

The newcomer sees only the exact displayed guide and general section purposes. It reports what it learned and quotes the words that taught it. It receives neither sources nor the first reviewer's questions or answers. Otherwise a question could supply the very explanation the guide omitted.

The source-aware assessor checks every declared prose field, the proposed important meanings, local timing, and each statement the newcomer says it learned. It can distinguish a clear but unsupported sentence, a missing explanation, a reasonable exclusion, and a newcomer importing knowledge that the text never supplied. Exact quotations are checked by code; whether they actually support a claim still requires fallible judgment.

Reviewers select numbered evidence excerpts rather than copying wiki text. Code supplies the exact stored quotation for each selection. Excerpts overlap so a relationship near a boundary can still be selected, and source-aware reviewers retain the full originals for context. Each role can select only evidence it is authorized to see. This removes transcription failures, while judging whether an excerpt really supports a claim remains the reviewer's responsibility.

The assessor's copies of the earlier reviews also reference this shared evidence instead of repeating long quotations. Code checks that expanding those references recovers both earlier reviews exactly, including their uncertainty and negative judgments. Valid quotations without an exact catalog match remain literal. Stored canonical reviews stay unchanged; this smaller input representation does not remove evidence or increase the execution guard.

## What the results mean

Each criterion is `pass`, `fail`, `not_evaluable` or `not_applicable`. Missing source proof does not establish that a claim is false. Optional wording improvements do not justify failing reader understanding. Applicable passes require positive evidence; an empty issue list does not imply success.

A useful finding identifies the actual claim or missing relationship, quotations, the effect on the reader, uncertainty and the smallest useful correction. It distinguishes a demonstrated cause from a hypothesis. A prose-only review cannot prove that research failed to retrieve a page: it can establish only what the retained evidence and visible text show.

Code handles repeated bookkeeping. A finding declares its criterion once; code builds that criterion's finding list. Each field's proof combines additional field context with the proof already attached to its own assertions. The model's grades, claims, quotes and substantive links stay unchanged. Raw replies remain separate from the standard stored record, and all existing proof/status checks still run. This avoids rejecting a valid assessment merely because proof was not copied into an outer summary.

Treat a machine finding as a claim to check before changing the generator. Independent source adjudication can uphold a real omission while rejecting an unnecessary rewrite request on the same passage. Keep that decision attached to the original finding; do not convert disagreement into a silent pass or repair prose to satisfy an unsupported criticism.

Historical grades remain attached to their original displayed text. New assessments remain separate. Manuscript availability, source review, reader review, inventory completeness, linking, maps, navigation and publication status are separate fields. Unknown functional states stay unknown or unassessed; prose approval cannot qualify them.

Missing guides remain in the collection. Failed, stopped and uncertain judgments remain visible. Multiple faction contexts can share identical text; context counts and distinct-text counts are different quantities. Cross-zone and cross-instance spoiler protection remains outside this review requirement; the safety assessment concerns the guide's checked local opening.

## Checking a finding before acting on it

Ask whether the cited words establish the claimed problem, not merely whether they are authentic quotations. Before declaring a contradiction, establish that the guide and source concern the same subject, place and period and cannot both be true. Different names or table headings alone do not establish different physical locations; an unresolved identity question stays unverified.

Apply the same care to positive judgments. An encounter or loot listing can establish presence without proving a character's allegiance at the local opening. Check the actual role evidence rather than treating gameplay classification as an in-world relationship. A newcomer faithfully repeating an unproven guide claim has not necessarily hallucinated or learned a demonstrated falsehood.

For a proposed omission, identify the distinct important meaning the reader loses. Useful context may justify optional clarification without making a guide materially deficient. Record these decisions against exact findings or fields, retaining the original verdict and its evidence. This human/agent adjudication step is part of the workflow; do not treat a machine's pass or fail as the final recommendation.

## Using the commands

Run from the repository root with `.venv/Scripts/python.exe -X utf8 -m pipeline.cli guide-review`. Each command provides `--help`.

1. **Import offline:** `import --archive <run-directory> --collection-dir <new-directory>`. Repeat `--archive` for explicitly selected inputs. The run report selects the revision; a later file in the directory does not silently replace it. Supported routes are normal guide previews and saved-research continuations. They remain labeled separately.
2. **Read offline:** `inspect` or `report --collection-dir <directory>`. `report --private` additionally writes separately named restricted files containing source-aware details and exact case identities. Ordinary reports contain matched concealed text and status summaries only.
3. **Evaluate explicitly:** `evaluate --collection-dir <directory> --evaluation-id <new-id> --campaign <existing-ledger> --case <case-id> --view <view-key>`. Repeat case/view options for the intended membership. Read exact case identities from restricted records. Concealed views are the default safety boundary; revealed views need explicit authorization through the command option and remain private.
4. **Read one evaluation:** add `--evaluation-id <id>` to `inspect` or `report`. This selects that run rather than choosing favorable historical scores.
5. **Compare offline:** `compare` creates a deterministic, shuffled A/B display and a separate private identity mapping. It makes no model call. Explicit `evaluate-pair` judges the visible texts; `--swap-order` checks whether changing their order changes the preference. Preference cannot override a factual or spoiler defect and does not prove a generator improved when inputs differ.
6. **Record an independent decision:** `adjudicate` requires the case/result identity, author, author kind, decision and reason; it optionally targets one finding. The new annotation binds the immutable result. It never changes the original machine grade, hides disagreements or becomes owner approval.

Imports, reports, comparisons, calibration scoring and annotations do not invoke Codex or fetch sources. Collection files are create-only: identical repeats are safe, changed inputs require a new collection. Archives remain read-only. Restricted files may contain spoilers; keep them out of addon output and ordinary reports.

## Testing the reviewers themselves

`calibration-import` freezes the small fictional example set and separate expected labels. These include both acceptable passages and real defects: omissions, unsupported scope, missing introductions, cultural context and local spoilers. Labels are agent-authored interpretations of product rules, not owner acceptance.

Run `evaluate --collection-id calibration` explicitly on the imported cases, then `calibrate-score --collection-dir <directory> --evaluation-id <id> --view view-unknown-concealed`. The score retains missing judgments, false blocks, missed defects and severity disagreements. Expected labels never enter the reviewer packets. Preserve the first results: do not change labels or repeat valid negative judgments until they pass. A small diagnostic set cannot establish reliability across all zones.

The original ten-example suite prespecifies one target criterion per example. Numerical false-block and missed-defect counts cover those labeled pairs only. An incorrect judgment on another criterion must still be recorded in the independent semantic review; a zero in the score does not establish that every reviewer judgment was correct.

A separate pair under `evaluation/guide-review/public-policy` checks the real-guide failure discovered during implementation: both excerpts teach the same lore, but one adds explicit game exposition. Its four frozen target labels distinguish coverage from voice. Import it with `--suite-dir evaluation/guide-review/public-policy --collection-id policy-calibration` into a separate collection; evaluate and score that collection explicitly. The original examples and labels remain unchanged.

Each saved calibration score identifies its exact evaluation, original manifest, selected view, result hashes and relevant annotation hashes. Identical numerical scores from different evaluations remain distinct reports; repeating the same score command with unchanged inputs is safe. Earlier unscoped diagnostic files remain historical records.

## Codex execution and interruption

Evaluations reuse the existing subscription client, execution profile, campaign reservations and receipts. They never create a new campaign or introduce API credentials. Default local opportunity limits are 160 calls, 24 million reported-or-reserved tokens and two hours; these are execution safeguards, not subscription-credit estimates. A new evaluation can choose different limits within the existing campaign.

Inputs, prompts, schemas, implementation bytes, model settings, planned membership and the original absolute deadline are frozen before dispatch. One correction is permitted for an acknowledged invalid response; valid unfavorable judgments are retained. An uncertain invocation stops further calls under the existing recovery policy.

The current native response selects role-local citation IDs. Their exact excerpt text and catalog hash are frozen before dispatch, and code expands them into canonical quotations without normalization. Unknown or unauthorized IDs are rejected. Earlier versions that asked models to copy quotations remain recorded separately, including their failures. The bounded correction still applies to invalid model responses; it does not add new evidence or repair semantic judgments.

`--resume` uses the original settings, accounting, inputs and deadline. Do not reset counters, edit a manifest or invent a new operation identity to retry an uncertain call. Changed implementation or inputs need a separately identified evaluation; a stopped run's reservations and historical evidence remain intact.
