"""Render NSDI-sized figures from the frozen E1--E8 result files.

The plotting code intentionally reads aggregate result files rather than rerunning
an experiment. PDF is the paper artifact; PNG is a convenient review preview.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Callable, Iterable, Mapping, Sequence


_matplotlib_cache = Path(tempfile.gettempdir()) / "trustweir-matplotlib-cache"
_matplotlib_cache.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("MPLCONFIGDIR", str(_matplotlib_cache))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter, ScalarFormatter


SYSTEM_NAME = "TrustWeir"
SINGLE_COLUMN = 4.65
DOUBLE_COLUMN = 6.90
FOUR_PANELS = 9.65
COLORS = ("#0072B2", "#B02318", "#459C76", "#DBA238", "#D55E00", "#56B4E9", "#000000")
MARKERS = ("o", "s", "^", "D", "v", "P", "X")
VALID_GROUPS = tuple(f"e{number}" for number in range(1, 9))
VALID_FORMATS = ("pdf", "png", "svg")


class FigureDataError(ValueError):
    """Raised when a result directory is incomplete or has an unexpected schema."""


def generate_figures(input_dir: Path, output_dir: Path, selected: Sequence[str], formats: Sequence[str], dpi: int = 240) -> list[dict[str, object]]:
    """Generate selected paper figures and a provenance/claim manifest."""
    unknown_groups = sorted(set(selected) - set(VALID_GROUPS))
    if unknown_groups:
        raise FigureDataError(f"unknown experiment groups: {', '.join(unknown_groups)}")
    unknown_formats = sorted(set(formats) - set(VALID_FORMATS))
    if unknown_formats or not formats:
        raise FigureDataError(f"formats must be a nonempty subset of {', '.join(VALID_FORMATS)}")
    if dpi <= 0:
        raise FigureDataError("dpi must be positive")
    _require_file(input_dir / "manifest.json")
    output_dir.mkdir(parents=True, exist_ok=True)
    _configure_style()

    plotters: dict[str, tuple[Callable[[Path], tuple[object, dict[str, object]]], ...]] = {
        "e1": (_plot_dataset_overview,),
        "e2": (_plot_routing_utility, _plot_pathfinder_scaling, _plot_routing_pathfinder_combined, _plot_observed_routing),
        "e3": (_plot_sybil_exposure,),
        "e4": (_plot_depletion_amplification,),
        "e5": (_plot_topology_robustness,),
        "e6": (_plot_route_admission_gas, _plot_operation_gas),
        "e7": (_plot_contention_admission, _plot_transaction_value_admission),
        "e8": (_plot_liveness_gas, _plot_system_latency),
    }

    figures: list[dict[str, object]] = []
    sources: set[Path] = {input_dir / "manifest.json"}
    for group in selected:
        for plotter in plotters[group]:
            figure, metadata = plotter(input_dir)
            figure_id = str(metadata["id"])
            outputs = _save_figure(figure, output_dir, figure_id, formats, dpi)
            plt.close(figure)
            figure_sources = [input_dir / str(path) for path in metadata.pop("sources")]
            sources.update(figure_sources)
            figures.append({**metadata, "outputs": outputs, "sources": [str(path.relative_to(input_dir)) for path in figure_sources]})

    source_metadata = {
        str(path.relative_to(input_dir)): {"sha256": _sha256(path), "bytes": path.stat().st_size}
        for path in sorted(sources)
    }
    manifest = {
        "schema": "trustweir-paper-figures/v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_directory": str(input_dir),
        "output_directory": str(output_dir),
        "formats": list(formats),
        "dpi": dpi,
        "figures": figures,
        "sources": source_metadata,
        "notes": [
            _statistical_note(input_dir),
            "E3 and E4 are deterministic bound experiments and therefore do not use statistical error bars.",
            "E6 and E8 latency is local Anvil RPC-start-to-receipt-finalization latency, not production-network latency.",
            "E8 Boolean safety/liveness outcomes remain in raw.json and summary.json; the figure reports only the cost of the successful recovery actions.",
        ],
    }
    (output_dir / "figures_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return figures


def _configure_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.size": 8,
            "axes.labelsize": 8,
            "axes.titlesize": 8,
            "legend.fontsize": 7,
            "xtick.labelsize": 7,
            "ytick.labelsize": 7,
            "axes.linewidth": 0.7,
            "axes.axisbelow": True,
            "axes.labelpad": 4,
            "legend.frameon": False,
            "legend.handlelength": 1.7,
            "legend.handletextpad": 0.5,
            "legend.columnspacing": 1.25,
            "lines.linewidth": 1.45,
            "lines.markersize": 4.0,
            "grid.color": "#d8d8d8",
            "grid.linewidth": 0.45,
            "grid.alpha": 0.75,
            "figure.dpi": 120,
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.06,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )


def _finish_axis(axis: object, grid_axis: str = "y") -> None:
    axis.grid(True, axis=grid_axis)
    axis.spines["top"].set_visible(False)
    axis.spines["right"].set_visible(False)


def _panel_titles(axes: Iterable[object], titles: Sequence[str]) -> None:
    for index, (axis, title) in enumerate(zip(axes, titles, strict=True)):
        axis.set_title(f"({chr(ord('a') + index)}) {title}", pad=7)


def _panel_legend(axis: object, columns: int = 1) -> None:
    """Leave space between an individual panel's legend and its title."""
    axis.legend(loc="lower center", bbox_to_anchor=(0.5, 1), ncol=columns,
                borderaxespad=3.0, fontsize=7, columnspacing=0.9, handlelength=1.35)


def _shared_legend(figure: object, handles: Sequence[object], labels: Sequence[str], columns: int | None = None) -> None:
    """Reserve a strip of fixed physical height above the plot for a shared key."""
    columns = columns or len(handles)
    rows = (len(handles) + columns - 1) // columns
    top = 1 - (6 + 13 * rows) / (72 * figure.get_figheight())
    figure.legend(handles, labels, loc="upper center", ncol=columns)
    figure.tight_layout(rect=(0, 0, 1, top), w_pad=1.4, pad=0.65)


def _save_figure(figure: object, output_dir: Path, figure_id: str, formats: Sequence[str], dpi: int) -> list[str]:
    outputs: list[str] = []
    for output_format in formats:
        path = output_dir / f"{figure_id}.{output_format}"
        save_options: dict[str, object] = {"format": output_format, "metadata": {"Creator": f"{SYSTEM_NAME} experiments/plots", "Title": figure_id}}
        if output_format == "png":
            save_options["dpi"] = dpi
        if output_format == "svg":
            save_options.pop("metadata")
        figure.savefig(path, **save_options)
        outputs.append(path.name)
    return outputs


def _plot_dataset_overview(root: Path) -> tuple[object, dict[str, object]]:
    source = root / "e1" / "raw.json"
    raw = _load_json(source)
    growth = _require_rows(raw, "temporal_growth", source)
    stages = _require_rows(raw, "cleaning_filter_stages", source)
    figure, axes = plt.subplots(1, 2, figsize=(SINGLE_COLUMN, 2.2))

    blocks = [_integer(row, "block", source) for row in growth]
    block_origin = min(blocks)
    offsets = [(block - block_origin) / 1_000_000 for block in blocks]
    axes[0].plot(offsets, [_integer(row, "vertices", source) for row in growth], marker=MARKERS[0], color=COLORS[0], label="Owners")
    axes[0].plot(offsets, [_integer(row, "edges", source) for row in growth], marker=MARKERS[1], color=COLORS[1], label="Directed edges")
    axes[0].set_xlabel("Blocks elapsed (millions)")
    axes[0].set_ylabel("Graph size")
    _finish_axis(axes[0])

    labels = ["1", "2", "3", "4", "5", "6"]
    retained = [_integer(row["after"], "transactions", source) for row in stages]
    axes[1].plot(range(len(retained)), retained, marker=MARKERS[0], color=COLORS[2], label="Retained transactions")
    axes[1].set_yscale("log")
    axes[1].set_xticks(range(len(labels)), labels)
    axes[1].set_xlabel("Filter stage")
    axes[1].set_ylabel("Transactions")
    axes[1].set_ylim(bottom=max(1, min(retained) * 0.7))
    _finish_axis(axes[1])
    _panel_titles(axes, ("Graph growth", "Filtering"))
    _shared_legend(figure, [*axes[0].lines, *axes[1].lines], ["Owners", "Directed edges", "Retained transactions"])
    return figure, {
        "id": "e1_dataset_overview",
        "experiment": "E1",
        "claim": "The evaluation uses a nontrivial real interaction graph whose size grows over the observation window; the cleaning pipeline is explicit and auditable.",
        "caption": "Ethereum-derived ERC-8004 owner-interaction dataset. Left: cumulative graph growth over the measurement window. Right: transactions retained on a logarithmic scale after (1) valid-endpoint checking, (2) market-address removal, (3) owner-pair selection, (4) successful-transaction selection, (5) distinct-owner selection, and (6) positive-value selection.",
        "sources": ["e1/raw.json"],
    }


