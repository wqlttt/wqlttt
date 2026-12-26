"""Collect usage locally. Sync only on an explicit --push."""
import argparse
from datetime import datetime
from pathlib import Path
import sys
import warnings

from collect import collect, ZONE
from merge import DEVICES, checked
from publish import publish


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True, choices=DEVICES)
    parser.add_argument("--push", action="store_true")
    args = parser.parse_args()
    with warnings.catch_warnings(record=True) as notes:
        warnings.simplefilter("always")
        data = checked(collect(Path.home(), args.device))
    if not data:
        raise RuntimeError("未发现可计入的新用量，原有统计保持不变")
    today = datetime.now(ZONE).date().isoformat()
    row = data.get(today, {})
    current = sum(sum(x.values()) for x in row.values())
    current -= min(row.get("cursor-account", {}).get("Cursor", 0),
                   row.get("cursor-local", {}).get("Cursor", 0))
    print(f"{args.device} · UTC+8 · {today} 截至本次采集 {current:,} tokens · 扫描到 {len(data)} 个有效日期")
    for note in sorted({str(w.message) for w in notes}):
        print("部分记录未读取", note, file=sys.stderr)
    if args.push:
        head = publish(args.device, data)
        print("https://github.com/wqlttt/wqlttt/commit/" + head)
    else:
        print("仅本地核对，未推送")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        sys.exit(str(exc))
