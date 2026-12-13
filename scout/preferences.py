"""Opt-in currency memory, isolated from run checkpoints."""

import re
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID
from weakref import WeakValueDictionary

from langgraph.store.base import BaseStore

from scout.models import QA

KEY = "currency"
ASSUMPTION_PREFIX = "Applied saved currency preference"
_CODES = "USD INR EUR GBP CAD AUD NZD JPY CNY CHF SGD HKD AED SAR BRL MXN ZAR SEK NOK DKK PLN KRW ILS"
_NAMES = {
    "us dollars": "USD",
    "american dollars": "USD",
    "indian rupees": "INR",
    "₹": "INR",
    "euros": "EUR",
    "€": "EUR",
    "pounds sterling": "GBP",
    "british pounds": "GBP",
    "£": "GBP",
    "canadian dollars": "CAD",
    "australian dollars": "AUD",
    "japanese yen": "JPY",
}


def supplied_currency(
    text: str, qa: list[QA], model_currency: str | None
) -> str | None:
    values = {code.casefold(): code for code in _CODES.split()} | _NAMES
    if model_currency and re.fullmatch(r"[A-Z]{3}", model_currency):
        values[model_currency.casefold()] = model_currency
    pattern = re.compile(
        r"[₹€£]|(?<!\w)(?:" + "|".join(map(re.escape, values)) + r")(?!\w)",
        re.IGNORECASE,
    )
    currency = None
    for message in (text, *(pair.answer for pair in qa)):
        for match in pattern.finditer(message):
            label = match.group().casefold()
            before = message[: match.start()].strip().casefold()
            after = message[match.end() :].strip().casefold()
            explicit_context = re.search(
                r"\b(?:currency|pay|salary)(?:\s+(?:in|is))?\s*[:=]?\s*$", before
            )
            trailing = not after.strip(" .,!?") or after.strip(" .,!?") == "please"
            separate = not before or bool(re.search(r"(?:[,;]|\bin|\buse)\s*$", before))
            if label in _NAMES or explicit_context or (trailing and separate):
                currency = values[label]
    return currency


def profile_hash(token: str | None) -> str:
    try:
        parsed = UUID(token or "")
    except ValueError:
        raise ValueError("A valid profile token is required.") from None
    if parsed.version != 4 or str(parsed) != token:
        raise ValueError("A valid profile token is required.")
    return sha256(str(parsed).encode()).hexdigest()


@dataclass
class Profile:
    digest: str
    revoked: bool = False

    @property
    def namespace(self) -> tuple[str, str]:
        return ("preferences", self.digest)

    def read(self, store: BaseStore) -> str | None:
        if self.revoked:
            return None
        item = store.get(self.namespace, KEY)
        return item.value[KEY] if item is not None else None

    def save(self, store: BaseStore, currency: str) -> None:
        if not self.revoked:
            store.put(self.namespace, KEY, {KEY: currency})


current_profile: ContextVar[Profile | None] = ContextVar("scout_profile", default=None)


class Profiles:
    """Track active handles so a clear can revoke any pending writes."""

    def __init__(self, store: BaseStore) -> None:
        self.store = store
        self.active: WeakValueDictionary[str, Profile] = WeakValueDictionary()

    def open(self, digest: str) -> Profile:
        existing = self.active.get(digest)
        if existing is not None:
            return existing
        profile = Profile(digest)
        self.active[digest] = profile
        return profile

    def clear(self, digest: str) -> None:
        profile = self.active.pop(digest, None)
        if profile is not None:
            profile.revoked = True
        self.store.delete(("preferences", digest), KEY)
