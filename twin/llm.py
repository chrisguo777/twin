"""云端 LLM provider 抽象（纯 stdlib urllib，无 SDK/框架）。

⚠️ 数据去向：调用任一云端 provider 都会把传入的 system/user 文本（含聊天内容）
   发送到对应厂商 API。key 从环境变量读取：
     deepseek → DEEPSEEK_API_KEY      claude → ANTHROPIC_API_KEY
     gemini   → GEMINI_API_KEY        doubao → ARK_API_KEY
provider 可切换，便于以后加候选对比。'mock' 不联网，仅测试用。
"""

from __future__ import annotations

import json
import os
import urllib.request

DEFAULT_MODELS = {
    "deepseek": "deepseek-chat",
    "claude": "claude-sonnet-4-5",
    "gemini": "gemini-2.5-flash",
    "doubao": "doubao-pro-4k",
}


def _post(url: str, headers: dict, body: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        raise RuntimeError(f"缺少环境变量 {name}")
    return v


def _deepseek(system, user, model, temperature, max_tokens) -> str:
    data = _post(
        "https://api.deepseek.com/chat/completions",
        {"Authorization": f"Bearer {_env('DEEPSEEK_API_KEY')}"},
        {"model": model, "temperature": temperature, "max_tokens": max_tokens,
         "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
    )
    return data["choices"][0]["message"]["content"]


def _claude(system, user, model, temperature, max_tokens) -> str:
    data = _post(
        "https://api.anthropic.com/v1/messages",
        {"x-api-key": _env("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"},
        {"model": model, "max_tokens": max_tokens, "temperature": temperature,
         "system": system, "messages": [{"role": "user", "content": user}]},
    )
    return "".join(b.get("text", "") for b in data.get("content", []))


def _gemini(system, user, model, temperature, max_tokens) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={_env('GEMINI_API_KEY')}"
    data = _post(url, {}, {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
    })
    return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])


def _doubao(system, user, model, temperature, max_tokens) -> str:
    data = _post(
        "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
        {"Authorization": f"Bearer {_env('ARK_API_KEY')}"},
        {"model": model, "temperature": temperature, "max_tokens": max_tokens,
         "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
    )
    return data["choices"][0]["message"]["content"]


_PROVIDERS = {"deepseek": _deepseek, "claude": _claude, "gemini": _gemini, "doubao": _doubao}


def chat(provider: str, system: str, user: str, *, model: str | None = None,
         temperature: float = 0.8, max_tokens: int = 512) -> str:
    """统一入口。provider 见 _PROVIDERS；model 不传则用 DEFAULT_MODELS。"""
    if provider == "mock":
        return f"[mock:{len(system)}:{user[:20]}]"
    if provider not in _PROVIDERS:
        raise ValueError(f"未知 provider: {provider}")
    model = model or DEFAULT_MODELS[provider]
    return _PROVIDERS[provider](system, user, model, temperature, max_tokens).strip()