def _plot_routing_utility(root: Path) -> tuple[object, dict[str, object]]:
    source = _aggregate_csv_source(root, "e2")
    rows = [row for row in _read_csv(source) if row["graph"].startswith("synthetic-") and row["algorithm"] == "capacity-scaling"]
    _require_nonempty(rows, source, "synthetic capacity-scaling rows")
    h_values = sorted({_integer(row, "h_max", source) for row in rows})
    k_values = sorted({_integer(row, "k_max", source) for row in rows})
    sizes = sorted({int(row["graph"].split("-")[-1]) for row in rows})
    largest = max(sizes)
    largest_rows = [row for row in rows if row["graph"] == f"synthetic-{largest}"]
    figure, axes = plt.subplots(1, 2, figsize=(DOUBLE_COLUMN, 2.75))
    for index, k_max in enumerate(k_values):
        selected = [_row_for(largest_rows, source, h_max=h, k_max=k_max) for h in h_values]
        _line_with_ci(axes[0], h_values, selected, "admission_rate", source, COLORS[index % len(COLORS)], MARKERS[index % len(MARKERS)], f"$K_{{\\max}}={k_max}$")
    axes[0].set_ylabel("Admission rate")
    axes[0].set_xlabel("$H_{\\max}$")
    axes[0].set_xticks(h_values)
    left_title = f"Synthetic graph, {largest:,} vertices"
    axes[0].yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value * 100:.0f}%"))
    for index, k_max in enumerate(k_values):
        selected = [_row_for([row for row in rows if row["graph"] == f"synthetic-{size}"], source, h_max=max(h_values), k_max=k_max) for size in sizes]
        _line_with_ci(axes[1], sizes, selected, "admission_rate", source, COLORS[index % len(COLORS)], MARKERS[index % len(MARKERS)], f"$K_{{\\max}}={k_max}$")
    axes[1].set_xscale("log", base=2)
    axes[1].set_xticks(sizes, [str(size) for size in sizes])
    axes[1].get_xaxis().set_major_formatter(ScalarFormatter())
    axes[1].set_xlabel("Synthetic graph vertices")
    axes[1].set_ylabel("Admission rate")
    right_title = f"$H_{{\\max}}={max(h_values)}$"
    axes[1].yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value * 100:.0f}%"))
    for axis in axes:
        axis.set_ylim(0, 1.04)
        _finish_axis(axis)
    _panel_titles(axes, (left_title, right_title))
    _shared_legend(figure, *axes[0].get_legend_handles_labels())
    return figure, {
        "id": "e2_routing_utility",
        "experiment": "E2",
        "claim": "On controlled strongly connected graphs, increasing H_max and K_max improves bounded-routing admission without relying on the sparse observed Ethereum topology.",
        "caption": f"Bounded-routing admission on seeded synthetic graphs. Left: admission versus $H_{{\\max}}$ on the {largest:,}-vertex graph. Right: admission versus graph size at $H_{{\\max}}={max(h_values)}$ for all $K_{{\\max}}$. {_statistical_caption(root)}",
        "sources": [str(source.relative_to(root))],
    }


