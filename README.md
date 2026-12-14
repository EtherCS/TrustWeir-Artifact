# TrustWeir: Sybil-Resilient Payment Authorization for AI Agents

NSDI 2027 research artifact · [Paper results and expected values](RESULTS.md) · [Frozen dataset](dataset/scripts/json/) · [Reference measurements](reference/)

## Getting Started Instructions

TrustWeir bounds payment exposure by reserving capacity along directed trust paths.
This package includes the Solidity implementation, Python pathfinder, indexer and client,
a frozen Ethereum graph, and the eight evaluation drivers. The review archive also
contains the supplied manuscript at `paper/nsdi27fall-paper357.pdf`. That file is
distributed separately from the public source repository.

### First check without network access

Use Python 3.11 or newer and Make on Linux or macOS. Extract the review
archive **or** clone the public repository with
`git clone https://github.com/EtherCS/TrustWeir-Artifact.git`.
Run every command below from the resulting `TrustWeir-Artifact` directory.

```sh
python3 --version
make smoke
```

This runs **paper-scale E1, E3 and E4** using the Python standard library.
Allow a few minutes. Look for three `PASS` lines and a successful exit.

| Check | Expected result |
| --- | --- |
| E1, frozen graph statistics | 1,055 owners, 1,628 directed edges and 12,527 transfers |
| E3, exposure | Exposure equals the incoming cut through 10,000 Sybil identities |
| E4, depletion | The largest constructed amplification is 15× at 16 hops |

Inspect `results/experiments/bounds/` for the manifest, summaries and measurements.
If `python3` is too old, use `make PYTHON=python3.11 smoke`.
Neither this check nor the full experiments require Etherscan, an Ethereum account or real funds.

### Exercise the contract and client

Use a shell with Bash, curl and Git. Install the plotting dependency in a virtual environment
for the Python test suite. The optional [toolchain installer](scripts/install_toolchain.sh)
downloads Foundry into your home directory and builds with Solidity 0.8.35. Skip
`make install-toolchain` if Foundry 1.7.1 and this compiler are already available.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r experiments/plots/requirements.txt
make install-toolchain
export PATH="$HOME/.foundry/bin:$PATH"
forge --version
make contracts-ci offchain-test
make offchain-demo
```

The demo starts a temporary Anvil chain, registers three agents and a TrustRoot,
bootstraps two edges, routes 10 units, records receiver feedback and resolves the
missing sender response. In `results/local_workflow/summary.json`, check that
`route.complete` is true, `route.routed` is 10 and `final_alice_to_bob.reserved` is 0.

**Use the bundled development accounts only on disposable local chains.** Leave
loopback ports 8545, 8650–8652 and 8654 free. Run the demo and evaluations sequentially.
The prototype uses a mock ERC-20 token. No external deployment is part of the evaluation.

## Detailed Instructions

### Choose an evaluation

| Goal | Command | Output under `results/` |
| --- | --- | --- |
| Exercise every driver with small workloads | `make experiments-quick && make verify-quick` | `experiments/quick/` |
| Redraw all plots from bundled measurements | `make reference-plots` | `reference-figures/` |
| Compare original and strictly disjoint regions | `make check-regions` | `experiments/regions/` |
| Check eight high-load cases from Figures 10–11 | `make check-contention` | `experiments/contention-check/` |
| Run all eight paper workloads, check results and plot | `make reproduce` | `experiments/paper/` |

The quick suite takes a few minutes on the tested Mac after toolchain setup.
It uses three seeds and smaller workloads, including just one E6 admission method.
Use the paper profile for numerical comparisons. Redrawing reference plots does
not rerun experiments. The [reference notes](RESULTS.md#reference-measurements) identify which
measurements were archived and which were regenerated for this package.

The paper used Ubuntu with 48 CPU cores and 128 GB RAM. A single experiment
driver runs serially and needs no GPU. For a full run, start with a 64-bit host
with 16 GB RAM and several GB of free disk space. These are planning estimates.
Allow several hours or overnight for the full sweep, especially E2 and E7. The E6
driver executes thousands of local setup transactions and may be quiet for
several minutes. E7 prints progress per scenario and every five simulated blocks.

### Check individual claims

[RESULTS.md](RESULTS.md) maps each panel and Table 1 to the exact files,
metrics, expected numbers and tolerances. To run one group, set `groups`
to a value from the table. Use a different output directory for each group.

| Paper | What to test | `groups` |
| --- | --- | --- |
| §5.1, Figs. 3–4 | Receiver exposure and sender depletion | `e3,e4` |
| §5.2, Fig. 5 and Table 1 | Three live admission methods, operations and timeout recovery | `e6,e8` |
| §5.3, Figs. 6–7 | Routing admission, feasibility and pathfinder latency | `e2` |
| Appendix B, Fig. 9 | Targeted and random edge depletion | `e5` |
| Appendix B, Figs. 10–11 | Contention, stale routes, retries and value sweeps | `e7` |
| Appendix C, Fig. 12 | Graph statistics, growth and filter audit | `e1` |

```sh
groups=e6,e8
dest="results/experiments/subset-$groups"
python3 -u -m experiments --profile paper --only "$groups" --output "$dest"
python3 scripts/verify_results.py "$dest" --only "$groups"
python3 -m experiments.plots --input "$dest"
```

Each run writes a new `manifest.json` describing the selected groups, configuration,
seeds, input hashes, toolchain, local machine and elapsed times. An interrupted run
lacks `completed_at_utc`. The [verifier](scripts/verify_results.py) checks the
manifest, output counts, protocol invariants and selected paper values. A failed
check exits nonzero and names the affected group. Inspect the CSV files for the
remaining comparisons and host-dependent timing. The plotting command writes
PDF and PNG files and a source-hash manifest under `figures/`. Use the paper
profile for plots. Keep E6 and E8 together for the combined latency panel.

### Implementation and troubleshooting

The [TrustRep contract](contracts/src/TrustRep.sol) implements TrustWeir.
The [client and pathfinder](offchain/) and the [experiment drivers](experiments/)
use the same graph and witness conventions. The [paper profile](experiments/configs/paper.json)
fixes all sweep settings. To check the inputs and bundled results run
`shasum -a 256 -c SHA256SUMS` on macOS or `sha256sum -c SHA256SUMS` on Linux.

If the first build fails, check that `forge`, `cast` and `anvil` are on PATH
and that the compiler can be downloaded or is cached. If a port is occupied,
stop the conflicting local job or wait for it to finish. If a run fails, rerun
that group in a fresh output directory. Reusing a directory replaces its
manifest, so multiple subset runs in the same directory do not form a full run.
