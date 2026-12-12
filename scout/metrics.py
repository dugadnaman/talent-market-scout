"""Reproducible market statistics from postings and successful extractions."""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from scout.models import Posting
from scout.report import BatchResult, Confidence, Metric, Observation, Stats

_ANNUAL_FACTORS = {"hour": 2080, "week": 52, "month": 12, "year": 1}
_SKILL_ALIASES = {
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "aws": "AWS",
    "amazon web services": "AWS",
    "c++": "C++",
    "c#": "C#",
    ".net": ".NET",
}


def _confidence(support: int, usable: int, matched: int, partial: bool) -> Confidence:
    if support >= 30 and usable * 100 >= matched * 80 and not partial:
        return "High"
    if support >= 10 and usable * 100 >= matched * 50:
        return "Medium"
    return "Low"


def _positive(amount: Decimal | None) -> bool:
    return amount is not None and amount.is_finite() and amount > 0


def _salary(post: Posting, currency: str) -> tuple[Decimal | None, str | None, bool]:
    """Return annual midpoint, exclusion reason, and explicit disclosure flag."""
    if post.low is None and post.high is None:
        return None, "missing_amount", False
    if post.predicted is not False:
        reason = "predicted" if post.predicted else "prediction_unknown"
        return None, reason, False
    disclosed = _positive(post.low) or _positive(post.high)
    if not disclosed:
        return None, "nonpositive_amount", False
    if post.low is None or post.high is None:
        return None, "one_sided_bound", True
    if not _positive(post.low) or not _positive(post.high):
        return None, "invalid_bounds", True
    if post.low > post.high:
        return None, "reversed_bounds", True
    if not post.currency or not post.currency.strip():
        return None, "currency_unknown", True
    if post.currency.strip().upper() != currency:
        return None, "currency_mismatch", True
    if post.period not in _ANNUAL_FACTORS:
        return None, "period_unknown", True
    midpoint = (post.low + post.high) / 2 * _ANNUAL_FACTORS[post.period]
    return midpoint, None, True


def _age(created: datetime | None, as_of: datetime) -> int | None:
    if created is None or created.utcoffset() is None or created > as_of:
        return None
    return (as_of.astimezone(UTC).date() - created.astimezone(UTC).date()).days


def _extractions(
    results: Mapping[int, BatchResult], post_ids: set[str]
) -> dict[str, list[str]]:
    by_id: dict[str, list[str]] = {}
    for index, result in results.items():
        if index != result.index:
            raise ValueError("Batch result key must match its index.")
        if result.error is not None:
            continue
        for row in result.rows:
            if row.id in by_id or row.id not in post_ids:
                raise ValueError(
                    "Successful extractions must have unique, matched posting IDs."
                )
            by_id[row.id] = row.skills
    return by_id


