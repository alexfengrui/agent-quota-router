"""Offline snapshots. Only escaped text and validated numbers enter the HTML."""

import json
from decimal import Decimal
from html import escape
from importlib.resources import files
from pathlib import Path

from .router import _timestamp


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("expected a text field")
    return escape(value)


def _number(value: object) -> Decimal:
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("expected a finite number")
    return number or Decimal(0)


def _clock(value: str | None) -> str:
    instant = _timestamp(value)
    if instant is None:
        return ""
    return instant.isoformat()


def _pool(name: str, info: dict) -> str:
    quota = info["remaining_pct"]
    bar = "Unknown"
    if quota is not None:
        pct = _number(quota)
        if not 0 <= pct <= 100:
            raise ValueError("quota must be between 0 and 100")
        band = "critical" if pct <= 10 else "low" if pct <= 25 else "normal"
        bar = (f'<strong>{pct}%</strong><progress class="{band}" aria-label="Quota left" '
               f'max="100" value="{pct}"></progress>')

    reset = _clock(info.get("reset"))
    timer = f'<time datetime="{reset}">{reset}</time>' if reset else "—"
    tasks = " · ".join(
        f"{_text(task)}: {_text(reason)}" for task, reason in info.get("tasks", {}).items()
    )
    stale = ", ".join(map(_text, info.get("stale_ids", [])))
    alert = f'<small class="critical">Stale: {stale}</small>' if stale else ""
    cap = f' / {_number(info["cap"])}' if "cap" in info else ""
    remaining = _number(info["remaining"])
    warning = ' class="critical"' if remaining <= 0 else ""
    return f"""<tr>
<td><b>{_text(name)}</b><small>{_text(info.get("model", ""))}</small></td>
<td>{bar}<small>{tasks}</small></td><td>{timer}</td>
<td>{_number(info["settled"])}</td><td>{_number(info["reserved"])}{alert}</td>
<td{warning}><b>{remaining}</b>{cap}</td></tr>"""


def _event(event: dict) -> str:
    kind = event.get("kind", "open")
    cost_key = {"open": "estimated_cost", "reserve": "estimated_cost",
                "settle": "actual_cost", "release": None}[kind]
    amount = _number(event[cost_key]) if cost_key else "—"
    return f"""<tr data-kind="{kind}">
<td>{_text(event.get("ts", "—"))}</td><td><span class="tag {kind}">{kind}</span></td>
<td>{_text(event["pool"])}</td><td>{_text(event["model"])}</td>
<td>{amount}</td><td>{_text(event["id"])}</td></tr>"""


def _decision(pick: dict) -> str:
    ranks = "".join(
        f'<li>{_text(pool)} <b>{_number(score):.3f}</b></li>'
        for pool, score in pick["candidates"]
    )
    return f"""<details open>
<summary>{_text(pick.get("task", "Route"))} → {_text(pick["pool"])}</summary>
<p>{_text(pick["reason"])}</p><ol>{ranks}</ol></details>"""


def render(snapshot: dict) -> str:
    if not isinstance(snapshot, dict):
        raise ValueError("expected a JSON object")
    # A raw status map can itself contain a pool named "pools".
    nested = snapshot.get("pools")
    if isinstance(nested, dict) and all(isinstance(item, dict) for item in nested.values()):
        pools = snapshot["pools"]
        meta = snapshot
    else:
        pools = snapshot
        meta = {}

    replay = _clock(meta.get("replay_from"))
    label = f"Synthetic replay · {replay}" if replay else "Offline snapshot"
    rows = "".join(_pool(name, info) for name, info in pools.items())
    holds = [hold for info in pools.values() for hold in info.get("open_reservations", [])]
    events = meta.get("events", holds)
    audit = "".join(map(_event, events))
    trace = "".join(map(_decision, meta.get("decisions", [])))
    kinds = sorted({event.get("kind", "open") for event in events})
    options = "".join(f"<option>{_text(kind)}</option>" for kind in kinds)
    heading = "Reservation audit" if "events" in meta else "Open reservations"
    body = f"""<main data-replay="{replay}">
<header><div><b>agent-quota-router</b><small>{label}</small></div>
<button id="theme">Toggle theme</button></header>
<h1>Quota overview</h1>
<section><h2>Pool health &amp; spend <span>{len(pools)} pools · {len(holds)} open holds</span></h2>
<div class="scroll"><table>
<thead><tr><th>Pool / model</th><th>Quota left</th><th>Reset in</th>
<th>Settled</th><th>Reserved</th><th>Left / cap</th></tr></thead>
<tbody>{rows or '<tr><td colspan="6">No pools</td></tr>'}</tbody></table></div></section>
<div class="columns">
<section><h2>{heading}
<select id="filter" aria-label="Filter reservations by event">
<option value="">All events</option>
{options}
</select></h2>
<div class="scroll"><table>
<thead><tr><th>Timestamp</th><th>Event</th><th>Pool</th><th>Model</th>
<th>Cost</th><th>Reservation ID</th></tr></thead>
<tbody>{audit or '<tr><td colspan="6">No reservations</td></tr>'}</tbody></table></div></section>
<section><h2>Routing trace</h2>{trace or '<p>No decisions supplied</p>'}</section>
</div></main>"""
    template = files(__package__).joinpath("dashboard.html").read_text(encoding="utf-8")
    return template.replace("<!-- report -->", body)


def generate(source: Path, output: Path) -> None:
    if output.exists() and source.samefile(output):
        raise ValueError("input and output must be different files")
    snapshot = json.loads(source.read_text(encoding="utf-8"), parse_float=Decimal)
    output.write_text(render(snapshot), encoding="utf-8", newline="\n")
