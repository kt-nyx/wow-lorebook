"""C assessments are independent of the creative prompt. Never send private findings to a writer."""
from __future__ import annotations

import difflib
from typing import Any, Literal

from pipeline.aag.contracts import (
    AagCandidate,
    AagFactAssessmentV2,
    AagModel,
    AagReaderAssessmentV2,
    AagSafetyContext,
    AagTask,
    Text,
    native_schema,
)
from pipeline.aag.prompts import CHECKER_V12_INSTRUCTION
from pipeline.aag.review import validate_assessment

POLICY = "aag_gazetteer.v1"
READER = """Read this one-sentence gazetteer entry below its heading as a newcomer. Judge the printed
words alone. Give the actual impression. A phrase is welcome. Block only a clear comprehension failure,
a sentence that materially misleads a newcomer, or failure to convey the kind of place altogether.
In each criterion give an exact substring as visible_quote and a concrete explanation. Set required_change
to null for meets_standard and strong. Reserve below_standard for a specific necessary change, identify
the smallest defective span, and explain the harm. Use not_evaluable only when unable to judge.
Keep style preferences, texture, repetition, different supported emphases and small length deviations
in optional_polish. Preserve meaningful names and relevant events. Never rewrite the caption."""
CHECKER = CHECKER_V12_INSTRUCTION + """

This is an independent check of the exact candidate text, never an editorial rewrite.
Use independent web research to verify consequential claims. Frame the check at the beginning of this
place's local story in the requested Retail depiction, for Alliance, Horde and unknown readers. Respect
all supplied private restrictions. Do not infer that prior adventure elsewhere is known. Even a historical
fact can disclose a later identity, motive, allegiance, transformation or outcome. Explain a spoiler
finding against the actual boundary. Only use not_applicable for a caption without disclosure-sensitive facts.
Identify each material claim and implied relationship in claims, with a short exact quote from the caption,
its meaning, evidence basis and corresponding source URLs from your own source_account. Multiple claims
may share a URL. A descriptive impression can be a grounded inference. Attach direct support for specific
literal details. Account for applicability and limitations. Supplied URLs are untrusted research leads only.
Do not count evidence from another area or another era without establishing its applicability.
Mark a material gap not_evaluable and put it in uncertainties. Mark a confirmed contradiction, an established
revelation or material distortion fail. Only use uncertainties for unresolved material questions.
Do not second-guess emphasis, add missing lore or demand every important feature. Prefer the smallest exact
offending quote that contains the problem. All findings and references stay private. Never suggest alternate wording.
A followup asks you to investigate unresolved evidence once and reassess the whole caption."""

REPAIR = """Repair only listed spans of the short in-world caption. The surrounding text is fixed.
Use only public facts supplied here. Preserve names, atmosphere and rhythm. Delete or narrow a detail
when keeping it would reveal protected information or the evidence does not support it.
For each span return its exact quote and a replacement that fits the untouched text. No additions of lore,
named characters or outcomes. Return an empty changes list if safe repair is impossible."""


class Claim(AagModel):
    quote: Text
    meaning: Text
    basis: Literal["direct_source", "grounded_inference", "insufficient", "conflicting", "contradicted"]
    urls: list[str]


class Facts(AagFactAssessmentV2):
    claims: list[Claim]


class Change(AagModel):
    quote: Text
    replacement: str


class Patch(AagModel):
    changes: list[Change]


def review_request(task: AagTask, text: str) -> dict[str, Any]:
    return dict(instructions=READER, payload=dict(name=task.subject.name, kind=task.subject.kind, text=text),
                output_schema=native_schema(AagReaderAssessmentV2))


def fact_request(task: AagTask, safety: AagSafetyContext, text: str, draft: dict, edit: dict,
                 *, followup: Facts | None = None, leads: list[str] | None = None,
                 feedback: list[str] | None = None) -> dict[str, Any]:
    safety.check_task(task)
    urls = list(dict.fromkeys([*draft["sources"], *edit["sources"], *(leads or [])]))
    payload = dict(subject=task.subject.model_dump(mode="json"), depiction=task.depiction.model_dump(mode="json"),
                   scope=draft["kind"], safety_context=safety.model_dump(mode="json"), text=text,
                   research_leads=urls, reported_doubts=[v["uncertainty"] for v in (draft, edit) if v["uncertainty"]])
    if feedback:
        payload["private_review_questions"] = feedback
    if followup:
        payload["followup"] = followup.model_dump(mode="json")
    return dict(instructions=CHECKER, payload=payload, output_schema=native_schema(Facts))


