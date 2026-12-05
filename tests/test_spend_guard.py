from decimal import Decimal
from pathlib import Path

import pytest

from agent_quota_router.spend_guard import CapExceededError, SpendGuard, UnknownModelError


def _guard(tmp_path: Path, cap: str = "1.00") -> SpendGuard:
    return SpendGuard.from_config(
        {
            "ledger_path": str(tmp_path / "ledger.jsonl"),
            "input_token_overhead": 0,
            "pools": {"openai": {"cap": cap, "period": "lifetime"}},
            "prices": {
                "openai": {
                    "sample-chat": {"input": "2.0", "cached": "0.2", "output": "8.0"}
                }
            },
        }
    )


def test_reserve_then_settle_records_actual_cost(tmp_path):
    guard = _guard(tmp_path, cap="1.00")
    # 100_000 input + 50_000 output = 0.2 + 0.4 = 0.6
    reservation = guard.reserve("openai", "sample-chat", 100_000, 50_000)
    assert reservation.estimated_cost == Decimal("0.60000000")
    assert guard.spent("openai") == Decimal("0.60000000")
    actual = guard.settle(reservation, actual_input_tokens=50_000, actual_output_tokens=10_000)
    assert actual == Decimal("0.18000000")
    assert guard.spent("openai") == Decimal("0.18000000")
    assert guard.remaining("openai") == Decimal("0.82000000")


def test_refuses_when_reservation_would_pass_the_cap(tmp_path):
    guard = _guard(tmp_path, cap="0.10")
    with pytest.raises(CapExceededError):
        # 0 input + 20_000 output = 0.16, over a 0.10 cap
        guard.reserve("openai", "sample-chat", 0, 20_000)
    assert guard.spent("openai") == Decimal("0")


def test_open_reservations_block_a_second_job(tmp_path):
    guard = _guard(tmp_path, cap="0.50")
    first = guard.reserve("openai", "sample-chat", 0, 50_000)  # 0.40
    with pytest.raises(CapExceededError):
        guard.reserve("openai", "sample-chat", 0, 20_000)  # 0.16 would exceed
    guard.release(first)
    second = guard.reserve("openai", "sample-chat", 0, 20_000)
    assert second.estimated_cost == Decimal("0.16000000")
    assert guard.spent("openai") == Decimal("0.16000000")


def test_unknown_model_is_rejected(tmp_path):
    guard = _guard(tmp_path)
    with pytest.raises(UnknownModelError):
        guard.reserve("openai", "not-a-model", 1, 1)


def test_sample_config_loads(tmp_path):
    sample = Path(__file__).resolve().parents[1] / "examples" / "sample_config.yaml"
    # Copy the sample so the ledger is written under tmp_path.
    text = sample.read_text(encoding="utf-8").replace("ledger_path: ledger.jsonl", f"ledger_path: {tmp_path / 'ledger.jsonl'}")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(text, encoding="utf-8")
    guard = SpendGuard.from_config_file(config_path)
    reservation = guard.reserve("grok", "sample-chat", 1_000, 100)
    guard.release(reservation)
    assert guard.remaining("grok") == Decimal("30.00000000")
