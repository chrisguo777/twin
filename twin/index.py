"""Phase 2 检索库：train 样本 → dense(bge-m3/sqlite-vec) + BM25，混合检索。

⚠️ 不在上线路径：Phase 3 全量评估证明检索范例对生成无可测增量价值（见 docs/known_issues.md KI-2），
   上线策略为 C（仅 persona+facts）。本模块保留供评估/将来复用，暂不启用。


硬红线：只吃 split==train；build 开头 assert 输入无 test，并复用 pairs.assert_no_test_leak。
检索 = RRF 融合(dense+BM25) × 半衰期时间衰减。原文不出本机。

CLI:
  build   : pairs.jsonl → index.db(sqlite-vec) + bm25.pkl
  query   : 调试用，打印召回的 ts/score（不打印原文整句，仅长度）
"""

from __future__ import annotations

import argparse
import json
import pickle
import sqlite3
from functools import partial
from pathlib import Path

import jieba
import sqlite_vec
from rank_bm25 import BM25Okapi

from msgtypes import is_placeholder
from pairs import assert_no_test_leak

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PAIRS = PROJECT_ROOT / "data" / "processed" / "pairs.jsonl"
DEFAULT_INDEX_DB = PROJECT_ROOT / "data" / "processed" / "index.db"
DEFAULT_BM25 = PROJECT_ROOT / "data" / "processed" / "bm25.pkl"
DEFAULT_CACHE = PROJECT_ROOT / "data" / "processed" / "emb_cache.sqlite"
DEFAULT_MODEL = PROJECT_ROOT / "models" / "bge-m3"
# 已知昵称/梗，帮 jieba 整体切出（便于被停用词整体剔除，或利于 BM25 精确命中）
_USER_WORDS = ["宝宝", "琳宝", "嘿嘿", "晚安", "亲爱的"]
for _w in _USER_WORDS:
    jieba.add_word(_w)

# BM25 称呼停用词（高频、不携带情境信息）：文档与查询双侧都剔除；dense 检索不受影响。
DEFAULT_BM25_STOPWORDS = frozenset({"宝宝", "琳宝", "宝", "亲爱的", "亲爱", "宝贝"})


def tokenize(text: str, stopwords=frozenset()) -> list[str]:
    return [t for t in jieba.lcut(text or "") if t.strip() and t not in stopwords]


def _herlast_informative(sample: dict) -> bool:
    """her_last 至少含一条非占位符、非空的气泡，才算有查询价值。"""
    bubbles = [b.strip() for b in (sample.get("her_last", "") or "").split(" ⏎ ")]
    if not any(bubbles):
        return False
    return not all((not b) or is_placeholder(b) for b in bubbles)


def make_query_key(sample: dict, ctx_turns: int = 2) -> str:
    """查询键 = her_last + 前 ctx_turns 个 turn（context 末尾已含 her_last）。"""
    ctx = sample.get("context") or []
    tail = ctx[-(ctx_turns + 1):] if ctx else []
    texts = [t.get("text", "") for t in tail] or [sample.get("her_last", "")]
    return " ⏎ ".join(texts)


def _load_samples(pairs_path: str | Path) -> list[dict]:
    return [json.loads(x) for x in Path(pairs_path).read_text(encoding="utf-8").splitlines() if x.strip()]


def _open_vec(db_path: str) -> sqlite3.Connection:
    db = sqlite3.connect(db_path)
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.enable_load_extension(False)
    return db


