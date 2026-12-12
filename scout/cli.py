"""Command-line entry point for Talent Market Scout."""

import argparse
import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Talent Market Scout")
    parser.add_argument(
        "--request", required=True, help="Hiring request with a role and location"
    )
    args = parser.parse_args(argv)
    if not 1 <= len(args.request.strip()) <= 600:
        parser.error(
            "--request must contain 1 to 600 characters after trimming whitespace"
        )

    print(
        "Market analysis is unavailable until the agent is connected.", file=sys.stderr
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
