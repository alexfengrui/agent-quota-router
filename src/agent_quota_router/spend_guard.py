"""Hard spend guard: reserve worst-case cost before work, refuse past a cap."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from math import isfinite
from pathlib import Path
from typing import Any, Literal

from ._journal import append, events, locked
from .yamlutil import load_yaml

MILLION = Decimal("1000000")
COST_QUANTUM = Decimal("0.00000001")
Period = Literal["lifetime", "calendar_month", "weekly"]


class CapExceededError(RuntimeError):
    """The reserved cost would push a pool past its configured cap."""


class UnknownModelError(ValueError):
    """No price is configured for this pool and model."""


@dataclass(frozen=True)
class Reservation:
    id: str
    pool: str
    model: str
    estimated_cost: Decimal


@dataclass(frozen=True)
class SpendSummary:
    settled: Decimal
    reserved: Decimal
    remaining: Decimal
    open_reservations: tuple[Reservation, ...]
    stale_ids: tuple[str, ...]


@dataclass(frozen=True)
class PoolCap:
    cap: Decimal
    period: Period


@dataclass(frozen=True)
class ModelPrice:
    input: Decimal
    cached: Decimal
    output: Decimal


def _money(value: Decimal) -> Decimal:
    if value < 0:
        value = Decimal("0")
    return value.quantize(COST_QUANTUM, rounding=ROUND_UP)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _in_period(ts: datetime, now: datetime, period: Period) -> bool:
    if period == "lifetime":
        return True
    ts = ts.astimezone(timezone.utc)
    if period == "calendar_month":
        return ts.year == now.year and ts.month == now.month
    # weekly: Monday 00:00 UTC through Sunday
    start = now.date() - timedelta(days=now.weekday())
    return start <= ts.date() < start + timedelta(days=7)


class SpendGuard:
    """Track spend in a JSONL ledger and block calls that would exceed a cap.

    Open reservations count toward the cap so two concurrent jobs cannot
    both slip through on the same remaining budget.
    """

    def __init__(
        self,
        caps: dict[str, PoolCap],
        prices: dict[str, dict[str, ModelPrice]],
        ledger_path: str | Path,
        input_token_overhead: int = 64,
    ) -> None:
        if input_token_overhead < 0:
            raise ValueError("input_token_overhead must be >= 0")
        for limit in caps.values():
            if not isfinite(limit.cap) or limit.cap < 0:
                raise ValueError("Invalid pool cap")
        for models in prices.values():
            for price in models.values():
                for rate in (price.input, price.cached, price.output):
                    if not isfinite(rate) or rate < 0:
                        raise ValueError("Invalid token price")
        self._caps = caps
        self._prices = prices
        self._ledger_path = Path(ledger_path)
        self._input_token_overhead = input_token_overhead
        self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._ledger_path.exists():
            self._ledger_path.touch()

    @classmethod
    def from_config_file(cls, path: str | Path) -> SpendGuard:
        data = load_yaml(path)
        return cls.from_config(data, base_dir=Path(path).resolve().parent)

    @classmethod
    def from_config(cls, data: dict[str, Any], base_dir: str | Path | None = None) -> SpendGuard:
        ledger = Path(str(data.get("ledger_path", "ledger.jsonl")))
        if not ledger.is_absolute() and base_dir is not None:
            ledger = Path(base_dir) / ledger
        overhead = int(data.get("input_token_overhead", 64))
        caps: dict[str, PoolCap] = {}
        for name, raw in (data.get("pools") or {}).items():
            period = str(raw.get("period", "lifetime"))
            if period not in {"lifetime", "calendar_month", "weekly"}:
                raise ValueError(f"Unknown period for pool {name}: {period}")
            cap = Decimal(str(raw["cap"])).quantize(COST_QUANTUM, rounding=ROUND_DOWN)
            caps[name] = PoolCap(cap=cap, period=period)  # type: ignore[arg-type]
        prices: dict[str, dict[str, ModelPrice]] = {}
        for pool, models in (data.get("prices") or {}).items():
            prices[pool] = {}
            for model, raw in models.items():
                prices[pool][model] = ModelPrice(
                    input=Decimal(str(raw["input"])),
                    cached=Decimal(str(raw.get("cached", raw["input"]))),
                    output=Decimal(str(raw["output"])),
                )
        return cls(caps=caps, prices=prices, ledger_path=ledger, input_token_overhead=overhead)

    def estimate_cost(
        self,
        pool: str,
        model: str,
        estimated_input_tokens: int,
        max_output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal:
        price = self._price(pool, model)
        if min(estimated_input_tokens, max_output_tokens, cached_input_tokens) < 0:
            raise ValueError("token counts must be >= 0")
        uncached = max(estimated_input_tokens + self._input_token_overhead - cached_input_tokens, 0)
        cost = (
            Decimal(uncached) * price.input
            + Decimal(cached_input_tokens) * price.cached
            + Decimal(max_output_tokens) * price.output
        ) / MILLION
        return _money(cost)

    def summary(
        self, pool: str, now: datetime | None = None, *, stale_after_seconds: float = 3600
    ) -> SpendSummary:
        if not isfinite(stale_after_seconds) or stale_after_seconds < 0:
            raise ValueError("stale_after_seconds must be >= 0")
        with locked(self._ledger_path):
            return self._summary(pool, now or _utc_now(), stale_after_seconds)

    def _summary(self, pool: str, now: datetime, stale_after: float) -> SpendSummary:
        cap = self._require_pool(pool)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        settled = Decimal(0)
        pending: dict[str, tuple[Reservation, datetime]] = {}
        for event in events(self._ledger_path):
            if event["pool"] != pool:
                continue
            ts = datetime.fromisoformat(event["ts"])
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            key = event["id"]
            kind = event["kind"]
            if kind == "reserve":
                # Legacy ledgers mark closed entries in place.
                if event["open"]:
                    reservation = Reservation(key, pool, event["model"], Decimal(event["estimated_cost"]))
                    pending[key] = (reservation, ts)
            elif kind in ("settle", "release"):
                pending.pop(key, None)
                if kind == "settle" and _in_period(ts, now, cap.period):
                    settled += Decimal(event["actual_cost"])
            else:
                raise ValueError(f"Unknown ledger event: {kind}")
        # Outstanding work may still be billed after a period rollover.
        reservations = tuple(item for item, _ in pending.values())
        reserved = sum((item.estimated_cost for item in reservations), Decimal(0))
        stale = tuple(
            key for key, (_, ts) in pending.items() if (now - ts).total_seconds() >= stale_after
        )
        return SpendSummary(
            _money(settled), _money(reserved), _money(cap.cap - settled - reserved),
            reservations, stale,
        )

    def spent(self, pool: str, now: datetime | None = None) -> Decimal:
        state = self.summary(pool, now)
        return state.settled + state.reserved

    def remaining(self, pool: str, now: datetime | None = None) -> Decimal:
        return self.summary(pool, now).remaining

    def reservation(self, reservation_id: str) -> Reservation:
        """Look up an open reservation for a later CLI invocation."""
        with locked(self._ledger_path):
            for event in events(self._ledger_path):
                if event["id"] == reservation_id:
                    return self._find_open(event["pool"], reservation_id)
        raise KeyError(f"Unknown reservation: {reservation_id}")

    def _find_open(self, pool: str, reservation_id: str) -> Reservation:
        for item in self._summary(pool, _utc_now(), 0).open_reservations:
            if item.id == reservation_id:
                return item
        raise ValueError(f"Reservation {reservation_id} is closed or unknown")

    def reserve(
        self,
        pool: str,
        model: str,
        estimated_input_tokens: int,
        max_output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Reservation:
        estimated = self.estimate_cost(
            pool, model, estimated_input_tokens, max_output_tokens, cached_input_tokens
        )
        with locked(self._ledger_path):
            cap = self._require_pool(pool)
            state = self._summary(pool, _utc_now(), 0)
            used = state.settled + state.reserved
            if used + estimated > cap.cap:
                raise CapExceededError(
                    f"{pool} cap {cap.cap} would be exceeded: spent {used} plus reserve {estimated}"
                )
            reservation = Reservation(
                id=uuid.uuid4().hex, pool=pool, model=model, estimated_cost=estimated
            )
            append(
                self._ledger_path,
                {
                    "kind": "reserve",
                    "id": reservation.id,
                    "pool": pool,
                    "model": model,
                    "estimated_cost": format(estimated, "f"),
                    "open": True,
                    "ts": _utc_now().isoformat(),
                }
            )
            return reservation

    def settle(
        self,
        reservation: Reservation,
        actual_input_tokens: int,
        actual_output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal:
        price = self._price(reservation.pool, reservation.model)
        if min(actual_input_tokens, actual_output_tokens, cached_input_tokens) < 0:
            raise ValueError("token counts must be >= 0")
        uncached = max(actual_input_tokens - cached_input_tokens, 0)
        actual = _money(
            (
                Decimal(uncached) * price.input
                + Decimal(cached_input_tokens) * price.cached
                + Decimal(actual_output_tokens) * price.output
            )
            / MILLION
        )
        self._close(reservation, "settle", actual_cost=format(actual, "f"))
        return actual

    def release(self, reservation: Reservation) -> None:
        self._close(reservation, "release")

    def _close(self, reservation: Reservation, kind: str, **details: str) -> None:
        with locked(self._ledger_path):
            if self._find_open(reservation.pool, reservation.id) != reservation:
                raise ValueError("Reservation details do not match the ledger")
            append(self._ledger_path, {
                "kind": kind,
                "id": reservation.id,
                "pool": reservation.pool,
                "model": reservation.model,
                "ts": _utc_now().isoformat(),
                **details,
            })

    def _price(self, pool: str, model: str) -> ModelPrice:
        self._require_pool(pool)
        try:
            return self._prices[pool][model]
        except KeyError as exc:
            raise UnknownModelError(f"No price for {pool}/{model}") from exc

    def _require_pool(self, pool: str) -> PoolCap:
        if pool not in self._caps:
            raise KeyError(f"Unknown pool: {pool}")
        return self._caps[pool]
