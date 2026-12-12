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
from scout.graph import build_graph
from scout.jobs import MAX_HTTP_ATTEMPTS, ProviderError
from scout.models import Request
from scout.render import markdown
from scout.runtime import Services


def _answer(question: str) -> str:
    print(question, file=sys.stderr)
    while True:
        answer = input().strip()
        if answer:
            return answer
        print("Please enter a nonblank answer.", file=sys.stderr)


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
            questions = interrupts[0].value["questions"]
            payload = Command(
                resume={"answers": [_answer(question) for question in questions]}
            )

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
    args = parser.parse_args(argv)
    try:
        request = Request(text=args.request, target=args.target)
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