def _plot_pathfinder_scaling(root: Path) -> tuple[object, dict[str, object]]:
    source = _aggregate_csv_source(root, "e2")
    all_rows = _read_csv(source)
    synthetic = [row for row in all_rows if row["graph"].startswith("synthetic-")]
    _require_nonempty(synthetic, source, "synthetic pathfinder rows")
    max_hops = max(_integer(row, "h_max", source) for row in synthetic)
    max_paths = max(_integer(row, "k_max", source) for row in synthetic)
    h_values = sorted({_integer(row, "h_max", source) for row in synthetic})
    k_values = sorted({_integer(row, "k_max", source) for row in synthetic})
    rows = [row for row in synthetic if _integer(row, "h_max", source) == max_hops and _integer(row, "k_max", source) == max_paths]
    algorithms = [name for name in ("unscaled-bfs", "repeated-widest", "capacity-scaling") if any(row["algorithm"] == name for row in rows)]
    sizes = sorted({int(row["graph"].split("-")[-1]) for row in rows})
    labels = {"capacity-scaling": "Capacity-scaling BFS", "unscaled-bfs": "Unscaled BFS", "repeated-widest": "Repeated widest path"}
    colors = {algorithm: COLORS[index] for index, algorithm in enumerate(("capacity-scaling", "unscaled-bfs", "repeated-widest"))}
    markers = {algorithm: MARKERS[index] for index, algorithm in enumerate(("capacity-scaling", "unscaled-bfs", "repeated-widest"))}
    figure, axes = plt.subplots(1, 2, figsize=(DOUBLE_COLUMN, 2.75))
    maximum_rows = {algorithm: [next(row for row in rows if row["graph"] == f"synthetic-{size}" and row["algorithm"] == algorithm) for size in sizes] for algorithm in algorithms}
    for algorithm in [name for name in algorithms if name != "capacity-scaling"]:
        selected = maximum_rows[algorithm]
        means, lows, highs = _series_with_ci(selected, "p50_latency_us", source, scale=1_000)
        color = colors[algorithm]
        marker = markers[algorithm]
        max_label = f"{labels[algorithm]} ($H_{{\\max}}={max_hops},K_{{\\max}}={max_paths}$)"
        axes[0].plot(sizes, means, marker=marker, color=color, label=max_label)
        axes[0].fill_between(sizes, lows, highs, color=color, alpha=0.13, linewidth=0)
        _line_with_ci(axes[1], sizes, selected, "admission_rate", source, color, marker, max_label)
    comparison_h_max = h_values[len(h_values) // 2]
    comparison_k_max = k_values[len(k_values) // 2]
    comparison_rows = [row for row in synthetic if _integer(row, "h_max", source) == comparison_h_max and _integer(row, "k_max", source) == comparison_k_max]
    missing_comparisons = [f"{algorithm}@synthetic-{size}" for algorithm in algorithms for size in sizes if not any(row["graph"] == f"synthetic-{size}" and row["algorithm"] == algorithm for row in comparison_rows)]
    if missing_comparisons:
        raise FigureDataError(f"{source}: missing middle-bound pathfinder rows ({', '.join(missing_comparisons)}); rerun E2 with the updated comparison configuration")
    for algorithm in [name for name in algorithms if name != "capacity-scaling"]:
        selected = [next(row for row in comparison_rows if row["graph"] == f"synthetic-{size}" and row["algorithm"] == algorithm) for size in sizes]
        comparison_label = f"{labels[algorithm]} ($H_{{\\max}}={comparison_h_max},K_{{\\max}}={comparison_k_max}$)"
        _line_with_ci(axes[1], sizes, selected, "admission_rate", source, colors[algorithm], markers[algorithm], comparison_label, linestyle=":")
    if "capacity-scaling" in maximum_rows:
        selected = maximum_rows["capacity-scaling"]
        means, lows, highs = _series_with_ci(selected, "p50_latency_us", source, scale=1_000)
        max_label = f"Ours ($H_{{\\max}}={max_hops},K_{{\\max}}={max_paths}$)"
        axes[0].plot(sizes, means, marker=markers["capacity-scaling"], color=colors["capacity-scaling"], label=max_label)
        axes[0].fill_between(sizes, lows, highs, color=colors["capacity-scaling"], alpha=0.13, linewidth=0)
        _line_with_ci(axes[1], sizes, selected, "admission_rate", source, colors["capacity-scaling"], markers["capacity-scaling"], max_label)
    comparison = [next(row for row in comparison_rows if row["graph"] == f"synthetic-{size}" and row["algorithm"] == "capacity-scaling") for size in sizes]
    comparison_label = f"Ours ($H_{{\\max}}={comparison_h_max},K_{{\\max}}={comparison_k_max}$)"
    _line_with_ci(axes[1], sizes, comparison, "admission_rate", source, colors["capacity-scaling"], markers["capacity-scaling"], comparison_label, linestyle=":")
    axes[0].set_ylabel("Median pathfinder latency (ms)")
    axes[1].set_ylabel("Admission rate")
    axes[1].set_ylim(0, 1.04)
    axes[1].yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value * 100:.0f}%"))
    handles = [Line2D([], [], color=colors[name], marker=markers[name], linestyle="none") for name in algorithms]
    names = [labels[name] for name in algorithms]
    for style, h, k in (("-", max_hops, max_paths), (":", comparison_h_max, comparison_k_max)):
        handles.append(Line2D([], [], color="#333333", linestyle=style))
        names.append(f"(H, K) = ({h}, {k})")
    for axis in axes:
        axis.set_xscale("log", base=2)
        axis.set_xticks(sizes, [str(size) for size in sizes])
        axis.get_xaxis().set_major_formatter(ScalarFormatter())
        axis.set_xlabel("Synthetic graph vertices")
        _finish_axis(axis)
    _panel_titles(axes, ("Discovery at maximum bounds", "Admission at both bounds"))
    _shared_legend(figure, handles, names)
    return figure, {
        "id": "e2_pathfinder_scaling",
        "experiment": "E2",
        "claim": "The power-of-two threshold strategy exposes the latency--admission tradeoff relative to an unscaled BFS ablation and a repeated-widest-path baseline.",
        "caption": f"Pathfinder ablation at the maximum bounds $(H_{{\\max}},K_{{\\max}})=({max_hops},{max_paths})$, with dotted middle-bound comparisons at $(H_{{\\max}},K_{{\\max}})=({comparison_h_max},{comparison_k_max})$. Left: median discovery latency at the maximum bounds. Right: admission rate on identical requests at both bounds. Colors identify algorithms and line styles identify bounds. {_statistical_caption(root)}",
        "sources": [str(source.relative_to(root))],
    }


def _plot_routing_pathfinder_combined(root: Path) -> tuple[object, dict[str, object]]:
    source = _aggregate_csv_source(root, "e2")
    all_rows = _read_csv(source)
    synthetic = [row for row in all_rows if row["graph"].startswith("synthetic-")]
    utility_rows = [row for row in synthetic if row["algorithm"] == "capacity-scaling"]
    _require_nonempty(utility_rows, source, "synthetic capacity-scaling rows")
    h_values = sorted({_integer(row, "h_max", source) for row in utility_rows})
    k_values = sorted({_integer(row, "k_max", source) for row in utility_rows})
    sizes = sorted({int(row["graph"].split("-")[-1]) for row in utility_rows})
    largest = max(sizes)
    max_hops = max(h_values)
    max_paths = max(k_values)
    comparison_h_max = h_values[len(h_values) // 2]
    comparison_k_max = k_values[len(k_values) // 2]
    figure, axes = plt.subplots(1, 4, figsize=(FOUR_PANELS, 2.8), gridspec_kw={"width_ratios": (1.05, 1.2, 1.2, 1.2)})
    latency_axis = axes[3]
    admission_axis = axes[2]

    largest_rows = [row for row in utility_rows if row["graph"] == f"synthetic-{largest}"]
    for index, k_max in enumerate(k_values):
        selected = [_row_for(largest_rows, source, h_max=h_max, k_max=k_max) for h_max in h_values]
        _line_with_ci(axes[0], h_values, selected, "admission_rate", source, COLORS[index % len(COLORS)], MARKERS[index % len(MARKERS)], f"$K_{{\\max}}={k_max}$")
        selected = [_row_for([row for row in utility_rows if row["graph"] == f"synthetic-{size}"], source, h_max=max_hops, k_max=k_max) for size in sizes]
        _line_with_ci(axes[1], sizes, selected, "admission_rate", source, COLORS[index % len(COLORS)], MARKERS[index % len(MARKERS)], f"$K_{{\\max}}={k_max}$")
    axes[0].set_xlabel("$H_{\\max}$")
    axes[0].set_ylabel("Admission rate", labelpad=0)
    axes[0].set_xticks(h_values)
    axes[1].set_xlabel("Graph vertices")
    axes[1].set_ylabel("Admission rate", labelpad=0)

    maximum_rows = [row for row in synthetic if _integer(row, "h_max", source) == max_hops and _integer(row, "k_max", source) == max_paths]
    algorithms = [name for name in ("unscaled-bfs", "repeated-widest", "capacity-scaling") if any(row["algorithm"] == name for row in maximum_rows)]
    algorithm_labels = {"capacity-scaling": "Capacity-scaling BFS (Ours)", "unscaled-bfs": "Unscaled BFS", "repeated-widest": "Repeated Widest"}
    algorithm_colors = {algorithm: COLORS[index] for index, algorithm in enumerate(("capacity-scaling", "unscaled-bfs", "repeated-widest"))}
    algorithm_markers = {algorithm: MARKERS[index] for index, algorithm in enumerate(("capacity-scaling", "unscaled-bfs", "repeated-widest"))}
    maximum_by_algorithm = {algorithm: [next(row for row in maximum_rows if row["graph"] == f"synthetic-{size}" and row["algorithm"] == algorithm) for size in sizes] for algorithm in algorithms}
    comparison_rows = [row for row in synthetic if _integer(row, "h_max", source) == comparison_h_max and _integer(row, "k_max", source) == comparison_k_max]
    missing_comparisons = [f"{algorithm}@synthetic-{size}" for algorithm in algorithms for size in sizes if not any(row["graph"] == f"synthetic-{size}" and row["algorithm"] == algorithm for row in comparison_rows)]
    if missing_comparisons:
        raise FigureDataError(f"{source}: missing middle-bound pathfinder rows ({', '.join(missing_comparisons)}); rerun E2 with the updated comparison configuration")
    for algorithm in [name for name in algorithms if name != "capacity-scaling"]:
        selected = maximum_by_algorithm[algorithm]
        means, lows, highs = _series_with_ci(selected, "p50_latency_us", source, scale=1_000)
        latency_axis.plot(sizes, means, marker=algorithm_markers[algorithm], color=algorithm_colors[algorithm], label=algorithm_labels[algorithm])
        latency_axis.fill_between(sizes, lows, highs, color=algorithm_colors[algorithm], alpha=0.13, linewidth=0)
        _line_with_ci(admission_axis, sizes, selected, "admission_rate", source, algorithm_colors[algorithm], algorithm_markers[algorithm], algorithm_labels[algorithm])
        comparison = [next(row for row in comparison_rows if row["graph"] == f"synthetic-{size}" and row["algorithm"] == algorithm) for size in sizes]
        _line_with_ci(admission_axis, sizes, comparison, "admission_rate", source, algorithm_colors[algorithm], algorithm_markers[algorithm], algorithm_labels[algorithm], linestyle=":")
    if "capacity-scaling" in maximum_by_algorithm:
        selected = maximum_by_algorithm["capacity-scaling"]
        means, lows, highs = _series_with_ci(selected, "p50_latency_us", source, scale=1_000)
        latency_axis.plot(sizes, means, marker=algorithm_markers["capacity-scaling"], color=algorithm_colors["capacity-scaling"], label=algorithm_labels["capacity-scaling"])
        latency_axis.fill_between(sizes, lows, highs, color=algorithm_colors["capacity-scaling"], alpha=0.13, linewidth=0)
        _line_with_ci(admission_axis, sizes, selected, "admission_rate", source, algorithm_colors["capacity-scaling"], algorithm_markers["capacity-scaling"], algorithm_labels["capacity-scaling"])
        comparison = [next(row for row in comparison_rows if row["graph"] == f"synthetic-{size}" and row["algorithm"] == "capacity-scaling") for size in sizes]
        _line_with_ci(admission_axis, sizes, comparison, "admission_rate", source, algorithm_colors["capacity-scaling"], algorithm_markers["capacity-scaling"], algorithm_labels["capacity-scaling"], linestyle=":")
    latency_axis.set_xlabel("Graph vertices")
    latency_axis.set_ylabel("Median latency (ms)", labelpad=0)
    admission_axis.set_xlabel("Graph vertices")
    admission_axis.set_ylabel("Admission rate", labelpad=0)
    compact_ticks = [size for size in sizes if size in {128, 512, 2048, 8192}]
    compact_labels = [str(size) if size < 1_000 else f"{size // 1_024}K" for size in compact_ticks]
    for axis in (axes[1], axes[2], axes[3]):
        axis.set_xscale("log", base=2)
        axis.set_xticks(compact_ticks, compact_labels)
        axis.get_xaxis().set_major_formatter(ScalarFormatter())
    for axis in (axes[0], axes[1], admission_axis):
        axis.set_ylim(0, 1.04)
        axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value * 100:.0f}%"))
    for axis in axes:
        _finish_axis(axis)
    k_handles, k_labels = axes[0].get_legend_handles_labels()
    method_handles, method_labels = latency_axis.get_legend_handles_labels()
    _panel_titles(axes, (
        f"Routing on {largest:,} vertices",
        f"Routing at H = {max_hops}",
        "Algorithm admission",
        f"Latency at (H, K) = ({max_hops}, {max_paths})",
    ))
    for style, h, k in (("-", max_hops, max_paths), (":", comparison_h_max, comparison_k_max)):
        method_handles.append(Line2D([], [], color="#333333", linestyle=style))
        method_labels.append(f"({h}, {k})")
    _shared_legend(figure, k_handles + method_handles, k_labels + method_labels)
    return figure, {
        "id": "e2_routing_pathfinder_combined",
        "experiment": "E2",
        "claim": "Bounded-routing parameters determine admission, while off-chain pathfinder choices expose a separate discovery-cost and utility tradeoff.",
        "caption": f"Routing utility and pathfinder scaling on seeded synthetic graphs. Left-to-right: admission versus H_max on the {largest:,}-vertex graph; admission versus graph size at H_max={max_hops}; algorithm admission at maximum bounds (solid) and middle bounds ({comparison_h_max},{comparison_k_max}) (dotted); and median pathfinder latency at (H_max,K_max)=({max_hops},{max_paths}). {_statistical_caption(root)}",
        "sources": [str(source.relative_to(root))],
    }


def _plot_observed_routing(root: Path) -> tuple[object, dict[str, object]]:
    source = _aggregate_csv_source(root, "e2")
    summary_source = root / "e2" / "summary.json"
    all_rows = _read_csv(source)
    summary = _load_json(summary_source)
    if not isinstance(summary, Mapping):
        raise FigureDataError(f"{summary_source}: expected a JSON object")
    observed = [row for row in all_rows if row["graph"] == "observed"]
    observed_graphs = [g for g in summary["graphs"] if g["graph"] == "observed"]
    utility_rows = [row for row in observed if row["algorithm"] == "capacity-scaling"]
    _require_nonempty(utility_rows, source, "Ethereum-derived capacity-scaling rows")
    _require_nonempty(observed_graphs, summary_source, "Ethereum-derived graph metadata")
    h_values = sorted({_integer(row, "h_max", source) for row in utility_rows})
    k_values = sorted({_integer(row, "k_max", source) for row in utility_rows})
    observed_algorithm_k_max = int(summary.get("observed_algorithm_k_max") or k_values[len(k_values) // 2])
    if observed_algorithm_k_max not in k_values:
        raise FigureDataError(f"{source}: Ethereum-derived rows do not contain K_max={observed_algorithm_k_max}")
    observed_vertices = _integer(observed_graphs[0], "vertices", summary_source)
    algorithms = ("capacity-scaling", "unscaled-bfs", "repeated-widest")
    algorithm_labels = {"capacity-scaling": "Capacity-scaling (ours)", "unscaled-bfs": "Unscaled BFS", "repeated-widest": "Repeated Widest"}
    algorithm_colors = {algorithm: COLORS[index] for index, algorithm in enumerate(algorithms)}
    algorithm_markers = {algorithm: MARKERS[index] for index, algorithm in enumerate(algorithms)}
    figure, axes = plt.subplots(1, 4, figsize=(FOUR_PANELS, 3.1), gridspec_kw={"width_ratios": (1.05, 1.2, 1.2, 1.2)})
    representative_bounds = ((h_values[0], k_values[0]), (h_values[len(h_values) // 2], observed_algorithm_k_max), (h_values[-1], k_values[-1]))
    outcomes = (("admission_rate", "Admitted", COLORS[0]), ("topology_feasible_rejection_rate", "Bound-rejected", COLORS[1]), ("topology_infeasible_rate", "Topology-infeasible", "#bdbdbd"))
    bottom = [0.0] * len(representative_bounds)
    positions = list(range(len(representative_bounds)))
    for metric, label, color in outcomes:
        values = [_metric_interval(_row_for(utility_rows, source, h_max=h_max, k_max=k_max), metric, source)[0] for h_max, k_max in representative_bounds]
        axes[0].bar(positions, values, bottom=bottom, color=color, label=label, width=0.72, edgecolor="white", linewidth=0.35)
        bottom = [previous + value for previous, value in zip(bottom, values)]
    axes[0].set_xticks(positions, [f"({h_max},{k_max})" for h_max, k_max in representative_bounds])
    axes[0].set_xlabel("$(H_{\\max},K_{\\max})$")
    axes[0].set_ylabel("Fraction of requests")
    for index, k_max in enumerate(k_values):
        selected = [_row_for(utility_rows, source, h_max=h_max, k_max=k_max) for h_max in h_values]
        _line_with_ci(axes[1], h_values, selected, "admission_rate", source, COLORS[index % len(COLORS)], MARKERS[index % len(MARKERS)], f"$K_{{\\max}}={k_max}$")
        _line_with_ci(axes[2], h_values, selected, "topology_feasible_admission_rate", source, COLORS[index % len(COLORS)], MARKERS[index % len(MARKERS)], f"$K_{{\\max}}={k_max}$")
    feasibility_ceiling = _metric_interval(_row_for(utility_rows, source, h_max=h_values[0], k_max=k_values[0]), "topology_feasibility_rate", source)[0]
    axes[1].axhline(feasibility_ceiling, color="#555555", linestyle="--", linewidth=1.0, label="Feasible")
    for algorithm in algorithms:
        algorithm_rows = [row for row in observed if row["algorithm"] == algorithm]
        selected = [_row_for(algorithm_rows, source, h_max=h_max, k_max=observed_algorithm_k_max) for h_max in h_values]
        _line_with_ci(axes[3], h_values, selected, "topology_feasible_admission_rate", source, algorithm_colors[algorithm], algorithm_markers[algorithm], algorithm_labels[algorithm])
    for axis in axes[1:]:
        axis.set_xlabel("$H_{\\max}$")
        axis.set_xticks(h_values)
    axes[1].set_ylabel("Overall admission")
    for axis in axes[2:]:
        axis.set_ylabel("Admission among\nfeasible requests")
    for axis in axes:
        axis.set_ylim(0, 1.05)
        axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value * 100:.0f}%"))
        _finish_axis(axis)
    _panel_titles(axes, ("Request outcomes", "Overall admission", "Bounded-routing utility", f"Pathfinders at K = {observed_algorithm_k_max}"))
    for axis, columns in zip(axes, (1, 2, 2, 1), strict=True):
        _panel_legend(axis, columns)
    figure.tight_layout(w_pad=1.25, pad=0.7)
    return figure, {
        "id": "e2_observed_routing",
        "experiment": "E2",
        "claim": "Separating topology-infeasible requests from bounded-route rejections shows both end-to-end admission and the utility retained by the protocol bounds on the Ethereum-derived graph.",
        "caption": f"Routing outcomes on the {observed_vertices:,}-vertex Ethereum-derived graph. Left-to-right: request outcomes at representative bounds; overall admission versus H_max, including the topology-feasible ceiling; admission among topology-feasible requests; and topology-feasible admission for the three pathfinders at K_max={observed_algorithm_k_max}. {_statistical_caption(root)}",
        "sources": [str(source.relative_to(root)), str(summary_source.relative_to(root))],
    }


def _plot_sybil_exposure(root: Path) -> tuple[object, dict[str, object]]:
    source = root / "e3" / "raw.json"
    rows = _require_rows(_load_json(source), "rows", source)
    synthetic_rows = [row for row in rows if row.get("topology", "synthetic") == "synthetic"]
    observed_rows = [row for row in rows if row.get("topology") == "observed"]
    if not synthetic_rows:
        raise FigureDataError(f"{source}: E3 synthetic rows are missing")
    if not observed_rows:
        raise FigureDataError(f"{source}: E3 observed-topology rows are missing; rerun E3 with observed_topology.enabled=true")
    sybil_counts = sorted({_integer(row, "sybil_identities", source) for row in synthetic_rows})
    trustweir: list[float] = []
    baseline: list[float] = []
    for count in sybil_counts:
        selected = [row for row in synthetic_rows if _integer(row, "sybil_identities", source) == count]
        trustweir_values = {_number_any(row, ("reagent_exposure", "trustweir_exposure"), source) / _number(row, "honest_to_adversarial_cut_capacity", source) for row in selected}
        baseline_values = {_number(row, "feedback_count_baseline_exposure", source) / _number(row, "honest_to_adversarial_cut_capacity", source) for row in selected}
        if len(trustweir_values) != 1 or len(baseline_values) != 1:
            raise FigureDataError(f"{source}: normalized E3 results do not collapse across cut capacities")
        trustweir.append(trustweir_values.pop())
        baseline.append(baseline_values.pop())
    observed_counts = sorted({_integer(row, "sybil_identities", source) for row in observed_rows})
    observed_trustweir: list[float] = []
    observed_baseline: list[float] = []
    observed_trustweir_low: list[float] = []
    observed_trustweir_high: list[float] = []
    observed_baseline_low: list[float] = []
    observed_baseline_high: list[float] = []
    for count in observed_counts:
        selected = [row for row in observed_rows if _integer(row, "sybil_identities", source) == count]
        trustweir_values = [_number_any(row, ("reagent_exposure", "trustweir_exposure"), source) / 10**18 for row in selected]
        baseline_values = [_number(row, "feedback_count_baseline_exposure", source) / 10**18 for row in selected]
        observed_trustweir.append(sum(trustweir_values) / len(trustweir_values))
        observed_baseline.append(sum(baseline_values) / len(baseline_values))
        observed_trustweir_low.append(min(trustweir_values))
        observed_trustweir_high.append(max(trustweir_values))
        observed_baseline_low.append(min(baseline_values))
        observed_baseline_high.append(max(baseline_values))
    figure, axes = plt.subplots(1, 2, figsize=(SINGLE_COLUMN, 2.35), sharex=True)
    axes[0].plot(observed_counts, observed_baseline, marker=MARKERS[1], color=COLORS[1], linestyle="--", label="Global-Count/Volume")
    axes[0].fill_between(observed_counts, observed_baseline_low, observed_baseline_high, color=COLORS[1], alpha=0.12, linewidth=0)
    axes[0].plot(observed_counts, observed_trustweir, marker=MARKERS[0], color=COLORS[0], label=SYSTEM_NAME)
    axes[0].fill_between(observed_counts, observed_trustweir_low, observed_trustweir_high, color=COLORS[0], alpha=0.12, linewidth=0)
    axes[0].set_xscale("log")
    axes[0].set_yscale("log")
    axes[0].set_ylabel("Exposure (ETH)")
    axes[1].plot(sybil_counts, baseline, marker=MARKERS[1], linestyle="--", color=COLORS[1], label="Global-Count/Volume")
    axes[1].plot(sybil_counts, trustweir, marker=MARKERS[0], color=COLORS[0], label=SYSTEM_NAME)
    axes[1].set_yscale("log")
    axes[1].set_ylabel("Exposure / cut capacity")
    for axis in axes:
        axis.set_xlabel("Adversarial identities")
        _finish_axis(axis, "both")
    _panel_titles(axes, ("Ethereum-derived", "Synthetic"))
    _shared_legend(figure, *axes[0].get_legend_handles_labels())
    return figure, {
        "id": "e3_sybil_exposure",
        "experiment": "E3",
        "claim": "Receiver exposure is bounded by honest-to-adversarial cut capacity and is invariant to the number of identities behind that cut.",
        "caption": f"Sybil-region exposure under two scales. Left: absolute exposure in ETH using the observed Ethereum-derived interaction-value edge-weight proxy; lines are means across selected regions and bands span their minimum--maximum values. Right: controlled synthetic graphs normalized by the honest-to-adversarial cut. {SYSTEM_NAME} remains constant with the number of identities, whereas the feedback-count and transaction-volume baselines grow linearly.",
        "sources": ["e3/raw.json"],
    }


def _plot_depletion_amplification(root: Path) -> tuple[object, dict[str, object]]:
    source = root / "e4" / "raw.json"
    rows = _require_rows(_load_json(source), "rows", source)
    synthetic_rows = [row for row in rows if row.get("topology", "synthetic") == "synthetic"]
    observed_rows = [row for row in rows if row.get("topology") == "observed"]
    if not synthetic_rows:
        raise FigureDataError(f"{source}: E4 synthetic rows are missing")
    if not observed_rows:
        raise FigureDataError(f"{source}: E4 observed-topology rows are missing; rerun E4 with observed_topology.enabled=true")
    h_values = sorted({_integer(row, "h_max", source) for row in synthetic_rows})
    measured = []
    bounds = []
    for h_max in h_values:
        matching = [row for row in synthetic_rows if _integer(row, "h_max", source) == h_max]
        amplifications = {_number(row, "amplification", source) for row in matching}
        formal_bounds = {_number(row, "formal_bound", source) for row in matching}
        if len(amplifications) != 1 or len(formal_bounds) != 1:
            raise FigureDataError(f"{source}: E4 amplification varies with resource composition for H_max={h_max}")
        measured.append(amplifications.pop())
        bounds.append(formal_bounds.pop())
    observed_h = sorted({_integer(row, "h_max", source) for row in observed_rows if row.get("sweep") == "hop"})
    observed_h_mean = []
    observed_h_low = []
    observed_h_high = []
    for h_max in observed_h:
        values = [_number(row, "amplification", source) for row in observed_rows if row.get("sweep") == "hop" and _integer(row, "h_max", source) == h_max]
        observed_h_mean.append(sum(values) / len(values))
        observed_h_low.append(min(values))
        observed_h_high.append(max(values))
    expenditure_rows = [row for row in observed_rows if row.get("sweep") == "expenditure"]
    observed_attackers = sorted({_integer(row, "attacker", source) for row in expenditure_rows})
    figure, axes_grid = plt.subplots(1, 4, figsize=(FOUR_PANELS, 3.1))
    axes = tuple(axes_grid)
    observed_bound_axis, observed_scaling_axis, synthetic_bound_axis, synthetic_scaling_axis = axes
    observed_bound_axis.plot(observed_h, [value - 1 for value in observed_h], marker=MARKERS[1], color=COLORS[1], linestyle="--", label="Formal bound $H_{\\max}-1$")
    observed_bound_axis.plot(observed_h, observed_h_mean, marker=MARKERS[2], color=COLORS[0], label="Ethereum-derived mean")
    observed_bound_axis.fill_between(observed_h, observed_h_low, observed_h_high, color=COLORS[0], alpha=0.12, linewidth=0)
    observed_bound_axis.set_xlabel("$H_{\\max}$")
    observed_bound_axis.set_ylabel("Amplification")
    observed_bound_axis.set_xticks(observed_h)
    _finish_axis(observed_bound_axis)

    synthetic_bound_axis.plot(h_values, bounds, marker=MARKERS[1], color=COLORS[1], linestyle="--", label="Formal bound $H_{\\max}-1$")
    synthetic_bound_axis.plot(h_values, measured, marker=MARKERS[0], color=COLORS[0], label="Constructed attack")
    synthetic_bound_axis.set_xlabel("$H_{\\max}$")
    synthetic_bound_axis.set_ylabel("Amplification")
    synthetic_bound_axis.set_xticks(h_values)
    _finish_axis(synthetic_bound_axis)

    resources = sorted({_integer(row, "gross_payment_expenditure", source) for row in synthetic_rows})
    synthetic_h_curves = [h_max for h_max in (2, 4, 8, 16) if h_max in h_values]
    for index, h_max in enumerate(synthetic_h_curves):
        values = []
        for resource in resources:
            matching = [row for row in synthetic_rows if _integer(row, "h_max", source) == h_max and _integer(row, "gross_payment_expenditure", source) == resource]
            depletions = {_number(row, "depleted_honest_capacity", source) for row in matching}
            if len(depletions) != 1:
                raise FigureDataError(f"{source}: E4 depletion varies with ingress composition for H_max={h_max}, resource={resource}")
            values.append(depletions.pop())
        synthetic_scaling_axis.plot(resources, values, marker=MARKERS[index], color=COLORS[index], label=f"$H_{{\\max}}={h_max}$")
    synthetic_scaling_axis.set_xscale("log")
    synthetic_scaling_axis.set_yscale("log")
    synthetic_scaling_axis.set_xlabel("Gross payment")
    synthetic_scaling_axis.set_ylabel("$D_H$")
    _finish_axis(synthetic_scaling_axis, "both")
    ingress_values = [_number(row, "gross_payment_expenditure", source) / 10**18 for row in expenditure_rows]
    max_bound = max((_number(row, "formal_bound", source) for row in expenditure_rows), default=1.0)
    for index, attacker in enumerate(observed_attackers):
        selected = sorted((row for row in expenditure_rows if _integer(row, "attacker", source) == attacker), key=lambda row: _number(row, "gross_payment_expenditure", source))
        ingress = [_number(row, "gross_payment_expenditure", source) / 10**18 for row in selected]
        depleted = [_number(row, "depleted_honest_capacity", source) / 10**18 for row in selected]
        observed_scaling_axis.plot(ingress, depleted, marker=MARKERS[index % len(MARKERS)], color=COLORS[index % len(COLORS)], label=f"A{index + 1}")
    if ingress_values:
        lower_ingress, upper_ingress = min(ingress_values), max(ingress_values)
        observed_scaling_axis.plot([lower_ingress, upper_ingress], [max_bound * lower_ingress, max_bound * upper_ingress], color=COLORS[6], linestyle="--", label="$H_{\\max}-1$ bound")
    observed_scaling_axis.set_xscale("log")
    observed_scaling_axis.set_yscale("log")
    observed_scaling_axis.set_xlabel("Gross payment (ETH)")
    observed_scaling_axis.set_ylabel("$D_H$ (ETH)")
    _finish_axis(observed_scaling_axis)
    _panel_titles(axes, ("Observed bound", "Observed scaling", "Synthetic bound", "Synthetic scaling"))
    for axis, columns in zip(axes, (1, 2, 1, 2), strict=True):
        _panel_legend(axis, columns)
    figure.tight_layout(w_pad=1.25, pad=0.7)
    return figure, {
        "id": "e4_depletion_amplification",
        "experiment": "E4",
        "claim": "Honest-capacity depletion scales linearly with gross adversarial-to-honest payment expenditure and remains below the tight H_max-1 amplification bound.",
        "caption": "Gross-payment-bounded depletion amplification in Ethereum-derived and controlled topologies, shown left-to-right. (a) Ethereum-derived high-outdegree attackers remain below the formal H_max-1 bound across reachable route lengths. (b) Ethereum-derived depleted capacity D_H versus gross paid ingress acquisition expenditure. (c) The synthetic worst-case route attains the exact H_max-1 bound. (d) Synthetic honest-capacity depletion scales linearly with gross payment expenditure.",
        "sources": ["e4/raw.json"],
    }


def _plot_topology_robustness(root: Path) -> tuple[object, dict[str, object]]:
    source = _aggregate_csv_source(root, "e5")
    rows = _read_csv(source)
    _require_nonempty(rows, source, "E5 aggregate rows")
    synthetic_names = sorted({row["graph"] for row in rows if row["graph"].startswith("synthetic-")}, key=lambda value: int(value.split("-")[-1]))
    _require_nonempty(synthetic_names, source, "E5 synthetic graphs")
    selected_names = ("observed", synthetic_names[-1])
    figure, axes = plt.subplots(1, 3, figsize=(DOUBLE_COLUMN, 2.65))
    for axis, graph_name in zip(axes[:2], selected_names, strict=True):
        selected = sorted((row for row in rows if row["graph"] == graph_name), key=lambda row: _number(row, "depleted_edge_fraction", source))
        fractions = [_number(row, "depleted_edge_fraction", source) * 100 for row in selected]
        targeted_mean, targeted_fraction_low, targeted_fraction_high = _series_with_ci(selected, "targeted_reachable_fraction", source)
        random_mean, random_fraction_low, random_fraction_high = _series_with_ci(selected, "random_mean_reachable_fraction", source)
        targeted = [(1 - value) * 100 for value in targeted_mean]
        targeted_low = [max(0, (1 - value) * 100) for value in targeted_fraction_high]
        targeted_high = [min(100, (1 - value) * 100) for value in targeted_fraction_low]
        random_values = [(1 - value) * 100 for value in random_mean]
        random_low = [max(0, (1 - value) * 100) for value in random_fraction_high]
        random_high = [min(100, (1 - value) * 100) for value in random_fraction_low]
        axis.plot(fractions, targeted, marker=MARKERS[1], color=COLORS[1], label="High-betweenness")
        axis.fill_between(fractions, targeted_low, targeted_high, color=COLORS[1], alpha=0.12, linewidth=0)
        axis.plot(fractions, random_values, marker=MARKERS[0], color=COLORS[0], label="Random")
        axis.fill_between(fractions, random_low, random_high, color=COLORS[0], alpha=0.12, linewidth=0)
        axis.set_xscale("log")
        axis.set_xlabel("Directed edges depleted")
        axis.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}%"))
        axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}%"))
        _finish_axis(axis)
    axes[0].set_ylim(0, 80)
    synthetic_maximum = max(line.get_ydata().max() for line in axes[1].lines)
    axes[1].set_ylim(0, max(1.0, synthetic_maximum * 1.18))

    target_fraction = 0.01
    synthetic_rows = [row for row in rows if row["graph"].startswith("synthetic-")]
    sizes = sorted({int(row["graph"].split("-")[-1]) for row in synthetic_rows})
    selected = [min((row for row in synthetic_rows if row["graph"] == f"synthetic-{size}"), key=lambda row: abs(_number(row, "depleted_edge_fraction", source) - target_fraction)) for size in sizes]
    targeted_mean, targeted_fraction_low, targeted_fraction_high = _series_with_ci(selected, "targeted_reachable_fraction", source)
    random_mean, random_fraction_low, random_fraction_high = _series_with_ci(selected, "random_mean_reachable_fraction", source)
    targeted = [(1 - value) * 100 for value in targeted_mean]
    targeted_low = [max(0, (1 - value) * 100) for value in targeted_fraction_high]
    targeted_high = [min(100, (1 - value) * 100) for value in targeted_fraction_low]
    random_values = [(1 - value) * 100 for value in random_mean]
    random_low = [max(0, (1 - value) * 100) for value in random_fraction_high]
    random_high = [min(100, (1 - value) * 100) for value in random_fraction_low]
    axes[2].plot(sizes, targeted, marker=MARKERS[1], color=COLORS[1], label="High-betweenness")
    axes[2].fill_between(sizes, targeted_low, targeted_high, color=COLORS[1], alpha=0.12, linewidth=0)
    axes[2].plot(sizes, random_values, marker=MARKERS[0], color=COLORS[0], label="Random")
    axes[2].fill_between(sizes, random_low, random_high, color=COLORS[0], alpha=0.12, linewidth=0)
    axes[2].set_xscale("log", base=2)
    axes[2].set_xticks(sizes, [str(size) for size in sizes])
    axes[2].get_xaxis().set_major_formatter(ScalarFormatter())
    axes[2].set_xlabel("Synthetic graph vertices")
    axes[2].set_ylim(0, max(targeted_high) * 1.18)
    axes[2].yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:.1f}%"))
    _finish_axis(axes[2])

    axes[0].set_ylabel("Reachable ordered\npairs lost")
    _panel_titles(axes, ("Ethereum-derived", f"Synthetic ({synthetic_names[-1].split('-')[-1]} vertices)", "Scaling at ~1% depletion"))
    _shared_legend(figure, *axes[0].get_legend_handles_labels())
    return figure, {
        "id": "e5_topology_robustness",
        "experiment": "E5",
        "claim": "Equal-budget depletion is topology-sensitive on both observed and synthetic graphs, while synthetic connectivity reveals whether the observed graph's central-edge vulnerability is structural or a consequence of sparsity.",
        "caption": f"Topology sensitivity under equal unit-capacity depletion budgets. Left: the observed graph. Middle: the {synthetic_names[-1].split('-')[-1]}-vertex synthetic graph. Right: synthetic-size scaling after depleting approximately 1% of directed edges. Panels use independent percentage scales. {_statistical_caption(root)}",
        "sources": [str(source.relative_to(root))],
    }


def _plot_route_admission_gas(root: Path) -> tuple[object, dict[str, object]]:
    source = root / "e6" / "raw.json"
    summary_source = root / "e6" / "summary.json"
    raw = _load_json(source)
    summary = _load_json(summary_source)
    rows = _require_rows(raw, "route_rows", source)
    budget = _number(summary, "transaction_gas_budget", summary_source)
    normalized_rows = [{**row, "aggregation": row.get("aggregation", "canonical")} for row in rows]
    available_methods = {str(row["aggregation"]) for row in normalized_rows}
    preferred_methods = (
        "quadratic-store",
        "canonical-store",
        "canonical-commit",
        "baseline-quadratic",
        "baseline-canonical",
        "canonical",
    )
    methods = tuple(method for method in preferred_methods if method in available_methods)
    normalized_rows = [row for row in normalized_rows if row["aggregation"] in methods]
    if not normalized_rows:
        raise ValueError(f"{source} predates the three-series E6 comparison; rerun E6 before plotting")
    comparison_k = tuple(int(value) for value in summary.get("comparison_k_max", [1]))
    comparison_h = tuple(int(value) for value in summary.get("comparison_h_max", [max(_integer(row, "hops_per_path", source) for row in normalized_rows)]))
    figure, axes = plt.subplots(1, 3, figsize=(9.0, 2.85), sharey=True)
    baseline_rows = raw.get("baseline_rows", [])
    baseline_by_variant = {
        str(row.get("variant")): row
        for row in baseline_rows
        if isinstance(row, Mapping) and bool(row.get("status"))
    } if isinstance(baseline_rows, list) else {}
    baseline_specs = (
        ("transferFrom-zero-balance-unlimited-allowance", "ERC-20 transferFrom", "#9C6B1F", "--"),
        # ("deadline-receipt-payment", "Deadline receipt", "#666666", "-.")
    )
    baselines = tuple(
        (label, _number(baseline_by_variant[variant], "gas_used", source) / 1_000_000, color, linestyle)
        for variant, label, color, linestyle in baseline_specs
        if variant in baseline_by_variant
    )
    method_handles = [Line2D([], [], color=COLORS[index % len(COLORS)], linestyle=_e6_method_linestyle(method), linewidth=1.45, label=_e6_method_label(method)) for index, method in enumerate(methods)]
    baseline_handles = [Line2D([], [], color=color, linestyle=linestyle, linewidth=1.0, label=label) for label, _value, color, linestyle in baselines]
    for method_index, method in enumerate(methods):
        for marker_index, path_count in enumerate(comparison_k):
            series = sorted((row for row in normalized_rows if row["aggregation"] == method and row["case"] == "hop-scaling" and _integer(row, "path_count", source) == path_count), key=lambda row: _integer(row, "hops_per_path", source))
            _plot_gas_series(axes[0], series, source, "hops_per_path", COLORS[method_index % len(COLORS)], MARKERS[marker_index % len(MARKERS)], _e6_method_label(method, f"$K_{{\\max}}={path_count}$"), _e6_method_linestyle(method))
    axes[0].set_xlabel("Hops")
    axes[0].set_ylabel("Route-admission gas\n(millions)", labelpad=3)
    axes[0].set_xticks(sorted({_integer(row, "hops_per_path", source) for row in normalized_rows if row["case"] == "hop-scaling"}))
    axes[0].legend([Line2D([], [], color="#333333", marker=MARKERS[index % len(MARKERS)], linestyle="none", label=f"$K_{{\\max}}={value}$") for index, value in enumerate(comparison_k)], [f"$K_{{\\max}}={value}$" for value in comparison_k], loc="lower center", bbox_to_anchor=(0.5, 1), ncol=3, handlelength=0.8, borderaxespad=3)

    for method_index, method in enumerate(methods):
        for marker_index, hops in enumerate(comparison_h):
            series = sorted((row for row in normalized_rows if row["aggregation"] == method and row["case"] == "unique" and _integer(row, "hops_per_path", source) == hops), key=lambda row: _integer(row, "path_count", source))
            _plot_gas_series(axes[1], series, source, "path_count", COLORS[method_index % len(COLORS)], MARKERS[marker_index % len(MARKERS)], _e6_method_label(method, f"$H_{{\\max}}={hops}$"), _e6_method_linestyle(method))
    axes[1].set_xlabel("Paths")
    axes[1].set_xticks(sorted({_integer(row, "path_count", source) for row in normalized_rows if row["case"] == "unique"}))
    axes[1].legend([Line2D([], [], color="#333333", marker=MARKERS[index % len(MARKERS)], linestyle="none", label=f"$H_{{\\max}}={value}$") for index, value in enumerate(comparison_h)], [f"$H_{{\\max}}={value}$" for value in comparison_h], loc="lower center", bbox_to_anchor=(0.5, 1), ncol=3, handlelength=0.8, borderaxespad=3)
    maximum = max(_number(row, "gas_used", source) for row in normalized_rows) / 1_000_000
    failed = sum(1 for row in normalized_rows if not bool(row.get("status", True)))
    budget_millions = budget / 1_000_000
    _finish_axis(axes[1])

    maximum_hops = max(_integer(row, "hops_per_path", source) for row in normalized_rows if row["case"] in {"unique", "overlap"})
    for method_index, method in enumerate(methods):
        for topology_index, case in enumerate(("unique", "overlap")):
            series = sorted((row for row in normalized_rows if row["aggregation"] == method and row["case"] == case and _integer(row, "hops_per_path", source) == maximum_hops), key=lambda row: _integer(row, "path_count", source))
            topology_label = "disjoint" if case == "unique" else "shared"
            _plot_gas_series(axes[2], series, source, "path_count", COLORS[method_index % len(COLORS)], MARKERS[topology_index], f"{_e6_method_label(method)} / {topology_label}", _e6_method_linestyle(method))
    axes[2].set_xlabel(f"Paths ($H={maximum_hops}$)")
    axes[2].set_xticks(sorted({_integer(row, "path_count", source) for row in normalized_rows if row["case"] in {"unique", "overlap"} and _integer(row, "hops_per_path", source) == maximum_hops}))
    axes[2].legend([Line2D([], [], color="#333333", marker=MARKERS[index], linestyle="none", label=label) for index, label in enumerate(("Disjoint", "Shared"))], ("Disjoint", "Shared"), loc="lower center", bbox_to_anchor=(0.5, 1), ncol=3, handlelength=0.8, borderaxespad=3)
    for axis in axes:
        for _label, value, color, linestyle in baselines:
            axis.axhline(value, color=color, linestyle=linestyle, linewidth=1.0, alpha=0.9, zorder=1)
        axis.tick_params(axis="both", which="major", pad=1)
        _finish_axis(axis)
    y_limit = max(1, int(maximum * 1.10) + 1)
    axes[0].set_ylim(0, y_limit)
    axes[0].set_yticks((0, 0.5, *range(1, y_limit + 1)))
    axes[0].yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}"))

    k_label = ",".join(str(value) for value in comparison_k)
    h_label = ",".join(str(value) for value in comparison_h)
    _panel_titles(axes, ("Hop scaling", "Path scaling", "Shared versus disjoint"))
    handles = method_handles + baseline_handles
    _shared_legend(figure, handles, [handle.get_label() for handle in handles])
    return figure, {
        "id": "e6_route_admission_gas",
        "experiment": "E6",
        "claim": "Matched TrustRoot-enabled ablations isolate witness-based route aggregation and persistent receipt-load storage from the witness-commit mechanism.",
        "caption": f"On-chain routed-admission gas, including route validation, receipt creation, reservations, token transfer, and events. Left: hop scaling at K_max={k_label}. Middle: disjoint-edge path scaling at H_max={h_label}. Right: shared versus disjoint paths at H={maximum_hops}. The horizontal reference shows the matched ERC-20 transferFrom baseline. All three mechanisms execute from the same TrustRoot-enabled {SYSTEM_NAME} bytecode with identical edge state, packed typed receipt metadata, events, compiler, route shapes, and bounds. Witness-store differs from witness-commit only by persisting one packed word per unique load, while route-aggregation store additionally uses O(LU) aggregation. The maximum measured route is {maximum:.2f}M gas, with {failed} rejected measurements at the {budget_millions:.2f}M configured limit.",
        "sources": ["e6/raw.json", "e6/summary.json"],
    }


def _plot_gas_series(axis: object, rows: Sequence[Mapping[str, object]], source: Path, x_key: str, color: str, marker: str, label: str, linestyle: str) -> None:
    successful = [row for row in rows if bool(row.get("status", True))]
    failed = [row for row in rows if not bool(row.get("status", True))]
    if successful:
        axis.plot([_integer(row, x_key, source) for row in successful], [_number(row, "gas_used", source) / 1_000_000 for row in successful], marker=marker, color=color, linestyle=linestyle, label=label)
    if failed:
        axis.scatter([_integer(row, x_key, source) for row in failed], [_number(row, "gas_used", source) / 1_000_000 for row in failed], marker="x", color=color, s=22, linewidths=1.0)


def _e6_method_label(method: str, setting: str = "") -> str:
    names = {"compact": "Complete compact", "baseline-canonical": "Witness-store", "baseline-quadratic": "Route-aggregation store", "canonical": "Ours", "canonical-store": "Witness-store", "quadratic-store": "Route-aggregation store", "canonical-commit": "Witness-commit (Ours)", "packed": "Partially packed", "quadratic": "Route aggregation"}
    name = names.get(method, method.replace("_", " ").title())
    return f"{name} ({setting})" if setting else name


def _e6_method_linestyle(method: str) -> str:
    return {"compact": "-.", "canonical-store": "--", "quadratic-store": ":", "canonical-commit": "-", "packed": ":", "quadratic": "-."}.get(method, "-")


def _plot_operation_gas(root: Path) -> tuple[object, dict[str, object]]:
    source = root / "e6" / "raw.json"
    raw = _load_json(source)
    operations = _require_mapping(raw, "operations", source)
    order = (
        ("register", "Register"),
        ("seed_payment_admission", "TrustRoot bootstrap"),
        ("provider_join_budget_authorization", "Join budget"),
        ("provider_join", "Provider joining"),
        ("seed_activation_feedback", "Bootstrap feedback"),
        ("sender_feedback_positive", "Sender fb. (+)"),
        ("sender_feedback_neutral", "Sender fb. (0)"),
        ("sender_feedback_negative", "Sender fb. (-)"),
        ("receiver_feedback_positive", "Receiver fb. (+)"),
        ("receiver_feedback_neutral", "Receiver fb. (0)"),
        ("receiver_feedback_negative", "Receiver fb. (-)"),
        ("sender_timeout_resolution", "Sender timeout"),
        ("receiver_timeout_resolution", "Receiver timeout"),
    )
    labels = [label for _, label in order]
    values = [_number(_require_mapping(operations, key, source), "gas_used", source) / 1_000 for key, _ in order]
    pre_operations = raw.get("pre_gas123_operations", {}) if isinstance(raw, Mapping) else {}
    has_pre_operations = isinstance(pre_operations, Mapping) and all(key in pre_operations for key, _ in order)
    pre_values = [
        _number(_require_mapping(pre_operations, key, source), "gas_used", source) / 1_000
        for key, _ in order
    ] if has_pre_operations else []
    baseline_rows = raw.get("baseline_rows", []) if isinstance(raw, Mapping) else []
    if isinstance(baseline_rows, list):
        baseline_order = (
            ("eoa-transfer", "Native transfer"),
            ("transfer-zero-balance", "ERC-20 transfer"),
            ("transferFrom-zero-balance-unlimited-allowance", "ERC-20 pull"),
            ("deadline-receipt-payment", "Escrow payment"),
        )
        baseline_by_variant = {
            str(row.get("variant")): row
            for row in baseline_rows
            if isinstance(row, Mapping) and bool(row.get("status"))
        }
        available_baselines = [(variant, label) for variant, label in baseline_order if variant in baseline_by_variant]
        if available_baselines:
            labels.extend(label for _, label in available_baselines)
            values.extend(float(baseline_by_variant[variant]["gas_used"]) / 1_000 for variant, _ in available_baselines)
    figure, axis = plt.subplots(figsize=(8.4, 2.9))
    positions = list(range(len(labels)))
    if has_pre_operations:
        width = 0.34
        trustrep_positions = positions[:len(order)]
        axis.bar([position - width / 2 for position in trustrep_positions], values[:len(order)], color=COLORS[0], width=width, label="Ours")
        axis.bar([position + width / 2 for position in trustrep_positions], pre_values, color=COLORS[1], width=width, label="Non-optimization")
        if len(labels) > len(order):
            axis.bar(positions[len(order):], values[len(order):], color=COLORS[2], width=0.72, label="Payment baseline")
    else:
        axis.bar(positions[:len(order)], values[:len(order)], color=COLORS[0], width=0.72, label=SYSTEM_NAME)
        if len(labels) > len(order):
            axis.bar(positions[len(order):], values[len(order):], color=COLORS[2], width=0.72, label="Payment baseline")
    if len(labels) > len(order):
        axis.axvline(len(order) - 0.5, color="#777777", linewidth=0.6, linestyle=":")
    axis.set_xticks(positions, labels, rotation=28, ha="right")
    axis.set_ylabel("Gas (thousands)")
    _finish_axis(axis)
    _shared_legend(figure, *axis.get_legend_handles_labels())
    return figure, {
        "id": "e6_operation_gas",
        "experiment": "E6",
        "claim": "Hash-committed receipts move bounded route-load processing from admission to sender feedback or timeout resolution; lifecycle measurements expose that shift rather than reporting admission savings alone.",
        "caption": f"Gas for representative TrustRoot-enabled {SYSTEM_NAME} operations, provider onboarding, and GAS-0 comparison payments. Deployment and the deliberately rejected oversized witness are omitted. Store-baseline lifecycle cleanup is evaluated separately from this current-operation panel.",
        "sources": ["e6/raw.json"],
    }


def _plot_contention_admission(root: Path) -> tuple[object, dict[str, object]]:
    source = _aggregate_csv_source(root, "e7")
    all_rows = _read_csv(source)
    synthetic_names = sorted({row["graph"] for row in all_rows if row["graph"].startswith("synthetic-")}, key=lambda value: int(value.split("-")[-1]))
    graph_name = synthetic_names[-1] if synthetic_names else "parallel"
    rows = [row for row in all_rows if row["sweep"] == "contention" and row["graph"] == graph_name]
    _require_nonempty(rows, source, f"E7 contention rows for {graph_name}")
    lags = sorted({_integer(row, "indexer_lag_blocks", source) for row in rows})
    plotted_lags = tuple(dict.fromkeys((min(lags), max(lags))))
    figure, axes = plt.subplots(1, 2, figsize=(SINGLE_COLUMN, 2.35), sharey=True)
    for axis, pattern in zip(axes, ("uniform", "hotspot"), strict=True):
        for lag_index, lag in enumerate(plotted_lags):
            for policy, linestyle, marker in (("single-shot", "--", MARKERS[1]), ("refresh-and-retry", "-", MARKERS[0])):
                selected = sorted(
                    (row for row in rows if row["pattern"] == pattern and _integer(row, "indexer_lag_blocks", source) == lag and row["policy"] == policy),
                    key=lambda row: _integer(row, "offered_transactions_per_block", source),
                )
                _require_nonempty(selected, source, f"E7 {pattern}, lag={lag}, policy={policy}")
                label = f"lag {lag}, {'retry' if policy == 'refresh-and-retry' else 'single'}"
                loads = [_integer(row, "offered_transactions_per_block", source) for row in selected]
                _line_with_ci(axis, loads, selected, "admission_rate", source, COLORS[lag_index], marker, label, linestyle=linestyle)
        axis.set_xscale("log", base=2)
        loads = sorted({_integer(row, "offered_transactions_per_block", source) for row in rows})
        axis.set_xticks(loads, [str(load) for load in loads])
        axis.get_xaxis().set_major_formatter(ScalarFormatter())
        axis.set_xlabel("Offered load / block")
        axis.set_ylim(0, 1.04)
        axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value * 100:.0f}%"))
        _finish_axis(axis)
    axes[0].set_ylabel("Admission rate")
    _panel_titles(axes, ("Uniform demand", "Hotspot demand"))
    _shared_legend(figure, *axes[0].get_legend_handles_labels())
    return figure, {
        "id": "e7_contention_admission",
        "experiment": "E7",
        "claim": "On seeded synthetic graphs, refresh-and-retry recovers capacity lost to stale witnesses while admission remains bounded by actual route capacity under high offered load.",
        "caption": f"Admission under serialized contention on the {graph_name.split('-')[-1]}-vertex synthetic graph for the minimum and maximum configured indexer lags. Left: uniform demand. Right: hotspot demand. {_statistical_caption(root)}",
        "sources": [str(source.relative_to(root))],
    }


def _plot_transaction_value_admission(root: Path) -> tuple[object, dict[str, object]]:
    source = _aggregate_csv_source(root, "e7")
    rows = [row for row in _read_csv(source) if row["sweep"] == "transaction-value" and row["policy"] == "refresh-and-retry"]
    _require_nonempty(rows, source, "E7 transaction-value rows")
    graph_names = sorted({row["graph"] for row in rows}, key=lambda value: (-1 if value == "parallel" else int(value.split("-")[-1])))
    labels = {name: ("Controlled parallel" if name == "parallel" else f"Syn {name.split('-')[-1]}") for name in graph_names}
    figure, axes = plt.subplots(1, 2, figsize=(SINGLE_COLUMN, 2.35), sharey=True)
    for axis, pattern in zip(axes, ("uniform", "hotspot"), strict=True):
        for index, graph_name in enumerate(graph_names):
            selected = sorted((row for row in rows if row["pattern"] == pattern and row["graph"] == graph_name), key=lambda row: _integer(row, "transaction_value", source))
            values = [_integer(row, "transaction_value", source) for row in selected]
            _line_with_ci(axis, values, selected, "admission_rate", source, COLORS[index % len(COLORS)], MARKERS[index % len(MARKERS)], labels[graph_name])
        values = sorted({_integer(row, "transaction_value", source) for row in rows})
        axis.set_xscale("log", base=2)
        axis.set_xticks(values, [str(value) for value in values])
        axis.get_xaxis().set_major_formatter(ScalarFormatter())
        axis.set_xlabel("Transaction value")
        axis.set_ylim(0, 1.04)
        axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value * 100:.0f}%"))
        _finish_axis(axis)
    axes[0].set_ylabel("Admission rate")
    _panel_titles(axes, ("Uniform demand", "Hotspot demand"))
    _shared_legend(figure, *axes[0].get_legend_handles_labels())
    offered = _integer(rows[0], "offered_transactions_per_block", source)
    lag = _integer(rows[0], "indexer_lag_blocks", source)
    return figure, {
        "id": "e7_transaction_value_admission",
        "experiment": "E7",
        "claim": "Larger transaction values consume more route capacity per reservation and therefore reduce admission under otherwise identical contention.",
        "caption": f"Admission versus transaction value at {offered} offered transactions per block and indexer lag {lag}, using refresh-and-retry. Left: uniform demand. Right: hotspot demand. {_statistical_caption(root)}",
        "sources": [str(source.relative_to(root))],
    }


