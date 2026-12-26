"""Collect Codex token events using just the usage fields of local rollouts."""
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import warnings
from pathlib import Path


_ZONE = dt.timezone(dt.timedelta(hours=8))


def _time(stamp):
    when = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return (when if when.tzinfo else when.replace(tzinfo=_ZONE)).timestamp()


def _count(usage):
    # Input already includes cached reads, and output includes reasoning.
    return usage.get("total_tokens") or (
        (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
    )


def _events(stream):
    previous = None
    fork_start = None
    first_meta = True
    for line in stream:
        if b'"token_count"' not in line and not (first_meta and b'"session_meta"' in line):
            continue
        try:
            item = json.loads(line)
        except (ValueError, UnicodeError):
            # A concurrent append can leave a partial trailing line until the next scan.
            if line.endswith(b"\n"):
                warnings.warn("Codex: malformed usage record skipped")
            continue
        payload = item.get("payload") or {}
        if item.get("type") == "session_meta" and first_meta:
            first_meta = False
            if payload.get("forked_from_id"):
                origin = payload.get("timestamp") or item.get("timestamp")
                if origin:
                    fork_start = _time(origin)
            continue
        if item.get("type") != "event_msg" or payload.get("type") != "token_count":
            continue
        info = payload.get("info") or {}
        cumulative = info.get("total_token_usage") or {}
        latest = info.get("last_token_usage") or {}
        total, last = _count(cumulative), _count(latest)
        if not total and not last:
            continue
        if total and total == previous:
            continue  # rate-limit updates repeat the last usage
        prior = previous
        previous = total or None
        stamp = item.get("timestamp")
        if not stamp:
            continue
        time = _time(stamp)
        if fork_start is not None and time < fork_start:
            continue
        # First records in resumed pages often have large inherited totals.
        # Use only the last request there. Use a delta when the last field is absent.
        if last:
            tokens = last
        elif prior is not None and total > prior:
            tokens = total - prior
        elif fork_start is None and prior is None:
            tokens = total
        else:
            continue
        if tokens <= 0:
            continue
        # A restored page/subagent can replay the same cumulative + last
        # counters under a new timestamp. Keep the earliest copy. A fresh
        # request without a history can legitimately match another in size.
        identity = (cumulative, latest, None if total > last > 0 else time)
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        yield key, time, stamp, tokens


def collect(home: Path, emit, since="2026-11-25"):
    """Emit distinct usage events, inclusive of the specified UTC+8 date."""
    cutoff = _time(since)
    zstd = shutil.which("zstd", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin") or shutil.which("zstd")
    records = {}
    unavailable = 0
    for folder in ("sessions", "archived_sessions"):
        for path in (home / ".codex" / folder).rglob("*.jsonl*"):
            if not path.name.endswith((".jsonl", ".jsonl.zst")) or not path.is_file():
                continue
            # A rollout started before the boundary can still be active.
            if path.stat().st_mtime < cutoff - 86400:
                continue
            compressed = path.suffix == ".zst"
            if compressed and not zstd:
                unavailable += 1
                continue
            with (subprocess.Popen([zstd, "-qdc", str(path)], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL) if compressed else path.open("rb")) as src:
                for key, time, stamp, tokens in _events(src.stdout if compressed else src):
                    if key not in records or time < records[key][0]:
                        records[key] = time, stamp, tokens
            if compressed and src.returncode:
                unavailable += 1
    if unavailable:
        warnings.warn(f"Codex: {unavailable} compressed rollouts unreadable. Check zstd and files.")
    for key, (time, stamp, tokens) in records.items():
        if time >= cutoff:
            emit("codex-session", key, stamp, "OpenAI", tokens)
