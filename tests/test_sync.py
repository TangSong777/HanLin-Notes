#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""timodesk.sync 云同步客户端集成测试。

测试自己 spawn 真实的同步服务端（node app/server.mjs），使用临时数据目录与
随机端口，不触碰任何真实用户数据；每个测试用例结束后关闭 node 子进程。

运行方式（在仓库根目录）：
    python tests/test_sync.py
也兼容 unittest 发现：
    python -m unittest tests.test_sync -v
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from timodesk import sync as syncmod
from timodesk.store import Library
from timodesk.sync import (
    AuthError,
    BlobVerifyError,
    BusyError,
    ConflictError,
    CredentialStore,
    PullResult,
    PushResult,
    SyncClient,
    SyncConfig,
    SyncError,
    UnsafeLibraryError,
    build_snapshot,
    collect_local_manifest,
    find_unsafe_content,
    normalize_server_url,
)

SERVER_JS = Path(
    os.environ.get("HANLIN_SYNC_SERVER_JS")
    or r"D:/hanlin-release/hanlin-sync-service/app/server.mjs"
)

LISTEN_RE = re.compile(r"listening on (\d+\.\d+\.\d+\.\d+):(\d+)")


def find_node() -> str:
    candidate = shutil.which("node")
    if candidate:
        return candidate
    for path in (r"D:/nodejs/node.exe", r"C:/Program Files/nodejs/node.exe"):
        if Path(path).is_file():
            return path
    raise RuntimeError("找不到 node 可执行文件，无法启动同步服务端")


class TestSyncReleaseValidation(unittest.TestCase):
    def test_http_accepts_private_ip_literals_only(self):
        for host in ("localhost", "127.0.0.2", "192.168.10.15", "100.64.10.15", "[fd00::15]"):
            with self.subTest(host=host):
                self.assertEqual(SyncConfig(server_url=f"http://{host}").server_url, f"http://{host}")
        for host in ("127.example.invalid", "8.8.8.8", "0.0.0.0", "192.0.2.10", "[::]"):
            with self.subTest(host=host), self.assertRaises(SyncError):
                SyncConfig(server_url=f"http://{host}")

    def test_empty_blob_must_have_the_empty_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = SyncClient(SyncConfig(server_url="https://sync.example.invalid",
                                          credential_path=root / "credential.bin"),
                                data_dir=root / "local")
            entry = {"path": "notes/fixture.md", "size": 0, "sha256": "0" * 64}
            with self.assertRaises(BlobVerifyError):
                client._download_commit(root / "stage", [entry], "fixture-token")
            entry["sha256"] = hashlib.sha256(b"").hexdigest()
            with patch.object(client._http, "download_blob") as download:
                self.assertEqual(client._download_commit(root / "stage", [entry], "fixture-token"), 0)
                download.assert_not_called()
            self.assertEqual((root / "stage" / entry["path"]).read_bytes(), b"")

    def test_local_blob_reuse_validates_the_staged_copy_and_mirrors_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = SyncClient(SyncConfig(server_url="https://sync.example.invalid",
                                          credential_path=root / "credential.bin"),
                                data_dir=root / "local")
            content = b"same content"
            paths = ["notes/first.md", "notes/second.md"]
            local = root / "local" / paths[1]
            local.parent.mkdir(parents=True)
            local.write_bytes(content)
            sha = hashlib.sha256(content).hexdigest()
            entries = [{"path": name, "size": len(content), "sha256": sha} for name in paths]
            with patch.object(client._http, "download_blob") as download:
                self.assertEqual(client._download_commit(root / "stage", entries, "fixture-token"), 0)
                download.assert_not_called()
            for name in paths:
                self.assertEqual((root / "stage" / name).read_bytes(), content)

            local.write_bytes(b"x" * len(content))

            def serve_blob(_sha, _token, destination, *, expected_size):
                self.assertEqual(expected_size, len(content))
                return destination.write_bytes(content)

            with patch.object(client._http, "download_blob", side_effect=serve_blob) as download:
                self.assertEqual(client._download_commit(root / "retry", entries, "fixture-token"), len(content))
                download.assert_called_once()
            for name in paths:
                self.assertEqual((root / "retry" / name).read_bytes(), content)