def _plot_liveness_gas(root: Path) -> tuple[object, dict[str, object]]:
    source = root / "e8" / "raw.json"
    rows = _require_rows(_load_json(source), "rows", source)
    summary_source = root / "e8" / "summary.json"
    summary = _load_json(summary_source)
    by_scenario = {str(row["scenario"]): row for row in rows}
    required = {
        "routed-withhold-sender",
        "routed-withhold-receiver",
        "routed-withhold-both",
        "bounded-batch-role-timeout",
        "seed-sender-timeout",
        "seed-receiver-timeout-after-success",
    }
    missing = required - set(by_scenario)
    if missing:
        raise FigureDataError(f"{source}: missing E8 scenarios: {', '.join(sorted(missing))}")
    required_outcomes = (
        (summary, "all_receipts_finalized"),
        (summary, "all_routed_reservations_resolved"),
        (summary, "failed_bootstrap_direct_capacity_not_created"),
        (summary, "successful_seed_capacity_preserved"),
        (by_scenario["bounded-batch-role-timeout"], "finalized"),
    )
    if any(mapping.get(field) is not True for mapping, field in required_outcomes):
        raise FigureDataError(f"{summary_source}: one or more required E8 liveness outcomes did not pass")
    for scenario in ("routed-withhold-sender", "routed-withhold-receiver", "routed-withhold-both"):
        row = by_scenario[scenario]
        if row.get("finalized") is not True or _number(row, "reserved_after_resolution", source) != 0:
            raise FigureDataError(f"{source}: timeout scenario {scenario!r} did not finalize and release its reservation")
    figure, axes = plt.subplots(1, 2, figsize=(DOUBLE_COLUMN, 2.75))
    timeout_labels = ("Sender", "Receiver", "Both", "Batch\n(per role)")
    timeout_values = (
        _number(by_scenario["routed-withhold-sender"], "resolution_gas", source) / 1_000,
        _number(by_scenario["routed-withhold-receiver"], "resolution_gas", source) / 1_000,
        _number(by_scenario["routed-withhold-both"], "resolution_gas", source) / 1_000,
        _number(by_scenario["bounded-batch-role-timeout"], "gas_per_role_resolution", source) / 1_000,
    )
    axes[0].bar(range(len(timeout_labels)), timeout_values, color=COLORS[:4], width=0.7)
    axes[0].set_xticks(range(len(timeout_labels)), timeout_labels)
    axes[0].set_ylabel("Gas (thousands)")
    _finish_axis(axes[0])

    failed_seed = by_scenario["seed-sender-timeout"]
    successful_seed = by_scenario["seed-receiver-timeout-after-success"]
    seed_labels = ("Sender timeout\n(no direct edge)", "Receiver timeout\n(preserve edge)")
    seed_values = (
        _number(failed_seed, "resolution_gas", source) / 1_000,
        _number(successful_seed, "resolution_gas", source) / 1_000,
    )
    axes[1].bar(range(len(seed_labels)), seed_values, color=COLORS[:2], width=0.7)
    axes[1].set_xticks(range(len(seed_labels)), seed_labels)
    axes[1].set_ylabel("Gas (thousands)")
    _finish_axis(axes[1])
    _panel_titles(axes, ("Routed receipts", "TrustRoot bootstrap receipts"))
    figure.tight_layout(w_pad=2.0)
    return figure, {
        "id": "e8_liveness_gas",
        "experiment": "E8",
        "claim": "Role-tagged timeout cleanup finalizes routed and TrustRoot bootstrap receipts, releases or consumes every unresolved reservation according to receipt type, and has bounded measured cost.",
        "caption": "Cost of successful permissionless recovery on the actual contract. Left: role-specific resolution for routed receipts and bounded-batch cleanup per role. Right: bootstrap sender timeout consumes no direct capacity, while receiver timeout after sender-positive feedback preserves activated direct capacity. All E8 scenarios satisfy their asserted outcomes.",
        "sources": ["e8/raw.json", "e8/summary.json"],
    }


