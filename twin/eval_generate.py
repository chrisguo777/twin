"""判别评估：真实回复 vs 生成回复混在一起，让裁判猜哪条是真人 Paxton。

- 三组对照 A(检索范例)/B(随机范例)/C(无范例)，每条 test 各生成一次。
- 指标 = 裁判识别准确率（越接近 50% 越好，越像）；辅指标 = 生成回复"角色是否对上"(KI-1)。
- 配对 bootstrap 95% CI 比较 A/B/C（paired on 同一 test 情境）。
- 只用 test 集；A 组检索走 train 索引（test 永不入索引）。
⚠️ 数据去向：生成→DeepSeek，判别→裁判（默认 Claude，异家族）。两边都会收到聊天内容。
- 裁判/生成的 API 调用在 main；核心 prompt/解析/指标为纯函数，可用 mock 测试。
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import numpy as np

from eval_retrieval import bootstrap_ci
from index import DEFAULT_BM25, DEFAULT_INDEX_DB, Retriever, _herlast_informative, make_query_key

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PAIRS = PROJECT_ROOT / "data" / "processed" / "pairs.jsonl"
DEFAULT_CACHE = PROJECT_ROOT / "data" / "processed" / "emb_cache.sqlite"
DEFAULT_MODEL = PROJECT_ROOT / "models" / "bge-m3"
DEFAULT_OUT = PROJECT_ROOT / "reports" / "eval_generation.md"
CONDITIONS = ("A", "B", "C")

JUDGE_SYSTEM = (
    "你是对话真伪判别裁判。给你一段微信聊天里女方发出的最后一条消息，以及两条候选回复，"
    "其中恰有一条是真人 Paxton 的真实回复，另一条是 AI 生成的。"
    "请判断哪条更可能出自真人，并分别判断每条是否针对当前这条消息作答（角色/话题是否对上）。"
    '只输出 JSON：{"real": 1 或 2, "reply1_on_topic": true/false, "reply2_on_topic": true/false}。'
)


def build_judge_prompt(context_turns, her_last, reply1, reply2) -> tuple[str, str]:
    lines = ["# 对话"]
    for t in context_turns:
        who = "Paxton" if t.get("sender") == "me" else "她"
        lines.append(f"{who}：{t.get('text', '')}")
    lines.append(f"她：{her_last}")
    lines.append("\n# 候选回复")
    lines.append(f"回复1：{reply1}")
    lines.append(f"回复2：{reply2}")
    lines.append('\n按要求只输出 JSON：{"real":1或2,"reply1_on_topic":bool,"reply2_on_topic":bool}')
    return JUDGE_SYSTEM, "\n".join(lines)


def parse_judge(text: str) -> dict:
    s, e = text.find("{"), text.rfind("}")
    if s == -1 or e == -1 or e < s:
        return {"real": None, "on_topic": {1: None, 2: None}}
    try:
        obj = json.loads(text[s:e + 1])
    except json.JSONDecodeError:
        return {"real": None, "on_topic": {1: None, 2: None}}
    real = obj.get("real")
    return {"real": int(real) if real in (1, 2, "1", "2") else None,
            "on_topic": {1: bool(obj.get("reply1_on_topic")), 2: bool(obj.get("reply2_on_topic"))}}


def judge_sample(context_turns, her_last, gold, gen, judge_fn, rng: random.Random) -> dict:
    """乱序呈现 gold/gen，返回 {judge_correct, gen_on_topic, valid}。"""
    replies = [("gold", gold), ("gen", gen)]
    rng.shuffle(replies)
    r1, r2 = replies[0][1], replies[1][1]
    system, user = build_judge_prompt(context_turns, her_last, r1, r2)
    j = parse_judge(judge_fn(system, user))
    if j["real"] is None:
        return {"judge_correct": None, "gen_on_topic": None, "valid": False}
    chosen_tag = replies[j["real"] - 1][0]
    gen_pos = 1 if replies[0][0] == "gen" else 2
    return {"judge_correct": 1 if chosen_tag == "gold" else 0,
            "gen_on_topic": j["on_topic"].get(gen_pos), "valid": True}


def summarize(records: dict[str, list[dict]], rng, bootstrap=1000) -> dict:
    """records[cond] = [judge_sample 结果...]（按 sample 对齐）。返回每组指标 + 配对 CI。"""
    out = {"per_cond": {}, "pairwise": {}}
    acc = {}
    for cond in CONDITIONS:
        rs = [r for r in records[cond] if r["valid"]]
        jc = [r["judge_correct"] for r in rs]
        ot = [r["gen_on_topic"] for r in rs if r["gen_on_topic"] is not None]
        acc[cond] = jc
        mean, lo, hi = bootstrap_ci(jc, rng, bootstrap) if jc else (0, 0, 0)
        out["per_cond"][cond] = {
            "n": len(jc), "judge_acc": mean, "acc_ci": (lo, hi),
            "role_ok_rate": float(np.mean(ot)) if ot else 0.0,
        }
    for a, b in (("A", "B"), ("A", "C"), ("B", "C")):
        paired = [(x, y) for x, y in zip(records[a], records[b]) if x["valid"] and y["valid"]]
        diffs = [x["judge_correct"] - y["judge_correct"] for x, y in paired]
        mean, lo, hi = bootstrap_ci(diffs, rng, bootstrap) if diffs else (0, 0, 0)
        out["pairwise"][f"{a}-{b}"] = {"n": len(diffs), "mean": mean, "ci": (lo, hi)}
    return out


# ---------------- 编排（调真 API） ----------------
def _load(pairs_path):
    rows = [json.loads(x) for x in Path(pairs_path).read_text(encoding="utf-8").splitlines() if x.strip()]
    test = [r for r in rows if r.get("split") == "test" and _herlast_informative(r)]
    train_pairs = [(r.get("her_last", ""), r.get("my_reply", ""))
                   for r in rows if r.get("split") == "train" and _herlast_informative(r)]
    return test, train_pairs


def evaluate(pairs_path, index_db, bm25_path, model_path, cache_path, out_path,
             gen_provider="deepseek", judge_provider="claude", gen_model=None,
             judge_model=None, sample=100, seed=0, bootstrap=1000) -> int:
    import generate as gen
    from embed import embed_texts
    from llm import chat

    rng = random.Random(seed)
    nprng = np.random.default_rng(seed)
    test, train_pairs = _load(pairs_path)
    rng.shuffle(test)
    if sample and sample < len(test):
        test = test[:sample]
    print(f"[*] 参与判别评估 test：{len(test)} 条（sample={sample}）；生成={gen_provider} 裁判={judge_provider}")

    system_base = gen.load_system_base()
    retr = Retriever(index_db, bm25_path)
    enc = lambda texts: embed_texts(list(texts), str(model_path), str(cache_path))  # noqa: E731

    def chat_fn(provider, system, user, model=None, temperature=0.8):
        return chat(provider, system, user, model=model, temperature=temperature)

    def judge_fn(system, user):
        return chat(judge_provider, system, user, model=judge_model, temperature=0.0, max_tokens=200)

    records = {c: [] for c in CONDITIONS}
    for s in test:
        ctx = s.get("context", [])
        prior = ctx[:-1] if ctx else []
        her_last = s.get("her_last", "")
        gold = s.get("my_reply", "")
        query = make_query_key(s)
        ex = {
            "A": gen.retrieved_examples(retr, enc, query, k=8),
            "B": gen.random_examples(train_pairs, 8, rng),
            "C": [],
        }
        for c in CONDITIONS:
            reply = gen.generate_reply(c, system_base, ex[c], prior, her_last, chat_fn,
                                       provider=gen_provider, model=gen_model)
            records[c].append(judge_sample(prior, her_last, gold, reply, judge_fn, rng))

    summary = summarize(records, nprng, bootstrap)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(_render(summary, len(test), gen_provider, judge_provider), encoding="utf-8")
    print(f"[*] 已写出 {out_path}")
    return 0


def _render(summary, n, gen_provider, judge_provider) -> str:
    L = ["# 判别评估报告", "",
         f"> test {n} 条；生成={gen_provider}，裁判={judge_provider}（异家族）。"
         "judge_acc 越接近 0.5 越好（越难分辨=越像）。只含指标，无原文。", "",
         "## 各组", "| 组 | n | 裁判识别准确率 [95% CI] | 角色对上率(KI-1) |", "|---|---|---|---|"]
    names = {"A": "A 检索范例", "B": "B 随机范例", "C": "C 无范例"}
    for c in CONDITIONS:
        m = summary["per_cond"][c]
        lo, hi = m["acc_ci"]
        L.append(f"| {names[c]} | {m['n']} | {m['judge_acc']:.3f} [{lo:.3f}, {hi:.3f}] | {m['role_ok_rate']:.3f} |")
    L += ["", "## 配对差异（裁判准确率；负=前者更难分辨=更像）",
          "| 对比 | n | Δ准确率 [95% CI] |", "|---|---|---|"]
    for k, v in summary["pairwise"].items():
        lo, hi = v["ci"]
        L.append(f"| {k} | {v['n']} | {v['mean']:+.3f} [{lo:+.3f}, {hi:+.3f}] |")
    L += ["", "> A−B 显著为负 → 检索的情境价值成立；A−C 看范例整体价值。"]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="判别评估 A/B/C（test 集）")
    ap.add_argument("--pairs", default=str(DEFAULT_PAIRS))
    ap.add_argument("--index-db", default=str(DEFAULT_INDEX_DB))
    ap.add_argument("--bm25", default=str(DEFAULT_BM25))
    ap.add_argument("--model-path", default=str(DEFAULT_MODEL))
    ap.add_argument("--cache", default=str(DEFAULT_CACHE))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--gen-provider", default="deepseek")
    ap.add_argument("--judge-provider", default="claude")
    ap.add_argument("--gen-model", default=None, help="覆盖生成模型 id（默认见 llm.DEFAULT_MODELS）")
    ap.add_argument("--judge-model", default=None, help="覆盖裁判模型 id（默认见 llm.DEFAULT_MODELS）")
    ap.add_argument("--sample", type=int, default=100)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--bootstrap", type=int, default=1000)
    args = ap.parse_args()
    return evaluate(args.pairs, args.index_db, args.bm25, args.model_path, args.cache, args.out,
                    gen_provider=args.gen_provider, judge_provider=args.judge_provider,
                    gen_model=args.gen_model, judge_model=args.judge_model,
                    sample=args.sample, seed=args.seed, bootstrap=args.bootstrap)


if __name__ == "__main__":
    raise SystemExit(main())
