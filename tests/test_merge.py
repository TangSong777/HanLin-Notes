"""云同步的三方合并：只本机改、只云端改、两边都改、删除让步、附件并集。"""
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, ".")
from timodesk.merge import (  # noqa: E402
    MergeReport,
    content_sha,
    merge_into,
    signature,
)
from timodesk.store import Library  # noqa: E402

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


def iso(offset=0):
    when = datetime.now(timezone.utc) + timedelta(seconds=offset)
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


ROOT = Path("worklib_merge")
shutil.rmtree(ROOT, ignore_errors=True)
ROOT.mkdir()


def fresh(name):
    """每次建一个 base 库，并复制出 local / remote 两份。"""
    base = Library(ROOT / name / "base").load()
    topic = base.add_topic("主题甲")
    notes = [base.add_note(topic.id, "note", f"原始内容{i}") for i in (1, 2, 3)]
    base.save()
    local_dir = ROOT / name / "local"
    remote_dir = ROOT / name / "remote"
    shutil.copytree(ROOT / name / "base", local_dir)
    shutil.copytree(ROOT / name / "base", remote_dir)
    return topic, notes, Library(local_dir).load(), Library(remote_dir).load(), local_dir, remote_dir


# 1. 指纹与正文摘要
topic, notes, local, remote, local_dir, remote_dir = fresh("t1")
n1, n2, n3 = notes
sig_a = signature(local.notes[n1.id], content_sha(local_dir, n1.id))
sig_b = signature(remote.notes[n1.id], content_sha(remote_dir, n1.id))
check("同一份笔记指纹相同", sig_a == sig_b)
check("正文 sha 与文件一致",
      content_sha(local_dir, n1.id) == __import__("hashlib").sha256(
          (local_dir / "notes" / f"{n1.id}.md").read_bytes()).hexdigest())
check("内容不同指纹不同", sig_a != signature(local.notes[n1.id], content_sha(local_dir, n2.id)))
check("summary 无改动时给中文兜底", MergeReport().summary() == "两边内容一致")

# 2. 只云端改 → 采用云端
remote.set_content(n1.id, "云端改的")
remote.notes[n1.id].updated_at = iso(60)
remote.save()
report = merge_into(local, remote_dir, ROOT / "t1" / "base")
check("只云端改 → 用云端那版", local.content(n1.id) == "云端改的")
check("只云端改 → 不产生副本", report.conflicts == 0)

# 3. 只本机改 → 保留本机
topic, notes, local, remote, local_dir, remote_dir = fresh("t3")
n1, n2, n3 = notes
local.set_content(n2.id, "本机改的")
local.notes[n2.id].updated_at = iso(60)
local.save()
report = merge_into(local, remote_dir, ROOT / "t3" / "base")
check("只本机改 → 保留本机那版", local.content(n2.id) == "本机改的")
check("只本机改 → 计入保留条数", report.note_kept >= 1 and report.conflicts == 0)

# 4. 两边都改 → 较新的留原 id，较旧的存副本
topic, notes, local, remote, local_dir, remote_dir = fresh("t4")
n1, n2, n3 = notes
local.set_content(n1.id, "本机版本")
local.notes[n1.id].updated_at = iso(10)
local.save()
remote.set_content(n1.id, "云端版本")
remote.notes[n1.id].updated_at = iso(90)
remote.save()
report = merge_into(local, remote_dir, ROOT / "t4" / "base")
copies = [n for n in local.notes.values() if "冲突" in (n.title or "")]
check("冲突：较新的云端版留在原 id", local.content(n1.id) == "云端版本")
check("冲突：较旧的本机版成为独立笔记", any(local.content(c.id) == "本机版本" for c in copies))
check("冲突：副本标题带标记与时间",
      bool(copies) and "（冲突" in copies[0].title and copies[0].title.endswith("）"))
check("冲突：报告计数与列表一致", report.conflicts == 1 and len(report.copies) == 1)
check("冲突：副本落回同一主题（没被丢进未分类）",
      copies and local.topics[copies[0].topic_id].name == "主题甲")
check("冲突：两边内容都没丢",
      {local.content(n1.id)} | {local.content(c.id) for c in copies} == {"云端版本", "本机版本"})

# 5. 云端删、本机没动 → 跟随删除
topic, notes, local, remote, local_dir, remote_dir = fresh("t5")
n1, n2, n3 = notes
del remote.notes[n2.id]
remote.note_path(n2.id).unlink()
remote.save()
report = merge_into(local, remote_dir, ROOT / "t5" / "base")
check("云端删、本机没动 → 跟随删除", n2.id not in local.notes)
check("跟随删除计入 note_removed", report.note_removed == 1)

# 6. 云端删、本机改过 → 保留（删除让步）
topic, notes, local, remote, local_dir, remote_dir = fresh("t6")
n1, n2, n3 = notes
local.set_content(n2.id, "本机的改动")
local.notes[n2.id].updated_at = iso(30)
local.save()
del remote.notes[n2.id]
remote.note_path(n2.id).unlink()
remote.save()
report = merge_into(local, remote_dir, ROOT / "t6" / "base")
check("云端删、本机改过 → 保留", n2.id in local.notes and local.content(n2.id) == "本机的改动")
check("保留时计入 note_kept", report.note_kept >= 1)