def _plot_system_latency(root: Path) -> tuple[object, dict[str, object]]:
    e6_source = root / "e6" / "summary.json"
    e8_source = root / "e8" / "summary.json"
    e6 = _require_mapping(_load_json(e6_source), "end_to_end_latency_ms", e6_source)
    e8 = _require_mapping(_load_json(e8_source), "end_to_end_latency_ms", e8_source)
    percentiles = ("p50", "p95", "p99")
    x_positions = list(range(len(percentiles)))
    figure, axis = plt.subplots(figsize=(SINGLE_COLUMN, 2.35))
    axis.plot(x_positions, [_number(e6, percentile, e6_source) for percentile in percentiles], marker=MARKERS[0], color=COLORS[0], label="Public/route ops. (E6)")
    axis.plot(x_positions, [_number(e8, percentile, e8_source) for percentile in percentiles], marker=MARKERS[1], color=COLORS[1], label="Liveness ops. (E8)")
    axis.set_xticks(x_positions, percentiles)
    axis.set_ylabel("End-to-end latency (ms)")
    latency_values = [_number(e6, percentile, e6_source) for percentile in percentiles] + [_number(e8, percentile, e8_source) for percentile in percentiles]
    axis.set_ylim(0, max(latency_values) * 1.1)
    _finish_axis(axis)
    _shared_legend(figure, *axis.get_legend_handles_labels())
    return figure, {
        "id": "e6_e8_system_latency",
        "experiment": "E6/E8",
        "claim": "Local Anvil measurements compare operation and recovery latency at p50, p95 and p99.",
        "caption": "RPC-start-to-receipt-finalization latency on local Anvil. Values summarize all recorded E6 and E8 operations and should not be interpreted as production-network latency.",
        "sources": ["e6/summary.json", "e8/summary.json"],
    }


