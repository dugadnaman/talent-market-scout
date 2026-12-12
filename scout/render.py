"""Render the validated brief as Markdown."""

import re
from collections import Counter
from html import escape

from scout.brief import SOURCE_URL
from scout.report import Brief

_MARKDOWN = re.compile(r"([\\`*_\[\]{}|~])")


def _text(value: str) -> str:
    one_line = " ".join(value.split())
    escaped = escape(one_line, quote=False).replace(":", "&#58;").replace("@", "&#64;")
    escaped = re.sub(r"(?i)\bwww\.", "www&#46;", escaped)
    return _MARKDOWN.sub(r"\\\1", escaped)


def _bullets(values: list[str], fallback: str) -> list[str]:
    return [f"- {_text(value)}" for value in values] or [f"- {fallback}"]


def markdown(brief: Brief) -> str:
    notes, stats, recommendation = brief.notes, brief.stats, brief.recommendations
    role = _text(notes.scope.role or "Role unavailable")
    location = _text(notes.scope.location or "Location unavailable")
    band = recommendation.annual_band
    band_text = (
        f"{_text(stats.currency)} {_text(band[0])} to {_text(band[1])} per year"
        if band is not None
        else "Unavailable"
    )
    skills = ", ".join(_text(skill) for skill in recommendation.skills) or "Unavailable"
    lines = [
        f"# Talent market brief for {role} in {location}",
        "",
        _text(brief.summary),
        "",
        "## Hiring outlook",
        "",
        f"**{brief.outlook.label}** · {_text(brief.outlook.reason)}",
        "",
        "## Insights",
        "",
        *(
            f"- {_text(item.text)} **{item.confidence}** · {item.count} supporting postings · "
            f"metric {_text(item.metric_key)}"
            for item in brief.insights
        ),
        "",
        "## Recommendations",
        "",
        f"- Suggested title · {_text(recommendation.title)}",
        f"- Annual pay band · {band_text}",
        f"- Skills to lead with · {skills}",
    ]
    if recommendation.caveat:
        lines.append(f"- {_text(recommendation.caveat)}")
    lines.extend(
        [
            "",
            "## Run notes",
            "",
            f"- As of {_text(notes.as_of.isoformat())}",
            f"- Fetched {notes.fetched}. Matched {notes.matched}. Analysed {notes.analysed}.",
            f"- Comparable salaries {stats.comparable_count}. Confirmed pay disclosures {stats.disclosure_count}.",
            f"- Source [The Adzuna API]({SOURCE_URL})",
            "",
            "### Warnings",
            "",
            *_bullets(notes.warnings, "None recorded."),
            "",
            "### Assumptions",
            "",
            *_bullets(notes.assumptions, "None recorded."),
            "",
            "### Clarifying questions and answers",
            "",
        ]
    )
    for pair in notes.qa:
        lines.append(f"- **Question** · {_text(pair.question)}")
        lines.append(f"  - **Answer** · {_text(pair.answer)}")
    if not notes.qa:
        lines.append("- None asked.")
    lines.extend(["", "### Search plans", ""])
    for plan in notes.plans:
        titles = ", ".join(_text(title) for title in plan.titles)
        lines.append(
            f"- {titles} · {_text(plan.location)} ({plan.country.upper()}) · "
            f"{plan.days} days · target {plan.target}"
        )
    lines.extend(["", "### Search attempts", ""])
    for attempt in notes.attempts:
        query = attempt.query
        line = (
            f"- {_text(query.title)} · {_text(query.location)} ({query.country.upper()}) · "
            f"{query.days} days · page {query.page} · received {attempt.received} · added {attempt.added}"
        )
        lines.append(f"{line} · {_text(attempt.error)}" if attempt.error else line)
    if not notes.attempts:
        lines.append("- None recorded.")

    exclusions = Counter(
        row.pay_exclusion for row in stats.evidence if row.pay_exclusion
    )
    lines.extend(["", "### Salary exclusions", ""])
    lines.extend(
        f"- {_text(reason.replace('_', ' '))} · {count}"
        for reason, count in sorted(exclusions.items())
    )
    if not exclusions:
        lines.append("- None recorded.")
    lines.extend(
        [
            "",
            "## Metric evidence",
            "",
            "| Metric | Value | Eligible postings | Supporting posting IDs |",
            "| --- | --- | ---: | --- |",
        ]
    )
    for metric in stats.metrics:
        ids = ", ".join(_text(identifier) for identifier in metric.ids) or "None"
        value = _text(metric.value) if metric.value is not None else "Unavailable"
        lines.append(
            f"| {_text(metric.key)} | {value} | {metric.denominator} | {ids} |"
        )
    return "\n".join(lines) + "\n"
