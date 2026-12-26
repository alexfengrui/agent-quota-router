"""Command line interface for local routing and spend simulation."""

import argparse
import json
import sys
from dataclasses import asdict
from decimal import DecimalException
from pathlib import Path
from tempfile import TemporaryDirectory

from .review_guard import CrossModelReviewGuard
from .router import PoolRouter
from .spend_guard import SpendGuard


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aqr")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="walk through a fictional job in a temporary directory")
    dashboard = commands.add_parser("dashboard", help="generate a self-contained HTML report")
    dashboard.add_argument("--input", type=Path, required=True)
    dashboard.add_argument("--out", type=Path, required=True)
    dashboard.set_defaults(json=False)
    pick = commands.add_parser("pick", help="select a pool for a task")
    pick.add_argument("--task", required=True)
    status = commands.add_parser("status", help="inspect quota and spend by pool")
    status.add_argument("--stale-after-seconds", type=float, default=3600)
    for sub in (pick, status):
        sub.add_argument("--pools", required=True, metavar="PATH")

    reserve = commands.add_parser("reserve", help="hold the worst-case cost")
    reserve.add_argument("--pool", required=True)
    reserve.add_argument("--model", required=True)
    reserve.add_argument("--max-output-tokens", type=int, required=True)
    settle = commands.add_parser("settle", help="record actual usage")
    settle.add_argument("--output-tokens", type=int, required=True)
    release = commands.add_parser("release", help="cancel an unbilled reservation")
    for sub in (settle, release):
        sub.add_argument("--id", required=True)
    for sub in (reserve, settle):
        sub.add_argument("--input-tokens", type=int, required=True)
        sub.add_argument("--cached-input-tokens", type=int, default=0)
    for sub in (status, reserve, settle, release):
        sub.add_argument("--config", required=True, metavar="PATH")

    review = commands.add_parser("review-check", help="check reviewer independence")
    for role in ("author", "reviewer"):
        review.add_argument(f"--{role}-model", required=True)
        review.add_argument(f"--{role}-provider", required=True)
    for sub in (pick, status, reserve, settle, release, review):
        sub.add_argument("--json", action="store_true", help="emit machine-readable results")
    return parser


def _demo() -> None:
    router = PoolRouter.from_config({"pools": [
        {"name": "ember", "remaining_pct": 80, "skills": ["coding"], "cost": 1},
        {"name": "quill", "remaining_pct": 55, "skills": ["coding", "review"], "cost": 2},
    ]})
    pool = router.pick("coding").pool
    print(f"Route    coding -> {pool}")
    with TemporaryDirectory() as directory:
        guard = SpendGuard.from_config({
            "pools": {pool: {"cap": 1}},
            "prices": {pool: {"draft": {"input": 2, "output": 8}}},
        }, base_dir=directory)
        hold = guard.reserve(pool, "draft", 1000, 200)
        print(f"Reserve  {hold.estimated_cost:f}")
        actual = guard.settle(hold, 800, 120)
        print(f"Settle   {actual:f} spent, {guard.remaining(pool):f} left")
        reviewer = router.pick("review").pool
        audit = CrossModelReviewGuard(Path(directory) / "reviews.jsonl")
        receipt = audit.record(
            "demo", "PASS", author_model="draft", author_provider=pool,
            reviewer_model="proof", reviewer_provider=reviewer,
        )
        print(f"Review   {reviewer}/proof -> {receipt['verdict']} (round {receipt['round']})")


def _run(args: argparse.Namespace) -> dict:
    if args.command == "pick":
        return asdict(PoolRouter.from_config_file(args.pools).pick(args.task))
    if args.command == "review-check":
        CrossModelReviewGuard().check(
            args.author_model, args.author_provider, args.reviewer_model, args.reviewer_provider
        )
        return {"allowed": True}

    guard = SpendGuard.from_config_file(args.config)
    if args.command == "status":
        pools = PoolRouter.from_config_file(args.pools).status()
        for name, info in pools.items():
            info.update(asdict(guard.summary(name, stale_after_seconds=args.stale_after_seconds)))
        return pools
    if args.command == "reserve":
        return asdict(guard.reserve(
            args.pool, args.model, args.input_tokens, args.max_output_tokens, args.cached_input_tokens
        ))
    hold = guard.reservation(args.id)
    if args.command == "settle":
        actual = guard.settle(hold, args.input_tokens, args.output_tokens, args.cached_input_tokens)
        return {"id": args.id, "actual_cost": actual}
    guard.release(hold)
    return {"released": args.id}


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "demo":
            _demo()
            return 0
        if args.command == "dashboard":
            from .dashboard import generate

            generate(args.input, args.out)
            return 0
        result = _run(args)
    except (ValueError, KeyError, RuntimeError, OSError, DecimalException, TypeError, AttributeError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"aqr: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, default=str, allow_nan=False))
    elif args.command == "pick":
        print(result["reason"])
    elif args.command == "status":
        for pool, info in result.items():
            print(f"{pool}  quota={info['remaining_pct']}%  settled={info['settled']:f}  "
                  f"reserved={info['reserved']:f}  left={info['remaining']:f}  "
                  f"stale={len(info['stale_ids'])}  tasks={info['tasks']}")
    else:
        for key, value in result.items():
            print(f"{key}: {value}")
    return 0
