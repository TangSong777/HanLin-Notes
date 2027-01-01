"""HanLin-Notes 的数据层。

设计原则
--------
* **Markdown 是正文的唯一真相**：每条笔记的正文存放在 ``notes/<id>.md``，
  用户随时可以用任何编辑器打开、备份、git 管理。
* 元数据集中在一个 ``library.json`` 里（原子写入），启动时整体载入内存。
  1000~10000 条笔记的规模下，内存过滤搜索足够快，也不引入数据库依赖。
* 笔记 id 沿用导入时的原始 id，保证「导入 → 导出」可逆。
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .file_io import replace_retry as _replace_retry, write_atomic
from .history import NoteHistory
from .transfer import attachment_names
from .vault import Vault, VaultError
# 笔记类型：与外部导出格式的 type 名称一致
INBOX_TOPIC = "（未分类）"

# ---------- 中文排序 ----------
# Python 的字符串比较按 Unicode 码位来，中文按码位排出来对用户毫无意义
# （「阿」U+963F 会排在「白」U+767D 后面）。这里借 Windows 自己的排序规则，
# 中文 Windows 下就是大家熟悉的拼音序；拿不到时退回码位序，保证不会崩。
_ZH_LCID = 0x0804  # zh-CN
_compare_string_w = None


def _cmp_fn():
    global _compare_string_w
    if _compare_string_w is None:
        try:
            import ctypes
            from ctypes import wintypes

            fn = ctypes.windll.kernel32.CompareStringW
            fn.argtypes = [
                wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, ctypes.c_int,
                wintypes.LPCWSTR, ctypes.c_int,
            ]
            fn.restype = ctypes.c_int
            _compare_string_w = fn
        except Exception:  # 非 Windows / 取不到，用码位序兜底
            _compare_string_w = False
    return _compare_string_w or None


def compare_zh(a: str, b: str) -> int:
    """中文友好的字符串比较：-1 小 / 0 相同 / 1 大。"""
    fn = _cmp_fn()
    if fn is not None:
        try:
            # Windows counts UTF-16 code units, while len() counts Unicode code points.
            if "\0" in a or "\0" in b:
                size_a = len(a.encode("utf-16-le", errors="surrogatepass")) // 2
                size_b = len(b.encode("utf-16-le", errors="surrogatepass")) // 2
            else:
                size_a = size_b = -1
            r = fn(_ZH_LCID, 0, a, size_a, b, size_b)
            if r:
                return r - 2  # 1=小于 2=相等 3=大于
        except Exception:
            pass
    return (a > b) - (a < b)

NOTE_TYPES = ("note", "article", "gallery", "link", "date", "account")
TYPE_LABELS = {
    "note": "笔记",
    "article": "文章",
    "gallery": "图库",
    "link": "链接",
    "date": "日子",
    "account": "账号",
}
# typeCode ↔ 类型名（来自导入数据）
TYPE_CODE = {"note": 0, "account": 1, "link": 2, "gallery": 3, "article": 4, "date": 6}

# 笔记状态
STATES = ("active", "archived", "trash")
STATE_LABELS = {"active": "笔记", "archived": "归档", "trash": "回收站"}
_LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


def _content_key(text: str) -> str:
    """把正文归一化成判重用的指纹。

    统一换行、去掉每行首尾空白、丢掉空行 —— 于是「粘贴时多/少一个空行」
    仍然算同一条，而「a b」与「ab」仍算不同。
    """
    body = "\n".join(
        line.strip()
        for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    )
    if not body:
        return ""
    return hashlib.sha1(body.encode("utf-8")).hexdigest()


def note_fingerprint(note: "Note", content: str) -> str:
    """判断「是不是同一条笔记」的指纹：类型 + 正文 + 该类型的专有字段。

    只比正文会把「正文相同但一个是文章、一个是便签」的笔记误判成重复，
    图库/链接/账号的正文又是空的，所以必须把各自的字段一起带上。
    """
    payload = json.dumps(
        [
            note.type,
            (note.title or "").strip(),
            _content_key(content),
            (note.description or "").strip(),
            note.url or "",
            note.account or "",
            note.password or "",
            note.remark or "",
            list(note.images or []),
            dict(sorted((note.date or {}).items())),
        ],
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def now_iso() -> str:
    """外部导出格式用的 UTC ISO 时间（毫秒 + Z）。"""
    t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"


def to_iso(dt) -> str:
    """本地 datetime → 导出用的 UTC ISO（毫秒 + Z）。"""
    from datetime import timezone

    if dt.tzinfo is None:
        dt = dt.astimezone()
    u = dt.astimezone(timezone.utc)
    return u.strftime("%Y-%m-%dT%H:%M:%S") + f".{u.microsecond // 1000:03d}Z"


def from_iso(s: str | None):
    """ISO 时间 → 本地 datetime（无值返回 None）。"""
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone()
    except Exception:
        return None


def date_countdown(d: dict, today=None) -> str:
    """「日子」笔记的倒数文案：还有 N 天 / 就是今天 / 已过去 N 天。

    每年重复的只算月日（今年已过就顺延到明年）；无效日期返回空串。
    """
    if not isinstance(d, dict):
        return ""
    try:
        m = int(d.get("month") or 0)
        day = int(d.get("dayOfMonth") or d.get("day") or 0)
    except (TypeError, ValueError):
        return ""
    if not (1 <= m <= 12 and 1 <= day <= 31):
        return ""
    from datetime import date as _date

    base = today or _date.today()
    try:
        if int(d.get("type") or 0) == 1:
            try:
                target = _date(base.year, m, day)
            except ValueError:
                return ""
            if target < base:
                try:
                    target = _date(base.year + 1, m, day)
                except ValueError:
                    return ""
        else:
            year = int(d.get("year") or base.year)
            target = _date(year, m, day)
    except (ValueError, TypeError):
        return ""
    delta = (target - base).days
    if delta == 0:
        return "就是今天"
    if delta > 0:
        return f"还有 {delta} 天"
    return f"已过去 {-delta} 天"


def parse_iso(s: str | None) -> float:
    """把 ISO 时间转成时间戳，用于排序；坏值返回 0。"""
    if not s:
        return 0.0
    try:
        txt = s.replace("Z", "+00:00")
        # 兼容没有毫秒/时区的写法
        return datetime.fromisoformat(txt).timestamp()
    except Exception:
        return 0.0


@dataclass
class Topic:
    id: str
    name: str
    mode: str = "white"
    locked: bool = False
    state: str = "active"
    created_at: str = ""
    updated_at: str = ""
    deleted_at: str | None = None
    archived_at: str | None = None
    order: float = 0.0

    def to_json(self) -> dict:
        return asdict(self)


@dataclass
class Note:
    id: str
    topic_id: str
    type: str = "note"
    state: str = "active"
    title: str | None = None
    color: str | None = None
    created_at: str = ""
    updated_at: str = ""
    deleted_at: str | None = None
    archived_at: str | None = None
    pinned_at: str | None = None
    # 类型附加字段
    url: str | None = None
    description: str = ""
    images: list[str] = field(default_factory=list)
    account: str = ""
    #: 密码密文（`HLP1:` 开头，见 timodesk/secrets.py）。明文一律不落盘。
    password: str = ""
    #: 运行时明文缓存：解锁后由界面填入，不参与序列化。
    password_plain: str = field(default="", compare=False, repr=False)
    remark: str = ""
    date: dict | None = None
    tags: list[str] = field(default_factory=list)
    order: float = 0.0
    # 本地提醒（外部导出格式不含此字段，导出时会丢失）
    remind_at: str | None = None

    def to_json(self) -> dict:
        data = asdict(self)
        # 明文密码只活在内存里，落盘的是 password 字段里的密文
        data.pop("password_plain", None)
        return data

    @property
    def has_password(self) -> bool:
        return bool(self.password or self.password_plain)

    # 稳定排序键：置顶优先，其次 pinned/updated 时间
    def sort_key(self, mode: str = "updated", content: str = "") -> tuple:
        pin = 0 if self.pinned_at else 1
        if mode == "created":
            return (pin, -parse_iso(self.created_at))
        if mode == "title":
            title = self.display_title(content)
            return (pin, title.lower())
        return (pin, -parse_iso(self.updated_at or self.created_at))

    def display_title(self, content: str = "", topic_name: str = "") -> str:
        """列表里显示的标题：有标题用标题，否则取正文首行。"""
        if self.title and self.title.strip():
            return self.title.strip()
        if content:
            start = re.search(r"\S", content)
            if start:
                # 标题至多 80 字。保留长行在截断位置的空格，只去除真正的行尾空白。
                pos = start.start()
                end = _LINE_BREAK.search(content, pos)
                line_end = end.start() if end else len(content)
                return content[pos:line_end].rstrip()[:80]
        if self.type == "gallery":
            return f"图库（{len(self.images)} 张）"
        if self.type == "account":
            return self.account or "账号"
        return "（空白笔记）"


@dataclass
class Snapshot:
    """某一刻若干对象的样子，给撤销栈回滚用。

    只装「受这次操作影响」的对象，不是整库拷贝：一次置顶只记那条笔记，
    一次清空回收站才记几十条。
    """

    notes: dict[str, dict] = field(default_factory=dict)
    topics: dict[str, dict] = field(default_factory=dict)
    contents: dict[str, str] = field(default_factory=dict)

    def changes_from(self, other: Snapshot) -> Snapshot:
        """只保留操作真正改动的字段。新增、删除仍需完整对象。"""
        def changed_fields(records, previous):
            result = {}
            for key, record in records.items():
                old = previous.get(key, {})
                values = {k: v for k, v in record.items() if k not in old or old[k] != v}
                if values:
                    result[key] = values
            return result

        notes = changed_fields(self.notes, other.notes)
        topics = changed_fields(self.topics, other.topics)
        contents = {nid: body for nid, body in self.contents.items() if body != other.contents.get(nid)}
        for nid in contents:
            # 即使只改了正文，也让附件清理能找到相应的引用。
            notes.setdefault(nid, {})
        return Snapshot(notes, topics, contents)


_NOTE_KEYS = tuple(f.name for f in fields(Note) if f.name != "password_plain")
_SEARCH_CACHE_BYTES = 16 * 1024 * 1024


class Library:
    """一个本地库：目录 + library.json + notes/ + attachments/。"""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        self.topics: dict[str, Topic] = {}
        self.notes: dict[str, Note] = {}
        self._content: dict[str, str] = {}
        self._search_bodies: dict[str, str] = {}
        self._search_bytes = 0
        self.load_error: str | None = None
        self.broken_index: Path | None = None
        self.bad_files: list[str] = []
        self.unreadable: set[str] = set()
        self._dirty = False
        self._saved_signature: str | None = None
        # 整库加密：vault.enabled() 为真时，索引与正文都要先解锁才能读写
        self.vault = Vault(self.root)
        self.history = NoteHistory(self.root, vault=self.vault)

    # ---------- 加解密读写 ----------
    def _load_text(self, path: Path) -> str:
        return self.vault.read_bytes(path).decode("utf-8")

    def _dump(self, path: Path, data: bytes) -> None:
        self.vault.write_bytes(path, data)

    # ---------- 路径 ----------
    @property
    def json_path(self) -> Path:
        return self.root / "library.json"

    @property
    def notes_dir(self) -> Path:
        return self.root / "notes"

    @property
    def attachments_dir(self) -> Path:
        return self.root / "attachments"

    def note_path(self, note_id: str) -> Path:
        return self.notes_dir / f"{note_id}.md"

    def attachment_path(self, name: str) -> Path:
        return self.attachments_dir / name

    # ---------- 读写 ----------
    def exists(self) -> bool:
        return self.json_path.exists()

    def _read_bodies(self, ids: list[str], existing: set[str]) -> tuple[dict[str, str], list[str]]:
        """只读取这一批正文。工作线程不改动库或访问界面。"""
        directory = self.notes_dir
        bodies = {}
        bad = []
        for nid in ids:
            name = f"{nid}.md"
            if name.lower() not in existing:
                bad.append(name)
                bodies[nid] = ""
                continue
            try:
                raw = self.vault.open_bytes((directory / name).read_bytes(), f"notes/{name}")
            except (OSError, VaultError, ValueError):
                # 暂时读不到或密文损坏时保留原文件，不把空正文写回去。
                bad.append(name)
                continue
            try:
                bodies[nid] = raw.decode("utf-8")
            except UnicodeDecodeError:
                bad.append(name)
                bodies[nid] = raw.decode("utf-8", "replace")
        return bodies, bad

    @staticmethod
    def index_records(data: dict) -> tuple[dict[str, Topic], dict[str, Note]]:
        """本地索引和备份使用相同的结构检查。保留导入时的原始标识。"""
        def records(key, model):
            if not isinstance(data, dict) or not isinstance(data.get(key), list):
                raise ValueError(f"索引缺少 {key} 列表")
            result = {}
            for item in data[key]:
                uid = item.get("id") if isinstance(item, dict) else None
                if not isinstance(uid, str) or not uid or uid in result:
                    raise ValueError(f"{key} 的标识无效或重复")
                if model is Note and any(c in uid for c in "/\\:\0"):
                    raise ValueError("笔记标识不能用作文件名")
                result[uid] = model(**item)
            return result

        return records("topics", Topic), records("notes", Note)

    def _read_index(self):
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        try:
            text = self._load_text(self.json_path)
        except FileNotFoundError:
            if (self.notes or self.topics or self.json_path.exists()
                    or any(name.lower().endswith(".md") for name in os.listdir(self.notes_dir))
                    or any(name.startswith("library.json.broken-") for name in os.listdir(self.root))):
                raise
            return None
        data = json.loads(text)
        topics, notes = self.index_records(data)
        return data, topics, notes

    def load(self) -> "Library":
        self.load_error = None
        self.broken_index = None
        self.bad_files = []
        self._saved_signature = None
        try:
            index = self._read_index()
            if index is None:
                return self
            data, topics, notes = index
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            # 只对确实无法解码的原始索引留档。原件留在原位，重启仍能辨认坏库。
            self.load_error = f"{type(exc).__name__}: {exc}"
            try:
                raw = self.json_path.read_bytes()
                original = exc.doc.encode("utf-8") if isinstance(exc, json.JSONDecodeError) else exc.object
                if self.vault.open_bytes(raw, "library.json") == original:
                    digest = hashlib.sha256(raw).hexdigest()[:16]
                    broken = self.root / f"library.json.broken-{digest}"
                    write_atomic(broken, raw)
                    self.broken_index = broken
            except (OSError, VaultError, ValueError) as archive_error:
                self.load_error = str(archive_error)
            return self
        except (OSError, VaultError, ValueError, TypeError, RecursionError) as exc:
            # 文件占用、尚未解锁或版本不兼容都不能用旧备份覆盖。
            self.load_error = f"{type(exc).__name__}: {exc}"
            return self
        # 一次列目录代替逐条查询文件是否存在。
        ids = list(notes)
        try:
            existing = {name.lower() for name in os.listdir(self.notes_dir)}
        except OSError:
            existing = None
        if existing is None:
            bodies, bad = {}, [f"{nid}.md" for nid in ids]
        elif len(ids) < 256:
            bodies, bad = self._read_bodies(ids, existing)
        else:
            # 大库按连续批次并行读盘，按原顺序汇总。避免每个小文件调度一次任务。
            bodies, bad = {}, []
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = [pool.submit(self._read_bodies, ids[i:i + 64], existing) for i in range(0, len(ids), 64)]
                for job in jobs:
                    part, broken = job.result()
                    bodies.update(part)
                    bad.extend(broken)
        self.topics, self.notes = topics, notes
        self._content, self.bad_files = bodies, bad
        self.unreadable = notes.keys() - bodies.keys()
        self._clear_search_cache()
        self._saved_signature = json.dumps({**data, "savedAt": ""}, ensure_ascii=False, separators=(",", ":"))
        return self

    def adopt_restored(self, staged: "Library") -> None:
        """接管完整验证过的内存快照。历史和后续写入仍指向当前目录。"""
        self.vault.adopt_unlock(staged.vault)
        self.notes, self.topics = staged.notes, staged.topics
        self._content = staged._content
        self._saved_signature = staged._saved_signature
        self._dirty = False
        self.load_error = None
        self.broken_index = None
        self.bad_files = []
        self.unreadable.clear()
        self._clear_search_cache()

    def save(self) -> None:
        if self.load_error:
            raise OSError("笔记索引尚未正常读取，请重新打开笔记库。")
        self.root.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "app": "HanLin-Notes",
            "savedAt": now_iso(),
            "topics": [
                self.topics[k].to_json()
                for k in sorted(self.topics, key=lambda k: (self.topics[k].order, self.topics[k].created_at))
            ],
            # JSON 编码在当前调用内完成，只有撤销快照需要深拷贝嵌套字段。
            "notes": [{key: getattr(n, key) for key in _NOTE_KEYS} for n in self.notes.values()],
        }
        # 紧凑输出：1000 条笔记约 630KB → 400KB，序列化 17.8ms → 2.6ms。
        # library.json 是程序内部数据文件，读取只依赖 JSON 本身，与缩进无关。
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        # savedAt 只写不读，比较时剔掉它，内容一致就不重写整份索引。
        signature = text.replace(f'"savedAt":"{payload["savedAt"]}"', '"savedAt":""', 1)
        if signature == self._saved_signature and self.json_path.is_file():
            return
        self._dump(self.json_path, text.encode("utf-8"))
        self._saved_signature = signature

    # ---------- 撤销用的快照 ----------
    def snapshot(self, note_ids=(), topic_ids=()) -> Snapshot:
        """抓一份「这些对象现在长什么样」，撤销时按它回滚。"""
        snap = Snapshot()
        wanted = set(note_ids)
        # 批量操作的范围是集合，按库中的插入顺序取快照，避免同一毫秒的笔记重做后乱序。
        ordered = (nid for nid in self.notes if nid in wanted) if len(wanted) > 1 else wanted
        for nid in ordered:
            note = self.notes.get(nid)
            if note is None:
                continue
            snap.notes[nid] = note.to_json()
            if nid not in self.unreadable:
                snap.contents[nid] = self.content(nid)
        for tid in topic_ids:
            topic = self.topics.get(tid)
            if topic is not None:
                snap.topics[tid] = topic.to_json()
        return snap

    @staticmethod
    def _restore_fields(records, ids, target, expected, record_type, rollback):
        """原位更新已有对象，返回下次反向操作需要的值。"""
        inverse = {}
        # 新记录按源文件顺序插入，时间相同时排序仍与拖入顺序一致。
        prior_ids = expected if expected is not None else ids
        if ids - target.keys():
            # 删除失败时回退字典顺序，避免刚撤销的多篇笔记在列表里换位。
            rollback.callback(records.update, records.copy())
            rollback.callback(records.clear)
        for key in dict.fromkeys((*target, *prior_ids)):
            if key not in ids:
                continue
            current = records.get(key)
            if expected is not None and (current is None) != (key not in expected):
                raise OSError("记录已在其他操作中变更")
            if key not in target:
                if current is not None:
                    inverse[key] = current.to_json()
                    del records[key]
                continue
            fields = deepcopy(target[key])
            if current is None:
                records[key] = record_type(**fields)
                rollback.callback(records.pop, key)
                continue
            original = inverse[key] = {}
            if "password" in fields and fields["password"] != current.password:
                rollback.callback(setattr, current, "password_plain", current.password_plain)
                current.password_plain = ""
            for name, value in fields.items():
                old = getattr(current, name)
                original[name] = old
                if name == "updated_at" and expected is not None and old != expected[key].get(name):
                    # 移动之后编辑过正文，保留这次编辑的时间。
                    continue
                rollback.callback(setattr, current, name, old)
                setattr(current, name, value)
        return inverse

    def _stage_body(self, nid: str, body: str | None, backup: Path | None, rollback: ExitStack):
        """暂存一份原件用于回退。None 表示移除，空字符串是有效正文。"""
        path = self.note_path(nid)
        if nid in self.unreadable:
            raise OSError("正文无法读取")
        if nid not in self.notes:
            if path.exists() or body is None:
                raise OSError("目标正文状态已变更，请检查笔记目录")
            self._dump(path, body.encode("utf-8"))
            rollback.callback(path.unlink, missing_ok=True)
            return
        current = self.content(nid)
        if body == current:
            return
        if self._load_text(path) != current:
            raise OSError("正文已在外部修改，请重新加载笔记库")
        assert backup is not None
        original = backup / path.name
        if body is None:
            _replace_retry(path, original)
        else:
            try:
                shutil.copyfile(path, original)
                self._dump(path, body.encode("utf-8"))
            except Exception:
                original.unlink(missing_ok=True)
                raise
        rollback.callback(_replace_retry, original, path)

    @contextmanager
    def _restore_bodies(self, bodies, removed, inverse):
        """索引提交前保留原始文件。回退直接改名，磁盘写满也能恢复密文。"""
        changed = set(bodies) | removed
        if not changed:
            yield
            return
        # 新建笔记没有原件，只需在失败时移除本次新写入的文件。
        backup = None
        if not self.notes.keys().isdisjoint(changed):
            # 自动备份递归收集 notes 下的 Markdown，原件暂存于同卷的库根目录。
            backup = Path(tempfile.mkdtemp(prefix=".undo-", dir=self.root))
        try:
            with ExitStack() as rollback:
                for nid in sorted(changed):
                    self._stage_body(nid, bodies.get(nid), backup, rollback)
                    if nid in self.notes:
                        inverse.contents[nid] = self.content(nid)
                yield
                rollback.pop_all()
        except Exception:
            # 二次故障时保留未能归位的文件。
            if backup is not None and not any(backup.iterdir()):
                backup.rmdir()
            raise
        else:
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
        for nid in changed:
            self._forget_body(nid)
        self._content.update(bodies)

    def restore(self, snap: Snapshot, note_ids=(), topic_ids=(), *, expected: Snapshot | None = None) -> Snapshot:
        """按改动范围提交一次索引。成功后返回实际被替换的字段和正文，供反向操作使用。"""
        note_ids, topic_ids = set(note_ids), set(topic_ids)
        inverse = Snapshot()
        if not note_ids and not topic_ids:
            return inverse
        deleted_topics = topic_ids - snap.topics.keys()
        if deleted_topics and any(n.topic_id in deleted_topics and n.id not in note_ids for n in self.notes.values()):
            raise OSError("主题中还有后来加入的笔记")
        removed = (note_ids & self.notes.keys()) - snap.notes.keys()
        bodies = {nid: snap.contents[nid] for nid in note_ids & snap.contents.keys()}
        with self._restore_bodies(bodies, removed, inverse), ExitStack() as rollback:
            inverse.topics = self._restore_fields(
                self.topics, topic_ids, snap.topics, expected.topics if expected else None, Topic, rollback)
            inverse.notes = self._restore_fields(
                self.notes, note_ids, snap.notes, expected.notes if expected else None, Note, rollback)
            self.save()
            rollback.pop_all()
        return inverse

    def restore_version(self, note_id: str, data: dict) -> None:
        """历史正文、标题和类型字段一起提交，成功后才把替换前的版本写入历史。"""
        note = self.notes[note_id]
        fields = data.get("fields") or {}
        if not isinstance(fields, dict):
            raise ValueError("历史版本字段无效")
        body = str(data.get("content") or "")
        stamp = now_iso()
        values = {
            "title": str(data.get("title") or "").strip() or None,
            "description": str(fields.get("description") or ""),
            "url": fields.get("url") or None,
            "account": str(fields.get("account") or ""),
            "password": str(fields.get("password") or ""),
            "remark": str(fields.get("remark") or ""),
            "images": list(fields.get("images") or []),
            "date": dict(fields.get("date") or {}) or None,
            "updated_at": stamp,
        }
        target = Snapshot(notes={note_id: values}, contents={note_id: body})
        if note.topic_id in self.topics:
            target.topics[note.topic_id] = {"updated_at": stamp}
        previous = Note(**note.to_json())
        old_body = self.content(note_id)
        self.restore(target, [note_id], target.topics)
        if old_body and old_body != body:
            self._capture_history(previous, old_body)

    def _capture_history(self, note: Note, body: str) -> None:
        try:
            self.history.capture(note, body)
        except (OSError, VaultError):
            pass

    # ---------- 查询 ----------
    def _clear_search_cache(self) -> None:
        self._search_bodies.clear()
        self._search_bytes = 0

    def _forget_body(self, note_id: str) -> None:
        body = self._content.pop(note_id, None)
        lowered = self._search_bodies.pop(body, None)
        if lowered is not None:
            self._search_bytes -= sys.getsizeof(lowered)

    def _search_body(self, body: str) -> str:
        # 全库顺序扫描会让按条数淘汰的 LRU 每轮都失效。按正文复用，预算满后直接匹配。
        cached = self._search_bodies.get(body)
        if cached is not None:
            return cached
        lowered = body.lower()
        size = sys.getsizeof(lowered)
        if self._search_bytes + size <= _SEARCH_CACHE_BYTES:
            self._search_bodies[body] = body if lowered == body else lowered
            self._search_bytes += size
        return lowered

    def content(self, note_id: str) -> str:
        if note_id in self.unreadable:
            return ""
        if note_id not in self._content:
            p = self.note_path(note_id)
            self._content[note_id] = self._load_text(p) if p.exists() else ""
        return self._content[note_id]

    def set_content(self, note_id: str, text: str) -> None:
        if note_id in self.unreadable:
            raise OSError("正文读取异常，已禁止覆盖原文件")
        old = self.content(note_id)
        if old and old != text:
            note = self.notes.get(note_id)
            if note is not None:
                self._capture_history(note, old)
        self._dump(self.note_path(note_id), text.encode("utf-8"))
        self._forget_body(note_id)
        self._content[note_id] = text

    # ---- 账号密码 -----------------------------------------------------

    def seal_passwords(self, vault) -> int:
        """把还在明文里的账号密码加密，返回处理条数。

        幂等：已经是 `HLP1:` 密文的跳过；`vault` 未解锁时抛异常（调用方要先要口令）。
        """
        changed = 0
        for note in self.notes.values():
            value = note.password
            if not value or value.startswith("HLP1:"):
                continue
            plain = value
            note.password = vault.seal(plain, note.id)
            note.password_plain = plain
            changed += 1
        if changed:
            self.save()
        return changed

    def sealed_password_count(self) -> int:
        """有多少条密码已经是密文。"""
        from .secrets import PREFIX as SEALED_PREFIX

        return sum(
            1
            for note in self.notes.values()
            if note.password and note.password.startswith(SEALED_PREFIX)
        )

    def rekey_passwords(self, vault, old_password: str, new_password: str) -> int:
        """换解析密码：先把能解的密文解成明文，换完密钥再重新加密。

        少了这一步，旧密文在换密钥之后就永久解不开了（AES-GCM 的密钥由口令派生）。
        """
        from .secrets import PREFIX as SEALED_PREFIX
        from .secrets import SecretError as _SecretError

        if not vault.verify(old_password) or not vault.unlock(old_password):
            raise _SecretError("原解析密码不对。")

        plain: dict[str, str] = {}
        for note_id, note in list(self.notes.items()):
            if note.password_plain:
                plain[note_id] = note.password_plain
            elif not note.password:
                continue
            elif note.password.startswith(SEALED_PREFIX):
                try:
                    plain[note_id] = vault.unseal(note.password, note_id)
                except _SecretError:
                    # 解不开的那条保持原样，别在换密码的时候把它变成空密码
                    continue
            else:
                plain[note_id] = note.password

        vault.change_password(old_password, new_password)

        count = 0
        for note_id, text in plain.items():
            note = self.notes.get(note_id)
            if note is None:
                continue
            note.password = vault.seal(text, note_id)
            note.password_plain = text
            count += 1
        if count:
            self.save()
        return count

    def plaintext_password_count(self) -> int:
        """还有多少条密码是明文（既不是空、也不是密文、也没在内存里解锁）。"""
        count = 0
        for note in self.notes.values():
            value = note.password
            if value and not value.startswith("HLP1:"):
                count += 1
        return count

    def drop_sealed_passwords(self) -> int:
        """清空所有已加密的密码（忘了解析密码时的救命通道）。

        返回清掉几条。正文、账号名、备注都不动——只有密码本身没了。
        """
        from .secrets import PREFIX as SEALED_PREFIX

        count = 0
        for note in self.notes.values():
            if note.password and note.password.startswith(SEALED_PREFIX):
                note.password = ""
                count += 1
            note.password_plain = ""
        if count:
            self.save()
        return count

    def set_note_password(self, note_id: str, plain: str, vault) -> None:
        """写入一条笔记的密码：有密钥就加密存，没解锁就拒绝（不落明文）。"""
        note = self.notes.get(note_id)
        if note is None:
            return
        if not plain:
            note.password = ""
            note.password_plain = ""
            return
        note.password = vault.seal(plain, note_id)
        note.password_plain = plain

    def sorted_topics(self, state: str = "active") -> list[Topic]:
        ts = [t for t in self.topics.values() if t.state == state]
        ts.sort(key=lambda t: (t.order, t.created_at))
        return ts

    def topic_notes(self, topic_id: str | None, state: str = "active", order: str = "updated") -> list[Note]:
        out = [n for n in self.notes.values() if n.state == state and (topic_id is None or n.topic_id == topic_id)]
        self.sort_notes(out, order)
        return out

    def sort_notes(self, notes: list[Note], order: str = "updated") -> None:
        """就地排序，标题用中文拼音序（见 compare_zh）。"""
        if order == "title":
            title_key = functools.cmp_to_key(compare_zh)

            def key(note):
                body = "" if note.title and note.title.strip() else self.content(note.id)
                return (not note.pinned_at, title_key(note.display_title(body)), note.id)

            notes.sort(key=key)
        else:
            notes.sort(key=lambda n: n.sort_key(order))

    def note_counts(self, state: str = "active") -> dict[str, int]:
        """各主题下的笔记数；state 默认只数正常笔记，归档主题要看 archived。"""
        counts: dict[str, int] = {}
        for n in self.notes.values():
            if n.state == state:
                counts[n.topic_id] = counts.get(n.topic_id, 0) + 1
        return counts

    def sorted_notes(self, state: str = "active", topic_id: str | None = None, order: str = "updated") -> list[Note]:
        out = [n for n in self.notes.values() if n.state == state and (topic_id is None or n.topic_id == topic_id)]
        self.sort_notes(out, order)
        return out

    def search(self, query: str, state: str = "active", pool: list[Note] | None = None) -> list[Note]:
        q = (query or "").strip().lower()
        if not q:
            return []
        terms = [t for t in re.split(r"\s+", q) if t]
        hits = []
        for n in pool if pool is not None else self.notes.values():
            if pool is None and n.state != state:
                continue
            metadata = " ".join((
                n.title or "", n.description or "", n.url or "", n.account or "",
                n.remark or "", " ".join(n.tags),
            )).lower()
            missing = [term for term in terms if term not in metadata]
            if missing:
                searchable = self._search_body(self.content(n.id))
                if any(term not in searchable for term in missing):
                    continue
            hits.append(n)
        # Keep the old view's pinned tie-break without sorting every note before filtering.
        hits.sort(key=lambda n: (-parse_iso(n.updated_at or n.created_at), pool is None and not n.pinned_at))
        return hits

    # ---------- 变更 ----------
    def new_id(self) -> str:
        return str(uuid.uuid4())

    def _new_topic(self, name: str) -> Topic:
        order = max((t.order for t in self.topics.values()), default=0.0) + 1.0
        stamp = now_iso()
        return Topic(id=self.new_id(), name=name.strip() or "未命名主题", created_at=stamp, updated_at=stamp, order=order)

    def add_topic(self, name: str) -> Topic:
        topic = self._new_topic(name)
        self.restore(Snapshot(topics={topic.id: topic.to_json()}), topic_ids=[topic.id])
        return self.topics[topic.id]

    def rename_topic(self, topic_id: str, name: str) -> None:
        t = self.topics.get(topic_id)
        if not t:
            return
        previous = t.name, t.updated_at
        t.name = name.strip() or t.name
        t.updated_at = now_iso()
        try:
            self.save()
        except Exception:
            t.name, t.updated_at = previous
            raise

    @contextmanager
    def _topic_change(self, topic: Topic):
        """Keep topic and note objects consistent when the index cannot be saved."""
        previous = topic.state, topic.archived_at, topic.deleted_at, topic.updated_at, topic.order
        children = [note for note in self.notes.values() if note.topic_id == topic.id]
        original = [(note, note.state, note.archived_at, note.deleted_at) for note in children]
        try:
            yield children
            self.save()
        except Exception:
            topic.state, topic.archived_at, topic.deleted_at, topic.updated_at, topic.order = previous
            for note, state, archived, deleted in original:
                note.state, note.archived_at, note.deleted_at = state, archived, deleted
            raise

    def archive_topic(self, topic_id: str, archived: bool = True) -> None:
        topic = self.topics.get(topic_id)
        target = "archived" if archived else "active"
        if topic is None or topic.state not in ("active", "archived") or topic.state == target:
            return
        with self._topic_change(topic) as children:
            topic.state = target
            topic.updated_at = now_iso()
            topic.archived_at = topic.updated_at if archived else None
            for note in children:
                if note.state == "trash":
                    continue
                if archived and note.state == "archived" and not note.archived_at:
                    note.archived_at = topic.updated_at
                if archived or not note.archived_at:
                    # A note's own archive timestamp survives changes to its topic.
                    note.state = target

    def delete_topic(self, topic_id: str, hard: bool = False) -> None:
        if hard:
            self.purge_topic(topic_id)
            return
        t = self.topics.get(topic_id)
        if not t or t.state == "trash":
            return
        with self._topic_change(t) as children:
            # Existing libraries identify a batch by its millisecond UTC stamp.
            # A note deleted independently in the same tick must stay in trash.
            used = {note.deleted_at for note in children if note.state == "trash"}
            stamp = now_iso()
            while stamp in used:
                instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                stamp = to_iso(instant + timedelta(milliseconds=1))
            if t.state == "archived" and not t.archived_at:
                t.archived_at = stamp
            t.state = "trash"
            t.deleted_at = stamp
            for note in children:
                if note.state != "trash":
                    note.state = "trash"
                    note.deleted_at = stamp

    def trashed_topics(self) -> list[Topic]:
        """回收站里的主题，最近删的在前。"""
        ts = [t for t in self.topics.values() if t.state == "trash"]
        ts.sort(key=lambda t: t.deleted_at or "", reverse=True)
        return ts

    def topic_note_count(self, topic_id: str, state: str | None = None) -> int:
        return sum(
            1 for n in self.notes.values()
            if n.topic_id == topic_id and (state is None or n.state == state)
        )

    def restore_topic(self, topic_id: str) -> int:
        """恢复主题；当初跟着主题一起进回收站的笔记也一并恢复，返回恢复的笔记数。"""
        t = self.topics.get(topic_id)
        if not t or t.state != "trash":
            return 0
        stamp = t.deleted_at
        restored = 0
        with self._topic_change(t) as children:
            t.state = "archived" if t.archived_at else "active"
            t.deleted_at = None
            t.updated_at = now_iso()
            # 回收站期间列表可能重新排过，恢复到末尾。
            others = [x.order for x in self.topics.values() if x.state != "trash" and x.id != topic_id]
            t.order = (max(others) + 1) if others else 0.0
            for note in children:
                if stamp and note.state == "trash" and note.deleted_at == stamp:
                    note.state = "archived" if (t.state == "archived" or note.archived_at) else "active"
                    note.deleted_at = None
                    restored += 1
        return restored

    def purge_topic(self, topic_id: str) -> int:
        """彻底删掉主题与它名下所有笔记（含回收站），返回删掉的笔记数。"""
        if topic_id not in self.topics:
            return 0
        ids = [n.id for n in self.notes.values() if n.topic_id == topic_id]
        return self._purge_notes(ids, topic_id=topic_id)

    def reorder_topics(self, ordered_ids: list[str]) -> None:
        previous = {tid: self.topics[tid].order for tid in ordered_ids if tid in self.topics}
        try:
            for i, tid in enumerate(ordered_ids):
                if tid in previous:
                    self.topics[tid].order = float(i)
            self.save()
        except Exception:
            for tid, order in previous.items():
                self.topics[tid].order = order
            raise

    def add_note(self, topic_id: str, type: str = "note", content: str = "", title: str | None = None) -> Note:
        draft = Note(id="", topic_id=topic_id, type=type, title=title)
        return self.add_notes(topic_id, [(draft, content)])[0]

    def add_notes(self, topic_id: str | None, drafts: list[tuple[Note, str]], *, vault=None) -> list[Note]:
        """新建、复制和拖入共用一次提交。首个主题也随笔记一起落盘。"""
        if not drafts:
            return []
        stamp = now_iso()
        target = Snapshot()
        if topic_id is None:
            topic = self._new_topic("我的笔记")
            topic_id = topic.id
            target.topics[topic_id] = topic.to_json()
        else:
            topic = self.topics.get(topic_id)
            if topic is not None:
                target.topics[topic_id] = {"updated_at": stamp}
        order = max((n.order for n in self.notes.values() if n.topic_id == topic_id), default=0.0)
        state = "archived" if topic and topic.state == "archived" else "active"
        for source, content in drafts:
            order += 1
            note = Note(
                id=self.new_id(), topic_id=topic_id, type=source.type, state=state, order=order,
                created_at=stamp, updated_at=stamp, title=source.title, color=source.color,
                url=source.url, description=source.description, images=source.images, date=source.date,
                account=source.account, remark=source.remark, tags=source.tags,
            )
            if source.password:
                # 账号密文绑定笔记 ID。仅通过已解锁的密码库为副本重新封装。
                if vault is None or not vault.unlocked:
                    raise OSError("请先解锁账号密码")
                from .secrets import looks_sealed
                value = vault.unseal(source.password, source.id) if looks_sealed(source.password) else source.password
                note.password = vault.seal(value, note.id)
            target.notes[note.id] = note.to_json()
            target.contents[note.id] = content
        self.restore(target, target.notes, target.topics)
        return [self.notes[nid] for nid in target.notes]

    def update_note(self, note: Note) -> None:
        self.notes[note.id] = note
        note.updated_at = now_iso()
        self._touch_topic(note.topic_id)
        self.save()

    def _touch_topic(self, topic_id: str) -> None:
        t = self.topics.get(topic_id)
        if t:
            t.updated_at = now_iso()

    def purge_trash(self, days: int = 30) -> int:
        """彻底删掉回收站里躺了超过 days 天的笔记；days<=0 表示不清理。"""
        if days <= 0:
            return 0
        cutoff = time.time() - days * 86400
        gone = [
            n.id
            for n in self.notes.values()
            if n.state == "trash" and 0 < parse_iso(n.deleted_at or n.updated_at) < cutoff
        ]
        return self._purge_notes(gone)

    def _purge_notes(self, note_ids, *, topic_id: str | None = None) -> int:
        """先提交一次索引。若写盘失败，正文和历史仍在原位。"""
        pending = {nid: self.notes[nid] for nid in note_ids if nid in self.notes}
        if not pending and topic_id is None:
            return 0
        count = len(pending)
        original = self.notes
        self.notes = {nid: note for nid, note in original.items() if nid not in pending}
        topic = self.topics.pop(topic_id) if topic_id is not None else None
        try:
            self.save()
        except Exception:
            self.notes = original
            if topic is not None:
                self.topics[topic.id] = topic
            raise
        for nid in list(pending):
            try:
                self.note_path(nid).unlink(missing_ok=True)
            except OSError:
                # 保留本次未能移除的条目，便于解除文件占用后重试。
                self.notes.update(pending)
                if topic is not None:
                    self.topics[topic.id] = topic
                self.save()
                raise
            del pending[nid]
            self._forget_body(nid)
            self.unreadable.discard(nid)
            try:
                self.history.drop(nid)
            except OSError:
                pass
        return count

    def delete_note(self, note_id: str, hard: bool = False) -> None:
        self.delete_notes([note_id], hard)

    def delete_notes(self, note_ids, hard: bool = False) -> int:
        """批量删除（只写一次盘）。"""
        if hard:
            return self._purge_notes(note_ids)
        deleted_at = now_iso()
        previous = []
        for note_id in dict.fromkeys(note_ids):
            note = self.notes.get(note_id)
            if not note or note.state == "trash":
                continue
            previous.append((note, note.state, note.deleted_at))
            note.state = "trash"
            note.deleted_at = deleted_at
        if previous:
            try:
                self.save()
            except OSError:
                for note, state, stamp in previous:
                    note.state, note.deleted_at = state, stamp
                raise
        return len(previous)

    def empty_trash(self) -> int:
        """清空回收站，返回彻底删除的条数（一次写盘）。"""
        ids = [x.id for x in self.notes.values() if x.state == "trash"]
        return self.delete_notes(ids, hard=True) if ids else 0

    def duplicate_groups(self, min_chars: int = 1) -> list[list[Note]]:
        """找「完全一样」的笔记，返回分组（每组按创建时间升序，组按条数降序）。

        判重口径与导入时自动去重一致（`note_fingerprint`）：类型、标题、正文、
        图片、链接、账号、日期都要一样才算重复 —— 只比正文会把
        「同一段正文，一条是文章、一条是便签」这种正常笔记误判成重复。
        正文为空的类型（图库、账号）不参与，回收站里的笔记不参与。
        """
        buckets: dict[str, list[Note]] = {}
        for note in self.notes.values():
            if note.state == "trash":
                continue
            content = self.content(note.id)
            if len((content or "").strip()) < min_chars:
                continue
            buckets.setdefault(note_fingerprint(note, content), []).append(note)
        groups = [g for g in buckets.values() if len(g) > 1]
        for g in groups:
            g.sort(key=lambda n: (n.created_at or "", n.id))
        groups.sort(key=lambda g: (-len(g), g[0].created_at or ""))
        return groups

    def inbox_topic_id(self) -> str:
        """找（或建）一个用来收留「主题已被删掉」的笔记的占位主题。"""
        for t in self.sorted_topics():
            if t.name == INBOX_TOPIC:
                return t.id
        return self.add_topic(INBOX_TOPIC).id

    def restore_note(self, note_id: str) -> None:
        self.restore_notes([note_id])

    def restore_notes(self, note_ids) -> int:
        notes = [self.notes[nid] for nid in dict.fromkeys(note_ids) if nid in self.notes]
        if not notes:
            return 0
        # 先处理缺失的主题，避免创建「未分类」时把恢复到一半的状态写盘。
        missing = {
            n.topic_id for n in notes
            if n.topic_id not in self.topics or self.topics[n.topic_id].state == "trash"
        }
        inbox = self.inbox_topic_id() if missing else None
        previous = [(n, n.topic_id, n.state, n.deleted_at) for n in notes]
        for note in notes:
            if inbox is not None and note.topic_id in missing:
                note.topic_id = inbox
            archived = note.archived_at or self.topics[note.topic_id].state == "archived"
            note.state = "archived" if archived else "active"
            note.deleted_at = None
        try:
            self.save()
        except OSError:
            for note, topic_id, state, deleted_at in previous:
                note.topic_id, note.state, note.deleted_at = topic_id, state, deleted_at
            raise
        return len(notes)

    def archive_note(self, note_id: str, archived: bool = True) -> None:
        self.archive_notes([note_id], archived)

    def _follow_topic_state(self, note: Note, topic: Topic) -> None:
        """让笔记的归档状态跟着目标主题走（拖到归档主题就归档，拖回就恢复）。"""
        if topic.state == "archived" and note.state == "active":
            note.state = "archived"
        elif topic.state == "active" and note.state == "archived" and not note.archived_at:
            note.state = "active"

    def move_note(self, note_id: str, topic_id: str) -> None:
        self.move_notes([note_id], topic_id)

    def move_notes(self, note_ids, topic_id: str) -> int:
        """批量移动到主题，返回实际移动的条数（只存一次盘）。"""
        topic = self.topics.get(topic_id)
        if topic is None or topic.state == "trash":
            return 0
        previous = []
        stamp = now_iso()
        for nid in dict.fromkeys(note_ids):
            n = self.notes.get(nid)
            if not n or n.state == "trash" or n.topic_id == topic_id:
                continue
            previous.append((n, n.topic_id, n.updated_at, n.state, n.archived_at))
            n.topic_id = topic_id
            n.updated_at = stamp
            # 目标主题是归档的，笔记跟着归档；拖回正常主题就恢复
            self._follow_topic_state(n, topic)
        if previous:
            try:
                self.save()
            except OSError:
                for n, original, updated, state, archived in previous:
                    n.topic_id, n.updated_at, n.state, n.archived_at = original, updated, state, archived
                raise
        return len(previous)

    def toggle_pin(self, note_id: str) -> None:
        note = self.notes.get(note_id)
        if note is not None:
            self.pin_notes([note_id], not note.pinned_at)

    def archive_notes(self, note_ids, archived: bool = True) -> int:
        """手动归档时间和归档状态一起写入，失败时一起恢复。"""
        stamp = now_iso() if archived else None
        target = "archived" if archived else "active"
        fields = {}
        for nid in note_ids:
            note = self.notes.get(nid)
            if not note or note.state in ("trash", target):
                continue
            topic = self.topics.get(note.topic_id)
            if not archived and topic is not None and topic.state == "archived":
                continue
            fields[nid] = {"state": target, "archived_at": stamp}
        self.restore(Snapshot(notes=fields), fields)
        return len(fields)

    def pin_notes(self, note_ids, pinned: bool = True) -> int:
        """批量置顶或取消，保留原本已置顶的时间。"""
        stamp = now_iso() if pinned else None
        fields = {
            nid: {"pinned_at": stamp}
            for nid in note_ids if nid in self.notes and bool(self.notes[nid].pinned_at) != pinned
        }
        self.restore(Snapshot(notes=fields), fields)
        return len(fields)

    def set_reminder(self, note_id: str, when_iso: str | None) -> None:
        """设置/清除笔记提醒。when_iso 为 None 表示清除。"""
        if note_id in self.notes:
            self.restore(Snapshot(notes={note_id: {"remind_at": when_iso}}), [note_id])

    def apply_note_action(self, ids, kind: str, value=None) -> int:
        """卡片和编辑页共用的单次提交，返回发生变化的条数。"""
        if kind in ("pin", "unpin"):
            return self.pin_notes(ids, kind == "pin")
        if kind in ("archive", "unarchive"):
            return self.archive_notes(ids, kind == "archive")
        if kind == "restore":
            return self.restore_notes(ids)
        if kind in ("delete", "purge"):
            return self.delete_notes(ids, hard=kind == "purge")
        if kind == "move":
            return self.move_notes(ids, value)
        if kind == "color":
            fields = {nid: {"color": value} for nid in ids if nid in self.notes and self.notes[nid].color != value}
            self.restore(Snapshot(notes=fields), fields)
            return len(fields)
        if kind == "reminder":
            nid, = ids
            if nid in self.notes and self.notes[nid].remind_at != value:
                self.set_reminder(nid, value)
                return 1
            return 0
        raise ValueError(f"未知的笔记操作 {kind}")

    def due_reminders(self, now: float | None = None) -> list[Note]:
        """取出已到时间、还没提醒过的笔记，并把 remind_at 清空（只提醒一次）。"""
        now = time.time() if now is None else now
        out = []
        for n in self.notes.values():
            if n.state != "active" or not n.remind_at:
                continue
            if parse_iso(n.remind_at) <= now:
                out.append(n)
                n.remind_at = None
        if out:
            self.save()
        return out

    def upcoming_reminders(self, limit: int = 200) -> list[Note]:
        now = time.time()
        items = [n for n in self.notes.values() if n.state == "active" and n.remind_at and parse_iso(n.remind_at) > now]
        items.sort(key=lambda n: parse_iso(n.remind_at))
        return items[:limit]

    def toggle_color(self, note_id: str, color: str | None) -> None:
        self.apply_note_action([note_id], "color", color)

    def touch(self, note_id: str) -> None:
        """更新笔记的修改时间。"""
        n = self.notes.get(note_id)
        if n:
            n.updated_at = now_iso()
            self._touch_topic(n.topic_id)

    @property
    def meta_path(self) -> Path:
        return self.json_path

    # ---------- 附件 ----------
    def import_attachment(self, src: str | os.PathLike) -> str:
        """把外部文件复制进 attachments/，返回应用内相对路径。"""
        src = Path(src)
        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d%H%M%S")
        # 独占创建，避免同时导入同名文件时覆盖前一个副本。
        number = 0
        with src.open("rb") as source:
            while True:
                prefix = f"{stamp}__{number}__" if number else f"{stamp}__"
                dst = self.attachment_path(prefix + src.name)
                try:
                    output = dst.open("xb")
                    break
                except FileExistsError:
                    number += 1
            try:
                with output:
                    shutil.copyfileobj(source, output)
            except OSError:
                dst.unlink(missing_ok=True)
                raise
        return f"attachments/{dst.name}"

    def _attachment_files(self) -> dict[str, Path]:
        if not self.attachments_dir.is_dir():
            return {}
        return {p.name.casefold(): p for p in self.attachments_dir.iterdir()
                if p.is_file() and not p.is_symlink()}

    @staticmethod
    def _references(content, images, description, available):
        names = {Path(image.replace("\\", "/")).name for image in images}
        names.update(attachment_names(content, available))
        if description:
            names.update(attachment_names(description, available))
        return names

    def referenced_attachments(self) -> set[str]:
        """当前正文、说明和图库使用的附件，含归档和回收站。"""
        available = {key: path.name for key, path in self._attachment_files().items()}
        return self._current_references(available)

    def _current_references(self, available):
        used = set()
        for note in self.notes.values():
            used.update(self._references(self.content(note.id), note.images, note.description, available))
        return used

    def audit(self, *, snapshots=()) -> dict:
        """检查当前引用，保留历史版本、撤销与重做仍能恢复的附件。"""
        files = self._attachment_files()
        available = {key: path.name for key, path in files.items()}
        bodies = {p.name.casefold() for p in self.notes_dir.iterdir()} if self.notes_dir.is_dir() else set()
        missing_md = [(n.id, n.display_title(self.content(n.id)) or "（空白笔记）")
                      for n in self.notes.values() if f"{n.id}.md".casefold() not in bodies]
        current = self._current_references(available)
        missing = sorted(name for name in current if name.casefold() not in files)
        used = {name.casefold() for name in current}
        incomplete = bool(self.load_error or self.unreadable or self.bad_files or missing_md)

        def protect(content, fields):
            refs = self._references(content, fields.get("images", []), fields.get("description"), available)
            used.update(name.casefold() for name in refs)

        if files.keys() - used:
            try:
                for data in self.history.iter_snapshots():
                    protect(data.get("content", ""), data.get("fields", {}))
                for snapshot in snapshots:
                    for nid, fields in snapshot.notes.items():
                        protect(snapshot.contents.get(nid, ""), fields)
            except (OSError, ValueError, TypeError, AttributeError, VaultError):
                incomplete = True

        return {
            "missing_md": missing_md,
            "missing_attachments": missing,
            "unused_attachments": sorted(files[key].name for key in files.keys() - used),
            "incomplete": incomplete,
            "notes": len(self.notes),
            "attachments": len(files),
        }

    def unused_attachments(self, *, snapshots=()) -> list[str]:
        report = self.audit(snapshots=snapshots)
        return [] if report["incomplete"] else report["unused_attachments"]

    def purge_attachments(self, names: list[str], *, snapshots=()) -> int:
        """确认框打开期间可能有新的引用，只删除仍未使用的原候选文件。"""
        candidates = set(names).intersection(self.unused_attachments(snapshots=snapshots))
        if not candidates:
            return 0
        # 资料目录也允许外部编辑。删除前核对磁盘正文，覆盖窗口打开后新增的引用。
        available = {key: path.name for key, path in self._attachment_files().items()}
        try:
            for path in self.notes_dir.glob("*.md"):
                candidates.difference_update(attachment_names(self._load_text(path), available))
                if not candidates:
                    return 0
        except (OSError, ValueError, VaultError):
            return 0
        count = 0
        for name in candidates:
            path = self.attachment_path(name)
            try:
                if path.is_file() and not path.is_symlink():
                    path.unlink()
                    count += 1
            except OSError:
                pass
        return count

    def attachment_abspath(self, rel: str) -> Path:
        rel = rel.replace("\\", "/")
        if rel.startswith("attachments/"):
            return self.root / rel
        return self.attachments_dir / Path(rel).name
