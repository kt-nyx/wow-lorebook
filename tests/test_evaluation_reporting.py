"""Public literal text exports and private blind identity roundtrips."""

from hashlib import sha256
from pathlib import Path

import pytest

from pipeline.contracts.guide_v2 import ViewContext
from pipeline.evaluation.comparisons import write_comparison
from pipeline.evaluation.models import (
    CaseRecord,
    CollectionRecord,
    CompletionAxes,
    ReviewResult,
    ViewSnapshot,
    record_digest,
)
from pipeline.evaluation.reporting import public_summary, selected_results, write_report
from pipeline.evaluation.store import CaseStore, create_only
from pipeline.research.captures import canonical_bytes

NOW = "2026-11-22T12:00:00+00:00"


def make_view(
    text, *, disclosure="concealed", status="matched", variant="historical-v1", faction="unknown"
):
    return ViewSnapshot(
        key=f"view-{faction.lower()}-{disclosure}",
        context=ViewContext(disclosure=disclosure, faction=faction),
        display={"text": text},
        display_sha256=record_digest({"text": text}),
        markdown=text,
        markdown_sha256=sha256(text.encode()).hexdigest(),
        variant_id=variant,
        representation_status=status,
    )


def make_case(identity="hidden-case-one", *, text="A quiet grove.", extra_views=()):
    return CaseRecord(
        case_id=identity,
        family_id="private-family",
        archive_id="fictional-v1",
        classification="fictional_calibration",
        route="private-route",
        scope="focused_excerpt",
        views=(make_view(text), *extra_views),
        completion=CompletionAxes(manuscript="present"),
        private_metadata={
            "source_note": "PRIVATE-SOURCE-NOTE",
            "private_url": "https://private.invalid",
        },
        error_codes=("PRIVATE-ERROR",),
    )


def make_collection(tmp_path, cases, *, absent=False):
    store = CaseStore(tmp_path)
    collection = CollectionRecord(
        collection_id="test",
        archives=(),
        case_ids=tuple(case.case_id for case in cases) + (("absent",) if absent else ()),
        frozen_inputs_sha256="a" * 64,
        created_at=NOW,
    )
    store.put_collection(collection)
    for case in cases:
        store.put_case(case)
    return store, collection


def make_result(case, identity="private-result", *, execution_status="completed", criteria=None):
    view = case.views[0]
    return ReviewResult(
        result_id=identity,
        case_id=case.case_id,
        case_sha256=case.digest,
        view_key=view.key,
        view_sha256=view.display_sha256,
        view_variant_id=view.variant_id,
        view_origin=view.origin,
        role="newcomer",
        rubric_sha256="b" * 64,
        build_sha256="c" * 64,
        input_sha256="d" * 64,
        evaluator="PRIVATE-MODEL",
        created_at=NOW,
        execution_status=execution_status,
        payload={"criteria": criteria or [], "explanation": "PRIVATE-EXPLANATION"}
        if execution_status == "completed"
        else None,
        error_code="PRIVATE-EXECUTION-ERROR",
    )


def test_public_reports_escape_and_whitelist_and_retain_missing(tmp_path):
    text = '<script>alert("public text")</script>\n![image](https://media.invalid/x)\n```\nA quiet grove.'
    case = make_case(
        text=text,
        extra_views=(
            make_view("REVEALED-SECRET", disclosure="revealed"),
            make_view("MISMATCH-SECRET", status="mismatch", variant="different").model_copy(
                update={"origin": "current"}
            ),
        ),
    )
    store, collection = make_collection(tmp_path, [case], absent=True)
    store.put_result(
        make_result(
            case, criteria=[{"criterion": "causal_story", "state": "fail", "explanation": "SECRET"}]
        )
    )
    paths = write_report(store, collection, private=True)
    public_html = Path(paths["html"]).read_text(encoding="utf-8")
    public_md = Path(paths["markdown"]).read_text(encoding="utf-8")
    for secret in (
        "PRIVATE",
        "REVEALED-SECRET",
        "MISMATCH-SECRET",
        "hidden-case",
        "private-result",
    ):
        assert secret not in public_html + public_md
    assert "&lt;script&gt;" in public_html and "<script>" not in public_html
    assert "<img" not in public_html and "<a href" not in public_html
    assert "default-src &#" not in public_html
    assert "default-src 'none'" in public_html
    assert "````text" in public_md
    assert "case_unavailable" in public_html
    assert "imported_legacy" in public_html and "new_development_assessment" in public_html
    assert "causal_story" in public_html
    assert "PRIVATE-SOURCE-NOTE" in Path(paths["private_html"]).read_text(encoding="utf-8")
    assert Path(paths["private_html"]).parent.name == "restricted"
    assert write_report(store, collection, private=True) == paths


