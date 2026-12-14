"""Command-line entry point for TrustWeir's E1--E8 experiments."""

from __future__ import annotations

import argparse
from pathlib import Path

from experiments.runner import EXPERIMENTS, run_experiments


def main() -> None:
    repository = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("quick", "paper"), default="quick")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--only", default=",".join(EXPERIMENTS), help="comma-separated subset such as e1,e2,e3")
    args = parser.parse_args()
    config = args.config or repository / "experiments" / "configs" / f"{args.profile}.json"
    output = args.output or repository / "results" / "experiments" / args.profile
    selected = tuple(value.strip().lower() for value in args.only.split(",") if value.strip())
    run_experiments(repository, config.resolve(), output.resolve(), selected)


if __name__ == "__main__":
    main()