# 7. 云端新增 / 本机新增
topic, notes, local, remote, local_dir, remote_dir = fresh("t7")
n1, n2, n3 = notes
new_remote = remote.add_note(topic.id, "note", "云端新建的")
local.save()
remote.save()
report = merge_into(local, remote_dir, ROOT / "t7" / "base")
check("云端新增 → 合并进来", new_remote.id in local.notes and local.content(new_remote.id) == "云端新建的")
check("云端新增计入 note_added", report.note_added == 1)

topic, notes, local, remote, local_dir, remote_dir = fresh("t8")
n1, n2, n3 = notes
new_local = local.add_note(topic.id, "note", "本机新建的")
local.save()
report = merge_into(local, remote_dir, ROOT / "t8" / "base")
check("本机新增 → 不被云端冲掉", new_local.id in local.notes)

# 9. 没有基准快照时也不丢内容
topic, notes, local, remote, local_dir, remote_dir = fresh("t9")
n1, n2, n3 = notes
local.set_content(n1.id, "本机版")
local.notes[n1.id].updated_at = iso(10)
local.save()
remote.set_content(n1.id, "云端版")
remote.notes[n1.id].updated_at = iso(90)
remote.save()
report = merge_into(local, remote_dir, None)
check("无基准：较新者胜出", local.content(n1.id) == "云端版")
check("无基准：另一版仍留副本",
      any(local.content(c.id) == "本机版" for c in local.notes.values() if "冲突" in (c.title or "")))

# 10. 主题：云端把主题归档，本机没动 → 跟随；两边都改 → 取更活跃状态
topic, notes, local, remote, local_dir, remote_dir = fresh("t10")
n1, n2, n3 = notes
remote.topics[topic.id].state = "archived"
remote.topics[topic.id].archived_at = iso(50)
remote.save()
merge_into(local, remote_dir, ROOT / "t10" / "base")
check("主题：云端归档、本机没动 → 跟随归档", local.topics[topic.id].state == "archived")

topic, notes, local, remote, local_dir, remote_dir = fresh("t11")
n1, n2, n3 = notes
new_topic = remote.add_topic("云端新主题")
remote.save()
merge_into(local, remote_dir, ROOT / "t11" / "base")
check("主题：云端新建 → 合并进来", new_topic.id in local.topics)

# 12. 附件与历史取并集
topic, notes, local, remote, local_dir, remote_dir = fresh("t12")
n1, n2, n3 = notes
remote.attachments_dir.mkdir(parents=True, exist_ok=True)
(remote.attachments_dir / "remote-only.txt").write_text("cloud", encoding="utf-8")
local.attachments_dir.mkdir(parents=True, exist_ok=True)
(local.attachments_dir / "local-only.txt").write_text("mine", encoding="utf-8")
remote.save()
local.save()
report = merge_into(local, remote_dir, ROOT / "t12" / "base")
check("附件：云端独有的被拷进来", (local.attachments_dir / "remote-only.txt").exists())
check("附件：本机独有的没被删", (local.attachments_dir / "local-only.txt").exists())
check("附件：报告计数", report.attachments_added == 1)

# 13. 合并后悬空 topic_id 落到「（未分类）」
topic, notes, local, remote, local_dir, remote_dir = fresh("t13")
n1, n2, n3 = notes
remote.notes[n1.id].topic_id = "不存在的主题"
remote.notes[n1.id].updated_at = iso(70)
remote.save()
merge_into(local, remote_dir, ROOT / "t13" / "base")
check("悬空主题落到未分类", local.topics[local.notes[n1.id].topic_id].name == "（未分类）")

# 14. 副本是普通笔记（可编辑、计入总数）
topic, notes, local, remote, local_dir, remote_dir = fresh("t14")
n1, n2, n3 = notes
local.set_content(n1.id, "本机")
local.notes[n1.id].updated_at = iso(5)
local.save()
remote.set_content(n1.id, "云端")
remote.notes[n1.id].updated_at = iso(95)
remote.save()
before = len(local.notes)
merge_into(local, remote_dir, ROOT / "t14" / "base")
check("冲突使笔记总数 +1", len(local.notes) == before + 1)
check("副本 state 是 active",
      all(n.state == "active" for n in local.notes.values() if "冲突" in (n.title or "")))

# 15. 重载后结果不变（已落盘）
reloaded = Library(local_dir).load()
check("合并结果已写盘", len(reloaded.notes) == len(local.notes)
      and reloaded.content(n1.id) == local.content(n1.id))

# 16. 无改动时 changed 为假
topic, notes, local, remote, local_dir, remote_dir = fresh("t16")
report = merge_into(local, remote_dir, ROOT / "t16" / "base")
check("两边一致 → 无改动", report.changed is False and report.summary() == "两边内容一致")

print(f"\n{ok}/{total} PASS")
shutil.rmtree(ROOT, ignore_errors=True)
sys.exit(0 if ok == total else 1)
