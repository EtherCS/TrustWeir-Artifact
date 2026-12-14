"""Check one completed TrustWeir run from the artifact root. No third-party packages required."""

import argparse
import csv
import hashlib
import json
import statistics
import sys
from collections import Counter
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def near(label, actual, expected, tolerance=0):
    require(abs(actual - expected) <= tolerance,
            f"{label}: got {actual}, expected {expected} ± {tolerance:g}")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(data, dict), f"expected JSON object in {path}")
    return data


def check_run(directory, requested):
    m = read(directory / "manifest.json")
    require(m.get("completed_at_utc"), "incomplete run (missing completion timestamp)")
    missing = requested.difference(m["selected"])
    require(not missing, f"manifest does not cover {sorted(missing)}. Use --only for a subset.")
    config = m["configuration"]
    for profile in ("quick", "paper"):
        path = Path("experiments/configs") / f"{profile}.json"
        if m["configuration_sha256"] == digest(path) and config == read(path):
            break
    else:
        raise ValueError("configuration differs from both bundled profiles")
    require(m["seeds"] == config["seeds"], "seed list differs from configuration")
    for key in ("graph", "quality_report"):
        require(digest(config[key]) == m["inputs"][key]["sha256"], f"{key} input hash mismatch")
    combined = read(directory / "summary.json")
    require(set(combined["summaries"]) == set(m["selected"]) and
            combined["elapsed_seconds"] == m["elapsed_seconds"], "stale combined summary")
    print(f"{profile} profile, seeds {m['seeds']}, input hashes match")
    return profile, combined["summaries"], m["seeds"]


