"""Validate the paired clear and ambiguous market brief exports."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from scout.brief import SOURCE_URL
from scout.config import load_settings
from scout.render import markdown
from scout.report import Brief


class SampleError(ValueError):
    """A sample validation error safe for console output."""


def _validate_counts(brief: Brief) -> None:
    stats, notes = brief.stats, brief.notes
    attempts = notes.attempts
    if (
        not 0 < stats.analysed <= stats.matched <= notes.fetched
        or not any(attempt.error is None and attempt.added > 0 for attempt in attempts)
        or sum(attempt.received for attempt in attempts) != notes.fetched
        or sum(attempt.added for attempt in attempts) != stats.matched
        or any(attempt.added > attempt.received for attempt in attempts)
    ):
        raise SampleError("run counts must reconcile with successful fetch attempts")

    metrics = {metric.key: metric for metric in stats.metrics}
    volume, disclosure, median = (
        metrics.get(key) for key in ("volume", "disclosure", "median")
    )
    ids = {row.id for row in stats.evidence}
    paid = {row.id for row in stats.evidence if row.annual_mid is not None}
    if (
        volume is None
        or set(volume.ids) != ids
        or volume.value != str(stats.matched)
        or disclosure is None
        or len(disclosure.ids) != stats.disclosure_count
        or median is None
        or set(median.ids) != paid
        or len(paid) != stats.comparable_count
        or sum(row.skills is not None for row in stats.evidence) != stats.analysed
    ):
        raise SampleError("headline metrics must reconcile with posting-level evidence")


def validate_sample(
    directory: Path, *, ambiguous: bool, secrets: Sequence[str] = ()
) -> Brief:
    try:
        encoded = (directory / "brief.json").read_text(encoding="utf-8")
        rendered = (directory / "brief.md").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise SampleError("both UTF-8 brief.json and brief.md are required") from None
    if any(secret and (secret in encoded or secret in rendered) for secret in secrets):
        raise SampleError("export contains a configured credential")
    try:
        brief = Brief.model_validate_json(encoded)
    except ValidationError:
        raise SampleError("JSON does not match the brief schema") from None
    if bool(brief.notes.qa) != ambiguous:
        raise SampleError("clarification history does not match the sample path")
    if brief.notes.source_url != SOURCE_URL or any(
        row.url is not None for row in brief.stats.evidence
    ):
        raise SampleError("export must link only to the approved Adzuna source")
    _validate_counts(brief)
    if rendered != markdown(brief):
        raise SampleError("Markdown does not match the JSON brief")
    return brief


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate both Talent Market Scout samples."
    )
    parser.add_argument(
        "directory", type=Path, help="Directory containing clear/ and ambiguous/"
    )
    args = parser.parse_args(argv)
    settings = load_settings()
    secrets = [
        value.get_secret_value()
        for value in (
            settings.gemini_api_key,
            settings.adzuna_app_id,
            settings.adzuna_app_key,
            settings.demo_code,
        )
        if value is not None
    ]
    failed = False
    for name in ("clear", "ambiguous"):
        try:
            brief = validate_sample(
                args.directory / name, ambiguous=name == "ambiguous", secrets=secrets
            )
        except SampleError as exc:
            print(f"{name}: {exc}", file=sys.stderr)
            failed = True
        else:
            print(
                f"{name}: valid · {brief.stats.matched} matched · "
                f"{brief.stats.analysed} analysed · {len(brief.notes.qa)} clarification answers"
            )
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
