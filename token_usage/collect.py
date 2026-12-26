"""Offline collection. Only day, app, provider and total survive the scan."""
import json
import sqlite3
import warnings
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__:
    from . import codex_usage, cursor_usage, extra_usage
    from .merge import START, checked, DEVICES
else:
    import codex_usage, cursor_usage, extra_usage
    from merge import START, checked, DEVICES

ZONE = timezone(timedelta(hours=8))
# The old two-machine export was made in the early hours of the last day.
LAST_EXPORT = datetime.fromisoformat(START + "T01:47:00+08:00")
FIRST_OLD_DAY = "2025-11-22"
CATEGORIES = {
    "codex-session": "codex", "claude-session": "claude",
    "desktop-session": "claude-desktop", "agy-session": "antigravity",
    "dsh-session": "dsh", "kiro-session": "kiro", "kilo-session": "kilo",
    "opencode-session": "opencode", "cursor-local": "cursor-local",
    "cursor-account": "cursor-account", "cursor-bubble": "cursor-local",
    "gemini-session": "gemini",
}


def when(stamp):
    if isinstance(stamp, (int, float)):
        return datetime.fromtimestamp(stamp / 1000 if stamp > 10**11 else stamp, ZONE)
    t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return t.astimezone(ZONE) if t.tzinfo else t.replace(tzinfo=ZONE)


def include(device, day, tool, provider, stamp):
    if day > START:
        return True
    if day == START:
        # Only these two providers appear in the partial final day of history.
        return provider not in {"Anthropic", "xAI"} or stamp >= LAST_EXPORT
    if day < FIRST_OLD_DAY:
        return True
    # Confirmed missing on the MacBook in the November export. All other
    # pre-migration figures came from BOTH devices and must stay counted once.
    return device == "macbook" and tool in {"antigravity", "dsh", "kilo", "kiro", "opencode"}


def records(path, marker):
    with path.open("rb") as fh:
        for line in fh:
            if marker in line:
                try:
                    yield json.loads(line)
                except ValueError:
                    if line.endswith(b"\n"):
                        warnings.warn("Skipped a malformed local usage record")


def claude(home, emit):
    roots = [(home / root / "projects", "claude-session") for root in (".claude", ".claude-copilot")]
    for app in ("Claude", "Claude-3p"):
        roots.append((home/"Library/Application Support"/app/"local-agent-mode-sessions", "desktop-session"))
    for root, source in roots:
        for path in root.rglob("*.jsonl"):
            if source == "desktop-session" and "projects" not in path.parts:
                continue
            for row in records(path, b'"usage"'):
                if row.get("type") != "assistant":
                    continue
                msg = row.get("message") or {}
                u = msg.get("usage") or {}
                mid = msg.get("id") or row.get("requestId") or row.get("uuid")
                if not mid or not row.get("timestamp") or msg.get("model") == "<synthetic>":
                    continue
                n = sum(u.get(k) or 0 for k in ("input_tokens", "output_tokens",
                        "cache_creation_input_tokens", "cache_read_input_tokens"))
                emit(source, mid, row["timestamp"], extra_usage._provider(msg.get("model")), n)


def antigravity(home, emit):
    brains = [home/".gemini/antigravity/brain", home/".gemini/antigravity-ide/brain"]
    brains.extend(home.glob(".t3/userdata/providers/antigravity/*/*/brain"))
    for brain in brains:
        for folder in brain.glob("*/.system_generated/logs"):
            files = [folder/"transcript_full.jsonl", folder/"transcript.jsonl"]
            if not any(f.exists() for f in files):
                files.extend((folder/"chunks").rglob("*.jsonl"))
            for f in files:
                if not f.is_file():
                    continue
                for x in records(f, b'"input_tokens"'):
                    stamp = x.get("created_at")
                    if stamp and "step_index" in x:
                        count = sum(x.get(k) or 0 for k in ("input_tokens", "output_tokens",
                                                            "cache_read_tokens", "cache_creation_tokens"))
                        emit("agy-session", (folder.parents[1].name, x["step_index"], stamp),
                             stamp, "Antigravity", count)


def gemini(home, emit):
    for f in home.glob(".gemini/tmp/*/chats/session-*.json"):
        try:
            data = json.loads(f.read_bytes())
        except (OSError, ValueError):
            warnings.warn("Gemini CLI session unreadable")
            continue
        for row in data.get("messages", []):
            usage = row.get("tokens") or {}
            if row.get("type") == "gemini" and row.get("id") and row.get("timestamp"):
                emit("gemini-session", row["id"], row["timestamp"], "Google", usage.get("total", 0))


