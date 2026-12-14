# Comparing TrustWeir with the paper

Use the `paper` profile with seed 2027. Paths below are relative to
`results/experiments/paper/` or the directory passed to `--output`. The
numbers below are **paper targets**. Compare them with the files written by
your own run. The smaller `quick` workload exercises the software with
different parameters.

For a focused comparison, run the following from the repository root after
installing the plotting dependencies.

```sh
python3 -u -m experiments --profile paper --only e1,e3,e4 --output results/experiments/bounds
python3 -m experiments.plots --input results/experiments/bounds
```

Use a fresh directory for each subset. Check that `manifest.json` lists the
experiments you requested and includes `completed_at_utc`. The plots are in
`figures/` with their input hashes in `figures_manifest.json`. Figures 1, 2
and 8 illustrate the protocol and its analysis. The experiments cover
Figures 3–7 and 9–12 and Table 1.

| Paper | Experiment | Plot name or source |
| --- | --- | --- |
| Fig. 3 | E3, receiver exposure | `e3_sybil_exposure` |
| Fig. 4 | E4, capacity depletion | `e4_depletion_amplification` |
| Fig. 5 | E6, routed admission | `e6_route_admission_gas` |
| Table 1 | E6 and E8, operations and timeouts | `e6/summary.json`, `e8/rows.csv` |
| Fig. 6 | E2, observed graph | `e2_observed_routing` |
| Fig. 7 | E2, synthetic graphs | `e2_routing_pathfinder_combined` |
| Fig. 9 | E5, reachability | `e5_topology_robustness` |
| Figs. 10 and 11 | E7, contention | `e7_contention_admission`, `e7_transaction_value_admission` |
| Fig. 12 | E1, frozen dataset | `e1_dataset_overview` |

Expect exact counts, logical outcomes and deterministic bounds. Compare
rounded values at the precision printed in the paper. A rate given to one
decimal place allows a difference of 0.05 percentage points, and one given
to two decimal places allows 0.005 percentage points. For gas, allow 1%
relative variation with the pinned toolchain and check that witness-commit
costs less than both storage methods. Compare latency on the same host under similar load. A single
seed gives no estimate of between-seed uncertainty, even when CSV files
include zero-width confidence intervals.

## §5.1 · Exposure and depletion

**Figure 3.** In `e3/rows.csv`, let C be
`honest_to_adversarial_cut_capacity` and m be `sybil_identities`. Check
that `trustweir_exposure` equals C and both `feedback_count_baseline_exposure`
and `volume_baseline_exposure` equal m × C through 10,000 identities. Expect
20 synthetic and 25 observed rows, with `cut_unchanged` true on every
observed row. The exposure measure is unrestricted maximum flow. The
global policies use the paper's linear calibration.

The five observed regions have distinct starting vertices. The selection algorithm
allows previously selected neighbors to recur, and three regions share
vertices in the frozen graph. This differs from the disjointness stated in
§5.1. Each region is evaluated separately. The shaded band spans the
minimum and maximum across these selections. Run `make check-regions` to
repeat the observed experiment with strictly disjoint membership. Check
`results/experiments/regions/{original,disjoint}/rows.csv` for all 25
measurements per selection and the member IDs. The original selection
uses 29 distinct vertices across five sets of eight. The disjoint selection
uses 40. Both should give exposure equal to the cut in every trial.

**Figure 4.** In `e4/rows.csv`, compute `depleted_honest_capacity` divided by
`gross_payment_expenditure`. This gives `amplification`, which must never
exceed `formal_bound` = `h_max` − 1. Every synthetic row attains the bound,
including 15 at 16 hops. For `sweep=hop`, the five-sender means at 2, 8 and
16 hops round to 0.5, 3.6 and 3.06. For `sweep=expenditure`, only A4 grows
proportionally when the input doubles. A1–A5 follow ascending `attacker` ID.
The code selects senders deterministically by outgoing degree, then
reachable depth, capacity and ID. The abstract mentions random selection,
so interpret the observed results as stress tests of these five senders.

## §5.2 · Transaction costs

