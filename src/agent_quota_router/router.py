"""Pick an AI pool for a task from remaining quota, skill fit, and cost."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .yamlutil import load_yaml


class NoEligiblePoolError(RuntimeError):
    """No configured pool can take this task type under the current rules."""


@dataclass(frozen=True)
class Pool:
    name: str
    remaining_pct: float
    reset: datetime | None
    skills: tuple[str, ...]
    cost: float


@dataclass(frozen=True)
class RoutingDecision:
    pool: str
    score: float
    reason: str
    candidates: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class Weights:
    remaining: float = 0.5
    cost: float = 0.3
    fit: float = 0.2


class PoolRouter:
    def __init__(
        self,
        pools: list[Pool],
        weights: Weights | None = None,
        min_remaining_pct: float = 5.0,
    ) -> None:
        if not pools:
            raise ValueError("At least one pool is required")
        total = (weights or Weights()).remaining + (weights or Weights()).cost + (weights or Weights()).fit
        if total <= 0:
            raise ValueError("Weights must sum to a positive number")
        self._pools = list(pools)
        self._weights = weights or Weights()
        self._min_remaining_pct = min_remaining_pct

    @classmethod
    def from_config_file(cls, path: str | Any) -> PoolRouter:
        return cls.from_config(load_yaml(path))

    @classmethod
    def from_config(cls, data: dict[str, Any]) -> PoolRouter:
        pools = [cls._parse_pool(item) for item in data.get("pools") or []]
        raw_weights = data.get("weights") or {}
        weights = Weights(
            remaining=float(raw_weights.get("remaining", 0.5)),
            cost=float(raw_weights.get("cost", 0.3)),
            fit=float(raw_weights.get("fit", 0.2)),
        )
        min_remaining = float(data.get("min_remaining_pct", 5))
        return cls(pools=pools, weights=weights, min_remaining_pct=min_remaining)

    def pick(self, task_type: str) -> RoutingDecision:
        scored: list[tuple[Pool, float]] = []
        rejected: list[str] = []
        for pool in self._pools:
            ok, why = self._eligible(pool, task_type)
            if not ok:
                rejected.append(f"{pool.name}: {why}")
                continue
            scored.append((pool, self._score(pool, task_type)))
        if not scored:
            detail = "; ".join(rejected) or "no pools configured"
            raise NoEligiblePoolError(f"No eligible pool for {task_type}: {detail}")
        scored.sort(key=lambda item: (-item[1], item[0].cost, item[0].name))
        winner, score = scored[0]
        reason = (
            f"Selected {winner.name} for {task_type}: remaining {winner.remaining_pct:.1f}%, "
            f"cost {winner.cost:.2f}, score {score:.3f}"
        )
        return RoutingDecision(
            pool=winner.name,
            score=score,
            reason=reason,
            candidates=tuple((pool.name, value) for pool, value in scored),
        )

    def _eligible(self, pool: Pool, task_type: str) -> tuple[bool, str]:
        if task_type not in pool.skills:
            return False, f"missing skill {task_type}"
        if pool.remaining_pct < self._min_remaining_pct:
            return False, f"remaining {pool.remaining_pct}% below {self._min_remaining_pct}%"
        return True, "ok"

    def _score(self, pool: Pool, task_type: str) -> float:
        remaining = max(min(pool.remaining_pct / 100.0, 1.0), 0.0)
        max_cost = max(item.cost for item in self._pools) or 1.0
        cost = 1.0 - (pool.cost / max_cost) if max_cost else 1.0
        fit = 1.0 if task_type in pool.skills else 0.0
        weights = self._weights
        total = weights.remaining + weights.cost + weights.fit
        return (
            weights.remaining * remaining + weights.cost * cost + weights.fit * fit
        ) / total

    @staticmethod
    def _parse_pool(item: dict[str, Any]) -> Pool:
        reset_raw = item.get("reset")
        reset = None
        if reset_raw:
            reset = datetime.fromisoformat(str(reset_raw).replace("Z", "+00:00"))
            if reset.tzinfo is None:
                reset = reset.replace(tzinfo=timezone.utc)
        return Pool(
            name=str(item["name"]),
            remaining_pct=float(item["remaining_pct"]),
            reset=reset,
            skills=tuple(str(skill) for skill in item.get("skills") or []),
            cost=float(item["cost"]),
        )
