# How a guide is made

The authoring pipeline runs outside World of Warcraft. It saves the sources, drafts and decisions needed to understand a page later. Only the reviewed player-facing data belongs in the addon.

## Establish the place and its story

Start from a saved source run or a set of page captures. A capture is a preserved copy of material used for research. [Input validation](../pipeline/research/inputs.py) checks the requested pages and their source identities. Discovering a related document does not add another guide to the requested set.

For a structured guide, select `guide-v2`. Research identifies the place, the relevant Retail version and what is already known when the reader arrives. Every guide has a local opening. A nearby dungeon can begin at a different point in its story from the surrounding zone. Preserve uncertainty when the sources cannot settle a fact.

## Write and check the page

The [guide workflow](../pipeline/research/guide_workflow.py) selects the material for each [page section](product.md) and keeps evidence separate from the text readers see. [At-a-Glance](aag-development.md) has its own writer and checks. The guide can supply private evidence to those checks without turning the opening sentence into a summary of the research.

A correction belongs to the part of the workflow that can resolve it. Missing evidence requires research. An inaccurate sentence needs a new wording check. Preserve the earlier result and recheck any affected text before assembly. If a run is interrupted, use its [original records and campaign](codex-execution.md) to determine whether it can continue.

## Review the actual output

The [review workflow](guide-review.md) examines evidence, newcomer understanding and spoiler handling separately. [Review packaging](development.md) collects the selected revisions, verifies page links and produces views for each faction and disclosure setting. Approval records identify the exact reviewed bundle. Changes to the bundle require another review. The [runtime packager](../build/lua/README.md) prepares an offline preview or an approved archive.