def build_index(pairs_path, index_db, bm25_path, encode_fn, ctx_turns: int = 2,
                dim: int = 1024, stopwords=DEFAULT_BM25_STOPWORDS) -> int:
    from collections import Counter

    samples = _load_samples(pairs_path)
    dist = Counter(s.get("split") for s in samples)
    # 先只保留 train，再对过滤后的集合做"无 test"最终保险（红线）
    train = [s for s in samples if s.get("split") == "train"]
    assert_no_test_leak(train)
    assert all(s.get("split") != "test" for s in train), "过滤后仍含 test，红线异常"
    # 过滤 her_last 全占位符/空白的样本（查询键无信息量）
    kept = [s for s in train if _herlast_informative(s)]
    dropped = len(train) - len(kept)
    train = kept
    if not train:
        raise RuntimeError("无可用 train 样本")
    print(f"[*] split 分布: {dict(dist)}；train {len(train) + dropped}；"
          f"her_last 占位符过滤 -{dropped}；入库 {len(train)}")

    keys = [make_query_key(s, ctx_turns) for s in train]
    vecs = encode_fn(keys)
    if vecs.shape[1] != dim:
        dim = int(vecs.shape[1])

    Path(index_db).parent.mkdir(parents=True, exist_ok=True)
    db = _open_vec(str(index_db))
    db.execute("DROP TABLE IF EXISTS vec_items")
    db.execute(f"CREATE VIRTUAL TABLE vec_items USING vec0(embedding float[{dim}])")
    db.execute("DROP TABLE IF EXISTS meta")
    db.execute("CREATE TABLE meta(id INTEGER PRIMARY KEY, my_reply TEXT, context TEXT, "
               "her_last TEXT, ts INTEGER, query_text TEXT)")
    for s, key, vec in zip(train, keys, vecs):
        rid = int(s["id"])
        db.execute("INSERT INTO vec_items(rowid, embedding) VALUES (?, ?)",
                   (rid, sqlite_vec.serialize_float32([float(x) for x in vec])))
        db.execute("INSERT INTO meta VALUES (?, ?, ?, ?, ?, ?)",
                   (rid, s.get("my_reply", ""), json.dumps(s.get("context", []), ensure_ascii=False),
                    s.get("her_last", ""), int(s.get("ts", 0)), key))
    db.commit()
    db.close()

    corpus = [tokenize(k, stopwords) for k in keys]
    payload = {
        "ids": [int(s["id"]) for s in train],
        "ts": [int(s.get("ts", 0)) for s in train],
        "corpus": corpus,
        "max_ts": max(int(s.get("ts", 0)) for s in train),
        "stopwords": sorted(stopwords),
    }
    Path(bm25_path).parent.mkdir(parents=True, exist_ok=True)
    with open(bm25_path, "wb") as f:
        pickle.dump(payload, f)
    return len(train)


class Retriever:
    def __init__(self, index_db, bm25_path):
        self.db = _open_vec(str(index_db))
        with open(bm25_path, "rb") as f:
            p = pickle.load(f)
        self.ids = p["ids"]
        self.ts = dict(zip(p["ids"], p["ts"]))
        self.max_ts = p["max_ts"]
        self.stopwords = frozenset(p.get("stopwords", []))
        self.bm25 = BM25Okapi(p["corpus"])

    def _dense_rank(self, qvec, topn: int) -> list[int]:
        blob = sqlite_vec.serialize_float32([float(x) for x in qvec])
        rows = self.db.execute(
            "SELECT rowid FROM vec_items WHERE embedding MATCH ? ORDER BY distance LIMIT ?",
            (blob, topn),
        ).fetchall()
        return [r[0] for r in rows]

    def _bm25_rank(self, query: str, topn: int) -> list[int]:
        scores = self.bm25.get_scores(tokenize(query, self.stopwords))
        order = sorted(range(len(self.ids)), key=lambda i: scores[i], reverse=True)
        return [self.ids[i] for i in order[:topn] if scores[i] > 0]

    def _decay(self, rid: int, half_life_days: float) -> float:
        age_days = (self.max_ts - self.ts.get(rid, self.max_ts)) / 86400.0
        return 0.5 ** (age_days / half_life_days) if half_life_days > 0 else 1.0

    def retrieve(self, query, encode_fn, k: int = 8, topn: int = 50,
                 half_life_days: float = 365.0, w_dense: float = 1.0,
                 w_bm25: float = 0.3, rrf_k: int = 60) -> list[dict]:
        # 权重为 0 的来源不参与召回（不注入候选）
        dense = self._dense_rank(encode_fn([query])[0], topn) if w_dense > 0 else []
        sparse = self._bm25_rank(query, topn) if w_bm25 > 0 else []
        drank = {rid: i for i, rid in enumerate(dense)}
        srank = {rid: i for i, rid in enumerate(sparse)}

        rrf: dict[int, float] = {}
        for rid, i in drank.items():
            rrf[rid] = rrf.get(rid, 0.0) + w_dense / (rrf_k + i)
        for rid, i in srank.items():
            rrf[rid] = rrf.get(rid, 0.0) + w_bm25 / (rrf_k + i)

        decay = {rid: self._decay(rid, half_life_days) for rid in rrf}
        final = {rid: rrf[rid] * decay[rid] for rid in rrf}

        top = sorted(final.items(), key=lambda kv: kv[1], reverse=True)[:k]
        out = []
        for rid, score in top:
            row = self.db.execute(
                "SELECT my_reply, context, her_last, ts, query_text FROM meta WHERE id=?", (rid,)
            ).fetchone()
            if row:
                out.append({
                    "id": rid, "score": score, "rrf": rrf[rid], "decay": decay[rid],
                    "dense_rank": drank.get(rid), "bm25_rank": srank.get(rid),
                    "my_reply": row[0], "context": json.loads(row[1]),
                    "her_last": row[2], "ts": row[3],
                })
        return out


