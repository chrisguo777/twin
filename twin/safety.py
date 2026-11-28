"""安全闸门：严肃话题 / 承诺边界检测、kill switch、防刷限速、系统通知。

检测为启发式关键词（宁可误升级给人工，也不自动乱接）。命中即交人工，不自动回复。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

# 严肃话题：情绪危机 / 关系危机 / 健康家变（命中→不自动回，转人工）
SERIOUS_PATTERNS = [
    r"分手", r"散了吧", r"不想在一起", r"别在一起", r"我们完了",
    r"崩溃", r"抑郁", r"想不开", r"自杀", r"不想活", r"去死",
    r"家里出事", r"住院", r"重病", r"去世", r"没了",
    r"冷战", r"很失望", r"失望透顶", r"难过了?很久", r"一直哭",
]
# 承诺 / 重大决定边界（命中→不自动替你答应，转人工）
COMMITMENT_PATTERNS = [
    r"什么时候见面", r"几号(来|见|到)", r"订(机票|车票|票|酒店)", r"买(机票|票)",
    r"打钱", r"转账", r"借钱", r"还钱", r"多少钱",
    r"结婚", r"求婚", r"领证", r"订婚",
]


def classify(text: str) -> dict:
    t = text or ""
    serious = [p for p in SERIOUS_PATTERNS if re.search(p, t)]
    commitment = [p for p in COMMITMENT_PATTERNS if re.search(p, t)]
    return {"serious": bool(serious), "commitment": bool(commitment),
            "reasons": serious + commitment}


def kill_switch_active(path: str | Path) -> bool:
    return Path(path).exists()


def notify(title: str, message: str) -> None:
    """终端醒目打印 + 系统提示音（Windows）。不阻塞。"""
    print(f"\n{'=' * 50}\n[!!! 需人工接管] {title}\n{message}\n{'=' * 50}")
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONHAND)
    except Exception:
        pass


class RateLimiter:
    """防刷/防环：同一 from_id 最短间隔 + 窗口内次数上限。"""

    def __init__(self, min_interval: float = 3.0, max_per_window: int = 20, window: float = 60.0):
        self.min_interval = min_interval
        self.max_per_window = max_per_window
        self.window = window
        self._last: dict[str, float] = {}
        self._hits: dict[str, list[float]] = {}

    def allow(self, from_id: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if now - self._last.get(from_id, 0.0) < self.min_interval:
            return False
        hits = [h for h in self._hits.get(from_id, []) if now - h < self.window]
        if len(hits) >= self.max_per_window:
            self._hits[from_id] = hits
            return False
        hits.append(now)
        self._hits[from_id] = hits
        self._last[from_id] = now
        return True
