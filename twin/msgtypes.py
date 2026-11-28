"""共享：消息类型→占位符映射，以及 emoji / n-gram / 可见长度等文本工具。

供 clean.py 与 stats.py 复用。emoji 识别为 Unicode 范围启发式（无额外依赖），
不保证覆盖所有 ZWJ/旗帜等组合序列。
"""

from __future__ import annotations

import re
from collections.abc import Iterator

# 二进制/非文本类型 → 占位符
PLACEHOLDERS: dict[int, str] = {
    3: "[图片]",
    34: "[语音]",
    43: "[视频]",
    47: "[表情]",
    48: "[位置]",
    50: "[通话]",
}

# type 49（App 复合消息）按 subtype 细分；subtype = raw_type >> 32（即 appmsg 的 <type>）。
# 8 = 动画表情/gif（走 appmsg 通道），与贴纸同归 [表情]；与 5(链接)/6(文件) 不同码，不会误判。
APP49_SUBTYPE: dict[int, str] = {
    57: "[引用]",
    5: "[链接]",
    8: "[表情]",
}

OTHER = "[其他]"
STICKER = "[表情]"  # type 47，表情包（与文本 emoji 区分）

ALL_PLACEHOLDERS: set[str] = set(PLACEHOLDERS.values()) | set(APP49_SUBTYPE.values()) | {OTHER}

# 语气词（借参考实现）
PARTICLES = set("哈嗯哦噢嘿唉呜啊呀吧嘛呢吗么")

# emoji 匹配：基字符 + 可选 VS16(FE0F)，整体算一个 emoji。
# 已去掉箭头段(2190–21FF)与 VS16 独立计数；FE0F 只作为基字符的呈现修饰附着，不单独成 emoji。
_EMOJI_CORE = (
    "["
    "\U0001f300-\U0001faff"
    "\U00002600-\U000027bf"
    "\U0001f1e6-\U0001f1ff"
    "\U00002b00-\U00002bff"
    "]"
)
EMOJI_RE = re.compile(_EMOJI_CORE + "️?")

# n-gram 分段分隔符：空白、⏎、常见中英标点
_SEG_SPLIT = re.compile(r"[\s　，。！？、；：,.!?;:~～…—()（）\"'“”‘’\[\]【】]+")


def placeholder_for(local_type: int, raw_type: int | None = None) -> str:
    """非文本消息的占位符。type 1（文本）不在此处理（调用方直接用原文）。"""
    lt = int(local_type or 0)
    if lt == 49:
        subtype = int(raw_type or 0) >> 32
        return APP49_SUBTYPE.get(subtype, OTHER)
    return PLACEHOLDERS.get(lt, OTHER)


def is_placeholder(text: str) -> bool:
    return (text or "").strip() in ALL_PLACEHOLDERS


def find_emoji(text: str) -> list[str]:
    # 剥掉 VS16，使 "✔️" 与 "✔" 归并为同一 emoji 计数。
    return [m.replace("️", "") for m in EMOJI_RE.findall(text or "")]


def has_emoji(text: str) -> bool:
    return bool(EMOJI_RE.search(text or ""))


def visible_len(text: str) -> int:
    """可见字符数：每个 emoji 记 1，不含 ' ⏎ ' 气泡分隔符。"""
    t = (text or "").replace(" ⏎ ", "")
    emojis = EMOJI_RE.findall(t)
    without = EMOJI_RE.sub("", t)
    return len(without) + len(emojis)


def _has_cjk(s: str) -> bool:
    return any("一" <= c <= "鿿" for c in s)


def char_ngrams(text: str, n_lo: int = 2, n_hi: int = 4) -> Iterator[str]:
    """按分隔符切段后取 n_lo..n_hi 字符滑窗；剥除 emoji/占位符，只保留含中文的片段。"""
    t = EMOJI_RE.sub(" ", text or "")
    for ph in ALL_PLACEHOLDERS:
        t = t.replace(ph, " ")
    for seg in _SEG_SPLIT.split(t):
        seg = seg.strip()
        if not seg:
            continue
        for n in range(n_lo, n_hi + 1):
            for i in range(len(seg) - n + 1):
                gram = seg[i : i + n]
                if _has_cjk(gram):  # 只保留含中文的 n-gram，过滤纯 ASCII/拼音碎片
                    yield gram
