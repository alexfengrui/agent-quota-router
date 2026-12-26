# agent-quota-router

Choose a worker from a quota snapshot, reserve its maximum cost before dispatch, and require an independent reviewer. Runs locally on Python 3.10+ with no runtime dependencies. The caller supplies readings, prices and model identities. All examples are fictional.

## Try it

From the repository root, in a virtual environment:

```sh
python -m pip install -e .
aqr demo
```

```text
Route    coding -> ember
Reserve  0.00372800
Settle   0.00256000 spent, 0.99744000 left
Review   quill/proof -> PASS (round 1)
```

The demo uses a temporary ledger and a simulated verdict. Every command also works as `python -m agent_quota_router`.

## Architecture

```text
Quota + skills --> PoolRouter --> SpendGuard --> Worker --> Settle or release
                       |          reserve first    |              |
                       |                           v              v
                       |                    Independent review  Ledger
                       v                                          |
                Ranked decisions + pool status + optional events <-+
                                      |
                                JSON snapshot
                                      |
                                aqr dashboard --> Offline HTML
```

## Inspect a snapshot offline

Open [the synthetic demo](docs/demo.html) from a local checkout or generate a report:

```sh
aqr dashboard --input examples/snapshot.json --out report.html
# Or capture current pool status and open holds
aqr status --pools examples/sample_pools.yaml --config examples/sample_config.yaml --json > snapshot.json
aqr dashboard --input snapshot.json --out report.html
```

Open `report.html` directly in a browser. Filter reservation events, expand ranked
decisions or switch themes. All assets are inline. Only countdowns advance.
Regenerate the report to refresh balances and eligibility.

For a full report, follow [the sample snapshot](examples/snapshot.json):

- Put the status map under `pools`. Each pool requires `remaining_pct` (0–100 or null),
  `settled`, `reserved` and `remaining`. Add optional `model`, `cap` and ISO 8601
  `reset` (UTC by default). Bars highlight ≤25% and ≤10%. Task labels show the
  router's actual policy results.
- Supply `events` as an array of spend ledger records in append order. Without
  it the audit lists open holds from status. Costs use the configured price units.
- Supply `decisions` as an array of `aqr pick --json` results, optionally adding
  a `task` label. The report displays recorded scores.
- For synthetic data only, set `replay_from` to an ISO timestamp to start the
  countdowns there each time the page opens. Otherwise they use the browser clock.

## Route a task

```sh
aqr pick --pools examples/sample_pools.yaml --task coding --json
aqr status --pools examples/sample_pools.yaml --config examples/sample_config.yaml
```

The reader supports a YAML subset with indented mappings, block lists and scalars. See [sample pools](examples/sample_pools.yaml). For live snapshots, set a freshness limit and refresh the timestamp on each measurement. A pool can supply one `remaining_pct` and optional `reset`, or a list of windows.

```yaml
max_age_seconds: 300
sampled_at: "2040-01-01T12:00:00Z"
pause_pct: 10
reserve_pct: 25
specialist_tasks:
  - review
pools:
  - name: ember
    skills:
      - coding
      - review
    cost: 1
    windows:
      - remaining_pct: 72
        reset: "2040-01-01T13:00:00Z"
      - remaining_pct: 20
        reset: "2040-01-04T00:00:00Z"
```

- Missing or invalid quota in any window disqualifies the pool. With `max_age_seconds`, missing, future and expired timestamps also disqualify it. The stricter of the pool and snapshot limits applies. Window timestamps override pool timestamps, which override the snapshot timestamp. Naive times use UTC.
- The lowest percentage governs eligibility. Here 20% permits review only. At or below 10% both tasks pause. Without band settings the legacy minimum is 5%.
- Eligible pools score on remaining quota, relative cost and skill fit. The tightest window adds up to 0.05 points for an approaching reset, halving at one day. A past reset earns zero. Inspect `RoutingDecision.candidates` for ranked scores.

## Reserve and reconcile

```sh
cfg=examples/sample_config.yaml
aqr reserve --config "$cfg" --pool ember --model sample-chat --input-tokens 1000 --max-output-tokens 200
# Substitute the returned id in one of these commands.
aqr settle --config "$cfg" --id ID --input-tokens 800 --output-tokens 120
aqr release --config "$cfg" --id ID
```

[Spend configuration](examples/sample_config.yaml) sets prices per million tokens, input overhead and per-pool caps. Relative ledger paths resolve beside the config. Settlement uses actual usage, even if it exceeds the estimate. Bound worker output and reserve enough input before sending a job.

```python
from agent_quota_router import PoolRouter, SpendGuard

router = PoolRouter.from_config_file("examples/sample_pools.yaml")
guard = SpendGuard.from_config_file("examples/sample_config.yaml")
pool = router.pick("coding").pool
hold = guard.reserve(pool, "sample-chat", 1000, 200)
# Dispatch here. Use the billed token counts when available.
guard.settle(hold, 800, 120)
print(guard.summary(pool, stale_after_seconds=900))
```

`summary()` reports settled cost for the current period, open holds, reserved cost, remaining cap and stale IDs. Periods are lifetime, calendar month or weekly starting Monday, all in UTC. Open holds count across rollovers until closed. After a timeout, check billing before settling or releasing. Use `status --json` to recover IDs. Money is serialized as decimal strings. Operational errors exit 1 and argument errors exit 2.

Run cooperating workers on one host with the same config and local ledger path. A sidecar lock covers each read/check/append transaction. POSIX uses `flock`. Without it, exclusive file creation provides mutual exclusion. If a fallback worker crashes, verify all writers have stopped before removing its `.exclusive` marker. A truncated final record stops processing until repaired.

## Enforce independent review

```sh
aqr review-check --author-model draft --author-provider ember --reviewer-model proof --reviewer-provider quill --json
```

Use canonical provider family IDs from your model registry. Strict mode rejects matching models or families, including provider paths sharing the same first component. The Python API accepts aliases. Set `strict=False` to require only distinct models. The orchestrator supplies a sanitized artifact and withholds author identity from the reviewer.

```python
from agent_quota_router import CrossModelReviewGuard

guard = CrossModelReviewGuard("reviews.jsonl", max_rounds=2,
                              provider_families={"ember-lab": "ember"})
pair = dict(author_model="draft", author_provider="ember-lab",
            reviewer_model="proof", reviewer_provider="quill")
guard.check(**pair)  # Before dispatch
receipt = guard.record("job-7", "BLOCK", **pair)
```

`record` repeats the identity check and appends a timestamped PASS or BLOCK receipt. Both consume one round per job ID across restarts. The default limit is three. Use a separate journal for reviews.

## Development

```sh
python -m pip install -e ".[dev]"
pytest -q --cov=agent_quota_router --cov-report=term-missing --cov-fail-under=95
```

[MIT license](LICENSE)
