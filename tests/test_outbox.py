"""outbox 待投递队列单测（纯本地文件，不连网、不碰 data/raw|processed）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

from outbox import Outbox  # noqa: E402


def test_enqueue_and_pending_fifo(tmp_path):
    ob = Outbox(tmp_path / "outbox.json")
    ob.enqueue("her", "第一条", ts=1.0)
    ob.enqueue("her", "第二条", ts=2.0)
    texts = [i["text"] for i in ob.pending("her")]
    assert texts == ["第一条", "第二条"]          # 保持原顺序
    assert ob.has_pending("her") and ob.total() == 2
    assert ob.pending("别人") == []


def test_enqueue_many_keeps_order(tmp_path):
    ob = Outbox(tmp_path / "outbox.json")
    ob.enqueue("her", "A")
    ob.enqueue_many("her", ["B", "C", "D"])
    assert [i["text"] for i in ob.pending("her")] == ["A", "B", "C", "D"]


def test_ack_front_removes_only_sent(tmp_path):
    ob = Outbox(tmp_path / "outbox.json")
    ob.enqueue_many("her", ["A", "B", "C"])
    ob.ack_front("her", 2)                         # 前两条补发成功
    assert [i["text"] for i in ob.pending("her")] == ["C"]
    ob.ack_front("her", 5)                         # 多删也安全
    assert not ob.has_pending("her")
    assert ob.pending("her") == []


def test_ack_front_noop_on_zero_or_empty(tmp_path):
    ob = Outbox(tmp_path / "outbox.json")
    ob.enqueue("her", "A")
    ob.ack_front("her", 0)
    ob.ack_front("missing", 3)
    assert [i["text"] for i in ob.pending("her")] == ["A"]


def test_persists_across_instances(tmp_path):
    path = tmp_path / "outbox.json"
    ob = Outbox(path)
    ob.enqueue_many("her", ["A", "B"])
    ob2 = Outbox(path)                             # 模拟进程重启
    assert [i["text"] for i in ob2.pending("her")] == ["A", "B"]


def test_corrupt_file_starts_empty(tmp_path):
    path = tmp_path / "outbox.json"
    path.write_text("{ not json", encoding="utf-8")
    ob = Outbox(path)                              # 坏文件不崩，从空开始
    assert ob.total() == 0
    ob.enqueue("her", "A")
    assert ob.has_pending("her")


def test_ignores_empty_text_and_id(tmp_path):
    ob = Outbox(tmp_path / "outbox.json")
    ob.enqueue("", "x")
    ob.enqueue("her", "")
    ob.enqueue_many("her", ["", None])            # type: ignore[list-item]
    assert ob.total() == 0


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