def test_missing_and_failed_new_grades_never_become_pass(tmp_path):
    case = make_case()
    store, collection = make_collection(tmp_path, [case])
    store.put_result(make_result(case, execution_status="failed"))
    summary = public_summary(store, collection)
    assert summary["new_execution_counts"] == {"failed": 1}
    assert summary["rows"][0]["new_grade_status"] == "absent"
    assert summary["rows"][0]["new_assessments"][0]["criteria"] == []


def test_blind_comparison_is_deterministic_literal_and_identity_free(tmp_path):
    a, b = (
        make_case("PRIVATE-A", text="The grove is quiet."),
        make_case("PRIVATE-B", text="The grove is green."),
    )
    store, _ = make_collection(tmp_path, [a, b])
    first = write_comparison(store, a, b, a.views[0].key, b.views[0].key, seed=7)
    second = write_comparison(store, a, b, a.views[0].key, b.views[0].key, seed=7)
    assert first == second
    public = Path(first["paths"]["html"]).read_text(encoding="utf-8")
    for secret in (
        "PRIVATE",
        "private",
        "historical-v1",
        a.digest,
        b.digest,
        "grade",
        "seed",
        "route",
        "fictional",
    ):
        assert secret not in public
    assert "The grove is quiet." in public and "The grove is green." in public
    mapping = Path(first["paths"]["private_mapping"]).read_text(encoding="utf-8")
    assert "PRIVATE-A" in mapping and "PRIVATE-B" in mapping


@pytest.mark.parametrize("disclosure,status", [("revealed", "matched"), ("concealed", "mismatch")])
def test_comparison_rejects_unqualified_public_view(tmp_path, disclosure, status):
    a, b = make_case("a"), make_case("b")
    view = make_view("unsafe", disclosure=disclosure, status=status)
    b = b.model_copy(update={"views": (view,)})
    store, _ = make_collection(tmp_path, [a, b])
    with pytest.raises(ValueError, match="matched concealed"):
        write_comparison(store, a, b, a.views[0].key, view.key)


def test_exact_evaluation_result_selection_ignores_better_past_outcome(tmp_path):
    case = make_case()
    store, collection = make_collection(tmp_path, [case])
    item = {
        "case_id": case.case_id,
        "view": "historical/historical-v1/" + case.views[0].key,
        "role": "newcomer",
    }
    expected_id = "review-chosen-" + record_digest(item)[:40]
    selected = make_result(case, expected_id, execution_status="failed")
    store.put_result(selected)
    store.put_result(
        make_result(
            case, "historical-pass", criteria=[{"criterion": "causal_story", "state": "pass"}]
        )
    )
    create_only(
        store._confined("collection", "evaluations/chosen/evaluation-manifest.json"),
        canonical_bytes(
            {
                "run_id": "review-chosen",
                "binding": {"config": {"evaluation_id": "chosen"}, "plan": [item]},
            }
        ),
    )
    assert selected_results(store, collection, "chosen") == (selected,)


