r"""在文件系统里定位 Weixin.dll（当无法从进程模块取得时的兜底）。

微信 4.x 的 DLL 通常位于安装目录下的版本号子目录，例如 ...\Weixin\4.1.0.34\Weixin.dll。
本模块只返回路径与搜索过的目录，供上层打印诊断；不读取/不打印任何密钥或数据。
"""

from __future__ import annotations

import os
from pathlib import Path

DLL_NAME = "Weixin.dll"


def _registry_install_paths() -> list[Path]:
    paths: list[Path] = []
    try:
        import winreg
    except ImportError:
        return paths
    keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\Weixin"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\Weixin"),
    ]
    for root, sub in keys:
        try:
            handle = winreg.OpenKey(root, sub)
        except OSError:
            continue
        for value_name in ("InstallPath", "Install", "InstallDir"):
            try:
                value, _ = winreg.QueryValueEx(handle, value_name)
            except OSError:
                continue
            if value:
                paths.append(Path(str(value)))
        winreg.CloseKey(handle)
    return paths


def _candidate_bases() -> list[Path]:
    bases: list[Path] = list(_registry_install_paths())
    env_names = ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
    for env in env_names:
        root = os.environ.get(env)
        if root:
            bases.append(Path(root) / "Tencent" / "Weixin")
    # 去重，保序。
    seen: set[str] = set()
    uniq: list[Path] = []
    for base in bases:
        key = str(base).lower()
        if key not in seen:
            seen.add(key)
            uniq.append(base)
    return uniq


def find_weixin_dll() -> tuple[Path | None, list[str]]:
    """返回 (DLL 路径或 None, 搜索过的目录列表)。版本号子目录里的新文件优先。"""
    searched: list[str] = []
    best: Path | None = None
    best_mtime = -1.0
    for base in _candidate_bases():
        searched.append(str(base))
        if not base.is_dir():
            continue
        direct = base / DLL_NAME
        hits = [direct] if direct.is_file() else []
        hits.extend(p for p in base.rglob(DLL_NAME) if p.is_file())
        for hit in hits:
            try:
                mtime = hit.stat().st_mtime
            except OSError:
                continue
            if mtime > best_mtime:
                best_mtime = mtime
                best = hit
    return best, searched
