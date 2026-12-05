from pathlib import Path

import pytest

from agent_quota_router.router import NoEligiblePoolError, PoolRouter


def test_picks_cheaper_high_quota_pool_for_coding():
    router = PoolRouter.from_config_file(
        Path(__file__).resolve().parents[1] / "examples" / "sample_pools.yaml"
    )
    decision = router.pick("coding")
    # deepseek has the most remaining quota and the lowest cost among coding pools.
    assert decision.pool == "deepseek"
    names = [name for name, _ in decision.candidates]
    assert "grok" in names
    assert "openai" in names
    assert "gemini" not in names  # writing/review only


def test_writing_prefers_fit_and_cost():
    router = PoolRouter.from_config_file(
        Path(__file__).resolve().parents[1] / "examples" / "sample_pools.yaml"
    )
    decision = router.pick("writing")
    assert decision.pool in {"gemini", "grok"}
    assert {name for name, _ in decision.candidates} == {"gemini", "grok"}


def test_rejects_task_when_no_pool_has_the_skill():
    router = PoolRouter.from_config(
        {
            "min_remaining_pct": 5,
            "pools": [
                {
                    "name": "openai",
                    "remaining_pct": 80,
                    "reset": "2026-12-15T00:00:00Z",
                    "skills": ["coding"],
                    "cost": 1.0,
                }
            ],
        }
    )
    with pytest.raises(NoEligiblePoolError):
        router.pick("coordination")


def test_skips_pools_below_the_floor():
    router = PoolRouter.from_config(
        {
            "min_remaining_pct": 10,
            "pools": [
                {
                    "name": "grok",
                    "remaining_pct": 4,
                    "skills": ["coding"],
                    "cost": 0.5,
                },
                {
                    "name": "openai",
                    "remaining_pct": 40,
                    "skills": ["coding"],
                    "cost": 1.5,
                },
            ],
        }
    )
    decision = router.pick("coding")
    assert decision.pool == "openai"
    assert decision.candidates == (("openai", decision.score),)
