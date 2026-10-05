"""待投递队列：外发消息（bot→她）发送失败时按 from_id 顺序持久化，等她下次来信带新鲜
context_token 时按**原顺序**补发。只存外发文本，不读/不碰 data/raw|processed。

落盘位置 data/live/outbox.json（data/ 已 gitignore，不入仓库）。纯同步、可单测；
实际重试/补发的异步逻辑在 bot.py 传输层。

数据结构：{ from_id: [ {"text": "...", "ts": 1699.0}, ... ] }，每个 from_id 一条 FIFO 队列。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_PROJECT = Path(__file__).resolve().parent.parent
_DEFAULT_PATH = _PROJECT / "data" / "live" / "outbox.json"


class Outbox:
    """按 from_id 的 FIFO 待发队列，原子落盘、进程重启不丢。"""

    def __init__(self, path: Path | str = _DEFAULT_PATH) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, list[dict]] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self._path.exists():
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = {
                        str(k): [i for i in v if isinstance(i, dict) and i.get("text")]
                        for k, v in raw.items()
                        if isinstance(v, list)
                    }
        except (OSError, ValueError, TypeError):
            # 损坏的队列文件不应拖垮 bot；从空队列开始（最多丢未发消息，不会崩）。
            self._data = {}

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(self._path.name + ".tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, self._path)
        except (OSError, TypeError, ValueError) as exc:
            print(f"[outbox] 保存失败: {exc}")

    def enqueue(self, from_id: str, text: str, ts: float | None = None) -> None:
        """把一条外发文本追加到队尾（保持原顺序）。"""
        if not from_id or not text:
            return
        with self._lock:
            self._data.setdefault(from_id, []).append(
                {"text": text, "ts": ts if ts is not None else time.time()}
            )
            self._save()

    def enqueue_many(self, from_id: str, texts: list[str], ts: float | None = None) -> None:
        """按原顺序批量入队（用于一次回复里剩余未发的多条气泡）。"""
        if not from_id:
            return
        items = [{"text": t, "ts": ts if ts is not None else time.time()} for t in texts if t]
        if not items:
            return
        with self._lock:
            self._data.setdefault(from_id, []).extend(items)
            self._save()

    def pending(self, from_id: str) -> list[dict]:
        """返回该 from_id 的待发条目快照（按原顺序），不改动队列。"""
        with self._lock:
            return [dict(i) for i in self._data.get(from_id, [])]

    def has_pending(self, from_id: str) -> bool:
        with self._lock:
            return bool(self._data.get(from_id))

    def ack_front(self, from_id: str, n: int) -> None:
        """补发成功后，从队首移除前 n 条（已发成功的部分），保证不重发、不乱序。"""
        if n <= 0:
            return
        with self._lock:
            q = self._data.get(from_id)
            if not q:
                return
            del q[:n]
            if not q:
                self._data.pop(from_id, None)
            self._save()

    def total(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._data.values())
