"""入口：恢复口令 -> 解密联系人库/消息库 -> 按备注找联系人 -> 导出全部私聊到 JSON。

用法：
    uv run python twin/export_contact.py [账号 db_storage 目录]

硬性约束：
- 口令只在进程内存中，不打印/不写文件/不作为命令行参数。
- 只解密联系人库与消息库，解密到临时目录；无论成功失败都在 finally 删除临时目录。
- 终端只输出统计；异常只输出异常类型与出错位置（文件:行），不输出任何数据值。
- 输出唯一文件：data/raw/linlinbao.json，字段 ts / sender / local_type / content。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

from export_collect import _collect, _lookup_username, _print_stats
from export_paths import (
    DEFAULT_ACCOUNT, OUTPUT_PATH, _find_contact_db, _find_message_dbs,
    _my_wxid_forms, _resolve_db_storage,
)
from keyref import recover_db_key  # 主取钥路径：参考实现（经 yara 替身）
from wx_decrypt import decrypt_db
from wx_key import find_wechat_dll_in_process  # 自研扫描保留但不作主路径
from wx_locate import find_weixin_dll


def _resolve_dll() -> Path | None:
    """优先用运行中进程已加载的 Weixin.dll；取不到再走文件系统搜索。并打印诊断。"""
    dll = find_wechat_dll_in_process()
    if dll:
        print("[*] Weixin.dll 来源: 进程模块")
        print("[*] 是否找到 Weixin.dll: 是")
        print(f"[*] 使用的 DLL: {dll}")
        return dll
    dll, searched = find_weixin_dll()
    print("[*] Weixin.dll 来源: 文件系统搜索")
    print(f"[*] 是否找到 Weixin.dll: {'是' if dll else '否'}")
    print("[*] 搜索的目录:")
    for path in searched:
        print(f"      {path}")
    if dll:
        print(f"[*] 使用的 DLL: {dll}")
    return dll


def _decrypt_many(srcs: list[Path], passphrase: bytes, out_dir: Path) -> list[Path]:
    out: list[Path] = []
    for i, src in enumerate(srcs):
        dst = out_dir / f"dec_{i}_{src.name}"
        decrypt_db(src, passphrase, dst)
        out.append(dst)
    return out


def main() -> int:
    account_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_ACCOUNT
    my_forms = _my_wxid_forms(account_dir)
    db_storage = _resolve_db_storage(account_dir)
    contact_src = _find_contact_db(db_storage)
    message_srcs = _find_message_dbs(db_storage)

    passphrase = recover_db_key([contact_src, *message_srcs[:1]], _resolve_dll())
    tmp_dir = Path(tempfile.mkdtemp(prefix="twin_dec_"))
    try:
        contact_dec = _decrypt_many([contact_src], passphrase, tmp_dir)[0]
        message_decs = _decrypt_many(message_srcs, passphrase, tmp_dir)
        del passphrase  # 口令使用完毕，尽快从本地变量移除
        username = _lookup_username(contact_dec)
        records, used_form = _collect(message_decs, username, my_forms)
        OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False)
        _print_stats(records)
        print(f"[*] 我方 wxid 采用形式: {used_form}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:
        tb = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"[!] {type(exc).__name__} at {tb.filename}:{tb.lineno}")
        raise SystemExit(1)