def _employer_key(name: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", name.casefold()))


def _ranked(
    values: Iterable[tuple[str, str]], normalize: Callable[[str], str], limit: int
) -> list[tuple[str, list[str]]]:
    groups: dict[str, set[str]] = defaultdict(set)
    names: dict[str, str] = {}
    for name, posting_id in values:
        key = normalize(name)
        if key:
            groups[key].add(posting_id)
            names.setdefault(key, name)
    return sorted(
        ((names[key], sorted(ids)) for key, ids in groups.items()),
        key=lambda group: (-len(group[1]), group[0].casefold()),
    )[:limit]


def _skills(labels: Sequence[str]) -> list[str]:
    unique: dict[str, str] = {}
    for label in sorted(labels, key=lambda label: (label.casefold(), label)):
        name = " ".join(label.split())
        canonical = _SKILL_ALIASES.get(name.casefold(), name)
        unique.setdefault(canonical.casefold(), canonical)
    return sorted(unique.values(), key=str.casefold)


def _percentile(values: list[Decimal], fraction: str) -> str:
    position = (len(values) - 1) * Decimal(fraction)
    index = int(position)
    next_index = min(index + 1, len(values) - 1)
    value = values[index] + (values[next_index] - values[index]) * (position - index)
    return format(value.to_integral_value(rounding=ROUND_HALF_UP), "f")


def aggregate(
    posts: Sequence[Posting],
    results: Mapping[int, BatchResult],
    as_of: datetime,
    currency: str,
    *,
    partial: bool = False,
) -> Stats:
    """Aggregate posting-level evidence. Disclosure uses percentage points."""
    if as_of.utcoffset() is None:
        raise ValueError("as_of must have a timezone.")
    post_ids = {post.id for post in posts}
    if len(post_ids) != len(posts):
        raise ValueError("Aggregate requires deduplicated posting IDs.")

    currency = currency.strip().upper()
    extractions = _extractions(results, post_ids)
    evidence = []
    disclosed_ids = []
    for post in sorted(posts, key=lambda post: post.id):
        annual_mid, reason, disclosed = _salary(post, currency)
        if disclosed:
            disclosed_ids.append(post.id)
        has_text = bool(post.snippet.strip())
        skills = None
        if post.id in extractions:
            skills = _skills(extractions[post.id]) if has_text else []
        employer = " ".join((post.employer or "").split())
        evidence.append(
            Observation(
                id=post.id,
                url=post.url,
                employer=employer if _employer_key(employer) else None,
                age_days=_age(post.created, as_of),
                annual_mid=annual_mid,
                pay_exclusion=reason,
                skills=skills,
                has_text=has_text,
            )
        )

    matched = len(evidence)
    analysed = len(extractions)
    partial = (
        partial
        or analysed < matched
        or any(result.error is not None for result in results.values())
    )
    metrics = []

    def add(
        key: str, value: str | None, ids: list[str], denominator: int, usable: int
    ) -> None:
        metrics.append(
            Metric(
                key=key,
                value=value,
                ids=ids,
                denominator=denominator,
                confidence=_confidence(len(ids), usable, matched, partial),
            )
        )

    add("volume", str(matched), sorted(post_ids), matched, matched)
    dated = [row for row in evidence if row.age_days is not None]
    for days in (7, 14, 30):
        recent = [
            row.id for row in dated if row.age_days is not None and row.age_days < days
        ]
        add(
            f"recent_{days}",
            str(len(recent)) if dated else None,
            recent,
            len(dated),
            len(dated),
        )

    named = [(row.employer, row.id) for row in evidence if row.employer is not None]
    for name, ids in _ranked(named, _employer_key, 5):
        add(f"employer/{name}", str(len(ids)), ids, len(named), len(named))

    disclosure = (
        format(
            (Decimal(len(disclosed_ids)) * 100 / matched).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_UP
            ),
            "f",
        )
        if matched
        else None
    )
    add("disclosure", disclosure, disclosed_ids, matched, matched)
    salary_ids = [row.id for row in evidence if row.annual_mid is not None]
    mids = sorted(row.annual_mid for row in evidence if row.annual_mid is not None)
    for key, percentile, minimum in (
        ("median", "0.5", 1),
        ("q1", "0.25", 3),
        ("q3", "0.75", 3),
    ):
        value = _percentile(mids, percentile) if len(mids) >= minimum else None
        add(key, value, salary_ids if value is not None else [], matched, len(mids))

    skill_rows = [row for row in evidence if row.has_text and row.skills is not None]
    labels = ((skill, row.id) for row in skill_rows for skill in row.skills or [])
    for name, ids in _ranked(labels, str.casefold, 10):
        add(f"skill/{name}", str(len(ids)), ids, len(skill_rows), len(skill_rows))

    return Stats(
        matched=matched,
        analysed=analysed,
        disclosure_count=len(disclosed_ids),
        comparable_count=len(mids),
        currency=currency,
        metrics=metrics,
        evidence=evidence,
    )
