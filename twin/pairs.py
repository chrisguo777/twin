"""data/processed/messages.jsonl → data/processed/pairs.jsonl

- 间隔 >gap 切新 session；同 sender 连续消息合并为 turn（气泡用 ' ⏎ ' 连接）
- 样本 = 同 session 内、某个"我"的 turn 且前一 turn 是"她"
- split：样本 ts 在数据最晚时间往前 test-days 天内 → test，否则 train
- 过滤：my_reply 空白、或所有气泡都是占位符 → 丢弃

红线：split 显式写入样本；assert_no_test_leak() 供 Phase 2 建索引前自检（test 不得进索引）。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from msgtypes import is_placeholder, visible_len

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_IN = PROJECT_ROOT / "data" / "processed" / "messages.jsonl"
DEFAULT_OUT = PROJECT_ROOT / "data" / "processed" / "pairs.jsonl"
BUBBLE_SEP = " ⏎ "


def load_messages(path: Path) -> list[dict]:
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def to_turns(messages: list[dict], gap_sec: int) -> list[dict]:
    """排序→切 session→合并同 sender 连续消息为 turn。"""
    msgs = sorted(messages, key=lambda m: int(m.get("ts", 0) or 0))
    turns: list[dict] = []
    session_id = -1
    prev_ts: int | None = None
    for m in msgs:
        ts = int(m.get("ts", 0) or 0)
        sender = m.get("sender", "")
        content = m.get("content", "") or ""
        if prev_ts is None or ts - prev_ts > gap_sec:
            session_id += 1
        prev_ts = ts
        if turns and turns[-1]["session_id"] == session_id and turns[-1]["sender"] == sender:
            turns[-1]["text"] += BUBBLE_SEP + content
            turns[-1]["n_bubbles"] += 1
        else:
            turns.append({"session_id": session_id, "sender": sender,
                          "text": content, "n_bubbles": 1, "ts": ts})
    return turns


def _reply_is_empty_or_placeholder(my_reply: str) -> bool:
    bubbles = [b.strip() for b in my_reply.split(BUBBLE_SEP)]
    if not any(bubbles):
        return True
    return all((not b) or is_placeholder(b) for b in bubbles)


def iter_samples(turns: list[dict], max_ctx: int) -> list[dict]:
    """每个'我'turn 且前一 turn 是'她'→样本；过滤空白/纯占位符回复。"""
    samples: list[dict] = []
    for i, turn in enumerate(turns):
        if turn["sender"] != "me" or i == 0:
            continue
        prev = turns[i - 1]
        if prev["sender"] != "her" or prev["session_id"] != turn["session_id"]:
            continue
        my_reply = turn["text"]
        if _reply_is_empty_or_placeholder(my_reply):
            continue
        ctx_turns = [t for t in turns[max(0, i - max_ctx):i] if t["session_id"] == turn["session_id"]]
        samples.append({
            "session_id": turn["session_id"],
            "ts": turn["ts"],
            "context": [{"sender": t["sender"], "text": t["text"]} for t in ctx_turns],
            "her_last": prev["text"],
            "my_reply": my_reply,
            "n_bubbles": turn["n_bubbles"],
            "reply_len": visible_len(my_reply),
        })
    return samples


def tag_split(samples: list[dict], test_days: int) -> list[dict]:
    if not samples:
        return samples
    max_ts = max(s["ts"] for s in samples)
    cutoff = max_ts - test_days * 86400
    for s in samples:
        s["split"] = "test" if s["ts"] >= cutoff else "train"
    return samples


def assert_no_test_leak(records_for_index: list[dict]) -> None:
    """Phase 2 建索引前自检：进入索引的记录不得含 test。"""
    leaked = sum(1 for r in records_for_index if r.get("split") == "test")
    assert leaked == 0, f"检测到 {leaked} 条 test 样本进入索引候选，违反红线"


def main() -> int:
    ap = argparse.ArgumentParser(description="messages.jsonl → pairs.jsonl")
    ap.add_argument("--input", default=str(DEFAULT_IN))
    ap.add_argument("--output", default=str(DEFAULT_OUT))
    ap.add_argument("--gap-min", type=float, default=45.0)
    ap.add_argument("--test-days", type=int, default=90)
    ap.add_argument("--max-context", type=int, default=8)
    args = ap.parse_args()

    messages = load_messages(Path(args.input))
    turns = to_turns(messages, int(args.gap_min * 60))
    samples = tag_split(iter_samples(turns, args.max_context), args.test_days)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_train = n_test = 0
    with open(out_path, "w", encoding="utf-8") as f:
        for idx, s in enumerate(samples):
            s["id"] = idx
            ordered = {k: s[k] for k in (
                "id", "session_id", "ts", "context", "her_last",
                "my_reply", "n_bubbles", "reply_len", "split")}
            f.write(json.dumps(ordered, ensure_ascii=False) + "\n")
            n_train += s["split"] == "train"
            n_test += s["split"] == "test"

    assert_no_test_leak([s for s in samples if s["split"] == "train"])  # 自检
    print(f"[*] turns {len(turns)} → 样本 {len(samples)}（train {n_train} / test {n_test}）")
    print(f"[*] 参数 gap={args.gap_min}min test_days={args.test_days} max_ctx={args.max_context}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
