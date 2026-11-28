"""接入层单测（mock 生成/确认/通知，不连真微信/真 API/不碰 data）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

from live_session import LiveSession, split_bubbles  # noqa: E402
from safety import RateLimiter, classify  # noqa: E402
from wechat_handler import Deps, decide, record_sent  # noqa: E402


def _deps(tmp_path, whitelist=("ME",), gen="回一 ⏎ 回二", confirm=True, min_interval=0.0,
          auto_mode=False, gate_auto=False):
    rec = {"notify": [], "discover": [], "confirm_calls": []}

    def _confirm(cand):
        rec["confirm_calls"].append(cand)
        return confirm

    deps = Deps(
        whitelist=set(whitelist),
        session=LiveSession(gap_sec=2700, max_turns=8),
        generate_fn=lambda ctx, her: gen,
        confirm_fn=_confirm,
        notify_fn=lambda t, m: rec["notify"].append((t, m)),
        rate=RateLimiter(min_interval=min_interval, max_per_window=100),
        kill_switch_path=str(tmp_path / "PAUSE"),
        discover_fn=lambda fid: rec["discover"].append(fid),
        auto_mode=auto_mode,
        gate_auto=gate_auto,
    )
    return deps, rec


def test_split_bubbles_robust():
    assert split_bubbles("在呢 ⏎ 想你了") == ["在呢", "想你了"]
    assert split_bubbles("在呢⏎想你了") == ["在呢", "想你了"]        # 无空格
    assert split_bubbles("在呢\n想你了\n\n哈哈") == ["在呢", "想你了", "哈哈"]  # 换行
    assert split_bubbles("  只有一条  ") == ["只有一条"]
    assert split_bubbles(" ⏎ \n ⏎ ") == []


def test_auto_mode_sends_without_confirm(tmp_path):
    deps, rec = _deps(tmp_path, gen="在呢宝宝 ⏎ 想你了", auto_mode=True)
    out = decide("ME", "在干嘛", 1.0, deps)
    assert out["action"] == "send" and out["bubbles"] == ["在呢宝宝", "想你了"]
    assert rec["confirm_calls"] == []   # 全自动不调用确认


def test_gate_auto_true_still_replies_but_notifies(tmp_path):
    deps, rec = _deps(tmp_path, auto_mode=True, gate_auto=True)
    out = decide("ME", "我们是不是该分手了", 1.0, deps)
    assert out["action"] == "send"       # 照常自动回
    assert len(rec["notify"]) == 1       # 仍知会本人


def test_gate_auto_false_goes_manual(tmp_path):
    deps, rec = _deps(tmp_path, auto_mode=True, gate_auto=False)
    out = decide("ME", "我们是不是该分手了", 1.0, deps)
    assert out["action"] == "manual" and out["bubbles"] == []
    assert len(rec["notify"]) == 1


# ---------- safety ----------
def test_classify_serious_and_commitment():
    assert classify("我们分手吧")["serious"]
    assert classify("你什么时候见面")["commitment"]
    assert not classify("今天吃了火锅哈哈")["serious"]


def test_rate_limiter():
    r = RateLimiter(min_interval=5, max_per_window=2, window=60)
    assert r.allow("a", now=100)
    assert not r.allow("a", now=102)   # 间隔不足
    assert r.allow("a", now=110)
    assert not r.allow("a", now=120)   # 窗口内超次数


# ---------- handler ----------
def test_whitelist_ignore_and_discover(tmp_path):
    deps, rec = _deps(tmp_path)
    out = decide("STRANGER", "在吗", 1.0, deps)
    assert out["action"] == "ignore" and rec["discover"] == ["STRANGER"]


def test_kill_switch(tmp_path):
    deps, rec = _deps(tmp_path)
    (tmp_path / "PAUSE").write_text("x")
    assert decide("ME", "在吗", 1.0, deps)["action"] == "killed"


def test_serious_goes_manual_and_notifies(tmp_path):
    deps, rec = _deps(tmp_path)
    out = decide("ME", "我想和你分手", 1.0, deps)
    assert out["action"] == "manual" and out["bubbles"] == []
    assert len(rec["notify"]) == 1


def test_commitment_goes_manual(tmp_path):
    deps, _ = _deps(tmp_path)
    assert decide("ME", "你几号来找我", 1.0, deps)["action"] == "manual"


def test_normal_generates_and_confirms_send(tmp_path):
    deps, _ = _deps(tmp_path, gen="在呢宝宝 ⏎ 想你了")
    out = decide("ME", "在干嘛", 1.0, deps)
    assert out["action"] == "send" and out["bubbles"] == ["在呢宝宝", "想你了"]


def test_confirm_no_skips(tmp_path):
    deps, _ = _deps(tmp_path, confirm=False)
    assert decide("ME", "在干嘛", 1.0, deps)["action"] == "skipped"


def test_session_multi_turn_context(tmp_path):
    deps, _ = _deps(tmp_path)
    decide("ME", "在吗", 1.0, deps)                 # her turn 1
    record_sent("ME", ["在呢"], deps, ts=2.0)       # me turn
    decide("ME", "吃饭没", 3.0, deps)               # her turn 2
    ctx, her_last = deps.session.context("ME")
    assert her_last == "吃饭没"
    assert [t["sender"] for t in ctx] == ["her", "me", "her"]


def test_generate_receives_context(tmp_path):
    seen = {}
    deps, _ = _deps(tmp_path)
    deps.generate_fn = lambda ctx, her: seen.update(ctx=ctx, her=her) or "好 ⏎ 的"
    decide("ME", "在吗", 1.0, deps)
    assert seen["her"] == "在吗"


def test_generate_prior_excludes_final_her_turn(tmp_path):
    # 组多轮：her→me→her(当前)；生成侧应收到 prior=[her,me]，her_last=当前她的话（不重复）
    seen = {}
    deps, _ = _deps(tmp_path)
    deps.generate_fn = lambda ctx, her: seen.update(ctx=list(ctx), her=her) or "嗯 ⏎ 好"
    decide("ME", "在吗", 1.0, deps)
    record_sent("ME", ["在呢"], deps, ts=2.0)
    decide("ME", "吃饭没", 3.0, deps)
    assert seen["her"] == "吃饭没"
    assert [t["sender"] for t in seen["ctx"]] == ["her", "me"]  # 末尾当前她的话已剥离
    assert seen["ctx"][-1]["text"] == "在呢"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
