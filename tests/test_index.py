"""Phase 2 检索逻辑单测：用假向量，不下载模型、不碰 data/。"""

import hashlib
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

import index as idx  # noqa: E402

DIM = 8


def _fake_encode(texts):
    """确定性假向量：按文本 hash 生成 8 维单位向量。相同文本→相同向量。"""
    out = []
    for t in texts:
        h = hashlib.sha256(t.encode("utf-8")).digest()
        v = np.frombuffer(h[:DIM], dtype=np.uint8).astype(np.float32)
        v = v / (np.linalg.norm(v) or 1.0)
        out.append(v)
    return np.vstack(out)


def _sample(i, her, reply, ts, split="train", ctx=None):
    return {"id": i, "session_id": 0, "ts": ts, "context": ctx or [{"sender": "her", "text": her}],
            "her_last": her, "my_reply": reply, "n_bubbles": 1, "reply_len": len(reply), "split": split}


def _write(tmp, samples):
    p = tmp / "pairs.jsonl"
    p.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in samples), encoding="utf-8")
    return p


def test_build_filters_test_keeps_train(tmp_path):
    # 混合输入：build 应过滤掉 test，只入 train，不报错
    samples = [_sample(0, "在吗", "在的", 1000, split="train"),
               _sample(1, "睡了吗", "睡了", 2000, split="test")]
    pairs = _write(tmp_path, samples)
    n = idx.build_index(pairs, tmp_path / "i.db", tmp_path / "b.pkl", _fake_encode, dim=DIM)
    assert n == 1
    r = idx.Retriever(tmp_path / "i.db", tmp_path / "b.pkl")
    assert 1 not in {h["id"] for h in r.retrieve("睡了吗", _fake_encode, k=5)}  # test 未入库


def test_build_and_retrieve_matches(tmp_path):
    samples = [
        _sample(0, "晚安宝宝", "晚安琳宝", 1_000_000),
        _sample(1, "今天吃什么", "随便都行", 1_000_000),
        _sample(2, "在干嘛呢", "写代码", 1_000_000),
    ]
    pairs = _write(tmp_path, samples)
    n = idx.build_index(pairs, tmp_path / "i.db", tmp_path / "b.pkl", _fake_encode, dim=DIM)
    assert n == 3
    r = idx.Retriever(tmp_path / "i.db", tmp_path / "b.pkl")
    hits = r.retrieve("晚安宝宝", _fake_encode, k=3, half_life_days=365)
    assert hits[0]["id"] == 0  # 完全相同的查询键应排第一（dense+BM25 双命中）


def test_only_train_indexed(tmp_path):
    samples = [_sample(0, "在吗", "在", 1000, split="train"),
               _sample(1, "睡了吗", "睡了", 2000, split="train")]
    # 混入一条 train 之外（既非 test 也非 train，不应入库）
    samples.append(_sample(2, "x", "y", 3000, split="other"))
    pairs = _write(tmp_path, samples)
    n = idx.build_index(pairs, tmp_path / "i.db", tmp_path / "b.pkl", _fake_encode, dim=DIM)
    assert n == 2


def test_time_decay_downranks_old(tmp_path):
    day = 86400
    # 两条查询键相同，仅时间不同：新的应排在旧的前面
    samples = [
        _sample(0, "一样的话", "旧回复", 1_000_000 - 800 * day),
        _sample(1, "一样的话", "新回复", 1_000_000),
    ]
    pairs = _write(tmp_path, samples)
    idx.build_index(pairs, tmp_path / "i.db", tmp_path / "b.pkl", _fake_encode, dim=DIM)
    r = idx.Retriever(tmp_path / "i.db", tmp_path / "b.pkl")
    hits = r.retrieve("一样的话", _fake_encode, k=2, half_life_days=365)
    assert hits[0]["id"] == 1 and hits[0]["score"] > hits[1]["score"]


def test_tokenize_drops_stopwords():
    toks = idx.tokenize("宝宝我今天好累", stopwords=idx.DEFAULT_BM25_STOPWORDS)
    assert "宝宝" not in toks        # 称呼被剔除
    assert any("累" in t for t in toks)  # 情境词保留


def test_bm25_ignores_nickname_only_overlap(tmp_path):
    # s0 情境匹配；s1 只和查询共享称呼"宝宝"。纯 BM25 不应因称呼把 s1 排到 s0 前。
    # 需足够文档数，否则 BM25 的 idf 在半数文档命中时退化为 0（小语料伪象）。
    samples = [
        _sample(0, "今天好累", "抱抱你", 1_000_000),
        _sample(1, "宝宝我爱你", "我也爱你", 1_000_000),
        _sample(2, "周末去哪玩", "看电影", 1_000_000),
        _sample(3, "吃饭了没", "吃过了", 1_000_000),
        _sample(4, "在开会呢", "辛苦啦", 1_000_000),
        _sample(5, "下雨了记得带伞", "好的", 1_000_000),
    ]
    pairs = _write(tmp_path, samples)
    idx.build_index(pairs, tmp_path / "i.db", tmp_path / "b.pkl", _fake_encode, dim=DIM)
    r = idx.Retriever(tmp_path / "i.db", tmp_path / "b.pkl")
    hits = r.retrieve("宝宝今天好累", _fake_encode, k=6, w_dense=0.0, w_bm25=1.0)
    assert hits and hits[0]["id"] == 0
    assert 1 not in {h["id"] for h in hits}  # 仅共享称呼的 s1 不被 BM25 召回
    # 诊断字段：纯 BM25 时 dense_rank 应为 None，bm25_rank 存在
    assert hits[0]["dense_rank"] is None
    assert hits[0]["bm25_rank"] == 0
    assert "rrf" in hits[0] and "decay" in hits[0]


def test_build_filters_placeholder_herlast(tmp_path):
    samples = [
        _sample(0, "在吗", "在的", 1000),
        _sample(1, "[语音]", "嗯嗯", 2000),           # her_last 纯占位符 → 过滤
        _sample(2, "[图片] ⏎ [表情]", "好看", 3000),   # 多气泡全占位符 → 过滤
    ]
    pairs = _write(tmp_path, samples)
    n = idx.build_index(pairs, tmp_path / "i.db", tmp_path / "b.pkl", _fake_encode, dim=DIM)
    assert n == 1  # 只剩 id=0


def test_make_query_key_includes_her_last():
    s = _sample(0, "她的最后一句", "我的回复", 1,
                ctx=[{"sender": "me", "text": "前文1"}, {"sender": "her", "text": "她的最后一句"}])
    key = idx.make_query_key(s, ctx_turns=2)
    assert "她的最后一句" in key and "前文1" in key


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
