from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from scout.brief import compose, validate_draft
from scout.metrics import aggregate
from scout.models import QA, Attempt, Plan, Posting, Query, Scope
from scout.render import markdown
from scout.report import BatchResult, Brief, Draft, Extraction, Notes

AS_OF = datetime(2026, 12, 12, 18, tzinfo=UTC)
PLAN = Plan(
    titles=["Data Analyst", "Analytics Analyst"],
    location="Chicago",
    country="us",
    days=30,
    target=30,
)


def _stats(count, *, recent=0, dated=None, employers=10, pay=False, skills=()):
    dated = count if dated is None else dated
    posts = [
        Posting(
            id=f"ad-{i:02d}",
            title="Data Analyst",
            place="Chicago",
            created=AS_OF - timedelta(days=2 if i < recent else 15)
            if i < dated
            else None,
            employer=f"Employer {i % employers}" if employers else None,
            url="https://unverified.example/job",
            snippet="PostgreSQL, JavaScript, AWS, and SQL",
            low=[40, 60, 80, 100][i % 4] if pay else None,
            high=[40, 60, 80, 100][i % 4] if pay else None,
            period="year" if pay else None,
            currency="USD" if pay else None,
            predicted=False if pay else None,
        )
        for i in range(count)
    ]
    batch = BatchResult(
        index=0, rows=[Extraction(id=post.id, skills=list(skills)) for post in posts]
    )
    return aggregate(posts, {0: batch}, AS_OF, "USD")


def _notes(stats, *, plan=PLAN, **overrides):
    return Notes.model_validate(
        {
            "as_of": AS_OF,
            "scope": Scope(
                role=plan.titles[0], location=plan.location, country=plan.country
            ),
            "qa": [],
            "plans": [plan],
            "attempts": [
                Attempt(
                    query=Query(
                        title=plan.titles[0],
                        location=plan.location,
                        country=plan.country,
                        days=plan.days,
                        page=1,
                    ),
                    received=stats.matched,
                    added=stats.matched,
                )
            ],
            "fetched": stats.matched,
            "matched": stats.matched,
            "analysed": stats.analysed,
            "warnings": [],
            "assumptions": [],
        }
        | overrides
    )


def test_valid_draft_round_trips_to_json_and_same_markdown():
    stats = _stats(4, recent=3, pay=True, skills=("Postgres", "JS"))
    notes = _notes(stats, qa=[QA(question="Which city?", answer="Chicago")])
    brief = compose(
        stats,
        Draft(focus_key="q1", title_index=1, skill_keys=["skill/PostgreSQL"]),
        notes,
    )
    assert brief.summary.count(".") == 2
    assert brief.recommendations.title == "Analytics Analyst"
    assert brief.recommendations.annual_band == ("55", "85")
    assert brief.recommendations.skills == ["PostgreSQL"]
    assert "Candidate supply is unobserved." in brief.outlook.reason
    assert brief.outlook.label == "Competitive"
    serialized = brief.model_dump_json()
    assert "unverified.example" not in serialized
    reloaded = Brief.model_validate_json(serialized)
    text = markdown(brief)
    assert markdown(reloaded) == text
    assert "USD 55 to 85 per year" in text
    assert "Median annual pay was USD 70" in text
    assert "Which city?" in text and "**Answer** · Chicago" in text
    assert "[The Adzuna API](https://www.adzuna.co.uk/)" in text
    assert "30 days · page 1 · received 4 · added 4" in text
    for insight in brief.insights:
        metric = next(
            metric for metric in brief.stats.metrics if metric.key == insight.metric_key
        )
        assert insight.count == len(metric.ids)
        assert insight.confidence == metric.confidence
        assert set(metric.ids) <= {row.id for row in brief.stats.evidence}


