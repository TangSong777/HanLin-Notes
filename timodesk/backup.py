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

from .file_io import replace_retry, write_atomic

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


def _prepare_settings(target: Path, source: Path) -> bool:
    """把备份里的解析密码校验值带到目标库，只在目标还没有的时候。

    校验值（``vault_verify`` / ``vault_min_length``）存在 ``settings.json``，
    它决定「这个库设过解析密码」以及「密码对不对」。缺了它，``HLP1:`` 密文
    就变成解不开的死数据。只补 ``vault_`` 开头的键，用户的窗口位置、主题、
    排序等偏好不受影响。
    """
    if not source.is_file():
        return False
    incoming = json.loads(source.read_text("utf-8"))
    if not isinstance(incoming, dict):
        raise ValueError("备份的设置格式无效")
    wanted = {k: v for k, v in incoming.items() if k.startswith("vault_")}
    if not wanted:
        return False
    try:
        current = json.loads(target.read_text("utf-8"))
    except FileNotFoundError:
        current = {}
    if not isinstance(current, dict):
        raise ValueError("本机设置格式无效")
    if any(key in current for key in wanted):
        return False
    current.update(wanted)
    write_atomic(source, json.dumps(current, ensure_ascii=False, indent=2).encode("utf-8"))
    return True


def recover_index(lib, src: Path) -> None:
    """启动时只修复损坏的索引。备份必须与当前库的正文逐一对应。"""
    if not lib.broken_index:
        raise ValueError("当前索引未确认为损坏")
    with zipfile.ZipFile(src) as archive:
        raw = archive.read("library.json")
    data = lib.vault.open_bytes(raw, "library.json")
    _, notes = lib.index_records(json.loads(data.decode("utf-8")))
    expected = {f"{nid}.md" for nid in notes}
    present = {name for name in os.listdir(lib.notes_dir) if name.lower().endswith(".md")}
    if present != expected:
        raise ValueError("备份与现有笔记的数量或标识不同")
    if lib.json_path.read_bytes() != lib.broken_index.read_bytes():
        raise ValueError("索引已发生变化，请重新读取")
    lib._dump(lib.json_path, data)
    lib.load()
    if lib.load_error:
        raise OSError("恢复后的索引仍无法读取")


_RESTORE_ENTRIES = ("notes", "history", "attachments", "settings.json", "vault.json", "library.json")


def _rollback(root: Path, work: Path) -> None:
    """从同卷暂存区逆序归位。中途再失败时保留记录，重启时可以继续。"""
    journal = work / "pending.json"
    changes = json.loads(journal.read_text("utf-8"))
    if (not isinstance(changes, dict) or "library.json" not in changes
            or any(k not in _RESTORE_ENTRIES or type(v) is not bool for k, v in changes.items())):
        raise ValueError("恢复记录无效，请保留笔记库与暂存目录")
    for name, existed in reversed(changes.items()):
        old, new, target = work / "old" / name, work / "new" / name, root / name
        if existed and not old.exists():
            continue
        if not new.exists() and target.exists():
            replace_retry(target, new)
        if existed:
            replace_retry(old, target)
    journal.unlink()


def recover_interrupted(root: Path) -> None:
    """单实例启动时，在读取设置、解锁或打开索引之前回退未提交的手动恢复。"""
    for work in root.glob(".hanlin-restore-*"):
        if _is_link(work.lstat()) or not (work / "pending.json").is_file():
            continue
        if any(_is_link((work / name).lstat()) for name in ("old", "new", "pending.json")):
            raise OSError("恢复暂存路径发生变化，请检查笔记库")
        _rollback(root, work)
        shutil.rmtree(work, ignore_errors=True)


def _prepare_attachments(current: Path, target: Path) -> None:
    """完整备份覆盖同名附件，本地独有附件随目录一起切换。"""
    if not current.is_dir():
        return
    if _is_link(current.lstat()):
        raise OSError("无法恢复到链接目录")
    for file in current.iterdir():
        if _is_link(file.lstat()):
            raise OSError("附件目录包含链接，请先检查")
        dest = target / file.name
        if file.is_dir():
            dest.mkdir(exist_ok=True)
            _prepare_attachments(file, dest)
        elif not dest.exists():
            shutil.copy2(file, dest)


def restore(lib, src: Path, *, unlock=None) -> bool:
    """完整读取备份后再切换。用户取消解锁时返回 False。"""
    from .store import Library

    root = lib.root.resolve()
    work = Path(tempfile.mkdtemp(prefix=".hanlin-restore-", dir=root))
    stage = work / "new"
    old = work / "old"
    journal = work / "pending.json"
    staged = Library(stage)
    try:
        stage.mkdir()
        old.mkdir()
        with zipfile.ZipFile(src) as archive:
            for info in archive.infolist():
                path = Path(info.filename)
                if (not path.parts or path.anchor or ".." in path.parts
                        or path.parts[0] not in _RESTORE_ENTRIES):
                    continue
                archive.extract(info, stage)
        if not staged.json_path.is_file():
            raise ValueError("备份里没有 library.json")
        names = {"notes", "library.json", "vault.json"}
        if (stage / "history").is_dir():
            names.add("history")
        if staged.attachments_dir.is_dir():
            _prepare_attachments(lib.attachments_dir, staged.attachments_dir)
            names.add("attachments")
        if _prepare_settings(root / "settings.json", stage / "settings.json"):
            names.add("settings.json")
        encrypted = staged.vault.enabled()
        if encrypted and not staged.vault.reuse_unlock(lib.vault):
            if unlock is None:
                raise ValueError("请先解锁备份的整库密码")
            if not unlock(staged.vault):
                return False
        staged.load()
        if staged.load_error or staged.bad_files:
            raise ValueError("备份的索引或正文不完整，请选择另一份备份")

        create(lib, stamp=datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-before-restore")
        changes = {name: (root / name).exists() for name in _RESTORE_ENTRIES if name in names}
        write_atomic(journal, json.dumps(changes).encode())
        try:
            for name, existed in changes.items():
                if existed:
                    replace_retry(root / name, old / name)
                if (stage / name).exists():
                    replace_retry(stage / name, root / name)
            journal.unlink()
        except BaseException:
            try:
                _rollback(root, work)
            except Exception:
                lib.load_error = "笔记库恢复未完成，请重新启动后继续回退。"
                raise
            raise
        lib.adopt_restored(staged)
        return True
    finally:
        staged.vault.lock()
        if not journal.exists():
            shutil.rmtree(work, ignore_errors=True)
