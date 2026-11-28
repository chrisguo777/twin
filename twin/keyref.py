"""参考实现（vendored）取钥适配层。

把 vendor/wca_keyref 的 key_v4 / dll_key_scan 封装成统一接口：
    recover_with_stats(pid, probe_db, dll_path) -> (key|None, stats)
只在内存里处理密钥、只返回 bytes，绝不打印/落盘密钥值。
"""

from __future__ import annotations

import sys
from pathlib import Path

import importlib.util  # noqa: E402

_HERE = Path(__file__).resolve().parent
_VENDOR = _HERE / "vendor" / "wca_keyref"
_COMPAT = _HERE / "compat"

# 本机未装真 yara（CPython 3.14 无 wheel）时，用纯 Python 替身顶替，供 vendor/key_v4 导入。
YARA_IS_SHIM = importlib.util.find_spec("yara") is None
if YARA_IS_SHIM and str(_COMPAT) not in sys.path:
    sys.path.insert(0, str(_COMPAT))
if str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

import key_v4  # noqa: E402  vendored
import dll_key_scan  # noqa: E402  vendored

KEY_SIZE = 32
# 参考实现 DLL 掩码特征（仅代码段、^ 锚定）：连续 4 条 48 BA <imm64> 后接 48 85 C0。
DLL_PATTERN_HEX = "48BA<8>·(3-8)·×4 → 4885C0 (PE代码段, ^锚定)"
# 真 yara 由 shim 顶替，故只有 pefile 缺失才算硬缺依赖。
_RUNTIME_DEPS = ("pefile",)


def missing_deps() -> list[str]:
    """返回参考实现缺少、导致无法运行的依赖名（yara 已由纯 Python 替身覆盖）。"""
    return [m for m in _RUNTIME_DEPS if importlib.util.find_spec(m) is None]


def _dll_keys(dll_path) -> list[bytes]:
    out: list[bytes] = []
    for item in dll_key_scan.extract_xor_keys_from_dll(dll_path):
        hx = str(item.get("key_hex") or "").strip()
        try:
            b = bytes.fromhex(hx)
        except ValueError:
            continue
        if len(b) == KEY_SIZE and b not in out:
            out.append(b)
    return out


def _try(pid: int, probe_db, internal: bytes | None) -> bytes | None:
    """调参考 recover_key 取一次；返回最终口令 bytes（raw XOR internal），失败返回 None。"""
    key_v4.finish_flag = False  # 复位全局停止标志，否则二次调用会被短路
    raw_hex = key_v4.recover_key(pid, str(probe_db), internal)
    if not raw_hex:
        return None
    raw = bytes.fromhex(raw_hex)
    return key_v4.xor_raw_key(raw, internal) if internal else raw


def recover_with_stats(pid: int, probe_db, dll_path=None) -> tuple[bytes | None, dict]:
    """用参考实现取钥。返回 (key|None, stats)。

    stats: dll_candidates/raw_try/xor_try/got/error。依赖缺失或内部异常时不抛出，
    改为写入 stats['error']（异常类型 + message），让对比流程继续到结论。
    """
    stats = {"dll_candidates": 0, "raw_try": 0, "xor_try": 0, "got": False, "error": None}
    missing = missing_deps()
    if missing:
        stats["error"] = "缺少依赖: " + ", ".join(missing) + "（请 uv add yara-python pefile）"
        return None, stats

    dll_keys: list[bytes] = []
    if dll_path:
        try:
            dll_keys = _dll_keys(dll_path)
        except Exception as exc:  # DLL 掩码失败不致命：仍可试原值路径
            stats["error"] = f"DLL掩码提取失败 {type(exc).__name__}: {exc}"
    stats["dll_candidates"] = len(dll_keys)

    try:
        stats["raw_try"] = 1
        key = _try(pid, probe_db, None)
        if key is None:
            for dk in dll_keys:
                stats["xor_try"] += 1
                key = _try(pid, probe_db, dk)
                if key is not None:
                    break
    except Exception as exc:
        stats["error"] = f"{stats['error'] + '; ' if stats['error'] else ''}取钥异常 {type(exc).__name__}: {exc}"
        key = None
    stats["got"] = key is not None
    return key, stats


def recover_db_key(probe_db_paths, dll_path=None) -> bytes:
    """导出主入口：用参考实现取钥并打印诊断（不含密钥值）；失败抛错，成功只返回 bytes。"""
    import wx_key  # 复用进程定位；函数内导入避免循环依赖

    if isinstance(probe_db_paths, (str, Path)):
        probe_db_paths = [probe_db_paths]
    probes = [Path(p) for p in probe_db_paths]
    if not probes:
        raise RuntimeError("未提供探测库")

    pid = wx_key.find_wechat_pid()
    key, stats = recover_with_stats(pid, probes[0], dll_path)
    if stats.get("error"):
        print(f"[!] 取钥错误: {stats['error']}")
    print(f"[*] DLL掩码候选数: {stats['dll_candidates']}  "
          f"原值尝试:{stats['raw_try']}  XOR尝试:{stats['xor_try']}")
    if key is None:
        raise RuntimeError("参考实现取钥失败")
    print("[+] 已恢复数据库密钥（值不显示）")
    return key
