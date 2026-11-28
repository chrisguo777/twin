"""实时会话窗口：按联系人维护最近 N 轮上下文（仅内存，不碰历史库）。

启动后从新消息开始累积。收到的消息记为 "her"，分身发出的记为 "me"；
同一 sender 连发合并为一个 turn（气泡用 ' ⏎ ' 连接），间隔 > gap 清空重开（新 session）。
"""

from __future__ import annotations

import re
import time

BUBBLE_SEP = " ⏎ "
# 鲁棒气泡拆分：认 ⏎（前后任意空白）与换行，兼容模型各种输出形态
_BUBBLE_SPLIT = re.compile(r"\s*⏎\s*|\n+")


def split_bubbles(text: str) -> list[str]:
    """把生成结果按 ⏎ / 换行拆成多条短消息；strip、去空。"""
    return [b.strip() for b in _BUBBLE_SPLIT.split(text or "") if b.strip()]


class LiveSession:
    def __init__(self, gap_sec: int = 2700, max_turns: int = 8):
        self.gap_sec = gap_sec
        self.max_turns = max_turns
        self._turns: dict[str, list[dict]] = {}
        self._last_ts: dict[str, float] = {}

    def add(self, from_id: str, sender: str, text: str, ts: float | None = None) -> None:
        ts = time.time() if ts is None else ts
        turns = self._turns.setdefault(from_id, [])
        last = self._last_ts.get(from_id)
        if last is not None and ts - last > self.gap_sec:
            turns.clear()
        self._last_ts[from_id] = ts
        if turns and turns[-1]["sender"] == sender:
            turns[-1]["text"] += BUBBLE_SEP + text
        else:
            turns.append({"sender": sender, "text": text, "ts": ts})
        cap = self.max_turns * 2
        if len(turns) > cap:
            del turns[:-cap]

    def context(self, from_id: str) -> tuple[list[dict], str]:
        """返回 (最近 ≤max_turns 个 turn 的 [{sender,text}], her_last)。"""
        turns = self._turns.get(from_id, [])
        ctx = [{"sender": t["sender"], "text": t["text"]} for t in turns[-self.max_turns:]]
        if ctx and ctx[-1]["sender"] == "her":
            her_last = ctx[-1]["text"]
        else:
            her_last = turns[-1]["text"] if turns else ""
        return ctx, her_last
