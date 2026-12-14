"""Reproduce eight high-load measurements in Figures 10 and 11."""

import csv
import json
from pathlib import Path

from experiments.common import write_rows
from experiments.e7_contention import _scenario, _synthetic_endpoints
from experiments.graphs import random_strong_graph


def main():
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "experiments/configs/paper.json").read_text())
    seed = config["seeds"][0]
    settings = config["e7"]
    # Preserve the graph and endpoint seeds from the complete sweep.
    size = 2048
    index = settings["synthetic_sizes"].index(size)
    graph = random_strong_graph(
        size, settings["out_degree"], seed + index + 1,
        minimum_capacity=settings["synthetic_capacity_min"],
        maximum_capacity=settings["synthetic_capacity_max"],
    )
    hops, paths = settings["max_hops"], settings["max_paths"]
    endpoints = _synthetic_endpoints(
        graph, settings["groups"], min(settings["transaction_values"]),
        hops, paths, seed + index * 1009 + 17,
    )
    cases = [
        ("contention", 10, False),
        ("contention", 10, True),
        ("transaction-value", 5, True),
        ("transaction-value", 80, True),
    ]
    rows = []
    for pattern in ("hotspot", "uniform"):
        for sweep, value, retry in cases:
            row = _scenario(
                sweep, f"synthetic-{size}", graph, endpoints, pattern, 1600, 4, retry,
                value, hops, paths, settings["blocks"], settings["feedback_delay_blocks"],
            )
            rows.append(row)
            print(f"{pattern:7}  {row['policy']:17}  value {value:2}  "
                  f"{row['admitted']:5}/{row['attempted']}  {row['admission_rate']:.1%}", flush=True)
    output = root / "results/experiments/contention-check/rows.csv"
    write_rows(output, rows)

    # Only read the archive after all measurements have been written.
    with (root / "reference/e7/rows.csv").open(newline="", encoding="utf-8") as f:
        reference = list(csv.DictReader(f))
    for i, row in enumerate(rows, start=1):
        if {key: str(value) for key, value in row.items()} not in reference:
            raise SystemExit(f"FAIL row {i} differs from the archived measurement. See {output}")
    print("PASS all eight scenarios matched across every recorded field")


if __name__ == "__main__":
    main()
