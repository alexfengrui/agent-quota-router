from decimal import Decimal
from pathlib import Path

import pytest

from agent_quota_router.spend_guard import CapExceededError, SpendGuard, UnknownModelError


def _guard(tmp_path: Path, cap: str = "1.00") -> SpendGuard:
    return SpendGuard.from_config(
        {
            "ledger_path": str(tmp_path / "ledger.jsonl"),
            "input_token_overhead": 0,
            "pools": {"prism": {"cap": cap, "period": "lifetime"}},
            "prices": {
                "prism": {
                    "sample-chat": {"input": "2.0", "cached": "0.2", "output": "8.0"}
                }
            },
        }
    )


def test_reserve_then_settle_records_actual_cost(tmp_path):
    guard = _guard(tmp_path, cap="1.00")
    # 100_000 input + 50_000 output = 0.2 + 0.4 = 0.6
    reservation = guard.reserve("prism", "sample-chat", 100_000, 50_000)
    assert reservation.estimated_cost == Decimal("0.60000000")
    assert guard.spent("prism") == Decimal("0.60000000")
    actual = guard.settle(reservation, actual_input_tokens=50_000, actual_output_tokens=10_000)
    assert actual == Decimal("0.18000000")
    assert guard.spent("prism") == Decimal("0.18000000")
    assert guard.remaining("prism") == Decimal("0.82000000")


def test_refuses_when_reservation_would_pass_the_cap(tmp_path):
    guard = _guard(tmp_path, cap="0.10")
    with pytest.raises(CapExceededError):
        # 0 input + 20_000 output = 0.16, over a 0.10 cap
        guard.reserve("prism", "sample-chat", 0, 20_000)
    assert guard.spent("prism") == Decimal("0")


def test_open_reservations_block_a_second_job(tmp_path):
    guard = _guard(tmp_path, cap="0.50")
    first = guard.reserve("prism", "sample-chat", 0, 50_000)  # 0.40
    with pytest.raises(CapExceededError):
        guard.reserve("prism", "sample-chat", 0, 20_000)  # 0.16 would exceed
    guard.release(first)
    second = guard.reserve("prism", "sample-chat", 0, 20_000)
    assert second.estimated_cost == Decimal("0.16000000")
    assert guard.spent("prism") == Decimal("0.16000000")


def test_unknown_model_is_rejected(tmp_path):
    guard = _guard(tmp_path)
    with pytest.raises(UnknownModelError):
        guard.reserve("prism", "not-a-model", 1, 1)


def test_sample_config_loads(tmp_path):
    sample = Path(__file__).resolve().parents[1] / "examples" / "sample_config.yaml"
    # Copy the sample so the ledger is written under tmp_path.
    text = sample.read_text(encoding="utf-8").replace("ledger_path: ledger.jsonl", f"ledger_path: {tmp_path / 'ledger.jsonl'}")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(text, encoding="utf-8")
    guard = SpendGuard.from_config_file(config_path)
    reservation = guard.reserve("quill", "sample-chat", 1_000, 100)
    guard.release(reservation)
    assert guard.remaining("quill") == Decimal("30.00000000")


def _race(directory, barrier, results):
    guard = _guard(directory, "0.40")
    barrier.wait(timeout=20)
    try:
        guard.reserve("prism", "sample-chat", 0, 50_000)
        results.put("reserved")
    except CapExceededError:
        results.put("refused")


