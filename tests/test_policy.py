from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json

import pytest

from agent_quota_router import CrossModelReviewGuard, NoEligiblePoolError, PoolRouter

NOW = datetime(2040, 1, 1, 12, tzinfo=timezone.utc)
BASE = {"name": "quill", "skills": ["coding", "review"], "cost": 1, "remaining_pct": 70}


@pytest.mark.parametrize("bad", [
    {}, {"remaining_pct": None}, {"remaining_pct": 101}, {"remaining_pct": "nan"},
    {"remaining_pct": True}, {"remaining_pct": 90, "sampled_at": None},
    {"remaining_pct": 90, "sampled_at": "bad"},
    {"remaining_pct": 90, "sampled_at": "2040-01-01T12:00:01Z"},
    {"remaining_pct": 90, "sampled_at": "2040-01-01T11:54:59Z"},
])
def test_one_bad_window_excludes_entire_pool(bad):
    router = PoolRouter.from_config({
        "max_age_seconds": 300, "sampled_at": "2040-01-01T11:55:00",
        "pools": [dict(BASE, windows=[BASE, bad]), dict(BASE, name="ember")],
    })
    assert [name for name, _ in router.pick("coding", now=NOW).candidates] == ["ember"]


def test_freshness_rechecked_each_pick():
    router = PoolRouter.from_config({"max_age_seconds": 0, "pools": [
        BASE, dict(BASE, name="ember", sampled_at=NOW),
    ]})
    assert router.pick("coding", now=NOW).pool == "ember"
    with pytest.raises(NoEligiblePoolError, match="missing sampled_at.*stale"):
        router.pick("coding", now=NOW.replace(second=1))


@pytest.mark.parametrize("settings", [
    {"max_age_seconds": -1}, {"pause_pct": 101}, {"reserve_pct": -1},
    {"weights": {"remaining": 0, "cost": 0, "fit": 0}},
])
def test_invalid_policy(settings):
    with pytest.raises(ValueError):
        PoolRouter.from_config({"pools": [BASE], **settings})


@pytest.mark.parametrize("pct, permitted", [(10, []), (25, ["review"]), (26, ["coding", "review"])])
def test_reserve_band(pct, permitted):
    router = PoolRouter.from_config({
        "pause_pct": 10, "reserve_pct": 25, "specialist_tasks": ["review"],
        "pools": [dict(BASE, remaining_pct=pct)],
    })
    for task in BASE["skills"]:
        if task in permitted:
            assert router.pick(task).pool == "quill"
        else:
            with pytest.raises(NoEligiblePoolError):
                router.pick(task)


def test_urgency_uses_tightest_window():
    router = PoolRouter.from_config({"pools": [
        dict(BASE, name="ember", windows=[
            {"remaining_pct": 80, "reset": "2040-01-01T12:01:00Z"},
            {"remaining_pct": 60, "reset": "2040-01-06T00:00:00Z"},
        ]),
        dict(BASE, remaining_pct=59, reset="2040-01-01T13:00:00Z"),
        dict(BASE, name="glint", remaining_pct=60, reset="2039-12-31T00:00:00Z"),
    ]})
    assert router.pick("coding", now=NOW).pool == "quill"


PAIR = dict(author_model="draft", author_provider="ember", reviewer_model="proof",
            reviewer_provider="quill")


@pytest.mark.parametrize("changes", [
    {"reviewer_model": " DRAFT "}, {"reviewer_provider": " EMBER "},
    {"reviewer_provider": "ember/lab"}, {"reviewer_provider": "spark"},
    {"author_provider": ""}, {"author_model": " "},
])
def test_rejected_review_has_no_receipt(tmp_path, changes):
    path = tmp_path / "reviews.jsonl"
    guard = CrossModelReviewGuard(path, provider_families={"spark": "ember"})
    with pytest.raises(ValueError):
        guard.record("job", "PASS", **{**PAIR, **changes})
    assert not path.exists()


def test_gateway_alias_blocks_same_family_review():
    guard = CrossModelReviewGuard(provider_families={"openrouter/anthropic": "anthropic"})
    with pytest.raises(ValueError, match="different provider family"):
        guard.check("draft", "openrouter/anthropic", "proof", "anthropic")


def test_gateway_alias_allows_cross_family_review():
    guard = CrossModelReviewGuard(provider_families={"openrouter/anthropic": "anthropic"})
    assert guard.check("draft", "openrouter/anthropic", "proof", "openai")


def test_gateway_alias_takes_precedence_over_prefix():
    guard = CrossModelReviewGuard(provider_families={
        "openrouter": "openai", "openrouter/anthropic": "anthropic",
    })
    assert guard.check("draft", " OpenRouter/Anthropic ", "proof", "openai")
    with pytest.raises(ValueError, match="different provider family"):
        guard.check("draft", "openrouter/other", "proof", "openai")


def test_relaxed_policy_and_invalid_verdict(tmp_path):
    with pytest.raises(ValueError):
        CrossModelReviewGuard(max_rounds=0)
    guard = CrossModelReviewGuard(tmp_path / "reviews.jsonl", strict=False)
    assert guard.check("draft", "ember", "proof", "ember")
    with pytest.raises(ValueError):
        guard.check("draft", "ember", "draft", "quill")
    with pytest.raises(ValueError):
        guard.record("job", "MAYBE", **PAIR)


def test_round_limit_persists_across_workers(tmp_path):
    path = tmp_path / "reviews.jsonl"
    guard = CrossModelReviewGuard(path, max_rounds=2)
    first = guard.record("job", "BLOCK", **PAIR)
    prefix = path.read_bytes()

    def attempt(_):
        try:
            return CrossModelReviewGuard(path, max_rounds=2).record("job", "PASS", **PAIR)
        except ValueError as exc:
            assert "limit" in str(exc)

    with ThreadPoolExecutor(4) as workers:
        accepted = [r for r in workers.map(attempt, range(4)) if r]
    assert len(accepted) == 1
    assert accepted[0]["round"] == 2
    assert guard.record("another", "PASS", **PAIR)["round"] == 1
    assert path.read_bytes().startswith(prefix)
    assert list(map(json.loads, path.read_text().splitlines()))[:2] == [first, accepted[0]]


@pytest.mark.parametrize("global_limit,pool_limit", [(None, 30), (60, 30), (30, 60)])
def test_pool_limit_cannot_weaken_snapshot_policy(global_limit, pool_limit):
    pool = dict(BASE, sampled_at="2040-01-01T11:59:15Z", max_age_seconds=pool_limit)
    router = PoolRouter.from_config({"max_age_seconds": global_limit, "pools": [pool]})
    with pytest.raises(NoEligiblePoolError, match="stale"):
        router.pick("coding", now=NOW)


def test_invalid_pool_configuration():
    with pytest.raises(ValueError):
        PoolRouter([])
    with pytest.raises(ValueError):
        PoolRouter.from_config({"pools": [dict(BASE, cost="NaN")]})
