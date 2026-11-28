"""检索评估：用 test 集批量比较检索配置。test 只当查询、永不进索引。

指标（参照式、自动、本地）：
- Reply-Semantic@k：gold 回复 与 k 条召回回复 的 bge-m3 余弦取 max。
- Hit@k(τ)：τ = 随机配对相似度分布的 90 分位（不固定 0.6）。
- nDCG@k：以相似度为增益、按召回名次折损。
- 随机基线：每条 test 随机抽 k 条 train 回复算同样指标；报告"实际 − 随机"提升。
- 按 gold 回复长度分层（≤5 / 6–20 / >20）。
- 每个配置相对默认(dense1/bm25 0.3/half_life365)的指标差，用配对 bootstrap 给 95% CI。
纯指标函数不依赖模型，便于合成数据测试。生成 reports/eval_retrieval.md，只含数字。
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

from index import DEFAULT_BM25, DEFAULT_INDEX_DB, Retriever, _herlast_informative, make_query_key
from msgtypes import visible_len

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PAIRS = PROJECT_ROOT / "data" / "processed" / "pairs.jsonl"
DEFAULT_CACHE = PROJECT_ROOT / "data" / "processed" / "emb_cache.sqlite"
DEFAULT_MODEL = PROJECT_ROOT / "models" / "bge-m3"
DEFAULT_OUT = PROJECT_ROOT / "reports" / "eval_retrieval.md"

W_BM25_GRID = [0.0, 0.3, 0.6, 1.0]
HALF_LIFE_GRID = [180.0, 365.0, math.inf]
DEFAULT_CFG = (0.3, 365.0)  # (w_bm25, half_life)
K = 8


# ---------------- 纯指标函数（可测，不依赖模型） ----------------
def query_metrics(gold_vec: np.ndarray, cand_vecs: list[np.ndarray], tau: float) -> dict:
    if not cand_vecs:
        return {"sem_max": 0.0, "hit": 0.0, "ndcg": 0.0}
    sims = [float(np.dot(gold_vec, v)) for v in cand_vecs]
    sem_max = max(sims)
    gains = [max(0.0, s) for s in sims]
    dcg = sum(g / math.log2(r + 2) for r, g in enumerate(gains))
    ideal = sorted(gains, reverse=True)
    idcg = sum(g / math.log2(r + 2) for r, g in enumerate(ideal))
    return {"sem_max": sem_max, "hit": 1.0 if sem_max >= tau else 0.0,
            "ndcg": dcg / idcg if idcg > 0 else 0.0}


def random_metrics(gold_vec, train_mat, k, tau, rng, repeats=5) -> dict:
    n = train_mat.shape[0]
    acc = {"sem_max": 0.0, "hit": 0.0, "ndcg": 0.0}
    for _ in range(repeats):
        idx = rng.choice(n, size=min(k, n), replace=False)
        m = query_metrics(gold_vec, [train_mat[i] for i in idx], tau)
        for key in acc:
            acc[key] += m[key]
    return {key: acc[key] / repeats for key in acc}


def estimate_tau(gold_mat, train_mat, rng, pairs_per_gold=10, quantile=0.9) -> float:
    n = train_mat.shape[0]
    sims = []
    for g in gold_mat:
        idx = rng.choice(n, size=min(pairs_per_gold, n), replace=False)
        sims.extend(float(np.dot(g, train_mat[i])) for i in idx)
    return float(np.quantile(sims, quantile)) if sims else 0.0


def bootstrap_ci(diffs: list[float], rng, B=1000) -> tuple[float, float, float]:
    arr = np.asarray(diffs, dtype=float)
    if arr.size == 0:
        return 0.0, 0.0, 0.0
    means = [float(rng.choice(arr, size=arr.size, replace=True).mean()) for _ in range(B)]
    return float(arr.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def length_bucket(text: str) -> str:
    n = visible_len(text)
    return "≤5" if n <= 5 else "6–20" if n <= 20 else ">20"


# ---------------- 数据加载 ----------------
def load_test(pairs_path) -> tuple[list[dict], int]:
    rows = [json.loads(x) for x in Path(pairs_path).read_text(encoding="utf-8").splitlines() if x.strip()]
    test = [r for r in rows if r.get("split") == "test"]
    kept = [r for r in test if _herlast_informative(r)]
    return kept, len(test) - len(kept)


def load_train_replies(pairs_path) -> dict[int, str]:
    rows = [json.loads(x) for x in Path(pairs_path).read_text(encoding="utf-8").splitlines() if x.strip()]
    train = [r for r in rows if r.get("split") == "train" and _herlast_informative(r)]
    return {int(r["id"]): r.get("my_reply", "") for r in train}


# ---------------- 编排 ----------------
def _mem_encoder(text_to_vec):
    def enc(texts):
        return np.vstack([text_to_vec[t] for t in texts])
    return enc


def evaluate(pairs_path, index_db, bm25_path, model_path, cache_path, out_path,
             bootstrap=1000, k=K, seed=0, rand_repeats=5) -> int:
    from embed import embed_texts  # 惰性：需 extra 'embed'

    rng = np.random.default_rng(seed)
    test, dropped = load_test(pairs_path)
    print(f"[*] test 原始 {len(test) + dropped} 条；her_last 占位符过滤 -{dropped}；参与评估 {len(test)}")
    if not test:
        raise RuntimeError("无可用 test 样本")
    train_replies = load_train_replies(pairs_path)
    train_ids = list(train_replies)

    # 向量（本地 bge-m3，带缓存）
    train_mat = embed_texts([train_replies[i] for i in train_ids], str(model_path), str(cache_path))
    id2vec = {tid: train_mat[j] for j, tid in enumerate(train_ids)}
    gold_mat = embed_texts([t.get("my_reply", "") for t in test], str(model_path), str(cache_path))
    qkeys = [make_query_key(t) for t in test]
    qmat = embed_texts(qkeys, str(model_path), str(cache_path))
    enc = _mem_encoder({qkeys[i]: qmat[i] for i in range(len(test))})

    tau = estimate_tau(gold_mat, train_mat, rng)
    retr = Retriever(index_db, bm25_path)
    buckets = [length_bucket(t.get("my_reply", "")) for t in test]

    # 每个配置：逐 query 的 sem_max/hit/ndcg，以及随机基线
    results = {}  # cfg -> {"metric": [per-query...], "rand": {...}}
    for wb in W_BM25_GRID:
        for hl in HALF_LIFE_GRID:
            per = {"sem_max": [], "hit": [], "ndcg": []}
            rnd = {"sem_max": [], "hit": [], "ndcg": []}
            for i, t in enumerate(test):
                hits = retr.retrieve(qkeys[i], enc, k=k, half_life_days=hl, w_dense=1.0, w_bm25=wb)
                cand = [id2vec[h["id"]] for h in hits if h["id"] in id2vec]
                m = query_metrics(gold_mat[i], cand, tau)
                rm = random_metrics(gold_mat[i], train_mat, k, tau, rng, rand_repeats)
                for key in per:
                    per[key].append(m[key])
                    rnd[key].append(rm[key])
            results[(wb, hl)] = {"per": per, "rand": rnd}

    md = _render(results, buckets, tau, len(test), dropped, bootstrap, rng, k)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(md, encoding="utf-8")
    print(f"[*] 已写出 {out_path}")
    return 0


def _hl_label(hl: float) -> str:
    return "∞" if math.isinf(hl) else f"{int(hl)}"


def _render(results, buckets, tau, n_test, dropped, bootstrap, rng, k) -> str:
    base = results[DEFAULT_CFG]["per"]
    L = ["# 检索评估报告", "",
         f"> 参与评估 test：{n_test} 条（her_last 占位符过滤 -{dropped}）；k={k}；"
         f"τ=随机配对相似度 p90={tau:.4f}。CI 为相对默认配置(dense1/bm25 0.3/half_life365) 的配对 bootstrap 95%（B={bootstrap}）。", ""]
    L.append("## 总表（sem_max / hit@k / nDCG，实际 vs 随机基线）")
    L.append("| w_bm25 | half_life | sem_max(实际) | sem_max(随机) | 提升 | hit@k(实际) | hit@k(随机) | nDCG | Δsem_max vs默认 [95% CI] | Δhit vs默认 [95% CI] |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for wb in W_BM25_GRID:
        for hl in HALF_LIFE_GRID:
            r = results[(wb, hl)]
            per, rnd = r["per"], r["rand"]
            sem_a = float(np.mean(per["sem_max"]))
            sem_r = float(np.mean(rnd["sem_max"]))
            hit_a = float(np.mean(per["hit"]))
            hit_r = float(np.mean(rnd["hit"]))
            ndcg_a = float(np.mean(per["ndcg"]))
            is_def = (wb, hl) == DEFAULT_CFG
            if is_def:
                sem_ci = hit_ci = "— (默认)"
            else:
                dm, lo, hi = bootstrap_ci([a - b for a, b in zip(per["sem_max"], base["sem_max"])], rng, bootstrap)
                dh, hlo, hhi = bootstrap_ci([a - b for a, b in zip(per["hit"], base["hit"])], rng, bootstrap)
                sem_ci = f"{dm:+.4f} [{lo:+.4f}, {hi:+.4f}]"
                hit_ci = f"{dh:+.3f} [{hlo:+.3f}, {hhi:+.3f}]"
            mark = " ◀默认" if is_def else ""
            L.append(f"| {wb} | {_hl_label(hl)}{mark} | {sem_a:.4f} | {sem_r:.4f} | {sem_a - sem_r:+.4f} "
                     f"| {hit_a:.3f} | {hit_r:.3f} | {ndcg_a:.4f} | {sem_ci} | {hit_ci} |")
    L.append("")
    # 按长度分层（sem_max 实际 − 随机），防短句刷分
    L.append("## 按 gold 回复长度分层（sem_max：实际 − 随机）")
    strata = ["≤5", "6–20", ">20"]
    counts = {s: buckets.count(s) for s in strata}
    L.append(f"- 分层样本数：{counts}")
    L.append("| w_bm25 | half_life | " + " | ".join(strata) + " |")
    L.append("|---|---|" + "|".join(["---"] * len(strata)) + "|")
    for wb in W_BM25_GRID:
        for hl in HALF_LIFE_GRID:
            per, rnd = results[(wb, hl)]["per"], results[(wb, hl)]["rand"]
            cells = []
            for s in strata:
                idxs = [i for i, b in enumerate(buckets) if b == s]
                if idxs:
                    lift = float(np.mean([per["sem_max"][i] - rnd["sem_max"][i] for i in idxs]))
                    cells.append(f"{lift:+.4f}")
                else:
                    cells.append("-")
            L.append(f"| {wb} | {_hl_label(hl)} | " + " | ".join(cells) + " |")
    L.append("")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="检索配置评估（test 集，离线）")
    ap.add_argument("--pairs", default=str(DEFAULT_PAIRS))
    ap.add_argument("--index-db", default=str(DEFAULT_INDEX_DB))
    ap.add_argument("--bm25", default=str(DEFAULT_BM25))
    ap.add_argument("--model-path", default=str(DEFAULT_MODEL))
    ap.add_argument("--cache", default=str(DEFAULT_CACHE))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--bootstrap", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--rand-repeats", type=int, default=5)
    args = ap.parse_args()
    return evaluate(args.pairs, args.index_db, args.bm25, args.model_path, args.cache,
                    args.out, bootstrap=args.bootstrap, seed=args.seed, rand_repeats=args.rand_repeats)


if __name__ == "__main__":
    raise SystemExit(main())
