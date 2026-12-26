"""Read Cursor usage offline. The caller reconciles account vs. local by day."""

import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path


def _epoch_ms(value):
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("missing timezone")
        value = round(dt.timestamp() * 1000)
    if type(value) is not int or not 10**12 <= value < 10**13:
        raise ValueError("invalid millisecond timestamp")
    return value


def _account_cache(path):
    data = json.loads(path.read_bytes())
    if data.get("version") != 2:
        raise ValueError("unsupported cache version")
    seen = set()
    for account in data["accounts"].values():
        for row in account["records"]:
            # T3 v2 stores four disjoint counts: uncached input, cache hit,
            # cache creation and output. Model/session fields are lookup indexes.
            if len(row) != 9 or not all(type(n) is int and n >= 0 for n in row[3:7]):
                raise ValueError("invalid token counts")
            if row[8] and row[8] in seen:
                continue
            seen.add(row[8])
            yield _epoch_ms(row[0]), sum(row[3:7])


def _account_export(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(f)
        if not {"Date", "Model", "Kind", "Cache Read", "Output Tokens",
                "Total Tokens"}.issubset(rows.fieldnames or []):
            return
        for row in rows:
            yield _epoch_ms(row["Date"]), int(row["Total Tokens"] or 0)


def _local_runs(path):
    # Include any pending WAL, but don't try to create sidecars for closed DBs.
    suffix = "?mode=ro" if path.with_name(path.name + "-wal").exists() else "?mode=ro&immutable=1"
    with closing(sqlite3.connect(path.as_uri() + suffix, uri=True, timeout=2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
            return
        for run, ts, raw in db.execute(
            "SELECT run_id, created_at, usage_json FROM runs WHERE usage_json IS NOT NULL"
        ):
            usage = json.loads(raw)
            if not run or not usage:
                continue
            # Cursor includes cache reads in input, reasoning in output.
            tokens = usage.get("totalTokens")
            if tokens is None:
                tokens = int(usage.get("inputTokens") or 0) + int(usage.get("outputTokens") or 0)
            yield run, _epoch_ms(ts), int(tokens)


def collect(home: Path, emit):
    """Emit anonymous event keys, never account identifiers, paths or prompts."""
    home = home.absolute()
    cache = home / ".t3/userdata/usage-cursor-account-cache-v2.json"
    sources = [(cache, _account_cache)] if cache.is_file() else []
    sources.extend((p, _account_export) for p in (home / "Downloads").glob("usage-events*.csv"))
    seen = set()
    for path, reader in sources:
        # Exports do not carry T3's dedupe key. Match the same account event
        # across CSVs, caches and computers using time, total and multiplicity.
        occurrences = Counter()
        try:
            for ms, tokens in reader(path):
                if tokens <= 0:
                    continue
                occurrences[ms, tokens] += 1
                key = f"cursor-account:{ms}:{tokens}:{occurrences[ms, tokens]}"
                if key not in seen:
                    seen.add(key)
                    emit("cursor-account", key, ms, "Cursor", tokens)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error) as exc:
            print(f"Cursor account data incomplete ({type(exc).__name__})", file=sys.stderr)

    for path in (home / ".cursor/projects").rglob("index.db"):
        try:
            for run, ms, tokens in _local_runs(path):
                key = "cursor-local:" + hashlib.sha256(str(run).encode()).hexdigest()
                if tokens > 0 and key not in seen:
                    seen.add(key)
                    emit("cursor-local", key, ms, "Cursor", tokens)
        except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
            print(f"Cursor local data incomplete ({type(exc).__name__})", file=sys.stderr)
