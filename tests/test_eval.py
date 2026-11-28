"""eval_retrieval 纯指标函数单测（合成向量，不下模型、不碰 data）。"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

import eval_retrieval as ev  # noqa: E402


def _unit(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / (np.linalg.norm(v) or 1.0)


def test_query_metrics_sem_max_and_hit():
    gold = _unit(1, 0)
    cands = [_unit(1, 0), _unit(0, 1)]  # 一条完全相同、一条正交
    m = ev.query_metrics(gold, cands, tau=0.9)
    assert abs(m["sem_max"] - 1.0) < 1e-6
    assert m["hit"] == 1.0
    # 全部不相似 → 不命中
    m2 = ev.query_metrics(gold, [_unit(0, 1)], tau=0.5)
    assert m2["sem_max"] < 0.5 and m2["hit"] == 0.0


def test_query_metrics_empty():
    m = ev.query_metrics(_unit(1, 0), [], tau=0.5)
    assert m == {"sem_max": 0.0, "hit": 0.0, "ndcg": 0.0}


def test_ndcg_prefers_good_result_early():
    gold = _unit(1, 0)
    good, bad = _unit(1, 0), _unit(0, 1)
    early = ev.query_metrics(gold, [good, bad], tau=0.9)["ndcg"]
    late = ev.query_metrics(gold, [bad, good], tau=0.9)["ndcg"]
    assert early > late  # 好结果排前面 nDCG 更高


def test_estimate_tau_quantile():
    rng = np.random.default_rng(0)
    gold = np.vstack([_unit(1, 0) for _ in range(5)])
    train = np.vstack([_unit(1, 0), _unit(0, 1), _unit(1, 1)])
    tau = ev.estimate_tau(gold, train, rng, pairs_per_gold=3, quantile=0.9)
    assert 0.0 <= tau <= 1.0


def test_bootstrap_ci_contains_mean():
    rng = np.random.default_rng(1)
    diffs = [0.1] * 50
    mean, lo, hi = ev.bootstrap_ci(diffs, rng, B=200)
    assert abs(mean - 0.1) < 1e-9 and lo <= mean <= hi


def test_length_bucket():
    assert ev.length_bucket("你好") == "≤5"
    assert ev.length_bucket("一二三四五六七") == "6–20"
    assert ev.length_bucket("一" * 30) == ">20"


def test_load_test_filters_placeholder(tmp_path):
    rows = [
        {"id": 0, "split": "test", "her_last": "在吗", "my_reply": "在"},
        {"id": 1, "split": "test", "her_last": "[语音]", "my_reply": "嗯"},
        {"id": 2, "split": "train", "her_last": "吃了吗", "my_reply": "吃了"},
    ]
    p = tmp_path / "pairs.jsonl"
    p.write_text("\n".join(__import__("json").dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    kept, dropped = ev.load_test(p)
    assert len(kept) == 1 and kept[0]["id"] == 0 and dropped == 1


def test_random_metrics_averages(tmp_path):
    rng = np.random.default_rng(2)
    gold = _unit(1, 0)
    train = np.vstack([_unit(1, 0), _unit(0, 1), _unit(1, 1), _unit(-1, 0)])
    m = ev.random_metrics(gold, train, k=2, tau=0.9, rng=rng, repeats=5)
    assert 0.0 <= m["sem_max"] <= 1.0 and 0.0 <= m["hit"] <= 1.0


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