@pytest.mark.parametrize(
    ("focus", "index", "skills"),
    [
        ("imaginary", 1, ["skill/AWS"]),
        ("median", 1, ["skill/AWS"]),
        ("volume", 2, ["skill/AWS"]),
        ("volume", 1, ["skill/Unobserved"]),
        ("volume", 1, ["skill/AWS", "skill/AWS"]),
    ],
)
def test_invalid_draft_falls_back_to_first_title_and_top_three_skills(
    focus, index, skills
):
    stats = _stats(4, skills=("Postgres", "AWS", "JavaScript", "SQL"))
    draft = Draft(focus_key=focus, title_index=index, skill_keys=skills)
    with pytest.raises(ValueError, match="Draft"):
        validate_draft(stats, PLAN, draft)
    result = compose(stats, draft, _notes(stats))
    assert result.recommendations.title == "Data Analyst"
    assert result.recommendations.skills == ["AWS", "JavaScript", "PostgreSQL"]
    assert result.insights[0].metric_key == "volume"


def test_unavailable_dimensions_have_zero_support_and_no_annual_band():
    stats = _stats(2)
    brief = compose(stats, None, _notes(stats))
    lines = {item.metric_key: item for item in brief.insights}
    for key in ("median", "skills_unavailable"):
        assert lines[key].confidence == "Low"
        assert lines[key].count == 0
    assert brief.recommendations.annual_band is None
    assert brief.recommendations.skills == []
    output = markdown(brief)
    assert "Annual pay band · Unavailable" in output
    assert "missing amount · 2" in output
    assert "This brief is based on a partial run." in output


@pytest.mark.parametrize(
    ("recent", "count", "dated", "employers", "partial", "expected"),
    [
        (25, 30, 30, 10, False, "Hard to fill"),
        (24, 30, 30, 10, False, "Competitive"),
        (25, 30, 30, 9, False, "Competitive"),
        (5, 30, 30, 10, False, "Favourable"),
        (6, 30, 30, 10, False, "Competitive"),
        (5, 30, 29, 10, False, "Competitive"),
        (5, 40, 31, 10, False, "Competitive"),
        (5, 40, 32, 10, False, "Favourable"),
        (5, 30, 30, 10, True, "Competitive"),
    ],
)
def test_outlook_boundaries(recent, count, dated, employers, partial, expected):
    stats = _stats(count, recent=recent, dated=dated, employers=employers)
    brief = compose(stats, None, _notes(stats), partial=partial)
    assert brief.outlook.label == expected
    assert f"{recent} postings dated within 14 days" in brief.outlook.reason
    assert "\n" not in brief.outlook.reason
    if partial:
        assert "Provisional" in brief.outlook.reason
        assert all(metric.confidence != "High" for metric in brief.stats.metrics)


def test_renderer_escapes_user_text_html_links_pipes_and_backticks():
    stats = _stats(1)
    plan = PLAN.model_copy(update={"titles": ["Role | <em> `sample`"]})
    notes = _notes(
        stats,
        plan=plan,
        qa=[
            QA(
                question="[Review](https://unverified.example)",
                answer="One\n## injected",
            )
        ],
        warnings=["<script>evil</script>"],
        source_url="https://unverified.example",
    )
    output = markdown(compose(stats, None, notes))
    assert "<script>" not in output
    assert "&lt;script&gt;evil&lt;/script&gt;" in output
    assert "Role \\| &lt;em&gt; \\`sample\\`" in output
    assert "\n## injected" not in output
    assert "https://unverified.example" not in output
    assert "[The Adzuna API](https://www.adzuna.co.uk/)" in output


def test_rejects_unanalysed_stats_and_forged_insight_counts():
    empty = _stats(0)
    with pytest.raises(ValueError, match="successful analysis"):
        compose(empty, None, _notes(empty))
    stats = _stats(4)
    brief = compose(stats, None, _notes(stats))
    payload = brief.model_dump()
    payload["insights"][0]["count"] = 6000
    with pytest.raises(ValidationError, match="metric's evidence"):
        Brief.model_validate(payload)