def _default_encode(model_path, cache_path):
    from embed import embed_texts
    return partial(embed_texts, model_path=str(model_path), cache_path=str(cache_path))


def main() -> int:
    ap = argparse.ArgumentParser(description="Phase 2 检索库")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--pairs", default=str(DEFAULT_PAIRS))
    b.add_argument("--index-db", default=str(DEFAULT_INDEX_DB))
    b.add_argument("--bm25", default=str(DEFAULT_BM25))
    b.add_argument("--model-path", default=str(DEFAULT_MODEL))
    b.add_argument("--cache", default=str(DEFAULT_CACHE))
    b.add_argument("--ctx-turns", type=int, default=2)
    b.add_argument("--stopwords", default=",".join(sorted(DEFAULT_BM25_STOPWORDS)),
                   help="BM25 称呼停用词，逗号分隔；dense 不受影响")
    q = sub.add_parser("query")
    q.add_argument("text")
    q.add_argument("--index-db", default=str(DEFAULT_INDEX_DB))
    q.add_argument("--bm25", default=str(DEFAULT_BM25))
    q.add_argument("--model-path", default=str(DEFAULT_MODEL))
    q.add_argument("--cache", default=str(DEFAULT_CACHE))
    q.add_argument("--k", type=int, default=8)
    q.add_argument("--half-life-days", type=float, default=365.0)
    q.add_argument("--w-dense", type=float, default=1.0)
    q.add_argument("--w-bm25", type=float, default=0.3)
    q.add_argument("--show", action="store_true",
                   help="额外打印每条召回的 her_last 与 my_reply（本地肉眼检查用，默认关闭）")
    args = ap.parse_args()

    if args.cmd == "build":
        enc = _default_encode(args.model_path, args.cache)
        stopwords = frozenset(w.strip() for w in args.stopwords.split(",") if w.strip())
        n = build_index(args.pairs, args.index_db, args.bm25, enc,
                        ctx_turns=args.ctx_turns, stopwords=stopwords)
        print(f"[*] 已建索引：{n} 条样本 → {args.index_db} / {args.bm25}")
    else:
        enc = _default_encode(args.model_path, args.cache)
        r = Retriever(args.index_db, args.bm25)
        hits = r.retrieve(args.text, enc, k=args.k, half_life_days=args.half_life_days,
                          w_dense=args.w_dense, w_bm25=args.w_bm25)
        mode = "含原文(--show)" if args.show else "只打印数字诊断"
        print(f"[*] 召回 {len(hits)} 条（{mode}）；dense/bm25 名次为 1 基，'-'=未进该路 topN:")
        for h in hits:
            dr = h["dense_rank"] + 1 if h["dense_rank"] is not None else "-"
            br = h["bm25_rank"] + 1 if h["bm25_rank"] is not None else "-"
            print(f"      id={h['id']} ts={h['ts']} score={h['score']:.4f} "
                  f"dense={dr} bm25={br} rrf={h['rrf']:.4f} decay={h['decay']:.3f} "
                  f"reply_len={len(h['my_reply'])}")
            if args.show:
                print(f"        her_last : {h['her_last']}")
                print(f"        my_reply : {h['my_reply']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
