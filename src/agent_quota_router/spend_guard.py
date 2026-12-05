"""Hard spend guard: reserve worst-case cost before work, refuse past a cap."""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_UP
from pathlib import Path
from typing import Any, Iterator, Literal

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
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if period == "calendar_month":
        return ts.year == now.year and ts.month == now.month
    # weekly: Monday 00:00 UTC through Sunday
    start = now.date()
    start = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    start = start.fromtimestamp(start.timestamp() - start.weekday() * 86400, tz=timezone.utc)
    return ts >= start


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
            caps[name] = PoolCap(cap=_money(Decimal(str(raw["cap"]))), period=period)  # type: ignore[arg-type]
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

    def spent(self, pool: str, now: datetime | None = None) -> Decimal:
        cap = self._require_pool(pool)
        now = now or _utc_now()
        total = Decimal("0")
        for event in self._read_events():
            if event.get("pool") != pool:
                continue
            ts = datetime.fromisoformat(event["ts"])
            if not _in_period(ts, now, cap.period):
                continue
            kind = event["kind"]
            if kind == "reserve" and event.get("open"):
                total += Decimal(event["estimated_cost"])
            elif kind == "settle":
                total += Decimal(event["actual_cost"])
        return _money(total)

    def remaining(self, pool: str, now: datetime | None = None) -> Decimal:
        cap = self._require_pool(pool)
        left = cap.cap - self.spent(pool, now=now)
        return _money(left if left > 0 else Decimal("0"))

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
        with self._locked():
            cap = self._require_pool(pool)
            used = self.spent(pool)
            if used + estimated > cap.cap:
                raise CapExceededError(
                    f"{pool} cap {cap.cap} would be exceeded: spent {used} plus reserve {estimated}"
                )
            reservation = Reservation(
                id=uuid.uuid4().hex, pool=pool, model=model, estimated_cost=estimated
            )
            self._append(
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
        with self._locked():
            self._close_reservation(reservation.id, expected_open=True)
            self._append(
                {
                    "kind": "settle",
                    "id": reservation.id,
                    "pool": reservation.pool,
                    "model": reservation.model,
                    "actual_cost": format(actual, "f"),
                    "ts": _utc_now().isoformat(),
                }
            )
        return actual

    def release(self, reservation: Reservation) -> None:
        with self._locked():
            self._close_reservation(reservation.id, expected_open=True)
            self._append(
                {
                    "kind": "release",
                    "id": reservation.id,
                    "pool": reservation.pool,
                    "model": reservation.model,
                    "ts": _utc_now().isoformat(),
                }
            )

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

    def _read_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        if not self._ledger_path.exists():
            return events
        with self._ledger_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    events.append(json.loads(line))
        return events

    def _close_reservation(self, reservation_id: str, expected_open: bool) -> None:
        events = self._read_events()
        found = False
        rewritten: list[dict[str, Any]] = []
        for event in events:
            if event.get("kind") == "reserve" and event.get("id") == reservation_id:
                found = True
                if expected_open and not event.get("open"):
                    raise ValueError(f"Reservation {reservation_id} is already closed")
                event = dict(event)
                event["open"] = False
            rewritten.append(event)
        if not found:
            raise KeyError(f"Unknown reservation: {reservation_id}")
        tmp = self._ledger_path.with_suffix(self._ledger_path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            for event in rewritten:
                handle.write(json.dumps(event, separators=(",", ":")) + "\n")
        tmp.replace(self._ledger_path)

    def _append(self, event: dict[str, Any]) -> None:
        with self._ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, separators=(",", ":")) + "\n")

    def _locked(self) -> Iterator[None]:
        return _FileLock(self._ledger_path.with_suffix(self._ledger_path.suffix + ".lock"))


class _FileLock:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def __enter__(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(self._path, os.O_CREAT | os.O_RDWR, 0o644)
        self._acquire(self._fd)

    def __exit__(self, *exc: object) -> None:
        assert self._fd is not None
        self._release(self._fd)
        os.close(self._fd)
        self._fd = None

    @staticmethod
    def _acquire(fd: int) -> None:
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            return
        except (ImportError, OSError):
            pass
        # Portable fallback for environments without flock.
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                os.write(fd, b"1")
                os.lseek(fd, 0, os.SEEK_SET)
                return
            except OSError:
                time.sleep(0.02)
        raise TimeoutError("Could not acquire ledger lock")

    @staticmethod
    def _release(fd: int) -> None:
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
        except (ImportError, OSError):
            pass