def check_files(path, summary, seeds, count):
    require(read(path / "summary.json") == summary, "summary differs from combined run")
    raw = read(path / "raw.json")
    if path.name == "e1":
        return raw
    rows = raw["route_rows" if path.name == "e6" else "rows"]
    near("row count", len(rows), count)
    if path.name in {"e2", "e5", "e7"}:
        require(Counter(r["seed"] for r in rows) == {s: count // len(seeds) for s in seeds},
                "wrong number of observations per seed")
        near("aggregate count", len(raw["aggregates"]), summary["aggregate_rows"])
        for seed in seeds:
            sub = path / "seeds" / str(seed)
            require(read(sub / "summary.json") == summary["per_seed_summaries"][str(seed)]
                    and (sub / "raw.json").stat().st_size, f"incomplete seed {seed}")
    for key in ("rows", "route_rows", "baseline_rows", "aggregates", "per_seed_aggregates"):
        if key in raw:
            with (path / f"{key}.csv").open(encoding="utf-8", newline="") as source:
                near(f"{key}.csv row count", sum(1 for _ in csv.DictReader(source)), len(raw[key]))
    return raw


def dataset(raw, summary, paper):
    for key, target in (("vertices", 1055), ("directed_edges", 1628), ("aggregated_transactions", 12527)):
        near(key, summary[key], target)
        near(key, raw["summary"][key], target)
    near("initial transfers", summary["data_quality"]["input"]["transactions"], 491079)
    near("retained transfers", summary["data_quality"]["retained"]["transactions"], 12527)
    near("total ETH", summary["total_value_wei"] / 1e18, 169.294, .0005)
    near("median edge ETH", summary["edge_capacity_wei"]["p50"] / 1e18, .00494, .000005)
    return "1,055 owners, 1,628 edges, 12,527 transfers"


def routing(raw, summary, paper):
    for i, r in enumerate(raw["rows"]):
        require(0 <= r["routed"] <= min(r["amount"], r["unrestricted_flow"])
                and r["admitted"] == (r["routed"] == r["amount"])
                and r["path_count"] <= r["k_max"] and r["max_path_hops"] <= r["h_max"],
                f"invalid bounded route at row {i}")
    if paper:
        index = {(r["graph"], r["h_max"], r["k_max"]): r for r in raw["aggregates"]
                 if r["algorithm"] == "capacity-scaling"}
        for graph, h, k, target in (("observed", 2, 1, .13), ("observed", 6, 4, .41),
                                     ("observed", 10, 8, .50), ("synthetic-8192", 6, 1, .17),
                                     ("synthetic-8192", 6, 8, .85), ("synthetic-8192", 10, 8, 1)):
            r = index[graph, h, k]
            near(f"{graph} admission H={h} K={k}", r["admission_rate_mean"], target)
            if graph == "observed":
                near("topology feasibility", r["topology_feasibility_rate_mean"], .56)
    return f"bounded routes, peak observed admission {summary['best_observed_admission_rate']:.1%}"


def sybil(raw, summary, paper):
    require(summary["cut_bound_held"] and summary["observed_cut_unchanged"], "cut check failed")
    near("observed cases", summary["observed_measurements"], 25 if paper else 0)
    for i, r in enumerate(raw["rows"]):
        cut = r["honest_to_adversarial_cut_capacity"]
        require(cut == r["trustweir_exposure"] == r.get("cut_capacity_after", cut)
                and cut * r["sybil_identities"] == r["feedback_count_baseline_exposure"]
                == r["volume_baseline_exposure"], f"cut or baseline mismatch at row {i}")
    near("largest Sybil region", max(r["sybil_identities"] for r in raw["rows"]), 10000)
    return "exposure stays at the cut through 10,000 Sybils"


def depletion(raw, summary, paper):
    require(summary["bound_held"], "depletion bound failed")
    for i, r in enumerate(raw["rows"]):
        limit = r["h_max"] - 1
        amplification = r["depleted_honest_capacity"] / r["gross_payment_expenditure"]
        require(0 <= amplification == r["amplification"] <= limit and
                (r["topology"] != "synthetic" or amplification == limit), f"depletion mismatch at row {i}")
    if paper:
        for h, target, tolerance in ((2, .5, .05), (8, 3.6, .05), (16, 3.06, .005)):
            values = [r["amplification"] for r in raw["rows"] if r["sweep"] == "hop" and r["h_max"] == h]
            near(f"attackers H={h}", len(values), 5)
            near(f"mean amplification H={h}", statistics.mean(values), target, tolerance)
    return f"depletion bounded by H−1, peak {summary['maximum_measured_amplification']:g}×"


def fragmentation(raw, summary, paper):
    near("reachable pairs", summary["baseline_reachable_ordered_pairs"], 20509)
    for r in raw["rows"]:
        require(0 <= r["targeted_reachable_fraction"] <= 1 and 0 <= r["random_mean_reachable_fraction"] <= 1,
                "invalid reachability fraction")
    if paper:
        index = {(r["graph"], r["depleted_edges"]): r for r in raw["aggregates"]}
        for graph, n, targeted, random in (("observed", 1, 11.78, .27), ("observed", 16, 36.08, 1.84),
                                           ("observed", 81, 65.78, 12.90), ("synthetic-2048", 123, .49, .0024)):
            for kind, goal in (("targeted", targeted), ("random_mean", random)):
                loss = 100 * (1 - index[graph, n][f"{kind}_reachable_fraction_mean"])
                near(f"{graph} {kind} loss (%) after {n} edges", loss, goal, .00005 if goal < .01 else .005)
    return "20,509 reachable ordered pairs before depletion"


def gas(raw, summary, paper):
    require(summary["maximum_configured_witness_within_budget"], "largest witness failed")
    require(raw["operations"]["oversized_route_rejection"]["status"] is False, "oversize accepted")
    near("baseline rows", len(raw["baseline_rows"]), 7)
    require(all(r["status"] and r["gas_used"] > 0 for r in raw["route_rows"] + raw["baseline_rows"]),
            "baseline or route transaction failed")
    costs = {(r["case"], r["aggregation"], r["hops_per_path"], r["path_count"]): r["gas_used"]
             for r in raw["route_rows"]}
    direct = costs["hop-scaling", "canonical-commit", 1, 1]
    if paper:
        for hops, target in ((1, 168741), (4, 287923), (8, 446844)):
            near(f"{hops} hops", costs["hop-scaling", "canonical-commit", hops, 1], target, target * .01)
        operations = {"register": 100173, "seed_payment_admission": 161257, "seed_activation_feedback": 96531}
        for role, targets in (("sender", (59644, 50362, 48813)), ("receiver", (39628, 39640, 48094))):
            for score, target in zip(("positive", "neutral", "negative"), targets):
                operations[f"{role}_feedback_{score}"] = target
        for name, target in operations.items():
            near(name, raw["operations"][name]["gas_used"], target, target * .01)
        for case, targets in (("unique", (2685032, 4134189, 4528929)), ("overlap", (629727, 811669, 861649))):
            for method, target in zip(("canonical-commit", "canonical-store", "quadratic-store"), targets):
                near(f"{case} {method}", costs[case, method, 8, 8], target, target * .01)
        savings = 1 - costs["hop-scaling", "canonical-commit", 8, 8] / costs["hop-scaling", "quadratic-store", 8, 8]
        near("eight-hop, eight-path saving (%)", savings * 100, 40.8, .05)
        return f"one hop {direct:,} gas, eight-hop/eight-path saving {savings:.1%}"
    return f"one hop {direct:,} gas, oversized route rejected"


def contention(raw, summary, paper):
    for i, r in enumerate(raw["rows"]):
        require(r["attempted"] == r["blocks"] * r["offered_transactions_per_block"]
                and 0 <= r["admission_rate"] == r["admitted"] / r["attempted"] <= 1,
                f"invalid admission rate at row {i}")
    if paper:
        rates = {(r["sweep"], r["pattern"], r["policy"], r["transaction_value"]): r["admission_rate_mean"]
                 for r in raw["aggregates"] if r["graph"] == "synthetic-2048"
                 and r["offered_transactions_per_block"] == 1600 and r["indexer_lag_blocks"] == 4}
        for pattern, single, retry, low, high in (("uniform", 84.2, 100, 100, 53.9), ("hotspot", 9.9, 36.8, 73.6, 4.6)):
            for policy, target in (("single-shot", single), ("refresh-and-retry", retry)):
                near(f"{pattern} {policy} (%)", 100 * rates["contention", pattern, policy, 10], target, .05)
            for value, target in ((5, low), (80, high)):
                near(f"{pattern} value {value} (%)",
                     100 * rates["transaction-value", pattern, "refresh-and-retry", value], target, .05)
    return "contention and payment-value sweeps"


def timeouts(raw, summary, paper):
    for key in ("all_receipts_finalized", "all_routed_reservations_resolved",
                "failed_bootstrap_direct_capacity_not_created", "successful_seed_capacity_preserved"):
        require(summary[key] is True, f"{key} failed")
    cases = {r["scenario"]: r for r in raw["rows"]}
    for case, target in (("routed-withhold-sender", 45439), ("routed-withhold-receiver", 34714),
                         ("routed-withhold-both", 78588), ("seed-sender-timeout", 43629),
                         ("seed-receiver-timeout-after-success", 34714), ("bounded-batch-role-timeout", 123123)):
        r = cases[case]
        require(r["finalized"] and r.get("reserved_after_resolution", 0) == 0, f"{case} unresolved")
        if paper:
            near(f"{case} gas", r["resolution_gas"], target, target * .01)
    near("batch roles", cases["bounded-batch-role-timeout"]["role_resolutions"], 8)
    near("direct capacity after failure", cases["seed-sender-timeout"]["direct_capacity_created"], 0)
    near("preserved capacity", cases["seed-receiver-timeout-after-success"]["available_after_resolution"], 100)
    return "six timeout scenarios finalized, eight roles in batch"


# Number of primary observations across all seeds in each unmodified profile.
CHECKS = {
    "e1": (dataset, 0, 0), "e2": (routing, 1548, 17600), "e3": (sybil, 10, 45),
    "e4": (depletion, 8, 79), "e5": (fragmentation, 51, 63), "e6": (gas, 12, 84),
    "e7": (contention, 468, 420), "e8": (timeouts, 6, 6),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory containing manifest.json")
    parser.add_argument("--only", default=",".join(CHECKS), help="comma-separated experiments, default e1–e8")
    args = parser.parse_args()
    requested = {name.strip().lower() for name in args.only.split(",")}
    if not requested <= CHECKS.keys():
        parser.error("--only expects experiment names such as e1,e3,e4")
    context = "run"
    try:
        profile, summaries, seeds = check_run(args.directory, requested)
        paper = profile == "paper"
        for name in sorted(requested):
            context = name.upper()
            check, quick_rows, paper_rows = CHECKS[name]
            raw = check_files(args.directory / name, summaries[name], seeds, paper_rows if paper else quick_rows)
            print(f"PASS {context}  {check(raw, summaries[name], paper)}")
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, csv.Error) as exc:
        sys.exit(f"FAIL {context}  {exc}")
    label = "Selected paper comparisons" if paper else "Quick smoke checks"
    print(f"{label} passed for {len(requested)}/8 experiments. Timing is machine-dependent and unchecked.")


if __name__ == "__main__":
    main()
