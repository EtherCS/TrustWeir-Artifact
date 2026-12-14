"""Deterministic in-memory representation of TrustRep's routable graph state."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable, Iterator, Mapping


@dataclass(frozen=True, slots=True)
class EdgeState:
    available: int
    reserved: int

    def __post_init__(self) -> None:
        if self.available < 0 or self.reserved < 0:
            raise ValueError("edge balances must be nonnegative")

    @property
    def total(self) -> int:
        return self.available + self.reserved

    def to_dict(self) -> dict[str, int | bool]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "EdgeState":
        return cls(
            available=int(value["available"]),
            reserved=int(value["reserved"]),
        )


class TrustGraph:
    """A directed graph keyed by integer agent identifiers.

    The indexer replaces an edge with every ``EdgeStateUpdated`` event because the
    contract emits a complete state image, not a delta. This makes replay idempotent.
    """

    def __init__(self, edges: Mapping[tuple[int, int], EdgeState] | None = None) -> None:
        self._edges: dict[tuple[int, int], EdgeState] = dict(edges or {})
        self._outgoing: dict[int, set[int]] = {}
        for source, target in self._edges:
            self._outgoing.setdefault(source, set()).add(target)

    def update_edge(self, source: int, target: int, state: EdgeState) -> None:
        if source <= 0 or target <= 0 or source == target:
            raise ValueError("edge endpoints must be distinct positive agent IDs")
        self._edges[(source, target)] = state
        self._outgoing.setdefault(source, set()).add(target)

    def edge(self, source: int, target: int) -> EdgeState | None:
        return self._edges.get((source, target))

    def require_edge(self, source: int, target: int) -> EdgeState:
        state = self.edge(source, target)
        if state is None:
            raise KeyError((source, target))
        return state

    def outgoing(
        self, source: int, *, routable_only: bool = False
    ) -> Iterator[tuple[int, EdgeState]]:
        for target in sorted(self._outgoing.get(source, ())):
            state = self._edges[(source, target)]
            if routable_only and state.available == 0:
                continue
            yield target, state

    def edges(self) -> Iterator[tuple[int, int, EdgeState]]:
        for source, target in sorted(self._edges):
            yield source, target, self._edges[(source, target)]

    def nodes(self) -> tuple[int, ...]:
        values: set[int] = set()
        for source, target in self._edges:
            values.add(source)
            values.add(target)
        return tuple(sorted(values))

    def available_capacities(self) -> dict[tuple[int, int], int]:
        return {
            (source, target): state.available
            for source, target, state in self.edges()
            if state.available > 0
        }

    def to_dict(self) -> dict[str, object]:
        return {
            "edges": [
                {"from_agent": source, "to_agent": target, **state.to_dict()}
                for source, target, state in self.edges()
            ]
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "TrustGraph":
        graph = cls()
        raw_edges = value.get("edges", [])
        if not isinstance(raw_edges, Iterable):
            raise ValueError("snapshot edges must be iterable")
        for raw in raw_edges:
            if not isinstance(raw, Mapping):
                raise ValueError("snapshot edge must be an object")
            graph.update_edge(
                int(raw["from_agent"]),
                int(raw["to_agent"]),
                EdgeState.from_dict(raw),
            )
        return graph

    def __len__(self) -> int:
        return len(self._edges)
