"""同目录暂存并原子替换，用于索引、笔记正文和历史文件。"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path


def replace_retry(source: Path, target: Path, attempts: int = 6) -> None:
    """仅对 Windows 短暂占用重试。缺失的临时文件必须报错。"""
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.stem + "-", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        replace_retry(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
