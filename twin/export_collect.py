"""导出核心逻辑：按备注查联系人、解码消息、遍历消息库分片收集记录、打印统计。

只含 sqlite/zstd 逻辑，不依赖取钥模块，便于用合成数据单测。
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

try:
    import zstandard as zstd
except ImportError:
    zstd = None

TARGET_REMARK = "琳琳宝"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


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