def database(file):
    # A closed SQLite database must not create WAL files during a read-only run.
    opts = "?mode=ro" if file.with_name(file.name+"-wal").exists() else "?mode=ro&immutable=1"
    return closing(sqlite3.connect(file.absolute().as_uri()+opts, uri=True, timeout=4))


def legacy_cursor(home, emit):
    db = home/"Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    if not db.is_file():
        return
    with database(db) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='cursorDiskKV'").fetchone():
            return
        for key, ts, n in con.execute("""
            SELECT key,json_extract(value,'$.createdAt'),
                   coalesce(json_extract(value,'$.tokenCount.inputTokens'),0)
                  +coalesce(json_extract(value,'$.tokenCount.outputTokens'),0) AS n
            FROM cursorDiskKV WHERE key LIKE 'bubbleId:%' AND instr(value,'"tokenCount"')
            AND json_valid(value) AND n>0"""):
            if ts:
                emit("cursor-bubble", key, ts, "Cursor", n)


def switch_sources(home, device):
    dbs = [home/".cc-switch/cc-switch.db"]
    dbs.extend(home.glob(".cc-switch-backup-*/.cc-switch/cc-switch.db"))
    known = {"claude", "claude-desktop", "codex", "dsh", "kiro", "gemini", "opencode", "grok"}
    for path in dbs:
        if not path.is_file():
            continue
        result = defaultdict(Counter)
        with database(path) as con:
            for table in ("usage_daily_rollups", "proxy_request_logs"):
                fields = {x[1] for x in con.execute(f"PRAGMA table_info({table})")}
                if not fields:
                    continue
                datecol = "date" if table == "usage_daily_rollups" else "created_at"
                semantics = "input_token_semantics" if "input_token_semantics" in fields else "0"
                query = f"""SELECT {datecol},app_type,model,input_tokens,output_tokens,
                                    cache_read_tokens,cache_creation_tokens,{semantics} FROM {table}"""
                for ts, app, model, i, o, cr, cw, sem in con.execute(query):
                    tool = "antigravity" if app in ("agy","antigravity") else app if app in known else "other"
                    provider = extra_usage._provider(model)
                    if tool in ("antigravity", "dsh", "codex"):
                        provider = {"antigravity":"Antigravity", "dsh":"DeepSeek", "codex":"OpenAI"}[tool]
                    stamp = when(ts)
                    day = stamp.date().isoformat()
                    if not include(device, day, tool, provider, stamp):
                        continue
                    # 1 is inclusive of cache reads. Older Codex rows may
                    # predate the marker and include the cache in input too.
                    inclusive = sem == 1 or (not sem and tool=="codex" and i >= cr)
                    n = i + o + cw + (0 if inclusive else cr)
                    if n > 0:
                        result[day, tool][provider] += n
        yield result


def collect(home: Path, device):
    if device not in DEVICES:
        raise ValueError("Unknown device")
    events = {}
    today = datetime.now(ZONE).date().isoformat()

    def emit(source, key, stamp, provider, tokens):
        if not stamp or type(tokens) is not int or tokens <= 0:
            return
        instant = when(stamp)
        day = instant.date().isoformat()
        if day > today or not include(device, day, CATEGORIES[source], provider, instant):
            return
        identity = ("claude" if source in {"claude-session","desktop-session"} else source, key)
        if identity not in events or events[identity][-1] < tokens:
            events[identity] = (source, day, provider, tokens)

    for fn in (codex_usage.collect, claude, antigravity, cursor_usage.collect, legacy_cursor,
               extra_usage.collect, gemini):
        try:
            fn(home, emit)
        except (OSError, ValueError, sqlite3.Error) as e:
            warnings.warn(f"{fn.__module__}.{fn.__name__} scan incomplete ({type(e).__name__})")
    by_source = defaultdict(Counter)
    for source, day, provider, tokens in events.values():
        by_source[day, source][provider] += tokens
    daily = {}

    def offer(day, tool, row):
        # Session files, account caches and proxy ledgers can describe the
        # same requests. Never sum the alternative ledgers for a tool/day.
        old = daily.setdefault(day, {}).get(tool, {})
        if sum(row.values()) > sum(old.values()):
            daily[day][tool] = dict(row)
    for (day, source), row in by_source.items():
        offer(day, CATEGORIES[source], row)
    for ledger in switch_sources(home, device):
        for (day, tool), row in ledger.items():
            offer(day, tool, row)
    return checked(daily)
