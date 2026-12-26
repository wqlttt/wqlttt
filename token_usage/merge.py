"""Combine daily totals. Only small, allowlisted numeric summaries reach git."""
import json
from collections import Counter
from datetime import date
from pathlib import Path

if __package__:
    from .render import render, COLORS
else:
    from render import render, COLORS

DEVICES = ("macbook", "mac-mini")
SOURCES = {"claude", "claude-desktop", "codex", "antigravity", "dsh",
           "kiro", "kilo", "opencode", "cursor-account", "cursor-local",
           "gemini", "grok", "other"}
START = "2026-11-25"


def validate(row):
    if not isinstance(row, dict) or not row:
        raise ValueError("Expected a nonempty provider summary")
    if any(k not in COLORS or type(n) is not int or n <= 0 for k, n in row.items()):
        raise ValueError("Invalid provider or token count")


def checked(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid snapshot")
    for day, tools in data.items():
        if date.fromisoformat(day).isoformat() != day or not isinstance(tools, dict) or not tools:
            raise ValueError("Invalid day or empty result")
        for tool, row in tools.items():
            if tool not in SOURCES:
                raise ValueError("Unexpected source name")
            validate(row)
            if tool.startswith("cursor-") and set(row) != {"Cursor"}:
                raise ValueError("Unexpected Cursor subtotal")
    return data


def read(path):
    if path.is_symlink():
        raise ValueError("Unexpected symlink")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def reconcile(old, new):
    # Logs rotate and laptops can submit older snapshots. Never add a snapshot
    # to its predecessor. Keep the best complete daily source total.
    out = {day: dict(tools) for day, tools in checked(old).items()}
    for day, tools in checked(new).items():
        for source, row in tools.items():
            current = out.setdefault(day, {}).get(source, {})
            if sum(row.values()) > sum(current.values()):
                out[day][source] = row
    return out


def combined(repo):
    folder = Path(repo) / "data"
    history = read(folder / "history.json")
    if not history or max(history) != START:
        raise ValueError("Missing original profile totals")
    for day, row in history.items():
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("Invalid date")
        validate(row)
    devices = [checked(read(folder / (device + ".json"))) for device in DEVICES]
    results = {}
    for day in sorted(set(history).union(*devices)):
        counts = Counter(history.get(day, {}))
        shared = local = 0
        for snapshot in devices:
            for tool, row in snapshot.get(day, {}).items():
                # Same account cache can be present on both machines. It
                # represents usage across computers.
                if tool == "cursor-account":
                    shared = max(shared, row["Cursor"])
                    continue
                if tool == "cursor-local":
                    local += row["Cursor"]
                else:
                    counts.update(row)
        if local or shared:
            counts["Cursor"] += max(local, shared)
        results[day] = dict(counts)
    return results


def update(repo, device, snapshot):
    if device not in DEVICES or not snapshot:
        raise ValueError("Missing device or usage")
    repo = Path(repo)
    target = repo / "data" / (device + ".json")
    old = read(target)
    new = reconcile(old, snapshot)
    changed = []
    if new != old:
        target.write_text(json.dumps(new, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        changed.append(target.relative_to(repo).as_posix())
    return changed + render(repo, combined(repo))
