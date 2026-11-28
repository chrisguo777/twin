"""本地 bge-m3 embedding（职责单一：编码 + 缓存）。

⚠️ 不在上线路径：仅服务 Phase 2 检索/评估；上线策略 C 不用检索（见 docs/known_issues.md KI-2）。


- 模型从 --model-path 指向的本地目录加载，强制离线（不联网）。
- sentence-transformers / torch 为可选依赖（extra 'embed'），仅在真正编码时惰性导入；
  因此不装 embed extra 也能 import 本模块、跑检索逻辑测试（用自定义 encode_fn）。
- 编码结果按 (模型路径 + 文本) 的 sha256 缓存到 sqlite，避免重建时重算。原文不出本机。
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

import numpy as np

_MODELS: dict[str, object] = {}


def get_model(model_path: str):
    """惰性加载本地 bge-m3（CPU、离线）。按路径单例缓存。"""
    key = str(model_path)
    if key in _MODELS:
        return _MODELS[key]
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    from sentence_transformers import SentenceTransformer  # 惰性导入（需 extra 'embed'）

    if not Path(model_path).exists():
        raise RuntimeError(f"本地模型目录不存在：{model_path}（请先运行下载步骤）")
    model = SentenceTransformer(str(model_path), device="cpu")
    _MODELS[key] = model
    return model


def _cache_connect(cache_path: str) -> sqlite3.Connection:
    Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(cache_path)
    conn.execute("CREATE TABLE IF NOT EXISTS emb(h TEXT PRIMARY KEY, dim INTEGER, vec BLOB)")
    return conn


def _key(model_path: str, text: str) -> str:
    return hashlib.sha256(f"{model_path}\x00{text}".encode("utf-8")).hexdigest()


def embed_texts(
    texts: list[str],
    model_path: str,
    cache_path: str | None = None,
    batch_size: int = 64,
) -> np.ndarray:
    """返回 (n, dim) 的 float32、已 L2 归一化向量。命中缓存的不重算。"""
    n = len(texts)
    vectors: list[np.ndarray | None] = [None] * n
    conn = _cache_connect(cache_path) if cache_path else None

    missing_idx: list[int] = []
    if conn is not None:
        for i, t in enumerate(texts):
            row = conn.execute("SELECT dim, vec FROM emb WHERE h=?", (_key(model_path, t),)).fetchone()
            if row:
                vectors[i] = np.frombuffer(row[1], dtype=np.float32).reshape(row[0])
            else:
                missing_idx.append(i)
    else:
        missing_idx = list(range(n))

    if missing_idx:
        model = get_model(model_path)
        enc = model.encode(
            [texts[i] for i in missing_idx],
            batch_size=batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
        ).astype(np.float32)
        for j, i in enumerate(missing_idx):
            vectors[i] = enc[j]
            if conn is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO emb(h, dim, vec) VALUES (?, ?, ?)",
                    (_key(model_path, texts[i]), enc[j].shape[0], enc[j].tobytes()),
                )
        if conn is not None:
            conn.commit()
    if conn is not None:
        conn.close()
    return np.vstack([v for v in vectors])
