"""Deterministic planning, relevance, and deduplication for job searches."""

import re
from collections.abc import Sequence

from scout.models import Attempt, Page, Plan, Posting, Query, Scope

_TOKEN = re.compile(r"[^\W_]+[+#]*")
_PLACE_PHRASES = (
    (re.compile(r"\bnew\s+delhi\b", re.IGNORECASE), "delhi"),
    (re.compile(r"\bdelhi\s+ncr\b", re.IGNORECASE), "delhi"),
)
_PLACE_ALIASES = {
    "bangalore": "bengaluru",
    "gurugram": "gurgaon",
    "bombay": "mumbai",
    "madras": "chennai",
    "calcutta": "kolkata",
    "ny": "new york",
    "nyc": "new york",
    "ca": "california",
    "sf": "san francisco",
    "la": "los angeles",
    "wa": "washington",
    "dc": "washington",
    "ma": "massachusetts",
    "il": "illinois",
    "tx": "texas",
    "usa": "us",
}
_MODE_PATTERNS = {
    "remote": r"\b(?:remote|work from home)\b",
    "onsite": r"\b(?:on[ -]?site|in[ -]office|in[ -]person)\b",
    "hybrid": r"\bhybrid\b",
}
_LEVELS = {
    "junior": {"junior", "jr", "entry", "fresher", "freshers"},
    "senior": {"senior", "sr"},
    "lead": {"lead"},
    "principal": {"principal"},
    "mid": {"mid", "intermediate"},
    "intern": {"intern", "internship"},
}
_UNCONSTRAINED_SENIORITY = re.compile(
    r"^(?:any(?:\s+(?:seniority|level|experience|role))?|"
    r"all(?:\s+(?:levels|seniorities))?|no\s+preference|not\s+specified|"
    r"unspecified|none|n/?a)$",
    re.IGNORECASE,
)


def normalize_seniority(value: str | None) -> str | None:
    """Return None when a seniority value expresses no constraint."""
    if value is None:
        return None
    cleaned = " ".join(value.split())
    if not cleaned or _UNCONSTRAINED_SENIORITY.fullmatch(cleaned):
        return None
    return cleaned


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_TOKEN.findall(text.casefold()))


def make_plan(
    scope: Scope, target: int, round_index: int, *, aliases: Sequence[str] = ()
) -> Plan:
    if not scope.role or not scope.location or not scope.country:
        raise ValueError("Search planning requires a role and a supported location.")
    titles = []
    seen = set()
    for title in (scope.role, *aliases):
        key = _tokens(title)
        if key and key not in seen:
            seen.add(key)
            titles.append(title)
        if len(titles) == 3:
            break
    return Plan(
        titles=titles,
        location=scope.location,
        country=scope.country,
        days=(30, 60, 90)[round_index],
        target=target,
    )


def allowed_query(query: Query, plan: Plan, history: Sequence[Attempt]) -> bool:
    prior = [item.query for item in history]
    return (
        query.title in plan.titles
        and (query.location, query.country, query.days)
        == (plan.location, plan.country, plan.days)
        and query not in prior
        and (
            query.page == 1
            or query.model_copy(update={"page": query.page - 1}) in prior
        )
    )


def _place_tokens(text: str) -> set[str]:
    normalized = text
    for pattern, replacement in _PLACE_PHRASES:
        normalized = pattern.sub(replacement, normalized)
    expanded = " ".join(_PLACE_ALIASES.get(word, word) for word in _tokens(normalized))
    return set(_tokens(expanded))


def _matches_market(posting: Posting, scope: Scope, aliases: Sequence[str]) -> bool:
    title = set(_tokens(posting.title))
    if not any(
        words and words <= title
        for candidate in (scope.role or "", *aliases)
        if (words := set(_tokens(candidate)))
    ):
        return False
    wanted = _place_tokens(scope.location or "")
    place = _place_tokens(posting.place)
    if scope.country == "us":
        place.update(("us", "united", "states"))
    elif scope.country == "in":
        place.add("india")
    return bool(wanted) and wanted <= place


def _matches_constraints(posting: Posting, scope: Scope) -> bool:
    if scope.mode:
        text = f"{posting.title} {posting.snippet}".casefold()
        modes = {
            mode for mode, pattern in _MODE_PATTERNS.items() if re.search(pattern, text)
        }
        if re.search(r"\b(?:no|not) (?:fully )?remote\b", text):
            modes.discard("remote")
        if modes != {scope.mode}:
            return False
    if (seniority := normalize_seniority(scope.seniority)) is not None:
        wanted = set(_tokens(seniority))
        title = set(_tokens(posting.title))
        requested_levels = [markers for markers in _LEVELS.values() if wanted & markers]
        posted_levels = [markers for markers in _LEVELS.values() if title & markers]
        if requested_levels:
            return posted_levels == requested_levels
        return bool(wanted) and wanted <= title
    return True


def excluded_by_constraints(page: Page, scope: Scope, aliases: Sequence[str]) -> int:
    return sum(
        _matches_market(posting, scope, aliases)
        and not _matches_constraints(posting, scope)
        for posting in page.items
    )


def _fingerprint(posting: Posting) -> tuple[tuple[str, ...], ...] | None:
    employer = _tokens(posting.employer or "")
    if not employer:
        return None
    return employer, _tokens(posting.title), _tokens(posting.place)


def collect(
    existing: list[Posting], page: Page, scope: Scope, *, aliases: Sequence[str] = ()
) -> list[Posting]:
    collected = list(existing)
    ids = {posting.id for posting in existing}
    fingerprints = {_fingerprint(posting) for posting in existing}
    for posting in page.items:
        if posting.id in ids:
            continue
        if not _matches_market(posting, scope, aliases) or not _matches_constraints(
            posting, scope
        ):
            continue
        ids.add(posting.id)
        fingerprint = _fingerprint(posting)
        if fingerprint is not None and fingerprint in fingerprints:
            continue
        fingerprints.add(fingerprint)
        collected.append(posting)
    return collected
