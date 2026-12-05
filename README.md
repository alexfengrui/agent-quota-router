# agent-quota-router

A small, generic toolkit for running several AI agents and model pools from one coordinator.

It is built and run with **Grok Bot as the single coordinator window**. The coordinator does not guess at budget: it reads remaining quota, picks a pool, reserves worst-case cost, then sends the job. The model that writes a change never reviews that change.

The sample numbers in this repository are fictional. They are not a live balance or a personal cap.

## Method

1. **Read remaining quota** for each pool on a sensible schedule. Read often enough that routing stays current, but not on every trivial token. Persist a snapshot (remaining percentage, reset time, skills, cost).
2. **Route each job** by three factors, in this order of intent:
   1. remaining quota (skip a pool that is nearly empty or about to reset unused capacity too late);
   2. model fit for the job (a pool must list the task type among its skills);
   3. token cost (prefer a cheaper eligible pool when quota and fit are close).
3. **Hard spend guard.** Before any billed API call, estimate the worst-case cost (input with a small overhead, plus a full `max_output_tokens` completion). Reserve that amount in a JSONL ledger. If reserved spend plus the new estimate would pass the cap, refuse the call. Open reservations count as spent so two jobs cannot oversubscribe the same budget. After the call, settle the actual usage or release the reservation on failure.
4. **Cross-model blind review.** The model that wrote the work never reviews it. A different model (ideally a different pool) reviews a desensitized diff and records a pass or fail.
5. **One-PR-per-job ledger on GitHub, with CI.** Each job lands as its own pull request. CI runs the unit tests in this repository (and any job-specific checks) before merge.

```mermaid
flowchart TD
  user[User] --> coordinator[Grok Bot - single coordinator window]
  coordinator --> snapshot[Read remaining quota snapshot]
  snapshot --> router[Route by remaining quota, model fit, and cost]
  router --> guard[Reserve worst-case cost]
  guard -->|over cap| refuse[Refuse the call]
  guard -->|reserved| worker[Selected model or agent]
  worker --> review[Blind review by a different model]
  review --> pr[One pull request per job plus CI]
```

## What is in this package

- `SpendGuard` — configurable caps, fictional sample prices, JSONL ledger, reserve / settle / release.
- `PoolRouter` — scores a YAML snapshot of pools and picks one for a task type.
- Unit tests and a GitHub Actions workflow that runs them.

## Quick start

```bash
pip install -e ".[dev]"
pytest -q
```

```python
from agent_quota_router import PoolRouter, SpendGuard

router = PoolRouter.from_config_file("examples/sample_pools.yaml")
decision = router.pick("coding")
print(decision.pool, decision.reason)

guard = SpendGuard.from_config_file("examples/sample_config.yaml")
reservation = guard.reserve(
    decision.pool,
    "sample-chat",
    estimated_input_tokens=1_000,
    max_output_tokens=200,
)
try:
    # Place the real API call here, then settle with actual token usage.
    guard.settle(reservation, actual_input_tokens=800, actual_output_tokens=120)
except Exception:
    guard.release(reservation)
    raise
```

Caps, periods (`lifetime`, `calendar_month`, `weekly`), and prices all come from the sample config. Point `ledger_path` at a file you control. Do not put API keys in the config or the ledger.

## Sample pools

The example snapshot includes Grok, OpenAI, Gemini, and DeepSeek with made-up remaining percentages and costs. Replace the snapshot with your own readings before using this in a real dispatcher.

## License

MIT. See `LICENSE`.

## 中文简介

这是一个通用的多智能体额度路由和花费硬闸示例：按剩余额度、任务匹配和成本选池；每次调用前按最坏费用预占，超限则拒绝；写结果的模型不参与评审；每个任务对应一个 GitHub pull request，并由 CI 跑测试。协调窗口是 Grok Bot。仓库里的数字都是虚构示例，不是真实余额。
