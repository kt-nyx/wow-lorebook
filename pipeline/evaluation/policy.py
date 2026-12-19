"""Proposed public-writing boundary, independent of cases and review roles.

Prepared separately from active frozen evaluations; importing this module does
not change their packets or judgments. This policy describes intended content,
not a validated model remedy or permission to publish.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

PUBLIC_CONTENT_POLICY: dict[str, Any] = {
    "schema_version": "public_content_policy.v3",
    "audience_and_voice": (
        "Write a novice lore guide as an author living in the setting: identity, origins, present pressures, people, practices and relationships."
    ),
    "essential_public_meaning": (
        "Essential means the minimum explanation for an account, not every supported wiki fact. "
        "Incidental particulars bundled into an expected answer do not become public obligations. No fixed quotas."
    ),
    "history_economy": (
        "History selects fewer optional subjects and repetitions; preserve essential causes, introductions, attribution, uncertainty, sources, spoilers and required cards."
    ),
    "private_qualification": (
        "Keep depiction/version, roster, source and boundary qualification private; mismatches may block qualification. "
        "Explain supported differences in the in-world situation."
    ),
    "public_exclusions": (
        "Exclude player references/mechanics, quest/boss classifications, levels, unlocks, "
        "tactics, expansion/version labels and player counts. Judge meaning, not keyword matches: "
        "historical event names can be valid lore."
    ),
    "section_purposes": {
        "at_a_glance": "Brief identity and atmosphere.",
        "currently": "The zone's present condition and pressures.",
        "overview": "The instance's identity, origins and defining lore.",
        "history": "Explain causes; introduce unfamiliar context locally, without requiring other sections or links.",
        "landmarks": "Concise identification of significant places.",
        "story_invitations": (
            "Substantial ongoing stories with verified starting people or places, without walkthroughs."
        ),
        "characters": "Compact identity, relevant background and purpose here.",
    },
    "page_structure": (
        "Zones: At a glance, Currently, History, Landmarks, invitations. "
        "Instances: At a glance, Overview, History, Characters. Instances are landmarks with reciprocal navigation. "
        "No factions, related instances, story activities or zone characters sections."
    ),
    "functional_requirements": (
        "Faction eligibility, destinations, navigation, instance indicators and verified membership are required privately, not public exposition."
    ),
    "local_disclosure": (
        "Protect the checked local opening: hidden identities/presence, later actions, discoveries, allegiance changes and creation triggers. "
        "Deliberate presence reveal does not authorize future outcomes. "
        "Availability or first encounters alone prove neither opening presence nor later arrival, creation or concealment; require originals. "
        "Sourced present purpose can precede a meeting; unknown presence stays unknown. "
        "Later dialogue quoting a historical fact does not alone establish a protected discovery or date when it became known. "
        "Identify the unfolding local revelation exposed by a claim; do not require universal entrance knowledge for every supported historical description. "
        "Cross-zone/instance spoiler protection is outside scope."
    ),
    "importance_and_assessment": (
        "Assess public meaning; disposition every question with original evidence and required positive coverage. "
        "Contextual history can warrant a major invitation; unselected does not mean incidental. "
        "Cultural/personal stories need no warfare or fixed counts. Source-free readers judge visible cues, not authenticated chronology."
    ),
}


def get_public_content_policy() -> dict[str, Any]:
    """Give any intended role a fresh policy value without case-specific inputs."""
    return deepcopy(PUBLIC_CONTENT_POLICY)
