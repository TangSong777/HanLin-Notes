"""本地快照包含笔记索引、正文、附件和历史。"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

KEEP = 7
PREFIX = "hanlin-backup-"
LEGACY_PREFIX = "timo-backup-"   # 旧版本留下的备份，仍然要能列出来

# 图片、音视频、压缩包本身已经压过，再 DEFLATE 一遍只花时间不省空间
# （实测 38 MB 附件：压缩 1.15 秒、38.4 MB → 37.8 MB，只省 1.5%）。
STORED_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".avif",
    ".mp4", ".mov", ".mkv", ".webm", ".mp3", ".m4a", ".ogg", ".opus",
    ".zip", ".gz", ".7z", ".rar", ".pdf",
}


def _add(z, path: Path, arcname: str) -> None:
    """媒体直接存储，文本才压缩。"""
    method = zipfile.ZIP_STORED if path.suffix.lower() in STORED_SUFFIXES else zipfile.ZIP_DEFLATED
    z.write(path, arcname, compress_type=method)


def backup_dir(root: Path) -> Path:
    d = Path(root) / "backup"
    d.mkdir(parents=True, exist_ok=True)
    return d


def create(lib, stamp: str | None = None) -> Path:
    """导出当前元数据与正文，返回备份文件路径。"""
    from .store import Library  # 避免循环导入

    assert isinstance(lib, Library)
    lib.save()
    name = PREFIX + (stamp or datetime.now().strftime("%Y%m%d-%H%M%S")) + ".zip"
    out = backup_dir(lib.root) / name
    fd, name = tempfile.mkstemp(prefix=".hanlin-backup-", suffix=".tmp", dir=out.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        with zipfile.ZipFile(temporary, "w") as z:
            _add(z, lib.json_path, "library.json")
            for dirname, pattern in (("notes", "*.md"), ("history", "*.json"), ("attachments", "*")):
                base = lib.root / dirname
                for file in sorted(base.rglob(pattern)):
                    if file.is_file() and not file.is_symlink() and file.resolve().is_relative_to(base.resolve()):
                        _add(z, file, file.relative_to(lib.root).as_posix())
        os.replace(temporary, out)
    finally:
        temporary.unlink(missing_ok=True)
    prune(lib.root)
    return out


def list_all(root: Path) -> list[dict]:
    d = Path(root) / "backup"
    if not d.exists():
        return []
    items = []
    files = list(d.glob(PREFIX + "*.zip")) + list(d.glob(LEGACY_PREFIX + "*.zip"))
    for p in sorted(files, reverse=True):
        st = p.stat()
        items.append(
            {
                "path": p,
                "name": p.name,
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime),
            }
        )
    return items


def prune(root: Path, keep: int = KEEP) -> int:
    items = list_all(root)
    removed = 0
    for it in items[keep:]:
        try:
            it["path"].unlink()
            removed += 1
        except OSError:
            pass
    return removed


def due(lib, hours: int = 20) -> bool:
    """距最近一次备份超过 hours 小时（或从未备份）就算到期。"""
    items = list_all(lib.root)
    if not items:
        return True
    return (time.time() - items[0]["mtime"].timestamp()) > hours * 3600


def restore(lib, src: Path) -> None:
    """用备份覆盖当前库；覆盖前先给现状也留一份。"""
    create(lib, stamp=datetime.now().strftime("%Y%m%d-%H%M%S") + "-before-restore")
    with tempfile.TemporaryDirectory() as td:
        with zipfile.ZipFile(src) as z:
            for info in z.infolist():
                name = info.filename
                if name.startswith("/") or ".." in Path(name).parts:
                    continue
                z.extract(info, td)
        tmp = Path(td)
        libjson = tmp / "library.json"
        if not libjson.exists():
            raise ValueError("备份里没有 library.json")
        notes = lib.root / "notes"
        if notes.exists():
            shutil.rmtree(notes)
        notes.mkdir(parents=True, exist_ok=True)
        src_notes = tmp / "notes"
        if src_notes.exists():
            for p in src_notes.glob("*.md"):
                shutil.copy2(p, notes / p.name)
        src_hist = tmp / "history"
        if src_hist.exists():  # 备份里有历史版本就一并还原
            hist = lib.root / "history"
            if hist.exists():
                shutil.rmtree(hist)
            shutil.copytree(src_hist, hist)
        attachments = tmp / "attachments"
        if attachments.is_dir():
            shutil.copytree(attachments, lib.root / "attachments", dirs_exist_ok=True)
        shutil.copy2(libjson, lib.json_path)
    lib.load()
