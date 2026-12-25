import json
from pathlib import Path
import subprocess
import sys

from agent_quota_router.cli import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
POOLS = ["--pools", str(EXAMPLES / "sample_pools.yaml")]
PAIR = ["review-check", "--author-model", "draft", "--author-provider", "ember",
        "--reviewer-model", "proof", "--reviewer-provider"]


def test_module_end_to_end():
    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "agent_quota_router", *args],
            capture_output=True, text=True, timeout=15,
        )

    demo = run("demo")
    assert demo.returncode == 0
    assert "0.99744000 left" in demo.stdout and "PASS" in demo.stdout
    rejected = run(*PAIR, "ember", "--json")
    assert rejected.returncode == 1
    assert "provider" in json.loads(rejected.stdout)["error"]
    assert run("reserve").returncode == 2


def test_cli_routing_and_review(capsys):
    assert main(["pick", *POOLS, "--task", "coding"]) == 0
    assert "Selected ember" in capsys.readouterr().out
    assert main(["pick", *POOLS, "--task", "coding", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["pool"] == "ember"
    assert main(["pick", *POOLS, "--task", "unknown"]) == 1
    assert "No eligible pool" in capsys.readouterr().err
    assert main([*PAIR, "quill"]) == 0
    assert "True" in capsys.readouterr().out
    assert main([*PAIR, "ember", "--json"]) == 1
    assert "provider" in json.loads(capsys.readouterr().out)["error"]


def test_demo_is_isolated(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["demo"]) == 0
    assert "quill/proof -> PASS" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_separate_cli_calls_share_ledger(tmp_path, capsys):
    config = tmp_path / "config.yaml"
    config.write_bytes((EXAMPLES / "sample_config.yaml").read_bytes())
    cfg = ["--config", str(config)]

    def execute(*args, expected=0):
        assert main([*args, *cfg, "--json"]) == expected
        return json.loads(capsys.readouterr().out)

    reserve = ["reserve", "--pool", "ember", "--model", "sample-chat",
               "--input-tokens", "1000", "--max-output-tokens", "200"]
    first = execute(*reserve)["id"]
    status = execute("status", *POOLS, "--stale-after-seconds", "0")["ember"]
    assert status["stale_ids"] == [first]
    assert status["open_reservations"][0]["id"] == first
    assert execute("release", "--id", first)["released"] == first
    assert "error" in execute("release", "--id", first, expected=1)
    assert "error" in execute("release", "--id", "missing", expected=1)
    second = execute(*reserve)["id"]
    result = execute("settle", "--id", second, "--input-tokens", "800", "--output-tokens", "120")
    assert result["actual_cost"] == "0.00102400"
    assert main(["status", *POOLS, *cfg]) == 0
    assert "left=19.99897600" in capsys.readouterr().out
