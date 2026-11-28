"""接入编排：收到一条消息 → 决定怎么办（纯同步逻辑，发送交给调用方）。

decide() 不直接发消息：它做白名单 / kill switch / 限速 / 严肃话题闸门 / 生成候选 / 人工确认，
返回要发送的气泡列表，由异步传输层（bot.py）实际发送并回记到会话。便于用 mock 全测。

流程：kill switch → 白名单(否则发现模式打印) → 限速 → 记录她的话 → 严肃/承诺闸门(命中转人工)
     → 生成 C 组候选 → 拆气泡 → 人工确认 → 返回气泡。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from live_session import LiveSession, split_bubbles
from safety import RateLimiter, classify, kill_switch_active


@dataclass
class Deps:
    whitelist: set[str]
    session: LiveSession
    generate_fn: Callable[[list[dict], str], str]   # (context_turns, her_last) -> 候选回复
    confirm_fn: Callable[[str], bool]               # (候选) -> 是否发送（仅人工模式用）
    notify_fn: Callable[[str, str], None]           # (title, message)
    rate: RateLimiter
    kill_switch_path: str
    discover_fn: Callable[[str], None]              # (from_id) 发现模式打印
    auto_mode: bool = False                          # True=全自动直接发；False=每条人工确认
    gate_auto: bool = False                          # True=严肃/承诺话题照常自动回（仅知会）；False=转人工


def decide(from_id: str, text: str, ts: float, deps: Deps) -> dict:
    if kill_switch_active(deps.kill_switch_path):
        return {"action": "killed", "bubbles": []}
    if from_id not in deps.whitelist:
        deps.discover_fn(from_id)
        return {"action": "ignore", "bubbles": []}
    if not deps.rate.allow(from_id, ts):
        return {"action": "ratelimited", "bubbles": []}

    deps.session.add(from_id, "her", text, ts)
    gate = classify(text)
    if gate["serious"] or gate["commitment"]:
        kind = "严肃话题" if gate["serious"] else "承诺/重大决定"
        if not deps.gate_auto:
            deps.notify_fn(f"{kind} 命中，转人工（分身不自动回）",
                           f"from_id={from_id}\n命中：{gate['reasons']}")
            return {"action": "manual", "bubbles": [], "gate": gate}
        # gate_auto：照常自动回，但仍响铃/打印知会本人
        deps.notify_fn(f"{kind} 命中（按配置照常自动回，仅知会）",
                       f"from_id={from_id}\n命中：{gate['reasons']}")

    ctx, her_last = deps.session.context(from_id)
    # context() 的最后一个 turn 就是 her_last；生成侧会再追加 her_last，故这里剥掉避免重复
    prior = ctx[:-1] if ctx and ctx[-1]["sender"] == "her" else ctx
    candidate = deps.generate_fn(prior, her_last) or ""
    bubbles = split_bubbles(candidate)
    if not bubbles:
        return {"action": "empty", "bubbles": []}
    if not deps.auto_mode and not deps.confirm_fn(candidate):
        return {"action": "skipped", "bubbles": []}
    return {"action": "send", "bubbles": bubbles}


def record_sent(from_id: str, bubbles: list[str], deps: Deps, ts: float | None = None) -> None:
    """发送成功后回记到会话，供后续多轮上下文。"""
    for b in bubbles:
        deps.session.add(from_id, "me", b, ts)
