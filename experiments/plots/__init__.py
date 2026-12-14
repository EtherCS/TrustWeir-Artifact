"""Publication-quality figures derived from completed TrustWeir experiments."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence


def generate_figures(input_dir: Path, output_dir: Path, selected: Sequence[str], formats: Sequence[str], dpi: int = 240) -> list[dict[str, object]]:
    """Load the optional plotting dependency only when figure generation begins."""
    from experiments.plots.paper_figures import generate_figures as _generate_figures

    return _generate_figures(input_dir, output_dir, selected, formats, dpi)


__all__ = ["generate_figures"]
