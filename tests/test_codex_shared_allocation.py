"""An opted-in two-page ancestor keeps one call/token pool across children."""
import json

import pytest

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.runtime import BudgetExceeded, ResearchRuntimeError, digest


def ledger(tmp_path, *, calls=3, tokens=1000):
    result = CodexCampaignLedger(tmp_path / "campaign.json", "shared", max_calls=100, max_tokens=100000)
    result.attach_run("original-pair", max_calls=calls, max_tokens=tokens)
    result.attach_run("zone-child", max_calls=calls, max_tokens=tokens)
    result.attach_run("instance-child", max_calls=calls, max_tokens=tokens)
    return result


def reserve(value, run, key, *, input_tokens=1, output_tokens=1, role="research"):
    return value.reserve(run, key, digest((run, key)), role, input_tokens=input_tokens,
        output_tokens=output_tokens, metadata={})


def charge(value, run, key):
    reserve(value, run, key)
    value.settle(run, key, input_tokens=1, output_tokens=1)


def test_two_children_cannot_each_spend_the_same_parent_remainder(tmp_path):
    value = ledger(tmp_path)
    charge(value, "original-pair", "already-used")
    value.close_run("original-pair")
    ancestor = digest("exact-original-manifest")
    value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair",
        members=["zone-child", "instance-child"], max_calls=3, max_tokens=1000)
    charge(value, "zone-child", "zone-work")
    charge(value, "instance-child", "instance-work")
    with pytest.raises(BudgetExceeded, match="shared allocation"):
        reserve(value, "instance-child", "not-an-extra-pool")
    state = json.loads(value.path.read_bytes())
    assert len(state["operations"]) == 3
    assert state["runs"]["instance-child"]["max_calls"] == 3
    assert state["max_calls"] == 100  # Campaign and original pool remain distinct.


def test_unknown_usage_keeps_its_full_reservation_in_the_shared_pool(tmp_path):
    value = ledger(tmp_path, calls=5, tokens=10)
    reserve(value, "original-pair", "unknown-old-usage", input_tokens=5, output_tokens=4)
    ancestor = digest("exact-original-manifest")
    value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair",
        members=["instance-child"], max_calls=5, max_tokens=10)
    with pytest.raises(BudgetExceeded, match="shared allocation"):
        reserve(value, "instance-child", "too-many-tokens", input_tokens=1, output_tokens=1)
    state = json.loads(value.path.read_bytes())
    assert state["operations"]["original-pair/unknown-old-usage"]["reserved_tokens"] == 9
    assert len(state["operations"]) == 1


def test_shared_protections_cover_other_children_and_leave_the_current_role_future_calls(tmp_path):
    value = ledger(tmp_path, calls=4, tokens=1000)
    ancestor = digest("exact-original-manifest")
    value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair",
        members=["zone-child", "instance-child"], max_calls=4, max_tokens=1000)
    value.protect("zone-child", "review", 2, tokens_per_call=10)
    value.protect("instance-child", "review", 2, tokens_per_call=10)
    with pytest.raises(BudgetExceeded, match="shared allocation"):
        reserve(value, "instance-child", "unprotected-extra")
    reserve(value, "zone-child", "review-one", role="review")
    with pytest.raises(BudgetExceeded, match="shared allocation"):
        value.protect("instance-child", "other-role", 1, tokens_per_call=10)
    reserve(value, "zone-child", "review-two", role="review")
    reserve(value, "instance-child", "review-three", role="review")
    reserve(value, "instance-child", "review-four", role="review")


def test_group_binding_is_idempotent_and_correction_join_is_opt_in_only(tmp_path):
    value = ledger(tmp_path)
    ancestor = digest("exact-original-manifest")
    assert not value.join_shared_allocation("zone-child", ancestor)
    assert "shared_allocations" not in json.loads(value.path.read_bytes())
    value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair",
        members=["instance-child"], max_calls=3, max_tokens=1000)
    value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair",
        members=["instance-child"], max_calls=3, max_tokens=1000)
    assert value.join_shared_allocation("zone-child", ancestor)
    assert value.join_shared_allocation("zone-child", ancestor)
    group = json.loads(value.path.read_bytes())["shared_allocations"][ancestor]
    assert group["members"] == ["instance-child", "original-pair", "zone-child"]
    with pytest.raises(ResearchRuntimeError, match="original run guards"):
        value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair",
            members=["instance-child"], max_calls=4, max_tokens=1000)
    with pytest.raises(ResearchRuntimeError, match="another shared allocation"):
        value.bind_shared_allocation(digest("other-root"), ancestor_run_id="original-pair",
            members=["zone-child"], max_calls=3, max_tokens=1000)


def test_legacy_runs_without_a_shared_group_keep_existing_independent_run_guards(tmp_path):
    value = ledger(tmp_path, calls=1)
    charge(value, "original-pair", "one")
    charge(value, "zone-child", "two")
    charge(value, "instance-child", "three")
    assert "shared_allocations" not in json.loads(value.path.read_bytes())


def test_pending_or_active_successor_blocks_a_second_source_allowance_until_terminal(tmp_path):
    value = ledger(tmp_path)
    ancestor = digest("exact-original-manifest")
    value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair", members=["instance-child"],
        max_calls=3, max_tokens=1000, active_child_run_id="instance-child")
    with pytest.raises(ResearchRuntimeError, match="unfinished child"):
        value.join_shared_allocation("zone-child", ancestor)
    value.close_run("instance-child")
    assert value.join_shared_allocation("zone-child", ancestor)
    # A pending admitted child has the same protection before attach_run.
    value.close_run("zone-child")
    assert value.join_shared_allocation("not-attached-yet", ancestor)
    with pytest.raises(ResearchRuntimeError, match="unfinished child"):
        value.bind_shared_allocation(ancestor, ancestor_run_id="original-pair", members=["another-child"],
            max_calls=3, max_tokens=1000, active_child_run_id="another-child")
