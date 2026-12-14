"""Generate figures from an existing TrustWeir experiment run."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    repository = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=repository / "results" / "experiments" / "paper", help="completed experiment result directory")
    parser.add_argument("--output", type=Path, help="figure directory (default: <input>/figures)")
    parser.add_argument("--only", help="comma-separated experiment groups (default: groups recorded in <input>/manifest.json)")
    parser.add_argument("--formats", default="pdf,png", help="comma-separated output formats: pdf,png,svg")
    parser.add_argument("--dpi", type=int, default=240, help="resolution of raster previews")
    args = parser.parse_args()

    try:
        from experiments.plots.paper_figures import generate_figures
    except ModuleNotFoundError as error:
        if error.name == "matplotlib":
            parser.error("matplotlib is required; run: python3.11 -m pip install -r experiments/plots/requirements.txt")
        raise

    input_directory = args.input.resolve()
    if args.only is None:
        manifest_path = input_directory / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            recorded = manifest["selected"]
            if not isinstance(recorded, list) or not recorded:
                raise ValueError("selected must be a nonempty list")
            selected = tuple(str(value).strip().lower() for value in recorded if str(value).strip())
        except (OSError, json.JSONDecodeError, KeyError, ValueError, TypeError) as error:
            parser.error(f"cannot determine default experiment groups from {manifest_path}: {error}")
    else:
        selected = tuple(value.strip().lower() for value in args.only.split(",") if value.strip())
    formats = tuple(value.strip().lower() for value in args.formats.split(",") if value.strip())
    output = args.output or args.input / "figures"
    generated = generate_figures(input_directory, output.resolve(), selected, formats, args.dpi)
    print(f"generated {len(generated)} figures in {output.resolve()}")
    for figure in generated:
        print(f"  {figure['id']}: {', '.join(figure['outputs'])}")


if __name__ == "__main__":
    main()
