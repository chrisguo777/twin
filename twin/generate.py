"""生成分身回复：三组对照 A(检索范例) / B(随机范例) / C(无范例)。

⚠️ 数据去向：生成会把 persona + facts + 范例(我的真实回复) + 当前对话 发送到云端 LLM。
A 组范例来自本地 train 检索（test 永不入索引）；embedding 仍本地 bge-m3。
核心函数（build_messages/格式化）为纯函数，便于用 mock chat_fn 测试，不调真 API。
"""

from __future__ import annotations

import random
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PERSONA = PROJECT_ROOT / "docs" / "persona.md"
DEFAULT_FACTS = PROJECT_ROOT / "docs" / "facts.md"

OUTPUT_RULES = (
    "# 输出要求\n"
    "- 用 Paxton 的风格：短句、口语、很少 emoji、合适的称呼（宝宝/琳宝/亲爱的）。\n"
    "- 可发多条短消息，多条之间用 ' ⏎ ' 分隔；通常 1–3 条。\n"
    "- 只输出你（Paxton）接下来会发的内容本身，不要任何解释或引号。\n"
)

# KI-1 约束：范例只学语气措辞，内容针对当前这句
EXAMPLE_HEADER = (
    "# 参考范例（仅供模仿风格）\n"
    "以下是你过去的真实回复片段。**只用来模仿语气、措辞、节奏、长度、称呼**；\n"
    "**内容必须针对下面「当前对话」作答，绝不照搬范例里的事实、主语或话题（如「谁累」）。**\n"
)


def load_system_base(persona_path=DEFAULT_PERSONA, facts_path=DEFAULT_FACTS) -> str:
    persona = Path(persona_path).read_text(encoding="utf-8")
    facts = Path(facts_path).read_text(encoding="utf-8")
    return f"{persona}\n\n---\n\n{facts}\n\n---\n\n{OUTPUT_RULES}"


def format_examples(examples: list[tuple[str, str]]) -> str:
    lines = [EXAMPLE_HEADER]
    for i, (her, me) in enumerate(examples, 1):
        lines.append(f"[{i}] 她：{her}\n    你：{me}")
    return "\n".join(lines)


def _format_context(context_turns: list[dict], her_last: str) -> str:
    lines = ["# 当前对话"]
    for t in context_turns:
        who = "你" if t.get("sender") == "me" else "她"
        lines.append(f"{who}：{t.get('text', '')}")
    lines.append(f"她：{her_last}")
    lines.append("请只回复你（Paxton）接下来会发的内容。")
    return "\n".join(lines)


def build_messages(condition: str, system_base: str, examples: list[tuple[str, str]],
                   context_turns: list[dict], her_last: str) -> tuple[str, str]:
    """返回 (system, user)。condition ∈ {A, B, C}；C 无范例。"""
    system = system_base
    if condition in ("A", "B") and examples:
        system = f"{system_base}\n\n{format_examples(examples)}"
    user = _format_context(context_turns, her_last)
    return system, user


def generate_reply(condition, system_base, examples, context_turns, her_last,
                   chat_fn, provider="deepseek", model=None, temperature=0.8) -> str:
    system, user = build_messages(condition, system_base, examples, context_turns, her_last)
    return chat_fn(provider=provider, system=system, user=user, model=model, temperature=temperature)


# ---- 范例来源 ----
def retrieved_examples(retriever, encode_fn, query: str, k: int = 8) -> list[tuple[str, str]]:
    hits = retriever.retrieve(query, encode_fn, k=k)
    return [(h["her_last"], h["my_reply"]) for h in hits]


def random_examples(pool: list[tuple[str, str]], n: int, rng: random.Random) -> list[tuple[str, str]]:
    if len(pool) <= n:
        return list(pool)
    return rng.sample(pool, n)
