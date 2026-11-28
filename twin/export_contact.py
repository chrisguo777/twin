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

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import traceback
from pathlib import Path

try:
    import zstandard as zstd
except ImportError:
    zstd = None

from keyref import recover_db_key  # 主取钥路径：参考实现（经 yara 替身）
from wx_decrypt import decrypt_db
from wx_key import find_wechat_dll_in_process  # 自研扫描保留但不作主路径
from wx_locate import find_weixin_dll

TARGET_REMARK = "琳琳宝"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ACCOUNT = Path(r"C:\Users\Guoyi\xwechat_files\wxid_dk4bh4e8d5nl22_a7b6")
OUTPUT_PATH = PROJECT_ROOT / "data" / "raw" / "linlinbao.json"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
CONTACT_DB_NAMES = ("MicroMsg.db", "contact.db")


def _resolve_my_wxid(account_dir: Path) -> str:
    for part in account_dir.resolve().parts:
        if part.lower().startswith("wxid_"):
            return part
    return ""


def _my_wxid_forms(account_dir: Path) -> list[tuple[str, str]]:
    """返回候选的本人 wxid：完整名，以及末尾 4 位十六进制后缀去掉后的形式。"""
    full = _resolve_my_wxid(account_dir)
    if not full:
        return []
    forms = [("完整名", full)]
    segs = full.split("_")
    if len(segs) >= 3 and len(segs[-1]) == 4 and all(c in "0123456789abcdefABCDEF" for c in segs[-1]):
        forms.append(("去后缀", "_".join(segs[:-1])))
    return forms


def _resolve_db_storage(account_dir: Path) -> Path:
    if account_dir.name.lower() == "db_storage":
        root = account_dir
    else:
        root = account_dir / "db_storage"
    if not root.is_dir():
        raise RuntimeError("未找到 db_storage 目录")
    return root


def _find_contact_db(db_storage: Path) -> Path:
    for name in CONTACT_DB_NAMES:
        for p in (db_storage / name, db_storage / "contact" / name):
            if p.is_file():
                return p
    hits = list(db_storage.rglob("MicroMsg.db")) + list(db_storage.rglob("contact.db"))
    if not hits:
        raise RuntimeError("未找到联系人库")
    return hits[0]


def _find_message_dbs(db_storage: Path) -> list[Path]:
    found: list[Path] = []
    for pat_root, pattern in (
        (db_storage / "message", "message_*.db"),
        (db_storage, "message_*.db"),
        (db_storage, "MSG*.db"),
        (db_storage, "msg*.db"),
    ):
        if pat_root.is_dir():
            found.extend(sorted(pat_root.glob(pattern)))
    uniq: list[Path] = []
    seen: set[str] = set()
    for p in found:
        key = str(p).lower()
        if p.is_file() and key not in seen:
            seen.add(key)
            uniq.append(p)
    if not uniq:
        raise RuntimeError("未找到消息库")
    return uniq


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


def _lookup_username(contact_db: Path) -> str:
    conn = sqlite3.connect(f"file:{contact_db}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT username FROM contact WHERE remark = ?", (TARGET_REMARK,)
        ).fetchall()
    finally:
        conn.close()
    count = len(rows)
    print(f"[*] 备注匹配数: {count}")
    if count != 1:
        raise RuntimeError("备注匹配数不为 1，已停止")
    return str(rows[0][0])


def _msg_table(conn: sqlite3.Connection, username: str) -> str | None:
    md5 = hashlib.md5(username.encode("utf-8")).hexdigest().lower()
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall() if r and r[0]]
    for want in (f"msg_{md5}", f"chat_{md5}"):
        for n in names:
            if str(n).lower() == want:
                return str(n)
    for n in names:
        if md5 in str(n).lower():
            return str(n)
    return None


def _name2id_map(conn: sqlite3.Connection) -> dict[int, str]:
    try:
        return {int(r[0]): str(r[1]) for r in
                conn.execute("SELECT rowid, user_name FROM Name2Id").fetchall()}
    except sqlite3.DatabaseError:
        return {}


