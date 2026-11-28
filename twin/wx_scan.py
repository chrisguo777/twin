"""Windows 进程内存扫描：定位微信 4.x 数据库密钥的候选来源（一次区域遍历完成）。

只做内存读取与模式匹配，不做校验，不打印/不返回任何密钥明文。
候选来源：
  A 指针桩：定位指向 32 字节候选口令的指针并读出候选；
  C 原始密钥串：x'<64hex><32hex>'，末 16 字节须等于探测库盐，前 32 字节为 enc_key；
  D 盐邻近二进制：找到探测库盐的 16 字节二进制，在其前后各 1024 字节内按 8 字节对齐取 32 字节窗口。
"""

from __future__ import annotations

import ctypes
import os
import re
import struct

KEY_SIZE = 32
SALT_SIZE = 16
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
MEM_MAPPED = 0x40000
PAGE_GUARD = 0x100
PAGE_NOACCESS = 0x01
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400

# 指针桩锚点：10 个 0 + u64(32) + u64(47)；其前 8 字节为指向口令的指针。
_STUB_ANCHOR = b"\x00" * 10 + struct.pack("<Q", 0x20) + struct.pack("<Q", 0x2F)
# SQLCipher 原始密钥串：x'<64位key十六进制><32位salt十六进制>'
_RAWKEY_PATTERN = re.compile(rb"x'([0-9a-fA-F]{64})([0-9a-fA-F]{32})'")
_CHUNK = 4 * 1024 * 1024
_NEAR = 1024  # 盐命中点前后各取的字节数


class _MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", ctypes.c_ulong),
        ("RegionSize", ctypes.c_size_t),
        ("State", ctypes.c_ulong),
        ("Protect", ctypes.c_ulong),
        ("Type", ctypes.c_ulong),
    ]


def _require_windows() -> None:
    if os.name != "nt":
        raise RuntimeError("内存取密钥仅支持 Windows")


def _open(pid: int):
    handle = ctypes.windll.kernel32.OpenProcess(
        PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid
    )
    if not handle:
        raise RuntimeError("无法打开微信进程（可能需要管理员权限）")
    return handle


def _read(handle, address: int, size: int) -> bytes:
    if address < 0 or size <= 0:
        return b""
    buf = ctypes.create_string_buffer(size)
    read = ctypes.c_size_t(0)
    ok = ctypes.windll.kernel32.ReadProcessMemory(
        handle, ctypes.c_void_p(address), buf, size, ctypes.byref(read)
    )
    if not ok:
        return b""
    return buf.raw[: read.value]


def _iter_regions(handle):
    k = ctypes.windll.kernel32
    mbi = _MEMORY_BASIC_INFORMATION()
    address = 0
    max_addr = 0x7FFFFFFF0000
    while address < max_addr:
        if not k.VirtualQueryEx(
            handle, ctypes.c_void_p(address), ctypes.byref(mbi), ctypes.sizeof(mbi)
        ):
            break
        size = int(mbi.RegionSize)
        if size <= 0:
            break
        usable = (
            mbi.State == MEM_COMMIT
            and mbi.Type in (MEM_PRIVATE, MEM_MAPPED)
            and not (mbi.Protect & PAGE_GUARD)
            and mbi.Protect not in (0, PAGE_NOACCESS)
        )
        if usable:
            yield int(mbi.BaseAddress or address), size
        address += size


def _is_plausible(window: bytes) -> bool:
    """排除含大量 0x00 的、不同字节数少于 20 的窗口。"""
    if len(window) != KEY_SIZE:
        return False
    if window.count(0) > 8:
        return False
    return len(set(window)) >= 20


def _aligned_windows(buf: bytes, start_addr: int):
    first = (-start_addr) % 8
    for o in range(first, len(buf) - KEY_SIZE + 1, 8):
        yield buf[o : o + KEY_SIZE]


def _collect_stub(handle, block: bytes, out: list, seen: set) -> None:
    pos = 0
    while True:
        i = block.find(_STUB_ANCHOR, pos)
        if i == -1:
            break
        pos = i + 1
        if i < 6:
            continue
        ptr = struct.unpack_from("<Q", block, i - 6)[0]
        if not ptr:
            continue
        cand = _read(handle, ptr, KEY_SIZE)
        if len(cand) == KEY_SIZE and len(set(cand)) >= 8 and cand not in seen:
            seen.add(cand)
            out.append(cand)


def _collect_rawstr(block: bytes, salts: set, out: list, seen: set) -> None:
    for m in _RAWKEY_PATTERN.finditer(block):
        try:
            cand_salt = bytes.fromhex(m.group(2).decode("ascii"))
            enc_key = bytes.fromhex(m.group(1).decode("ascii"))
        except ValueError:
            continue
        if cand_salt in salts and enc_key not in seen:
            seen.add(enc_key)
            out.append(enc_key)


def scan_all(pid: int, salts: list[bytes]) -> dict:
    """一次遍历返回 {stub, rawstr, adjacent, salt_hits, regions}；用完关闭句柄。"""
    _require_windows()
    salt_set = set(salts)
    handle = _open(pid)
    stub: list[bytes] = []
    stub_seen: set[bytes] = set()
    rawstr: list[bytes] = []
    rawstr_seen: set[bytes] = set()
    adjacent: list[bytes] = []
    adj_seen: set[bytes] = set()
    salt_hits = 0
    regions = 0
    try:
        for base, size in _iter_regions(handle):
            regions += 1
            if regions % 128 == 0:
                print(f"[*] 扫描进度(区域): {regions}")
            off = 0
            while off < size:
                real = min(_CHUNK, size - off)
                block = _read(handle, base + off, real + 128)
                if not block:
                    off += _CHUNK
                    continue
                _collect_stub(handle, block, stub, stub_seen)
                _collect_rawstr(block, salt_set, rawstr, rawstr_seen)
                for salt in salt_set:
                    pos = 0
                    while True:
                        j = block.find(salt, pos)
                        if j == -1 or j >= real:
                            break
                        pos = j + 1
                        salt_hits += 1
                        addr = base + off + j
                        near = _read(handle, max(addr - _NEAR, 0), 2 * _NEAR + SALT_SIZE)
                        for w in _aligned_windows(near, max(addr - _NEAR, 0)):
                            if _is_plausible(w) and w not in adj_seen:
                                adj_seen.add(w)
                                adjacent.append(w)
                off += _CHUNK
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    print(f"[*] 扫描进度(区域, 总): {regions}")
    return {
        "stub": stub,
        "rawstr": rawstr,
        "adjacent": adjacent,
        "salt_hits": salt_hits,
        "regions": regions,
    }
