"""校验 wx_key._verify / _verify_raw_enc_key 的正确性。

全部使用随机合成的数据页，不触碰任何真实聊天数据或真实密钥。
构造一页“页 1”，其 HMAC 按参考实现（WeChatDataAnalysis / 原 wx_key key_v4.is_ok）生成，
确认正确密钥判对、错误密钥判错。
"""

import hmac
import os
import struct
import sys
from pathlib import Path

from Crypto.Hash import SHA512
from Crypto.Protocol.KDF import PBKDF2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "twin"))

from wx_key import (  # noqa: E402
    HMAC_SIZE,
    IV_SIZE,
    KEY_SIZE,
    PAGE_SIZE,
    RESERVE,
    ROUND_COUNT,
    SALT_SIZE,
    _verify,
    _verify_raw_enc_key,
)


def _build_page1(mac_key: bytes) -> bytes:
    """按参考实现生成一页 page1：盐 + 随机体/IV + 正确的页 HMAC。"""
    page = bytearray(os.urandom(PAGE_SIZE))
    hmac_start = PAGE_SIZE - RESERVE + IV_SIZE
    mac = hmac.new(mac_key, bytes(page[SALT_SIZE:hmac_start]), SHA512)
    mac.update(struct.pack("<I", 1))
    page[hmac_start : hmac_start + HMAC_SIZE] = mac.digest()
    return bytes(page)


def _mac_key_from(enc_key: bytes, salt: bytes) -> bytes:
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return PBKDF2(enc_key, mac_salt, dkLen=KEY_SIZE, count=2, hmac_hash_module=SHA512)


def test_verify_passphrase_form():
    """口令形态：passphrase -> 256000 轮 -> enc_key -> 2 轮 -> mac_key。"""
    passphrase = os.urandom(KEY_SIZE)
    salt = os.urandom(SALT_SIZE)
    enc_key = PBKDF2(passphrase, salt, dkLen=KEY_SIZE, count=ROUND_COUNT, hmac_hash_module=SHA512)
    page1 = salt + _build_page1(_mac_key_from(enc_key, salt))[SALT_SIZE:]

    assert _verify(passphrase, page1) is True
    assert _verify(os.urandom(KEY_SIZE), page1) is False


def test_verify_raw_enc_key_form():
    """原始 enc_key 形态：enc_key 直接用，mac_key 仅 2 轮。"""
    salt = os.urandom(SALT_SIZE)
    enc_key = os.urandom(KEY_SIZE)
    page1 = salt + _build_page1(_mac_key_from(enc_key, salt))[SALT_SIZE:]

    assert _verify_raw_enc_key(enc_key, page1) is True
    assert _verify_raw_enc_key(os.urandom(KEY_SIZE), page1) is False


def test_passphrase_not_accepted_as_raw():
    """同一密钥两种形态互不混淆（防止把口令当成 enc_key 误判）。"""
    salt = os.urandom(SALT_SIZE)
    enc_key = os.urandom(KEY_SIZE)
    page1 = salt + _build_page1(_mac_key_from(enc_key, salt))[SALT_SIZE:]

    assert _verify_raw_enc_key(enc_key, page1) is True
    assert _verify(enc_key, page1) is False


if __name__ == "__main__":
    test_verify_passphrase_form()
    test_verify_raw_enc_key_form()
    test_passphrase_not_accepted_as_raw()
    print("all verify tests passed")
