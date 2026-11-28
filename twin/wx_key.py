"""从运行中的微信进程内存恢复数据库口令（32 字节）。

硬性约束：口令只以 bytes 形式留在进程内存里——绝不打印、绝不写文件、绝不写日志、
绝不作为命令行参数。本模块对外只返回 `bytes`，调用方须同样谨慎处理。

仅支持 Windows + 微信 4.x。算法见 docs/wechat_db_notes.md。
内存扫描（指针桩 / 原始密钥串）在 wx_scan.py。
"""

from __future__ import annotations

import hmac
import os
import re
import struct
from pathlib import Path

from Crypto.Hash import SHA512
from Crypto.Protocol.KDF import PBKDF2

from wx_scan import scan_all

PAGE_SIZE = 4096
SALT_SIZE = 16
KEY_SIZE = 32
IV_SIZE = 16
HMAC_SIZE = 64
RESERVE = IV_SIZE + HMAC_SIZE  # 80，已是 16 的倍数
ROUND_COUNT = 256000

WECHAT_PROCESS_NAMES = ("Weixin.exe",)
# 自研 DLL 掩码特征（整文件扫描）：连续 4 条 48 BA <imm64> 后接 48 85 C0。
DLL_PATTERN_HEX = "48BA<8>·(3-8)·×4 → 4885C0 (整文件扫描)"
# DLL 掩码特征：连续 4 条 `48 BA imm64` 后接 `48 85 C0`。
_DLL_PATTERN = re.compile(
    b"\x48\xBA(.{8}).{3,8}?\x48\xBA(.{8}).{3,8}?"
    b"\x48\xBA(.{8}).{3,8}?\x48\xBA(.{8}).{3,8}?\x48\x85\xC0",
    re.DOTALL,
)


def _require_windows() -> None:
    if os.name != "nt":
        raise RuntimeError("内存取密钥仅支持 Windows")


def find_wechat_pid() -> int:
    """返回运行中的微信进程 PID；找不到则抛错。"""
    _require_windows()
    try:
        import pymem
    except ImportError as exc:
        raise RuntimeError("缺少 pymem 依赖") from exc
    for name in WECHAT_PROCESS_NAMES:
        try:
            return int(pymem.Pymem(name).process_id)
        except Exception:
            continue
    raise RuntimeError("未找到运行中的微信进程，请确认微信已登录")


def find_wechat_dll_in_process() -> Path | None:
    """从运行中的微信进程已加载模块里取 Weixin.dll 的真实路径（最可靠）。"""
    _require_windows()
    try:
        import pymem
    except ImportError:
        return None
    for name in WECHAT_PROCESS_NAMES:
        try:
            pm = pymem.Pymem(name)
        except Exception:
            continue
        try:
            for module in pm.list_modules():
                fn = module.filename
                if isinstance(fn, bytes):
                    fn = fn.decode("utf-8", "ignore")
                if fn and Path(fn).name.lower() == "weixin.dll":
                    return Path(fn)
        except Exception:
            continue
    return None


def _scan_dll_xor_keys(dll_path: Path) -> list[bytes]:
    """从 Weixin.dll 文件里提取 32 字节内部掩码候选（4.1+ 用）。"""
    if not dll_path or not dll_path.is_file():
        return []
    data = dll_path.read_bytes()
    out: list[bytes] = []
    seen: set[bytes] = set()
    for m in _DLL_PATTERN.finditer(data):
        key = m.group(1) + m.group(2) + m.group(3) + m.group(4)
        if len(key) == KEY_SIZE and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _page1_hmac(mac_key: bytes, page1: bytes) -> bytes:
    mac = hmac.new(mac_key, page1[SALT_SIZE : PAGE_SIZE - RESERVE + IV_SIZE], SHA512)
    mac.update(struct.pack("<I", 1))
    return mac.digest()


def _stored_hmac(page1: bytes) -> bytes:
    start = PAGE_SIZE - RESERVE + IV_SIZE
    return page1[start : start + HMAC_SIZE]


def _verify(passphrase: bytes, page1: bytes) -> bool:
    """口令形态校验：passphrase 经 256000 轮派生 enc_key，再 2 轮派生 mac_key。"""
    if len(page1) < PAGE_SIZE or len(passphrase) != KEY_SIZE:
        return False
    salt = page1[:SALT_SIZE]
    mac_salt = bytes(b ^ 0x3A for b in salt)
    enc_key = PBKDF2(passphrase, salt, dkLen=KEY_SIZE, count=ROUND_COUNT, hmac_hash_module=SHA512)
    mac_key = PBKDF2(enc_key, mac_salt, dkLen=KEY_SIZE, count=2, hmac_hash_module=SHA512)
    return hmac.compare_digest(_page1_hmac(mac_key, page1), _stored_hmac(page1))


