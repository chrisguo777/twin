"""就地修正 data/raw/linlinbao.json 的 local_type 位域，不重新取钥/不重新解密。

把每条记录的 local_type 规范化为低 32 位真实类型，原始打包值存入 raw_type（不丢 subtype）。
幂等（已修过的记录跳过）。只打印类型计数，绝不打印任何聊天内容。
由你在管理员终端运行（它会读写 data/raw）。
"""

from __future__ import annotations

import json
import sys
import traceback
from collections import Counter
from pathlib import Path

from export_collect import _normalize_type
from export_paths import OUTPUT_PATH


def main() -> int:
    records = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
    changed = 0
    for rec in records:
        if "raw_type" in rec:
            continue  # 已规范化
        raw = int(rec.get("local_type", 0) or 0)
        rec["raw_type"] = raw
        rec["local_type"] = _normalize_type(raw)
        if rec["local_type"] != raw:
            changed += 1
    OUTPUT_PATH.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    counts = Counter(rec["local_type"] for rec in records)
    print(f"[*] 记录数: {len(records)}  本次规范化修正: {changed}")
    print("[*] 规范化后 local_type 计数:")
    for k in sorted(counts):
        print(f"      {k}: {counts[k]}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:
        tb = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"[!] {type(exc).__name__} at {tb.filename}:{tb.lineno}")
        raise SystemExit(1)
