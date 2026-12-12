from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from scout.metrics import aggregate
from scout.models import Posting
from scout.report import BatchResult, Extraction, Metric, Stats

AS_OF = datetime(2026, 12, 12, 18, tzinfo=UTC)


def _post(identifier, **overrides):
    return Posting.model_validate(
        {
            "id": str(identifier),
            "title": "Data Analyst",
            "place": "Chicago, IL",
            "snippet": "PostgreSQL and JavaScript",
        }
        | overrides
    )


def _paid(identifier, amount, **overrides):
    return _post(
        identifier,
        **(
            {
                "low": amount,
                "high": amount,
                "currency": "USD",
                "period": "year",
                "predicted": False,
            }
            | overrides
        ),
    )


def _batch(index, *ids, skills=()):
    return BatchResult(
        index=index,
        rows=[
            Extraction(id=str(identifier), skills=list(skills)) for identifier in ids
        ],
    )


def _metrics(stats):
    return {metric.key: metric for metric in stats.metrics}


def test_global_interpolation_and_stable_evidence_order():
    posts = [
        _paid(identifier, amount) for identifier, amount in enumerate([40, 60, 80, 100])
    ]
    batches = {0: _batch(0, 0, 1, 2), 1: _batch(1, 3)}
    first = aggregate(posts, batches, AS_OF, " usd ")
    shuffled = {
        index: batch.model_copy(update={"rows": list(reversed(batch.rows))})
        for index, batch in reversed(list(batches.items()))
    }
    assert first == aggregate(list(reversed(posts)), shuffled, AS_OF, "USD")
    metrics = _metrics(first)
    assert [metrics[key].value for key in ("q1", "median", "q3")] == ["55", "70", "85"]
    assert metrics["median"].ids == ["0", "1", "2", "3"]
    assert metrics["disclosure"].value == "100.0"
    assert Stats.model_validate_json(first.model_dump_json()) == first


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (0, [None, None, None]),
        (1, [None, "40", None]),
        (2, [None, "50", None]),
        (3, ["50", "60", "70"]),
    ],
)
def test_salary_thresholds_support_counts_and_unavailable_values(size, expected):
    posts = [
        _paid(identifier, amount)
        for identifier, amount in enumerate([40, 60, 80][:size])
    ]
    metrics = _metrics(aggregate(posts, {0: _batch(0, *range(size))}, AS_OF, "USD"))
    trio = [metrics[key] for key in ("q1", "median", "q3")]
    assert [metric.value for metric in trio] == expected
    assert [len(metric.ids) for metric in trio] == [
        size if value is not None else 0 for value in expected
    ]
    assert all(metric.denominator == size for metric in trio)
    if not size:
        assert metrics["disclosure"].value is None


def test_annualization_and_half_up_without_rounding_midpoints():
    posts = [
        _paid("hour", 20, period="hour"),
        _paid("week", 800, period="week"),
        _paid("month", 1000, period="month"),
    ]
    stats = aggregate(posts, {}, AS_OF, "USD")
    assert {row.id: row.annual_mid for row in stats.evidence} == {
        "hour": Decimal(41600),
        "week": Decimal(41600),
        "month": Decimal(12000),
    }
    fractional = aggregate([_paid("half", "10.1", high="10.9")], {}, AS_OF, "USD")
    assert fractional.evidence[0].annual_mid == Decimal("10.5")
    assert _metrics(fractional)["median"].value == "11"
    assert fractional.evidence[0].model_dump(mode="json")["annual_mid"] == "10.5"


def test_disclosure_and_comparable_pay_are_distinct_and_traced():
    categories = [
        ("predicted", False, {"predicted": True}),
        ("prediction_unknown", False, {"predicted": None}),
        ("reversed_bounds", True, {"high": 39}),
        ("one_sided_bound", True, {"high": None}),
        ("currency_mismatch", True, {"currency": "INR"}),
        ("currency_unknown", True, {"currency": None}),
        ("period_unknown", True, {"period": None}),
        ("nonpositive_amount", False, {"low": 0, "high": -5}),
        ("missing_amount", False, {"low": None, "high": None}),
        ("invalid_bounds", True, {"low": -5}),
    ]
    posts = [_paid(key, 40, **overrides) for key, _, overrides in categories]
    stats = aggregate([*posts, _paid("valid", 40)], {}, AS_OF, "USD")
    by_id = {row.id: row for row in stats.evidence}
    for key, _, _ in categories:
        assert by_id[key].pay_exclusion == key
        assert by_id[key].annual_mid is None
    metrics = _metrics(stats)
    assert stats.disclosure_count == 7
    assert stats.comparable_count == 1
    assert metrics["disclosure"].value == "63.6"
    assert metrics["disclosure"].ids == sorted(
        ["valid", *(key for key, disclosed, _ in categories if disclosed)]
    )
    assert metrics["median"].ids == ["valid"]


