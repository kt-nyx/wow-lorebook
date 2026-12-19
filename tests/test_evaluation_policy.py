"""Test policy shape and boundaries without changing frozen role packets."""

from __future__ import annotations

import inspect
import json

from pipeline.evaluation.policy import PUBLIC_CONTENT_POLICY, get_public_content_policy


def test_policy_is_case_and_role_independent_json_with_independent_copies():
    assert not inspect.signature(get_public_content_policy).parameters
    original = get_public_content_policy()
    assert original == PUBLIC_CONTENT_POLICY
    assert json.loads(json.dumps(original)) == original
    original["section_purposes"]["history"] = "A caller's accidental mutation."
    original["schema_version"] = "changed"
    assert get_public_content_policy() == PUBLIC_CONTENT_POLICY
    assert get_public_content_policy()["section_purposes"]["history"] != original["section_purposes"]["history"]


def test_public_importance_distinguishes_incidental_details_from_factual_conditions():
    policy = get_public_content_policy()
    assert "minimum explanation" in policy["essential_public_meaning"]
    assert "not every supported wiki fact" in policy["essential_public_meaning"]
    assert "Incidental particulars bundled into an expected answer do not become" in policy["essential_public_meaning"]
    assert "preserve essential causes" in policy["history_economy"]
    assert "attribution, uncertainty, sources, spoilers and required cards" in policy["history_economy"]
    assert "public meaning" in policy["importance_and_assessment"]
    assert "disposition every question" in policy["importance_and_assessment"]
    assert "required positive coverage" in policy["importance_and_assessment"]


def test_internal_qualification_is_retained_without_authorizing_public_metadata():
    policy = get_public_content_policy()
    for control in ("depiction/version", "roster", "source", "boundary"):
        assert control in policy["private_qualification"]
    assert "mismatches may block qualification" in policy["private_qualification"]
    assert "in-world situation" in policy["private_qualification"]
    assert "player counts" in policy["public_exclusions"]
    assert "expansion/version labels" in policy["public_exclusions"]
    assert "not keyword matches" in policy["public_exclusions"]
    assert "event names can be valid lore" in policy["public_exclusions"]


def test_section_roles_and_authorized_functional_data_stay_available():
    policy = get_public_content_policy()
    purposes = policy["section_purposes"]
    assert set(purposes) == {
        "at_a_glance", "currently", "overview", "history", "landmarks", "story_invitations", "characters",
    }
    assert "zone's present" in purposes["currently"]
    assert "instance's identity, origins" in purposes["overview"]
    assert "locally" in purposes["history"] and "without requiring other sections or links" in purposes["history"]
    assert "verified starting" in purposes["story_invitations"]
    assert "without walkthroughs" in purposes["story_invitations"]
    for requirement in ("Faction eligibility", "destinations", "navigation", "verified membership"):
        assert requirement in policy["functional_requirements"]


def test_local_disclosure_does_not_impose_cross_guide_protection():
    disclosure = get_public_content_policy()["local_disclosure"]
    assert "checked local opening" in disclosure
    assert "Deliberate presence reveal does not authorize future outcomes" in disclosure
    assert "Cross-zone/instance spoiler protection is outside scope" in disclosure


def test_policy_stays_short_and_contains_no_case_specific_answer_fields():
    policy = get_public_content_policy()

    def words(value):
        if isinstance(value, dict):
            return sum(words(child) for child in value.values())
        return len(value.split())

    # V3 adds the compact History-economy anchor, not a longer evaluation prompt.
    assert 200 <= words(policy) <= 360
    assert not {"case_id", "role", "source_intent", "expected_safe_meaning", "expected_state", "labels"} & policy.keys()
