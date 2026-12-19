"""Retirement boundary for old live card-description producers.

Historical readers and explicitly offline fixtures remain useful. New native
generation must use the fresh AAG owner, never a legacy field synthesizer.
"""

from pipeline.research.runtime import ResearchRuntimeError

LEGACY_AAG_RETIRED = (
    "Legacy At-a-Glance generation is retired. Use research-section --section "
    "at-a-glance --subject-file <task.json>, or the research guide-v2 route. "
    "Saved archives remain available for offline inspection; old briefs are "
    "not inputs to fresh web discovery."
)


def reject_legacy_aag_generation() -> None:
    raise ResearchRuntimeError(LEGACY_AAG_RETIRED)