def _verify_raw_enc_key(enc_key: bytes, page1: bytes) -> bool:
    """原始 enc_key 形态校验：enc_key 直接用，mac_key 仅 2 轮派生（不做 256000 轮）。"""
    if len(page1) < PAGE_SIZE or len(enc_key) != KEY_SIZE:
        return False
    salt = page1[:SALT_SIZE]
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key = PBKDF2(enc_key, mac_salt, dkLen=KEY_SIZE, count=2, hmac_hash_module=SHA512)
    return hmac.compare_digest(_page1_hmac(mac_key, page1), _stored_hmac(page1))


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def _load_probe_pages(probe_db_paths: list[str | Path]) -> list[tuple[str, bytes]]:
    pages: list[tuple[str, bytes]] = []
    for p in probe_db_paths:
        probe = Path(p)
        with open(probe, "rb") as f:
            page1 = f.read(PAGE_SIZE)
        if len(page1) < PAGE_SIZE:
            continue
        looks_enc = not page1.startswith(b"SQLite format 3\x00")
        print(f"[*] 探测库: {probe.name}  大小(字节): {probe.stat().st_size}  "
              f"页1像加密库: {'是' if looks_enc else '否'}")
        pages.append((probe.name, page1))
    if not pages:
        raise RuntimeError("没有可用的探测库")
    return pages


def _raw_cover(enc_key: bytes, pages: list[tuple[str, bytes]]) -> int:
    """该 enc_key 能通过原始形态校验的探测库数量（全通过=全局 raw key）。"""
    return sum(1 for _, page1 in pages if _verify_raw_enc_key(enc_key, page1))


def recover_with_stats(
    probe_db_paths: str | Path | list[str | Path], dll_path: str | Path | None = None
) -> tuple[bytes | None, dict]:
    """自研取钥。返回 (key|None, stats)；不抛异常、不打印任何密钥值。

    stats 字段：salt_hits / A_cands / C_cands / D_cands / dll_candidates /
    A_pass / B_pass / C_pass / D_pass / cover / probes / got。
    """
    _require_windows()
    if isinstance(probe_db_paths, (str, Path)):
        probe_db_paths = [probe_db_paths]
    pages = _load_probe_pages(probe_db_paths)
    salts = [page1[:SALT_SIZE] for _, page1 in pages]

    pid = find_wechat_pid()
    scan = scan_all(pid, salts)
    stub, rawstr, adjacent = scan["stub"], scan["rawstr"], scan["adjacent"]
    dll_keys = _scan_dll_xor_keys(Path(dll_path)) if dll_path else []

    best_raw: bytes | None = None
    best_cover = 0
    c_pass = d_pass = 0
    for enc_key in rawstr:  # 来源 C：原始形态，便宜 2 轮。
        cover = _raw_cover(enc_key, pages)
        if cover:
            c_pass += 1
            if cover > best_cover:
                best_cover, best_raw = cover, enc_key
    for cand in adjacent:  # 来源 D：盐邻近窗口，原值 + DLL 掩码 XOR。
        for variant in (cand, *[_xor(cand, dk) for dk in dll_keys]):
            cover = _raw_cover(variant, pages)
            if cover:
                d_pass += 1
                if cover > best_cover:
                    best_cover, best_raw = cover, variant

    first_page = pages[0][1]  # 来源 A/B：口令形态，口令全局，只需对首个探测库校验。
    a_pass = b_pass = 0
    passphrase_found: bytes | None = None
    for cand in stub:
        if _verify(cand, first_page):
            a_pass += 1
            passphrase_found = passphrase_found or cand
        for dk in dll_keys:
            pp = _xor(cand, dk)
            if _verify(pp, first_page):
                b_pass += 1
                passphrase_found = passphrase_found or pp

    n = len(pages)
    key: bytes | None = None
    if best_raw is not None and best_cover == n:
        key = best_raw
    elif passphrase_found is not None:
        key = passphrase_found
    elif best_raw is not None:
        key = best_raw
    stats = {
        "salt_hits": scan["salt_hits"], "A_cands": len(stub), "C_cands": len(rawstr),
        "D_cands": len(adjacent), "dll_candidates": len(dll_keys),
        "A_pass": a_pass, "B_pass": b_pass, "C_pass": c_pass, "D_pass": d_pass,
        "cover": best_cover, "probes": n, "got": key is not None,
    }
    return key, stats


def recover_db_key(
    probe_db_paths: str | Path | list[str | Path], dll_path: str | Path | None = None
) -> bytes:
    """导出入口用：取钥并打印诊断；失败抛错。密钥只以 bytes 返回。"""
    key, s = recover_with_stats(probe_db_paths, dll_path)
    print(f"[*] 盐命中位置数: {s['salt_hits']}")
    print(f"[*] 来源A 指针桩候选数: {s['A_cands']}")
    print(f"[*] 来源C 盐匹配 x'...' 命中数: {s['C_cands']}")
    print(f"[*] 来源D 盐邻近过滤后候选数: {s['D_cands']}")
    print(f"[*] DLL 掩码候选数: {s['dll_candidates']}")
    print(f"[*] 来源A 通过数: {s['A_pass']}")
    print(f"[*] 来源B 通过数: {s['B_pass']}")
    print(f"[*] 来源C 通过数: {s['C_pass']}")
    print(f"[*] 来源D 通过数: {s['D_pass']}")
    if key is None:
        raise RuntimeError("候选均未通过校验，取密钥失败")
    if s["cover"] and s["cover"] < s["probes"]:
        print(f"[!] 仅恢复到部分覆盖密钥（{s['cover']}/{s['probes']} 探测库通过，值不显示）")
    else:
        print("[+] 已恢复数据库密钥（值不显示）")
    return key
