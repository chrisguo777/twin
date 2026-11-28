"""独立的模型下载步骤（唯一需要联网的一步）。

把公开权重 BAAI/bge-m3 下到本地目录（默认 models/bge-m3/）。
只拉公开模型文件，不涉及任何本地/聊天数据。下载完成后，build/retrieve 全程离线。
需要安装 embed extra：uv sync --extra embed
"""

from __future__ import annotations

import argparse
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = PROJECT_ROOT / "models" / "bge-m3"
REPO_ID = "BAAI/bge-m3"


def main() -> int:
    ap = argparse.ArgumentParser(description="下载 bge-m3 公开权重到本地（联网一次）")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--repo", default=REPO_ID)
    args = ap.parse_args()

    from huggingface_hub import snapshot_download  # 随 embed extra 一起安装

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = snapshot_download(repo_id=args.repo, local_dir=str(out))
    print(f"[*] 已下载 {args.repo} → {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
