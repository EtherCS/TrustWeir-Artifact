"""Repeat E3 with both original and strictly disjoint region selection."""

import json
from pathlib import Path

from experiments.common import write_json, write_rows
from experiments.e3_sybil import run


def main():
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "experiments/configs/paper.json").read_text())
    output = root / "results/experiments/regions"
    for name, disjoint in (("original", False), ("disjoint", True)):
        options = config["e3"]
        options["observed_topology"]["disjoint"] = disjoint
        result = run(options, root / config["graph"])
        rows = [r for r in result.raw["rows"] if r["topology"] == "observed"]
        regions = {r["region_seed"]: r["region_members"] for r in rows}
        count = len(set().union(*regions.values()))
        if len(rows) != 25 or len(regions) != 5 or (disjoint and count != 40):
            raise ValueError(f"{name}: unexpected membership or sample count")
        if not all(r["cut_unchanged"] and r["trustweir_exposure"] == r["cut_capacity_before"] for r in rows):
            raise ValueError(f"{name}: observed cut or exposure changed")
        write_json(output / name / "summary.json", {**result.summary, "regions": regions})
        write_rows(output / name / "rows.csv", rows)
        print(f"PASS {name}: {count} distinct vertices in 5 regions, 25/25 exposures equal the cut")


if __name__ == "__main__":
    main()