def _line_with_ci(axis: object, x_values: Sequence[float], rows: Sequence[Mapping[str, str]], prefix: str, source: Path, color: str, marker: str, label: str, linestyle: str = "-") -> None:
    means, lows, highs = _series_with_ci(rows, prefix, source)
    axis.plot(x_values, means, color=color, marker=marker, linestyle=linestyle, label=label)
    axis.fill_between(x_values, lows, highs, color=color, alpha=0.13, linewidth=0)


def _series_with_ci(rows: Sequence[Mapping[str, object]], prefix: str, source: Path, scale: float = 1.0) -> tuple[list[float], list[float], list[float]]:
    intervals = [_metric_interval(row, prefix, source) for row in rows]
    return (
        [mean / scale for mean, _low, _high in intervals],
        [low / scale for _mean, low, _high in intervals],
        [high / scale for _mean, _low, high in intervals],
    )


def _metric_interval(row: Mapping[str, object], prefix: str, source: Path) -> tuple[float, float, float]:
    interval_fields = (f"{prefix}_mean", f"{prefix}_ci95_low", f"{prefix}_ci95_high")
    if any(field in row for field in interval_fields):
        return tuple(_number(row, field, source) for field in interval_fields)
    value = _number(row, prefix, source)
    return value, value, value


def _aggregate_csv_source(root: Path, experiment: str) -> Path:
    aggregate = root / experiment / "aggregates.csv"
    if aggregate.is_file():
        return aggregate
    direct = root / experiment / "rows.csv"
    if direct.is_file():
        return direct
    raise FigureDataError(f"required result file does not exist: {aggregate} (or legacy single-seed {direct})")


