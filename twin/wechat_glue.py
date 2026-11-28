"""把 weixin-ClawBot-API（iLink 传输层）接到我们的 C 组生成 + 安全闸门。

bot.py 只调用本模块四个入口：
  WHITELIST            —— 允许回复的 from_id 集合
  discover(from_id)    —— 发现模式打印（未在白名单）
  handle(from_id,text,ts) -> [bubbles]  —— 白名单/限速/闸门/生成C/人工确认，返回要发的气泡
  record(from_id,bubbles)               —— 发送成功后回记会话

生成走 DeepSeek（env DEEPSEEK_API_KEY），persona+facts（C 组，无检索）。人工确认走终端 input。
白名单来源：env TWIN_WHITELIST（逗号分隔）∪ data/live/whitelist.txt。kill switch：data/live/PAUSE 存在即暂停。
"""

from __future__ import annotations

import datetime as _dt
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import generate
import llm
from live_session import LiveSession
from safety import RateLimiter, notify
from wechat_handler import Deps, decide, record_sent

_PROJECT = Path(__file__).resolve().parent.parent
_LIVE = _PROJECT / "data" / "live"
KILL_SWITCH = str(_LIVE / "PAUSE")

# 模式开关（env 优先，否则用这里的默认；改默认值的那个字符串即可一行切换）
AUTO_MODE = os.environ.get("TWIN_MODE", "auto") != "manual"   # 默认全自动；"auto"→"manual" 即全人工
GATE_AUTO = os.environ.get("TWIN_GATE", "auto") != "manual"   # 严肃/承诺话题默认照常自动回；改 "manual" 即转人工


def _ensure_api_key() -> None:
    """若环境无 DEEPSEEK_API_KEY，则从本地 data/live/deepseek.key 读入（gitignore，不入仓库）。"""
    if os.environ.get("DEEPSEEK_API_KEY"):
        return
    f = _LIVE / "deepseek.key"
    if f.exists():
        lines = [ln.strip() for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if lines:
            os.environ["DEEPSEEK_API_KEY"] = lines[0]


_ensure_api_key()


def _load_whitelist() -> set[str]:
    ids = {x.strip() for x in os.environ.get("TWIN_WHITELIST", "").split(",") if x.strip()}
    f = _LIVE / "whitelist.txt"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                ids.add(line)
    return ids


WHITELIST = _load_whitelist()
executor = ThreadPoolExecutor(max_workers=2)
_session = LiveSession(gap_sec=2700, max_turns=8)
_rate = RateLimiter(min_interval=2.0, max_per_window=30, window=60)
_system_base = generate.load_system_base()
_PROVIDER = os.environ.get("TWIN_GEN_PROVIDER", "deepseek")
_MODEL = os.environ.get("TWIN_GEN_MODEL") or None


def _chat(provider, system, user, model=None, temperature=0.8):
    return llm.chat(provider, system, user, model=model, temperature=temperature)


_CN_WEEK = "一二三四五六日"  # weekday(): 周一=0 … 周日=6


def now_line() -> str:
    """当前北京时间（显式 UTC+8，不受本机时区影响，她在国内）。"""
    now = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8)))
    return f"【当前时间】现在是 北京时间 {now:%Y-%m-%d} 周{_CN_WEEK[now.weekday()]} {now:%H:%M}"


def _gen(ctx, her_last) -> str:
    # 每次生成前动态注入当前时间，避免时间/节日/几号答错
    system = f"{_system_base}\n\n{now_line()}"
    return generate.generate_reply("C", system, [], ctx, her_last, _chat,
                                   provider=_PROVIDER, model=_MODEL, temperature=0.8)


def _confirm(candidate: str) -> bool:
    print("\n----- 候选回复（C 组，待确认）-----")
    print(candidate)
    print("----- 发送? [y=发送 / 其它=跳过] -----")
    try:
        return input("> ").strip().lower() == "y"
    except EOFError:
        return False


def discover(from_id: str) -> None:
    print(f"[发现] from_id={from_id}（未在白名单，已忽略）。"
          f"写入 {_LIVE / 'whitelist.txt'} 后重启即可对它回复。")


_deps = Deps(whitelist=WHITELIST, session=_session, generate_fn=_gen, confirm_fn=_confirm,
             notify_fn=notify, rate=_rate, kill_switch_path=KILL_SWITCH, discover_fn=discover,
             auto_mode=AUTO_MODE, gate_auto=GATE_AUTO)


def handle(from_id: str, text: str, ts: float) -> list[str]:
    return decide(from_id, text, ts, _deps).get("bubbles", [])


def record(from_id: str, bubbles: list[str]) -> None:
    record_sent(from_id, bubbles, _deps)