def _decode_text(compress_value, message_value) -> str:
    for raw in (compress_value, message_value):
        if raw is None:
            continue
        if isinstance(raw, (bytes, bytearray)):
            data = bytes(raw)
            if data.startswith(ZSTD_MAGIC) and zstd is not None:
                try:
                    return zstd.ZstdDecompressor().decompress(data).decode("utf-8", "ignore")
                except Exception:
                    continue
            try:
                return data.decode("utf-8", "ignore")
            except Exception:
                continue
        text = str(raw).strip()
        if text:
            return text
    return ""


def _normalize_type(lt: int) -> int:
    """微信 4.x 的 local_type 为位域：低 32 位是真实类型，高 32 位是 subtype/标志位。"""
    return int(lt or 0) & 0xFFFFFFFF


def _collect(
    message_dbs: list[Path], username: str, my_forms: list[tuple[str, str]]
) -> tuple[list[dict], str]:
    """遍历所有 message_*.db 分片，按 (create_time, local_id) 去重；按 (create_time, sort_seq) 排序。

    返回 (记录列表, 本人 wxid 采用的形式标签)。
    """
    form_value_to_label = {value: label for label, value in my_forms}
    matched_labels: set[str] = set()
    seen: set[tuple[int, int]] = set()
    items: list[tuple[tuple[int, int], dict]] = []
    for db in message_dbs:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            table = _msg_table(conn, username)
            if not table:
                continue
            quoted = '"' + table.replace('"', '""') + '"'
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({quoted})")}
            has_sort = "sort_seq" in cols
            id_map = _name2id_map(conn)
            sel = ("local_type, message_content, compress_content, create_time, "
                   "local_id, real_sender_id")
            if has_sort:
                sel += ", sort_seq"
            for row in conn.execute(f"SELECT {sel} FROM {quoted}"):
                lt = int(row[0] or 0)
                ts = int(row[3] or 0)
                local_id = int(row[4] or 0)
                key = (ts, local_id)
                if key in seen:
                    continue
                seen.add(key)
                order_val = int(row[6] or 0) if has_sort else local_id
                sname = id_map.get(int(row[5] or 0))
                if sname == username:
                    sender = "her"
                elif sname in form_value_to_label:
                    sender = "me"
                    matched_labels.add(form_value_to_label[sname])
                else:
                    sender = "unknown"
                real_type = _normalize_type(lt)
                content = _decode_text(row[2], row[1]) if real_type == 1 else ""
                items.append(((ts, order_val), {
                    "ts": ts, "sender": sender,
                    "local_type": real_type, "raw_type": lt, "content": content,
                }))
        finally:
            conn.close()
    items.sort(key=lambda x: x[0])
    records = [rec for _, rec in items]
    used = ("去后缀" if "去后缀" in matched_labels
            else "完整名" if "完整名" in matched_labels else "(未匹配到我方)")
    return records, used


def _print_stats(records: list[dict]) -> None:
    total = len(records)
    print(f"[*] 消息总条数: {total}")
    if not total:
        return
    ts = [r["ts"] for r in records if r["ts"]]
    if ts:
        import datetime as dt

        fmt = "%Y-%m-%d"
        print(f"[*] 最早: {dt.datetime.fromtimestamp(min(ts)).strftime(fmt)}")
        print(f"[*] 最晚: {dt.datetime.fromtimestamp(max(ts)).strftime(fmt)}")
    me = sum(1 for r in records if r["sender"] == "me")
    her = sum(1 for r in records if r["sender"] == "her")
    unknown = sum(1 for r in records if r["sender"] == "unknown")
    print(f"[*] 我方: {me}  对方: {her}  未知: {unknown}")
    by_type: dict[int, int] = {}
    for r in records:
        by_type[r["local_type"]] = by_type.get(r["local_type"], 0) + 1
    print("[*] 按 local_type 计数:")
    for k in sorted(by_type):
        print(f"      {k}: {by_type[k]}")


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
