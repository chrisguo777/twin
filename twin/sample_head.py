"""从 data/raw/linlinbao.json 取一小片，写 data/raw/_tryrun.json（结构完全一致）。

用于真实数据小样试跑整条 Phase 1 管线。按 ts 排序后取最早或最晚 N 条。
不打印任何 content；只打印条数与日期范围。由你在管理员终端运行。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_IN = PROJECT_ROOT / "data" / "raw" / "linlinbao.json"
DEFAULT_OUT = PROJECT_ROOT / "data" / "raw" / "_tryrun.json"


def _day(ts: int) -> str:
    return dt.datetime.fromtimestamp(int(ts or 0)).strftime("%Y-%m-%d") if ts else "?"


def main() -> int:
    ap = argparse.ArgumentParser(description="截取 linlinbao.json 的一小片用于试跑")
    ap.add_argument("--input", default=str(DEFAULT_IN))
    ap.add_argument("--output", default=str(DEFAULT_OUT))
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--which", choices=["earliest", "latest"], default="earliest",
                    help="按 ts 排序后取最早或最晚 N 条")
    args = ap.parse_args()

    records = json.loads(Path(args.input).read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise SystemExit("输入结构异常：期望一个 JSON 数组")

    ordered = sorted(records, key=lambda r: int(r.get("ts", 0) or 0))
    n = max(0, args.n)
    sliced = ordered[:n] if args.which == "earliest" else ordered[-n:]

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(sliced, ensure_ascii=False), encoding="utf-8")

    rng = f"{_day(sliced[0].get('ts'))} ~ {_day(sliced[-1].get('ts'))}" if sliced else "空"
    print(f"[*] 源 {len(records)} 条 → 截取 {len(sliced)} 条（{args.which}），日期范围 {rng}")
    print(f"[*] 已写出 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
