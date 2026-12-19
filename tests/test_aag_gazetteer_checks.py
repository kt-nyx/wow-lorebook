"""Exercise decisions on public text separately from ledger and model integration."""
import pytest
from test_aag_gazetteer_guide import COAST, basis
from test_aag_web_core import alignment_factual, alignment_reader

from pipeline.aag import gazetteer as g
from pipeline.aag.contracts import AagOperation, AagSafetyContext
from pipeline.aag.gazetteer_review import Patch, apply_patch
from pipeline.aag.guide_adapter import build_aag_task

GOOD = "An old woodland of green oaks."
BAD = "An old woodland of purple oaks."


def _exercise(draft=BAD, edit=BAD, gap=False, minimal=False, defer=False, persistent=False):
    task, safety = build_aag_task(basis(COAST), purpose_policy=g.POLICY)
    if minimal:
        safety = AagSafetyContext.minimal_for(task)
    seen = []

    def observe(i, name, req, model, text):
        seen.append((i, name, text))
        if name in {"checker", "follow"}:
            raw = alignment_factual(text)
            raw["claims"] = [dict(quote=text, meaning="A woodland", basis="direct_source",
                                  urls=["https://example.org/region"])]
            if gap:
                raw["uncertainties"] = ["Private ambiguity"]
            if text == BAD or persistent:
                raw["criteria"]["factual_support"].update(state="fail",
                    visible_quote=text.split()[-2], required_constraint="Private constraint")
        else:
            assert "Private" not in str(req["payload"])
            if name == "reader":
                assert set(req["payload"]) == {"name", "kind", "text"}
                raw = alignment_reader(text)
            else:
                raw = {"changes": [{"quote": text.split()[-2], "replacement": ["green", "grey"][i]}]}
        value = model.model_validate(raw)
        g.validate(value, text)
        return value, AagOperation.model_construct(operation_id=name)

    def card(text):
        return dict(description=text, kind="outdoor", sources=[], uncertainty=None)

    return seen, g.assess(task, safety, card(draft), card(edit), observe, defer=defer)


def test_limited_repair_and_reversion_are_checked_before_use():
    for original, action in [(GOOD, "restore"), (BAD, "repair")]:
        seen, (rows, state, _, count, follow) = _exercise(draft=original)
        assert rows[0].action == action and state == "ready" and count == 1 and not follow
        assert seen[-2:] == [(1, "reader", GOOD), (1, "checker", GOOD)]
        assert rows[-1].candidate.text == GOOD


def test_gap_never_turns_into_rewriting_and_only_one_followup():
    seen, (_, state, _, used, follow) = _exercise(gap=True)
    assert state != "ready" and used == 0 and follow
    assert [name for _, name, _ in seen] == ["reader", "checker", "follow"]
    _, (rows, state, _, used, _) = _exercise(draft=GOOD, edit=GOOD, minimal=True)
    assert state == "blocked" and rows[-1].candidate.text == GOOD and not used


def test_deferral_and_ceiling():
    _, (rows, state, _, used, _) = _exercise(defer=True)
    assert state == "needs_revision" and not used and rows[-1].candidate.text == BAD
    _, (rows, state, _, used, _) = _exercise(persistent=True)
    assert state == "needs_revision" and used == 2 and len(rows) == 3


@pytest.mark.parametrize("quote", [BAD, "oaks", "woodland of", "not in the text"])
def test_repair_cannot_expand_its_authority(quote):
    with pytest.raises(ValueError):
        apply_patch(BAD, [{"quote": "purple"}], Patch(changes=[dict(quote=quote, replacement="dark")]))


def test_overlapping_checks_permit_one_change_without_crossing_their_boundary():
    problems = [dict(quote=q, constraint=c) for q, c in [
        ("purple", "A"), ("purple oaks", "B"), ("of purple", "A")]]
    spans = g.repair_spans(BAD, problems)
    assert spans == [dict(quote="of purple oaks", constraint="A B")]
    assert apply_patch(BAD, spans, Patch(changes=[dict(quote="of purple oaks", replacement="of green oaks")])) == GOOD
    with pytest.raises(ValueError):
        g.repair_spans(BAD, [dict(quote=BAD, constraint="A")])
    with pytest.raises(ValueError):
        g.repair_spans(BAD + BAD, problems)
