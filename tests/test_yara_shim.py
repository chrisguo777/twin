"""验证纯 Python yara 替身能复现 key_v4 用的那条规则（合成数据，无真实数据/密钥）。"""

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin" / "compat"))

import yara  # noqa: E402  resolves to the shim

RULE = r"""
rule GetKeyAddrStub
{
    strings:
        $a = { ?? ?? ?? ?? ?? ?? 00 00 00 00 00 00 00 00 00 00 20 00 00 00 00 00 00 00 2f 00 00 00 00 00 00 00 }
    condition:
        all of them
}
"""


def _make_stub(pointer: int) -> bytes:
    ptr8 = struct.pack("<Q", pointer)  # 高 2 字节须为 0，落在规则的前 6 通配 + 2 零里
    assert ptr8[6] == 0 and ptr8[7] == 0
    return ptr8 + b"\x00" * 8 + struct.pack("<Q", 0x20) + struct.pack("<Q", 0x2F)


def test_shim_matches_stub_and_offset():
    pointer = 0x00007FF6ABCD1234
    stub = _make_stub(pointer)
    assert len(stub) == 32
    data = b"\x11" * 50 + stub + b"\x22" * 50

    rules = yara.compile(source=RULE)
    matches = rules.match(data=data)
    assert len(matches) == 1
    m = matches[0]
    assert m.rule == "GetKeyAddrStub"
    inst = m.strings[0].instances[0]
    assert inst.offset == 50
    assert inst.matched_data == stub
    # 复现 key_v4.read_num(memory, offset, 8) 的指针解析
    assert struct.unpack_from("<Q", data, inst.offset)[0] == pointer


def test_shim_no_false_match():
    rules = yara.compile(source=RULE)
    assert rules.match(data=b"\x11" * 400) == []
    assert rules.match(data=b"") == []


if __name__ == "__main__":
    test_shim_matches_stub_and_offset()
    test_shim_no_false_match()
    print("yara shim tests passed")
