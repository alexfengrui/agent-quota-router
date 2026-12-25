"""Pick an AI pool for a task from remaining quota, skill fit, and cost."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any

from .yamlutil import load_yaml


class NoEligiblePoolError(RuntimeError):
    """No configured pool can take this task type under the current rules."""


@dataclass(frozen=True)
class Window:
    remaining_pct: float
    reset: datetime | None = None
    sampled_at: datetime | None = None


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    return _utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))


@dataclass(frozen=True)
class Pool:
    name: str
    remaining_pct: float
    reset: datetime | None
    skills: tuple[str, ...]
    cost: float
    sampled_at: datetime | None = None
    windows: tuple[Window, ...] = ()
    max_age_seconds: float | None = None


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
        *,
        max_age_seconds: float | None = None,
        pause_pct: float | None = None,
        reserve_pct: float = 0,
        specialist_tasks: tuple[str, ...] = (),
    ) -> None:
        if not pools:
            raise ValueError("At least one pool is required")
        for age in [max_age_seconds, *(pool.max_age_seconds for pool in pools)]:
            if age is not None and (not isfinite(age) or age < 0):
                raise ValueError("Invalid max_age_seconds")
        if any(not isfinite(pool.cost) or pool.cost < 0 for pool in pools):
            raise ValueError("Invalid pool cost")
        if pause_pct is not None and not 0 <= pause_pct <= 100:
            raise ValueError("Invalid pause_pct")
        if not 0 <= reserve_pct <= 100 or not 0 <= min_remaining_pct <= 100:
            raise ValueError("Invalid quota threshold")
        self._max_age = max_age_seconds
        self._pause = pause_pct
        self._reserve = reserve_pct
        self._specialists = frozenset(specialist_tasks)
        weights = weights or Weights()
        total = weights.remaining + weights.cost + weights.fit
        if not isfinite(total) or total <= 0:
            raise ValueError("Weights must sum to a positive number")
        self._pools = list(pools)
        self._max_cost = max(pool.cost for pool in pools) or 1.0
        self._weights = weights
        self._min_remaining_pct = min_remaining_pct

    @classmethod
    def from_config_file(cls, path: str | Any) -> PoolRouter:
        return cls.from_config(load_yaml(path))

    @classmethod
    def from_config(cls, data: dict[str, Any]) -> PoolRouter:
        pools = [cls._parse_pool(item, data.get("sampled_at")) for item in data.get("pools") or []]
        raw_weights = data.get("weights") or {}
        weights = Weights(
            remaining=float(raw_weights.get("remaining", 0.5)),
            cost=float(raw_weights.get("cost", 0.3)),
            fit=float(raw_weights.get("fit", 0.2)),
        )
        min_remaining = float(data.get("min_remaining_pct", 5))
        return cls(
            pools, weights, min_remaining,
            max_age_seconds=data.get("max_age_seconds"),
            pause_pct=data.get("pause_pct"),
            reserve_pct=data.get("reserve_pct", 0),
            specialist_tasks=tuple(data.get("specialist_tasks") or ()),
        )

    def status(self) -> dict[str, dict[str, Any]]:
        now = datetime.now(timezone.utc)
        return {
            pool.name: {
                "remaining_pct": pool.remaining_pct if isfinite(pool.remaining_pct) else None,
                "tasks": {task: self._eligible(pool, task, now)[1] for task in pool.skills},
            }
            for pool in self._pools
        }

    def pick(self, task_type: str, *, now: datetime | None = None) -> RoutingDecision:
        now = _utc(now or datetime.now(timezone.utc))
        scored: list[tuple[Pool, float]] = []
        rejected: list[str] = []
        for pool in self._pools:
            ok, why = self._eligible(pool, task_type, now)
            if not ok:
                rejected.append(f"{pool.name}: {why}")
                continue
            scored.append((pool, self._score(pool, task_type, now)))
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

    def _eligible(self, pool: Pool, task_type: str, now: datetime) -> tuple[bool, str]:
        if task_type not in pool.skills:
            return False, f"missing skill {task_type}"
        limits = [age for age in (self._max_age, pool.max_age_seconds) if age is not None]
        for window in pool.windows or (pool,):
            if not 0 <= window.remaining_pct <= 100:
                return False, "missing or invalid quota"
            if limits:
                if window.sampled_at is None:
                    return False, "missing sampled_at"
                age = (now - _utc(window.sampled_at)).total_seconds()
                if not 0 <= age <= min(limits):
                    return False, "stale or future sample"
        if self._pause is not None and pool.remaining_pct <= self._pause:
            return False, "paused"
        if pool.remaining_pct <= self._reserve and task_type not in self._specialists:
            return False, "reserved for specialist tasks"
        if pool.remaining_pct < self._min_remaining_pct:
            return False, f"remaining {pool.remaining_pct}% below {self._min_remaining_pct}%"
        return True, "ok"

    def _score(self, pool: Pool, task_type: str, now: datetime) -> float:
        remaining = max(min(pool.remaining_pct / 100.0, 1.0), 0.0)
        cost = 1.0 - pool.cost / self._max_cost
        fit = 1.0 if task_type in pool.skills else 0.0
        weights = self._weights
        total = weights.remaining + weights.cost + weights.fit
        urgency = 0.0
        if pool.reset:
            seconds = (_utc(pool.reset) - now).total_seconds()
            if seconds > 0:
                urgency = 0.05 / (1 + seconds / 86400)
        return urgency + (
            weights.remaining * remaining + weights.cost * cost + weights.fit * fit
        ) / total

    @staticmethod
    def _parse_pool(item: dict[str, Any], sampled_at: Any) -> Pool:
        def reading(raw: dict[str, Any]) -> Window:
            try:
                pct = raw.get("remaining_pct")
                if isinstance(pct, bool):
                    raise ValueError
                return Window(
                    float(pct), _timestamp(raw.get("reset")),
                    _timestamp(raw.get("sampled_at", item.get("sampled_at", sampled_at))),
                )
            except (TypeError, ValueError, OverflowError, AttributeError):
                # Keep the invalid reading so a healthy sibling cannot mask it.
                return Window(float("nan"))

        raw_windows = item.get("windows", [item])
        windows = tuple(reading(raw) for raw in raw_windows or [{}])
        tightest = min(windows, key=lambda w: (
            w.remaining_pct, w.reset or datetime.max.replace(tzinfo=timezone.utc)
        ))
        return Pool(
            name=str(item["name"]),
            remaining_pct=tightest.remaining_pct,
            reset=tightest.reset,
            skills=tuple(str(skill) for skill in item.get("skills") or []),
            cost=float(item["cost"]),
            sampled_at=tightest.sampled_at,
            windows=windows,
            max_age_seconds=item.get("max_age_seconds"),
        )