def test_simultaneous_processes_cannot_overspend(tmp_path):
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    results = ctx.Queue()
    workers = [ctx.Process(target=_race, args=(tmp_path, barrier, results)) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert worker.exitcode == 0
    assert sorted(results.get(timeout=2) for _ in workers) == ["refused"] * 3 + ["reserved"]
    assert _guard(tmp_path).spent("prism") == Decimal("0.40")


def test_fallback_lock(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from threading import Barrier
    from agent_quota_router import _journal

    monkeypatch.setattr(_journal, "fcntl", None)
    barrier = Barrier(4)
    results = Queue()
    with ThreadPoolExecutor(4) as workers:
        tasks = [workers.submit(_race, tmp_path, barrier, results) for _ in range(4)]
        for task in tasks:
            task.result()
    assert [results.get_nowait() for _ in tasks].count("reserved") == 1
    marker = tmp_path / "ledger.jsonl.exclusive"
    marker.touch(exist_ok=False)
    clock = iter((0, 11))
    monkeypatch.setattr(_journal.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError):
        _guard(tmp_path).spent("prism")


def test_reconcile_and_close_once(tmp_path):
    from dataclasses import replace

    guard = _guard(tmp_path)
    first = guard.reserve("prism", "sample-chat", 0, 50_000)
    second = guard.reserve("prism", "sample-chat", 0, 50_000)
    guard.settle(first, 0, 25_000)
    state = guard.summary("prism", stale_after_seconds=0)
    assert state.settled == Decimal("0.20")
    assert state.reserved == state.remaining == Decimal("0.40")
    assert state.open_reservations == (second,)
    assert state.stale_ids == (second.id,)
    with pytest.raises(ValueError):
        guard.release(first)
    with pytest.raises(ValueError):
        guard.release(replace(second, model="other"))
    guard.release(second)
    assert guard.remaining("prism") == Decimal("0.80")


@pytest.mark.parametrize("period", ["weekly", "calendar_month"])
def test_legacy_ledger_and_rollover(tmp_path, period):
    import json
    from datetime import datetime, timezone

    path = tmp_path / "ledger.jsonl"
    entry = dict(pool="prism", model="draft", ts="2039-12-01T12:00:00", id="one")
    records = [
        dict(entry, kind="reserve", open=False, estimated_cost="1"),
        dict(entry, kind="settle", actual_cost="0.30"),
        dict(entry, id="two", kind="reserve", open=True, estimated_cost="0.20"),
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in records))
    guard = SpendGuard.from_config({"pools": {"prism": {"period": period, "cap": 1}}}, tmp_path)
    assert guard.spent("prism", datetime(2039, 12, 1, 14)) == Decimal("0.5")
    assert guard.spent("prism", datetime(2040, 1, 1, tzinfo=timezone.utc)) == Decimal("0.2")


def test_bad_ledger_blocks_reservation(tmp_path):
    guard = _guard(tmp_path)
    path = tmp_path / "ledger.jsonl"
    path.write_text('{"partial"')
    with pytest.raises(ValueError, match="Incomplete"):
        guard.reserve("prism", "sample-chat", 1, 1)
    assert path.read_text() == '{"partial"'


def test_invalid_inputs(tmp_path):
    guard = _guard(tmp_path)
    with pytest.raises(KeyError):
        guard.spent("missing")
    with pytest.raises(ValueError):
        guard.reserve("prism", "sample-chat", -1, 1)
    hold = guard.reserve("prism", "sample-chat", 1, 0)
    with pytest.raises(ValueError):
        guard.settle(hold, 0, -1)
    with pytest.raises(ValueError):
        guard.summary("prism", stale_after_seconds=-1)
    for bad in [
        {"input_token_overhead": -1},
        {"pools": {"prism": {"period": "unknown"}}},
        {"prices": {"prism": {"draft": {"input": -1, "output": 1}}}},
    ]:
        with pytest.raises(ValueError):
            SpendGuard.from_config(bad, tmp_path)


def test_cap_precision_never_rounds_up(tmp_path):
    guard = _guard(tmp_path, "0.399999999")
    with pytest.raises(CapExceededError):
        guard.reserve("prism", "sample-chat", 0, 50_000)
    with pytest.raises(ValueError):
        _guard(tmp_path, "-1")


def test_competing_settle_and_release(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    guard = _guard(tmp_path)
    hold = guard.reserve("prism", "sample-chat", 0, 50_000)
    barrier = Barrier(2)

    def close(method):
        worker = _guard(tmp_path)
        barrier.wait(timeout=5)
        try:
            if method == "settle":
                worker.settle(hold, 0, 25_000)
            else:
                worker.release(hold)
            return method
        except ValueError as exc:
            assert "closed" in str(exc)

    with ThreadPoolExecutor(2) as workers:
        winners = [result for result in workers.map(close, ["settle", "release"]) if result]
    assert len(winners) == 1
    assert guard.spent("prism") == (Decimal("0.2") if winners == ["settle"] else 0)
    assert len((tmp_path / "ledger.jsonl").read_text().splitlines()) == 2