def test_public_grades_identify_exact_faction_and_display_and_hide_private_results(tmp_path):
    alliance = make_view("Alliance text.", faction="Alliance")
    horde = make_view("Horde text.", faction="Horde")
    revealed = make_view("PRIVATE revealed text.", faction="Alliance", disclosure="revealed")
    mismatch = make_view("PRIVATE mismatched text.", status="mismatch")
    case = make_case().model_copy(update={"views": (alliance, horde, revealed, mismatch)})
    store, collection = make_collection(tmp_path, [case])
    plan = []
    for view, state in (
        (alliance, "pass"),
        (horde, "fail"),
        (revealed, "pass"),
        (mismatch, "pass"),
    ):
        item = {
            "case_id": case.case_id,
            "view": f"{view.origin}/{view.variant_id}/{view.key}",
            "role": "newcomer",
        }
        plan.append(item)
        result = make_result(
            case,
            "review-factions-" + record_digest(item)[:40],
            criteria=[{"criterion": "causal_story", "state": state}],
        ).model_copy(
            update={
                "view_key": view.key,
                "view_sha256": view.display_sha256,
                "view_variant_id": view.variant_id,
                "view_origin": view.origin,
            }
        )
        store.put_result(result)
    # A pending inaccessible selector must not become a public missing grade.
    plan.append(
        {
            "case_id": case.case_id,
            "view": "unavailable/variant/view-unknown-concealed",
            "role": "newcomer",
        }
    )
    create_only(
        store._confined("collection", "evaluations/factions/evaluation-manifest.json"),
        canonical_bytes(
            {
                "run_id": "review-factions",
                "binding": {"config": {"evaluation_id": "factions"}, "plan": plan},
            }
        ),
    )
    summary = public_summary(store, collection, "factions")
    row = summary["rows"][0]
    by_faction = {grade["view"]["faction"]: grade for grade in row["new_assessments"]}
    assert set(by_faction) == {"Alliance", "Horde"}
    assert by_faction["Alliance"]["criteria"] == [{"criterion": "causal_story", "state": "pass"}]
    assert by_faction["Horde"]["criteria"] == [{"criterion": "causal_story", "state": "fail"}]
    for view in row["views"]:
        assert by_faction[view["faction"]]["view"]["display_sha256"] == view["display_sha256"]
    assert summary["new_execution_counts"] == {"completed": 2}
    assert summary["planned_roles"] == 2 and summary["missing_role_records"] == 0
    outputs = write_report(store, collection, evaluation_id="factions")
    for key in ("html", "markdown"):
        public = Path(outputs[key]).read_text(encoding="utf-8")
        assert alliance.display_sha256 in public and horde.display_sha256 in public
        assert revealed.display_sha256 not in public and mismatch.display_sha256 not in public
        assert "PRIVATE" not in public and "historical-v1" not in public
        assert "view-alliance-concealed" not in public


def test_private_only_grades_do_not_create_public_grade_or_execution_count(tmp_path):
    hidden = make_view("PRIVATE revealed text.", disclosure="revealed")
    case = make_case().model_copy(update={"views": (hidden,)})
    store, collection = make_collection(tmp_path, [case])
    store.put_result(make_result(case, criteria=[{"criterion": "causal_story", "state": "pass"}]))
    summary = public_summary(store, collection)
    assert summary["rows"][0]["new_grade_status"] == "absent"
    assert summary["rows"][0]["new_assessments"] == []
    assert summary["new_execution_counts"] == {}


def test_viewless_source_intent_status_is_separately_labeled(tmp_path):
    case = make_case()
    store, collection = make_collection(tmp_path, [case])
    source = make_result(case).model_copy(
        update={
            "role": "source_intent",
            "view_key": None,
            "view_sha256": None,
            "view_variant_id": None,
            "view_origin": None,
            "payload": {"questions": []},
        }
    )
    store.put_result(source)
    summary = public_summary(store, collection)
    grade = summary["rows"][0]["new_assessments"][0]
    assert grade["scope"] == "source_only" and "view" not in grade
    assert summary["rows"][0]["new_grade_status"] == "absent"
