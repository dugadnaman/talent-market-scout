"""Compose a market brief using validated metrics and bounded model choices."""

from scout.metrics import _employer_key
from scout.models import Plan
from scout.report import (
    Brief,
    Draft,
    Insight,
    Metric,
    Notes,
    Outlook,
    Recommendation,
    Stats,
)

SOURCE_URL = "https://www.adzuna.co.uk/"
_ASSUMPTIONS = (
    "Adzuna coverage and search ranking limit the sample. Counts describe unique matched ads.",
    "Job descriptions may be truncated. Skill frequencies use successfully analysed snippets with text.",
    "Comparable pay uses annualized salary midpoints and excludes predicted estimates and unverified units.",
    "Adzuna search salary bounds without explicit period or currency fields use annual local currency (USD or INR).",
    "Annualization assumes 2,080 hours, 52 weeks, and 12 months per year. No exchange rates are applied.",
    "Confidence reflects sample size and evidence coverage.",
)


def _ranked_skills(stats: Stats) -> list[str]:
    return [
        metric.key
        for metric in stats.metrics
        if metric.key.startswith("skill/") and metric.ids
    ][:10]


def validate_draft(stats: Stats, plan: Plan, draft: Draft) -> Draft:
    available = {metric.key for metric in stats.metrics if metric.value is not None}
    ranked_skills = _ranked_skills(stats)
    if draft.focus_key not in available or not 0 <= draft.title_index < len(
        plan.titles
    ):
        raise ValueError(
            "Draft focus and title must exist in the metrics and approved plan."
        )
    if len(draft.skill_keys) != len(set(draft.skill_keys)) or not set(
        draft.skill_keys
    ) <= set(ranked_skills):
        raise ValueError("Draft skills must be distinct keys from the ranked skills.")
    return draft


def _outlook(stats: Stats, partial: bool) -> Outlook:
    dated = [row for row in stats.evidence if row.age_days is not None]
    recent = [row for row in dated if row.age_days is not None and row.age_days < 14]
    employers = {_employer_key(row.employer) for row in recent if row.employer}
    coverage = (
        f"{len(recent)} postings dated within 14 days, from {len(dated)} dated postings"
    )
    if len(recent) >= 25 and len(employers) >= 10:
        return Outlook(
            label="Hard to fill",
            reason=f"{coverage}, with {len(employers)} distinct named employers in that window. Candidate supply is unobserved.",
        )
    if (
        len(dated) >= 30
        and len(dated) * 100 >= stats.matched * 80
        and len(recent) <= 5
        and not partial
    ):
        return Outlook(
            label="Favourable",
            reason=f"{coverage}, indicating low recent activity in the sample. Candidate supply is unobserved.",
        )
    provisional = (
        "Provisional due to limited coverage. "
        if partial or len(dated) < stats.matched
        else ""
    )
    return Outlook(
        label="Competitive",
        reason=f"{provisional}{coverage.capitalize()}. Candidate supply is unobserved.",
    )


def _insight(metric: Metric, currency: str) -> Insight:
    count = len(metric.ids)
    if metric.key == "volume":
        text = f"The search found {count} unique relevant postings."
    elif metric.key == "disclosure":
        text = (
            f"{count} of {metric.denominator} postings disclosed pay ({metric.value}%)."
        )
    elif metric.key in {"q1", "median", "q3"}:
        label = {"q1": "First quartile", "median": "Median", "q3": "Third quartile"}[
            metric.key
        ]
        text = (
            f"{label} annual pay was {currency} {metric.value} across {count} comparable postings."
            if metric.value is not None
            else f"{label} annual pay is unavailable for this sample."
        )
    elif metric.key.startswith("recent_"):
        days = metric.key.removeprefix("recent_")
        text = (
            f"{count} of {metric.denominator} dated postings were published in the last {days} days."
            if metric.value is not None
            else "Posting dates are unavailable for this sample."
        )
    elif metric.key.startswith("employer/"):
        text = f"{metric.key.partition('/')[2]} appeared in {count} of {metric.denominator} postings with a named employer."
    elif metric.key.startswith("skill/"):
        text = f"{metric.key.partition('/')[2]} appeared in {count} of {metric.denominator} successfully analysed snippets with text."
    else:
        text = "No ranked skills are available from the analysed snippets."
    return Insight(
        text=text, metric_key=metric.key, count=count, confidence=metric.confidence
    )


def compose(
    stats: Stats, draft: Draft | None, notes: Notes, *, partial: bool = False
) -> Brief:
    if not stats.matched or not stats.analysed:
        raise ValueError(
            "A brief requires matched postings and at least one successful analysis."
        )
    plan = notes.plans[-1]
    partial = (
        partial
        or stats.analysed < stats.matched
        or stats.matched < min(30, plan.target)
        or any(attempt.error is not None for attempt in notes.attempts)
    )
    skills = _ranked_skills(stats)
    fallback = Draft(focus_key="volume", title_index=0, skill_keys=skills[:3])
    try:
        selected = validate_draft(stats, plan, draft) if draft is not None else fallback
    except ValueError:
        selected = fallback

    # Posting links are supplied by the provider. Keep IDs as the public evidence reference.
    metrics = [
        metric.model_copy(update={"confidence": "Medium"})
        if partial and metric.confidence == "High"
        else metric
        for metric in stats.metrics
    ]
    if not skills:
        metrics.append(
            Metric(
                key="skills_unavailable",
                value=None,
                ids=[],
                denominator=sum(
                    row.has_text and row.skills is not None for row in stats.evidence
                ),
                confidence="Low",
            )
        )
    public_stats = stats.model_copy(
        update={
            "metrics": metrics,
            "evidence": [
                row.model_copy(update={"url": None}) for row in stats.evidence
            ],
        }
    )
    by_key = {metric.key: metric for metric in metrics}
    keys = dict.fromkeys(
        (
            "volume",
            "median",
            skills[0] if skills else "skills_unavailable",
            "disclosure",
            "recent_14",
            selected.focus_key,
        )
    )
    q1, q3 = by_key["q1"].value, by_key["q3"].value
    annual_band = (q1, q3) if q1 is not None and q3 is not None else None
    caveat = (
        "The band represents the middle half of comparable advertised annual pay."
        if annual_band
        else "An annual pay band requires at least three comparable postings."
    )
    recommendations = Recommendation(
        title=plan.titles[selected.title_index],
        annual_band=annual_band,
        skills=[key.partition("/")[2] for key in skills if key in selected.skill_keys],
        caveat=caveat,
    )
    median = by_key["median"].value
    pay_summary = (
        f"Median annual pay was {stats.currency} {median} across {stats.comparable_count} comparable postings."
        if median is not None
        else "Comparable advertised pay was unavailable."
    )
    note_updates = {
        "source_url": SOURCE_URL,
        "assumptions": list(dict.fromkeys([*notes.assumptions, *_ASSUMPTIONS])),
        "warnings": list(
            dict.fromkeys(
                [
                    *(["This brief is based on a partial run."] if partial else []),
                    *notes.warnings,
                ]
            )
        ),
    }
    return Brief(
        summary=f"The search matched {stats.matched} unique relevant postings in the requested market. {pay_summary}",
        insights=[_insight(by_key[key], stats.currency) for key in keys],
        recommendations=recommendations,
        outlook=_outlook(stats, partial),
        notes=notes.model_copy(update=note_updates),
        stats=public_stats,
    )