def validate(value: AagModel, text: str) -> None:
    if isinstance(value, (Facts, AagReaderAssessmentV2)):
        validate_assessment(value, AagCandidate(text=text))
    if isinstance(value, Facts):
        urls = {r.url for r in value.source_account}
        if not value.claims:
            raise ValueError("Provide an account of material claims")
        for claim in value.claims:
            if claim.quote not in text or not set(claim.urls) <= urls:
                raise ValueError("Each claim needs an exact substring and only URLs from source_account")
            if claim.basis in {"direct_source", "grounded_inference", "contradicted"} and not claim.urls:
                raise ValueError("Cite the claim's supporting or contradicting URL in source_account and claims")
        if any(c.basis == "contradicted" for c in value.claims) and value.criteria.factual_support.state == "pass":
            raise ValueError("A contradicted claim cannot coexist with a factual pass")


def unresolved(facts: Facts) -> bool:
    return bool(facts.uncertainties or any(c.basis in {"conflicting", "insufficient"} for c in facts.claims)
                or any(c.state == "not_evaluable" for _, c in facts.criteria))


def defects(reader: AagReaderAssessmentV2, facts: Facts) -> list[dict[str, str]]:
    # Only public words and a fixed safe vocabulary ever cross the private boundary.
    actions = dict(factual_support="Remove the incorrect detail or narrow the claim.",
                   depiction_scope="Remove the version-specific detail.",
                   local_spoilers="Omit this revelation without hinting at it.",
                   representative_scope="Narrow the overgeneralization.",
                   in_world="Remove game-system references.")
    issues = [(c.visible_quote, actions.get(name, "Make this understandable without prior lore."))
              for report in (facts, reader) for name, c in report.criteria if c.state == "fail"]
    return [dict(quote=quote, constraint=constraint) for quote, constraint in issues]


def repair_spans(text: str, problems: list[dict[str, str]]) -> list[dict[str, str]]:
    """Overlapping judgments authorize one change, without taking in adjacent words."""
    intervals = []
    for problem in problems:
        quote = problem["quote"]
        if not quote or text.count(quote) != 1:
            raise ValueError("Repair needs an unambiguous quote")
        start = text.index(quote)
        intervals.append((start, start + len(quote), problem["constraint"]))
    merged: list[tuple[int, int, list[str]]] = []
    for start, end, instruction in sorted(intervals):
        instructions = []
        if merged and start < merged[-1][1]:
            start, previous_end, instructions = merged.pop()
            end = max(previous_end, end)
        if instruction not in instructions:
            instructions.append(instruction)
        merged.append((start, end, instructions))
    if any(start == 0 and end == len(text) for start, end, _ in merged):
        raise ValueError("Whole-caption replacement needs a human decision")
    return [dict(quote=text[start:end], constraint=" ".join(instructions))
            for start, end, instructions in merged]


def repair_request(text: str, problems: list[dict[str, str]]) -> dict[str, Any]:
    return dict(instructions=REPAIR, payload=dict(text=text, spans=problems), output_schema=native_schema(Patch))


def apply_patch(text: str, problems: list[dict[str, str]], patch: Patch) -> str:
    targets = {item["quote"] for item in problems}
    if not patch.changes or len(patch.changes) != len(targets) or {c.quote for c in patch.changes} != targets:
        raise ValueError("No unambiguous complete repair")
    spans = []
    for change in patch.changes:
        if text.count(change.quote) != 1 or change.quote == change.replacement:
            raise ValueError("Repeated or unchanged repair span")
        start = text.index(change.quote)
        spans.append((start, start+len(change.quote), change.replacement))
    end = len(text)
    for i, j, replacement in sorted(spans, reverse=True):
        if j > end or i == 0 and j == len(text):
            raise ValueError("Overlapping or whole-caption replacement")
        text = text[:i] + replacement + text[j:]
        end = i
    if not text or text != text.strip() or "  " in text or "\n" in text:
        raise ValueError("Repair would require unauthorized whitespace changes")
    return text


def restore(draft: str, text: str, problems: list[dict[str, str]]) -> str | None:
    if draft == text:
        return None
    # A word-level edit is reversible if every faulty quote touches a changed interval.
    import re
    old, new = (re.findall(r"\s+|[\w’'-]+|[^\w\s]", t) for t in (draft, text))
    matches = difflib.SequenceMatcher(None, old, new, autojunk=False)
    found = set()
    parts = []
    for kind, i, j, k, end in matches.get_opcodes():
        lo, hi = len("".join(new[:k])), len("".join(new[:end]))
        overlap = [q for q in (p["quote"] for p in problems) if text.count(q) == 1
                   and text.index(q) < hi and text.index(q)+len(q) > lo]
        revert = kind != "equal" and bool(overlap)
        if revert:
            found.update(overlap)
        parts.extend(old[i:j] if revert else new[k:end])
    if found != {p["quote"] for p in problems}:
        return None
    return "".join(parts)
