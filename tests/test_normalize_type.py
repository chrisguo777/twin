"""验证 local_type 位域拆分（合成数据，无真实数据）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

from export_collect import _normalize_type  # noqa: E402


def test_small_types_unchanged():
    for t in (1, 3, 34, 43, 47, 48, 50):
        assert _normalize_type(t) == t


def test_packed_types_decode_to_low32():
    assert _normalize_type(49 + (5 << 32)) == 49          # 21474836529
    assert _normalize_type(49 + (57 << 32)) == 49         # 244813135921
    assert _normalize_type(49 + (2000 << 32)) == 49       # 8589934592049
    assert _normalize_type(1 + (33 << 32)) == 1


def test_zero_and_none_like():
    assert _normalize_type(0) == 0
    assert _normalize_type(None) == 0


if __name__ == "__main__":
    test_small_types_unchanged()
    test_packed_types_decode_to_low32()
    test_zero_and_none_like()
    print("normalize_type tests passed")
