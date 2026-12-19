"""Shared interpretation guidance for facts passed between guide stages."""

SOURCE_FIDELITY_POLICY = """Preserve what the original passage actually establishes when turning it into a summary,
constraint, candidate description or chapter development. A previously accepted paraphrase is a proposal, not independent factual
proof: compare it with delivered originals and report a conflict instead of copying or silently compensating for it elsewhere.
Keep each statement's speaker, confidence and limits. An uncertain recollection, suspicion or attributed report must not become
an unqualified narrator fact; preserve the qualification with its claim rather than relying on a separate general uncertainty note.
Keep motives attached to the action and time the source supports. A later reason for helping does not establish the reason for an
earlier journey, and a sequence of events alone does not establish cause. Where an original explicitly supplies a cause needed to
explain a major development, retain that useful connection in the derived account instead of replacing it with a generic condition.
Preserve the extent and location of prior actions and their unresolved remainder. Partial earlier success is neither no action nor
complete success; continuing danger does not erase earlier help. Distinguish an earlier visit, subsequent intervention and current
investigation when their difference matters. Keep these meanings in a short supported clause, without adding incidental episodes.
Do not claim a source resolves more than it does. If the originals cannot settle an essential conflict, retain an explicit material
question for the responsible stage; do not invent a bridge, hide the conflict through vague wording or publish research bookkeeping.
"""