**Figure 5.** Filter `e6/route_rows.csv` to successful rows. Compare
`gas_used` for identical `case`, `hops_per_path` and `path_count`. The
three `aggregation` names are `canonical-commit` (witness-commit),
`canonical-store` (witness-store) and `quadratic-store` (route-aggregation
store). Use the ordinary transaction cost. The diagnostic replay has a
separate `profile_gas_used` value.

| Case | Hops | Paths | Witness-commit | Witness-store | Route-aggregation store |
| --- | ---: | ---: | ---: | ---: | ---: |
| `hop-scaling` | 1 | 1 | 168,741 | — | — |
| `hop-scaling` | 4 | 1 | 287,923 | — | — |
| `hop-scaling` | 8 | 1 | 446,844 | — | — |
| `unique` | 8 | 8 | 2,685,032 | 4,134,189 | 4,528,929 |
| `overlap` | 8 | 8 | 629,727 | 811,669 | 861,649 |

Compute savings as 100 × (1 − commit gas / comparison gas). At eight
hops and eight paths, the paper reports 40.8% against route-aggregation
store for `hop-scaling` and 40.7% for `unique`. Keep these cases separate.
The `transferFrom-zero-balance-unlimited-allowance` variant in
`e6/baseline_rows.csv` costs 53,682 gas. The paper's one-hop dollar estimate
uses 0.1–0.5 gwei per gas and $2,498 per ETH.

**Table 1.** For ordinary operations read `representative_operations` in
`e6/summary.json` and take `gas_used` for each key. For timeouts read
`resolution_gas` by `scenario` in `e8/rows.csv`. Run E6 and E8 together
to generate the combined latency plot.

| Operation or scenario | Gas |
| --- | ---: |
| `register` | 100,173 |
| `seed_payment_admission` / `seed_activation_feedback` | 161,257 / 96,531 |
| `sender_feedback_*` in positive, neutral, negative order | 59,644 / 50,362 / 48,813 |
| `receiver_feedback_*` in the same order | 39,628 / 39,640 / 48,094 |
| `routed-withhold-sender` / `routed-withhold-receiver` | 45,439 / 34,714 |
| `routed-withhold-both` across two calls | 78,588 |
| `seed-sender-timeout` / `seed-receiver-timeout-after-success` | 43,629 / 34,714 |
| `bounded-batch-role-timeout` for eight roles across four receipts | 123,123 |

Require all six E8 scenarios to finalize, with zero outstanding routed
reservations. Failed seed payments release 100 units and create no direct
capacity. Receiver timeout after activation preserves 100 available units.

## §5.3 · Routing utility and latency

Use `e2/aggregates.csv`, grouping by `graph`, `algorithm`, `h_max` and
`k_max`. Each graph has 100 sampled requests. H and K below denote the
hop and path limits.

**Figure 6.** For `observed` and `capacity-scaling`, compare
`admission_rate_mean`, `topology_feasible_rejection_rate_mean` and
`topology_infeasible_rate_mean`. These fractions share the same denominator.

| (H, K) | Admitted | Feasible but rejected | Infeasible |
| --- | ---: | ---: | ---: |
| (2, 1) | 13% | 43% | 44% |
| (6, 4) | 41% | 15% | 44% |
| (10, 8) | 50% | 6% | 44% |

The denominator of `topology_feasible_admission_rate_mean` is 56. At K = 4
all three algorithms admit 13, 30, 41, 47 and 50 of those requests as H
increases from 2 to 10 in steps of two.

**Figure 7.** For `synthetic-8192` at H = 6, increasing K from 1 to 8
raises capacity-scaling admission from 17% to 85%. At (10, 8) all three
algorithms reach 100%. Divide `p50_latency_us_mean` by 1,000 for milliseconds.
At (10, 8) the paper reports 62.5 ms for `capacity-scaling`, 164.0 ms for
`unscaled-bfs` and 71.8 ms for `repeated-widest` on 8,192 vertices. Check
the ranking separately from the exact admission rates. Report any reversal
with the hardware and Python version from the run manifest.

## Appendices B and C

**Figure 9.** In `e5/aggregates.csv`, subtract `targeted_reachable_fraction_mean`
and `random_mean_reachable_fraction_mean` from one to get the respective
fractions lost. The observed graph starts with 20,509 reachable ordered
pairs. At 16 removed edges, expect 36.08% loss under targeting versus 1.84%
averaged over 20 random trials. At 123 edges in `synthetic-2048`, expect
0.49% versus 0.0024%. Both budgets remove approximately 1% of the edges.

