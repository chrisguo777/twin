"""data/raw/linlinbao.json → data/processed/messages.jsonl

- 丢弃 local_type==10000（系统消息）
- type 1：保留 content 原文
- 其余类型：按 msgtypes 映射为占位符（49 用 raw_type>>32 细分）
- 保留 ts/sender/local_type
- 结束打印各类型计数，以及被映射成 [其他] 的类型及条数（不静默丢信息）

路径为 argv 参数，便于用 data/sample 开发。由你在管理员终端对全量跑。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from msgtypes import OTHER, placeholder_for

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_IN = PROJECT_ROOT / "data" / "raw" / "linlinbao.json"
DEFAULT_OUT = PROJECT_ROOT / "data" / "processed" / "messages.jsonl"
SYSTEM_TYPE = 10000


def clean_one(rec: dict) -> dict | None:
    """清洗一条；返回精简记录，系统消息返回 None。"""
    lt = int(rec.get("local_type", 0) or 0)
    if lt == SYSTEM_TYPE:
        return None
    if lt == 1:
        content = rec.get("content", "") or ""
    else:
        content = placeholder_for(lt, rec.get("raw_type", lt))
    return {
        "ts": int(rec.get("ts", 0) or 0),
        "sender": rec.get("sender", ""),
        "local_type": lt,
        "content": content,
    }


def _other_key(rec: dict) -> str:
    lt = int(rec.get("local_type", 0) or 0)
    if lt == 49:
        return f"49>>{int(rec.get('raw_type', lt) or 0) >> 32}"
    return str(lt)


def main() -> int:
    ap = argparse.ArgumentParser(description="清洗 linlinbao.json 为 messages.jsonl")
    ap.add_argument("--input", default=str(DEFAULT_IN))
    ap.add_argument("--output", default=str(DEFAULT_OUT))
    args = ap.parse_args()

    records = json.loads(Path(args.input).read_text(encoding="utf-8"))
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    type_counts: Counter[int] = Counter()
    other_counts: Counter[str] = Counter()
    kept = dropped = 0
    with open(out_path, "w", encoding="utf-8") as f:
        for rec in records:
            type_counts[int(rec.get("local_type", 0) or 0)] += 1
            cleaned = clean_one(rec)
            if cleaned is None:
                dropped += 1
                continue
            if cleaned["content"] == OTHER:
                other_counts[_other_key(rec)] += 1
            f.write(json.dumps(cleaned, ensure_ascii=False) + "\n")
            kept += 1

    print(f"[*] 输入 {len(records)} 条 → 保留 {kept}，丢弃(系统消息) {dropped}")
    print("[*] 各 local_type 计数:")
    for k in sorted(type_counts):
        print(f"      {k}: {type_counts[k]}")
    if other_counts:
        print("[*] 映射为 [其他] 的类型（type 或 49>>subtype）及条数:")
        for k, v in other_counts.most_common():
            print(f"      {k}: {v}")
    else:
        print("[*] 无映射为 [其他] 的消息")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
