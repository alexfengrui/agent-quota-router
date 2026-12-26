import json
from html import escape
from pathlib import Path

import pytest

from agent_quota_router.cli import main
from agent_quota_router.dashboard import render

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "snapshot.json"


def test_demo_reproducible(tmp_path):
    output = tmp_path / "demo.html"
    assert main(["dashboard", "--input", str(SAMPLE), "--out", str(output)]) == 0
    page = output.read_text(encoding="utf-8")
    assert page == (ROOT / "docs" / "demo.html").read_text(encoding="utf-8")
    assert "coding → ember" in page and "review → prism" in page
    assert 'data-kind="release"' in page and "Stale: r-841" in page
    assert page.count("<progress ") == page.count("<time ") == 4
    assert "default-src 'none'" in page
    assert "https:" not in page and "http:" not in page


def test_raw_status_with_hold(tmp_path, capsys):
    config = tmp_path / "config.yaml"
    config.write_bytes((ROOT / "examples" / "sample_config.yaml").read_bytes())
    cfg = ["--config", str(config), "--json"]
    assert main(["reserve", *cfg, "--pool", "ember", "--model", "sample-chat",
                 "--input-tokens", "1000", "--max-output-tokens", "200"]) == 0
    hold = json.loads(capsys.readouterr().out)
    assert main(["status", *cfg, "--pools", str(ROOT / "examples" / "sample_pools.yaml")]) == 0
    status = json.loads(capsys.readouterr().out)
    status["pools"] = status.pop("quill")
    status["pools"]["remaining_pct"] = None
    page = render(status)
    assert "Unknown" in page and "Open reservations" in page
    assert hold["id"] in page and hold["estimated_cost"] in page
    assert "No decisions supplied" in page


def test_snapshot_data_only_appears_as_escaped_text():
    marker = """<&"'></script><b>markup</b>"""
    snapshot = json.loads(SAMPLE.read_text())
    snapshot["pools"][marker] = snapshot["pools"].pop("ember")
    snapshot["events"][0]["model"] = marker
    snapshot["decisions"][0]["reason"] = marker
    page = render(snapshot)
    assert marker not in page
    assert page.count(escape(marker)) == 3
    assert page.split("<script>")[1] == render({}).split("<script>")[1]


@pytest.mark.parametrize("invalid", [
    "broken", "[]", '{"pool": {"remaining_pct": 101}}',
    '{"pool": {"remaining_pct": "NaN"}}', '{"pool": {"remaining_pct": 0, "reset": "bad"}}',
    '{"pools": {}, "events": [{"kind": "unknown"}]}',
    '{"pools": {}, "decisions": [{"candidates": [], "pool": 1}]}',
])
def test_invalid_input_preserves_output(tmp_path, capsys, invalid):
    source = tmp_path / "data.json"
    source.write_text(invalid)
    output = tmp_path / "report.html"
    output.write_text("old report")
    assert main(["dashboard", "--input", str(source), "--out", str(output)]) == 1
    assert capsys.readouterr().err.startswith("aqr:")
    assert output.read_text() == "old report"


def test_reject_overwriting_source(tmp_path):
    source = tmp_path / "data.json"
    source.write_text("{}")
    assert main(["dashboard", "--input", str(source), "--out", str(source)]) == 1
    assert source.read_text() == "{}"
