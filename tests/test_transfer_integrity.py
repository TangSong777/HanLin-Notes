"""Local note transfer keeps attachment identity and rolls back failed batches."""
import json
import os
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PyQt5.QtCore import QLockFile

from timodesk.exporter import (
    MARKDOWN_EXPORT_LOCK, export_markdown_note, export_markdown_tree, export_zip,
)
from timodesk.importer import import_export
from timodesk.store import Library


def files(root):
    return {file.relative_to(root).as_posix(): file.read_bytes()
            for file in root.rglob("*") if file.is_file()}


with TemporaryDirectory() as temp:
    root = Path(temp)
    source = Library(root / "source").load()
    topic = source.add_topic("测试")
    for name in ("sample.png", "duplicate.png"):
        source.attachment_path(name).write_bytes(b"new image")
        source.add_note(topic.id, "note", content=f"![图](attachments/{name})", title="图片")
    source.save()
    original_source = files(source.root)
    archive, counts = export_zip(source, root / "archive.zip")
    assert counts["attachments"] == counts["documents"] == 1
    assert files(source.root) == original_source
    md = root / "markdown"
    md.mkdir()
    (md / "README.md").write_text("my previous readme", encoding="utf-8")
    export_markdown_tree(source, md)
    previous = set(files(md))
    export_markdown_tree(source, md)
    assert previous == set(files(md)) and len(list((md / "attachments").iterdir())) == 1
    assert (md / "README.md").read_text(encoding="utf-8") == "my previous readme"

    target = Library(root / "target").load()
    target_topic = target.add_topic("原主题")
    for name in ("duplicate.png", "sample.png"):
        target.attachment_path(name).write_bytes(b"old image")
    old = target.add_note(target_topic.id, "note", content="![原图](attachments/duplicate.png)", title="图片")
    target.save()
    result = import_export(archive, target, mode="merge")
    assert result.notes == result.attachments == 1
    added = next(note for note in target.notes.values() if note.id != old.id)
    assert b"old image" == target.attachment_path("duplicate.png").read_bytes()
    assert "attachments/duplicate-2.png" in target.content(added.id)
    assert b"new image" == target.attachment_path("duplicate-2.png").read_bytes()
    repeated = import_export(archive, target, mode="merge")
    assert repeated.notes == repeated.attachments == 0

    same_id = added.id
    target.set_content(same_id, "本地已编辑")
    target.save()
    conflict = import_export(archive, target, mode="merge")
    assert conflict.notes == 1 and target.content(same_id) == "本地已编辑"
    assert import_export(archive, target, mode="merge").notes == 0
    stable = files(target.root)
    with zipfile.ZipFile(archive) as source_zip:
        members = {name: source_zip.read(name) for name in source_zip.namelist()}
    damaged = root / "damaged.zip"
    attachment = next(name for name in members if name.startswith("attachments/"))
    members[attachment] = b"bad image"
    with zipfile.ZipFile(damaged, "w") as archive_file:
        for name, data in members.items():
            archive_file.writestr(name, data)
    try:
        import_export(damaged, target, mode="replace")
    except ValueError:
        pass
    else:
        raise AssertionError("corrupt attachment passed validation")
    assert files(target.root) == stable

    with zipfile.ZipFile(root / "unsafe.zip", "w") as unsafe:
        unsafe.writestr("data/documents.json", json.dumps({"documents": []}))
        unsafe.writestr("../escape.txt", "must not write")
    try:
        import_export(root / "unsafe.zip", target)
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe path was accepted")
    assert files(target.root) == stable and not (root / "escape.txt").exists()

    replace_file = os.replace

    def fail_index(src, dst):
        if Path(dst) == target.json_path and Path(src).parent.name == "new":
            raise PermissionError("simulated index write failure")
        return replace_file(src, dst)

    with patch("timodesk.importer.os.replace", fail_index):
        try:
            import_export(archive, target, mode="replace")
        except PermissionError:
            pass
        else:
            raise AssertionError("injected failure did not occur")
    assert files(target.root) == stable
    assert target.content(same_id) == "本地已编辑"