def test_recency_uses_utc_dates_and_employers_are_normalized():
    dates = [0, 6, 7, 13, 14, 29, 30]
    employers = ["Acme, Inc.", "ACME INC", "Beta", "beta", "Zed", "Delta", None]
    posts = [
        _post(age, created=AS_OF - timedelta(days=age), employer=employer)
        for age, employer in zip(dates, employers, strict=True)
    ]
    posts += [
        _post("future", created=AS_OF + timedelta(seconds=1)),
        _post("unknown"),
        _post(
            "offset",
            created=datetime(2026, 12, 13, 0, tzinfo=timezone(timedelta(hours=9))),
        ),
    ]
    metrics = _metrics(aggregate(posts, {}, AS_OF, "USD"))
    assert [metrics[f"recent_{days}"].value for days in (7, 14, 30)] == ["3", "5", "7"]
    assert metrics["recent_7"].denominator == 8
    assert metrics["employer/Acme, Inc."].ids == ["0", "6"]
    assert [key for key in metrics if key.startswith("employer/")] == [
        "employer/Acme, Inc.",
        "employer/beta",
        "employer/Delta",
        "employer/Zed",
    ]


def test_skill_aliases_once_per_posting_and_missing_text_is_not_negative_evidence():
    posts = [_post(1), _post(2), _post(3, snippet=" "), _post(4)]
    batches = {
        0: _batch(
            0,
            1,
            skills=("Postgres", "PostgreSQL", "JS", "javascript", "C++", "C#", ".NET"),
        ),
        1: _batch(1, 2, skills=("postgres", "AWS", "Amazon Web Services")),
        2: _batch(2, 3, skills=("Postgres",)),
        3: BatchResult(index=3, rows=[], error="model_invalid"),
    }
    stats = aggregate(posts, batches, AS_OF, "USD")
    metrics = _metrics(stats)
    assert stats.analysed == 3
    assert [row.skills for row in stats.evidence[-2:]] == [[], None]
    assert metrics["skill/PostgreSQL"].ids == ["1", "2"]
    assert metrics["skill/PostgreSQL"].denominator == 2
    for skill, identifier in (
        ("JavaScript", "1"),
        ("AWS", "2"),
        ("C++", "1"),
        ("C#", "1"),
        (".NET", "1"),
    ):
        assert metrics[f"skill/{skill}"].ids == [identifier]
    for metric in stats.metrics:
        assert len(set(metric.ids)) == len(metric.ids) <= metric.denominator
        assert set(metric.ids) <= {row.id for row in stats.evidence}


@pytest.mark.parametrize(
    ("support", "count", "partial", "expected"),
    [
        (9, 9, False, "Low"),
        (10, 10, False, "Medium"),
        (29, 29, False, "Medium"),
        (30, 30, False, "High"),
        (30, 30, True, "Medium"),
        (32, 40, False, "High"),
        (31, 40, False, "Medium"),
        (20, 40, False, "Medium"),
        (19, 40, False, "Low"),
    ],
)
def test_confidence_support_and_coverage_boundaries(support, count, partial, expected):
    posts = [
        _post(identifier, created=AS_OF if identifier < support else None)
        for identifier in range(count)
    ]
    stats = aggregate(
        posts, {0: _batch(0, *range(count))}, AS_OF, "USD", partial=partial
    )
    assert _metrics(stats)["recent_7"].confidence == expected


def test_failed_batch_caps_high_confidence_even_with_thirty_known_dates():
    posts = [_post(identifier, created=AS_OF) for identifier in range(31)]
    batches = {
        0: _batch(0, *range(30)),
        1: BatchResult(index=1, rows=[], error="timeout"),
    }
    assert (
        _metrics(aggregate(posts, batches, AS_OF, "USD"))["recent_7"].confidence
        == "Medium"
    )


def test_duplicate_or_unknown_support_is_rejected():
    with pytest.raises(ValueError, match="deduplicated"):
        aggregate([_post(1), _post(1)], {}, AS_OF, "USD")
    with pytest.raises(ValueError, match="unique, matched"):
        aggregate([_post(1)], {0: _batch(0, 1), 1: _batch(1, 1)}, AS_OF, "USD")
    with pytest.raises(ValueError, match="unique, matched"):
        aggregate([_post(1)], {0: _batch(0, "unknown")}, AS_OF, "USD")
    with pytest.raises(ValidationError, match="Metric support"):
        Metric(key="volume", value="2", ids=["1", "1"], denominator=2, confidence="Low")
    with pytest.raises(ValidationError, match="Skill labels"):
        Extraction(id="1", skills=["<table>"])
