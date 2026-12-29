"""本地快照包含笔记索引、正文、附件和历史。"""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

KEEP = 7
PREFIX = "hanlin-backup-"
LEGACY_PREFIX = "timo-backup-"   # 旧版本留下的备份，仍然要能列出来
FULL_SUFFIX = "-full"            # 名字里带这个标记的备份含附件
FULL_KEEP = 2                    # 含附件的完整备份只留两份（每份几十 MB）
LIGHT_KEEP = 5                   # 其余是只含索引与正文的轻备份，留五份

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


def create(lib, stamp: str | None = None, include_attachments: bool = True) -> Path:
    """导出当前元数据与正文，返回备份文件路径。

    ``include_attachments=False`` 只打包索引、正文与历史版本（约 1 MB），
    用于高频的每日快照；含附件的完整备份一天做一次就够，否则备份目录会
    按「每份 38 MB × 保留 7 份」膨胀到两百多 MB。
    """
    from .store import Library  # 避免循环导入

    assert isinstance(lib, Library)
    lib.save()
    return create_saved(lib.root, stamp, include_attachments)


class BackupChanged(OSError):
    """源文件在打包期间有改动，允许从头重试。"""


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _inventory(root: Path, include_attachments: bool) -> dict[str, tuple[int, int, int]]:
    """记录实际参与打包的文件。逐层排除链接和目录联接，避免逐文件反复解析父路径。"""
    sources = {}

    def collect(folder: Path, prefix: str, suffix: str):
        with os.scandir(folder) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if _is_link(info):
                    continue
                rel = prefix + entry.name
                if stat.S_ISDIR(info.st_mode):
                    collect(Path(entry.path), rel + "/", suffix)
                elif stat.S_ISREG(info.st_mode) and entry.name.lower().endswith(suffix):
                    sources[rel] = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    # 设置中的解析密码校验值和整库加密清单都要随库备份。
    for name in ("library.json", "settings.json", "vault.json"):
        try:
            info = (root / name).lstat()
        except FileNotFoundError:
            if name == "library.json":
                raise
            continue
        if _is_link(info) or not stat.S_ISREG(info.st_mode):
            raise OSError(f"无法备份非常规文件 {name}")
        sources[name] = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    folders = {"notes": ".md", "history": ".json"}
    if include_attachments:
        folders["attachments"] = ""
    for name, suffix in folders.items():
        directory = root / name
        try:
            info = directory.lstat()
        except FileNotFoundError:
            continue
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError(f"无法备份非常规目录 {name}")
        collect(directory, name + "/", suffix)
    return sources


def create_saved(root: Path, stamp: str | None = None, include_attachments: bool = True) -> Path:
    """压缩已落盘的库。读盘期间发生增删或替换时丢弃临时包，保留上一份备份。"""
    sources = _inventory(root, include_attachments)
    base = stamp or datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    name = PREFIX + base + (FULL_SUFFIX if include_attachments else "") + ".zip"
    out = root / "backup" / name
    out.parent.mkdir(exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".hanlin-backup-", suffix=".tmp", dir=out.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        with zipfile.ZipFile(temporary, "w") as z:
            for rel in sources:
                _add(z, root / rel, rel)
        if _inventory(root, include_attachments) != sources:
            raise BackupChanged("备份期间笔记库有改动，请重试")
        os.replace(temporary, out)
    finally:
        temporary.unlink(missing_ok=True)
    prune(root)
    return out


def list_all(root: Path) -> list[dict]:
    d = Path(root) / "backup"
    if not d.exists():
        return []
    items = []
    files = list(d.glob(PREFIX + "*.zip")) + list(d.glob(LEGACY_PREFIX + "*.zip"))
    for p in sorted(files, reverse=True):
        try:
            st = p.stat()
        except FileNotFoundError:
            continue  # 另一份备份刚完成，旧文件已轮换。
        items.append(
            {
                "path": p,
                "name": p.name,
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime),
                "full": FULL_SUFFIX in p.name,
            }
        )
    return items


def prune(root: Path, full_keep: int = FULL_KEEP, light_keep: int = LIGHT_KEEP) -> int:
    """完整备份与轻备份分开计数，避免几十 MB 的附件快照堆满磁盘。"""
    removed = 0
    full_kept = light_kept = 0
    for it in list_all(root):
        if it["full"]:
            if full_kept < full_keep:
                full_kept += 1
                continue
        elif light_kept < light_keep:
            light_kept += 1
            continue
        try:
            it["path"].unlink()
            removed += 1
        except OSError:
            pass
    return removed


def need_full(root: Path, hours: int = 24) -> bool:
    """距最近一次含附件的完整备份是否已超过 hours 小时。"""
    for it in list_all(root):
        if it["full"]:
            return (time.time() - it["mtime"].timestamp()) > hours * 3600
    return True


def due(lib, hours: int = 20) -> bool:
    """距最近一次备份超过 hours 小时（或从未备份）就算到期。"""
    items = list_all(lib.root)
    if not items:
        return True
    return (time.time() - items[0]["mtime"].timestamp()) > hours * 3600


def _carry_vault_settings(target: Path, source: Path) -> None:
    """把备份里的解析密码校验值带到目标库，只在目标还没有的时候。

    校验值（``vault_verify`` / ``vault_min_length``）存在 ``settings.json``，
    它决定「这个库设过解析密码」以及「密码对不对」。缺了它，``HLP1:`` 密文
    就变成解不开的死数据。只补 ``vault_`` 开头的键，用户的窗口位置、主题、
    排序等偏好不受影响。
    """
    try:
        incoming = json.loads(source.read_text("utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(incoming, dict):
        return
    wanted = {k: v for k, v in incoming.items() if k.startswith("vault_")}
    if not wanted:
        return
    try:
        current = json.loads(target.read_text("utf-8"))
    except (OSError, ValueError):
        current = {}
    if not isinstance(current, dict):
        current = {}
    if any(key in current for key in wanted):
        return   # 目标已经有自己的解析密码，不能覆盖
    current.update(wanted)
    try:
        target.write_text(
            json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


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
        # 清单跟着备份走：加密库的备份要还原清单，未加密的备份则必须把
        # 目标残留的旧清单去掉，否则会拿旧清单去解新写入的明文
        src_manifest = tmp / "vault.json"
        target_manifest = lib.root / "vault.json"
        if src_manifest.exists():
            shutil.copy2(src_manifest, target_manifest)
        else:
            target_manifest.unlink(missing_ok=True)
        lib.vault = type(lib.vault)(lib.root)
        _carry_vault_settings(lib.root / "settings.json", tmp / "settings.json")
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