with TemporaryDirectory() as temp:
    root = Path(temp)
    source = Library(root / "library").load()
    topic = source.add_topic("单条导出")
    attachment = "图 (正面).png"
    source.attachment_path(attachment).write_bytes(b"fresh image")
    source.attachment_path("alias.png").write_bytes(b"fresh image")
    text = (
        f'![带标题](<attachments/{attachment}> "图")\n'
        "![复用](attachments/alias.png)\n"
        "![保留缺失引用](attachments/missing.png)\n"
    )
    note = source.add_note(topic.id, "article", text, "导出")
    original_source = files(source.root)
    out = root / "output" / "笔记.md"
    destination = out.parent / "attachments"
    destination.mkdir(parents=True)
    (destination / attachment).write_bytes(b"old image")

    result = export_markdown_note(source, note, out)
    assert result == {"attachments": 1, "reused": 1, "missing": 1}
    markdown = out.read_text(encoding="utf-8")
    uri = "attachments/%E5%9B%BE%20%28%E6%AD%A3%E9%9D%A2%29-2.png"
    assert markdown.count(uri) == 2 and f'{uri} "图"' in markdown
    assert "](attachments/missing.png)" in markdown
    assert (destination / attachment).read_bytes() == b"old image"
    assert (destination / "图 (正面)-2.png").read_bytes() == b"fresh image"
    assert len(list(destination.iterdir())) == 2
    assert export_markdown_note(source, note, out) == {"attachments": 0, "reused": 2, "missing": 1}
    assert files(source.root) == original_source

    for export, protected in [
        (lambda path: export_markdown_note(source, note, path), source.note_path(note.id)),
        (lambda path: export_markdown_note(source, note, path), source.json_path),
        (lambda path: export_markdown_tree(source, path), source.root),
        (lambda path: export_zip(source, path), source.attachments_dir / "export.zip"),
    ]:
        try:
            export(protected)
        except OSError:
            pass
        else:
            raise AssertionError("export accepted a managed location")
        assert files(source.root) == original_source

    lock = QLockFile(str(out.parent / MARKDOWN_EXPORT_LOCK))
    assert lock.tryLock(0)
    try:
        try:
            export_markdown_note(source, note, out)
        except OSError:
            pass
        else:
            raise AssertionError("parallel export was not excluded")
    finally:
        lock.unlock()

    rollback = files(out.parent)
    source.attachment_path(attachment).write_bytes(b"newer image")

    def fail_export(src, dst):
        if Path(dst) == out:
            raise PermissionError("simulated publish failure")
        return replace_file(src, dst)

    with patch("timodesk.exporter.os.replace", fail_export):
        try:
            export_markdown_note(source, note, out)
        except PermissionError:
            pass
        else:
            raise AssertionError("injected export failure did not occur")
    assert files(out.parent) == rollback

with TemporaryDirectory() as temp:
    root = Path(temp)
    source = Library(root / "source").load()
    topic = source.add_topic("转移")
    for name in ("a.png", "图 (正面).png"):
        source.attachment_path(name).write_bytes(b"incoming")
    content = ('![图](<attachments/图 (正面).png> "标题")\n'
               '[附件](attachments/%E5%9B%BE%20%28%E6%AD%A3%E9%9D%A2%29.png)')
    source.add_note(topic.id, "note", content, "溯源")
    source.save()
    archive, counts = export_zip(source, root / "transfer.zip")
    assert counts["attachments"] == 1
    target = Library(root / "target").load()
    target.attachment_path("a.png").write_bytes(b"previous")
    result = import_export(archive, target, mode="merge")
    added = next(iter(target.notes.values()))
    text = target.content(added.id)
    assert text.count("attachments/a-2.png") == 2 and '"标题"' in text, text
    assert not result.missing_attachments
    assert target.attachment_path("a-2.png").read_bytes() == b"incoming"
    assert target.attachment_path("a.png").read_bytes() == b"previous"
    assert import_export(archive, target, mode="merge").notes == 0
    out = root / "tree"
    (out / "attachments").mkdir(parents=True)
    (out / "attachments" / "a.png").write_bytes(b"previous")
    export_markdown_tree(source, out)
    exported = next(out.glob("*/*.md")).read_text("utf-8")
    assert exported.count("../attachments/a-2.png") == 2, exported
    assert (out / "attachments" / "a-2.png").read_bytes() == b"incoming"

print("PASS 附件按内容去重、同名冲突、重复导出、受管路径、损坏包与提交失败回滚")
