"""对比入口：同一次运行里分别用自研实现与参考实现各取一次钥，定位差异。

只读微信进程内存、不写 data/、不打印任何密钥值（只打印数量与是/否）。
运行前对 vendor 文件做 import 白名单检查，发现计划外导入则拒绝运行并报出是哪个导入。
由你在管理员终端运行；我只跑合成数据单测。
"""

from __future__ import annotations

import ast
import multiprocessing
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ALLOWED_THIRD_PARTY = {"Crypto", "pymem", "yara", "pefile"}
VENDOR_FILES = ("key_v4.py", "dll_key_scan.py")


def _top(name: str) -> str:
    return name.split(".")[0]


def check_vendor_imports() -> list[tuple[str, str]]:
    """解析 vendor 两个文件的导入；返回白名单外的 [(文件, 导入)] 列表。"""
    vendor = Path(__file__).resolve().parent / "vendor" / "wca_keyref"
    allowed = set(sys.stdlib_module_names) | ALLOWED_THIRD_PARTY
    violations: list[tuple[str, str]] = []
    for fname in VENDOR_FILES:
        tree = ast.parse((vendor / fname).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod = _top(alias.name)
                    if mod not in allowed:
                        violations.append((fname, mod))
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    violations.append((fname, f"(相对导入 level={node.level})"))
                    continue
                mod = _top(node.module or "")
                if mod and mod not in allowed:
                    violations.append((fname, mod))
    return violations


def _print_self(s: dict) -> None:
    print(f"[self] DLL掩码候选数: {s['dll_candidates']}")
    print(f"[self] 盐命中: {s['salt_hits']}  A候选:{s['A_cands']} C候选:{s['C_cands']} D候选:{s['D_cands']}")
    print(f"[self] 通过数 A:{s['A_pass']} B:{s['B_pass']} C:{s['C_pass']} D:{s['D_pass']}")
    print(f"[self] 取到密钥: {'是' if s['got'] else '否'}")


def _print_ref(s: dict) -> None:
    if s.get("error"):
        print(f"[ref] 错误: {s['error']}")
    print(f"[ref] DLL掩码候选数: {s['dll_candidates']}")
    print(f"[ref] 原值尝试:{s['raw_try']} XOR尝试:{s['xor_try']}")
    print(f"[ref] 取到密钥: {'是' if s['got'] else '否'}")


def _print_dll_cmp(s_self: dict, s_ref: dict) -> None:
    import keyref
    import wx_key
    print("\n===== DLL 掩码对比 =====")
    print(f"[cmp] 自研特征: {wx_key.DLL_PATTERN_HEX}  候选数(self)={s_self['dll_candidates']}")
    print(f"[cmp] 参考特征: {keyref.DLL_PATTERN_HEX}  候选数(ref)={s_ref['dll_candidates']}")


def _verdict(s_self: dict, s_ref: dict) -> None:
    print("\n===== 差异定位 =====")
    self_got, ref_got = s_self["got"], s_ref["got"]
    same_dll = s_self["dll_candidates"] == s_ref["dll_candidates"]
    if self_got and ref_got:
        print("[=] 两者都取到 → 自研可用")
    elif ref_got and not self_got and not same_dll:
        print(f"[>] 参考取到、自研没取到，掩码候选数不同"
              f"（self={s_self['dll_candidates']} ref={s_ref['dll_candidates']}）→ 差异在 DLL 掩码提取")
    elif ref_got and not self_got and same_dll:
        print(f"[>] 参考取到、自研没取到，掩码候选数相同（{s_self['dll_candidates']}）"
              f"→ 差异在指针桩/yara 扫描，不在掩码提取")
    elif self_got and not ref_got:
        print("[<] 自研取到、参考没取到（罕见）→ 检查参考封装/依赖")
    else:
        print("[x] 两边都没取到 → 确认 4.1.0.34 版本 gap，转方案②(Frida hook)")


def _run_side(label: str, fn) -> dict | None:
    print(f"\n===== {label} =====")
    try:
        _, stats = fn()
        return stats
    except Exception as exc:  # 只报类型与位置，不打印任何值
        tb = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"[!] {label} 异常 {type(exc).__name__} at {tb.filename}:{tb.lineno}")
        return None


def main() -> int:
    violations = check_vendor_imports()
    if violations:
        print("[x] vendor 文件存在计划外导入，拒绝运行：")
        for fname, mod in violations:
            print(f"      {fname}: {mod}")
        return 2
    print("[*] vendor 导入白名单检查: 通过")

    from export_contact import _resolve_dll
    from export_paths import (
        DEFAULT_ACCOUNT, _find_contact_db, _find_message_dbs, _resolve_db_storage,
    )
    import keyref
    import wx_key

    account = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_ACCOUNT
    db_storage = _resolve_db_storage(account)
    probes = [_find_contact_db(db_storage), *_find_message_dbs(db_storage)[:1]]
    dll = _resolve_dll()

    s_self = _run_side("自研实现", lambda: wx_key.recover_with_stats(probes, dll))
    if s_self:
        _print_self(s_self)
    if keyref.YARA_IS_SHIM:
        print("[i] 未装真 yara，参考实现的内存扫描走纯 Python 替身（同一字节特征）；"
              "DLL 掩码提取与校验仍为参考原码")
    s_ref = _run_side("参考实现", lambda: keyref.recover_with_stats(wx_key.find_wechat_pid(), probes[0], dll))
    if s_ref:
        _print_ref(s_ref)

    if not s_self or not s_ref:
        print("\n[?] 有一侧异常未能完成，无法对比")
        return 1
    _print_dll_cmp(s_self, s_ref)
    if s_ref.get("error"):
        print("\n[?] 参考实现未能完成（见上方 [ref] 错误），无法定位差异；请按提示装好依赖后重跑")
        return 1
    _verdict(s_self, s_ref)
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
