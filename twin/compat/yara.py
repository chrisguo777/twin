"""纯 Python 的最小 `yara` 替身，仅实现 vendor/key_v4.py 用到的子集。

背景：CPython 3.14 无 yara-python 预编译 wheel，本机又无 C++ 编译环境，无法装真 yara。
key_v4 只用到：
    rules = yara.compile(source=<rule_text>)
    matches = rules.match(data=<bytes>)
    for m in matches: m.rule; for s in m.strings: for inst in s.instances: inst.offset, inst.matched_data
本替身把规则里的十六进制特征（含 ?? 通配）解析成字节正则，忠实复现同一匹配，不改 vendor 文件。
只做字节模式匹配，不实现 YARA 的其它语法（条件默认视为 "all of them"）。
"""

from __future__ import annotations

import re

__version__ = "shim-0"


def _hex_to_regex(hexblob: str) -> "re.Pattern[bytes]":
    parts: list[bytes] = []
    for token in hexblob.split():
        if token == "??":
            parts.append(b".")
        else:
            parts.append(re.escape(bytes([int(token, 16)])))
    return re.compile(b"".join(parts), re.DOTALL)


def _parse(source: str) -> list[tuple[str, list["re.Pattern[bytes]"]]]:
    name_match = re.search(r"rule\s+(\w+)", source or "")
    name = name_match.group(1) if name_match else "rule0"
    patterns = [
        _hex_to_regex(block)
        for block in re.findall(r"=\s*\{([0-9A-Fa-f?\s]+)\}", source or "")
    ]
    return [(name, patterns)] if patterns else []


class _Instance:
    __slots__ = ("offset", "matched_data")

    def __init__(self, offset: int, matched_data: bytes):
        self.offset = offset
        self.matched_data = matched_data


class _StringMatch:
    __slots__ = ("instances",)

    def __init__(self, instances: list[_Instance]):
        self.instances = instances


class _Match:
    __slots__ = ("rule", "strings")

    def __init__(self, rule: str, strings: list[_StringMatch]):
        self.rule = rule
        self.strings = strings


class _Rules:
    def __init__(self, source: str):
        self._rules = _parse(source)

    def match(self, data: bytes | None = None, **_kw) -> list[_Match]:
        if not data:
            return []
        out: list[_Match] = []
        for name, patterns in self._rules:
            string_matches: list[_StringMatch] = []
            for pat in patterns:
                insts = [_Instance(m.start(), m.group()) for m in pat.finditer(data)]
                if insts:
                    string_matches.append(_StringMatch(insts))
            # 条件默认 "all of them"：所有特征都要命中。
            if patterns and len(string_matches) == len(patterns):
                out.append(_Match(name, string_matches))
        return out


def compile(source: str | None = None, **_kw) -> _Rules:  # noqa: A001 - 对齐 yara API
    return _Rules(source or "")
