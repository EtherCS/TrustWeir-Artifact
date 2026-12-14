"""Seed-level aggregation with two-sided 95% Student-t confidence intervals."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from typing import Mapping, Sequence


T_975 = (
    0.0,
    12.706,
    4.303,
    3.182,
    2.776,
    2.571,
    2.447,
    2.365,
    2.306,
    2.262,
    2.228,
    2.201,
    2.179,
    2.160,
    2.145,
    2.131,
    2.120,
    2.110,
    2.101,
    2.093,
    2.086,
    2.080,
    2.074,
    2.069,
    2.064,
    2.060,
    2.056,
    2.052,
    2.048,
    2.045,
    2.042,
)


def confidence_interval(values: Sequence[float | int]) -> dict[str, float | int]:
    samples = [float(value) for value in values]
    if not samples:
        raise ValueError("confidence interval requires at least one sample")
    mean = statistics.fmean(samples)
    if len(samples) == 1:
        return {"samples": 1, "mean": mean, "stddev": 0.0, "ci95_low": mean, "ci95_high": mean, "ci95_margin": 0.0}
    stddev = statistics.stdev(samples)
    critical = T_975[len(samples) - 1] if len(samples) - 1 < len(T_975) else 1.96
    margin = critical * stddev / math.sqrt(len(samples))
    return {"samples": len(samples), "mean": mean, "stddev": stddev, "ci95_low": mean - margin, "ci95_high": mean + margin, "ci95_margin": margin}


def aggregate_rows(rows: Sequence[Mapping[str, object]], group_fields: Sequence[str], metric_fields: Sequence[str]) -> list[dict[str, object]]:
    grouped: dict[tuple[object, ...], list[Mapping[str, object]]] = defaultdict(list)
    for row in rows:
        grouped[tuple(row[field] for field in group_fields)].append(row)
    output: list[dict[str, object]] = []
    for group, values in sorted(grouped.items(), key=lambda item: item[0]):
        aggregate: dict[str, object] = dict(zip(group_fields, group))
        aggregate["seed_count"] = len(values)
        for metric in metric_fields:
            interval = confidence_interval([float(value[metric]) for value in values])
            for statistic, result in interval.items():
                if statistic == "samples":
                    continue
                aggregate[f"{metric}_{statistic}"] = result
        output.append(aggregate)
    return output
