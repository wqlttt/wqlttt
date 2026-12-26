"""Extract numeric usage from DeepSeek Shell, Kiro, Kilo and OpenCode."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import warnings


def _provider(model):
    model = (model or "").lower()
    for label, hints in (
        ("Anthropic", ("claude", "anthropic")),
        ("OpenAI", ("openai", "gpt", "codex", "o1-", "o3-", "o4-")),
        ("DeepSeek", ("deepseek", "deep-seek")),
        ("Google", ("gemini", "google", "gemma")),
        ("xAI", ("grok", "xai", "x-ai")),
        ("Zhipu", ("glm", "zhipu", "z-ai")),
    ):
        if any(key in model for key in hints):
            return label
    return "Other"


def _sum(row, *fields):
    return sum(row.get(field) or 0 for field in fields)


def _dsh(home):
    zstd = shutil.which("zstd", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin") or shutil.which("zstd")
    for path in home.glob(".dsh/sessions/*/*/session*.jsonl.zstd"):
        if not zstd:
            warnings.warn("DeepSeek Shell: zstd unavailable, skipping compressed sessions")
            return
        with subprocess.Popen([zstd, "-qdc", str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            for line in proc.stdout:
                if b'"assistant/message"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    warnings.warn("DeepSeek Shell: incomplete usage record")
                    continue
                if row.get("type") != "assistant/message":
                    continue
                data = row.get("data") or {}
                usage = data.get("usage") or {}
                n = usage.get("totalTokens") or _sum(
                    usage, "inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens"
                )
                msg = data.get("message")
                key = msg.get("id") if isinstance(msg, dict) else None
                yield "dsh-session", key, row.get("time"), "DeepSeek", n
        if proc.returncode:
            warnings.warn("DeepSeek Shell: incomplete or unreadable compressed session")


def _kiro(home):
    for path in home.glob(".kiro/sessions/*/*.json"):
        try:
            record = json.loads(path.read_bytes())
        except (OSError, ValueError):
            warnings.warn("Kiro: unreadable session")
            continue
        state = record.get("session_state") or {}
        meta = state.get("conversation_metadata") or {}
        for turn in meta.get("user_turn_metadatas") or []:
            n = turn.get("total_token_count") or _sum(
                turn, "input_token_count", "output_token_count",
                "cache_read_input_token_count", "cache_write_input_token_count"
            )
            stamp = turn.get("end_timestamp") or turn.get("start_timestamp") or record.get("created_at")
            yield "kiro-session", turn.get("loop_id") or turn.get("message_ids"), stamp, "Kiro", n


def _sqlite(home):
    # Kilo and OpenCode use the same message schema. Only select usage metadata.
    query = """
        SELECT id, coalesce(json_extract(data, '$.time.completed'),
                            json_extract(data, '$.time.created'), time_created),
               json_extract(data, '$.modelID'), json_extract(data, '$.tokens')
        FROM message
        WHERE json_valid(data) AND json_extract(data, '$.role') = 'assistant'
    """
    for app in ("kilo", "opencode"):
        path = home / ".local" / "share" / app / (app + ".db")
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
                for key, stamp, model, raw in db.execute(query):
                    if not raw:
                        continue
                    usage = json.loads(raw) or {}
                    n = usage.get("total") or (
                        _sum(usage, "input", "output", "reasoning")
                        + _sum(usage.get("cache") or {}, "read", "write")
                    )
                    yield app + "-session", key, stamp, _provider(model), n
        except (sqlite3.Error, ValueError):
            warnings.warn(f"{app}: unreadable usage table")


def collect(home: Path, emit):
    """Deduplicate session copies and emit opaque event IDs, with no raw identifiers."""
    best = {}
    for reader in (_dsh, _kiro, _sqlite):
        for source, key, stamp, provider, n in reader(home):
            if not stamp or not n or n < 0:
                continue
            # IDs survive log rotation, relocation and cross-machine copies. The
            # two SQLite applications can also retain a copy of the same message.
            namespace = "opencode" if reader is _sqlite else source
            identity = json.dumps([namespace, key or [stamp, provider, n]], sort_keys=True)
            digest = hashlib.sha256(identity.encode()).hexdigest()
            if digest not in best or n > best[digest][-1]:
                best[digest] = (source, digest, stamp, provider, n)
    for event in best.values():
        emit(*event)