def _configured_seed_count(root: Path) -> int:
    source = root / "manifest.json"
    manifest = _load_json(source)
    if not isinstance(manifest, Mapping):
        raise FigureDataError(f"{source}: expected an object")
    seeds = manifest.get("seeds")
    if isinstance(seeds, list) and seeds:
        return len(seeds)
    if "seed" in manifest:
        return 1
    raise FigureDataError(f"{source}: expected a nonempty 'seeds' list or a 'seed' value")


def _statistical_caption(root: Path) -> str:
    seed_count = _configured_seed_count(root)
    if seed_count == 1:
        return "Lines show the single configured seed, so statistical confidence intervals are not available."
    return f"Lines are means and bands are two-sided 95% Student-t confidence intervals across {seed_count} independent seeds."


def _statistical_note(root: Path) -> str:
    seed_count = _configured_seed_count(root)
    if seed_count == 1:
        return "The configured randomized experiments contain one seed, so their plots do not report statistical confidence intervals."
    return f"E2, E5, and E7 error bands are two-sided 95% Student-t confidence intervals across {seed_count} independent seeds."


def _row_for(rows: Sequence[Mapping[str, str]], source: Path, **matches: int) -> Mapping[str, str]:
    selected = [row for row in rows if all(_integer(row, key, source) == value for key, value in matches.items())]
    if len(selected) != 1:
        description = ", ".join(f"{key}={value}" for key, value in matches.items())
        raise FigureDataError(f"{source}: expected one row for {description}, found {len(selected)}")
    return selected[0]


