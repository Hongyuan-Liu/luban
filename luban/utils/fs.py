"""原子文件系统写入工具模块。

本模块封装基于同目录临时文件、`fsync` 同步到磁盘和 `os.replace` 原子替换的文本写入逻辑，
用于避免配置文件或状态文件在写入中途异常退出时出现半截损坏文件，并在失败时清理残留临时文件。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_text(
    path: Path,
    content: str,
    *,
    mode: int | None = None,
    prefix: str | None = None,
) -> None:
    """以原子方式将 UTF-8 文本写入目标文件。

    功能描述：
        先确保父目录存在，在同一目录下创建临时文件并写入完整内容，调用 `flush` 与 `os.fsync`
        确保数据同步到磁盘，再按需设置文件权限并通过 `os.replace` 原子替换目标路径。若中途抛出
        任何异常，会尽力删除临时文件后再将异常继续抛出。

    Args:
        path: 目标文件的完整路径。
        content: 待写入的 UTF-8 字符串内容。
        mode: 可选的 POSIX 文件权限掩码（例如 `0o600`）；为 `None` 时保留系统默认权限。
        prefix: 可选的临时文件名前缀；未指定时默认使用 `.<目标文件名>.`。

    Raises:
        OSError: 目录创建、写入、权限修改或原子替换失败时向上抛出原始异常。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_prefix = prefix or f".{path.name}."
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=tmp_prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


__all__ = ["atomic_write_text"]