class SyncServer:
    """一个临时的同步服务端进程（随机端口 + 临时数据目录）。"""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.data_root = self.root / "server-data"
        self.node = find_node()
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self.logs: list[str] = []
        self._log_lock = threading.Lock()
        self._ready = threading.Event()

    def env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "HANLIN_SYNC_HOST": "127.0.0.1",
                "HANLIN_SYNC_PORT": "0",
                "HANLIN_SYNC_DATA": str(self.data_root),
                "HANLIN_SYNC_TEST": "1",
                # 测试机磁盘余量不重要，关掉服务端 MIN_FREE 检查，避免 507。
                "HANLIN_SYNC_MIN_FREE": "0",
            }
        )
        return env

    def start(self) -> None:
        if not SERVER_JS.is_file():
            raise RuntimeError("同步服务端入口不存在：" + str(SERVER_JS))
        self.root.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(
            [self.node, str(SERVER_JS)],
            cwd=str(SERVER_JS.parent),
            env=self.env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        reader = threading.Thread(target=self._read_stdout, name="sync-server-log", daemon=True)
        reader.start()
        if not self._ready.wait(30):
            tail = "".join(self.logs[-20:])
            raise RuntimeError("同步服务端启动超时或提前退出：\n" + tail)

    def _read_stdout(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                with self._log_lock:
                    self.logs.append(line)
                    del self.logs[:-500]
                match = LISTEN_RE.search(line)
                if match and not self._ready.is_set():
                    self.port = int(match.group(2))
                    self._ready.set()
        finally:
            self._ready.set()

    @property
    def base_url(self) -> str:
        if self.port is None:
            raise RuntimeError("服务端尚未启动")
        return "http://127.0.0.1:%d" % self.port

    def pair(self, name: str) -> str:
        """用服务端 CLI 生成配对码，返回 code。"""
        result = subprocess.run(
            [self.node, str(SERVER_JS), "--pair", "notes", name],
            cwd=str(SERVER_JS.parent),
            env=self.env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(
                "生成配对码失败（rc=%s）：%s%s"
                % (result.returncode, result.stdout, result.stderr)
            )
        text = result.stdout
        start = text.find("{")
        if start < 0:
            raise RuntimeError("配对命令没有输出 JSON：" + text)
        data, _end = json.JSONDecoder().raw_decode(text[start:])
        code = data.get("code")
        if not isinstance(code, str) or not code:
            raise RuntimeError("配对命令输出缺少 code：" + text)
        return code

    def stop(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass


class SyncTestBase(unittest.TestCase):
    """公共夹具：临时目录、服务端进程、客户端工厂与断言辅助。"""

    def setUp(self) -> None:
        if not SERVER_JS.is_file():
            self.skipTest("同步服务端入口不存在：" + str(SERVER_JS))
        try:
            find_node()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        syncmod._TEST_HOOKS.clear()
        self.tmp = Path(tempfile.mkdtemp(prefix="hanlin-sync-test-"))
        self.server = SyncServer(self.tmp / "server")
        self.server.start()
        self.creds = self.tmp / "creds"
        self.creds.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        syncmod._TEST_HOOKS.clear()
        try:
            self.server.stop()
        finally:
            shutil.rmtree(str(self.tmp), ignore_errors=True)

    # -- 客户端与库 -------------------------------------------------------

    def new_client(self, name: str, *, with_library: bool = True, pair: bool = True):
        """创建独立客户端（各自一个 data 目录与凭据文件），返回 (client, library|None)。"""
        data_dir = self.tmp / name / "Data"
        data_dir.parent.mkdir(parents=True, exist_ok=True)
        config = SyncConfig(
            server_url=self.server.base_url,
            device_name="设备-" + name,
            credential_path=str(self.creds / (name + ".bin")),
            timeout=15.0,
            max_retries=2,
            retry_base_delay=0.01,
            retry_max_delay=0.05,
        )
        if with_library:
            library = Library(str(data_dir))
            library.load()
            library.save()
            client = SyncClient(config, library=library)
        else:
            library = None
            client = SyncClient(config, data_dir=data_dir)
        if pair:
            self._pair_client(client, "设备-" + name)
        return client, library

    def _pair_client(self, client: SyncClient, name: str, attempts: int = 3) -> None:
        """配对。配对码一次性；服务端/CLI 在 Windows 上偶发文件竞争导致 5xx 或
        CLI 非零退出，换新码重试。"""
        last_error: Exception | None = None
        for index in range(attempts):
            try:
                client.pair(self.server.pair(name))
                return
            except (SyncError, RuntimeError) as exc:
                last_error = exc
                if index + 1 >= attempts:
                    raise
                time.sleep(0.2 * (index + 1))
        raise last_error  # pragma: no cover

    def add_note(self, library: Library, title: str, content: str):
        topic = next(iter(library.topics.values()), None)
        if topic is None:
            topic = library.add_topic("默认主题")
        return library.add_note(topic.id, type="note", content=content, title=title)

    def set_note_content(self, library: Library, note, content: str) -> None:
        library.set_content(note.id, content)
        library.update_note(note)

    def reload(self, root: Path) -> Library:
        library = Library(str(root))
        library.load()
        return library

    # -- 服务端状态 -------------------------------------------------------

    def blob_files(self) -> list[Path]:
        root = self.server.data_root / "apps" / "notes" / "blobs"
        if not root.is_dir():
            return []
        return sorted(p for p in root.rglob("*") if p.is_file())

    def commit_files(self) -> list[Path]:
        root = self.server.data_root / "apps" / "notes" / "commits"
        if not root.is_dir():
            return []
        # commits 目录里还有服务端自己的 index.json，不属于提交
        return sorted(p for p in root.glob("*.json") if p.name != "index.json")

    def blob_path(self, sha256_hex: str) -> Path:
        return (
            self.server.data_root
            / "apps"
            / "notes"
            / "blobs"
            / sha256_hex[:2]
            / sha256_hex
        )

    def head_id(self, client: SyncClient) -> str | None:
        remote = client.latest_remote()
        return str(remote["id"]) if remote else None

    def commit_detail(self, client: SyncClient, commit_id: str) -> dict:
        return client._fetch_commit(commit_id, client.token)

    def manifest(self, root: Path) -> dict[str, tuple[str, int]]:
        return collect_local_manifest(root)

    def backup_dirs(self, data_dir: Path) -> list[Path]:
        return sorted(data_dir.parent.glob(".sync-backup-*"))

    def state_path(self, data_dir: Path) -> Path:
        return data_dir.parent / (".sync-restore-" + syncmod._slug_for(data_dir) + ".json")

    def old_dirs(self, data_dir: Path) -> list[Path]:
        return sorted(data_dir.parent.glob(".sync-old-*"))

    def assert_same_content(self, left: Path, right: Path, message: str = "") -> None:
        self.assertEqual(self.manifest(left), self.manifest(right), message)


class TestEmptyLibraryFirstSync(SyncTestBase):
    def test_01_empty_library_first_sync(self):
        """空库首次同步：只上传 library.json，settings.json 与 backup/ 被排除。"""
        a, _library = self.new_client("a01")
        self.assertEqual(a.status(), "same")
        # 本地非同步文件，不应进入快照/提交
        (a.data_dir / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
        backup_dir = a.data_dir / "backup"
        backup_dir.mkdir()
        (backup_dir / "old.zip").write_bytes(b"PK\x03\x04fake-zip")

        result = a.push(note="首次同步")
        self.assertFalse(result.replay)
        self.assertEqual(result.file_count, 1)

        head = a.latest_remote()
        self.assertIsNotNone(head)
        self.assertEqual(head["fileCount"], 1)
        detail = self.commit_detail(a, head["id"])
        self.assertEqual([item["path"] for item in detail["files"]], ["library.json"])
        self.assertEqual(len(self.blob_files()), 1)
        self.assertEqual(len(self.commit_files()), 1)
        self.assertEqual(a.status(), "same")

        # 另一台设备的空库拉取：只有同步文件，不带 settings.json / backup
        b, _ = self.new_client("b01")
        pulled = b.pull()
        self.assertTrue(pulled.changed)
        self.assertTrue((b.data_dir / "library.json").is_file())
        self.assertFalse((b.data_dir / "settings.json").exists())
        self.assertFalse((b.data_dir / "backup").exists())
        self.assert_same_content(a.data_dir, b.data_dir)
        self.assertEqual(b.status(), "same")


class TestUploadThenPull(SyncTestBase):
    def test_02_a_upload_b_pull_identical(self):
        """A 上传后 B 拉取，文件逐字节一致；B 再次拉取不切换。"""
        a, lib_a = self.new_client("a02")
        note = self.add_note(lib_a, "第一篇", "你好，云同步。")
        pushed = a.push()
        self.assertEqual(pushed.file_count, len(self.manifest(a.data_dir)))

        b, _ = self.new_client("b02")
        self.assertEqual(b.status(), "behind")
        pulled = b.pull()
        self.assertTrue(pulled.changed)
        self.assertEqual(pulled.commit_id, pushed.commit_id)
        self.assert_same_content(a.data_dir, b.data_dir)

        lib_b = self.reload(b.data_dir)
        self.assertIn(note.id, lib_b.notes)
        self.assertEqual(lib_b.content(note.id), "你好，云同步。")
        self.assertEqual(b.status(), "same")
        with patch.object(b, "_local_manifest", wraps=b._local_manifest) as scan, \
                patch.object(b, "_remote_head", wraps=b._remote_head) as head:
            self.assertEqual(b.sync_once()["state"], "same")
            self.assertEqual((scan.call_count, head.call_count), (1, 1))

        # 已一致时再 pull：不切换、不产生新备份
        backups = len(self.backup_dirs(b.data_dir))
        again = b.pull()
        self.assertFalse(again.changed)
        self.assertIsNone(again.backup_dir)
        self.assertEqual(len(self.backup_dirs(b.data_dir)), backups)


class TestPullAfterRemoteChange(SyncTestBase):
    def test_03_b_edit_then_a_pull(self):
        """B 修改并上传后，A 拉取到 B 的内容。"""
        a, lib_a = self.new_client("a03")
        note = self.add_note(lib_a, "共享标题", "原始内容")
        a.push()

        b, _ = self.new_client("b03", with_library=False)
        b.pull()
        lib_b = self.reload(b.data_dir)
        self.set_note_content(lib_b, lib_b.notes[note.id], "B 改过的内容")
        b.push()

        self.assertEqual(a.status(), "behind")
        result = a.pull()
        self.assertTrue(result.changed)
        self.assertEqual(result.commit_id, b.base_commit)
        self.assert_same_content(a.data_dir, b.data_dir)
        self.assertEqual(self.reload(a.data_dir).content(note.id), "B 改过的内容")
        self.assertEqual(a.status(), "same")


class TestDivergedConflict(SyncTestBase):
    def test_04_diverged_conflict(self):
        """双边分叉：push 抛带远端 head 的 ConflictError，pull 后一致且有备份。"""
        a, lib_a = self.new_client("a04")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.push()

        b, _ = self.new_client("b04", with_library=False)
        b.pull()

        self.set_note_content(lib_a, note, "A 的版本")
        a.push()
        head_a = a.base_commit
        self.assertIsNotNone(head_a)

        lib_b = self.reload(b.data_dir)
        self.set_note_content(lib_b, lib_b.notes[note.id], "B 的版本")
        self.assertEqual(b.status(), "diverged")

        with self.assertRaises(ConflictError) as ctx:
            b.push()
        self.assertEqual(ctx.exception.remote_head, head_a)
        self.assertEqual(ctx.exception.status, 409)

        result = b.pull()
        self.assertTrue(result.changed)
        self.assertEqual(result.commit_id, head_a)
        self.assert_same_content(a.data_dir, b.data_dir)
        self.assertEqual(self.reload(b.data_dir).content(note.id), "A 的版本")
        self.assertTrue(result.backup_dir is not None and Path(result.backup_dir).is_dir())
        self.assertEqual(b.status(), "same")


    def test_05_diverged_sync_once_merges_both_sides(self):
        """分叉时 sync_once 逐条合并：两边内容都留下，另一版成为普通副本，并推回云端。"""
        a, lib_a = self.new_client("a05")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.push()

        b, _ = self.new_client("b05", with_library=False)
        b.pull()

        lib_a2 = self.reload(a.data_dir)
        self.set_note_content(lib_a2, lib_a2.notes[note.id], "A 的版本")
        a.push()

        lib_b = self.reload(b.data_dir)
        self.set_note_content(lib_b, lib_b.notes[note.id], "B 的版本")
        self.assertEqual(b.status(), "diverged")

        local_merge_notifications = []

        def after_merge():
            merged = self.reload(b.data_dir)
            self.assertEqual({merged.content(note_id) for note_id in merged.notes}, {"A 的版本", "B 的版本"})
            self.assertFalse(b._lock_path().exists())
            self.assertEqual(self.head_id(a), a.base_commit)
            local_merge_notifications.append(True)

        outcome = b.sync_once(after_merge=after_merge)
        self.assertEqual(local_merge_notifications, [True])
        self.assertEqual(outcome["state"], "merged")
        self.assertEqual(outcome["conflicts"], 1)
        self.assertTrue(outcome["merged"])

        merged = self.reload(b.data_dir)
        copies = [n for n in merged.notes.values() if "冲突" in (n.title or "")]
        self.assertEqual(len(copies), 1)
        # 谁胜出不重要，重要的是两边内容都还在
        self.assertEqual(
            {merged.content(note.id)} | {merged.content(c.id) for c in copies},
            {"A 的版本", "B 的版本"},
        )

        # 合并结果已推回云端：新设备拉下来同样能看到这份副本
        c, _ = self.new_client("c05", with_library=False)
        c.pull()
        remote_lib = self.reload(c.data_dir)
        self.assertEqual(len([n for n in remote_lib.notes.values() if "冲突" in (n.title or "")]), 1)
        self.assertEqual(c.status(), "same")
        self.assertEqual(b.status(), "same")



class TestMergeConvergence(SyncTestBase):
    """连续多轮分叉、基准提交丢失、基准推进这三条路径。"""

    def test_10_two_rounds_of_divergence_converge(self):
        """连续两轮分叉都能收敛，副本只按真实冲突增加。"""
        a, lib_a = self.new_client("a10")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.push()

        b, _ = self.new_client("b10", with_library=False)
        b.pull()

        # 第一轮：两边各改一次（A 侧用客户端持有的库，和真实用法一致）
        self.set_note_content(a.library, note, "A 第一轮")
        a.push()
        self.set_note_content(self.reload(b.data_dir), note, "B 第一轮")
        first = b.sync_once()
        self.assertEqual(first["state"], "merged")
        self.assertEqual(first["conflicts"], 1)

        # A 跟上合并结果（pull 后客户端持有的库应当已经对齐磁盘），再改一次并推送
        a.pull()
        self.assertEqual(len(a.library.notes), 2, "pull 之后客户端持有的库没跟上磁盘")
        self.set_note_content(a.library, note, "A 第二轮")
        a.push()

        # 第二轮：B 也再改一次
        self.set_note_content(self.reload(b.data_dir), note, "B 第二轮")
        self.assertEqual(b.status(), "diverged")
        second = b.sync_once()
        self.assertEqual(second["state"], "merged")
        self.assertEqual(second["conflicts"], 1)

        merged = self.reload(b.data_dir)
        contents = {merged.content(item.id) for item in merged.notes.values()}
        for text in ("A 第二轮", "B 第二轮"):
            self.assertIn(text, contents)
        # 第一轮里没胜出的那一版应当作为副本留着（谁胜出取决于更新时间）
        self.assertTrue({"A 第一轮", "B 第一轮"} & contents, "第一轮的内容一份都没留下")
        # 每轮各留一份副本；第一轮的副本不会被再复制一次
        copies = [n for n in merged.notes.values() if "冲突" in (n.title or "")]
        self.assertEqual(len(copies), 2)
        self.assertEqual(b.status(), "same")

    def test_11_missing_base_commit_falls_back(self):
        """基准提交在服务端不存在时，合并降级为「谁新用谁 + 副本」，不报错。"""
        a, lib_a = self.new_client("a11")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.push()

        b, _ = self.new_client("b11", with_library=False)
        b.pull()

        self.set_note_content(self.reload(a.data_dir), note, "A 的版本")
        a.push()

        self.set_note_content(self.reload(b.data_dir), note, "B 的版本")
        # 把本机记住的基准改成服务端并不存在的提交
        b._update_credential({"baseCommit": "a" * 40})
        self.assertEqual(b.status(), "diverged")

        outcome = b.sync_once()
        self.assertEqual(outcome["state"], "merged")
        merged = self.reload(b.data_dir)
        contents = {merged.content(item.id) for item in merged.notes.values()}
        self.assertIn("A 的版本", contents)
        self.assertIn("B 的版本", contents)
        self.assertEqual(b.status(), "same")

    def test_12_base_commit_advances_after_merge(self):
        """合并后基准跟上远端 head，自动推送后状态回到 same。"""
        a, lib_a = self.new_client("a12")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.push()

        b, _ = self.new_client("b12", with_library=False)
        b.pull()
        before = b.base_commit
        self.assertIsNotNone(before)

        self.set_note_content(self.reload(a.data_dir), note, "A 的版本")
        a.push()
        remote_head = a.base_commit
        self.assertIsNotNone(remote_head)

        self.set_note_content(self.reload(b.data_dir), note, "B 的版本")
        outcome = b.sync_once()
        self.assertEqual(outcome["state"], "merged")
        after = b.base_commit
        self.assertIsNotNone(after)
        self.assertNotEqual(after, before)
        # 合并后又自动推了一次，基准不能停在合并前那个 head 上
        self.assertNotEqual(after, remote_head)
        self.assertEqual(b.status(), "same")
        # A 还没拉过合并结果
        self.assertEqual(a.status(), "behind")


class TestEncryptionMismatch(SyncTestBase):
    """一台设备开/关端到端加密时，另一台设备要收到能照做的提示，而不是解析报错。"""

    def test_13_pull_encrypted_after_disabling(self):
        """本机关掉加密后拉一个密文提交：提示去重设同步密码，本地库不动。"""
        a, lib_a = self.new_client("a13")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.enable_encryption("sync-pass-2026")
        a.push()

        b, _ = self.new_client("b13", with_library=False)
        b.enable_encryption("sync-pass-2026")
        b.pull()
        before = self.reload(b.data_dir).content(note.id)

        # 云端再推一版，B 却在这时关掉了加密
        self.set_note_content(lib_a, note, "云端改过的内容")
        a.push(note="再推一版")
        b.disable_encryption()
        with self.assertRaises(SyncError) as ctx:
            b.pull()
        self.assertEqual(ctx.exception.code, "remote_encrypted")
        self.assertIn("同步密码", str(ctx.exception))
        # 本地库没有被破坏
        self.assertEqual(self.reload(b.data_dir).content(note.id), before)

    def test_14_pull_plaintext_while_encrypted(self):
        """本机开着加密去拉一个明文提交：提示先关掉加密，本地库不动。"""
        a, lib_a = self.new_client("a14")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.push()

        b, _ = self.new_client("b14", with_library=False)
        b.enable_encryption("sync-pass-2026")
        with self.assertRaises(SyncError) as ctx:
            b.pull()
        self.assertEqual(ctx.exception.code, "remote_plaintext")
        self.assertIn("关闭端到端加密", str(ctx.exception))
        self.assertEqual(len(self.reload(b.data_dir).notes), 0)

    def test_15_roundtrip_after_re_enabling(self):
        """关掉再开（同一个同步密码）之后，仍能正常拉取密文提交。"""
        a, lib_a = self.new_client("a15")
        note = self.add_note(lib_a, "共同基线", "基线内容")
        a.enable_encryption("sync-pass-2026")
        a.push()

        b, _ = self.new_client("b15", with_library=False)
        b.enable_encryption("sync-pass-2026")
        b.pull()
        b.disable_encryption()
        b.enable_encryption("sync-pass-2026")
        self.set_note_content(lib_a, note, "再来一版")
        a.push(note="再来一版")
        b.pull()
        self.assertEqual(b.status(), "same")
        self.assertIsNotNone(self.reload(b.data_dir).content(note.id))

    def test_16_reopen_requires_same_password(self):
        """关掉再打开必须输回原来的同步密码。"""
        a, lib_a = self.new_client("a16")
        self.add_note(lib_a, "基线", "内容")
        a.enable_encryption("sync-pass-2026")
        a.push()
        a.disable_encryption()
        with self.assertRaises(SyncError) as ctx:
            a.enable_encryption("another-pass-2026")
        self.assertEqual(ctx.exception.code, "encryption_password_mismatch")
        a.enable_encryption("sync-pass-2026")  # 原密码可以接回去
        self.assertTrue(a.encryption_enabled)

    def test_unusable_key_never_uploads_and_recovers_with_original_password(self):
        a, lib = self.new_client("broken-key")
        note = self.add_note(lib, "加密正文", "原内容")
        a.enable_encryption("sync-pass-2026")
        original = a.push().commit_id
        self.set_note_content(lib, note, "尚未上传的正文")
        blob_count = len(self.blob_files())
        a._update_credential({"encKey": "corrupt-key"})
        client = SyncClient(a.config, data_dir=a.data_dir)
        self.assertTrue(client.encryption_key_unavailable)

        with patch.object(client._http, "request", side_effect=AssertionError("network must stay closed")):
            for operation in (client.sync_once, client.push, client.pull, client.merge_remote):
                with self.subTest(operation=operation.__name__), self.assertRaises(SyncError) as ctx:
                    operation()
                self.assertEqual(ctx.exception.code, "encryption_key_unavailable")
        with self.assertRaises(SyncError) as ctx:
            client.enable_encryption("wrong-pass-2026")
        self.assertEqual(ctx.exception.code, "encryption_password_mismatch")
        self.assertEqual(self.head_id(a), original)
        self.assertEqual(len(self.blob_files()), blob_count)
        self.assertTrue(SyncClient(a.config, data_dir=a.data_dir).encryption_key_unavailable)

        client.enable_encryption("sync-pass-2026")
        self.assertTrue(client.encryption_enabled)
        self.assertEqual(client.sync_once()["state"], "pushed")
        b, _ = self.new_client("checked-key", with_library=False)
        b.enable_encryption("sync-pass-2026")
        b.pull()
        self.assertEqual(self.reload(b.data_dir).content(note.id), "尚未上传的正文")

    def test_replacing_device_token_preserves_encryption_and_baseline(self):
        a, lib = self.new_client("renewed-device")
        self.add_note(lib, "已加密", "原内容")
        a.enable_encryption("sync-pass-2026")
        baseline = a.push().commit_id
        previous_device = a.device_id

        self._pair_client(a, "renewed-device")
        renewed = SyncClient(a.config, data_dir=a.data_dir)
        self.assertNotEqual(renewed.device_id, previous_device)
        self.assertTrue(renewed.encryption_enabled)
        self.assertEqual(renewed.base_commit, baseline)
        self.assertEqual(renewed.sync_once()["state"], "same")

    def test_17_cannot_reopen_after_plaintext_push(self):
        """关掉加密期间推过明文，就不许再切回加密（否则同一条链混两种形态）。"""
        a, lib_a = self.new_client("a17")
        note = self.add_note(lib_a, "基线", "内容")
        a.enable_encryption("sync-pass-2026")
        a.push()
        a.disable_encryption()
        self.set_note_content(lib_a, note, "明文推上去的内容")
        a.push(note="关掉加密后推一版")
        with self.assertRaises(SyncError) as ctx:
            a.enable_encryption("sync-pass-2026")
        self.assertEqual(ctx.exception.code, "encryption_chain_mixed")
        self.assertIn("明文", str(ctx.exception))

class TestStaleHeadSameDevice(SyncTestBase):
    def test_05_stale_head_same_device(self):
        """同设备本地基线过期：status behind，push 抛 ConflictError 且基线不变。"""
        a, lib_a = self.new_client("a05")
        note = self.add_note(lib_a, "基线", "v1")
        a.push()
        head1 = a.base_commit

        b, _ = self.new_client("b05", with_library=False)
        b.pull()
        lib_b = self.reload(b.data_dir)
        self.set_note_content(lib_b, lib_b.notes[note.id], "v2")
        b.push()
        head2 = b.base_commit
        self.assertNotEqual(head1, head2)

        self.assertEqual(a.status(), "behind")
        with self.assertRaises(ConflictError) as ctx:
            a.push()
        self.assertEqual(ctx.exception.remote_head, head2)
        # 冲突后本地基线保持原值，等待 pull
        self.assertEqual(a.base_commit, head1)

        result = a.pull()
        self.assertTrue(result.changed)
        self.assert_same_content(a.data_dir, b.data_dir)
        self.assertEqual(self.reload(a.data_dir).content(note.id), "v2")
        self.assertEqual(a.status(), "same")


class TestOpIdReplay(SyncTestBase):
    def test_06_op_id_replay(self):
        """同 opId 同负载重放返回原提交；同 opId 换负载 409 op_id_reused。"""
        # 用 data_dir 模式：快照不调用 Library.save()，重放时 library.json 不变
        a, _ = self.new_client("a06", with_library=False)
        lib = self.reload(a.data_dir)
        self.add_note(lib, "重放", "内容一")
        before = a.base_commit
        self.assertIsNone(before)

        first = a.push(op_id="replay-op-0001")
        self.assertFalse(first.replay)
        self.assertEqual(len(a.history(100)), 1)

        # 模拟「首次响应丢失」：把本地基线退回到提交前，再用同一 opId 重放
        a._update_credential({"baseCommit": before})
        second = a.push(op_id="replay-op-0001")
        self.assertTrue(second.replay)
        self.assertEqual(second.commit_id, first.commit_id)
        self.assertEqual(len(a.history(100)), 1)
        self.assertEqual(second.uploaded, 0)
        self.assertEqual(second.existed, len(self.manifest(a.data_dir)))

        # 同 opId 换负载 → 409 op_id_reused
        lib2 = self.reload(a.data_dir)
        note = next(iter(lib2.notes.values()))
        self.set_note_content(lib2, note, "内容二")
        with self.assertRaises(ConflictError) as ctx:
            a.push(op_id="replay-op-0001")
        self.assertTrue(ctx.exception.reused_op_id)
        self.assertEqual(len(a.history(100)), 1)


class TestExactDuplicates(SyncTestBase):
    def test_exact_duplicates_are_recoverable_and_keep_one_live_note(self):
        a, _ = self.new_client("exact-a", with_library=False)
        b, _ = self.new_client("exact-b", with_library=False)
        lib = self.reload(a.data_dir)
        topic = lib.add_topic("Same topic")
        separate = lib.add_topic("Different topic")
        first = lib.add_note(topic.id, content="Same body", title="Same title")
        duplicate = lib.add_note(topic.id, content="Same body", title="Same title")
        distinct = lib.add_note(separate.id, content="Same body", title="Same title")
        changed = lib.add_note(topic.id, content="Same body", title="Same title")
        changed.remind_at = "2026-12-01T12:00:00Z"
        lib.save()

        orig = self.manifest(a.data_dir)
        outcome = a.sync_once()
        self.assertEqual(outcome["deduplicated"], 1)
        local = self.reload(a.data_dir)
        self.assertEqual(sum(local.notes[n.id].state == "trash" for n in (first, duplicate)), 1)
        self.assertEqual(local.notes[distinct.id].state, "active")
        self.assertEqual(local.notes[changed.id].state, "active")
        self.assertEqual(local.content(duplicate.id), "Same body")
        self.assertTrue(any(self.manifest(p) == orig for p in a.data_dir.parent.glob(".sync-backup-*")))
        b.pull()
        self.assertEqual(self.manifest(a.data_dir), self.manifest(b.data_dir))
        self.assertEqual(a.sync_once()["state"], "same")
        self.assertEqual(b.sync_once()["state"], "same")
        self.assertEqual(len(a.history(100)), 1)

    def test_normalized_commit_can_be_recovered_after_local_acknowledgement_is_lost(self):
        a, _ = self.new_client("ack-a", with_library=False)
        lib = self.reload(a.data_dir)
        topic = lib.add_topic("Topic")
        lib.add_note(topic.id, content="Copy", title="Same")
        lib.add_note(topic.id, content="Copy", title="Same")
        lib.save()
        first = a.push(note="笔记同步")
        a._update_credential({"baseCommit": None})
        recovered = a.sync_once()
        self.assertEqual(recovered["commit"], first.commit_id)
        self.assertEqual(recovered["state"], "pulled")
        self.assertEqual(len(a.history(100)), 1)

    def test_legacy_remote_duplicate_and_repeated_blob_are_normalized_on_pull(self):
        a, _ = self.new_client("legacy-a", with_library=False)
        b, _ = self.new_client("legacy-b", with_library=False)
        lib = self.reload(a.data_dir)
        topic = lib.add_topic("Topic")
        first = lib.add_note(topic.id, content="Same bytes", title="Same note")
        second = lib.add_note(topic.id, content="Same bytes", title="Same note")
        lib.save()
        with build_snapshot(a.data_dir) as snap:
            for entry in snap.entries:
                a._upload_blob(entry, snap.path_map()[entry.path], a.token)
            a._http.request("POST", a.COMMITS_PATH, token=a.token, expected=(201,),
                            json_body={"parent": None, "opId": "legacy-duplicate",
                                       "files": snap.manifest()})
            unique_bytes = sum({entry.sha256: entry.size for entry in snap.entries}.values())
        result = b.pull()
        self.assertEqual(result.deduplicated, 1)
        self.assertEqual(result.downloaded, unique_bytes)
        restored = self.reload(b.data_dir)
        self.assertEqual(sum(restored.notes[n.id].state == "active" for n in (first, second)), 1)
        self.assertEqual(restored.content(first.id), restored.content(second.id))
        self.assertFalse(b.pull().changed)


class TestUnsafeLibraryBlocked(SyncTestBase):
    def test_07_credential_library_rejected(self):
        """库里有明文密码字段时拒传，且必须在发出任何 blob/commit 之前失败。"""
        a, lib = self.new_client("a07")
        note = self.add_note(lib, "账号", "这是正文")
        note.account = "alice"
        note.password = "S3cr3t-Passw0rd-42"
        lib.update_note(note)

        with self.assertRaises(UnsafeLibraryError) as ctx:
            a.push()
        message = str(ctx.exception)
        self.assertNotIn("S3cr3t-Passw0rd-42", message)
        # 服务端没有收到任何 blob / commit
        self.assertEqual(self.blob_files(), [])
        self.assertEqual(self.commit_files(), [])
        self.assertIsNone(a.latest_remote())
        self.assertEqual(a.status(), "same")


class TestDeleteThenRestore(SyncTestBase):
    def test_08_restore_deleted_note(self):
        """删除笔记上传后，restore_commit 恢复旧版本，且不自动上传。"""
        a, lib = self.new_client("a08")
        note = self.add_note(lib, "会被删除", "删除前的内容")
        a.push()
        c1 = a.base_commit

        lib.delete_note(note.id, hard=True)
        a.push()
        c2 = a.base_commit
        self.assertNotEqual(c1, c2)
        self.assertNotIn(note.id, self.reload(a.data_dir).notes)

        result = a.restore_commit(c1)
        self.assertTrue(result.changed)
        self.assertEqual(result.commit_id, c1)
        self.assertEqual(self.head_id(a), c2)
        restored = self.reload(a.data_dir)
        self.assertIn(note.id, restored.notes)
        self.assertEqual(restored.content(note.id), "删除前的内容")
        self.assertTrue(result.backup_dir is not None and Path(result.backup_dir).is_dir())
        self.assertEqual(a.base_commit, c1)
        self.assertEqual(a.status(), "behind")


class TestCorruptBlobNoSwitch(SyncTestBase):
    def test_09_corrupt_blob_no_switch(self):
        """下载内容 sha 校验失败时不切换本地库、不产生新备份。"""
        a, lib_a = self.new_client("a09")
        note = self.add_note(lib_a, "校验", "v1")
        a.push()
        c1 = a.base_commit

        b, _ = self.new_client("b09", with_library=False)
        destination = Path(b.config.credential_path)
        replace = os.replace
        busy = False

        def busy_once(source, target):
            nonlocal busy
            if not busy and Path(target) == destination:
                busy = True
                raise PermissionError("测试：同步基线文件被短暂占用")
            return replace(source, target)

        with patch("os.replace", side_effect=busy_once):
            b.pull()
        self.assertTrue(busy)
        self.assertEqual(b.base_commit, c1)
        self.assertEqual(CredentialStore(destination).load()[normalize_server_url(self.server.base_url)]["baseCommit"], c1)
        before_manifest = self.manifest(b.data_dir)
        backups_before = len(self.backup_dirs(b.data_dir))

        self.set_note_content(lib_a, note, "v2 会让 blob 损坏")
        a.push()
        head = a.base_commit
        detail = self.commit_detail(a, head)
        rel = "notes/" + note.id + ".md"
        sha = next(item["sha256"] for item in detail["files"] if item["path"] == rel)
        blob = self.blob_path(sha)
        self.assertTrue(blob.is_file())
        original = blob.read_bytes()
        self.assertGreater(len(original), 1)
        # 同长度篡改：sha 不符但 Content-Length 一致
        blob.write_bytes(b"X" + original[1:])

        with self.assertRaises(BlobVerifyError):
            b.pull()

        self.assertEqual(self.manifest(b.data_dir), before_manifest)
        self.assertEqual(len(self.backup_dirs(b.data_dir)), backups_before)
        self.assertEqual(b.base_commit, c1)


class TestInterruptedRestoreRetry(SyncTestBase):
    def test_failed_merge_keeps_live_files_and_retains_backup_on_interruption(self):
        a, lib_a = self.new_client("transaction-a")
        note = self.add_note(lib_a, "同步笔记", "共同内容")
        a.push()
        b, _ = self.new_client("transaction-b", with_library=False)
        b.pull()
        self.set_note_content(lib_a, note, "云端修改")
        a.push()
        lib_b = self.reload(b.data_dir)
        self.set_note_content(lib_b, lib_b.notes[note.id], "本地修改")
        original = self.manifest(b.data_dir)

        def fail_during_merge(staged, *_):
            self.assertNotEqual(staged.root, b.data_dir)
            staged.set_content(note.id, "未完成的合并")
            raise OSError("simulated merge write failure")

        with patch("timodesk.merge.merge_into", side_effect=fail_during_merge):
            with self.assertRaisesRegex(OSError, "simulated merge write failure"):
                b.sync_once()
        self.assertEqual(self.manifest(b.data_dir), original)
        self.assertEqual(self.head_id(b), a.base_commit)

        with patch.dict(syncmod._TEST_HOOKS, {"after_park": self._simulate_crash}):
            with self.assertRaises(syncmod._SimulatedCrash):
                b.sync_once()
        self.assertTrue(self.state_path(b.data_dir).is_file())
        self.assertEqual(len(self.backup_dirs(b.data_dir)), 1)
        b.recover_local()
        self.assertEqual(self.manifest(b.data_dir), original)
        with patch.object(b, "push", side_effect=syncmod.NetworkError("simulated network interruption")):
            outcome = b.sync_once()
        self.assertEqual(outcome["state"], "merged")
        self.assertTrue(outcome["pending_upload"])
        self.assertEqual(self.head_id(b), a.base_commit)
        result = self.reload(b.data_dir)
        self.assertEqual({result.content(n) for n in result.notes}, {"本地修改", "云端修改"})
        self.assertEqual(b.sync_once()["state"], "pushed")

    @staticmethod
    def _simulate_crash():
        raise syncmod._SimulatedCrash()

    def test_10_interrupted_restore_retry(self):
        """切换过程中模拟崩溃：旧库被 park、状态文件残留；下次 pull 自动恢复并成功。"""
        a, lib_a = self.new_client("a10")
        note = self.add_note(lib_a, "中断", "v1")
        a.push()
        b, _ = self.new_client("b10", with_library=False)
        b.pull()
        self.set_note_content(lib_a, note, "v2")
        a.push()
        target = a.base_commit

        state_path = self.state_path(b.data_dir)
        syncmod._TEST_HOOKS["after_park"] = lambda: (_ for _ in ()).throw(
            syncmod._SimulatedCrash()
        )
        try:
            with self.assertRaises(BaseException):
                b.pull()
        finally:
            syncmod._TEST_HOOKS.pop("after_park", None)

        # 崩溃现场：状态文件在、data_dir 缺失、旧库被 park
        self.assertTrue(state_path.is_file())
        self.assertFalse(b.data_dir.exists())
        self.assertGreaterEqual(len(self.old_dirs(b.data_dir)), 1)
        backups_after_crash = len(self.backup_dirs(b.data_dir))
        self.assertEqual(backups_after_crash, 1)

        # 重跑：先恢复旧库，再正常拉取
        result = b.pull()
        self.assertTrue(result.changed)
        self.assertEqual(result.commit_id, target)
        self.assertFalse(state_path.exists())
        self.assertEqual(self.old_dirs(b.data_dir), [])
        self.assert_same_content(a.data_dir, b.data_dir)
        self.assertEqual(self.reload(b.data_dir).content(note.id), "v2")
        self.assertEqual(b.status(), "same")


class TestCredentialProtection(SyncTestBase):
    def test_11_credential_no_plaintext(self):
        """凭据文件不落明文 token，可正常读回；DPAPI 不可用时明确告警。"""
        a, _ = self.new_client("c11")
        token = a.token
        self.assertIsNotNone(token)
        path = Path(a.config.credential_path)
        self.assertTrue(path.is_file())
        raw = path.read_bytes()
        self.assertGreater(len(raw), 0)
        self.assertNotIn(token.encode("utf-8"), raw)
        self.assertIn(a.protection, ("dpapi", "file-permissions"))
        if a.protection == "file-permissions":
            self.assertTrue(
                any("未加密" in warning or "文件权限" in warning for warning in a.warnings),
                "退化为仅文件权限保护时必须明确报出：" + repr(a.warnings),
            )
        # File protection follows the process user, even without account names.
        with patch.dict(os.environ, {"USERNAME": "", "USER": "", "USERDOMAIN": ""}):
            self.assertTrue(syncmod._harden_path(path, False))
        self.assertFalse(syncmod._harden_path(path.with_suffix(".missing"), False))

        store = CredentialStore(str(path))
        data = store.load()
        with patch.object(syncmod, "_harden_path", wraps=syncmod._harden_path) as harden:
            store.save(data)
        self.assertFalse(any(call.args[1] for call in harden.call_args_list))
        self.assertEqual(store.load(), data)
        key = normalize_server_url(self.server.base_url)
        self.assertEqual(data[key]["token"], token)
        self.assertEqual(data[key]["deviceId"], a.device_id)
        self.assertEqual(store.protection, a.protection)

        # 新客户端复用同一凭据文件即可获得同一身份
        config = SyncConfig(server_url=self.server.base_url, credential_path=str(path))
        client2 = SyncClient(config, data_dir=self.tmp / "c11b" / "Data")
        self.assertTrue(client2.paired)
        self.assertEqual(client2.token, token)
        self.assertEqual(client2.device_id, a.device_id)
        self.assertEqual(client2.protection, a.protection)


if __name__ == "__main__":
    unittest.main(verbosity=2)