def _load_json(path: Path) -> object:
    _require_file(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise FigureDataError(f"{path}: invalid JSON: {error}") from error


def _read_csv(path: Path) -> list[dict[str, str]]:
    _require_file(path)
    with path.open("r", encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def _require_rows(value: object, key: str, source: Path) -> list[Mapping[str, object]]:
    if not isinstance(value, Mapping) or not isinstance(value.get(key), list):
        raise FigureDataError(f"{source}: expected list field {key!r}")
    rows = value[key]
    if not rows or not all(isinstance(row, Mapping) for row in rows):
        raise FigureDataError(f"{source}: {key!r} must contain object rows")
    return rows


def _require_mapping(value: object, key: str, source: Path) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not isinstance(value.get(key), Mapping):
        raise FigureDataError(f"{source}: expected object field {key!r}")
    return value[key]


def _require_nonempty(rows: Sequence[object], source: Path, description: str) -> None:
    if not rows:
        raise FigureDataError(f"{source}: no {description}")


def _number(row: Mapping[str, object], field: str, source: Path) -> float:
    try:
        return float(row[field])
    except (KeyError, TypeError, ValueError) as error:
        raise FigureDataError(f"{source}: field {field!r} is missing or nonnumeric") from error


def _number_any(row: Mapping[str, object], fields: Sequence[str], source: Path) -> float:
    for field in fields:
        if field in row:
            return _number(row, field, source)
    expected = " or ".join(repr(field) for field in fields)
    raise FigureDataError(f"{source}: expected one of {expected}")


def _integer(row: Mapping[str, object], field: str, source: Path) -> int:
    value = _number(row, field, source)
    if not value.is_integer():
        raise FigureDataError(f"{source}: field {field!r} is not an integer")
    return int(value)


def _require_file(path: Path) -> None:
    if not path.is_file():
        raise FigureDataError(f"required result file does not exist: {path}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
