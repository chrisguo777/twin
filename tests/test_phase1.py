"""Phase 1 合成数据单测（不碰 data/raw）。覆盖 msgtypes / clean / pairs / stats。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

import msgtypes as mt  # noqa: E402
from clean import clean_one  # noqa: E402
from pairs import assert_no_test_leak, iter_samples, tag_split, to_turns  # noqa: E402
from stats import stat_emoji, stat_latency, stat_ngrams, stat_numeric  # noqa: E402

DAY = 86400


# ---------- msgtypes ----------
def test_placeholders_and_49_subtype():
    assert mt.placeholder_for(3, 3) == "[图片]"
    assert mt.placeholder_for(34, 34) == "[语音]"
    assert mt.placeholder_for(49, 49 + (57 << 32)) == "[引用]"
    assert mt.placeholder_for(49, 49 + (5 << 32)) == "[链接]"
    assert mt.placeholder_for(49, 49 + (8 << 32)) == "[表情]"  # 动图表情 appmsg
    assert mt.placeholder_for(49, 49 + (999 << 32)) == "[其他]"
    assert mt.placeholder_for(42, 42) == "[其他]"


def test_emoji_and_visible_len():
    assert mt.find_emoji("a😂b😂c") == ["😂", "😂"]
    assert mt.has_emoji("哈哈😂") is True
    assert mt.has_emoji("哈哈") is False
    # a,b,😂,c,d = 5；忽略 ⏎ 分隔符
    assert mt.visible_len("ab😂 ⏎ cd") == 5


def test_emoji_vs16_and_non_emoji_symbols():
    # VS16 附到基字符，"✔️" 与 "✔" 归并，不单独计 VS16
    assert mt.find_emoji("✔️✔") == ["✔", "✔"]
    assert mt.visible_len("✔️") == 1
    # 箭头/变体选择符不算 emoji
    assert mt.find_emoji("a→b") == []
    assert mt.has_emoji("️") is False


def test_char_ngrams_skip_placeholder_and_punct():
    grams = set(mt.char_ngrams("在吗？[图片]好的"))
    assert "在吗" in grams
    assert "好的" in grams
    assert "吗好" not in grams  # 被标点/占位符隔断，不跨段


def test_char_ngrams_cjk_only():
    grams = set(mt.char_ngrams("好 ok 的好 lying"))
    assert "的好" in grams
    assert "ok" not in grams       # 纯 ASCII 片段被过滤
    assert "ly" not in grams
    assert all(any("一" <= c <= "鿿" for c in g) for g in grams)


def test_is_placeholder():
    assert mt.is_placeholder("[图片]") is True
    assert mt.is_placeholder(" [表情] ") is True
    assert mt.is_placeholder("在吗") is False


# ---------- clean ----------
def test_clean_one():
    assert clean_one({"ts": 1, "sender": "me", "local_type": 10000, "content": "x"}) is None
    t = clean_one({"ts": 2, "sender": "her", "local_type": 1, "content": "在吗"})
    assert t == {"ts": 2, "sender": "her", "local_type": 1, "content": "在吗"}
    img = clean_one({"ts": 3, "sender": "me", "local_type": 3, "raw_type": 3})
    assert img["content"] == "[图片]"
    quote = clean_one({"ts": 4, "sender": "me", "local_type": 49, "raw_type": 49 + (57 << 32)})
    assert quote["content"] == "[引用]"


# ---------- pairs ----------
def _msgs():
    # session0：her 两条(合并) → me 两条(合并)；间隔小
    # session1：>45min 后 her → me
    return [
        {"ts": 1000, "sender": "her", "local_type": 1, "content": "在吗"},
        {"ts": 1010, "sender": "her", "local_type": 1, "content": "在干嘛"},
        {"ts": 1020, "sender": "me", "local_type": 1, "content": "在的"},
        {"ts": 1030, "sender": "me", "local_type": 1, "content": "写代码"},
        {"ts": 1000 + 4000, "sender": "her", "local_type": 1, "content": "吃了吗"},
        {"ts": 1000 + 4010, "sender": "me", "local_type": 1, "content": "吃过啦"},
    ]


def test_to_turns_merge_and_session():
    turns = to_turns(_msgs(), gap_sec=45 * 60)
    assert len(turns) == 4  # her,me,(新session)her,me
    assert turns[0]["sender"] == "her" and turns[0]["n_bubbles"] == 2
    assert turns[0]["text"] == "在吗 ⏎ 在干嘛"
    assert turns[2]["session_id"] == 1  # 超过 gap 另起 session


def test_iter_samples_context_and_reply():
    turns = to_turns(_msgs(), gap_sec=45 * 60)
    samples = iter_samples(turns, max_ctx=8)
    assert len(samples) == 2
    s0 = samples[0]
    assert s0["her_last"] == "在吗 ⏎ 在干嘛"
    assert s0["my_reply"] == "在的 ⏎ 写代码"
    assert s0["n_bubbles"] == 2
    assert s0["context"][-1]["sender"] == "her"
    assert s0["reply_len"] == mt.visible_len("在的 ⏎ 写代码")


def test_iter_samples_filters_placeholder_only():
    turns = to_turns([
        {"ts": 1, "sender": "her", "local_type": 1, "content": "看这个"},
        {"ts": 2, "sender": "me", "local_type": 3, "content": "[图片]"},
    ], gap_sec=45 * 60)
    assert iter_samples(turns, 8) == []  # 纯占位符回复被过滤


def test_tag_split_boundary():
    samples = [{"ts": 1_000_000, "session_id": 0}, {"ts": 1_000_000 - 100 * DAY, "session_id": 0}]
    tag_split(samples, test_days=90)
    assert samples[0]["split"] == "test"   # 最晚一条
    assert samples[1]["split"] == "train"  # 100 天前


def test_assert_no_test_leak():
    assert_no_test_leak([{"split": "train"}])  # 不抛
    raised = False
    try:
        assert_no_test_leak([{"split": "test"}])
    except AssertionError:
        raised = True
    assert raised


# ---------- stats ----------
def test_stat_numeric():
    s = stat_numeric([1, 2, 3, 4])
    assert s["median"] == 2.5 and s["q1"] == 1.75 and s["q3"] == 3.25


def test_stat_emoji_separates_text_and_sticker():
    my_text = [{"local_type": 1, "content": "哈哈😂"}, {"local_type": 1, "content": "好的"}]
    my_all = my_text + [{"local_type": 47, "content": "[表情]"}, {"local_type": 47, "content": "[表情]"}]
    e = stat_emoji(my_text, my_all)
    assert e["emoji_rate"] == 0.5          # 2 条文本里 1 条含 emoji
    assert e["sticker_rate"] == 0.5        # 4 条全部里 2 条是表情包
    assert e["top_emoji"][0][0] == "😂"


def test_stat_ngrams_ratio_marks_distinctive():
    my = ["哈哈哈哈哈哈"]      # "哈哈" 高频
    her = ["你好呀"]           # 不含"哈哈"
    rows = stat_ngrams(my, her, top=50, ratio=3.0)
    hh = [r for r in rows if r["gram"] == "哈哈"][0]
    assert hh["distinctive"] is True and hh["her_freq"] == 0


def test_stat_latency_gap_filter():
    msgs = [
        {"ts": 100, "sender": "her"}, {"ts": 140, "sender": "me"},   # 40s 计入
        {"ts": 100000, "sender": "her"}, {"ts": 999999, "sender": "me"},  # 超 gap 不计
    ]
    lat = stat_latency(msgs, gap_sec=45 * 60)
    assert lat["n"] == 1 and lat["median_s"] == 40


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
