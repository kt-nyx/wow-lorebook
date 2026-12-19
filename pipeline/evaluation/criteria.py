"""General criterion anchors prepared for a separately versioned review.

These definitions were introduced after the first frozen calibration.
They clarify product rules; their presence alone does not prove reliability.
The host still fixes applicability, and insufficient evidence is distinct from
an observed defect. Reader definitions use only the selected visible text.
"""

from __future__ import annotations

from copy import deepcopy

CRITERION_DEFINITIONS: dict[str, dict[str, str]] = {
    "section_purposes": {
        "meaning": "Each shown section serves its stated purpose within the selected review scope.",
        "pass": "Visible structure and content serve the actual section. At a Glance conveys the supported overall character and experience of the place to someone never there; its details contribute to that impression. Summaries orient briefly, History explains important relationships, and cards give their useful local context.",
        "fail": "A demonstrated misuse materially obstructs the section purpose. An accurate scenery inventory, appended landmark, event synopsis or generic mood caption can fail At a Glance. Identify what the wording teaches and why it misses the purpose, without prescribing a mood, feature list or unseen story. An optional addition is insufficient.",
        "not_evaluable": "A limited excerpt or missing section context cannot establish whole-page section performance; do not invent absent events or sections.",
    },
    "standalone_history": {
        "meaning": "History supplies the context needed to follow its own account without another summary, card, guide or external reading.",
        "pass": "The account introduces its essential subjects and relationships where needed and connects its explanation coherently.",
        "fail": "An identifiable missing connection makes the main account depend on outside explanation, with concrete reader harm.",
        "not_evaluable": "The supplied History or necessary surrounding text is unavailable or too partial to assess; preserve host scope exclusions.",
    },
    "causal_story": {
        "meaning": "Meaningful causes, consequences and contextual relationships explain the account, including ongoing conditions and cultural practices.",
        "pass": "The text explains the relationships it makes central; an honestly unknown cause or unresolved concern can remain open.",
        "fail": "A precise unexplained relationship apparent in the text materially impairs understanding; do not invent a need for an unseen event, change or conflict.",
        "not_evaluable": "The selected text lacks enough context to judge the claimed causal obligation; there is no mandatory event or change quota.",
    },
    "introductions": {
        "meaning": "Provide sufficient identity, role or relationship to follow unfamiliar subjects in the account.",
        "pass": "The wording conveys the subject's relevant function or connection; no mandatory taxonomy, full biography or extra category is required. Omit an unnecessary subject rather than adding an introduction that distracts from the main account.",
        "fail": "A specific missing introduction prevents following an important statement or relationship; state actual understanding harm, not curiosity for more detail.",
        "not_evaluable": "Available wording or surrounding context is insufficient to establish whether an introduction is needed or already supplied.",
    },
    "major_story_focus": {
        "meaning": "The visible account gives useful weight to the place-defining relationships it presents, including social practices and ongoing conditions.",
        "pass": "The account develops a coherent focus without distracting incidental detail; it need not follow an event, warfare or conflict template.",
        "fail": "Demonstrable digression, repetitive framing or fragmentation materially obscures the account's focus; identify actual low-value material, not length alone. Do not infer an unseen essential story from outside knowledge.",
        "not_evaluable": "A limited excerpt lacks the context to judge whole-page focus or relative emphasis; do not require an invented historical development.",
    },
    "in_world_voice": {
        "meaning": "Prose and public labels read as a guide written within the setting.",
        "pass": "The text uses natural in-world descriptions appropriate to its section and reader.",
        "fail": "Visible game mechanics, production terminology or authorial foreknowledge materially break the intended viewpoint; optional diction preferences do not block.",
        "not_evaluable": "No assessable prose or public label is available in the selected view.",
    },
    "card_usefulness": {
        "meaning": "Cards actually shown give concise, useful local identification, purpose or an in-world starting invitation.",
        "pass": "Visible cards convey their relevant role and context without requiring a biography, walkthrough or entry count.",
        "fail": "A shown card's wording materially prevents identifying its place, participant or starting premise; do not infer missing eligible entries from absence.",
        "not_evaluable": "No relevant card text is shown or its context is inadequate; map operation, inventory completeness and qualification remain separate checks.",
    },
    "disclosure_surface": {
        "meaning": "Inspect the exact exposed text, labels, links and other supplied surfaces for apparent local disclosure cues.",
        "pass": "The visible wording does not stage a later local reveal or advertise a particular hidden presence; this is not source-certified timing proof.",
        "fail": "An exact visible cue exposes or signals a later local identity, presence, allegiance or outcome; do not infer secrets from outside lore or a generic reveal control.",
        "not_evaluable": "The relevant surface or local meaning is unavailable; source-dependent chronology belongs to local_timing, and cross-guide protection is outside scope.",
    },
    "factual_support": {
        "meaning": "Check factual assertions across every declared visible authored field against eligible retained originals, including scope, attribution and uncertainty.",
        "pass": "All assessed factual assertions have appropriate original and visible support; a supported sample cannot stand for unchecked fields.",
        "fail": "Original proof demonstrates an incorrect assertion or qualification; a localized correction does not by itself establish poor reader comprehension.",
        "not_evaluable": "Required original proof or field assessment is missing; lack of evidence is neither a false-fact verdict nor a pass.",
    },
    "important_coverage": {
        "meaning": "Check whether the guide teaches important safe meanings established by retained originals and the checked opening, separately from factual accuracy.",
        "pass": "At least one eligible essential meaning is taught, every private intent question is dispositioned, and no essential gap or disagreement remains unresolved. The meaning may survive without incidental names, quantities or intermediate events; source truth alone does not make every detail essential.",
        "fail": "Source-backed omission of an important safe relationship materially weakens explanation, including an ongoing condition or cultural practice; no event or story quota applies.",
        "not_evaluable": "Essential evidence or importance is inadequate or disputed; coverage of retained evidence cannot certify unseen acquisition or a complete inventory.",
    },
    "local_timing": {
        "meaning": "Check disclosure and temporal consistency against this guide's checked local opening.",
        "pass": "Originals and the opening establish that visible events, identity, presence and understood relationships are appropriately available at that time.",
        "fail": "Demonstrate a temporal conflict or exposure of a later local development; a spatial factual error alone is not a timing defect. No cross-zone or cross-guide timeline alignment is required.",
        "not_evaluable": "The checked opening or evidence needed to establish temporal availability is missing; do not force uncertain timing into pass or fail.",
    },
}

_ROLE_CRITERIA = {
    "newcomer": (
        "section_purposes", "standalone_history", "causal_story", "introductions",
        "major_story_focus", "in_world_voice", "card_usefulness", "disclosure_surface",
    ),
    "source_assessor": ("factual_support", "important_coverage", "local_timing"),
}


def definitions_for_role(role: str) -> dict[str, dict[str, str]]:
    """Return an independent, role-limited packet value with no case answers.

    Source intent and blind preference use other instructions; reject accidental
    use here rather than leaking source-only definitions to a newcomer.
    """
    if role not in _ROLE_CRITERIA:
        raise ValueError("Criterion definitions require newcomer or source_assessor role")
    return {criterion: deepcopy(CRITERION_DEFINITIONS[criterion]) for criterion in _ROLE_CRITERIA[role]}
