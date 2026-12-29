"""把云端提交合并进本地库，而不是整库覆盖。

`SyncClient.pull()` 原先的做法是「下载完整提交 → 原子换目录」：本地没上传的
改动会被留在 `.sync-backup-*` 里，界面上一看就是「我这边的改动没了」。这里改成
按笔记 id 做三方合并（基准 = 上次同步的那个提交）：

* 只有云端改过 → 用云端那版
* 只有本机改过 → 保留本机那版
* 两边都改过 → 按 ``updated_at`` 留下较新的，较旧的一版另存为「冲突副本」，
  副本是可正常编辑的普通笔记，不再藏在备份目录里
* 一边删、一边没动 → 跟随删除；一边删、一边改 → 保留改动（删除让步）
* 附件与历史版本按路径取并集

比较「改没改过」用的是正文的 sha256（与同步清单同口径），所以基准快照只需要
`library.json` + `notes/*.md`，不必把几十兆附件也拉下来。

合并只读写本地库目录，不碰网络；调用方负责把结果推回服务器。
"""

from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import dataclass, field, replace
from hashlib import sha256
from itertools import count
from pathlib import Path

from .store import Library, Note, Topic, now_iso, parse_iso
from .transfer import file_digest, mapped_name, rewrite_links

CONFLICT_MARK = "（冲突"


@dataclass
class MergeReport:
    """合并结果统计，给界面与日志用。"""

    topics_added: int = 0
    topics_removed: int = 0
    note_added: int = 0
    note_updated: int = 0
    note_removed: int = 0
    note_kept: int = 0
    conflicts: int = 0
    copies: list[str] = field(default_factory=list)
    attachments_added: int = 0
    history_added: int = 0

    @property
    def changed(self) -> bool:
        return bool(
            self.topics_added or self.topics_removed or self.note_added
            or self.note_updated or self.note_removed or self.attachments_added
            or self.history_added
        )

    def summary(self) -> str:
        parts = []
        if self.note_added:
            parts.append(f"云端新增 {self.note_added} 条")
        if self.note_updated:
            parts.append(f"云端更新 {self.note_updated} 条")
        if self.note_removed:
            parts.append(f"跟随云端删除 {self.note_removed} 条")
        if self.note_kept:
            parts.append(f"保留本机改动 {self.note_kept} 条")
        if self.conflicts:
            parts.append(f"两边都改的 {self.conflicts} 条各留一份")
        if self.attachments_added:
            parts.append(f"新增附件 {self.attachments_added} 个")
        return "，".join(parts) or "两边内容一致"


def _date_key(value) -> str:
    if not value:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


def content_sha(root, note_id: str) -> str:
    """正文文件的 sha256，与同步清单里的口径一致（UTF-8 / LF）。"""
    path = Path(root) / "notes" / f"{note_id}.md"
    try:
        return sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def signature(note: Note, content_key: str) -> tuple:
    """一条笔记「长什么样」的完整指纹；content_key 传正文 sha256。"""
    return (
        note.type,
        (note.title or "").strip(),
        content_key,
        (note.description or "").strip(),
        note.url or "",
        note.account or "",
        note.password or "",
        note.remark or "",
        tuple(note.images or ()),
        _date_key(note.date),
        note.state,
        note.color or "",
        note.pinned_at or "",
        note.topic_id or "",
    )


def _topic_key(topic: Topic) -> tuple:
    return (
        topic.name,
        topic.state,
        topic.mode,
        bool(topic.locked),
        float(topic.order or 0),
    )


def _most_active(*states: str) -> str:
    order = {"active": 0, "archived": 1, "trash": 2}
    return min(states, key=lambda s: order.get(s, 3))


def _new_id() -> str:
    return str(uuid.uuid4())


def _read_note(root, note_id: str) -> tuple[str, str]:
    path = Path(root) / "notes" / f"{note_id}.md"
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return "", ""
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"), sha256(raw).hexdigest()