**Figures 10 and 11.** In `e7/aggregates.csv`, select `graph=synthetic-2048`,
`offered_transactions_per_block=1600` and `indexer_lag_blocks=4`. Compare
`admission_rate_mean` by `pattern`. The simulation uses 50 blocks and
reservations lasting two blocks. E7 scales the synthetic edge capacities
from the 10–100 range in Appendix B's overview to 1,000–10,000 in
`experiments/configs/paper.json`. Loads are requests per simulated block.
Run `make check-contention` for the eight entries below without the
full sweep. It runs 50 blocks for each case and compares all measured
fields against the archived rows after writing the new results. Allow
several minutes, particularly for uniform demand at value 80.

| Sweep | Comparison | Uniform | Hotspot |
| --- | --- | ---: | ---: |
| `contention` | `single-shot` → `refresh-and-retry`, value 10 | 84.2% → 100% | 9.9% → 36.8% |
| `transaction-value` | `refresh-and-retry`, value 5 → 80 | 100% → 53.9% | 73.6% → 4.6% |

**Figure 12.** Read `temporal_growth` and `cleaning_filter_stages` in
`e1/raw.json`. E1 reconstructs graph growth from first-seen blocks and reads
the saved filtering audit. The audit records 491,079 input transactions,
34,507 owner-to-owner candidates and 12,527 retained transfers. Check
`vertices` = 1,055 and `directed_edges` = 1,628 in `e1/summary.json`.
Subtracting the edge count from `aggregated_transactions` gives 10,899 repeat
transfers. Divide `total_value_wei` and `edge_capacity_wei.p50` by 10¹⁸ to
obtain 169.294 ETH total and 0.00494 ETH median edge capacity after rounding.
The initial capacities represent a historical transfer proxy.

## Reference measurements

Run `make reference-plots` to redraw the figures without repeating the experiments.
The [reference files](reference/) are selected plot inputs from separate runs.
The experiment drivers generate new results independently. The plotting manifest
identifies the groups and seed. [SHA256SUMS](SHA256SUMS) covers the frozen graph,
audit, collection manifest, configurations and reference tables.

| Source | How to compare |
| --- | --- |
| E1, E3, E4, E5 | Regenerated with the [paper settings](experiments/configs/paper.json). E5 matches all 63 archived observations. |
| E2 | Archived 17,600 routing rows and 176 aggregates. At 8,192 vertices and (H, K) = (10, 8), median latencies were 53.4, 161.4 and 69.6 ms for capacity scaling, unscaled BFS and repeated widest path respectively. The ordering agrees with Figure 7. |
| E6, E8 | Archived Anvil runs. The current contract reproduced gas for all 84 E6 routes. The one-hop cost is 168,807 gas, 66 above the paper. The six current E8 timeout costs differ from Table 1 by at most 0.26%, within the 1% criterion. |
| E7 | Archived 420-scenario sweep with seed 2027. The eight high-load cases above matched all recorded fields in an independent rerun. |

### Workload details

- The [collection manifest](dataset/scripts/json/agent_owner_interactions_manifest.json)
  records blocks 24,339,871–25,664,244 inclusive. Its historical filenames and
  hashes refer to the raw exports. E1 uses the included graph and filter audit.
- E2 samples a flattened index into the ordered pairs of distinct synthetic
  vertices. The directed ring makes all pairs reachable. This preserves the
  seeded query order without allocating 67 million tuples. E2 times the full
  graph. The observed graph enumerates only reachable pairs.
- E5 counts reachable vertices once per strongly connected component after each
  removal. Every member can reach the same set. Exclude each vertex's self-pair
  before computing losses.
- E6 uses identical route shapes and fresh deployments for the three methods.
  The historical gas-v1 test fixture is disabled in both experiment profiles.
  `make contracts-gas-check` separately checks the Solidity test gas snapshot.
- E7 keeps only edges on possible hop-bounded walks for the requested pairs.
  Requests sharing an immutable snapshot can reuse a route, but reservations
  are applied separately. Within a block, remaining capacities only decrease.
  A cached single path stays first while it meets the original BFS threshold
  and payment amount. Failed searches expire when the live graph changes.
