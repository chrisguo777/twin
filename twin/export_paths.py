"""导出用的路径常量与账号目录/数据库文件定位（纯文件系统逻辑，无取钥依赖）。"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ACCOUNT = Path(r"C:\Users\Guoyi\xwechat_files\wxid_dk4bh4e8d5nl22_a7b6")
OUTPUT_PATH = PROJECT_ROOT / "data" / "raw" / "linlinbao.json"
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
