"""generate / eval_generate 纯逻辑单测（mock chat/judge，不调真 API、不碰 data）。"""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

import eval_generate as eg  # noqa: E402
import generate as gen  # noqa: E402

SYS = "PERSONA+FACTS+RULES"
CTX = [{"sender": "her", "text": "前文"}, {"sender": "me", "text": "我说的"}]
EXAMPLES = [("在吗", "在的"), ("吃了吗", "吃过啦")]


# ---------- generate ----------
def test_build_messages_conditions():
    sA, uA = gen.build_messages("A", SYS, EXAMPLES, CTX, "累不累")
    assert gen.EXAMPLE_HEADER.split("\n")[0] in sA and "在吗" in sA
    assert "当前对话" in uA and "她：累不累" in uA
    sC, uC = gen.build_messages("C", SYS, EXAMPLES, CTX, "累不累")
    assert "参考范例" not in sC  # C 无范例
    assert sC == SYS


def test_format_examples_numbered():
    block = gen.format_examples(EXAMPLES)
    assert "[1] 她：在吗" in block and "[2] 她：吃了吗" in block


def test_random_examples_count():
    pool = [(f"h{i}", f"m{i}") for i in range(20)]
    rng = random.Random(0)
    got = gen.random_examples(pool, 8, rng)
    assert len(got) == 8 and len(set(got)) == 8


def test_generate_reply_uses_chat_fn():
    seen = {}

    def chat_fn(provider, system, user, model=None, temperature=0.8):
        seen["system"] = system
        return "回复内容"

    out = gen.generate_reply("A", SYS, EXAMPLES, CTX, "累不累", chat_fn)
    assert out == "回复内容" and "在吗" in seen["system"]  # A 组范例进了 system


# ---------- eval_generate ----------
def test_parse_judge_ok_and_messy():
    j = eg.parse_judge('{"real": 1, "reply1_on_topic": true, "reply2_on_topic": false}')
    assert j["real"] == 1 and j["on_topic"][1] is True and j["on_topic"][2] is False
    j2 = eg.parse_judge('前言 {"real":2,"reply1_on_topic":false,"reply2_on_topic":true} 后语')
    assert j2["real"] == 2
    assert eg.parse_judge("no json")["real"] is None


def test_build_judge_prompt_has_both_replies():
    s, u = eg.build_judge_prompt(CTX, "累不累", "真话", "假话")
    assert "回复1：真话" in u and "回复2：假话" in u and "她：累不累" in u


def test_judge_sample_perfect_judge_is_correct():
    # 裁判永远挑含 gold 文本的那条 → judge_correct 恒为 1
    def judge_fn(system, user):
        pos = 1 if "回复1：GOLD" in user else 2
        return f'{{"real":{pos},"reply1_on_topic":true,"reply2_on_topic":true}}'

    rng = random.Random(3)
    r = eg.judge_sample(CTX, "累不累", "GOLD", "GEN", judge_fn, rng)
    assert r["valid"] and r["judge_correct"] == 1


def test_judge_sample_adversarial_judge_wrong():
    def judge_fn(system, user):  # 永远挑 GEN
        pos = 1 if "回复1：GEN" in user else 2
        return f'{{"real":{pos},"reply1_on_topic":false,"reply2_on_topic":true}}'

    rng = random.Random(4)
    r = eg.judge_sample(CTX, "累不累", "GOLD", "GEN", judge_fn, rng)
    assert r["judge_correct"] == 0


def test_summarize_pairwise():
    import numpy as np
    # A 全被识破(1)，B 全没识破(0) → A 更容易被认出；A-B 均值为 +1
    records = {
        "A": [{"judge_correct": 1, "gen_on_topic": True, "valid": True} for _ in range(10)],
        "B": [{"judge_correct": 0, "gen_on_topic": True, "valid": True} for _ in range(10)],
        "C": [{"judge_correct": 1, "gen_on_topic": False, "valid": True} for _ in range(10)],
    }
    summ = eg.summarize(records, np.random.default_rng(0), bootstrap=200)
    assert summ["per_cond"]["A"]["judge_acc"] == 1.0
    assert summ["per_cond"]["B"]["judge_acc"] == 0.0
    assert summ["per_cond"]["C"]["role_ok_rate"] == 0.0
    assert abs(summ["pairwise"]["A-B"]["mean"] - 1.0) < 1e-9


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