def _copy_note(note: Note, *, stamp: str, topic_id: str, preview: str = "") -> Note:
    """把一版内容另存成独立笔记（标题带「冲突」与时间）。"""
    base_title = (note.title or "").strip()
    if not base_title:
        first = preview.strip().splitlines()
        base_title = first[0][:24] if first else "笔记"
    label = stamp[5:16].replace("T", " ") if len(stamp) >= 16 else ""
    return Note(
        id=_new_id(),
        topic_id=topic_id,
        type=note.type,
        state="active",
        title=f"{base_title}{CONFLICT_MARK} {label}）" if label else f"{base_title}{CONFLICT_MARK}）",
        color=note.color,
        created_at=note.created_at or now_iso(),
        updated_at=now_iso(),
        url=note.url,
        description=note.description,
        images=list(note.images or ()),
        account=note.account,
        password=note.password,
        remark=note.remark,
        date=dict(note.date) if note.date else None,
        tags=list(note.tags or ()),
        remind_at=None,
    )


def _ensure_topic(lib: Library, topic_id: str | None) -> str:
    if topic_id and topic_id in lib.topics and lib.topics[topic_id].state != "trash":
        return topic_id
    return lib.inbox_topic_id()


class _AttachmentNames:
    """Map remote references only. Keep Markdown prefixes and URL escaping intact."""

    def __init__(self, names: dict[str, str]):
        self.names = {name.casefold(): value for name, value in names.items()}

    def path(self, name: str) -> str:
        if not name.startswith("attachments/"):
            return name
        return "attachments/" + mapped_name(name[12:], self.names, folded=True)

    def text(self, text: str) -> str:
        if not self.names or not text:
            return text

        return rewrite_links(text, self.names, prefix=None, folded=True)

    def history(self, data: bytes) -> bytes:
        if not self.names:
            return data
        try:
            record = json.loads(data)
        except (ValueError, UnicodeError):
            return data
        if not isinstance(record, dict):
            return data
        fields = record.get("fields")
        changed = False
        for target, key in ((record, "content"), (fields, "description")):
            if isinstance(target, dict) and isinstance(target.get(key), str):
                updated = self.text(target[key])
                changed |= updated != target[key]
                target[key] = updated
        if isinstance(fields, dict) and isinstance(fields.get("images"), list):
            images = [self.path(x) if isinstance(x, str) else x for x in fields["images"]]
            changed |= images != fields["images"]
            fields["images"] = images
        if not changed:
            return data
        return json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _union_dir(src: Path, dst: Path, report: MergeReport,
               history_names: _AttachmentNames | None = None) -> dict[str, str]:
    """Reserve original names first, then reuse or allocate a collision suffix."""
    renamed = {}
    files = sorted(p.relative_to(src) for p in src.rglob("*") if p.is_file())
    reserved = {p.as_posix().casefold() for p in files}
    for rel in files:
        item = src / rel
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = None
        if history_names is not None and history_names.names and item.suffix == ".json":
            data = history_names.history(item.read_bytes())
        if target.exists():
            digest = sha256(data).hexdigest() if data is not None else file_digest(item)
            if file_digest(target) == digest:
                continue
            for number in count(2):
                candidate = rel.with_name(f"{rel.stem}-{number}{rel.suffix}")
                if candidate.as_posix().casefold() in reserved:
                    continue
                target = dst / candidate
                if not target.exists() or file_digest(target) == digest:
                    renamed[rel.as_posix()] = candidate.as_posix()
                    break
            if target.exists():
                continue
        if data is None:
            shutil.copy2(item, target)
        else:
            target.write_bytes(data)
        if history_names is None:
            report.attachments_added += 1
        else:
            report.history_added += 1
    return renamed


