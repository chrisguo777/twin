"""messages.jsonl + pairs.jsonl → reports/style_report.md

只输出统计量（分布、计数、≤4 字 n-gram、emoji、时延），不输出任何原文整句。
文本 emoji（Unicode）与表情包 [表情](type 47) 作为两个独立指标。
n-gram "我独有/偏多" 用相对频率阈值（我的归一化频率 / 她的 ≥ ratio）。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from msgtypes import char_ngrams, find_emoji, has_emoji

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MESSAGES = PROJECT_ROOT / "data" / "processed" / "messages.jsonl"
DEFAULT_PAIRS = PROJECT_ROOT / "data" / "processed" / "pairs.jsonl"
DEFAULT_OUT = PROJECT_ROOT / "reports" / "style_report.md"
LEN_BUCKETS = [0, 5, 10, 20, 40, 80, 160]


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def _quantile(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    i = (len(s) - 1) * q
    lo = int(i)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] * (1 - (i - lo)) + s[hi] * (i - lo)


def _histogram(xs: list[int], edges: list[int]) -> list[tuple[str, int]]:
    rows = []
    for a, b in zip(edges, edges[1:]):
        rows.append((f"{a}-{b - 1}", sum(1 for x in xs if a <= x < b)))
    rows.append((f"{edges[-1]}+", sum(1 for x in xs if x >= edges[-1])))
    return rows


def _bar(count: int, total: int, width: int = 30) -> str:
    n = 0 if total == 0 else round(width * count / total)
    return "█" * n


def stat_numeric(values: list[int]) -> dict:
    return {
        "n": len(values),
        "median": _quantile(values, 0.5),
        "q1": _quantile(values, 0.25),
        "q3": _quantile(values, 0.75),
        "hist": _histogram(values, LEN_BUCKETS),
    }


def stat_emoji(my_text: list[dict], my_all: list[dict]) -> dict:
    """文本 emoji 与表情包 [表情] 分开统计。"""
    n_text = len(my_text) or 1
    n_all = len(my_all) or 1
    emoji_msgs = sum(1 for m in my_text if has_emoji(m["content"]))
    sticker_msgs = sum(1 for m in my_all if int(m.get("local_type", 0)) == 47)
    freq: Counter[str] = Counter()
    for m in my_text:
        freq.update(find_emoji(m["content"]))
    return {
        "emoji_rate": emoji_msgs / n_text,          # 文本 emoji：在文本消息中的占比
        "sticker_rate": sticker_msgs / n_all,       # 表情包(type47)：在全部消息中的占比
        "emoji_msgs": emoji_msgs, "text_msgs": len(my_text),
        "sticker_msgs": sticker_msgs, "all_msgs": len(my_all),
        "top_emoji": freq.most_common(20),
    }


def _ngram_freq(texts: list[str]) -> tuple[Counter, int]:
    c: Counter[str] = Counter()
    for t in texts:
        c.update(char_ngrams(t))
    return c, max(1, sum(c.values()))


def stat_ngrams(my_texts: list[str], her_texts: list[str], top: int = 50, ratio: float = 3.0) -> list[dict]:
    my_c, my_tot = _ngram_freq(my_texts)
    her_c, her_tot = _ngram_freq(her_texts)
    rows = []
    for gram, cnt in my_c.most_common(top):
        my_f = cnt / my_tot
        her_f = her_c.get(gram, 0) / her_tot
        r = float("inf") if her_f == 0 else my_f / her_f
        rows.append({
            "gram": gram, "my_count": cnt,
            "my_freq": my_f, "her_freq": her_f,
            "ratio": r, "distinctive": r >= ratio,
        })
    return rows


def stat_latency(messages: list[dict], gap_sec: int) -> dict:
    msgs = sorted(messages, key=lambda m: int(m.get("ts", 0) or 0))
    lat = []
    for prev, cur in zip(msgs, msgs[1:]):
        if prev.get("sender") == "her" and cur.get("sender") == "me":
            d = int(cur["ts"]) - int(prev["ts"])
            if 0 <= d <= gap_sec:
                lat.append(d)
    return {"n": len(lat), "median_s": _quantile(lat, 0.5),
            "q1_s": _quantile(lat, 0.25), "q3_s": _quantile(lat, 0.75),
            "p90_s": _quantile(lat, 0.9)}


def stat_monthly(messages: list[dict]) -> list[tuple[str, int]]:
    import datetime as dt
    c: Counter[str] = Counter()
    for m in messages:
        ts = int(m.get("ts", 0) or 0)
        if ts:
            c[dt.datetime.fromtimestamp(ts).strftime("%Y-%m")] += 1
    return sorted(c.items())


def render_md(messages: list[dict], pairs: list[dict], gap_sec: int, ratio: float) -> str:
    my_all = [m for m in messages if m.get("sender") == "me"]
    my_text = [m for m in my_all if int(m.get("local_type", 0)) == 1]
    her_text = [m for m in messages if m.get("sender") == "her" and int(m.get("local_type", 0)) == 1]

    rlen = stat_numeric([int(p["reply_len"]) for p in pairs])
    bub = stat_numeric([int(p["n_bubbles"]) for p in pairs])
    emo = stat_emoji(my_text, my_all)
    ng = stat_ngrams([m["content"] for m in my_text], [m["content"] for m in her_text], ratio=ratio)
    lat = stat_latency(messages, gap_sec)
    monthly = stat_monthly(messages)

    L = ["# 风格统计报告", "", "> 仅统计量，不含任何原文整句。emoji 为 Unicode 范围启发式识别。", ""]

    def _numeric_block(title, s):
        L.append(f"## {title}")
        L.append(f"- 样本数 {s['n']}；中位数 {s['median']:.1f}；Q1 {s['q1']:.1f}；Q3 {s['q3']:.1f}")
        mx = max((c for _, c in s["hist"]), default=0)
        for label, c in s["hist"]:
            L.append(f"  - `{label:>7}` {c:>6} {_bar(c, mx)}")
        L.append("")

    _numeric_block("我方回复字数分布", rlen)
    _numeric_block("我方气泡数分布", bub)

    L.append("## emoji 与表情包（两个独立指标）")
    L.append(f"- 文本 emoji 使用率：{emo['emoji_rate']:.1%}（{emo['emoji_msgs']}/{emo['text_msgs']} 条文本消息含 emoji）")
    L.append(f"- 表情包 [表情] 使用率：{emo['sticker_rate']:.1%}（{emo['sticker_msgs']}/{emo['all_msgs']} 条全部消息）")
    L.append(f"- top {len(emo['top_emoji'])} 文本 emoji：")
    for e, c in emo["top_emoji"]:
        L.append(f"  - {e} ×{c}")
    L.append("")

    L.append(f"## 我方 top {len(ng)} 字符 n-gram（2–4 字），★=我说得明显更多（ratio≥{ratio}）")
    for row in ng:
        r = "∞" if row["ratio"] == float("inf") else f"{row['ratio']:.1f}"
        star = "★" if row["distinctive"] else " "
        L.append(f"  - {star} `{row['gram']}` 我 {row['my_count']} 次 "
                 f"(我 {row['my_freq']*1000:.2f}‰ / 她 {row['her_freq']*1000:.2f}‰, ×{r})")
    L.append("")

    L.append("## 回复时延（她最后一条 → 我第一条，仅同段 ≤gap）")
    L.append(f"- 样本 {lat['n']}；中位 {lat['median_s']:.0f}s；Q1 {lat['q1_s']:.0f}s；"
             f"Q3 {lat['q3_s']:.0f}s；P90 {lat['p90_s']:.0f}s")
    L.append("")

    L.append("## 按月消息数")
    mx = max((c for _, c in monthly), default=0)
    for ym, c in monthly:
        L.append(f"  - {ym} {c:>6} {_bar(c, mx)}")
    L.append("")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 style_report.md")
    ap.add_argument("--messages", default=str(DEFAULT_MESSAGES))
    ap.add_argument("--pairs", default=str(DEFAULT_PAIRS))
    ap.add_argument("--output", default=str(DEFAULT_OUT))
    ap.add_argument("--gap-min", type=float, default=45.0)
    ap.add_argument("--ngram-ratio", type=float, default=3.0)
    args = ap.parse_args()

    messages = _load_jsonl(Path(args.messages))
    pairs = _load_jsonl(Path(args.pairs))
    md = render_md(messages, pairs, int(args.gap_min * 60), args.ngram_ratio)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(f"[*] 已写出 {out}（messages {len(messages)} / pairs {len(pairs)}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
