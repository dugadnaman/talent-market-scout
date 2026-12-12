"""Command-line entry point for Talent Market Scout."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from pydantic import ValidationError

from scout.config import Settings, load_settings
from scout.graph import APPROVAL_POLICY, PlanEdits, apply_plan_edits, build_graph
from scout.jobs import MAX_HTTP_ATTEMPTS, ProviderError
from scout.models import Plan, Request
from scout.render import markdown
from scout.runtime import Services


def _answer(question: str) -> str:
    print(question, file=sys.stderr)
    while True:
        answer = input().strip()
        if answer:
            return answer
        print("Please enter a nonblank answer.", file=sys.stderr)


def _review_plan(plan: Plan) -> dict:
    print("Review the search plan", file=sys.stderr)
    print(f"Titles: {', '.join(plan.titles)}", file=sys.stderr)
    print(
        f"Locked geography: {plan.location} ({plan.country.upper()})", file=sys.stderr
    )
    print(
        f"Date window: {plan.days} days. Target: {plan.target} unique postings.",
        file=sys.stderr,
    )
    print(APPROVAL_POLICY, file=sys.stderr)
    while True:
        print("Press Enter to approve, or type e to edit.", file=sys.stderr)
        selection = input().strip().casefold()
        if selection == "":
            return {"approved": True}
        if selection != "e":
            continue
        print(
            "Titles separated by |. Leave a field blank to keep its value.",
            file=sys.stderr,
        )
        raw_titles = input().strip()
        print("Date window in days (1–90)", file=sys.stderr)
        raw_days = input().strip()
        print("Posting target (1–240)", file=sys.stderr)
        raw_target = input().strip()
        try:
            edits = PlanEdits(
                titles=raw_titles.split("|") if raw_titles else None,
                days=int(raw_days) if raw_days else None,
                target=int(raw_target) if raw_target else None,
            )
        except ValueError:
            print(
                "Enter up to three nonblank titles, days 1–90, and a target of 1–240.",
                file=sys.stderr,
            )
            continue
        try:
            apply_plan_edits(plan, edits)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            continue
        return {"approved": True, "edits": edits.model_dump(exclude_none=True)}


async def run_cli(
    request: Request, settings: Settings, out: Path | None, http_budget: int
) -> int:
    async with httpx.AsyncClient() as client:
        services = Services.from_settings(settings, client, http_budget=http_budget)
        graph = build_graph(services, InMemorySaver(), InMemoryStore())
        config = {
            "configurable": {"thread_id": str(uuid4())},
            "recursion_limit": 64,
            "max_concurrency": 2,
        }
        payload = {"request": request}
        while True:
            with services.budget.active():
                result = await graph.ainvoke(payload, config)
            interrupts = result.get("__interrupt__", [])
            if not interrupts:
                break
            pause = interrupts[0].value
            if pause["kind"] == "approve":
                reply = _review_plan(Plan.model_validate(pause["plan"]))
            else:
                reply = {
                    "answers": [_answer(question) for question in pause["questions"]]
                }
            payload = Command(resume=reply)

        print(
            f"{result['status']} · {services.budget.elapsed:.1f}s active · "
            f"{services.provider.attempts} Adzuna attempts · {services.budget.model_attempts} model attempts",
            file=sys.stderr,
        )
        brief = result.get("brief")
        if brief is None:
            error = result.get("error", {"message": "The run ended without a brief."})
            code = error.get("code", result["status"])
            print(f"{code}: {error['message']}", file=sys.stderr)
            return 1
        rendered = markdown(brief)
        if out is not None:
            out.mkdir(parents=True, exist_ok=True)
            (out / "brief.json").write_text(
                brief.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
            (out / "brief.md").write_text(rendered, encoding="utf-8")
        print(rendered, end="")
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Talent Market Scout")
    parser.add_argument(
        "--request", required=True, help="Hiring request with a role and location"
    )
    parser.add_argument(
        "--out", type=Path, help="Directory for brief.json and brief.md"
    )
    parser.add_argument(
        "--target", type=int, default=30, help="Target unique postings (1–240)"
    )
    parser.add_argument(
        "--jobs-budget",
        type=int,
        choices=range(1, MAX_HTTP_ATTEMPTS + 1),
        default=MAX_HTTP_ATTEMPTS,
    )
    parser.add_argument(
        "--review",
        action="store_true",
        help="Approve or edit the search plan before fetching",
    )
    args = parser.parse_args(argv)
    try:
        request = Request(text=args.request, target=args.target, review=args.review)
    except ValidationError:
        parser.error(
            "--request must contain 1 to 600 trimmed characters and --target must be 1 to 240"
        )

    settings = load_settings()
    if not settings.live_enabled:
        print(
            "Market analysis is unavailable. Verify free quota, then set LIVE_ENABLED=true.",
            file=sys.stderr,
        )
        return 1
    try:
        return asyncio.run(run_cli(request, settings, args.out, args.jobs_budget))
    except ProviderError as exc:
        print(
            f"Startup failed ({exc.code}). Check provider configuration and quota.",
            file=sys.stderr,
        )
    except EOFError:
        print("Clarification input ended before the run could resume.", file=sys.stderr)
    except OSError:
        print(
            "Could not read input or write the brief files. Check the output directory.",
            file=sys.stderr,
        )
    except KeyboardInterrupt:
        print("Run cancelled.", file=sys.stderr)
        return 130
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