def merge_into(
    local: Library,
    remote_root,
    base_root=None,
    *,
    now: str | None = None,
) -> MergeReport:
    """把 ``remote_root`` 合并进 ``local``（就地修改并保存）。

    ``base_root`` 是上次同步时的库快照（至少含 ``library.json`` 与 ``notes/``）。
    没有基准时退化成「谁新用谁、另一份留副本」——宁可多留一份，也不让任何一边的
    改动消失。
    """
    remote_root = Path(remote_root)
    remote = Library(remote_root).load()
    base = Library(Path(base_root)).load() if base_root is not None else None
    report = MergeReport()
    stamp = now or now_iso()

    # ---- 主题 ----
    for tid, rt in remote.topics.items():
        lt = local.topics.get(tid)
        if lt is None:
            local.topics[tid] = rt
            report.topics_added += 1
            continue
        bt = base.topics.get(tid) if base is not None else None
        if bt is not None:
            lk, rk, bk = _topic_key(lt), _topic_key(rt), _topic_key(bt)
            if lk == bk:
                if rk != bk:
                    local.topics[tid] = rt
                continue
            if rk == bk:
                continue
            if lk == rk:
                continue
        # 两边都动过（或没有基准）：取较新的那个，状态取更活跃的
        newer = rt if parse_iso(rt.updated_at) >= parse_iso(lt.updated_at) else lt
        merged = Topic(
            id=tid,
            name=newer.name,
            mode=newer.mode,
            locked=bool(newer.locked),
            state=_most_active(lt.state, rt.state),
            created_at=lt.created_at or rt.created_at,
            updated_at=newer.updated_at or lt.updated_at,
            deleted_at=newer.deleted_at,
            archived_at=newer.archived_at,
            order=float(newer.order or 0),
        )
        local.topics[tid] = merged

    if base is not None:
        for tid, bt in list(base.topics.items()):
            if tid in remote.topics:
                continue
            lt = local.topics.get(tid)
            if lt is not None and _topic_key(lt) == _topic_key(bt):
                # 云端删掉、本机没动过 → 跟随删除
                del local.topics[tid]
                report.topics_removed += 1

    # ---- 笔记 ----
    names = _AttachmentNames(_union_dir(remote.attachments_dir, local.attachments_dir, report))
    doomed: list[str] = []
    for nid, rn in remote.notes.items():
        remote_text, remote_hash = _read_note(remote_root, nid)
        if names.names:
            rn = replace(rn, images=[names.path(x) for x in rn.images or ()],
                         description=names.text(rn.description))
            mapped = names.text(remote_text)
            if mapped != remote_text:
                remote_text = mapped
                remote_hash = sha256(mapped.encode("utf-8")).hexdigest()
        ln = local.notes.get(nid)
        if ln is None:
            local.notes[nid] = rn
            local.set_content(nid, remote_text)
            report.note_added += 1
            continue

        ls = signature(ln, content_sha(local.root, nid))
        rs = signature(rn, remote_hash)
        if ls == rs:
            continue

        bn = base.notes.get(nid) if base is not None else None
        bs = signature(bn, content_sha(base.root, nid)) if bn is not None else None

        if bs is not None and ls == bs:
            # set_content 会使用当前字段保存旧正文的历史快照。
            local.set_content(nid, remote_text)
            local.notes[nid] = rn
            report.note_updated += 1
            continue
        if bs is not None and rs == bs:
            # 云端没动过 → 保留本机
            report.note_kept += 1
            continue

        # 两边都改过（或没有基准）：较新的留在原 id，较旧的一版存副本
        local_text = local.content(nid)          # 先取下来，下面可能覆盖
        local_is_newer = parse_iso(ln.updated_at) >= parse_iso(rn.updated_at)
        if local_is_newer:
            loser, loser_text = rn, remote_text
            report.note_kept += 1
        else:
            loser, loser_text = ln, local_text
            local.set_content(nid, remote_text)
            local.notes[nid] = rn
            report.note_updated += 1

        copy = _copy_note(loser, stamp=loser.updated_at or stamp,
                          topic_id=_ensure_topic(local, loser.topic_id), preview=loser_text)
        local.notes[copy.id] = copy
        local.set_content(copy.id, loser_text)
        report.conflicts += 1
        report.copies.append(copy.title)

    # 本地独有的笔记：默认保留；只有「云端删掉且本机没改过」才跟随删除
    for nid, ln in list(local.notes.items()):
        if nid in remote.notes:
            continue
        if base is None or nid not in base.notes:
            report.note_kept += 1
            continue
        if signature(ln, content_sha(local.root, nid)) == signature(
            base.notes[nid], content_sha(base.root, nid)
        ):
            doomed.append(nid)
        else:
            report.note_kept += 1

    if doomed:
        for nid in doomed:
            local.notes.pop(nid, None)
            local.note_path(nid).unlink(missing_ok=True)
            local._content.pop(nid, None)          # noqa: SLF001 - 与 store 内部缓存同步
            try:
                local.history.drop(nid)
            except OSError:
                pass
        report.note_removed += len(doomed)

    # 合并后仍指向已删主题的笔记落到「（未分类）」
    for note in local.notes.values():
        if note.topic_id not in local.topics or local.topics[note.topic_id].state == "trash":
            note.topic_id = _ensure_topic(local, None)

    _union_dir(remote_root / "history", local.root / "history", report, names)

    local.save()
    return report
