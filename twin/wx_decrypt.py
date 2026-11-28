"""把微信 4.x 的加密 SQLCipher/WCDB 库解密成明文 SQLite 文件。

口令以 bytes 传入，仅用于派生密钥，不打印、不写日志。算法见 docs/wechat_db_notes.md。
"""

from __future__ import annotations

import hmac
import struct
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Hash import SHA512
from Crypto.Protocol.KDF import PBKDF2

PAGE_SIZE = 4096
SALT_SIZE = 16
KEY_SIZE = 32
IV_SIZE = 16
HMAC_SIZE = 64
RESERVE = IV_SIZE + HMAC_SIZE  # 80
ROUND_COUNT = 256000
SQLITE_HEADER = b"SQLite format 3\x00"


def _derive(passphrase: bytes, salt: bytes) -> tuple[bytes, bytes]:
    mac_salt = bytes(b ^ 0x3A for b in salt)
    enc_key = PBKDF2(passphrase, salt, dkLen=KEY_SIZE, count=ROUND_COUNT, hmac_hash_module=SHA512)
    mac_key = PBKDF2(enc_key, mac_salt, dkLen=KEY_SIZE, count=2, hmac_hash_module=SHA512)
    return enc_key, mac_key


def _page_hmac(mac_key: bytes, page: bytes, page_num: int) -> bytes:
    offset = SALT_SIZE if page_num == 1 else 0
    mac = hmac.new(mac_key, page[offset : PAGE_SIZE - RESERVE + IV_SIZE], SHA512)
    mac.update(struct.pack("<I", page_num))
    return mac.digest()


def _resolve_keys(passphrase: bytes, page1: bytes) -> tuple[bytes, bytes]:
    """判定口令是“原始 enc_key”还是“需 256000 轮派生的口令”，返回 (enc_key, mac_key)。"""
    salt = page1[:SALT_SIZE]
    stored = page1[PAGE_SIZE - HMAC_SIZE : PAGE_SIZE]
    # 形态 A：passphrase 直接当 enc_key，mac 用 2 轮派生。
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key_a = PBKDF2(passphrase, mac_salt, dkLen=KEY_SIZE, count=2, hmac_hash_module=SHA512)
    if len(passphrase) == KEY_SIZE and hmac.compare_digest(
        stored, _page_hmac(mac_key_a, page1, 1)
    ):
        return passphrase, mac_key_a
    # 形态 B：passphrase 为口令，256000 轮派生 enc_key。
    enc_key, mac_key_b = _derive(passphrase, salt)
    if hmac.compare_digest(stored, _page_hmac(mac_key_b, page1, 1)):
        return enc_key, mac_key_b
    raise RuntimeError("口令无法通过页 1 校验，无法解密该库")


def _decrypt_page(enc_key: bytes, page: bytes, page_num: int) -> bytes:
    iv = page[PAGE_SIZE - RESERVE : PAGE_SIZE - RESERVE + IV_SIZE]
    offset = SALT_SIZE if page_num == 1 else 0
    body = page[offset : PAGE_SIZE - RESERVE]
    plain = AES.new(enc_key, AES.MODE_CBC, iv).decrypt(body)
    if page_num == 1:
        return SQLITE_HEADER + plain + b"\x00" * RESERVE
    return plain + b"\x00" * RESERVE


def _checksum(data: bytes, endian: str, state: tuple[int, int]) -> tuple[int, int]:
    a, b = state
    for x, y in struct.iter_unpack(endian + "II", data):
        a = (a + x + b) & 0xFFFFFFFF
        b = (b + y + a) & 0xFFFFFFFF
    return a, b


def _merge_wal(database: bytes, wal: bytes) -> bytes:
    """只合并校验通过的已提交帧，得到一致的加密快照。"""
    if not wal or len(wal) < 32 or len(database) % PAGE_SIZE:
        return database
    magic, version, wal_ps = struct.unpack(">III", wal[:12])
    if magic not in (0x377F0682, 0x377F0683) or version != 3007000 or wal_ps != PAGE_SIZE:
        return database
    endian = "<" if magic == 0x377F0682 else ">"
    state = _checksum(wal[:24], endian, (0, 0))
    if state != struct.unpack(">II", wal[24:32]):
        return database
    salt = wal[16:24]
    frame = 24 + PAGE_SIZE
    base_pages = len(database) // PAGE_SIZE
    size = base_pages
    pending: dict[int, bytes] = {}
    committed: dict[int, bytes] = {}
    for off in range(32, len(wal) - frame + 1, frame):
        header = wal[off : off + 24]
        if header[8:16] != salt:
            break
        pgno, db_size = struct.unpack(">II", header[:8])
        if pgno == 0:
            break
        page = wal[off + 24 : off + frame]
        state = _checksum(page, endian, _checksum(header[:8], endian, state))
        if state != struct.unpack(">II", header[16:24]):
            break
        pending[pgno] = page
        if db_size:
            committed.update(pending)
            pending.clear()
            committed = {n: p for n, p in committed.items() if n <= db_size}
            base_pages = min(base_pages, db_size)
            size = db_size
    if not committed:
        return database
    out = bytearray(database[: base_pages * PAGE_SIZE])
    out.extend(b"\x00" * (size * PAGE_SIZE - len(out)))
    for pgno, page in committed.items():
        out[(pgno - 1) * PAGE_SIZE : pgno * PAGE_SIZE] = page
    return bytes(out)


def decrypt_db(src_path: str | Path, passphrase: bytes, out_path: str | Path) -> None:
    """读取加密库（含 -wal 合并），解密后写出明文 SQLite 到 out_path。"""
    src = Path(src_path)
    database = src.read_bytes()
    if len(database) < PAGE_SIZE:
        raise RuntimeError("加密数据库文件过小")
    wal_file = src.with_name(src.name + "-wal")
    wal = wal_file.read_bytes() if wal_file.is_file() else b""
    database = _merge_wal(database, wal)

    page1 = database[:PAGE_SIZE]
    enc_key, mac_key = _resolve_keys(passphrase, page1)

    total = len(database) // PAGE_SIZE
    with open(out_path, "wb") as out:
        for i in range(total):
            page = database[i * PAGE_SIZE : (i + 1) * PAGE_SIZE]
            if len(page) < PAGE_SIZE:
                break
            page_num = i + 1
            # 跳过全零页（WAL 扩展出的空洞）。
            if page_num > 1 and not page.strip(b"\x00"):
                out.write(b"\x00" * PAGE_SIZE)
                continue
            out.write(_decrypt_page(enc_key, page, page_num))
